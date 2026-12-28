"""Command-line commands: ``flask --app findisci <command>``."""

import os
import sqlite3
from datetime import date

import click
from flask_migrate import upgrade

from .categorize import get_or_create_category, extract_merchant
from .extensions import db
from .ingest.csv_statement import StatementFormatError, decode_bytes
from .ingest.service import import_statement_text
from .models import DEBIT, SOURCE_MANUAL, Goal, ImportBatch, Transaction
from .money import to_paise
from .seed import seed_defaults


def register_cli(app):
    @app.cli.command("setup")
    def setup_command():
        """Create or upgrade the database and add default categories."""
        upgrade()
        added = seed_defaults()
        click.echo(f"Database ready. Added {added} default categories and keywords.")
        from .models import User

        if User.query.first() is None:
            click.echo("No one can sign in yet. Make the first account with:\n"
                       "  flask --app findisci create-user yourname")

    @app.cli.command("create-user")
    @click.argument("username")
    @click.option("--role", type=click.Choice(["admin", "editor", "viewer"]), default="admin",
                  show_default=True, help="What the user can do.")
    @click.password_option("--password", prompt="Password (at least 10 characters)",
                           help="Leave out to be asked; it is never echoed.")
    def create_user_command(username, role, password):
        """Add someone who can sign in to the web app. The first one is usually an admin."""
        from .auth import AuthError, create_user

        try:
            user = create_user(username, password, role)
        except AuthError as exc:
            raise click.ClickException(str(exc)) from exc
        click.echo(f"Added {user.username} ({user.role}). They can sign in now.")

    @app.cli.command("set-password")
    @click.argument("username")
    @click.password_option("--password", prompt="New password (at least 10 characters)",
                           help="Leave out to be asked; it is never echoed.")
    def set_password_command(username, password):
        """Set a new password, for example if you've forgotten yours. Also unlocks the account."""
        from .auth import AuthError, set_password
        from .models import User

        user = User.query.filter_by(username=username.strip().lower()).first()
        if user is None:
            raise click.ClickException(f"There is no user called {username}.")
        try:
            set_password(user, password)
        except AuthError as exc:
            raise click.ClickException(str(exc)) from exc
        db.session.commit()
        click.echo(f"New password set for {user.username}. They've been signed out everywhere.")

    @app.cli.command("list-users")
    def list_users_command():
        """Show who can sign in."""
        from .models import User

        users = User.query.order_by(User.username).all()
        if not users:
            click.echo("No users yet. Add one with: flask --app findisci create-user yourname")
        for user in users:
            state = "" if user.active else "  (switched off)"
            click.echo(f"{user.username:<24} {user.role:<7}{state}")

    @app.cli.command("import-statement")
    @click.argument("path", type=click.Path(exists=True, dir_okay=False))
    def import_statement_command(path):
        """Import a bank statement CSV file."""
        with open(path, "rb") as fh:
            text = decode_bytes(fh.read())
        try:
            result = import_statement_text(text, os.path.basename(path))
        except StatementFormatError as exc:
            raise click.ClickException(str(exc)) from exc
        click.echo(
            f"Imported {result.added} transactions "
            f"({result.duplicates} already there, {result.skipped_lines} lines skipped)."
        )
        from .nudges import check as check_nudges

        for nudge in check_nudges().created:
            click.echo(f"Nudge: {nudge.message}")

    @app.cli.command("weekly-review")
    @click.option("--week", "week", default=None,
                  help="Any day in the week to review, YYYY-MM-DD. Default: the last full week with data.")
    @click.option("--model", default=None, help="Claude model ID. Default: $FINDISCI_MODEL or claude-opus-5-6.")
    def weekly_review_command(week, model):
        """Have the agent write a review of one Monday-to-Sunday week."""
        from .agent.data import default_review_week, week_bounds
        from .agent.review import ReviewError, save_review, write_weekly_review

        try:
            day = date.fromisoformat(week) if week else default_review_week()
        except ValueError as exc:
            raise click.ClickException("--week must be a date written YYYY-MM-DD.") from exc
        monday, sunday = week_bounds(day)
        click.echo(f"Reviewing {monday} to {sunday}...")
        try:
            draft = write_weekly_review(monday, model=model)
        except ReviewError as exc:
            raise click.ClickException(str(exc)) from exc
        save_review(draft)
        click.echo("")
        click.echo(draft.summary)
        for label, items in (("Held", draft.rules_held), ("Slipped", draft.rules_slipped)):
            for item in items:
                click.echo(f"  {label}: {item['rule']}: {item['note']}")
        click.echo(f"\nSuggestion: {draft.suggestion}")
        if draft.unbacked_amounts:
            click.echo("Not from your data, don't rely on: " + ", ".join(draft.unbacked_amounts))
        click.echo(f"\n{len(draft.tool_log)} tool calls. Saved; see the Weekly review page.")

    @app.cli.command("ask")
    @click.argument("question")
    @click.option("--as-of", "as_of", default=None,
                  help="The day to treat as today, YYYY-MM-DD. Default: today, or your newest "
                       "transaction's day if your data ends before this month.")
    @click.option("--follow-up", "conversation_id", type=int, default=None,
                  help="Continue this conversation (its number is printed after each answer).")
    @click.option("--model", default=None, help="Claude model ID. Default: $FINDISCI_MODEL or claude-opus-5-6.")
    def ask_command(question, as_of, conversation_id, model):
        """Ask the adviser a question about your money."""
        from .agent.adviser import (VERDICT_LABELS, AdviserError, ask, plan_as_text,
                                    save_answer, tool_log_lines)
        from .models import AdviserConversation

        conversation = None
        if conversation_id is not None:
            conversation = db.session.get(AdviserConversation, conversation_id)
            if conversation is None:
                raise click.ClickException(f"There is no conversation {conversation_id}.")
        try:
            day = date.fromisoformat(as_of) if as_of else None
        except ValueError as exc:
            raise click.ClickException("--as-of must be a date written YYYY-MM-DD.") from exc
        click.echo("Thinking it through...")
        try:
            answer = ask(question, earlier_turns=conversation.turns if conversation else (),
                         model=model, as_of=day)
        except AdviserError as exc:
            raise click.ClickException(str(exc)) from exc
        turn = save_answer(answer, conversation)

        click.echo(f"\nPlan ({answer.goal}):")
        click.echo(plan_as_text(answer.plan))
        click.echo("\nTool calls:")
        for line in tool_log_lines(answer.tool_log):
            click.echo(f"  {line}")
        click.echo(f"\n{VERDICT_LABELS.get(answer.verdict, answer.verdict)}. {answer.answer}")
        if answer.reasoning:
            click.echo("\nHow I worked it out:")
            for i, step in enumerate(answer.reasoning, 1):
                click.echo(f"  {i}. {step}")
        for caveat in answer.caveats:
            click.echo(f"  Note: {caveat}")
        if answer.unbacked_amounts:
            click.echo("Not from your data, don't rely on: " + ", ".join(answer.unbacked_amounts))
        if answer.follow_ups:
            click.echo("\nYou could ask next: " + " | ".join(answer.follow_ups))
        click.echo(f"\nSaved as conversation {turn.conversation_id}. "
                   f"Follow up with --follow-up {turn.conversation_id}.")

    @app.cli.command("scheduled-run")
    @click.option("--now", "now", default=None,
                  help="Pretend it's this local time, YYYY-MM-DDTHH:MM, to try the schedule on old data.")
    @click.option("--job", "only", multiple=True, type=click.Choice(["nudges", "weekly_review"]),
                  help="Run only this job. Repeat for more. Default: every job.")
    def scheduled_run_command(now, only):
        """Run every scheduled job that has work due, once. Point cron or Task Scheduler at this."""
        from datetime import datetime

        from .scheduler import FAILED, run_due_jobs

        try:
            moment = datetime.fromisoformat(now) if now else None
        except ValueError as exc:
            raise click.ClickException("--now must look like 2026-11-24T09:00.") from exc
        results = run_due_jobs(now=moment, only=list(only) or None)
        for result in results:
            click.echo(result.line())
        if any(r.outcome == FAILED for r in results):
            raise SystemExit(1)

    @app.cli.command("scheduler")
    @click.option("--every", "every", default=15.0, show_default=True, type=click.FloatRange(min=1),
                  help="Minutes between checks.")
    def scheduler_command(every):
        """Keep running scheduled jobs every few minutes until you press Ctrl+C."""
        from .scheduler import run_forever

        click.echo(f"FinDisci scheduler: checking every {every:g} minutes. Ctrl+C to stop.")
        try:
            run_forever(every, echo=click.echo)
        except KeyboardInterrupt:
            click.echo("Stopped.")

    @app.cli.command("import-v1")
    @click.argument("path", type=click.Path(exists=True, dir_okay=False))
    def import_v1_command(path):
        """Copy expenses and goals from a v1 finance.db file."""
        added, goals = import_v1_database(path)
        click.echo(f"Copied {added} expenses and {goals} goals from v1.")


