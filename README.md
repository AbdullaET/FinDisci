# FinDisci

FinDisci helps you keep the money promises you make to yourself. You import your
bank statement, set a plain rule such as "eating out up to ₹4,000 a month", and
see how the month is going against it.

This is v2, milestone 1: **one money rule tracked against a month of your own
bank statement.** The weekly review agent, nudges and email parsing come in later
milestones.

## What it does now

- **Imports a bank statement CSV**, from the Import page or the command line.
  It finds the header row by name, so account details above it are fine, and it
  never adds the same transaction twice, even if you import the same file again
  or two statements overlap.
- **Categorizes each transaction**: keyword rules first (SWIGGY → Eating out,
  BLINKIT → Groceries and so on, editable on the Categories page), and when you
  change a category on the Transactions page, FinDisci remembers it for that
  merchant, for past transactions and future imports.
- **Tracks money rules**: a monthly limit on a category. The dashboard shows what
  you've spent, the limit, what's left, days left in the month and how much you
  can spend per day from here. Refunds come off what you spent.
- **Quick add** for cash, with the date you choose.
- Keeps v1's **savings goals** and **CSV export**.

## Run it locally

You need Python 3.11 or newer.

```bash
python3 -m venv venv
source venv/bin/activate            # on Windows: venv\Scripts\activate
pip install -r requirements.txt
./run.sh                            # or: flask --app findisci setup && flask --app findisci run --port 5001
```

Open http://127.0.0.1:5001. `flask setup` creates the database in `instance/`
(or upgrades it) and adds the default categories; it is safe to run every time.

To try it without your own data, import the synthetic sample:

```bash
flask --app findisci import-statement samples/sample_statement.csv
```

Then open the dashboard, add a rule for Eating out with a ₹4,000 limit, and pick
November 2026.

## Import your own statement

Download a statement from your bank's site as **CSV** (if it only offers Excel,
open it and save as CSV). Upload it on the Import page, or run:

```bash
flask --app findisci import-statement path/to/statement.csv
```

FinDisci reads these layouts:

- separate withdrawal and deposit columns (`Withdrawal Amt.` / `Deposit Amt.`,
  or `Debit` / `Credit`)
- one `Amount` column with a `Dr/Cr` column
- one signed `Amount` column, where negative means money out

Dates are read day first (`25/12/2026`, `25/12/26`, `25-Dec-2026`) or as
`2026-12-25`. If your bank's file isn't recognized, the error says what it was
looking for.

**Keep real statements out of git.** Put them in a `statements/` folder, which is
ignored, or anywhere outside the repo. The database lives in `instance/`, which is
ignored too.

## Bring over your v1 data

```bash
flask --app findisci import-v1 finance.db
```

This reads v1's `finance.db` without changing it and copies your expenses and
goals. Running it twice copies nothing new.

## Tests

```bash
pip install -r requirements-dev.txt
python -m pytest
```

GitHub Actions runs the same tests on every push and pull request.

## Layout

```
findisci/
  __init__.py        app factory (create_app)
  models.py          SQLAlchemy models; money is stored as whole paise
  money.py           paise <-> Decimal, ₹ formatting with Indian grouping
  ingest/            statement parsing (plain Python) and import with de-duplication
  categorize.py      merchant extraction, keyword and merchant rules
  rules.py           rules engine: all money math happens here and in SQL
  blueprints/        pages: dashboard, transactions, import, rules, categories, goals
  templates/         Jinja + Bootstrap
  cli.py             flask setup / import-statement / import-v1
migrations/          Alembic migrations (Flask-Migrate)
samples/             synthetic statement for trying it out and for tests
tests/               pytest
```

After changing a model, create a migration with
`flask --app findisci db migrate -m "what changed"` and apply it with
`flask --app findisci db upgrade`.
