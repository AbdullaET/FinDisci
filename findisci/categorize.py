"""Merchant extraction and categorization.

Order of precedence for a transaction's category:

1. Your correction for that merchant (``MerchantCategory``).
2. A keyword rule whose keyword appears as a whole word in the description.
   Longer keywords are tried first, so ``JIOMART`` beats ``JIO``.
3. ``Income`` for money in, ``Uncategorized`` for money out.
"""

import re

from .extensions import db
from .models import (
    CREDIT,
    SOURCE_DEFAULT,
    SOURCE_KEYWORD,
    SOURCE_MANUAL,
    SOURCE_MERCHANT,
    Category,
    CategoryKeyword,
    MerchantCategory,
    Transaction,
)

UNCATEGORIZED = "Uncategorized"
INCOME = "Income"

# Words that appear in bank narrations but never name the merchant.
_GENERIC_WORDS = {
    "UPI", "P2M", "P2A", "PAYMENT", "PAY", "PAID", "DR", "CR", "TO", "FROM", "BY",
    "TRANSFER", "TRF", "IMPS", "NEFT", "RTGS", "POS", "ACH", "NACH", "ECS", "MMT",
    "BIL", "ONL", "INB", "REF", "TXN", "VIA", "SENT", "RECEIVED", "COLLECT",
    "REQUEST", "NA", "OK", "IN", "INDIA", "THE", "FOR", "AND", "PURCHASE",
    "DEBIT", "CREDIT", "CARD", "NETBANK", "MOB", "MOBILE", "APP",
}
_IFSC = re.compile(r"^[A-Z]{4}0[A-Z0-9]{6}$")
_SPLIT = re.compile(r"[/\-|:*,]+")


def _clean_words(chunk: str) -> list[str]:
    words = []
    for word in chunk.split():
        if any(ch.isdigit() for ch in word):
            continue  # card numbers, references, amounts
        if word in _GENERIC_WORDS or len(word) < 2:
            continue
        words.append(word)
    return words


def extract_merchant(description: str) -> str:
    """Best guess at the merchant name in a bank narration, upper-case.

    >>> extract_merchant("UPI-SWIGGY-SWIGGY@ICICI-ICIC0001234-123456789012-PAYMENT")
    'SWIGGY'
    """
    text = re.sub(r"\s+", " ", (description or "").upper()).strip()
    handle_fallback = ""
    for chunk in _SPLIT.split(text):
        chunk = chunk.strip()
        if not chunk or _IFSC.match(chunk):
            continue
        if "@" in chunk:
            handle_fallback = handle_fallback or chunk.split("@", 1)[0]
            continue
        words = _clean_words(chunk)
        if words and len(" ".join(words)) >= 3:
            return " ".join(words[:3])
    if handle_fallback:
        return handle_fallback
    words = _clean_words(re.sub(r"[^A-Z0-9 ]+", " ", text))
    return " ".join(words[:3]) if words else "UNKNOWN"


def get_or_create_category(name: str) -> Category:
    name = name.strip()
    category = Category.query.filter(db.func.lower(Category.name) == name.lower()).first()
    if category is None:
        category = Category(name=name)
        db.session.add(category)
        db.session.flush()
    return category


class Categorizer:
    """Loads keyword and merchant rules once, then categorizes many rows."""

    def __init__(self):
        self.merchants = {m.merchant: m.category for m in MerchantCategory.query.all()}
        keywords = CategoryKeyword.query.all()
        keywords.sort(key=lambda k: len(k.keyword), reverse=True)
        self.keywords = [
            (re.compile(rf"(?<![A-Z0-9]){re.escape(k.keyword)}(?![A-Z0-9])"), k.category)
            for k in keywords
        ]
        self._defaults = {}

    def _default(self, name):
        if name not in self._defaults:
            self._defaults[name] = get_or_create_category(name)
        return self._defaults[name]

    def categorize(self, description: str, merchant: str, direction: str):
        """Return ``(category, source)`` for one transaction."""
        if merchant in self.merchants:
            return self.merchants[merchant], SOURCE_MERCHANT
        text = (description or "").upper()
        for pattern, category in self.keywords:
            if pattern.search(text):
                return category, SOURCE_KEYWORD
        name = INCOME if direction == CREDIT else UNCATEGORIZED
        return self._default(name), SOURCE_DEFAULT


def set_category(txn: Transaction, category: Category) -> int:
    """Apply your correction to one transaction and remember it for its merchant.

    Every other transaction from the same merchant gets the same category,
    and future imports use it too. Returns how many other transactions changed.
    """
    txn.category = category
    txn.category_source = SOURCE_MANUAL

    rule = MerchantCategory.query.filter_by(merchant=txn.merchant).first()
    if rule is None:
        rule = MerchantCategory(merchant=txn.merchant, category=category)
        db.session.add(rule)
    else:
        rule.category = category

    others = Transaction.query.filter(
        Transaction.merchant == txn.merchant,
        Transaction.id != txn.id,
        Transaction.category_id != category.id,
    ).all()
    for other in others:
        other.category = category
        other.category_source = SOURCE_MERCHANT
    return len(others)
