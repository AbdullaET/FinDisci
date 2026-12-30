# How FinDisci's agent pieces work

Milestone 2 added two things that both read your FinDisci data:

1. **A weekly review agent** that calls tools to look at a week of spending and
   writes a short review with one suggestion. This is where you see **tool
   calling** up close.
2. **An MCP server** that offers the same read-only tools to any MCP client,
   such as Claude Desktop or Claude Code, so you can ask Claude about your money
   in plain words.

Both sit on one module, `findisci/agent/data.py`, so they always agree on the
numbers.

Milestone 3 lets FinDisci work on its own: **scheduled runs** (Part 3) and
**deciding when to speak up** (Part 4).

Milestone 4 adds the **adviser** (Part 5): you ask a question in plain words and
an agent plans how to answer it, calls several tools and explains its answer step
by step.

```
                       findisci/agent/data.py   (read-only questions, all the numbers)
                          ^                ^
                          |                |
   findisci/agent/tools.py                  findisci/mcp_server.py
   (tool schemas + run_tool)                (same questions as MCP tools)
          ^                                          ^
          |                                          |
   findisci/agent/review.py                  Claude Desktop / Claude Code /
   (the tool-calling loop)                   scripts/try_mcp.py
   findisci/agent/adviser.py
   (plan, act, explain)
          ^
          |
   Weekly review and Adviser pages  /  flask weekly-review, flask ask
```

`findisci/agent/llm.py` holds what both agents share: the client, the request,
and the check for invented figures.

## The ground rule

Numbers come from the database and the rules engine, never from the model. Three
things enforce that:

- The tools return exact rupee strings (`"3232.00"`) and every derived figure the
  review needs (`remaining`, `over_by`, `days_left`), so the model has nothing to
  calculate.
- The system prompt tells the model to copy figures exactly and to do no
  arithmetic.
- After the review is written, `unbacked_amounts()` in `llm.py` checks every
  `₹` amount in it against the numbers that appeared in tool results. Anything
  that didn't is shown in red on the review card. This is a cheap, honest check:
  it can't prove a sentence is true, but it catches invented totals.

Nothing in the agent layer writes to transactions, rules or goals. The only rows
it saves are the review itself and, when scheduled, a nudge saying it's ready. Accepting a suggestion records your decision; you
change the rule yourself on the Money rules page.

## Part 1: tool calling, step by step

Open `findisci/agent/tools.py` and `findisci/agent/review.py` side by side.

### 1. Describe the tools

A tool is a name, a description and a JSON Schema for its input:

```python
{
    "name": "get_rule_status",
    "description": "Every money rule for one month: limit, spent, remaining, ...",
    "input_schema": {
        "type": "object",
        "properties": {
            "month": {"type": "string", "description": "The month, written YYYY-MM."},
            "as_of": {"type": ["string", "null"], "description": "Count spending up to this day ..."},
        },
        "required": ["month", "as_of"],
        "additionalProperties": False,
    },
    "strict": True,
}
```

The model never sees your Python code. It decides what to call from the
description, so descriptions say *when* a tool is useful, not just what it
returns. `strict: True` makes the API hold the model's input to the schema. Strict
schemas list every property as required; an optional input is written as
`"type": ["string", "null"]` and the model passes `null`.

### 2. Send the request

`_call_model()` sends the system prompt, the conversation so far and the tool
list:

```python
client.beta.messages.create(
    model=model, max_tokens=16000, system=SYSTEM_PROMPT,
    tools=TOOLS, messages=messages,
    output_config={"effort": "medium"},
    betas=["server-side-fallback-2026-07-01"], fallbacks="default",
)
```

`fallbacks="default"` means that if the model declines a request, the API
retries it on a fallback model inside the same call. It's on the `beta` client
because that parameter is a beta feature.

### 3. Read `stop_reason`

The response says why the model stopped:

| `stop_reason` | Meaning | What the loop does |
|---|---|---|
| `tool_use` | It wants one or more tools run | Run them and send the results back |
| `end_turn` | It answered in plain text | Ask once more for `submit_review`, then give up |
| `refusal` | It declined | Stop with a message |
| anything else (`max_tokens`, ...) | It was cut off | Stop without running half-made calls |

### 4. Run the tools and send results back

The response content holds `tool_use` blocks like:

```json
{"type": "tool_use", "id": "toolu_01A...", "name": "get_rule_status",
 "input": {"month": "2026-11", "as_of": "2026-11-22"}}
```

