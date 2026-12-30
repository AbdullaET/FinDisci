"""Tool definitions for the weekly review agent, and the code that runs them.

This is the "tool calling" half of milestone 2. Each entry in ``TOOLS`` is what
the model sees: a name, a description of when to use it, and a JSON Schema for
its input. When the model wants data it answers with a ``tool_use`` block naming
one of these tools; ``run_tool`` runs the matching Python function from
``data.py`` and the result goes back to the model as a ``tool_result``.

``strict: true`` asks the API to hold the model's input to the schema. Strict
schemas list every property under ``required`` and set
``additionalProperties: false``; optional inputs use a ``null`` type instead.
"""

import json

from . import data

DATE = {"type": "string", "description": "A date written YYYY-MM-DD."}

READ_TOOLS = [
    {
        "name": "get_spending_summary",
        "description": (
            "Money in, money out and net spending per category between two dates, both included. "
            "Refunds are already netted against their category. Use it first to see where the "
            "money went in a period."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"start_date": DATE, "end_date": DATE},
            "required": ["start_date", "end_date"],
            "additionalProperties": False,
        },
        "strict": True,
    },
    {
        "name": "get_transactions",
        "description": (
            "Individual transactions between two dates, newest first, optionally only one "
            "category. Use it to explain a figure, for example which merchants made up a "
            "category's spending. Returns at most `limit` rows and says if more matched."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "start_date": DATE,
                "end_date": DATE,
                "category": {"type": ["string", "null"],
                             "description": "A category name from list_categories, or null for all."},
                "limit": {"type": ["integer", "null"],
                          "description": "How many rows to return, 1 to 200. Null means 50."},
            },
            "required": ["start_date", "end_date", "category", "limit"],
            "additionalProperties": False,
        },
        "strict": True,
    },
    {
        "name": "get_rule_status",
        "description": (
            "Every money rule for one month: limit, spent, remaining, over_by, percent used, days "
            "left and status (on_track, close or broken). With as_of, spending counts only up to that "
            "day, so the figures are as they stood then. Rules are monthly limits, so for a week pass "
            "the month the week ends in and as_of = the week's last day. If a week spans two months, "
            "also call it for the earlier month with as_of = that month's last day."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "month": {"type": "string", "description": "The month, written YYYY-MM."},
                "as_of": {"type": ["string", "null"],
                          "description": "Count spending up to this day, YYYY-MM-DD. Null means the whole month."},
            },
            "required": ["month", "as_of"],
            "additionalProperties": False,
        },
        "strict": True,
    },
    {
        "name": "list_categories",
        "description": "The names of all spending categories.",
        "input_schema": {"type": "object", "properties": {}, "required": [],
                         "additionalProperties": False},
        "strict": True,
    },
    {
        "name": "get_cooling_off_list",
        "description": (
            "Planned purchases waiting out their cooling-off period before the person buys them: "
            "name, amount, category, when it was added and whether the wait is over. Use it to see "
            "what upcoming spending they are thinking about."
        ),
        "input_schema": {"type": "object", "properties": {}, "required": [],
                         "additionalProperties": False},
        "strict": True,
    },
    {
        "name": "list_goals",
        "description": "Savings goals with target, saved so far and left to save.",
        "input_schema": {"type": "object", "properties": {}, "required": [],
                         "additionalProperties": False},
        "strict": True,
    },
]

