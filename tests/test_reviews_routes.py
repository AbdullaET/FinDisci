"""The Weekly review page and the `flask weekly-review` command."""

from datetime import date

import pytest

from findisci.agent import review as review_module
from findisci.agent.review import ReviewError
from findisci.models import WeeklyReview
from tests.fake_anthropic import FakeClient, response, tool_use
from tests.test_review_agent import GOOD_REVIEW


@pytest.fixture
def fake_model(monkeypatch):
    """Make the agent talk to a scripted fake instead of the Anthropic API."""
    def install(*responses):
        client = FakeClient(responses)
        monkeypatch.setattr(review_module, "make_client", lambda: client)
        return client
    return install


def _script():
    return (response(tool_use("t1", "get_rule_status", {"month": "2026-11", "as_of": "2026-11-22"})),
            response(tool_use("t2", "submit_review", GOOD_REVIEW)))


def test_empty_page_suggests_the_newest_week(client, imported):
    page = client.get("/reviews/").get_data(as_text=True)
    assert "No reviews yet" in page
    assert 'value="2026-11-30"' in page  # week of the newest sample transaction


def test_write_review_from_the_page(client, eating_out_rule, fake_model):
    fake = fake_model(*_script())
    page = client.post("/reviews/write", data={"week": "2026-11-19"}, follow_redirects=True)
    text = page.get_data(as_text=True)
    assert "Review written for 16 Nov to 22 Nov 2026" in text
    assert "Cook at home on two weeknights" in text
    assert "get_rule_status(month=2026-11, as_of=2026-11-22)" in text
    assert "didn't come from your data" not in text
    assert "2026-11-16 (Monday)" in fake.requests[0]["messages"][0]["content"]
    assert WeeklyReview.query.one().week_start == date(2026, 11, 16)


def test_flagged_figures_show_a_warning(client, eating_out_rule, fake_model):
    fake_model(response(tool_use("t1", "submit_review", {**GOOD_REVIEW, "summary": "You saved ₹9,999."})))
    text = client.post("/reviews/write", data={"week": "2026-11-19"},
                       follow_redirects=True).get_data(as_text=True)
    assert "didn't come from your data" in text and "₹9,999" in text


def test_missing_credentials_show_how_to_fix(client, imported, monkeypatch):
    def no_credentials():
        raise ReviewError(review_module._credentials_hint())
    monkeypatch.setattr(review_module, "make_client", no_credentials)
    text = client.post("/reviews/write", data={"week": "2026-11-19"},
                       follow_redirects=True).get_data(as_text=True)
    assert "ant auth login" in text and "ANTHROPIC_API_KEY" in text
    assert WeeklyReview.query.count() == 0


def test_make_client_without_credentials(monkeypatch, tmp_path):
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    with pytest.raises(ReviewError, match="ant auth login"):
        review_module.make_client()


def test_bad_week_input(client, imported):
    text = client.post("/reviews/write", data={"week": "soon"}, follow_redirects=True).get_data(as_text=True)
    assert "Pick a day in the week" in text


def test_accept_and_reject_only_record_the_decision(client, eating_out_rule, fake_model):
    from findisci.models import MoneyRule

    fake_model(*_script())
    client.post("/reviews/write", data={"week": "2026-11-19"})
    review = WeeklyReview.query.one()
    text = client.post(f"/reviews/{review.id}/decision", data={"decision": "accepted"},
                       follow_redirects=True).get_data(as_text=True)
    assert WeeklyReview.query.one().suggestion_status == "accepted"
    assert "doesn&#39;t change rules by itself" in text
    assert MoneyRule.query.one().monthly_limit_paise == 400000  # untouched

    client.post(f"/reviews/{review.id}/decision", data={"decision": "rejected"})
    assert WeeklyReview.query.one().suggestion_status == "rejected"
    client.post(f"/reviews/{review.id}/decision", data={"decision": "pending"})
    assert WeeklyReview.query.one().suggestion_status == "pending"
    client.post(f"/reviews/{review.id}/decision", data={"decision": "delete"})
    assert WeeklyReview.query.one().suggestion_status == "pending"
    assert client.post("/reviews/999/decision", data={"decision": "accepted"}).status_code == 404


def test_weekly_review_command(app, eating_out_rule, fake_model):
    fake_model(*_script())
    result = app.test_cli_runner().invoke(args=["weekly-review", "--user", "admin", "--week", "2026-11-19", "--model", "m"])
    assert result.exit_code == 0, result.output
    assert "Reviewing 2026-11-16 to 2026-11-22" in result.output
    assert "Slipped: Eating out up to ₹4,000 a month" in result.output
    assert "Suggestion: Cook at home" in result.output
    assert WeeklyReview.query.one().model == "m"


def test_weekly_review_command_errors(app, imported, monkeypatch):
    result = app.test_cli_runner().invoke(args=["weekly-review", "--user", "admin", "--week", "next week"])
    assert result.exit_code != 0 and "YYYY-MM-DD" in result.output

    def no_credentials():
        raise ReviewError("No Anthropic API credentials found.")
    monkeypatch.setattr(review_module, "make_client", no_credentials)
    result = app.test_cli_runner().invoke(args=["weekly-review", "--user", "admin"])
    assert result.exit_code != 0 and "No Anthropic API credentials" in result.output
