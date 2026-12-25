"""When FinDisci speaks up.

An assistant that talks too much gets ignored, so deciding *when* to say
something matters as much as what to say. FinDisci splits the decision in two:

1. **Is it worth saying at all?** ``find_candidates`` looks at your rules and
   your cooling-off list and returns things that might deserve a nudge. These
   are plain checks on exact figures from the rules engine:

   - a rule is close to its limit or over it this month (a change you can still
     act on);
   - a rule ended last month over its limit (news, if the rule already existed
     then); a rule that ended last month merely *close* held, so nothing is said;
   - something on the cooling-off list has waited long enough.

2. **Is now the time?** ``speak_up`` turns candidates into nudges:

   - **Never twice.** Each candidate has a ``dedupe_key`` such as
     ``rule:3:2026-11:broken``; one that was already said is dropped.
   - **Most important first.** Over the limit beats close, which beats the
     cooling-off list, which beats a review being ready.
   - **A daily cap.** At most ``MAX_NUDGES_PER_DAY`` a day. The rest wait, and
     are checked again on the next run, so one that stops being true is never
     said.
   - **Newer news replaces older.** When a rule goes over its limit, the
     "close" nudge for the same month is dismissed for you.

No AI model is involved here. Thresholds, dedupe keys and caps are cheap,
predictable and easy to test, so they belong in code. The model's judgement is
used where it adds something (see ``speak_up`` on a weekly review, in
``scheduler.py``), and even then code has the last word.
"""

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

from .extensions import db
from .models import PURCHASE_WAITING, MoneyRule, Nudge, PlannedPurchase, utc_naive
from .money import format_inr
from .rules import month_bounds, rule_status

MAX_NUDGES_PER_DAY = 3

PRIORITY = {
    "rule_broken": 10,
    "rule_close": 20,
    "cooling_off_ready": 30,
    "weekly_review": 40,
}


@dataclass
class Candidate:
    """Something that might be worth saying."""

    kind: str
    dedupe_key: str
    message: str
    endpoint: str
    endpoint_args: dict = field(default_factory=dict)
    supersedes: list = field(default_factory=list)  # dedupe keys this makes out of date

    @property
    def priority(self) -> int:
        return PRIORITY[self.kind]


@dataclass
class SpeakResult:
    created: list
    held: int  # worth saying, but over today's cap


def local_now(now: datetime | None = None) -> datetime:
    """``now`` as naive local time. Naive input is already local."""
    if now is None:
        return datetime.now()
    if now.tzinfo is not None:
        return now.astimezone().replace(tzinfo=None)
    return now


def _rule_key(rule_id: int, month: date, status: str) -> str:
    return f"rule:{rule_id}:{month:%Y-%m}:{status}"


def _created_on(rule: MoneyRule) -> date:
    created = rule.created_at
    return created.date() if created else date.min


def rule_candidates(today: date) -> list[Candidate]:
    this_month = today.replace(day=1)
    last_month = (this_month - timedelta(days=1)).replace(day=1)
    _, last_month_end = month_bounds(last_month)
    found = []
    for rule in MoneyRule.query.order_by(MoneyRule.id):
        # This month, counted up to today.
        s = rule_status(rule, this_month, as_of=today)
        args = {"month": f"{this_month:%Y-%m}"}
        if s.status == "broken":
            found.append(Candidate(
                kind="rule_broken", dedupe_key=_rule_key(rule.id, this_month, "broken"),
                message=(f"{rule.name} is over its limit for {this_month:%B %Y}: "
                         f"{format_inr(s.spent)} spent of {format_inr(s.limit)}, "
                         f"over by {format_inr(s.over_by)}."),
                endpoint="dashboard.index", endpoint_args=args,
                supersedes=[_rule_key(rule.id, this_month, "close")],
            ))
        elif s.status == "close":
            per_day = f" ({format_inr(s.daily_allowance)} a day)" if s.daily_allowance is not None else ""
            found.append(Candidate(
                kind="rule_close", dedupe_key=_rule_key(rule.id, this_month, "close"),
                message=(f"{rule.name} is at {s.percent}% with {s.days_left} "
                         f"day{'s' if s.days_left != 1 else ''} left: {format_inr(s.spent)} of "
                         f"{format_inr(s.limit)} spent, {format_inr(s.remaining)} to go{per_day}."),
                endpoint="dashboard.index", endpoint_args=args,
            ))

        # Last month, now that it's over: only a broken rule is news, and only
        # for a rule you had then. A rule you made today says nothing about November.
        if _created_on(rule) <= last_month_end:
            past = rule_status(rule, last_month, today=today)
            if past.status == "broken":
                found.append(Candidate(
                    kind="rule_broken", dedupe_key=_rule_key(rule.id, last_month, "broken"),
                    message=(f"{rule.name} ended {last_month:%B %Y} over its limit: "
                             f"{format_inr(past.spent)} spent of {format_inr(past.limit)}, "
                             f"over by {format_inr(past.over_by)}."),
                    endpoint="dashboard.index", endpoint_args={"month": f"{last_month:%Y-%m}"},
                    supersedes=[_rule_key(rule.id, last_month, "close")],
                ))
    return found


