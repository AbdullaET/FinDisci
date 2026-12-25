# How FinDisci's agent pieces work

Milestone 2 adds two things that both read your FinDisci data:

1. **A weekly review agent** that calls tools to look at a week of spending and
   writes a short review with one suggestion. This is where you see **tool
   calling** up close.
2. **An MCP server** that offers the same read-only tools to any MCP client,
   such as Claude Desktop or Claude Code, so you can ask Claude about your money
   in plain words.

Both sit on one module, `findisci/agent/data.py`, so they always agree on the
numbers.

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
          ^
          |
   Weekly review page  /  flask weekly-review
```

## The ground rule

Numbers come from the database and the rules engine, never from the model. Three
things enforce that:

- The tools return exact rupee strings (`"3232.00"`) and every derived figure the
  review needs (`remaining`, `over_by`, `days_left`), so the model has nothing to
  calculate.
- The system prompt tells the model to copy figures exactly and to do no
  arithmetic.
- After the review is written, `unbacked_amounts()` in `review.py` checks every
  `₹` amount in it against the numbers that appeared in tool results. Anything
  that didn't is shown in red on the review card. This is a cheap, honest check:
  it can't prove a sentence is true, but it catches invented totals.

Nothing in the agent layer writes to transactions, rules or goals. The only row
it saves is the review itself. Accepting a suggestion records your decision; you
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

Your figures go to Anthropic when Claude reads them through these tools, the
same as when the review agent runs.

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

## Where to go next

- Milestone 3 runs the review on a schedule and adds nudges, which raises the
  question of when an agent should speak up at all.
- Milestone 4 is the adviser chat: a multi-step agent that plans, calls several
  of these same tools and explains its answer.
