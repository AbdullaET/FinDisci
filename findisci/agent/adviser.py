"""The adviser: a multi-step agent that plans, calls several tools and explains.

The weekly review (milestone 2) always does the same job, so its loop can just
call tools until it hands in a review. An adviser question can be anything:
"Can I afford a ₹12,000 phone this month?", "Is this a normal month for eating
out?", "What should I cut to keep my rules?". Each needs a different path
through the data, so this agent works in three stages:

1. **Plan.** Its first call must be ``make_plan``: the question in its own words
   and the steps it will take, each naming the tools it expects to use. Code
   refuses data tools until a plan exists.
2. **Act.** It calls the data tools, several at once when steps don't depend on
   each other, and keeps the plan honest with ``update_plan``: marking steps done
   or skipped, or changing the plan when a result surprises it (no rule on that
   category, no data for this month yet).
3. **Explain.** It finishes with ``submit_answer``: a direct answer, a verdict,
   the reasoning step by step with every figure copied from a tool result, and
   caveats. Code refuses the answer while any plan step is still ``todo``, or if
   no data tool succeeded.

Code also sets the budget: at most ``MAX_TURNS`` rounds and ``MAX_DATA_CALLS``
data tool calls, with a warning two rounds before the end. And, as for the
review, every rupee figure in the answer is checked against the tool results.

docs/agents.md, Part 5, walks through it.
"""

from dataclasses import dataclass, field
from datetime import date

from sqlalchemy import func

from . import llm
from .llm import AgentError, resolve_model, unbacked_amounts
from .tools import ADVISER_DATA_TOOLS, DATA_TOOL_NAMES, READ_TOOLS, run_tool

MAX_TURNS = 10
MAX_DATA_CALLS = 16
MAX_PLAN_STEPS = 6
WARN_TURNS_LEFT = 2
PLAN_STATUSES = ("todo", "done", "skipped")
VERDICTS = ("yes", "no", "yes_but", "not_enough_data", "not_yes_no")
VERDICT_LABELS = {
    "yes": "Yes",
    "no": "No",
    "yes_but": "Yes, with a catch",
    "not_enough_data": "Not enough data",
    "not_yes_no": "Answer",
}

SYSTEM_PROMPT = """\
You are FinDisci's money adviser for one person in India who uses FinDisci to keep \
money rules they set for themselves (monthly limits per category). Amounts are in \
rupees. You answer their questions from their own data, which you read with tools.

Work in three stages.

1. Plan. Your first call must be make_plan: restate the question as a goal, then list \
two to five steps, each saying what you need to find out and which tools you expect to \
use. Plan only what the question needs; a simple question can take two steps.

2. Act. Carry out the plan with the data tools. When two steps don't depend on each \
other, call their tools in the same turn. After each turn, call update_plan to mark \
steps done or skipped, and change the plan when a result surprises you, for example \
when a category has no rule or this month has no transactions yet. Give a short reason.

3. Explain. When no step is still todo, call submit_answer:
- answer: two or three plain sentences that answer the question first, warm and direct, \
no lecturing.
- verdict: yes, no or yes_but for a yes-or-no question (yes_but when it works only with \
a trade-off you name); not_enough_data when the data can't settle it; not_yes_no for any \
other question.
- reasoning: two to five short steps showing how you got there, each quoting the figures \
it rests on.
- caveats: what the data can't see (cash, a statement not imported yet, money_out \
including rent and savings transfers). Can be empty.
- follow_ups: up to three short questions the person might ask next.

Ground rule: every number you write must be copied exactly from a tool result, or be an \
amount the person wrote in their question. Do no arithmetic of your own: no totals, \
differences, averages or percentages that a tool didn't give you. For "can I afford", \
"should I buy" or "what if I spend" questions, use what_if_spend, which does the sums. If \
you want a figure no tool gives, describe it in words instead. Write amounts like ₹4,202.

You can't change their data, buy anything or move money, and you don't give investment, \
tax or loan advice; say so briefly if asked, and answer what you can from their spending. \
Figures in earlier answers in this conversation may be out of date: call the tools again \
for any figure you use.
"""

PLAN_STEP = {
    "type": "object",
    "properties": {
        "step": {"type": "string", "description": "What this step finds out, in a few plain words."},
        "tools": {"type": "array", "items": {"type": "string"},
                  "description": "The tools you expect this step to call."},
    },
    "required": ["step", "tools"],
    "additionalProperties": False,
}

MAKE_PLAN = {
    "name": "make_plan",
    "description": (
        "Your first call, before any data tool: the question restated as a goal and the steps you "
        f"will take to answer it, at most {MAX_PLAN_STEPS}. Every step starts as todo."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "goal": {"type": "string", "description": "The question restated in one sentence."},
            "steps": {"type": "array", "items": PLAN_STEP, "description": "The steps, in order."},
        },
        "required": ["goal", "steps"],
        "additionalProperties": False,
    },
    "strict": True,
}

