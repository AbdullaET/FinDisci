import sqlite3

from findisci.models import Goal, Transaction
from tests.conftest import SAMPLE


def test_import_statement_command(app, owner):
    runner = app.test_cli_runner()
    result = runner.invoke(args=["import-statement", "--user", "admin", str(SAMPLE)])
    assert result.exit_code == 0, result.output
    assert "Imported 25 transactions" in result.output
    result = runner.invoke(args=["import-statement", "--user", "admin", str(SAMPLE)])
    assert "Imported 0 transactions (25 already there" in result.output


def test_import_statement_command_bad_file(app, owner, tmp_path):
    bad = tmp_path / "bad.csv"
    bad.write_text("nothing useful\n")
    result = app.test_cli_runner().invoke(args=["import-statement", "--user", "admin", str(bad)])
    assert result.exit_code != 0
    assert "header row" in result.output


def test_import_v1_database(app, owner, tmp_path):
    v1 = tmp_path / "finance.db"
    con = sqlite3.connect(v1)
    con.executescript("""
        CREATE TABLE expenses (id INTEGER PRIMARY KEY, date TEXT, description TEXT, category TEXT, amount REAL);
        CREATE TABLE goals (id INTEGER PRIMARY KEY, goal_name TEXT, target_amount REAL, current_saved REAL);
        INSERT INTO expenses VALUES (1, '2026-12-20', 'Lunch', 'Food', 180.5);
        INSERT INTO expenses VALUES (2, '2026-12-21', 'Auto', 'Transport', 60);
        INSERT INTO goals VALUES (1, 'New laptop', 80000, 12000);
    """)
    con.commit()
    con.close()

    runner = app.test_cli_runner()
    result = runner.invoke(args=["import-v1", "--user", "admin", str(v1)])
    assert result.exit_code == 0, result.output
    assert "Copied 2 expenses and 1 goals" in result.output
    lunch = Transaction.query.filter_by(description="Lunch").one()
    assert (lunch.amount_paise, lunch.category.name, lunch.source) == (18050, "Food", "v1")
    assert Goal.query.one().saved_paise == 1200000

    again = runner.invoke(args=["import-v1", "--user", "admin", str(v1)])
    assert "Copied 0 expenses and 0 goals" in again.output