The loop appends the assistant's whole response to `messages`, runs each tool
with `run_tool()`, and sends **all** the results back in **one** user message,
each matched by `tool_use_id`:

```json
{"role": "user", "content": [
  {"type": "tool_result", "tool_use_id": "toolu_01A...", "content": "{\"rules\": [...]}"}
]}
```

If a tool fails (say the model wrote `"Nov 2026"` for a month), the result goes
back with `"is_error": true` and the error text, and the model usually fixes its
input on the next turn. `test_tool_errors_go_back_and_the_model_can_retry` shows
this.

### 5. Finish with a tool

The review ends when the model calls `submit_review`, a tool whose input *is*
the finished review (summary, rules held, rules slipped, one suggestion). Using
a tool for the answer gives you structured fields instead of text to parse.
Current Claude models can't be forced to call a tool (`tool_choice` "any" or
"tool" is refused), so the prompt asks for it and the loop nudges once if the
model answers in plain text.

The loop stops after 12 rounds, so a confused model can't run up a bill.

### Why a hand-written loop

The Anthropic SDK has a tool runner (`client.beta.messages.tool_runner`) that
does steps 2 to 4 for you, and Anthropic's Managed Agents can host the whole
loop. Both are good later. Writing the loop once by hand is the clearest way to
see what they do for you, which is the point of this milestone.

### Testing without spending money

`tests/fake_anthropic.py` is a fake client that plays back scripted responses
and records every request. The agent tests use it to check the loop: that
results go back with the right ids, that errors come back as errors, that
invented figures are flagged. No test calls the real API.

## Part 2: the MCP server

MCP (Model Context Protocol) is a standard for AI apps to discover and call
tools that live in another program. The app (an MCP *client*, like Claude
Desktop) starts your server, asks it which tools it has, and calls them when
the model wants to. Compared with Part 1, the client now runs the loop and the
model; your server only answers tool calls.

`findisci/mcp_server.py` builds the server with the official Python MCP SDK:

```python
server = MCPServer(name="findisci", instructions=INSTRUCTIONS)

@server.tool(annotations=READ_ONLY)
def get_rule_status(month: str, as_of: str | None = None) -> dict:
    """Every money rule for a month ..."""
    return run(data.rule_status, month, as_of)
```

The SDK builds each tool's JSON Schema from the type hints and uses the
docstring as the description: the same information you wrote by hand in Part 1.
`readOnlyHint=True` tells clients these tools change nothing. Errors from bad
input are raised as `ToolError`, so the client sees the reason.

The server also offers a **prompt**, `weekly_review`. In Claude Desktop it shows
up as a ready-made request you can pick, using the same instructions as the
review agent.

### Try the protocol on its own

With some data imported (the sample statement is enough):

```bash
python scripts/try_mcp.py 2026-11
```

This starts the server as a subprocess, does the MCP handshake over
stdin/stdout, lists the tools and calls `get_rule_status`. No model involved.

### Use it from Claude Code

From the repo folder, with your virtual environment's Python:

```bash
claude mcp add findisci -- "$(pwd)/venv/bin/python" -m findisci.mcp_server
```

Then ask Claude Code something like "How did my eating out rule do in November
2026?" and approve the tool calls it asks to make.

### Use it from Claude Desktop

Add this to Claude Desktop's `claude_desktop_config.json` (Claude Desktop opens
it from its Developer settings), with your own paths, then restart Claude Desktop:

```json
{
  "mcpServers": {
    "findisci": {
      "command": "/full/path/to/FinDisci/venv/bin/python",
      "args": ["-m", "findisci.mcp_server"],
      "env": {"PYTHONPATH": "/full/path/to/FinDisci"}
    }
  }
}
```

On Windows the command is `C:\\path\\to\\FinDisci\\venv\\Scripts\\python.exe`.
The server reads the same database as the web app (`instance/findisci.db`).

The server answers about one person's data. With only one account it uses
that one. With more, name whose data it is: add `"--user", "yourname"` after
`"findisci.mcp_server"` in `args` (or `-- ... -m findisci.mcp_server --user yourname`
for Claude Code), or set `FINDISCI_USER`. Until it knows, every tool says so
instead of answering.

Your figures go to Anthropic when Claude reads them through these tools, the
same as when the review agent runs.

The MCP server doesn't use the web app's sign-in. It only talks over stdin and
stdout to the MCP client that started it on your own computer, it opens no
network port, and every tool is read-only. Whoever can start it can already
read the database file, so the protection is the same as for the file itself.
Don't expose it over HTTP without adding authentication first.

