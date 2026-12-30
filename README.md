# FinDisci

FinDisci helps you keep the money promises you make to yourself. You import your
bank statement, set a plain rule such as "eating out up to ₹4,000 a month", and
see how the month is going against it.

This is v2, milestone 4: **the adviser chat**, on top of milestone 3's nudges,
cooling-off list and scheduled runs, milestone 2's weekly review agent and MCP
server, and milestone 1's money rules and statement import. FinDisci doubles as
a project for learning to build AI agents; [docs/agents.md](docs/agents.md)
explains how the agent pieces work.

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
- **Weekly review** (new in milestone 2): an AI agent looks at one week through
  read-only tools and writes a short review of which rules held and which
  slipped, with one suggestion you can accept or reject. Every rupee figure in it
  is checked against your data, and any figure that isn't is flagged. It needs
  Anthropic API credentials; see below.
- **MCP server** (new in milestone 2): the same read-only tools for Claude
  Desktop, Claude Code or any MCP client, so you can ask Claude about your money.
- **Nudges** (new in milestone 3): a short note on the dashboard when a rule is
  close to its limit or over it, when last month ended over a limit, or when
  something on your cooling-off list has waited long enough. Each is said once,
  the most important first, at most three a day.
- **Cooling-off list** (new in milestone 3): put something you want to buy on
  the list, choose how long to wait, and decide once the wait is over. Dropped
  items show what you kept.
- **Scheduled runs** (new in milestone 3): `flask scheduled-run`, run from cron
  or Windows Task Scheduler, checks for nudges every hour and has the agent write
  last week's review on Monday morning. The agent also says whether the week is
  worth a nudge; code always nudges if a rule broke.
- **Adviser** (new in milestone 4): ask a question such as "Can I afford a
  ₹12,000 phone this month?". An agent writes a plan, reads your data with
  several tools, and answers with a verdict, its reasoning step by step and what
  the data can't see. All the sums are done in code, every figure is checked,
  and you can ask follow-ups. From the page or `flask ask "..."`.

## Run it locally

You need Python 3.11 or newer.

```bash
python3 -m venv venv
source venv/bin/activate            # on Windows: venv\Scripts\activate
pip install -r requirements.txt
./run.sh                            # or: flask --app findisci setup && flask --app findisci run --port 5001
```

`flask setup` creates the database in `instance/` (or upgrades it) and adds the
default categories; it is safe to run every time.

Before the first sign-in, make your account in the same terminal. It asks for a
password (at least 10 characters) without showing it:

```bash
flask --app findisci create-user yourname
```

Then open http://127.0.0.1:5001 and sign in.

To try it without your own data, import the synthetic sample:

```bash
flask --app findisci import-statement samples/sample_statement.csv
```

Then open the dashboard, add a rule for Eating out with a ₹4,000 limit, and pick
November 2026.

## Signing in and who can do what

Every page, form and the CSV export need a signed-in user; only the sign-in page
is open. **Each person sees and changes only their own money data**: their
transactions and imports, money rules, goals, cooling-off list, nudges, weekly
reviews, adviser conversations and merchant fixes. That holds for admins too:
an admin manages who can sign in, not what's in other people's accounts. Their
**role** decides what they can do with their own data:

| Role | Can do |
|---|---|
| admin | everything with their own data, plus the **Users** page (add people, change roles, switch accounts off, set a new password) and the shared categories and keyword rules |
| editor | read and change their own money data, import statements, run the review and adviser |
| viewer | read their own data, change nothing (they can still change their own password) |

Categories and keyword rules are one list everyone shares, because a keyword
decides how everyone's next import is sorted, so only admins change them.
Fixing a transaction's category is your own: it changes your transactions from
that merchant and your future imports, nobody else's.

How it's enforced is in `findisci/owner.py`: every database query and write
goes through one check that limits it to the signed-in person's records, so a
new page is covered without anyone remembering to add a filter.

- Passwords are stored as salted scrypt hashes, never as text. Five wrong
  passwords in a row lock that account for 15 minutes.
- Changing a password, a role or switching an account off signs that person out
  on every device.
- "Keep me signed in" lasts 14 days; otherwise the sign-in ends when the browser
  closes.
- Every form carries a CSRF token, so another website can't submit FinDisci
  forms in your name.
- If you serve FinDisci over HTTPS, set `FINDISCI_SECURE_COOKIES=1` so the
  sign-in cookie is only sent over HTTPS.

From the command line:

```bash
flask --app findisci create-user priya --role viewer   # add someone
flask --app findisci set-password yourname             # forgotten password; also unlocks
flask --app findisci list-users
```

The command line, scheduled runs and the MCP server don't sign in. Commands
that read or change money data (`import-statement`, `import-v1`,
`weekly-review`, `ask`) take `--user NAME`, or `FINDISCI_USER`, to say whose
data it is; with only one account they use it without being told. They still
read the database file directly, so anyone who can run them on your computer
can already read everyone's data. Keep the `instance/` folder (database and
secret key) private.

### Upgrading from a version where everyone shared the data

`flask setup` runs the migration that gives every record an owner. Everything
that was already there goes to the first admin (the account you made with
`create-user`), or to the first account if there's no admin. If you upgrade
before making any account, the records wait without an owner, nobody sees
them, and `flask setup` and `create-user` remind you to hand them over:

```bash
flask --app findisci assign-unowned yourname
```

## Weekly review, adviser and the MCP server

The review agent calls the Anthropic API, so set up credentials in the terminal
that starts FinDisci:

```bash
ant auth login   # or set ANTHROPIC_API_KEY, ant CLI: https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart
```

Then open **Weekly review** in the app, or run:

```bash
flask --app findisci weekly-review --week 2026-11-16
```

