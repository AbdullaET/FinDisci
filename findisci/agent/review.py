"""The weekly review agent: a hand-written tool-calling loop.

How one review runs:

1. We send the model a system prompt, the week to review and the tool list.
2. The model answers with ``tool_use`` blocks ("call get_rule_status with month
   2026-11"). We run each one against the database and send the results back as
   ``tool_result`` blocks in the next user message.
3. Steps 1 and 2 repeat until the model calls ``submit_review`` with the
   finished review, or we hit ``MAX_TURNS``.
4. Before saving, ``unbacked_amounts`` checks that every rupee figure in the
   review appeared in some tool result. Anything else is flagged on the page,
   because the model must never invent a number.

The loop is written out by hand, rather than with the SDK's tool runner, so
every step is visible. docs/agents.md walks through it.
"""

import os
import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation

from .data import week_bounds
from .tools import SUBMIT_REVIEW, TOOLS, run_tool

DEFAULT_MODEL = "claude-opus-5-6"
MAX_TURNS = 12
MAX_TOKENS = 16000
FALLBACK_BETA = "server-side-fallback-2026-07-01"

SYSTEM_PROMPT = """\
You write a short weekly money review for one person in India who uses FinDisci \
to keep the money rules they set for themselves. Amounts are in rupees.

Look at the data with the tools before you write. A good order: get_rule_status for \
the month the week ends in, as of the week's last day (and for the earlier month too \
if the week spans two), then get_spending_summary for the week, then get_transactions \
for any category you want to explain.

Ground rule: every number you write must be copied exactly from a tool result. Do no \
arithmetic of your own: no totals, differences or percentages that a tool didn't give \
you. If you want a figure that no tool gives, describe it in words instead. Write \
amounts like ₹4,202.

Then call submit_review once:
- summary: two to four plain sentences on how the week went, warm and direct, no lecturing.
- rules_held: rules with status on_track at the end of the week.
- rules_slipped: rules with status close or broken, each with the main reason.
- suggestion: one concrete, small change for next week that the person can accept \
or reject, tied to what the data shows. If there are no rules yet, suggest a first rule \
for the category where most money went.
- speak_up: whether this review is worth a nudge, so the person reads it soon. True \
when something needs their attention now: a rule broke, a rule is close with days still \
left, or spending that clearly works against their rules. False for a quiet week where \
everything held. When in doubt, choose false: the review is still saved on its page.
"""


class ReviewError(Exception):
    """The review couldn't be written. The message is meant for the person."""


@dataclass
class ReviewDraft:
    week_start: date
    week_end: date
    model: str
    summary: str
    rules_held: list
    rules_slipped: list
    suggestion: str
    tool_log: list = field(default_factory=list)
    unbacked_amounts: list = field(default_factory=list)
    speak_up: bool | None = None
    trigger: str = "page"  # "schedule" when the scheduler wrote it


def resolve_model(model: str | None = None) -> str:
    return model or os.environ.get("FINDISCI_MODEL") or DEFAULT_MODEL


def make_client():
    """An Anthropic client using whatever credentials the environment has."""
    import anthropic

    try:
        client = anthropic.Anthropic()
    except anthropic.AnthropicError as exc:
        raise ReviewError(_credentials_hint()) from exc
    # The client is created even with no credentials and only fails on the first
    # request, so check up front for a clearer message.
    if not (client.api_key or client.auth_token or getattr(client, "credentials", None)):
        raise ReviewError(_credentials_hint())
    return client


def _credentials_hint() -> str:
    return ("No Anthropic API credentials found. Run `ant auth login`, or set ANTHROPIC_API_KEY "
            "in the terminal that starts FinDisci, then try again.")


def write_weekly_review(week_start: date, client=None, model: str | None = None,
                        today: date | None = None) -> ReviewDraft:
    """Run the agent for the Monday-to-Sunday week starting ``week_start``."""
    start, end = week_bounds(week_start)
    model = resolve_model(model)
    client = client or make_client()
    today = today or date.today()

    messages = [{
        "role": "user",
        "content": (f"Write my weekly review for {start.isoformat()} (Monday) to "
                    f"{end.isoformat()} (Sunday). Today is {today.isoformat()}."),
    }]
    tool_log: list[dict] = []
    tool_outputs: list[str] = []
    nudged = False

    for _turn in range(MAX_TURNS):
        response = _call_model(client, model, messages)
        stop = response.stop_reason

        if stop == "refusal":
            raise ReviewError("The model declined to write this review. Try again, or try another week.")
        if stop == "end_turn":
            # The model answered in plain text without calling submit_review.
            # tool_choice can't force a call on current models, so ask once more.
            if nudged:
                raise ReviewError("The model finished without handing in a review. Try again.")
            nudged = True
            messages.append({"role": "assistant", "content": response.content})
            messages.append({"role": "user", "content": "Please hand in the review by calling submit_review."})
            continue
        if stop != "tool_use":
            # max_tokens, schema_enforcement_failed and others can leave half-made
            # tool calls, which must not run.
            raise ReviewError(f"The model stopped early ({stop}). Try again.")

        messages.append({"role": "assistant", "content": response.content})
        results = []
        submitted = None
        for block in response.content:
            if block.type != "tool_use":
                continue
            if block.name == SUBMIT_REVIEW["name"]:
                problem = _check_submission(block.input)
                if problem:
                    results.append(_result(block.id, problem, True))
                else:
                    submitted = block.input
                    results.append(_result(block.id, "Review saved.", False))
                continue
            text, is_error = run_tool(block.name, block.input)
            tool_log.append({"tool": block.name, "input": block.input, "error": is_error})
            if not is_error:
                tool_outputs.append(text)
            results.append(_result(block.id, text, is_error))

        if submitted is not None:
            review_text = " ".join(
                [submitted["summary"], submitted["suggestion"]]
                + [r["note"] for r in submitted["rules_held"] + submitted["rules_slipped"]]
            )
            return ReviewDraft(
                week_start=start, week_end=end, model=model,
                summary=submitted["summary"].strip(),
                rules_held=submitted["rules_held"],
                rules_slipped=submitted["rules_slipped"],
                suggestion=submitted["suggestion"].strip(),
                tool_log=tool_log,
                unbacked_amounts=unbacked_amounts(review_text, tool_outputs),
                speak_up=submitted["speak_up"],
            )
        # Every tool_use gets its tool_result, all in one user message.
        messages.append({"role": "user", "content": results})

    raise ReviewError(f"The review took more than {MAX_TURNS} rounds of tool calls. Try again.")


