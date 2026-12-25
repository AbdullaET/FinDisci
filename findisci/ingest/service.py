"""Store parsed statement rows, skipping ones already imported."""

import hashlib
from collections import Counter
from dataclasses import dataclass

from ..categorize import Categorizer, extract_merchant
from ..extensions import db
from ..models import ImportBatch, Transaction
from ..money import to_paise
from .csv_statement import parse_statement


@dataclass
class ImportResult:
    batch: ImportBatch
    added: int
    duplicates: int
    skipped_lines: int
    columns: dict


def fingerprint(txn, occurrence: int) -> str:
    """Stable id for a statement row.

    ``occurrence`` counts identical rows within one file, so two real ₹50 chai
    payments on the same day both import, while importing the file again adds
    nothing.
    """
    key = "|".join([
        txn.date.isoformat(), txn.direction, str(to_paise(txn.amount)),
        " ".join(txn.description.upper().split()), str(occurrence),
    ])
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def import_parsed(parsed, filename: str) -> ImportResult:
    categorizer = Categorizer()
    batch = ImportBatch(filename=filename, skipped_lines=parsed.skipped_lines)
    db.session.add(batch)

    seen = Counter()
    prints = []
    for txn in parsed.transactions:
        base = (txn.date, txn.direction, txn.amount, " ".join(txn.description.upper().split()))
        seen[base] += 1
        prints.append(fingerprint(txn, seen[base]))

    existing = set()
    for start in range(0, len(prints), 500):
        chunk = prints[start:start + 500]
        existing.update(
            fp for (fp,) in db.session.query(Transaction.fingerprint)
            .filter(Transaction.fingerprint.in_(chunk))
        )

    added = duplicates = 0
    for txn, fp in zip(parsed.transactions, prints):
        if fp in existing:
            duplicates += 1
            continue
        merchant = extract_merchant(txn.description)
        category, source = categorizer.categorize(txn.description, merchant, txn.direction)
        db.session.add(Transaction(
            date=txn.date, description=txn.description[:512], merchant=merchant[:128],
            amount_paise=to_paise(txn.amount), direction=txn.direction,
            category=category, category_source=source, source="statement",
            fingerprint=fp, import_batch=batch,
        ))
        existing.add(fp)
        added += 1

    batch.added, batch.duplicates = added, duplicates
    db.session.commit()
    return ImportResult(batch=batch, added=added, duplicates=duplicates,
                        skipped_lines=parsed.skipped_lines, columns=parsed.columns)


def import_statement_text(text: str, filename: str) -> ImportResult:
    """Parse and store one statement. Raises StatementFormatError on a bad file."""
    return import_parsed(parse_statement(text), filename)