## Part 3: running an agent on a schedule

An agent you start by hand has you watching. A scheduled one runs at 3 a.m. with
nobody there, so it needs a few habits that a button doesn't. They're all in
`findisci/scheduler.py`.

### Ask "what's due?", not "what time is it?"

`flask scheduled-run` doesn't check whether it's exactly Monday 08:00. Each job
works out which period it owes work for:

```python
def review_week_for(now):
    # last Monday-to-Sunday week, once Monday 08:00 has passed;
    # before that, the week before it
```

So it doesn't matter whether you run it every 15 minutes, every hour, or once
when your laptop wakes up on Monday afternoon: the review still gets written
once, as soon as it can be. After a few weeks off, only the latest week is
reviewed, not every week you missed.

### Do each period's work exactly once

Every run is recorded in the `job_runs` table under a period key, such as
`2026-W47` for the review of 16 to 22 November or `2026-11-24T09` for an hour's
nudge check. Each person's jobs run separately on their own data (see
`findisci/owner.py`), so the table has a unique constraint on
`(user_id, job, period_key)`:

```python
def claim(job, period_key, now):
    db.session.add(JobRun(job=job, period_key=period_key, status="running", ...))
    try:
        db.session.commit()      # we got it: do the work
        return run
    except IntegrityError:        # someone already has a row for this period
        ...                       # done, still running, or failed and retryable?
```

The database decides who does the work, so running the scheduler from cron and a
terminal at the same time can't produce two reviews.

### Fail safely

- A failed run is retried after an hour, at most three times. A wrong API key
  can't run up a bill all night.
- A run that is still marked `running` after an hour crashed, and may be taken
  over.
- If a job can't run *yet* (no transactions for the week, no API credentials),
  it says why and records nothing, so it runs as soon as it can.
- One job failing doesn't stop the others, and every outcome is printed and
  shown on the Nudges page.

### Test with a pretend clock

Every job takes `now`. The tests pass fixed times, and so can you:

```bash
flask --app findisci scheduled-run --now 2026-11-24T09:00
```

`tests/test_scheduler.py` walks through the cases: due and not yet due, done
once, retried, given up on.

## Part 4: deciding when to speak up

A scheduled agent can talk whenever it likes, which is exactly the problem: an
assistant that talks too much gets ignored. `findisci/nudges.py` splits the
decision in two.

**Is it worth saying at all?** Plain checks on exact figures from the rules
engine:

| Situation | Nudge? | Why |
|---|---|---|
| A rule is close (80%+) or over this month | Yes | You can still act on it |
| A rule ended last month over its limit | Yes, if the rule existed then | News; a rule you made today says nothing about November |
| A rule ended last month close but under | No | It held |
| Something on the cooling-off list has waited long enough | Yes | You asked to be reminded |
| A scheduled weekly review is ready | Only if it matters (below) | A quiet week can wait on its page |

**Is now the time?**

- **Never twice.** Each nudge has a `dedupe_key`, such as
  `rule:3:2026-11:broken`, which is unique in the database.
- **Most important first.** Over the limit, then close, then the cooling-off
  list, then a review.
- **At most three a day.** The rest wait for the next run, and are checked
  again, so one that stopped being true (you dropped the item) is never said.
- **Newer news replaces older.** Going over the limit dismisses the "close"
  nudge for the same month.

None of this uses a model. Thresholds, dedupe keys and caps are cheap,
predictable and testable, so they belong in code, and the nudge text uses only
figures from the rules engine.

### Where the model's judgement comes in

The weekly review now has one more field, `speak_up`:

```python
"speak_up": {"type": "boolean",
             "description": "True if something this week needs the person's attention now ..."}
```

The model has read the whole week, so it's a good judge of whether the week is
worth interrupting you for. But it doesn't get the last word. In
`job_weekly_review`:

```python
broke = rule_broke_in_week(monday, sunday)   # rules engine, not the model
if draft.speak_up or broke:
    nudges.speak_up([Candidate(kind="weekly_review", ...)], now)
```

**The model proposes, code decides.** If the model thinks a quiet week is worth
a nudge, fine. If it misses a broken rule, the code nudges anyway. And the nudge
itself goes through the same dedupe and daily cap as every other. The nudge text
is fixed wording, never the model's: the review page is where its words live,
next to the check for invented figures.

## Part 5: an agent that plans

