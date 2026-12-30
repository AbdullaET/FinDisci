"""Each person's money data is theirs alone: pages, actions, agents, MCP, CLI and scheduler.

The admin owns the sample statement (see ``imported`` in conftest) plus one of
every other kind of record, each named so it's easy to spot on a page. The
editor and the viewer start with nothing.
"""

import asyncio
import io
import json
from datetime import date, datetime, timedelta

import pytest
from mcp import Client
from sqlalchemy import func

from findisci import scheduler
from findisci.agent import data
from findisci.auth import create_user
from findisci.extensions import db
from findisci.mcp_server import build_server
from findisci.models import (AdviserConversation, Category, Goal, ImportBatch, JobRun,
                             MerchantCategory, MoneyRule, Nudge, PlannedPurchase, Transaction,
                             WeeklyReview, utc_naive)
from findisci.nudges import check as check_nudges
from findisci.owner import NotYourData, acting_as, all_owners

from .conftest import SAMPLE, sign_in

SECRET = "ADMINONLY"  # appears in every record the admin owns that has free text


@pytest.fixture
def admin_data(eating_out_rule):
    """One of every kind of record, all the admin's."""
    eating_out_rule.name = f"Eating out {SECRET} rule"
    now = utc_naive()
    goal = Goal(name=f"{SECRET} laptop", target_paise=8000000, saved_paise=100000)
    purchase = PlannedPurchase(name=f"{SECRET} phone", amount_paise=1200000, added_at=now,
                               wait_hours=1, ready_at=now - timedelta(minutes=5))
    review = WeeklyReview(week_start=date(2026, 11, 16), week_end=date(2026, 11, 22), model="m",
                          summary=f"{SECRET} review summary", suggestion=f"{SECRET} suggestion")
    conversation = AdviserConversation(title=f"{SECRET} conversation")
    swiggy = Transaction.query.filter(Transaction.merchant == "SWIGGY").first()
    db.session.add_all([goal, purchase, review, conversation])
    db.session.add(Transaction(date=date(2026, 11, 30), description=f"{SECRET} cash", merchant=SECRET,
                               amount_paise=5000, direction="debit", category=swiggy.category,
                               source="manual"))
    db.session.add(MerchantCategory(merchant=SECRET, category=swiggy.category))
    db.session.commit()
    nudge = check_nudges(datetime(2026, 11, 24, 9, 0)).created[0]
    return {"rule": eating_out_rule, "goal": goal, "purchase": purchase, "review": review,
            "conversation": conversation, "txn": swiggy, "nudge": nudge,
            "merchant": MerchantCategory.query.filter_by(merchant=SECRET).one()}


def _upload(client, text, name="statement.csv"):
    return client.post("/import/", data={"statement": (io.BytesIO(text.encode()), name)},
                       content_type="multipart/form-data", follow_redirects=True)


def _counts():
    """How many of each kind of record each user owns."""
    with all_owners():
        return {model.__tablename__: dict(db.session.query(model.user_id, func.count(model.id))
                                          .group_by(model.user_id).all())
                for model in (Transaction, ImportBatch, MoneyRule, Goal, PlannedPurchase, Nudge,
                              WeeklyReview, AdviserConversation, MerchantCategory, JobRun)}


# --- Pages -----------------------------------------------------------------------


PAGES = ["/", "/?month=2026-11", "/transactions/?month=2026-11", "/transactions/export", "/rules/",
         "/goals/", "/cooling-off/", "/nudges/", "/reviews/", "/adviser/", "/import/",
         "/categories/"]


@pytest.mark.parametrize("role", ["editor", "viewer"])
def test_other_people_see_none_of_the_admins_data(app, admin_data, role):
    browser = sign_in(app.test_client(), role)
    for path in PAGES:
        page = browser.get(path).get_data(as_text=True)
        assert SECRET not in page, path
        assert "sample_statement.csv" not in page, path
        if path != "/categories/":  # SWIGGY is a shared keyword there
            assert "SWIGGY" not in page, path
    assert browser.get("/transactions/export").get_data(as_text=True).count("\n") == 1  # header only
    page = browser.get(f"/adviser/?c={admin_data['conversation'].id}").get_data(as_text=True)
    assert SECRET not in page
    assert "Start with one month of your bank statement" in browser.get("/").get_data(as_text=True)