Ask the adviser on the **Adviser** page, or:

```bash
flask --app findisci ask "Can I afford a ₹12,000 phone this month?"
```

The model is `claude-opus-5-6` unless you set `FINDISCI_MODEL`. To try the MCP
server without any model, run `python scripts/try_mcp.py 2026-11`. Setup for
Claude Desktop and Claude Code is in [docs/agents.md](docs/agents.md).

Never commit an API key. Keep it in your shell or in `ant auth login`.

## Scheduled runs

Run every job that has work due, once:

```bash
flask --app findisci scheduled-run
```

Run it every hour from cron or Windows Task Scheduler, or keep
`flask --app findisci scheduler` open in a terminal, which checks every 15
minutes. Setup for both is in [docs/agents.md](docs/agents.md#running-on-a-schedule).
The Nudges page lists what the scheduler did.

To try it on the sample data, pretend it's late November:

```bash
flask --app findisci scheduled-run --now 2026-11-24T09:00
```

With an Eating out rule at ₹4,000, that gives a "close to the limit" nudge, and
with API credentials it also writes the review of 16 to 22 November.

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

## Checking the adviser's answers

`evals/adviser/` is a test set for the adviser: 15 questions a person might ask
about the sample statement ("Can I afford a ₹1,500 dinner out this month?",
"Which of my rules need attention right now?", "Is anything on my cooling-off
list ready?", "How much did I spend on Swiggy?" and so on), each with the facts
a good answer must contain, worked out from the sample data. The questions and
their facts are in `evals/adviser/cases.py`.

Each question is asked against a throwaway database holding the sample
statement plus three rules (Eating out ₹4,000, Groceries ₹3,000, Shopping
₹2,000), two cooling-off items and a savings goal. Your own `instance/`
database is never touched.

Run it against the real model with your own credentials (it makes several API
calls per question, so it costs a little each run):

```bash
python -m evals.adviser                       # all questions
python -m evals.adviser --case afford_dinner  # one question (repeat --case for more)
python -m evals.adviser --list                # the questions and their ids
python -m evals.adviser --json results.json   # also save every answer
```

Or as tests, one per question, which `python -m pytest` otherwise skips:

```bash
FINDISCI_ADVISER_EVAL=1 python -m pytest -m adviser_live -v
```

`python -m evals.adviser --offline` needs no key: it replays a reference answer
for each question through the real adviser loop, to check the eval itself. The
normal test run does the same, and also works the expected figures out again
straight from the CSV.

**Reading the scores.** Each question gets a line like

```
FAIL  0.80  eating_out_status   verdict=not_yes_no
      missing: 9 days left
      contradicts the data: counts eating out after 22 November (₹4,202 is the whole month)
```

- The number is the share of required facts the answer contained, from 0 to 1.
- **missing** names a fact the answer left out.
- **contradicts the data** means the answer said something the data rules out:
  a verdict that can't be right (a "yes" to a dinner that breaks the rule), a
  figure known to be wrong (eating out without the Swiggy refund), or a claim
  such as "Groceries is over its limit".
- **unchecked figures** is a warning, not a failure: rupee amounts in the answer
  that no tool returned, usually a sum the model did itself.

A question passes when every fact is there and nothing contradicts the data.
The summary line gives how many passed and the average score. The model's
answers vary between runs, so run it a few times before reading much into a
single failure. The exit status is 0 when everything passed, 1 when something
failed and 2 when it couldn't run (for example, no credentials).

## Layout

```
findisci/
  __init__.py        app factory (create_app)
  auth.py            sign-in, password hashing, CSRF, and the one place access is decided
  owner.py           whose data it is: every query and write limited to one person's records
  models.py          SQLAlchemy models; money is stored as whole paise
  money.py           paise <-> Decimal, ₹ formatting with Indian grouping
  ingest/            statement parsing (plain Python) and import with de-duplication
  categorize.py      merchant extraction, keyword and merchant rules
  rules.py           rules engine: all money math happens here and in SQL
  nudges.py          when FinDisci speaks up: candidates, dedupe, priority, daily cap
  scheduler.py       scheduled jobs (nudges, weekly review), once per period, with retries
  agent/
    data.py          read-only questions for agents; the one source of their numbers
    tools.py         tool schemas the model sees, and run_tool
    llm.py           what the agents share: client, request, check for invented figures
    review.py        the weekly review agent's tool-calling loop
    adviser.py       the adviser: plan, act with several tools, explain
  mcp_server.py      the same questions as an MCP server (python -m findisci.mcp_server)
  blueprints/        pages: sign-in and account, dashboard, transactions, import, rules,
                     reviews, adviser, nudges, cooling-off list, categories, goals, users
  templates/         Jinja + Bootstrap
  static/app.css     design tokens (light and dark) and every style; no colours in templates
  static/vendor/     Bootstrap, Bootstrap Icons and Inter, served locally so the app works offline
  cli.py             flask setup / create-user / set-password / list-users / assign-unowned /
                     import-statement / import-v1 / weekly-review / ask / scheduled-run / scheduler
migrations/          Alembic migrations (Flask-Migrate)
evals/adviser/       the adviser's test set: questions, expected facts, scorer (python -m evals.adviser)
samples/             synthetic statement for trying it out and for tests
scripts/try_mcp.py   talks to the MCP server over stdio, no model needed
docs/agents.md       how tool calling, the MCP server, scheduled runs and the planning adviser work
tests/               pytest (the agent tests use a fake model, so they're offline and free;
                     tests/test_adviser_eval_live.py is the one exception, and only runs when asked)
```

After changing a model, create a migration with
`flask --app findisci db migrate -m "what changed"` and apply it with
`flask --app findisci db upgrade`.
