"""The adviser eval against the real model. Skipped unless you ask for it.

It calls the Anthropic API once or more per question, using your own
credentials, so it costs money and its results vary from run to run. Run it on
purpose:

    FINDISCI_ADVISER_EVAL=1 python -m pytest -m adviser_live -v

Each question is one test; a failure lists the missing facts and anything that
contradicts the data. ``python -m evals.adviser`` gives the same scores as a
table.
"""

import os

import pytest

from evals.adviser.cases import CASES
from evals.adviser.runner import NoCredentials, live_client, run_case
from evals.adviser.scenario import scenario_app

pytestmark = [
    pytest.mark.adviser_live,
    pytest.mark.skipif(os.environ.get("FINDISCI_ADVISER_EVAL") != "1",
                       reason="calls the real model; set FINDISCI_ADVISER_EVAL=1 to run it"),
]


@pytest.fixture(scope="module")
def client():
    try:
        return live_client()
    except NoCredentials as exc:
        pytest.skip(str(exc))


@pytest.fixture(scope="module")
def scenario(tmp_path_factory):
    with scenario_app(tmp_path_factory.mktemp("adviser-eval-live")) as app:
        yield app


@pytest.mark.parametrize("case", CASES, ids=lambda c: c.id)
def test_adviser_answers(scenario, client, case):
    score = run_case(case, client, model=os.environ.get("FINDISCI_MODEL"))
    problems = ([f"error: {score.error}"] if score.error else []) \
        + [f"missing: {m}" for m in score.missing] \
        + [f"contradicts the data: {c}" for c in score.contradictions]
    assert score.passed, f"{case.question}\n" + "\n".join(problems) + f"\n\nAnswer:\n{score.answer_text}"