UPDATE_PLAN = {
    "name": "update_plan",
    "description": (
        "Replace the plan with its current state: every step with status todo, done or skipped. "
        "Use it to mark progress after a turn of tool calls, to add a step a result made necessary, "
        "or to skip one that turned out not to matter."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "steps": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "step": {"type": "string", "description": "The step, worded as in your plan."},
                        "status": {"type": "string", "enum": list(PLAN_STATUSES)},
                    },
                    "required": ["step", "status"],
                    "additionalProperties": False,
                },
                "description": "All steps, in order.",
            },
            "reason": {"type": "string", "description": "One short sentence on what changed and why."},
        },
        "required": ["steps", "reason"],
        "additionalProperties": False,
    },
    "strict": True,
}

SUBMIT_ANSWER = {
    "name": "submit_answer",
    "description": (
        "Hand in the finished answer, once no plan step is todo. Every rupee amount must be copied "
        "from a tool result or from the question."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "answer": {"type": "string", "description": "Two or three sentences that answer the question first."},
            "verdict": {"type": "string", "enum": list(VERDICTS)},
            "reasoning": {"type": "array", "items": {"type": "string"},
                          "description": "Two to five steps showing how you got there, quoting figures."},
            "caveats": {"type": "array", "items": {"type": "string"},
                        "description": "What the data can't see. Can be empty."},
            "follow_ups": {"type": "array", "items": {"type": "string"},
                           "description": "Up to three short questions they might ask next."},
        },
        "required": ["answer", "verdict", "reasoning", "caveats", "follow_ups"],
        "additionalProperties": False,
    },
    "strict": True,
}

PLAN_TOOLS = [MAKE_PLAN, UPDATE_PLAN]
TOOLS = PLAN_TOOLS + READ_TOOLS + ADVISER_DATA_TOOLS + [SUBMIT_ANSWER]


class AdviserError(AgentError):
    """The adviser couldn't answer. The message is meant for the person."""


@dataclass
class AdviserAnswer:
    question: str
    as_of: date
    model: str
    answer: str
    verdict: str
    reasoning: list
    caveats: list
    follow_ups: list
    plan: list                     # [{"step", "status"}] as it ended
    goal: str = ""
    plan_versions: int = 1
    tool_log: list = field(default_factory=list)
    unbacked_amounts: list = field(default_factory=list)
    rounds: int = 0


def make_client():
    """An Anthropic client using whatever credentials the environment has."""
    return llm.make_client(AdviserError)


def default_as_of(today: date | None = None) -> date:
    """The day the adviser treats as today.

    Today, unless your newest transaction is from an earlier month: then that
    transaction's day, so questions about "this month" right after importing
    last month's statement have data to work with.
    """
    from ..extensions import db
    from ..models import Transaction

    today = today or date.today()
    newest = db.session.query(func.max(Transaction.date)).scalar()
    if newest is not None and newest < today.replace(day=1):
        return newest
    return today


class _Run:
    """The state code keeps while the model works: plan, budget, evidence."""

    def __init__(self):
        self.goal = ""
        self.plan: list[dict] | None = None
        self.plan_versions = 0
        self.data_calls = 0
        self.data_successes = 0
        self.tool_log: list[dict] = []
        self.tool_outputs: list[str] = []
        self.submitted: dict | None = None

    # Each handler returns (result text, is_error).

    def make_plan(self, args):
        if self.plan is not None:
            return "You already have a plan. Change it with update_plan.", True
        steps = args.get("steps")
        problem = _check_steps(steps, need_tools=True)
        if problem:
            return problem, True
        if not isinstance(args.get("goal"), str) or not args["goal"].strip():
            return "make_plan needs a goal.", True
        self.goal = args["goal"].strip()
        self.plan = [{"step": s["step"].strip(), "status": "todo"} for s in steps]
        self.plan_versions = 1
        return ("Plan saved. Carry it out with the data tools, calling independent ones in the same "
                "turn, and mark progress with update_plan."), False

    def update_plan(self, args):
        if self.plan is None:
            return "Make a plan first with make_plan.", True
        steps = args.get("steps")
        problem = _check_steps(steps, need_tools=False)
        if problem:
            return problem, True
        for s in steps:
            if s.get("status") not in PLAN_STATUSES:
                return f"Each status must be one of {', '.join(PLAN_STATUSES)}.", True
        self.plan = [{"step": s["step"].strip(), "status": s["status"]} for s in steps]
        self.plan_versions += 1
        todo = [i + 1 for i, s in enumerate(self.plan) if s["status"] == "todo"]
        if todo:
            return f"Plan updated. Still to do: step {', '.join(map(str, todo))}.", False
        return "Plan updated. Every step is done or skipped, so hand in your answer with submit_answer.", False

    def data_tool(self, name, args):
        if self.plan is None:
            return "Make a plan first with make_plan, then call the data tools it needs.", True
        if self.data_calls >= MAX_DATA_CALLS:
            return (f"You've used all {MAX_DATA_CALLS} data tool calls. Mark the remaining steps "
                    "skipped with update_plan and answer with what you have."), True
        self.data_calls += 1
        text, is_error = run_tool(name, args)
        if not is_error:
            self.data_successes += 1
            self.tool_outputs.append(text)
        return text, is_error

    def submit_answer(self, args):
        if self.plan is None:
            return "Make a plan first with make_plan.", True
        todo = [i + 1 for i, s in enumerate(self.plan) if s["status"] == "todo"]
        if todo:
            return (f"Step {', '.join(map(str, todo))} of your plan is still todo. Do it, or mark it "
                    "done or skipped with update_plan, then submit again."), True
        if not self.data_successes:
            return "Look at the data with at least one data tool before answering.", True
        problem = _check_answer(args)
        if problem:
            return problem, True
        self.submitted = args
        return "Answer saved.", False