# More read tools for the adviser. what_if_spend and get_monthly_history
# (milestone 4) do the arithmetic a "can I afford it?" question needs, so the
# model never has to. get_nudges shows what FinDisci has already flagged.
ADVISER_DATA_TOOLS = [
    {
        "name": "what_if_spend",
        "description": (
            "Works out what spending an amount would do to the month the day falls in. For every rule "
            "on the category: spent so far, spent after, remaining now and after, over_by_after, "
            "status now and after, would_break, days left and the daily allowance before and after. "
            "Also the month's money in and out so far, left_from_income before and after the spend, "
            "what is waiting on the cooling-off list and what is left to save for goals. Use it for any "
            "'can I afford', 'should I buy' or 'what if I spend' question instead of subtracting yourself. "
            "Call it once per amount and category you want to test."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "amount": {"type": "string",
                           "description": "The rupee amount, digits only with an optional decimal point, e.g. \"12000\"."},
                "category": {"type": ["string", "null"],
                             "description": "A category name from list_categories, or null if it fits none."},
                "on_date": {"type": "string",
                            "description": "The day of the spend, YYYY-MM-DD. Usually today."},
            },
            "required": ["amount", "category", "on_date"],
            "additionalProperties": False,
        },
        "strict": True,
    },
    {
        "name": "get_monthly_history",
        "description": (
            "Money in, money out and, for one category if given, net spending for each month up to "
            "end_month, oldest first, with averages over the months that have data. Use it to tell "
            "whether this month is typical, or what a category usually costs."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "end_month": {"type": "string", "description": "The last month, written YYYY-MM."},
                "months": {"type": ["integer", "null"],
                           "description": "How many months, 1 to 12. Null means 3."},
                "category": {"type": ["string", "null"],
                             "description": "A category name from list_categories, or null for none."},
            },
            "required": ["end_month", "months", "category"],
            "additionalProperties": False,
        },
        "strict": True,
    },
    {
        "name": "get_nudges",
        "description": (
            "Nudges FinDisci has already shown the person: a rule close to or over its limit, a rule "
            "that ended last month over its limit, or a cooling-off item whose wait is over. Each has "
            "the day it was said, its kind, its message and whether it was dismissed. Open nudges come "
            "first, most important first. Use it for questions like 'what should I pay attention to?' "
            "or 'what have you warned me about?'. The figures in a message are as they were on the day "
            "it was said, so call get_rule_status for current figures."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "include_dismissed": {"type": ["boolean", "null"],
                                      "description": "True to include dismissed nudges. Null means false."},
                "limit": {"type": ["integer", "null"],
                          "description": "How many nudges to return, 1 to 50. Null means 10."},
            },
            "required": ["include_dismissed", "limit"],
            "additionalProperties": False,
        },
        "strict": True,
    },
]

RULE_NOTE = {
    "type": "object",
    "properties": {
        "rule": {"type": "string", "description": "The rule's name exactly as get_rule_status gives it."},
        "note": {"type": "string", "description": "One sentence on why, quoting tool figures exactly."},
    },
    "required": ["rule", "note"],
    "additionalProperties": False,
}

SUBMIT_REVIEW = {
    "name": "submit_review",
    "description": (
        "Hand in the finished weekly review. Call it exactly once, after you've looked at the data. "
        "Every rupee amount you write must be copied from a tool result."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "summary": {"type": "string",
                        "description": "Two to four plain sentences on how the week went."},
            "rules_held": {"type": "array", "items": RULE_NOTE,
                           "description": "Rules that were on track at the end of the week."},
            "rules_slipped": {"type": "array", "items": RULE_NOTE,
                              "description": "Rules that were close or broken at the end of the week."},
            "suggestion": {"type": "string",
                           "description": "One concrete change for next week that the person can accept or reject."},
            "speak_up": {"type": "boolean",
                         "description": ("True if something this week needs the person's attention now, so "
                                         "they get a nudge to read it. False for a quiet week.")},
        },
        "required": ["summary", "rules_held", "rules_slipped", "suggestion", "speak_up"],
        "additionalProperties": False,
    },
    "strict": True,
}

TOOLS = READ_TOOLS + [SUBMIT_REVIEW]

_HANDLERS = {
    "get_spending_summary": lambda a: data.spending_summary(a["start_date"], a["end_date"]),
    "get_transactions": lambda a: data.get_transactions(
        a["start_date"], a["end_date"], a.get("category"), a.get("limit")),
    "get_rule_status": lambda a: data.rule_status(a["month"], a.get("as_of")),
    "list_categories": lambda a: data.list_categories(),
    "list_goals": lambda a: data.list_goals(),
    "get_cooling_off_list": lambda a: data.cooling_off_list(),
    "what_if_spend": lambda a: data.what_if_spend(a["amount"], a.get("category"), a["on_date"]),
    "get_monthly_history": lambda a: data.monthly_history(
        a["end_month"], a.get("months"), a.get("category")),
    "get_nudges": lambda a: data.list_nudges(a.get("include_dismissed"), a.get("limit")),
}

DATA_TOOL_NAMES = frozenset(_HANDLERS)


def run_tool(name: str, arguments: dict) -> tuple[str, bool]:
    """Run a read tool. Returns (result text, is_error).

    Errors go back to the model as text with ``is_error`` set, so it can fix its
    input and try again instead of the whole review failing.
    """
    handler = _HANDLERS.get(name)
    if handler is None:
        return f"Unknown tool {name!r}.", True
    if not isinstance(arguments, dict):
        return "Tool input must be a JSON object.", True
    try:
        result = handler(arguments)
    except KeyError as exc:
        return f"Missing input: {exc.args[0]}.", True
    except data.ToolInputError as exc:
        return str(exc), True
    return json.dumps(result, ensure_ascii=False), False
