from datetime import date

import pytest

from findisci.categorize import Categorizer, extract_merchant, get_or_create_category, set_category
from findisci.extensions import db
from findisci.models import (
    CREDIT, DEBIT, SOURCE_DEFAULT, SOURCE_KEYWORD, SOURCE_MANUAL, SOURCE_MERCHANT,
    CategoryKeyword, MerchantCategory, Transaction,
)


@pytest.mark.parametrize("description, merchant", [
    ("UPI-SWIGGY-SWIGGY@ICICI-ICIC0000001-630600000002-PAYMENT", "SWIGGY"),
    ("UPI/630500000001/Payment from Ph/ZOMATO/zomato@hdfc", "ZOMATO"),
    ("POS 416021XXXXXX0000 AMAZON PAY IN", "AMAZON"),
    ("NEFT CR-SBIN0000001-ACME SOFTWARE PVT LTD-SALARY NOV", "ACME SOFTWARE PVT"),
    ("UPI-CHAI POINT-CHAIPOINT@PAYTM-PYTM0000001-631000000006-UPI", "CHAI POINT"),
    ("UPI-630500000001-rahul@okaxis", "RAHUL"),
    ("123456", "UNKNOWN"),
])
def test_extract_merchant(description, merchant):
    assert extract_merchant(description) == merchant


def test_keywords_match_whole_words_only(app):
    categorizer = Categorizer()
    category, source = categorizer.categorize("UPI-OLA CABS-OLA@YBL", "OLA CABS", DEBIT)
    assert (category.name, source) == ("Transport", SOURCE_KEYWORD)
    # "OLA" inside "COCA COLA" must not count as Ola cabs
    category, source = categorizer.categorize("POS COCA COLA STORE", "COCA COLA STORE", DEBIT)
    assert (category.name, source) == ("Uncategorized", SOURCE_DEFAULT)


def test_longer_keyword_wins(app):
    category, _ = Categorizer().categorize("UPI-JIOMART-JIOMART@YBL", "JIOMART", DEBIT)
    assert category.name == "Groceries"  # not Bills & utilities via "JIO"


def test_unmatched_money_in_is_income(app):
    category, source = Categorizer().categorize("IMPS FROM A FRIEND", "FRIEND", CREDIT)
    assert (category.name, source) == ("Income", SOURCE_DEFAULT)


def test_merchant_correction_beats_keyword(app, owner):
    fun = get_or_create_category("Fun")
    db.session.add(MerchantCategory(merchant="SWIGGY", category=fun))
    db.session.commit()
    category, source = Categorizer().categorize("UPI-SWIGGY-PAYMENT", "SWIGGY", DEBIT)
    assert (category.name, source) == ("Fun", SOURCE_MERCHANT)


def test_set_category_sticks_for_the_merchant(app, owner):
    unc = get_or_create_category("Uncategorized")
    eating_out = get_or_create_category("Eating out")
    rows = [Transaction(date=date(2026, 11, d), description="UPI-CHAI POINT-1", merchant="CHAI POINT",
                        amount_paise=12000, direction=DEBIT, category=unc, source="statement")
            for d in (6, 15)]
    db.session.add_all(rows)
    db.session.commit()

    changed = set_category(rows[0], eating_out)
    db.session.commit()

    assert changed == 1
    assert rows[0].category_source == SOURCE_MANUAL
    assert rows[1].category.name == "Eating out"
    assert rows[1].category_source == SOURCE_MERCHANT
    assert MerchantCategory.query.filter_by(merchant="CHAI POINT").one().category == eating_out


def test_get_or_create_category_ignores_case(app):
    assert get_or_create_category("eating OUT").name == "Eating out"


def test_seed_is_idempotent(app):
    from findisci.seed import seed_defaults
    before = CategoryKeyword.query.count()
    assert seed_defaults() == 0
    assert CategoryKeyword.query.count() == before
