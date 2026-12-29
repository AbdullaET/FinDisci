"""The Adviser page and the `flask ask` command."""

import pytest

from findisci.agent import adviser as adviser_module
from findisci.agent.adviser import AdviserError
from findisci.models import AdviserConversation, AdviserTurn
from tests.fake_anthropic import FakeClient
from tests.test_adviser_agent import ANSWER, QUESTION, plan_then_answer


@pytest.fixture
def fake_model(monkeypatch):
    """Make the adviser talk to a scripted fake instead of the Anthropic API."""
    def install(*responses):
        client = FakeClient(responses)
        monkeypatch.setattr(adviser_module, "make_client", lambda: client)
        return client
    return install


def test_empty_page_offers_examples_and_the_newest_day(client, imported):
    page = client.get("/adviser/").get_data(as_text=True)
    assert "Ask about your money" in page
    assert "Can I afford a ₹12,000 phone this month?" in page
    assert 'value="2026-11-30"' in page  # data ends in November, so "as of" defaults there
    assert 'href="/adviser/"' in client.get("/").get_data(as_text=True)


def test_ask_shows_answer_plan_and_reasoning(client, eating_out_rule, fake_model):
    fake = fake_model(*plan_then_answer())
    resp = client.post("/adviser/ask", data={"question": QUESTION, "as_of": "2026-11-22"})
    turn = AdviserTurn.query.one()
    assert resp.status_code == 302
    assert resp.headers["Location"].endswith(f"/adviser/?c={turn.conversation_id}#turn-1")
    assert "Today is 2026-11-22" in fake.requests[0]["messages"][0]["content"]

    page = client.get(f"/adviser/?c={turn.conversation_id}").get_data(as_text=True)
    assert QUESTION in page
    assert "Yes, with a catch" in page
    assert "₹3,232 of ₹4,000" in page                   # reasoning
    assert "Cash spent on food" in page                 # caveat
    assert "See what a ₹1,500 dinner does" in page      # plan step
    assert "changed 1 time" in page
    assert "round 2: what_if_spend(amount=1500" in page  # tool log
    assert "What if I spend ₹700 instead?" in page      # follow-up button
    assert "didn&#39;t come from your data" not in page


def test_follow_up_goes_into_the_same_conversation(client, eating_out_rule, fake_model):
    fake_model(*plan_then_answer(), *plan_then_answer())
    client.post("/adviser/ask", data={"question": QUESTION, "as_of": "2026-11-22"})
    conversation = AdviserConversation.query.one()
    resp = client.post("/adviser/ask", data={"question": "What if I spend ₹700 instead?",
                                             "as_of": "2026-11-22", "conversation_id": conversation.id})
    assert resp.headers["Location"].endswith("#turn-2")
    assert [t.position for t in conversation.turns] == [1, 2]


def test_errors_are_shown_and_nothing_is_saved(client, imported, monkeypatch):
    def no_credentials():
        raise AdviserError("No Anthropic API credentials found. Run `ant auth login`.")
    monkeypatch.setattr(adviser_module, "make_client", no_credentials)
    page = client.post("/adviser/ask", data={"question": QUESTION}, follow_redirects=True).get_data(as_text=True)
    assert "ant auth login" in page
    assert AdviserTurn.query.count() == 0

    page = client.post("/adviser/ask", data={"question": QUESTION, "as_of": "soon"},
                       follow_redirects=True).get_data(as_text=True)
    assert "must be a date" in page
    assert client.post("/adviser/ask", data={"question": QUESTION, "conversation_id": "99"}).status_code == 404


def test_delete_conversation(client, eating_out_rule, fake_model):
    fake_model(*plan_then_answer())
    client.post("/adviser/ask", data={"question": QUESTION, "as_of": "2026-11-22"})
    conversation = AdviserConversation.query.one()
    page = client.post(f"/adviser/{conversation.id}/delete", follow_redirects=True).get_data(as_text=True)
    assert "Conversation deleted" in page
    assert AdviserConversation.query.count() == 0 and AdviserTurn.query.count() == 0


def test_unknown_conversation_shows_the_start_page(client, imported):
    assert "Ask about your money" in client.get("/adviser/?c=42").get_data(as_text=True)


def test_ask_command(app, eating_out_rule, fake_model):
    fake_model(*plan_then_answer(), *plan_then_answer())
    runner = app.test_cli_runner()
    result = runner.invoke(args=["ask", "--user", "admin", QUESTION, "--as-of", "2026-11-22", "--model", "m"])
    assert result.exit_code == 0, result.output
    assert "[x] See what a ₹1,500 dinner does to the eating out rule" in result.output
    assert "round 2: what_if_spend(" in result.output
    assert f"Yes, with a catch. {ANSWER['answer']}" in result.output
    assert "1. You've spent ₹3,232 of ₹4,000" in result.output
    assert "Saved as conversation 1" in result.output

    result = runner.invoke(args=["ask", "--user", "admin", "What if I spend ₹700?", "--as-of", "2026-11-22", "--follow-up", "1"])
    assert result.exit_code == 0, result.output
    assert AdviserTurn.query.count() == 2


def test_ask_command_errors(app, imported, monkeypatch):
    runner = app.test_cli_runner()
    assert "YYYY-MM-DD" in runner.invoke(args=["ask", "--user", "admin", "Q?", "--as-of", "soon"]).output
    assert "no conversation 7" in runner.invoke(args=["ask", "--user", "admin", "Q?", "--follow-up", "7"]).output

    def no_credentials():
        raise AdviserError("No Anthropic API credentials found.")
    monkeypatch.setattr(adviser_module, "make_client", no_credentials)
    result = runner.invoke(args=["ask", "--user", "admin", "Q?"])
    assert result.exit_code != 0 and "No Anthropic API credentials" in result.output
