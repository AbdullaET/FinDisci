"""FinDisci as an MCP server.

MCP (Model Context Protocol) is a standard way for an AI app to discover and
call tools that live somewhere else. This server offers the same read-only
questions the weekly review agent uses (``findisci/agent/data.py``), so Claude
Desktop, Claude Code or any other MCP client can look at your FinDisci data.

Run it with ``python -m findisci.mcp_server`` from the repo folder. It talks
MCP over stdin/stdout, so you don't run it by hand: an MCP client starts it.
docs/agents.md has the setup for Claude Desktop and Claude Code.

It answers about one person's data: the user named with ``--user NAME`` or
``FINDISCI_USER``, or the only account when there is just one. With more than
one account and no name, every tool says so instead of answering.

Every tool is read-only. Nothing here can add, change or delete a transaction,
rule or goal.
"""

import argparse

from datetime import date

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from .agent import data
from .agent.adviser import SYSTEM_PROMPT as ADVISER_PROMPT
from .agent.review import SYSTEM_PROMPT
from .owner import OwnerError, acting_as, resolve_user

READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False,
                            idempotentHint=True, openWorldHint=False)

INSTRUCTIONS = (
    "FinDisci tracks one person's spending in India against money rules they set "
    "themselves (monthly limits per category). Amounts are rupee strings. Quote figures "
    "exactly as the tools return them and don't do arithmetic of your own."
)


def build_server(app, user: str | None = None) -> MCPServer:
    """Make an MCP server whose tools read ``user``'s data from ``app``'s database.

    ``user`` is a username; without it, ``FINDISCI_USER`` or the only account.
    It's looked up on every call, so a switched-off account stops answering.
    """
    server = MCPServer(name="findisci", title="FinDisci", instructions=INSTRUCTIONS,
                       version="2.0.0-m4")

    def run(fn, *args):
        # Each call gets its own app context, so it uses the app's database
        # session and gives it back afterwards.
        # A ToolInputError becomes a ToolError, so the client sees what was wrong
        # with its input (any other exception shows only a generic message).
        with app.app_context():
            try:
                owner = resolve_user(user)
            except OwnerError as exc:
                raise ToolError(str(exc)) from exc
            with acting_as(owner):
                try:
                    return fn(*args)
                except data.ToolInputError as exc:
                    raise ToolError(str(exc)) from exc

    @server.tool(annotations=READ_ONLY)
    def get_spending_summary(start_date: str, end_date: str) -> dict:
        """Money in, money out and net spending per category between two dates (YYYY-MM-DD, both included). Refunds are netted against their category."""
        return run(data.spending_summary, start_date, end_date)

    @server.tool(annotations=READ_ONLY)
    def get_transactions(start_date: str, end_date: str, category: str | None = None,
                         limit: int | None = None) -> dict:
        """Transactions between two dates (YYYY-MM-DD), newest first. Optionally one category; limit 1 to 200, default 50."""
        return run(data.get_transactions, start_date, end_date, category, limit)

    @server.tool(annotations=READ_ONLY)
    def get_rule_status(month: str, as_of: str | None = None) -> dict:
        """Every money rule for a month (YYYY-MM): limit, spent, remaining, over_by, days left and status. With as_of (YYYY-MM-DD), spending counts only up to that day, as it stood then; without it, the whole month counts."""
        return run(data.rule_status, month, as_of)

    @server.tool(annotations=READ_ONLY)
    def list_categories() -> dict:
        """The names of all spending categories."""
        return run(data.list_categories)

    @server.tool(annotations=READ_ONLY)
    def get_cooling_off_list() -> dict:
        """Planned purchases waiting out their cooling-off period: name, amount, category, when added and whether the wait is over."""
        return run(data.cooling_off_list)

    @server.tool(annotations=READ_ONLY)
    def list_goals() -> dict:
        """Savings goals with target, saved so far and left to save."""
        return run(data.list_goals)

    @server.tool(annotations=READ_ONLY)
    def what_if_spend(amount: str, on_date: str, category: str | None = None) -> dict:
        """What spending an amount (rupees, e.g. "12000") on a day (YYYY-MM-DD) would do to that month: for each rule on the category, spent so far and after, remaining, over_by_after, status before and after, would_break and daily allowance; plus the month's money in and out, left_from_income before and after, the cooling-off list total and what's left to save. Use it for "can I afford" questions instead of doing the sums."""
        return run(data.what_if_spend, amount, category, on_date)

    @server.tool(annotations=READ_ONLY)
    def get_monthly_history(end_month: str, months: int | None = None, category: str | None = None) -> dict:
        """Money in, money out and optionally one category's net spending for each month up to end_month (YYYY-MM), oldest first, with averages over months that have data. months is 1 to 12, default 3."""
        return run(data.monthly_history, end_month, months, category)

    @server.tool(annotations=READ_ONLY)
    def get_nudges(include_dismissed: bool = False, limit: int | None = None) -> dict:
        """Nudges FinDisci has already shown: open ones first, most important first, each with the day it was said, its kind, message and whether it was dismissed. limit is 1 to 50, default 10. Messages quote figures as they were then; call get_rule_status for current ones."""
        return run(data.list_nudges, include_dismissed, limit)

    @server.prompt(title="Ask the FinDisci adviser")
    def adviser(question: str) -> str:
        """Ask a question about your money, answered with a plan, the data tools and step-by-step reasoning."""
        return (f"{ADVISER_PROMPT}\nToday is {date.today().isoformat()}. My question: {question}\n\n"
                "There are no make_plan, update_plan or submit_answer tools here. Instead, write your "
                "plan as a short numbered list first, then call the data tools, then give the answer, "
                "the reasoning steps and any caveats as text.")

    @server.prompt(title="Weekly money review")
    def weekly_review(week_start: str) -> str:
        """Ask the assistant for a FinDisci weekly review of the week starting week_start (a Monday, YYYY-MM-DD)."""
        start, end = data.week_bounds(data._parse_date(week_start, "week_start"))
        return (f"{SYSTEM_PROMPT}\nWrite my weekly review for {start} (Monday) to {end} (Sunday). "
                "Instead of calling submit_review, reply with the review as text, and leave out speak_up.")

    return server


def main(argv=None):
    from . import create_app

    parser = argparse.ArgumentParser(prog="python -m findisci.mcp_server",
                                     description="FinDisci's read-only tools over MCP (stdio).")
    parser.add_argument("--user", metavar="NAME", default=None,
                        help="Whose data to answer about. Default: $FINDISCI_USER, else the only account.")
    args = parser.parse_args(argv)
    build_server(create_app(), user=args.user).run("stdio")


if __name__ == "__main__":
    main()