def cooling_off_candidates(now: datetime | None = None) -> list[Candidate]:
    moment = utc_naive(now)
    ready = (PlannedPurchase.query
             .filter(PlannedPurchase.status == PURCHASE_WAITING, PlannedPurchase.ready_at <= moment)
             .order_by(PlannedPurchase.ready_at).all())
    return [Candidate(
        kind="cooling_off_ready", dedupe_key=f"purchase:{p.id}:ready",
        message=(f"{p.name} ({format_inr(p.amount)}) has waited {p.wait_hours} hours. "
                 "Do you still want it?"),
        endpoint="cooling_off.index",
    ) for p in ready]


def find_candidates(now: datetime | None = None) -> list[Candidate]:
    today = local_now(now).date()
    return rule_candidates(today) + cooling_off_candidates(now)


def said_today(now: datetime | None = None) -> int:
    midnight = datetime.combine(local_now(now).date(), time())
    return Nudge.query.filter(Nudge.created_at >= utc_naive(midnight)).count()


def speak_up(candidates: list[Candidate], now: datetime | None = None,
             cap: int = MAX_NUDGES_PER_DAY) -> SpeakResult:
    """Save the candidates worth saying now, most important first, within today's cap."""
    keys = [c.dedupe_key for c in candidates]
    already = {k for (k,) in db.session.query(Nudge.dedupe_key).filter(Nudge.dedupe_key.in_(keys))} if keys else set()
    fresh, seen = [], set(already)
    for c in sorted(candidates, key=lambda c: (c.priority, c.dedupe_key)):
        if c.dedupe_key not in seen:
            seen.add(c.dedupe_key)
            fresh.append(c)

    room = max(cap - said_today(now), 0)
    moment = utc_naive(now)
    created = []
    for c in fresh[:room]:
        nudge = Nudge(created_at=moment, kind=c.kind, priority=c.priority,
                      dedupe_key=c.dedupe_key, message=c.message,
                      endpoint=c.endpoint, endpoint_args=c.endpoint_args)
        db.session.add(nudge)
        created.append(nudge)
        if c.supersedes:
            (Nudge.query.filter(Nudge.dedupe_key.in_(c.supersedes), Nudge.dismissed_at.is_(None))
             .update({Nudge.dismissed_at: moment}, synchronize_session=False))
    db.session.commit()
    return SpeakResult(created=created, held=len(fresh) - len(created))


def check(now: datetime | None = None) -> SpeakResult:
    """Look for anything worth saying and say what fits today. Safe to run any time."""
    return speak_up(find_candidates(now), now)


def open_nudges(limit: int | None = None):
    query = Nudge.query.filter(Nudge.dismissed_at.is_(None)).order_by(
        Nudge.priority, Nudge.created_at.desc())
    return query.limit(limit).all() if limit else query.all()


def dismiss(nudge: Nudge, now: datetime | None = None):
    if nudge.dismissed_at is None:
        nudge.dismissed_at = utc_naive(now)
