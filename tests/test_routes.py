import io
from datetime import date

from findisci.models import MerchantCategory, MoneyRule, Transaction


def _upload(client, text, name="statement.csv"):
    return client.post("/import/", data={"statement": (io.BytesIO(text.encode()), name)},
                       content_type="multipart/form-data", follow_redirects=True)


def test_empty_dashboard_points_to_import(client):
    page = client.get("/").get_data(as_text=True)
    assert "Start with one month of your bank statement" in page


def test_every_page_loads(client, sample_text):
    _upload(client, sample_text)
    for url in ["/", "/transactions/", "/import/", "/rules/", "/categories/", "/goals/",
                "/transactions/export", "/?month=2026-11", "/transactions/?month=bad", "/reviews/"]:
        assert client.get(url).status_code == 200, url


def test_upload_then_rule_shows_on_dashboard(client, sample_text):
    page = _upload(client, sample_text).get_data(as_text=True)
    assert "Imported 25 transactions" in page

    eating_out = client.get("/rules/").get_data(as_text=True)
    assert "Eating out" in eating_out
    from findisci.models import Category
    cat = Category.query.filter_by(name="Eating out").one()
    client.post("/rules/add", data={"category_id": cat.id, "limit": "4,000"})
    assert MoneyRule.query.one().name == "Eating out up to ₹4,000 a month"

    page = client.get("/?month=2026-11").get_data(as_text=True)
    assert "₹4,202.00" in page
    assert "Over the limit" in page
    assert "₹4,000.00" in page


def test_bad_upload_shows_a_message(client):
    page = _upload(client, "just,some\nwords,here\n").get_data(as_text=True)
    assert "Couldn&#39;t find the header row" in page
    page = _upload(client, "x", name="statement.xlsx").get_data(as_text=True)
    assert "Save the file as CSV" in page


def test_category_fix_sticks_for_next_import(client):
    from findisci.models import Category
    header = "Date,Narration,Withdrawal Amt.,Deposit Amt.\n"
    _upload(client, header + "06/11/26,UPI-CHAI POINT-CHAIPOINT@PAYTM-1,120.00,\n")
    txn = Transaction.query.one()
    assert txn.category.name == "Uncategorized"

    eating_out = Category.query.filter_by(name="Eating out").one()
    client.post(f"/transactions/{txn.id}/category", data={"category_id": eating_out.id, "month": "2026-11"})
    assert MerchantCategory.query.filter_by(merchant="CHAI POINT").one().category == eating_out

    _upload(client, header + "15/11/26,UPI-CHAI POINT-CHAIPOINT@PAYTM-2,120.00,\n", "dec.csv")
    newer = Transaction.query.filter(Transaction.id != txn.id).one()
    assert (newer.category.name, newer.category_source) == ("Eating out", "merchant")


def test_quick_add_keeps_the_date_you_pick(client):
    client.post("/transactions/add", data={"date": "2026-11-09", "description": "Vegetables at market",
                                           "amount": "240", "direction": "debit"})
    txn = Transaction.query.one()
    assert txn.date == date(2026, 11, 9)
    assert txn.amount_paise == 24000


def test_quick_add_rejects_bad_amount(client):
    page = client.post("/transactions/add", data={"date": "2026-11-09", "description": "x",
                                                  "amount": "-5"}, follow_redirects=True)
    assert "more than zero" in page.get_data(as_text=True)
    assert Transaction.query.count() == 0


def test_goals(client):
    client.post("/goals/add", data={"name": "Emergency fund", "target": "1,00,000"})
    page = client.get("/goals/").get_data(as_text=True)
    assert "Emergency fund" in page and "₹1,00,000.00" in page


def test_keyword_added_in_ui_is_used(client):
    from findisci.models import Category
    eating_out = Category.query.filter_by(name="Eating out").one()
    client.post("/categories/keywords/add", data={"keyword": "chai point", "category_id": eating_out.id})
    _upload(client, "Date,Narration,Withdrawal Amt.,Deposit Amt.\n06/11/26,UPI-CHAI POINT-1,120.00,\n")
    assert Transaction.query.one().category.name == "Eating out"


def test_dashboard_category_totals_match_rule_math(client, sample_text):
    _upload(client, sample_text)
    page = client.get("/?month=2026-11").get_data(as_text=True)
    assert "<td>Eating out</td><td class=\"text-end\">₹4,202.00</td>" in page
