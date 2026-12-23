from pathlib import Path

from app.db import Database
from app.fraud import detect_fraud


def test_detects_impossible_dates_and_total_mismatch(tmp_path: Path):
    database = Database(tmp_path / "test.db")
    database.initialize()
    extracted = {
        "fields": {"admission_date": "2026-11-05", "discharge_date": "2026-11-02", "total_billed": 10000},
        "line_items": [{"amount": 1500}, {"amount": 1200}],
        "raw_page_text": [],
    }
    result = detect_fraud("CLMTEST", extracted, [], database)
    assert set(result) == {"impossible_dates", "total_mismatch"}


def test_detects_exact_document_reuse_across_claims(tmp_path: Path):
    database = Database(tmp_path / "test.db")
    database.initialize()
    database.execute("INSERT INTO claims(claim_id,policy_number,status,created_at,updated_at) VALUES(?,?,?,?,?)", ("CLM001", "P1", "ready", "now", "now"))
    database.execute("INSERT INTO claims(claim_id,policy_number,status,created_at,updated_at) VALUES(?,?,?,?,?)", ("CLM002", "P2", "queued", "now", "now"))
    database.execute("INSERT INTO documents(claim_id,filename,path,sha256,created_at) VALUES(?,?,?,?,?)", ("CLM001", "bill.pdf", "x", "samehash", "now"))
    result = detect_fraud("CLM002", {"fields": {}, "line_items": [], "raw_page_text": []}, [("samehash", "copy.pdf")], database)
    assert result == ["duplicate_bill"]


def test_malformed_dates_and_non_finite_totals_are_reported_without_crashing(tmp_path: Path):
    database = Database(tmp_path / "test.db")
    database.initialize()
    extracted = {
        "fields": {"admission_date": "not-a-date", "discharge_date": "2026-11-02", "printed_bill_total": float("inf")},
        "line_items": [{"amount": "not-an-amount"}, {"amount": float("nan")}],
        "raw_page_text": [],
    }

    result = detect_fraud("CLMBAD", extracted, [], database)

    assert set(result) == {"impossible_dates", "total_mismatch"}