def test_the_owner_still_sees_all_of_it(client, admin_data):
    for path in ["/goals/", "/cooling-off/", "/reviews/", "/adviser/", "/categories/"]:
        assert SECRET in client.get(path).get_data(as_text=True), path
    assert "SWIGGY" in client.get("/transactions/?month=2026-11").get_data(as_text=True)
    assert f"Eating out {SECRET} rule" in client.get("/nudges/").get_data(as_text=True)
    assert f"Eating out {SECRET} rule" in client.get("/rules/").get_data(as_text=True)


def test_someone_elses_records_are_not_found_and_stay_unchanged(app, admin_data, users):
    editor = sign_in(app.test_client(), "editor")
    before = _counts()
    d = admin_data
    groceries = Category.query.filter_by(name="Groceries").one()
    actions = [
        (f"/transactions/{d['txn'].id}/category", {"category_id": groceries.id}),
        (f"/transactions/{d['txn'].id}/delete", {}),
        (f"/rules/{d['rule'].id}/edit", {"limit": "1", "name": "hijacked"}),
        (f"/rules/{d['rule'].id}/delete", {}),
        (f"/goals/{d['goal'].id}/save", {"amount": "-800000"}),
        (f"/goals/{d['goal'].id}/delete", {}),
        (f"/cooling-off/{d['purchase'].id}/decide", {"decision": "dropped"}),
        (f"/nudges/{d['nudge'].id}/dismiss", {}),
        (f"/reviews/{d['review'].id}/decision", {"decision": "accepted"}),
        (f"/adviser/{d['conversation'].id}/delete", {}),
        ("/adviser/ask", {"conversation_id": d["conversation"].id, "question": "What did they spend?"}),
        (f"/categories/merchants/{d['merchant'].id}/delete", {}),
    ]
    for url, form in actions:
        assert editor.post(url, data=form).status_code == 404, url

    assert _counts() == before
    with acting_as(users["admin"]):
        db.session.expire_all()
        assert Transaction.query.filter_by(id=d["txn"].id).one().category.name == "Eating out"
        assert MoneyRule.query.one().monthly_limit_paise == 400000
        assert Goal.query.one().saved_paise == 100000
        assert PlannedPurchase.query.one().status == "waiting"
        assert Nudge.query.filter(Nudge.dismissed_at.is_(None)).count() >= 1
        assert WeeklyReview.query.one().suggestion_status == "pending"
        assert AdviserConversation.query.one().title == f"{SECRET} conversation"


def test_dismiss_all_only_touches_your_own_nudges(app, admin_data, users):
    editor = sign_in(app.test_client(), "editor")
    editor.post("/nudges/dismiss-all")
    with acting_as(users["admin"]):
        assert Nudge.query.filter(Nudge.dismissed_at.is_(None)).count() >= 1


def test_admins_cant_see_or_change_other_peoples_data(app, admin_data, users):
    editor = sign_in(app.test_client(), "editor")
    editor.post("/goals/add", data={"name": "Editor bike", "target": "30000"})
    with acting_as(users["editor"]):
        bike = Goal.query.one()
    assert bike.name == "Editor bike" and bike.user_id == users["editor"].id

    admin = sign_in(app.test_client(), "admin")
    assert "Editor bike" not in admin.get("/goals/").get_data(as_text=True)
    assert admin.post(f"/goals/{bike.id}/delete").status_code == 404
    with acting_as(users["editor"]):
        assert Goal.query.count() == 1


def test_two_people_can_import_the_same_statement(app, imported, users, sample_text):
    editor = sign_in(app.test_client(), "editor")
    assert "Imported 25 transactions" in _upload(editor, sample_text).get_data(as_text=True)
    counts = _counts()["transactions"]
    assert counts == {users["admin"].id: 25, users["editor"].id: 25}
    # And again for the editor: their own copy is what counts as "already there".
    assert "Imported 0 transactions" in _upload(editor, sample_text).get_data(as_text=True)


def test_a_merchant_fix_only_changes_your_own_transactions(app, imported, users, sample_text):
    editor = sign_in(app.test_client(), "editor")
    _upload(editor, sample_text)
    admin = sign_in(app.test_client(), "admin")
    swiggy = Transaction.query.filter_by(merchant="SWIGGY").first()
    groceries = Category.query.filter_by(name="Groceries").one()
    admin.post(f"/transactions/{swiggy.id}/category", data={"category_id": groceries.id})

    with acting_as(users["editor"]):
        db.session.expire_all()
        assert {t.category.name for t in Transaction.query.filter_by(merchant="SWIGGY")} == {"Eating out"}
        assert MerchantCategory.query.count() == 0
    with acting_as(users["admin"]):
        assert {t.category.name for t in Transaction.query.filter_by(merchant="SWIGGY")} == {"Groceries"}
    # The editor's next import still uses the shared keyword, not the admin's fix.
    header = "Date,Narration,Withdrawal Amt.,Deposit Amt.\n"
    _upload(editor, header + "02/12/26,UPI-SWIGGY-SWIGGY@ICICI-9,99.00,\n", "dec.csv")
    with acting_as(users["editor"]):
        newest = Transaction.query.filter_by(date=date(2026, 12, 2)).one()
        assert newest.category.name == "Eating out"


