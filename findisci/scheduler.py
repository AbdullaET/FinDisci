"""Scheduled runs: the jobs FinDisci does on its own, and how they stay safe.

A scheduled agent runs with nobody watching, so each job is written to be:

- **Due-driven, not clock-exact.** A job asks "is there a period I owe work
  for?" rather than "is it exactly Monday 08:00?". Run the scheduler every 15
  minutes, every hour or once when your laptop wakes up: the work still happens
  once, as soon as it can.
- **Once per period.** Every run is recorded in ``job_runs`` under a period key
  (``2026-W47`` for a week's review). The table has a unique constraint on
  ``(job, period_key)``, so if cron and the loop start the same job together,
  only the one that inserts the row first does the work.
- **Bounded.** A failed run is retried after ``RETRY_AFTER``, at most
  ``MAX_ATTEMPTS`` times, so a broken API key can't run up a bill all night.
- **Quiet when it can't run yet.** A job whose preconditions aren't met (no
  transactions for the week, no API credentials) says why and records nothing,
  so it runs as soon as they are met.
- **No flood after a gap.** After a week off, only the latest week is reviewed,
  not every week you missed.
- **One person at a time.** ``run_due_jobs`` runs every job for each active user
  who has money data, acting as that user (see ``owner.py``), so a job only
  ever reads and writes that person's records, and each person's runs and
  nudges are counted separately.

Run it with ``flask --app findisci scheduled-run`` from cron or Windows Task
Scheduler, or keep ``flask --app findisci scheduler`` open in a terminal.
docs/agents.md has the setup.
"""

import os
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from sqlalchemy.exc import IntegrityError

from . import nudges
from .extensions import db
from .models import (JOB_FAILED, JOB_OK, JOB_RUNNING, JobRun, MoneyRule, PlannedPurchase,
                     Transaction, User, utc_naive)
from .nudges import Candidate, local_now
from .owner import acting_as, all_owners
from .rules import month_bounds, rule_status

MAX_ATTEMPTS = 3
RETRY_AFTER = timedelta(hours=1)
STALE_AFTER = timedelta(hours=1)  # a run still "running" after this crashed
KEEP_RUNS_FOR = timedelta(days=60)

# Ran, failed: recorded in job_runs. Done, waiting, busy: nothing to do now.
RAN, FAILED, DONE, WAITING, BUSY = "ran", "failed", "done", "waiting", "busy"


def review_hour() -> int:
    """Local hour on Monday from which last week's review is due."""
    try:
        return min(max(int(os.environ.get("FINDISCI_REVIEW_HOUR", "8")), 0), 23)
    except ValueError:
        return 8


@dataclass
class JobResult:
    job: str
    period_key: str | None
    outcome: str
    message: str
    user: str | None = None  # whose data the job ran on

    def line(self) -> str:
        period = f" {self.period_key}" if self.period_key else ""
        who = f"{self.user}: " if self.user else ""
        return f"{who}{self.job}{period}: {self.outcome}. {self.message}"


# --- Claiming a period ---------------------------------------------------------

def _existing(job: str, period_key: str):
    return JobRun.query.filter_by(job=job, period_key=period_key).one_or_none()


def _blocked(run: JobRun, moment: datetime) -> tuple[str, str] | None:
    """Why an existing run means "don't start", or None if it may be retried."""
    if run.status == JOB_OK:
        return DONE, "Already done for this period."
    if run.status == JOB_RUNNING and moment - run.started_at < STALE_AFTER:
        return BUSY, "Another run is working on it."
    if run.attempts >= MAX_ATTEMPTS:
        return DONE, f"Gave up after {run.attempts} failed attempts. Last error: {run.detail}"
    if run.status == JOB_FAILED and moment - run.started_at < RETRY_AFTER:
        return WAITING, "Failed recently; will retry later."
    return None