def import_v1_database(path: str):
    """Read v1's SQLite file (read-only) and copy its expenses and goals."""
    uri = f"file:{os.path.abspath(path)}?mode=ro"
    source = sqlite3.connect(uri, uri=True)
    source.row_factory = sqlite3.Row
    try:
        tables = {r[0] for r in source.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        expenses = source.execute("SELECT * FROM expenses").fetchall() if "expenses" in tables else []
        goals = source.execute("SELECT * FROM goals").fetchall() if "goals" in tables else []
    finally:
        source.close()

    batch = ImportBatch(filename=f"v1:{os.path.basename(path)}")
    db.session.add(batch)
    added = duplicates = 0
    for row in expenses:
        fingerprint = f"v1-{row['id']}"
        if Transaction.query.filter_by(fingerprint=fingerprint).first():
            duplicates += 1
            continue
        paise = to_paise(row["amount"])
        if paise <= 0:
            continue
        db.session.add(Transaction(
            date=date.fromisoformat(row["date"]), description=row["description"],
            merchant=extract_merchant(row["description"]), amount_paise=paise,
            direction=DEBIT, category=get_or_create_category(row["category"]),
            category_source=SOURCE_MANUAL, source="v1", fingerprint=fingerprint,
            import_batch=batch,
        ))
        added += 1
    copied_goals = 0
    for row in goals:
        if Goal.query.filter_by(name=row["goal_name"]).first():
            continue  # already copied on an earlier run
        copied_goals += 1
        db.session.add(Goal(name=row["goal_name"], target_paise=to_paise(row["target_amount"]),
                            saved_paise=to_paise(row["current_saved"])))
    batch.added, batch.duplicates = added, duplicates
    db.session.commit()
    return added, copied_goals