The weekly review always does the same job, so its loop just calls tools until
it hands in a review. An adviser question can be anything: "Can I afford a
₹12,000 phone this month?", "Is this a normal month for eating out?", "What
should I cut to keep my rules?". Each needs a different path through the data.
A model can find that path by itself, but then you can't see it, check it, or
stop it wandering. `findisci/agent/adviser.py` makes the path explicit, in three
stages.

### 1. Plan first, in a tool

The first call must be `make_plan`: the question restated as a goal and two to
five steps, each naming the tools it expects to use:

```json
{"goal": "Check whether a ₹12,000 phone fits this month.",
 "steps": [
   {"step": "See what ₹12,000 does to the month and any Shopping rule", "tools": ["what_if_spend"]},
   {"step": "Check whether this month's spending is typical", "tools": ["get_monthly_history"]},
   {"step": "Look at what's already waiting on the cooling-off list", "tools": ["get_cooling_off_list"]}
 ]}
```

Writing the plan as a tool call, not prose, gives you structured steps you can
store, show and check. And code holds the model to it: **any data tool called
before `make_plan` comes back as an error** saying to plan first. A plan that
names a tool that doesn't exist is refused too.

### 2. Act, in parallel where it can

The model then calls the data tools. Steps that don't depend on each other go
out in the same turn: one assistant message with several `tool_use` blocks, whose
results all go back in one user message, matched by id (the same rule as in Part
1, step 4). Asking for parallel calls in the prompt is enough; the API does the
rest.

After each turn it calls `update_plan` with every step marked `todo`, `done` or
`skipped`, and a one-line reason. This is where a plan earns its keep: when a
result surprises it (there's no rule on Shopping, this month has no transactions
yet), it changes the plan instead of ploughing on. The page shows how many times
the plan changed.

### 3. Explain, and only when the plan is finished

It finishes with `submit_answer`:

| Field | What it holds |
|---|---|
| `answer` | Two or three sentences, the answer first |
| `verdict` | `yes`, `no`, `yes_but` (works with a trade-off), `not_enough_data`, or `not_yes_no` |
| `reasoning` | Two to five steps showing how it got there, each quoting its figures |
| `caveats` | What the data can't see, such as cash or a statement not imported yet |
| `follow_ups` | Up to three questions you might ask next; the page shows them as buttons |

Code refuses the answer **while any plan step is still `todo`** (the error says
which), and **if no data tool succeeded**, so an answer can't skip its own plan
or rest on nothing. Then, as for the review, every `₹` amount in the answer,
reasoning and caveats is checked against the tool results. Amounts you wrote in
your question count as backed, so "a ₹12,000 phone" isn't flagged.

### New tools that do the sums

"Can I afford it?" is arithmetic: what's left after the spend, whether it breaks
a rule, what's typical. The ground rule says the model never does arithmetic, so
milestone 4 adds two tools that do it in code (`data.py`):

- **`what_if_spend(amount, category, on_date)`**: for each rule on the category,
  spent so far and after, remaining now and after, `over_by_after`,
  `status_after`, `would_break` and the daily allowance before and after; plus
  the month's money in and out so far, what's left of income before and after,
  the cooling-off list total and what's left to save for goals.
- **`get_monthly_history(end_month, months, category)`**: money in, money out and
  one category's spending per month, with averages over months that have data.

The general lesson: when a model keeps wanting to calculate something, give it a
tool that returns the calculated figure. It's cheaper than checking its maths.

### A tool for what FinDisci already flagged

`get_nudges(include_dismissed, limit)` lets the adviser answer "what should I pay
attention to?" from the nudges FinDisci has already shown (Part 4): open ones
first, most important first, each with the day it was said and whether it was
dismissed. It is a good example of keeping an agent's tools read-only. The nudge
*check* (`nudges.check`) saves new nudges, so the tool doesn't call it; it only
reads the `nudges` table, and a test checks that calling it leaves the database
unchanged. A nudge's message also quotes figures as they were on that day, so
the result carries a note telling the model to fetch today's figures with
`get_rule_status`. When a tool returns something that can go stale, say so in
the result itself, where the model will read it.

Like every tool here, it answers only about the signed-in person. Nudges belong
to a user, and `findisci/owner.py` adds `user_id = <signed-in user>` to every
query, so `list_nudges` needs no filter of its own. Its tests check that one
person's adviser never sees another person's nudges.

### A budget, and a warning before it runs out