def claim(job: str, period_key: str, now: datetime | None = None):
    """Take a period's work for this run. Returns the JobRun, or (outcome, message)."""
    moment = utc_naive(now)
    run = JobRun(job=job, period_key=period_key, status=JOB_RUNNING, attempts=1, started_at=moment)
    db.session.add(run)
    try:
        db.session.commit()
        return run
    except IntegrityError:
        db.session.rollback()

    run = _existing(job, period_key)
    blocked = _blocked(run, moment)
    if blocked:
        return blocked
    # Retry: take it over only if nobody else did in the meantime.
    taken = (JobRun.query.filter_by(id=run.id, attempts=run.attempts)
             .update({JobRun.status: JOB_RUNNING, JobRun.attempts: run.attempts + 1,
                      JobRun.started_at: moment, JobRun.finished_at: None},
                     synchronize_session=False))
    db.session.commit()
    if not taken:
        return BUSY, "Another run took it first."
    db.session.refresh(run)
    return run


def finish(run: JobRun, status: str, detail: str, now: datetime | None = None):
    run.status = status
    run.detail = detail
    run.finished_at = utc_naive(now)
    db.session.commit()


# --- Job: nudges ---------------------------------------------------------------

def job_nudges(now: datetime | None = None, **_) -> JobResult:
    """Check rules and the cooling-off list, once an hour. No AI involved."""
    period = f"{local_now(now):%Y-%m-%dT%H}"
    claimed = claim("nudges", period, now)
    if not isinstance(claimed, JobRun):
        return JobResult("nudges", period, *claimed)
    try:
        result = nudges.check(now)
    except Exception as exc:  # noqa: BLE001 - recorded, then the next job runs
        db.session.rollback()
        finish(claimed, JOB_FAILED, f"{type(exc).__name__}: {exc}", now)
        return JobResult("nudges", period, FAILED, str(exc))
    detail = f"{len(result.created)} new nudge{'s' if len(result.created) != 1 else ''}"
    if result.held:
        detail += f", {result.held} held for tomorrow (daily limit)"
    finish(claimed, JOB_OK, detail + ".", now)
    return JobResult("nudges", period, RAN, detail + ".")


# --- Job: weekly review --------------------------------------------------------

def review_week_for(now: datetime | None = None) -> tuple[date, date]:
    """The latest Monday-to-Sunday week whose review is due by ``now``.

    Last week's review is due from Monday at ``review_hour()``; before that,
    the week before it is the latest one due.
    """
    from .agent.data import week_bounds

    moment = local_now(now)
    monday, sunday = week_bounds(moment.date() - timedelta(days=7))
    due_from = datetime.combine(sunday + timedelta(days=1), datetime.min.time()).replace(hour=review_hour())
    if moment < due_from:
        monday, sunday = monday - timedelta(days=7), sunday - timedelta(days=7)
    return monday, sunday


def week_key(monday: date) -> str:
    year, week, _ = monday.isocalendar()
    return f"{year}-W{week:02d}"


def rule_broke_in_week(monday: date, sunday: date) -> bool:
    """Was any rule over its limit at the end of the week? Straight from the rules engine."""
    months = {monday.replace(day=1), sunday.replace(day=1)}
    for rule in MoneyRule.query:
        for month in months:
            _, month_end = month_bounds(month)
            if rule_status(rule, month, as_of=min(sunday, month_end)).status == "broken":
                return True
    return False


