"""Parse a bank statement exported as CSV.

Indian bank exports differ in their column names and often have a few lines of
account details above the header row. This parser looks for the header row by
name, so the same code reads the common layouts:

* separate withdrawal and deposit columns (e.g. ``Withdrawal Amt.`` and
  ``Deposit Amt.``, or ``Debit`` and ``Credit``);
* one amount column with a ``Dr/Cr`` column next to it;
* one signed amount column, where a negative number is money out.

Dates are read day first (``25/12/2026``, ``25-Dec-2026``) and also as
``2026-12-25``. It is plain Python with no database access, so it is easy to
test and to extend with a parser for a specific bank later.
"""

import csv
import io
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from ..models import CREDIT, DEBIT

# For each field, the header names it may have, most preferred first.
HEADER_ALIASES = {
    "date": [
        "date", "txn date", "transaction date", "tran date", "trans date",
        "posting date", "value date", "value dt",
    ],
    "description": [
        "narration", "description", "particulars", "transaction remarks",
        "remarks", "transaction details", "details",
    ],
    "debit": [
        "withdrawal amt", "withdrawal amount", "withdrawals", "withdrawal",
        "debit amount", "debit", "dr amount", "dr",
    ],
    "credit": [
        "deposit amt", "deposit amount", "deposits", "deposit",
        "credit amount", "credit", "cr amount", "cr",
    ],
    "amount": ["amount", "transaction amount", "txn amount"],
    "drcr": ["dr/cr", "cr/dr", "debit/credit", "type", "transaction type"],
}

DATE_FORMATS = [
    "%d/%m/%Y", "%d/%m/%y", "%d-%m-%Y", "%d-%m-%y", "%d.%m.%Y", "%d.%m.%y",
    "%Y-%m-%d", "%d-%b-%Y", "%d-%b-%y", "%d %b %Y", "%d %b %y", "%d/%b/%Y",
    "%d %B %Y",
]

HEADER_SEARCH_LIMIT = 40  # rows scanned for the header


class StatementFormatError(ValueError):
    """The file doesn't look like a statement this parser understands."""


@dataclass
class ParsedTransaction:
    date: date
    description: str
    amount: Decimal  # always positive
    direction: str   # DEBIT or CREDIT


@dataclass
class ParseResult:
    transactions: list = field(default_factory=list)
    skipped_lines: int = 0
    columns: dict = field(default_factory=dict)  # field -> header text used


def normalize_header(text: str) -> str:
    text = (text or "").lower().replace("₹", "")
    text = re.sub(r"\(.*?\)", "", text)          # drop "(INR)" and the like
    text = re.sub(r"\s*/\s*", "/", text)          # "Dr / Cr" -> "dr/cr"
    text = re.sub(r"[^a-z/ ]+", " ", text)        # drop dots, digits, symbols
    return re.sub(r"\s+", " ", text).strip()


def _find_columns(row):
    names = [normalize_header(cell) for cell in row]
    found = {}
    for key, aliases in HEADER_ALIASES.items():
        for alias in aliases:
            if alias in names:
                index = names.index(alias)
                if index not in found.values():
                    found[key] = index
                    break
    has_amount = "debit" in found or "credit" in found or "amount" in found
    if "date" in found and "description" in found and has_amount:
        return found
    return None


def parse_date(text: str):
    text = (text or "").strip()
    if not text:
        return None
    candidates = [text]
    if " " in text:
        candidates.append(text.split(" ")[0])  # "25/12/2026 10:31:00"
    for candidate in candidates:
        for fmt in DATE_FORMATS:
            try:
                return datetime.strptime(candidate, fmt).date()
            except ValueError:
                continue
    return None


def parse_amount(text: str):
    """Parse '1,234.50', '₹ 500', '(250.00)', '1,000.00 Dr'. Returns Decimal or None."""
    text = (text or "").strip()
    if not text:
        return None
    negative = text.startswith("(") and text.endswith(")")
    cleaned = re.sub(r"(?i)\b(inr|rs|dr|cr)\b\.?", "", text)
    cleaned = cleaned.replace("₹", "").replace(",", "").strip("() \t")
    if cleaned in {"", "-"}:
        return None
    try:
        value = Decimal(cleaned)
    except InvalidOperation:
        return None
    if not value.is_finite():
        return None
    return -value if negative else value


def _cell(row, index):
    if index is None or index >= len(row):
        return ""
    return row[index]


def _direction_and_amount(row, cols):
    debit = parse_amount(_cell(row, cols.get("debit")))
    credit = parse_amount(_cell(row, cols.get("credit")))
    if debit:
        return DEBIT, abs(debit)
    if credit:
        return CREDIT, abs(credit)
    if "amount" in cols:
        amount = parse_amount(_cell(row, cols["amount"]))
        if not amount:
            return None
        marker = _cell(row, cols.get("drcr")).strip().lower()
        raw = _cell(row, cols["amount"]).lower()
        if marker.startswith("d") or raw.endswith("dr"):
            return DEBIT, abs(amount)
        if marker.startswith("c") or raw.endswith("cr"):
            return CREDIT, abs(amount)
        return (DEBIT, -amount) if amount < 0 else (CREDIT, amount)
    return None


def decode_bytes(data: bytes) -> str:
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1")


def parse_statement(text: str) -> ParseResult:
    """Parse statement text. Raises StatementFormatError if no header is found."""
    rows = list(csv.reader(io.StringIO(text)))
    header_index, cols = None, None
    for i, row in enumerate(rows[:HEADER_SEARCH_LIMIT]):
        cols = _find_columns(row)
        if cols:
            header_index = i
            break
    if header_index is None:
        raise StatementFormatError(
            "Couldn't find the header row. FinDisci looks for a date column, a "
            "description or narration column, and withdrawal/deposit or amount columns."
        )

    header = rows[header_index]
    result = ParseResult(columns={k: header[v].strip() for k, v in cols.items()})
    for row in rows[header_index + 1:]:
        if not any(cell.strip() for cell in row):
            continue  # blank line, not worth counting
        txn_date = parse_date(_cell(row, cols["date"]))
        description = re.sub(r"\s+", " ", _cell(row, cols["description"])).strip()
        money = _direction_and_amount(row, cols)
        if txn_date is None or not description or money is None:
            result.skipped_lines += 1  # separators, totals, footers
            continue
        direction, amount = money
        result.transactions.append(
            ParsedTransaction(date=txn_date, description=description,
                              amount=amount.quantize(Decimal("0.01")), direction=direction)
        )
    return result