def _call_model(client, model, messages):
    import anthropic

    try:
        return client.beta.messages.create(
            model=model,
            max_tokens=MAX_TOKENS,
            system=SYSTEM_PROMPT,
            tools=TOOLS,
            messages=messages,
            output_config={"effort": "medium"},
            # If the model declines, the API retries the same request on a fallback model.
            betas=[FALLBACK_BETA],
            fallbacks="default",
        )
    except anthropic.AuthenticationError as exc:
        raise ReviewError(_credentials_hint()) from exc
    except anthropic.NotFoundError as exc:
        raise ReviewError(f"The model {model!r} isn't available to your account. "
                          "Set FINDISCI_MODEL to one that is.") from exc
    except anthropic.RateLimitError as exc:
        raise ReviewError("Anthropic's rate limit was reached. Wait a minute and try again.") from exc
    except anthropic.APIStatusError as exc:
        raise ReviewError(f"The Anthropic API returned an error ({exc.status_code}): {exc.message}") from exc
    except anthropic.APIConnectionError as exc:
        raise ReviewError("Couldn't reach the Anthropic API. Check your internet connection.") from exc
    except anthropic.AnthropicError as exc:
        raise ReviewError(f"The Anthropic SDK reported an error: {exc}") from exc


def _result(tool_use_id, text, is_error):
    block = {"type": "tool_result", "tool_use_id": tool_use_id, "content": text}
    if is_error:
        block["is_error"] = True
    return block


def _check_submission(review) -> str | None:
    """Strict tools already match the schema; this guards against anything odd."""
    if not isinstance(review, dict):
        return "submit_review needs an object."
    for key in ("summary", "suggestion"):
        if not isinstance(review.get(key), str) or not review[key].strip():
            return f"submit_review needs a non-empty {key}."
    if not isinstance(review.get("speak_up"), bool):
        return "submit_review needs speak_up set to true or false."
    for key in ("rules_held", "rules_slipped"):
        items = review.get(key)
        if not isinstance(items, list) or not all(
                isinstance(i, dict) and isinstance(i.get("rule"), str) and isinstance(i.get("note"), str)
                for i in items):
            return f"{key} must be a list of {{rule, note}} objects."
    return None


# ₹4,202 / ₹ 1,236.50 / Rs. 999 / INR 85000
_AMOUNT_IN_TEXT = re.compile(r"(?:₹|\bRs\.?|\bINR)\s*([0-9][0-9,]*(?:\.[0-9]+)?)", re.IGNORECASE)
_NUMBER = re.compile(r"[0-9][0-9,]*(?:\.[0-9]+)?")


def _to_decimal(text: str):
    try:
        return Decimal(text.replace(",", "")).quantize(Decimal("0.01"))
    except InvalidOperation:
        return None


def unbacked_amounts(review_text: str, tool_outputs: list[str]) -> list[str]:
    """Rupee amounts in the review that no tool result contained.

    ₹4,202 in the review is backed by "4202.00" in a tool result. A figure the
    model worked out itself (say, a total of two categories) isn't, and gets
    flagged so you know not to trust it.
    """
    known = set()
    for output in tool_outputs:
        for match in _NUMBER.findall(output):
            value = _to_decimal(match)
            if value is not None:
                known.add(value)
    flagged = []
    for match in _AMOUNT_IN_TEXT.finditer(review_text):
        value = _to_decimal(match.group(1))
        if value is not None and value not in known:
            flagged.append(match.group(0).strip())
    return list(dict.fromkeys(flagged))


def tool_log_summary(tool_log: list) -> list[str]:
    """'get_rule_status(month=2026-11, as_of=2026-11-22)' lines for the page."""
    lines = []
    for entry in tool_log:
        args = ", ".join(f"{k}={v}" for k, v in (entry.get("input") or {}).items() if v is not None)
        lines.append(f"{entry['tool']}({args})" + (" (error)" if entry.get("error") else ""))
    return lines


def save_review(draft: ReviewDraft):
    """Store a finished review. This is the only write the agent layer makes."""
    from ..extensions import db
    from ..models import WeeklyReview

    review = WeeklyReview(
        week_start=draft.week_start, week_end=draft.week_end, model=draft.model,
        summary=draft.summary, rules_held=draft.rules_held, rules_slipped=draft.rules_slipped,
        suggestion=draft.suggestion, unbacked_amounts=draft.unbacked_amounts,
        tool_log=draft.tool_log, speak_up=draft.speak_up, trigger=draft.trigger,
    )
    db.session.add(review)
    db.session.commit()
    return review