def job_weekly_review(now: datetime | None = None, client=None, **_) -> JobResult:
    """Have the review agent write last week's review, once, and decide whether to say so."""
    from .agent.review import ReviewError, make_client, save_review, write_weekly_review

    monday, sunday = review_week_for(now)
    period = week_key(monday)
    existing = _existing("weekly_review", period)
    if existing is not None and (blocked := _blocked(existing, utc_naive(now))):
        return JobResult("weekly_review", period, *blocked)

    # Preconditions. Not met means "not yet", so nothing is recorded.
    has_data = Transaction.query.filter(Transaction.date >= monday, Transaction.date <= sunday).count()
    if not has_data:
        return JobResult("weekly_review", period, WAITING,
                         f"No transactions for {monday} to {sunday} yet. Import that week's statement.")
    if client is None:
        try:
            client = make_client()
        except ReviewError as exc:
            return JobResult("weekly_review", period, WAITING, str(exc))

    claimed = claim("weekly_review", period, now)
    if not isinstance(claimed, JobRun):
        return JobResult("weekly_review", period, *claimed)
    try:
        draft = write_weekly_review(monday, client=client, today=local_now(now).date())
    except ReviewError as exc:
        finish(claimed, JOB_FAILED, str(exc), now)
        return JobResult("weekly_review", period, FAILED, str(exc))
    draft.trigger = "schedule"
    review = save_review(draft)

    # The model proposes, code decides: speak up if the model thinks the week
    # needs attention, and always if a rule actually broke.
    broke = rule_broke_in_week(monday, sunday)
    said = ""
    if draft.speak_up or broke:
        reason = "A rule went over its limit that week." if broke else "There's something worth a look."
        result = nudges.speak_up([Candidate(
            kind="weekly_review", dedupe_key=f"review:{period}",
            message=f"Your review of {monday:%d %b} to {sunday:%d %b} is ready. {reason}",
            endpoint="reviews.index",
        )], now)
        said = " Nudged you." if result.created else " A nudge was due but today's limit is reached."
    else:
        said = " A quiet week, so no nudge."
    detail = f"Review {review.id} written with {len(draft.tool_log)} tool calls.{said}"
    finish(claimed, JOB_OK, detail, now)
    return JobResult("weekly_review", period, RAN, detail)


JOBS = {
    "nudges": job_nudges,
    "weekly_review": job_weekly_review,
}


def prune_runs(now: datetime | None = None) -> int:
    """Forget finished job records older than ``KEEP_RUNS_FOR``, for everyone."""
    cutoff = utc_naive(now) - KEEP_RUNS_FOR
    with all_owners():
        removed = JobRun.query.filter(JobRun.started_at < cutoff, JobRun.status != JOB_RUNNING).delete(
            synchronize_session=False)
        db.session.commit()
    return removed


def users_with_data() -> list[User]:
    """Active users who own a transaction, a money rule or a planned purchase."""
    owners = set()
    with all_owners():
        for model in (Transaction, MoneyRule, PlannedPurchase):
            owners.update(uid for (uid,) in db.session.query(model.user_id).distinct() if uid)
    if not owners:
        return []
    return User.query.filter(User.id.in_(owners), User.active.is_(True)).order_by(User.id).all()


def run_due_jobs(now: datetime | None = None, client=None, only: list[str] | None = None,
                 user: User | None = None) -> list[JobResult]:
    """Run every job that has work due, for ``user`` or for everyone with data.

    One job failing doesn't stop the others, and one person's jobs failing
    doesn't stop anyone else's.
    """
    results = []
    for person in ([user] if user is not None else users_with_data()):
        with acting_as(person):
            for name, job in JOBS.items():
                if only and name not in only:
                    continue
                try:
                    result = job(now=now, client=client)
                except Exception as exc:  # noqa: BLE001 - a bug in one job shouldn't stop the rest
                    db.session.rollback()
                    result = JobResult(name, None, FAILED, f"{type(exc).__name__}: {exc}")
                result.user = person.username
                results.append(result)
    prune_runs(now)
    return results


def run_forever(every_minutes: float, echo=print, sleep=time.sleep, rounds: int | None = None):
    """Call ``run_due_jobs`` every few minutes until stopped (Ctrl+C)."""
    done = 0
    while rounds is None or done < rounds:
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
        for result in run_due_jobs():
            echo(f"[{stamp}] {result.line()}")
        db.session.remove()  # start each round with a fresh view of the database
        done += 1
        if rounds is None or done < rounds:
            sleep(every_minutes * 60)
