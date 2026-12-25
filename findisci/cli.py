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
