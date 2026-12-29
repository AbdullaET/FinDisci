from findisci.ingest.service import import_statement_text
from findisci.models import ImportBatch, Transaction


def test_import_sample(app, owner, sample_text):
    result = import_statement_text(sample_text, "sample_statement.csv")
    assert result.added == 25
    assert result.duplicates == 0

    swiggy = Transaction.query.filter_by(merchant="SWIGGY").all()
    assert len(swiggy) == 5  # four orders and one refund
    assert {t.category.name for t in swiggy} == {"Eating out"}
    assert Transaction.query.filter_by(merchant="ACME SOFTWARE PVT").one().category.name == "Income"
    assert Transaction.query.filter_by(merchant="SELF").one().category.name == "Transfers"
    assert Transaction.query.filter_by(merchant="CHAI POINT").first().category.name == "Uncategorized"


def test_reimport_adds_nothing(app, owner, sample_text):
    import_statement_text(sample_text, "sample_statement.csv")
    again = import_statement_text(sample_text, "sample_statement.csv")
    assert (again.added, again.duplicates) == (0, 25)
    assert Transaction.query.count() == 25
    assert ImportBatch.query.count() == 2


def test_identical_rows_in_one_file_both_import(app, owner):
    text = ("Date,Narration,Withdrawal Amt.,Deposit Amt.\n"
            "06/11/26,UPI-CHAI POINT-CHAIPOINT@PAYTM,50.00,\n"
            "06/11/26,UPI-CHAI POINT-CHAIPOINT@PAYTM,50.00,\n")
    assert import_statement_text(text, "a.csv").added == 2
    assert import_statement_text(text, "a.csv").added == 0


def test_overlapping_statements_only_add_new_rows(app, owner):
    header = "Date,Narration,Withdrawal Amt.,Deposit Amt.\n"
    first = header + "01/11/26,UPI-SWIGGY-1,100.00,\n02/11/26,UPI-ZOMATO-2,200.00,\n"
    second = header + "02/11/26,UPI-ZOMATO-2,200.00,\n03/11/26,UPI-UBER-3,300.00,\n"
    import_statement_text(first, "first.csv")
    result = import_statement_text(second, "second.csv")
    assert (result.added, result.duplicates) == (1, 1)
