"""The cooling-off list page, the nudges page and the dashboard banner."""

import io
from datetime import timedelta

from findisci import nudges
from findisci.agent.data import cooling_off_list
from findisci.extensions import db
from findisci.models import JobRun, Nudge, PlannedPurchase, utc_naive


def test_add_to_the_cooling_off_list(client):
    response = client.post("/cooling-off/add", data={"name": "Headphones", "amount": "18,000",
                                                     "wait_hours": "48", "note": "for flights"},
                           follow_redirects=True)
    assert b"Headphones is on the list" in response.data
    item = PlannedPurchase.query.one()
    assert (item.amount_paise, item.wait_hours, item.status) == (1800000, 48, "waiting")
    assert item.ready_at - item.added_at == timedelta(hours=48)
    assert not item.is_ready()
    assert b"wait ends" in client.get("/cooling-off/").data


def test_add_rejects_bad_input_and_odd_waits(client):
    client.post("/cooling-off/add", data={"name": "", "amount": "100"})
    client.post("/cooling-off/add", data={"name": "Bag", "amount": "zero"})
    assert PlannedPurchase.query.count() == 0
    client.post("/cooling-off/add", data={"name": "Bag", "amount": "2500", "wait_hours": "1"})
    assert PlannedPurchase.query.one().wait_hours == 48


def _ready_item():
    added = utc_naive() - timedelta(hours=50)
    item = PlannedPurchase(name="Watch", amount_paise=650000, added_at=added, wait_hours=48,
                           ready_at=added + timedelta(hours=48))
    db.session.add(item)
    db.session.commit()
    return item


def test_decide_drop_bought_and_undo(client, app):
    item = _ready_item()
    page = client.get("/cooling-off/").data
    assert b"wait over" in page and b"I bought it" in page

    response = client.post(f"/cooling-off/{item.id}/decide", data={"decision": "dropped"}, follow_redirects=True)
    assert "₹6,500.00 you kept".encode() in response.data
    assert db.session.get(PlannedPurchase, item.id).status == "dropped"

    client.post(f"/cooling-off/{item.id}/decide", data={"decision": "waiting"})
    assert db.session.get(PlannedPurchase, item.id).decided_at is None
    client.post(f"/cooling-off/{item.id}/decide", data={"decision": "bought"})
    assert db.session.get(PlannedPurchase, item.id).status == "bought"
    client.post(f"/cooling-off/{item.id}/decide", data={"decision": "stolen"})
    assert db.session.get(PlannedPurchase, item.id).status == "bought"


def test_cooling_off_tool_lists_waiting_items(app, owner):
    item = _ready_item()
    result = cooling_off_list()
    assert result["waiting"] == [{"item": "Watch", "amount": "6500.00", "category": None,
                                  "added_on": item.added_at.date().isoformat(), "wait_hours": 48,
                                  "wait_over": True}]


def test_dashboard_shows_open_nudges_and_dismiss_returns_there(client, app):
    _ready_item()
    nudge = nudges.check().created[0]
    page = client.get("/").data.decode()
    assert "Watch (₹6,500.00) has waited 48 hours" in page
    assert 'nudge-count">1<' in page

    response = client.post(f"/nudges/{nudge.id}/dismiss", data={"next": "/"})
    assert response.headers["Location"].endswith("/")
    assert "has waited 48 hours" not in client.get("/").data.decode()


def test_dismiss_ignores_offsite_next(client, app):
    _ready_item()
    nudge = nudges.check().created[0]
    response = client.post(f"/nudges/{nudge.id}/dismiss", data={"next": "//evil.example"})
    assert response.headers["Location"].endswith("/nudges/")


def test_nudges_page_check_now_and_dismiss_all(client, app):
    assert b"Nothing needs you right now" in client.get("/nudges/").data
    _ready_item()
    response = client.post("/nudges/check", follow_redirects=True)
    assert b"1 new nudge." in response.data and b"Watch" in response.data
    client.post("/nudges/dismiss-all")
    assert Nudge.query.filter(Nudge.dismissed_at.is_(None)).count() == 0


def test_nudges_page_lists_scheduled_runs(client, app):
    db.session.add(JobRun(job="weekly_review", period_key="2026-W47", status="ok", attempts=1,
                          started_at=utc_naive(), detail="Review 1 written with 3 tool calls."))
    db.session.commit()
    page = client.get("/nudges/").data
    assert b"2026-W47" in page and b"Review 1 written" in page


def test_import_checks_for_nudges(client, sample_text, monkeypatch):
    from findisci.blueprints import importer

    calls = []

    def fake_check():
        calls.append(True)
        return nudges.SpeakResult(created=[object(), object()], held=0)

    monkeypatch.setattr(importer, "check_nudges", fake_check)
    response = client.post("/import/", data={"statement": (io.BytesIO(sample_text.encode()), "nov.csv")},
                           content_type="multipart/form-data", follow_redirects=True)
    assert calls == [True]
    assert b"2 new nudges on the dashboard" in response.data


def test_import_command_prints_new_nudges(app, owner, monkeypatch):
    from tests.conftest import SAMPLE

    monkeypatch.setattr(nudges, "check", lambda: nudges.SpeakResult(
        created=[Nudge(message="Eating out is over its limit.")], held=0))
    result = app.test_cli_runner().invoke(args=["import-statement", "--user", "admin", str(SAMPLE)])
    assert "Nudge: Eating out is over its limit." in result.output