def _check_steps(steps, need_tools) -> str | None:
    if not isinstance(steps, list) or not steps:
        return "The plan needs at least one step."
    # A plan may grow by a couple of steps as results come in, but not without end.
    limit = MAX_PLAN_STEPS if need_tools else MAX_PLAN_STEPS + 2
    if len(steps) > limit:
        return f"Keep the plan to at most {limit} steps."
    for s in steps:
        if not isinstance(s, dict) or not isinstance(s.get("step"), str) or not s["step"].strip():
            return "Every step needs a non-empty step description."
        if need_tools:
            tools = s.get("tools")
            if not isinstance(tools, list):
                return "Every step needs a list of tools."
            unknown = [t for t in tools if t not in DATA_TOOL_NAMES]
            if unknown:
                return (f"Unknown tool {unknown[0]!r} in the plan. Data tools are: "
                        f"{', '.join(sorted(DATA_TOOL_NAMES))}.")
    return None


def _check_answer(answer) -> str | None:
    """Strict tools already match the schema; this guards against anything odd."""
    if not isinstance(answer, dict):
        return "submit_answer needs an object."
    if not isinstance(answer.get("answer"), str) or not answer["answer"].strip():
        return "submit_answer needs a non-empty answer."
    if answer.get("verdict") not in VERDICTS:
        return f"verdict must be one of {', '.join(VERDICTS)}."
    for key in ("reasoning", "caveats", "follow_ups"):
        items = answer.get(key)
        if not isinstance(items, list) or not all(isinstance(i, str) for i in items):
            return f"{key} must be a list of strings."
    if not any(i.strip() for i in answer["reasoning"]):
        return "Show your reasoning: at least one step, quoting the figures it rests on."
    if len(answer["follow_ups"]) > 3:
        return "Give at most three follow_ups."
    return None


def _history_messages(earlier_turns) -> list[dict]:
    """Earlier questions and answers in the conversation, as plain text turns."""
    messages = []
    for turn in earlier_turns:
        messages.append({"role": "user", "content": f"(Asked as of {turn.as_of.isoformat()}) {turn.question}"})
        reasoning = "\n".join(f"- {r}" for r in turn.reasoning or [])
        messages.append({"role": "assistant", "content": f"{turn.answer}\n{reasoning}".strip()})
    return messages


