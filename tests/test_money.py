from decimal import Decimal

import pytest

from findisci.money import format_inr, from_paise, parse_rupees, to_paise


def test_to_paise_is_exact():
    assert to_paise(Decimal("1236.50")) == 123650
    assert to_paise("0.1") + to_paise("0.2") == to_paise("0.3")
    assert to_paise(19.99) == 1999  # v1 stored floats


def test_from_paise():
    assert from_paise(123650) == Decimal("1236.50")


@pytest.mark.parametrize("value, expected", [
    (Decimal("0"), "₹0.00"),
    (Decimal("999"), "₹999.00"),
    (Decimal("4000"), "₹4,000.00"),
    (Decimal("105000"), "₹1,05,000.00"),
    (Decimal("12345678.9"), "₹1,23,45,678.90"),
    (Decimal("-1500"), "-₹1,500.00"),
])
def test_format_inr_uses_indian_grouping(value, expected):
    assert format_inr(value) == expected


def test_parse_rupees():
    assert parse_rupees("₹ 4,000") == Decimal("4000.00")
    with pytest.raises(ValueError):
        parse_rupees("four thousand")
    with pytest.raises(ValueError):
        parse_rupees("")