def test_only_admins_change_the_shared_categories_and_keywords(app, users, editor_client):
    assert editor_client.post("/categories/add", data={"name": "Secret hobby"}).status_code == 403
    assert editor_client.post("/categories/keywords/add",
                              data={"keyword": "CHAI", "category_id": 1}).status_code == 403
    assert editor_client.post("/categories/keywords/1/delete").status_code == 403
    page = editor_client.get("/categories/").get_data(as_text=True)
    assert "Add a keyword" not in page and "only an admin can change them" in page
    admin = sign_in(app.test_client(), "admin")
    assert "Add a keyword" in admin.get("/categories/").get_data(as_text=True)
    assert admin.post("/categories/add", data={"name": "Kids"}).status_code == 302


# --- Agents, MCP, CLI and the scheduler --------------------------------------------


def test_agent_data_answers_for_whoever_is_acting(admin_data, users):
    with acting_as(users["admin"]):
        assert data.spending_summary("2026-11-01", "2026-11-30")["transaction_count"] == 26
        assert data.rule_status("2026-11")["rules"]
        assert data.list_goals()["goals"] and data.cooling_off_list()["waiting"]
    with acting_as(users["editor"]):
        summary = data.spending_summary("2026-11-01", "2026-11-30")
        assert summary["transaction_count"] == 0 and summary["money_out"] == "0.00"
        assert data.get_transactions("2026-11-01", "2026-11-30")["transactions"] == []
        assert data.rule_status("2026-11")["rules"] == []
        assert data.list_goals()["goals"] == [] and data.cooling_off_list()["waiting"] == []
        what_if = data.what_if_spend("1000", "Eating out", "2026-11-22")
        assert what_if["rules"] == [] and what_if["month_so_far"]["money_out"] == "0.00"
        assert what_if["goals_left_to_save"] == "0.00"
        assert data.monthly_history("2026-11", 3)["months_with_data"] == 0
        assert data.default_review_week(date(2026, 12, 29)) == date(2026, 12, 21)


def _mcp(app, tool, arguments, user=None):
    async def go():
        async with Client(build_server(app, user=user)) as client:
            return await client.call_tool(tool, arguments)
    return asyncio.run(go())


def test_mcp_answers_for_the_named_user_only(app, admin_data, users, monkeypatch):
    week = {"start_date": "2026-11-16", "end_date": "2026-11-22"}
    admins = json.loads(_mcp(app, "get_transactions", week, user="admin").content[0].text)
    assert admins["total_matching"] > 0
    editors = json.loads(_mcp(app, "get_transactions", week, user="editor").content[0].text)
    assert editors["total_matching"] == 0

    monkeypatch.setenv("FINDISCI_USER", "editor")
    assert json.loads(_mcp(app, "list_goals", {}).content[0].text)["goals"] == []

    monkeypatch.delenv("FINDISCI_USER")
    unsure = _mcp(app, "list_goals", {})
    assert unsure.is_error and "--user" in unsure.content[0].text
    nobody = _mcp(app, "list_goals", {}, user="nobody")
    assert nobody.is_error and "no user called nobody" in nobody.content[0].text


def test_cli_imports_into_the_named_users_data(app, users):
    runner = app.test_cli_runner()
    unsure = runner.invoke(args=["import-statement", str(SAMPLE)])
    assert unsure.exit_code != 0 and "More than one person" in unsure.output

    result = runner.invoke(args=["import-statement", "--user", "editor", str(SAMPLE)])
    assert result.exit_code == 0, result.output
    assert "into editor's data" in result.output
    assert _counts()["transactions"] == {users["editor"].id: 25}

    assert "no user called ghost" in runner.invoke(
        args=["import-statement", "--user", "ghost", str(SAMPLE)]).output


