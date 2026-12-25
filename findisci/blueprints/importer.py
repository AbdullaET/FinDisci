"""Statement upload page."""

from flask import Blueprint, flash, redirect, render_template, request, url_for

from ..ingest.csv_statement import StatementFormatError, decode_bytes
from ..ingest.service import import_statement_text
from ..models import ImportBatch
from ..nudges import check as check_nudges

bp = Blueprint("importer", __name__, url_prefix="/import")


@bp.route("/", methods=["GET", "POST"])
def index():
    if request.method == "POST":
        upload = request.files.get("statement")
        if upload is None or not upload.filename:
            flash("Choose a statement file to import.", "error")
            return redirect(url_for("importer.index"))
        if not upload.filename.lower().endswith((".csv", ".txt")):
            flash("For now FinDisci reads CSV statements. Save the file as CSV from "
                  "your bank's site or from Excel, then try again.", "error")
            return redirect(url_for("importer.index"))
        try:
            result = import_statement_text(decode_bytes(upload.read()), upload.filename)
        except StatementFormatError as exc:
            flash(str(exc), "error")
            return redirect(url_for("importer.index"))
        flash(f"Imported {result.added} transactions from {upload.filename}. "
              f"{result.duplicates} were already there and {result.skipped_lines} lines "
              f"weren't transactions.", "success")
        said = check_nudges()
        if said.created:
            flash(f"{len(said.created)} new nudge{'s' if len(said.created) != 1 else ''} on the "
                  "dashboard about your rules.", "success")
        return redirect(url_for("importer.index"))

    batches = ImportBatch.query.order_by(ImportBatch.imported_at.desc()).limit(20).all()
    return render_template("import.html", batches=batches)
