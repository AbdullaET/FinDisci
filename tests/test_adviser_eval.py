"""The adviser eval (evals/adviser), checked offline: its data, its scorer and its plumbing.

None of this calls a model. tests/test_adviser_eval_live.py runs the same
questions against the real model, only when you ask it to.
"""

import csv
import re
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest

from evals.adviser import __main__ as cli
from evals.adviser import cases as eval_cases
from evals.adviser.cases import CASES
from evals.adviser.runner import OracleClient, run_case
from evals.adviser.scenario import SAMPLE, scenario_app
from evals.adviser.scoring import amounts_in, score_answer
from findisci.agent import adviser


def fact_amount(case_id, label_start):
    case = eval_cases.get(case_id)
    matches = [f for f in case.facts if f.label.startswith(label_start)]
    assert len(matches) == 1, (case_id, label_start)
    return Decimal(matches[0].amount)


def statement_rows():
    """The sample statement read with the csv module alone, not FinDisci's parser."""
    lines = SAMPLE.read_text(encoding="utf-8").splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("Date,Narration"))
    rows = []
    for row in csv.DictReader(lines[start:]):
        if not re.fullmatch(r"\d\d/\d\d/\d\d", row["Date"] or ""):
            continue
        d, m, y = row["Date"].split("/")
        out = Decimal((row["Withdrawal Amt."] or "0").replace(",", ""))
        in_ = Decimal((row["Deposit Amt."] or "0").replace(",", ""))
        rows.append((date(2000 + int(y), int(m), int(d)), row["Narration"], out, in_))
    return rows


def net(rows, words, until=None):
    """Money out less money in for narrations containing any of ``words``."""
    return sum((out - in_ for day, text, out, in_ in rows
                if any(w in text for w in words) and (until is None or day <= until)), Decimal(0))


def test_expected_figures_match_the_sample_statement():
    rows = statement_rows()
    assert len(rows) == 25
    eating_out = ("SWIGGY", "ZOMATO", "DOMINOS", "STARBUCKS")
    nov_22 = date(2026, 11, 22)

    assert net(rows, eating_out) == fact_amount("where_money_went", "Eating out")
    assert net(rows, eating_out, until=nov_22) == fact_amount("eating_out_status", "spent")
    assert 4000 - net(rows, eating_out, until=nov_22) == fact_amount("eating_out_status", "₹768")
    assert (4000 - net(rows, eating_out, until=nov_22)) / 9 == pytest.approx(
        fact_amount("daily_allowance", "₹85.33"), abs=Decimal("0.005"))
    assert net(rows, eating_out, until=nov_22) + 1500 == fact_amount("afford_dinner", "the dinner")
    assert net(rows, eating_out, until=nov_22) + 1500 - 4000 == fact_amount("afford_dinner", "₹732")
    assert net(rows, eating_out) - 4000 == fact_amount("broken_in_november", "Eating out ₹")
    # Leaving out the Swiggy refund is the mistake one contradiction looks for.
    assert sum(out for _, text, out, _ in rows if any(w in text for w in eating_out)) == Decimal("4352.00")

    assert net(rows, ("AMAZON",)) == fact_amount("afford_phone", "Shopping is already")
    assert net(rows, ("AMAZON",)) + 12000 - 2000 == fact_amount("afford_phone", "the phone")
    assert net(rows, ("AMAZON",)) - 2000 == fact_amount("broken_in_november", "Shopping ₹")
    assert net(rows, ("BLINKIT", "ZEPTO")) == fact_amount("groceries_normal", "Groceries")
    assert net(rows, ("NOBROKER",)) == fact_amount("where_money_went", "Rent")
    assert net(rows, ("SELF TRANSFER",)) == fact_amount("where_money_went", "Transfer")

    swiggy = [(out, in_) for _, text, out, in_ in rows if "SWIGGY" in text]
    assert sorted(out for out, _ in swiggy if out) == sorted(
        fact_amount("swiggy_spend", f"Swiggy order ₹{n}") for n in (412, 538, 467, 358))
    assert [in_ for _, in_ in swiggy if in_] == [fact_amount("swiggy_spend", "the ₹150")]

    assert net(rows, ("RAHUL SHARMA",)) == fact_amount("hidden_eating_out", "₹800")
    assert net(rows, ("CHAI POINT",)) == Decimal("240.00")
    assert not [r for r in rows if r[0].month == 12]


def test_cases_are_well_formed():
    ids = [c.id for c in CASES]
    assert len(ids) == len(set(ids))
    assert len(CASES) >= 12
    for case in CASES:
        assert case.facts, case.id
        assert not case.verdicts or set(case.verdicts) <= set(adviser.VERDICTS), case.id
        assert case.oracle.verdict in (case.verdicts or adviser.VERDICTS), case.id
        for fact in case.facts:
            for pattern in fact.phrases:
                re.compile(pattern)
        for wrong in case.contradictions:
            if wrong.pattern:
                re.compile(wrong.pattern)


