"""What every FinDisci agent shares: the client, the model call and the figure check.

The weekly review (milestone 2) and the adviser (milestone 4) are different
loops, but they talk to the API the same way and hold their answers to the same
ground rule, so those parts live here once.
"""

import os
import re
from decimal import Decimal, InvalidOperation

DEFAULT_MODEL = "claude-opus-5-6"
MAX_TOKENS = 16000
FALLBACK_BETA = "server-side-fallback-2026-07-01"


class AgentError(Exception):
    """An agent couldn't finish. The message is meant for the person."""


def resolve_model(model: str | None = None) -> str:
    return model or os.environ.get("FINDISCI_MODEL") or DEFAULT_MODEL


def credentials_hint() -> str:
    return ("No Anthropic API credentials found. Run `ant auth login`, or set ANTHROPIC_API_KEY "
            "in the terminal that starts FinDisci, then try again.")


def make_client(error=AgentError):
    """An Anthropic client using whatever credentials the environment has."""
    import anthropic

    try:
        client = anthropic.Anthropic()
    except anthropic.AnthropicError as exc:
        raise error(credentials_hint()) from exc
    # The client is created even with no credentials and only fails on the first
    # request, so check up front for a clearer message.
    if not (client.api_key or client.auth_token or getattr(client, "credentials", None)):
        raise error(credentials_hint())
    return client


def call_model(client, model, *, system, tools, messages, effort="medium", error=AgentError):
    """One request to the Messages API, with API failures turned into ``error``."""
    import anthropic

    try:
        return client.beta.messages.create(
            model=model,
            max_tokens=MAX_TOKENS,
            system=system,
            tools=tools,
            messages=messages,
            output_config={"effort": effort},
            # If the model declines, the API retries the same request on a fallback model.
            betas=[FALLBACK_BETA],
            fallbacks="default",
        )
    except anthropic.AuthenticationError as exc:
        raise error(credentials_hint()) from exc
    except anthropic.NotFoundError as exc:
        raise error(f"The model {model!r} isn't available to your account. "
                    "Set FINDISCI_MODEL to one that is.") from exc
    except anthropic.RateLimitError as exc:
        raise error("Anthropic's rate limit was reached. Wait a minute and try again.") from exc
    except anthropic.APIStatusError as exc:
        raise error(f"The Anthropic API returned an error ({exc.status_code}): {exc.message}") from exc
    except anthropic.APIConnectionError as exc:
        raise error("Couldn't reach the Anthropic API. Check your internet connection.") from exc
    except anthropic.AnthropicError as exc:
        raise error(f"The Anthropic SDK reported an error: {exc}") from exc


def tool_result(tool_use_id, text, is_error=False):
    block = {"type": "tool_result", "tool_use_id": tool_use_id, "content": text}
    if is_error:
        block["is_error"] = True
    return block


# ₹4,202 / ₹ 1,236.50 / Rs. 999 / INR 85000
_AMOUNT_IN_TEXT = re.compile(r"(?:₹|\bRs\.?|\bINR)\s*([0-9][0-9,]*(?:\.[0-9]+)?)", re.IGNORECASE)
_NUMBER = re.compile(r"[0-9][0-9,]*(?:\.[0-9]+)?")


def _to_decimal(text: str):
    try:
        return Decimal(text.replace(",", "")).quantize(Decimal("0.01"))
    except InvalidOperation:
        return None


def unbacked_amounts(text: str, sources: list[str]) -> list[str]:
    """Rupee amounts in ``text`` that none of ``sources`` contained.

    ₹4,202 in an answer is backed by "4202.00" in a tool result. A figure the
    model worked out itself (say, a total of two categories) isn't, and gets
    flagged so you know not to trust it.
    """
    known = set()
    for source in sources:
        for match in _NUMBER.findall(source):
            value = _to_decimal(match)
            if value is not None:
                known.add(value)
    flagged = []
    for match in _AMOUNT_IN_TEXT.finditer(text):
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