def test_cli_uses_the_only_account_without_being_told(app):
    runner = app.test_cli_runner()
    none_yet = runner.invoke(args=["import-statement", str(SAMPLE)])
    assert none_yet.exit_code != 0 and "create-user" in none_yet.output

    abdu = create_user("abdu", "first-pass-123", "admin")
    result = runner.invoke(args=["import-statement", str(SAMPLE)])
    assert result.exit_code == 0, result.output
    assert _counts()["transactions"] == {abdu.id: 25}


def test_ask_cant_follow_up_someone_elses_conversation(app, admin_data):
    result = app.test_cli_runner().invoke(
        args=["ask", "--user", "editor", "Q?", "--follow-up", str(admin_data["conversation"].id)])
    assert result.exit_code != 0 and "no conversation" in result.output


def test_scheduler_runs_each_persons_jobs_on_their_own_data(app, eating_out_rule, users):
    runner = app.test_cli_runner()
    runner.invoke(args=["import-statement", "--user", "editor", str(SAMPLE)])
    with acting_as(users["editor"]):
        db.session.add(MoneyRule(name="Editor eating out", monthly_limit_paise=300000,
                                 category=Category.query.filter_by(name="Eating out").one()))
        db.session.commit()

    results = scheduler.run_due_jobs(datetime(2026, 11, 24, 9, 0), only=["nudges"])
    assert [(r.user, r.outcome) for r in results] == [("admin", scheduler.RAN), ("editor", scheduler.RAN)]
    with all_owners():
        runs = JobRun.query.filter_by(job="nudges", period_key="2026-11-24T09").all()
        assert sorted(r.user_id for r in runs) == [users["admin"].id, users["editor"].id]
    for person, rule_name in (("admin", "Eating out up to ₹4,000"), ("editor", "Editor eating out")):
        with acting_as(users[person]):
            messages = [n.message for n in Nudge.query]
            assert messages and all(rule_name in m for m in messages), (person, messages)

    only_editor = scheduler.run_due_jobs(datetime(2026, 11, 24, 10, 0), only=["nudges"],
                                         user=users["editor"])
    assert [r.user for r in only_editor] == ["editor"]
    # The viewer has no data, so they have no jobs.
    assert users["viewer"].id not in {u.id for u in scheduler.users_with_data()}


def test_scheduler_skips_switched_off_accounts(app, imported, users):
    users["admin"].active = False
    db.session.commit()
    assert scheduler.users_with_data() == []


# --- The rule itself -------------------------------------------------------------


def test_with_no_owner_nothing_is_read_or_written(app):
    abdu = create_user("abdu", "first-pass-123", "admin")
    with acting_as(abdu):
        db.session.add(Goal(name="Mine", target_paise=100, saved_paise=0))
        db.session.commit()
    db.session.expire_all()

    assert Goal.query.count() == 0
    assert db.session.query(func.sum(Goal.target_paise)).scalar() is None
    assert data.list_goals()["goals"] == []
    db.session.add(Goal(name="Orphan", target_paise=100, saved_paise=0))
    with pytest.raises(NotYourData):
        db.session.commit()
    db.session.rollback()
    with all_owners():
        assert [g.name for g in Goal.query] == ["Mine"]


def test_code_cant_write_someone_elses_record(app, users):
    with acting_as(users["admin"]):
        goal = Goal(name="Admin goal", target_paise=100, saved_paise=0)
        db.session.add(goal)
        db.session.commit()
    with acting_as(users["editor"]):
        goal.name = "Changed by editor"
        with pytest.raises(NotYourData):
            db.session.commit()
        db.session.rollback()

        db.session.add(Goal(name="Planted", target_paise=1, saved_paise=0, user_id=users["admin"].id))
        with pytest.raises(NotYourData):
            db.session.commit()
        db.session.rollback()
    with acting_as(users["admin"]):
        goal.user_id = users["editor"].id  # giving it away isn't allowed either
        with pytest.raises(NotYourData):
            db.session.commit()
        db.session.rollback()
        assert [g.name for g in Goal.query] == ["Admin goal"]


def test_a_cached_record_isnt_handed_to_someone_else(app, users):
    """session.get can answer from memory; pages use owned_or_404, which always asks the database."""
    from werkzeug.exceptions import NotFound

    from findisci.owner import owned_or_404

    with acting_as(users["admin"]):
        goal = Goal(name="Admin goal", target_paise=100, saved_paise=0)
        db.session.add(goal)
        db.session.commit()
        assert owned_or_404(Goal, goal.id) is goal
    with acting_as(users["editor"]):
        assert db.session.get(Goal, goal.id) is goal  # why pages don't use it
        with pytest.raises(NotFound):
            owned_or_404(Goal, goal.id)