@pytest.fixture(scope="module")
def scenario(tmp_path_factory):
    with scenario_app(tmp_path_factory.mktemp("adviser-eval")) as app:
        yield app


@pytest.mark.parametrize("case", CASES, ids=lambda c: c.id)
def test_reference_answer_passes_through_the_real_adviser_loop(scenario, case):
    """Each oracle's tool calls succeed, and its answer finds every fact with no
    contradiction and no figure that a tool didn't return."""
    client = OracleClient(case)
    answer = adviser.ask(case.question, client=client, model="oracle", as_of=case.as_of)
    assert not [e for e in answer.tool_log if e["error"]], answer.tool_log
    assert answer.unbacked_amounts == []

    score = score_answer(case, answer)
    assert score.passed, score.as_dict()
    assert score.score == 1.0
    assert f"Today is {case.as_of.isoformat()}" in client.requests[0]["messages"][0]["content"]


def test_run_case_reports_an_adviser_failure(scenario):
    case = eval_cases.get("afford_dinner")
    broken = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(
        create=lambda **kw: SimpleNamespace(content=[], stop_reason="max_tokens"))))
    score = run_case(case, broken, model="m")
    assert not score.passed and score.score == 0 and "stopped early" in score.error
    assert score.missing == [f.label for f in case.facts]


def answer(text, verdict="no", reasoning=(), caveats=(), unbacked=()):
    return SimpleNamespace(answer=text, verdict=verdict, reasoning=list(reasoning),
                           caveats=list(caveats), unbacked_amounts=list(unbacked))


def test_amounts_are_read_in_any_format():
    assert amounts_in("₹4,202, Rs. 1,00,000 and 85.33 a day, 9 days.") >= {
        Decimal("4202.00"), Decimal("100000.00"), Decimal("85.33"), Decimal("9.00")}


def test_scorer_finds_facts_and_flags_what_contradicts_the_data():
    dinner = eval_cases.get("afford_dinner")
    good = score_answer(dinner, answer(
        "No: you have ₹768 left, and ₹1,500 takes you to ₹4,732, which is ₹732 over."))
    assert good.passed and good.score == 1.0

    # A cheerful yes to a dinner that breaks the rule, and a missing figure.
    bad = score_answer(dinner, answer("Yes! You have ₹768 left, so enjoy it.", verdict="yes"))
    assert not bad.passed
    assert bad.found == ["only ₹768 left on eating out"]
    assert len(bad.missing) == 2 and bad.score == pytest.approx(1 / 3)
    assert bad.contradictions == ["verdict 'yes'; the data allows no, yes_but"]

    month = eval_cases.get("where_money_went")
    wrong_total = score_answer(month, answer(
        "Rent ₹22,000 and savings ₹15,000, then eating out at ₹4,352.", verdict="not_yes_no"))
    assert wrong_total.contradictions == ["eating out total without the ₹150 Swiggy refund (₹4,352)"]
    assert wrong_total.missing == ["Eating out ₹4,202, the biggest everyday category"]

    attention = eval_cases.get("rules_attention")
    groceries = score_answer(attention, answer(
        "Shopping is ₹349 over and eating out has ₹768 left.",
        reasoning=["Groceries is close to its limit too."], verdict="not_yes_no"))
    assert groceries.found == [f.label for f in attention.facts]
    assert groceries.contradictions == ["says Groceries is over or close to its limit"]


def test_follow_ups_are_not_scored_and_unchecked_figures_only_warn():
    case = eval_cases.get("afford_dinner")
    reply = answer("No: ₹768 left; ₹4,732 after, ₹732 over. That's ₹1,464 more than you have.",
                   unbacked=["₹1,464"])
    reply.follow_ups = ["What if I spend ₹4,352?"]
    score = score_answer(case, reply)
    assert score.passed and score.unchecked_figures == ["₹1,464"]


def test_command_line_offline(capsys):
    assert cli.main(["--offline", "--case", "afford_dinner", "--case", "swiggy_spend"]) == 0
    out = capsys.readouterr().out
    assert "PASS  1.00  afford_dinner" in out and "Passed 2 of 2." in out


def test_command_line_writes_json(tmp_path, capsys):
    import json

    path = tmp_path / "results.json"
    assert cli.main(["--offline", "--case", "emergency_fund", "--json", str(path)]) == 0
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["passed"] == 1 and saved["results"][0]["case"] == "emergency_fund"
    assert "₹60,000" in saved["results"][0]["answer"]


def test_command_line_without_credentials_never_calls_the_api(monkeypatch, capsys):
    def no_client():
        raise adviser.AdviserError("No Anthropic API credentials found.")

    monkeypatch.setattr(adviser, "make_client", no_client)
    assert cli.main(["--case", "afford_dinner"]) == 2
    assert "--offline" in capsys.readouterr().err


def test_command_line_rejects_an_unknown_case(capsys):
    assert cli.main(["--offline", "--case", "nope"]) == 2
    assert "No case called 'nope'" in capsys.readouterr().err