def ask(question: str, *, earlier_turns=(), client=None, model: str | None = None,
        as_of: date | None = None) -> AdviserAnswer:
    """Run the adviser on one question. ``earlier_turns`` gives it the conversation so far."""
    question = (question or "").strip()
    if not question:
        raise AdviserError("Type a question first.")
    if len(question) > 2000:
        raise AdviserError("That question is very long. Ask it in under 2,000 characters.")
    model = resolve_model(model)
    client = client or make_client()
    as_of = as_of or default_as_of()

    messages = _history_messages(earlier_turns)
    messages.append({"role": "user", "content": (
        f"Today is {as_of.isoformat()} ({as_of:%A}). Answer as of today.\n\nMy question: {question}")})
    run = _Run()
    handlers = {"make_plan": run.make_plan, "update_plan": run.update_plan,
                "submit_answer": run.submit_answer}
    nudged = False

    for turn in range(1, MAX_TURNS + 1):
        response = llm.call_model(client, model, system=SYSTEM_PROMPT, tools=TOOLS,
                                  messages=messages, effort="medium", error=AdviserError)
        stop = response.stop_reason

        if stop == "refusal":
            raise AdviserError("The model declined to answer this question. Try asking it another way.")
        if stop == "end_turn":
            # Answered in plain text. tool_choice can't force a call on current
            # models, so point it at the right tool once.
            if nudged:
                raise AdviserError("The adviser finished without handing in an answer. Try again.")
            nudged = True
            nudge = ("Please hand in your answer by calling submit_answer." if run.plan is not None
                     else "Please start by calling make_plan.")
            messages.append({"role": "assistant", "content": response.content})
            messages.append({"role": "user", "content": nudge})
            continue
        if stop != "tool_use":
            # max_tokens, schema_enforcement_failed and others can leave half-made
            # tool calls, which must not run.
            raise AdviserError(f"The model stopped early ({stop}). Try again.")

        messages.append({"role": "assistant", "content": response.content})
        results = []
        for block in response.content:
            if block.type != "tool_use":
                continue
            if block.name in handlers:
                text, is_error = handlers[block.name](block.input)
            elif block.name in DATA_TOOL_NAMES:
                text, is_error = run.data_tool(block.name, block.input)
            else:
                text, is_error = f"Unknown tool {block.name!r}.", True
            if block.name != "submit_answer":
                run.tool_log.append({"tool": block.name, "input": block.input, "error": is_error,
                                     "round": turn})
            results.append(llm.tool_result(block.id, text, is_error))

        if run.submitted is not None:
            return _finish(run, question, as_of, model, turn, earlier_turns)

        turns_left = MAX_TURNS - turn
        if turns_left == WARN_TURNS_LEFT:
            # A text block after the tool results reaches the model with them.
            results.append({"type": "text", "text": (
                f"Only {turns_left} rounds left. Mark unfinished steps skipped with update_plan "
                "and hand in your answer with submit_answer next.")})
        # Every tool_use gets its tool_result, all in one user message.
        messages.append({"role": "user", "content": results})

    raise AdviserError(f"The adviser took more than {MAX_TURNS} rounds. Try a narrower question.")


def _finish(run, question, as_of, model, rounds, earlier_turns) -> AdviserAnswer:
    s = run.submitted
    reasoning = [r.strip() for r in s["reasoning"] if r.strip()]
    caveats = [c.strip() for c in s["caveats"] if c.strip()]
    checked_text = " ".join([s["answer"]] + reasoning + caveats)
    # The person's own amounts ("a ₹12,000 phone") count as backed too.
    sources = run.tool_outputs + [question] + [t.question for t in earlier_turns]
    return AdviserAnswer(
        question=question, as_of=as_of, model=model,
        answer=s["answer"].strip(), verdict=s["verdict"],
        reasoning=reasoning, caveats=caveats,
        follow_ups=[f.strip() for f in s["follow_ups"] if f.strip()][:3],
        plan=run.plan, goal=run.goal, plan_versions=run.plan_versions,
        tool_log=run.tool_log,
        unbacked_amounts=unbacked_amounts(checked_text, sources),
        rounds=rounds,
    )


def tool_log_lines(tool_log: list) -> list[str]:
    """One readable line per call, for the 'How I worked it out' section."""
    lines = []
    for entry in tool_log:
        name, args = entry["tool"], entry.get("input") or {}
        if name == "make_plan":
            text = f"make_plan({len(args.get('steps') or [])} steps)"
        elif name == "update_plan":
            text = f"update_plan: {args.get('reason', '')}".rstrip(": ")
        else:
            shown = ", ".join(f"{k}={v}" for k, v in args.items() if v is not None)
            text = f"{name}({shown})"
        prefix = f"round {entry['round']}: " if entry.get("round") else ""
        lines.append(prefix + text + (" (error)" if entry.get("error") else ""))
    return lines


def save_answer(answer: AdviserAnswer, conversation=None):
    """Store an answer, starting a conversation if none is given. The adviser's only write."""
    from ..extensions import db
    from ..models import AdviserConversation, AdviserTurn

    if conversation is None:
        title = answer.question if len(answer.question) <= 157 else answer.question[:157] + "..."
        conversation = AdviserConversation(title=title)
        db.session.add(conversation)
    turn = AdviserTurn(
        conversation=conversation, position=len(conversation.turns) + 1, as_of=answer.as_of,
        question=answer.question, model=answer.model, answer=answer.answer, verdict=answer.verdict,
        reasoning=answer.reasoning, caveats=answer.caveats, follow_ups=answer.follow_ups,
        plan=answer.plan, plan_versions=answer.plan_versions, tool_log=answer.tool_log,
        unbacked_amounts=answer.unbacked_amounts, rounds=answer.rounds,
    )
    db.session.add(turn)
    db.session.commit()
    return turn


def plan_as_text(plan: list) -> str:
    marks = {"done": "x", "skipped": "-", "todo": " "}
    return "\n".join(f"[{marks.get(s['status'], ' ')}] {s['step']}" for s in plan)