A plan can grow, so code sets limits: at most 10 rounds and 16 data tool calls
per question. When two rounds are left, a short text block rides along with the
tool results: "Only 2 rounds left. Mark unfinished steps skipped and hand in
your answer next." A model told about its budget finishes gracefully instead of
being cut off mid-plan. After the limit, the person gets a plain message to ask
something narrower.

### Conversations

Each answer belongs to a conversation, so you can follow up ("what if I wait
until next month?"). Earlier questions and answers go to the model as plain
text turns before the new question. Only the final answers are replayed, not the
earlier tool calls, so a follow-up is a fresh run with context: the prompt tells
the model that earlier figures may be out of date and to fetch any figure it uses
again.

### Testing it

`tests/test_adviser_agent.py` drives the loop with the same fake client as the
review tests, one scripted case per rule: data tools refused before a plan, an
answer refused with steps still `todo`, the call budget, the two-rounds warning,
invented figures flagged, follow-ups carrying the conversation.

## Asking the adviser

With API credentials set up (see below), open **Adviser** in the web app and
ask, or pick one of the example questions. The **As of** day is the day the
adviser treats as today. It starts at today, or at your newest transaction's day
if your data ends before this month, so the sample statement works in December.

From the terminal:

```bash
flask --app findisci ask "Can I afford a ₹12,000 phone this month?" --as-of 2026-11-22
flask --app findisci ask "What if I wait until next month?" --follow-up 1
```

With more than one account, add `--user yourname` (or set `FINDISCI_USER`); the
same goes for `weekly-review` below.

The command prints the plan with each step's status, every tool call by round,
the answer and its reasoning. An answer is usually three to five requests to the
API, at most 10.

Over MCP, the server now also offers `what_if_spend`, `get_monthly_history`,
`get_nudges` and an `adviser` prompt. In Claude Desktop, pick **Ask the FinDisci adviser**, type
your question, and Claude plans in text, then calls the tools itself.

## Running the review agent

The agent calls the Anthropic API, so it needs credentials. Either:

```bash
ant auth login   # or set ANTHROPIC_API_KEY, ant CLI: https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart
```

Then, from the web app, open **Weekly review**, pick a day in the week and press
**Write the review**. Or from the terminal:

```bash
flask --app findisci weekly-review --week 2026-11-16
```

Without `--week` it reviews the last full week, or the week of your newest
transaction if your data is older than that.

The model defaults to `claude-opus-5-6`. Set `FINDISCI_MODEL` to use another,
for example `FINDISCI_MODEL=claude-opus-5-5`. Claude Opus 5.6 needs your
Anthropic organization to have 30-day data retention; with zero data retention,
use `claude-opus-5-5`.
Each review is a few requests to the API, at most 12.

## Running on a schedule

Each run of `flask --app findisci scheduled-run` does whatever is due and exits,
so any scheduler can call it. Once an hour is plenty. It runs the jobs for each
active account that has money data, one person at a time, and each printed line
starts with whose jobs it was; `--user NAME` runs just one person's. The weekly review needs
API credentials that the scheduled task can see: `ant auth login` for your
user, or `ANTHROPIC_API_KEY` set as a user environment variable. Without them
the review job waits and the nudge checks still run.

**Windows Task Scheduler**, from a Command Prompt, with your own path:

```bat
schtasks /Create /SC HOURLY /TN "FinDisci scheduled run" /TR "cmd /c cd /d C:\path\to\FinDisci && venv\Scripts\flask.exe --app findisci scheduled-run >> instance\scheduler.log 2>&1"
```

Remove it with `schtasks /Delete /TN "FinDisci scheduled run"`.

**cron** on Linux or macOS (`crontab -e`), at five past every hour:

```
5 * * * * cd /full/path/to/FinDisci && venv/bin/flask --app findisci scheduled-run >> instance/scheduler.log 2>&1
```

**Or keep a terminal open** while you work:

```bash
flask --app findisci scheduler --every 15
```

The Monday review hour is 08:00 local time; set `FINDISCI_REVIEW_HOUR` to change
it. The Nudges page shows recent runs, and `instance/scheduler.log` keeps the
printed lines.

## Where to go next

- The adviser's plan is a fixed list the model writes once and updates. A next
  step is letting it hand a step to a smaller, cheaper model (a sub-agent), or
  letting the weekly review ask the adviser a question of its own.
- A tool to *propose* a rule change that you confirm on the page would let the
  adviser act on its own advice without ever writing to your money.
- Ideas for later nudges: "at this pace you'll go over", a payday reminder to
  move money to savings. Each one is a new candidate in `nudges.py`, and the
  dedupe and cap rules come for free.
