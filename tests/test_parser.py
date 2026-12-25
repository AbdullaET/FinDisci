from datetime import date
from decimal import Decimal

import pytest

from findisci.ingest.csv_statement import (
    StatementFormatError, normalize_header, parse_amount, parse_date, parse_statement,
)
from findisci.models import CREDIT, DEBIT


def test_sample_statement_parses(sample_text):
    result = parse_statement(sample_text)
    assert len(result.transactions) == 25
    # two rows of asterisks and the summary line are not transactions
    assert result.skipped_lines == 3
    assert result.columns == {"date": "Date", "description": "Narration",
                              "debit": "Withdrawal Amt.", "credit": "Deposit Amt."}

    salary = result.transactions[0]
    assert salary.date == date(2026, 11, 1)
    assert salary.direction == CREDIT
    assert salary.amount == Decimal("85000.00")

    rent = result.transactions[1]
    assert rent.direction == DEBIT
    assert rent.amount == Decimal("22000.00")


def test_amount_with_dr_cr_column():
    text = (
        "Txn Date,Description,Amount (INR),Dr / Cr\n"
        "01-Nov-2026,UPI/630500000001/SWIGGY/swiggy@icici,412.00,DR\n"
        "02-Nov-2026,NEFT/ACME CORP/SALARY,\"85,000.00\",CR\n"
    )
    rows = parse_statement(text).transactions
    assert [(r.direction, r.amount) for r in rows] == [
        (DEBIT, Decimal("412.00")), (CREDIT, Decimal("85000.00"))]


def test_signed_amount_column():
    text = "Date,Details,Amount\n2026-11-03,UBER TRIP,-286.00\n2026-11-04,REFUND,150\n"
    rows = parse_statement(text).transactions
    assert rows[0].direction == DEBIT and rows[0].amount == Decimal("286.00")
    assert rows[1].direction == CREDIT


def test_debit_credit_layout_with_spaced_dates_and_value_date():
    text = (
        "Txn Date,Value Date,Description,Ref No./Cheque No.,Debit,Credit,Balance\n"
        "5 Nov 2026,6 Nov 2026,BY TRANSFER-UPI/CR/1234/ZOMATO,,,\"1,200.00\",5000\n"
        "7 Nov 2026,7 Nov 2026,TO TRANSFER-UPI/DR/5678/BLINKIT, ,236.50,,4763.50\n"
    )
    rows = parse_statement(text).transactions
    assert rows[0].date == date(2026, 11, 5)  # Txn Date wins over Value Date
    assert rows[0].direction == CREDIT
    assert rows[1].amount == Decimal("236.50")


def test_missing_header_raises():
    with pytest.raises(StatementFormatError):
        parse_statement("hello,world\n1,2\n")


@pytest.mark.parametrize("text, expected", [
    ("25/12/2026", date(2026, 12, 25)),
    ("25/12/26", date(2026, 12, 25)),
    ("25-Dec-2026", date(2026, 12, 25)),
    ("2026-12-25", date(2026, 12, 25)),
    ("25/12/2026 10:31:00", date(2026, 12, 25)),
    ("********", None),
    ("", None),
])
def test_parse_date(text, expected):
    assert parse_date(text) == expected


@pytest.mark.parametrize("text, expected", [
    ("1,234.50", Decimal("1234.50")),
    ("₹ 500", Decimal("500")),
    ("(250.00)", Decimal("-250.00")),
    ("1,000.00 Dr", Decimal("1000.00")),
    ("", None),
    ("-", None),
    ("abc", None),
])
def test_parse_amount(text, expected):
    assert parse_amount(text) == expected


def test_normalize_header():
    assert normalize_header("Withdrawal Amount (INR )") == "withdrawal amount"
    assert normalize_header("Dr / Cr") == "dr/cr"
    assert normalize_header("Withdrawal Amt.") == "withdrawal amt"
