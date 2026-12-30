"""How an adviser answer is scored against a question's expected facts.

Each question (see ``cases.py``) lists the facts a good answer must contain and
the things that would contradict the data. Scoring is plain code, no model:

- **Facts found.** A fact is a rupee amount ("3232.00" is found in "₹3,232" or
  "3,232.00") or a set of phrases, any one of which will do. The score is the
  share of facts found, from 0 to 1.
- **Contradictions.** A verdict the data rules out (for example "yes" to a
  dinner that would break the eating out rule), an amount that is known to be
  wrong (the eating out total without the Swiggy refund), or a claim the data
  rules out ("Groceries is over its limit"). Any contradiction fails the case.
- **Unchecked figures.** The adviser's own check: rupee amounts in the answer
  that no tool returned. They are often sums the model did itself. They are
  reported as a warning and don't fail the case, because the figure may still
  be right.

A case passes when every fact is found, nothing contradicts the data and the
adviser didn't fail.
"""

import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

_NUMBER = re.compile(r"(?<![\w.])\d[\d,]*(?:\.\d+)?")


@dataclass(frozen=True)
class Fact:
    """Something a good answer must say.

    Give ``amount`` (rupees, e.g. "3232.00") or ``phrases`` (regular
    expressions, matched without regard to case; any one is enough).
    """

    label: str
    amount: str | None = None
    phrases: tuple[str, ...] = ()

    def __post_init__(self):
        if (self.amount is None) == (not self.phrases):
            raise ValueError(f"Fact {self.label!r} needs an amount or phrases, not both.")


@dataclass(frozen=True)
class Contradiction:
    """Something that, if the answer says it, goes against the data.

    Give ``amount`` (a figure known to be wrong for this question) or
    ``pattern`` (a regular expression, matched without regard to case).
    """

    label: str
    amount: str | None = None
    pattern: str | None = None

    def __post_init__(self):
        if (self.amount is None) == (self.pattern is None):
            raise ValueError(f"Contradiction {self.label!r} needs an amount or a pattern, not both.")


@dataclass
class CaseScore:
    case_id: str
    question: str
    verdict: str | None = None
    found: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    contradictions: list[str] = field(default_factory=list)
    unchecked_figures: list[str] = field(default_factory=list)
    error: str | None = None
    answer_text: str = ""

    @property
    def total(self) -> int:
        return len(self.found) + len(self.missing)

    @property
    def score(self) -> float:
        if self.error is not None:
            return 0.0
        return len(self.found) / self.total if self.total else 1.0

    @property
    def passed(self) -> bool:
        return self.error is None and not self.missing and not self.contradictions

    def as_dict(self) -> dict:
        return {
            "case": self.case_id, "question": self.question, "passed": self.passed,
            "score": round(self.score, 3), "verdict": self.verdict, "found": self.found,
            "missing": self.missing, "contradictions": self.contradictions,
            "unchecked_figures": self.unchecked_figures, "error": self.error,
            "answer": self.answer_text,
        }


def _amount(text: str) -> Decimal | None:
    try:
        return Decimal(text.replace(",", "")).quantize(Decimal("0.01"))
    except InvalidOperation:
        return None


def amounts_in(text: str) -> set[Decimal]:
    """Every number in ``text`` as rupees: "₹4,202", "1,00,000" and "85.33" all count."""
    found = set()
    for match in _NUMBER.findall(text):
        value = _amount(match.rstrip(","))
        if value is not None:
            found.add(value)
    return found


def answer_text(answer) -> str:
    """The parts of an answer that are scored: the answer, its reasoning and its caveats.

    Follow-up questions are left out: "What if I spend ₹700?" states nothing.
    """
    return "\n".join([answer.answer, *answer.reasoning, *answer.caveats])


def score_answer(case, answer) -> CaseScore:
    """Score an ``AdviserAnswer`` (or anything with the same fields) for ``case``."""
    text = answer_text(answer)
    numbers = amounts_in(text)
    result = CaseScore(case_id=case.id, question=case.question, verdict=answer.verdict,
                       unchecked_figures=list(answer.unbacked_amounts), answer_text=text)

    for fact in case.facts:
        if fact.amount is not None:
            hit = _amount(fact.amount) in numbers
        else:
            hit = any(re.search(p, text, re.IGNORECASE) for p in fact.phrases)
        (result.found if hit else result.missing).append(fact.label)

    if case.verdicts and answer.verdict not in case.verdicts:
        result.contradictions.append(
            f"verdict {answer.verdict!r}; the data allows {', '.join(case.verdicts)}")
    for wrong in case.contradictions:
        if wrong.amount is not None:
            hit = _amount(wrong.amount) in numbers
        else:
            hit = re.search(wrong.pattern, text, re.IGNORECASE) is not None
        if hit:
            result.contradictions.append(wrong.label)
    return result


def failed(case, error: str) -> CaseScore:
    """The score of a case the adviser couldn't answer."""
    return CaseScore(case_id=case.id, question=case.question, error=error,
                     missing=[f.label for f in case.facts])
