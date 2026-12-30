"""Run the adviser on every question and score the answers.

The real adviser loop (``findisci.agent.adviser.ask``) answers each question
against the scenario database. Where the answers come from is the only switch:

- ``oracle_client(case)``: a scripted stand-in that makes the case's oracle tool
  calls and hands in its reference answer. No API key, no cost; it checks the
  eval's own plumbing and data, not the model.
- ``live_client()``: the Anthropic API with your own credentials.
"""

from dataclasses import dataclass, field
from types import SimpleNamespace

from findisci.agent import adviser

from .cases import CASES, Case
from .scenario import scenario_app
from .scoring import CaseScore, failed, score_answer


class NoCredentials(Exception):
    """No Anthropic credentials in this terminal, so no live run."""


def _block(**kwargs):
    return SimpleNamespace(**kwargs)


def _response(*content, stop_reason="tool_use"):
    return SimpleNamespace(content=list(content), stop_reason=stop_reason)


class OracleClient:
    """Plays one case's oracle through the adviser: plan, tool calls, answer.

    Shaped like the part of ``anthropic.Anthropic`` the adviser uses
    (``client.beta.messages.create``), like ``tests/fake_anthropic.py``.
    """

    def __init__(self, case: Case):
        oracle = case.oracle
        steps = [{"step": f"Look up {name}", "tools": [name]} for name, _ in oracle.calls]
        self._responses = [
            _response(_block(type="tool_use", id="plan", name="make_plan",
                             input={"goal": case.question, "steps": steps})),
            _response(*[_block(type="tool_use", id=f"call{i}", name=name, input=args)
                        for i, (name, args) in enumerate(oracle.calls)]),
            _response(
                _block(type="tool_use", id="done", name="update_plan", input={
                    "steps": [{"step": s["step"], "status": "done"} for s in steps],
                    "reason": "All looked up."}),
                _block(type="tool_use", id="answer", name="submit_answer", input={
                    "answer": oracle.answer, "verdict": oracle.verdict,
                    "reasoning": list(oracle.reasoning), "caveats": list(oracle.caveats),
                    "follow_ups": []})),
        ]
        self.requests = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        self.requests.append(kwargs)
        if not self._responses:
            raise AssertionError("The adviser asked the oracle for more turns than it has.")
        return self._responses.pop(0)


def live_client():
    """An Anthropic client from your own credentials (``ant auth login`` or ANTHROPIC_API_KEY)."""
    try:
        return adviser.make_client()
    except adviser.AdviserError as exc:
        raise NoCredentials(str(exc)) from exc


def run_case(case: Case, client, model: str | None = None) -> CaseScore:
    """Ask one question inside an open scenario app context and score the answer."""
    try:
        answer = adviser.ask(case.question, client=client, model=model, as_of=case.as_of)
    except adviser.AdviserError as exc:
        return failed(case, str(exc))
    return score_answer(case, answer)


@dataclass
class Report:
    model: str
    scores: list[CaseScore] = field(default_factory=list)

    @property
    def passed(self) -> int:
        return sum(s.passed for s in self.scores)

    @property
    def average(self) -> float:
        return sum(s.score for s in self.scores) / len(self.scores) if self.scores else 0.0

    def as_dict(self) -> dict:
        return {"model": self.model, "cases": len(self.scores), "passed": self.passed,
                "average_score": round(self.average, 3),
                "results": [s.as_dict() for s in self.scores]}

    def lines(self) -> list[str]:
        width = max((len(s.case_id) for s in self.scores), default=0)
        out = [f"Adviser eval: {len(self.scores)} questions, model {self.model}", ""]
        for s in self.scores:
            mark = "PASS" if s.passed else "FAIL"
            line = f"{mark}  {s.score:4.2f}  {s.case_id:<{width}}  verdict={s.verdict or '-'}"
            out.append(line)
            if s.error:
                out.append(f"      error: {s.error}")
            for label in s.missing:
                out.append(f"      missing: {label}")
            for label in s.contradictions:
                out.append(f"      contradicts the data: {label}")
            if s.unchecked_figures:
                out.append(f"      unchecked figures (warning): {', '.join(s.unchecked_figures)}")
        warned = sum(bool(s.unchecked_figures) for s in self.scores)
        out += ["", f"Passed {self.passed} of {len(self.scores)}. Average fact score {self.average:.2f}."
                    + (f" {warned} answer(s) had unchecked figures." if warned else "")]
        return out


def run(cases=CASES, *, offline: bool, model: str | None = None, folder=None) -> Report:
    """Score every case against a fresh scenario database."""
    client = None if offline else live_client()
    model = "oracle" if offline else adviser.resolve_model(model)
    report = Report(model=model)
    with scenario_app(folder):
        for case in cases:
            report.scores.append(run_case(case, OracleClient(case) if offline else client, model))
    return report
