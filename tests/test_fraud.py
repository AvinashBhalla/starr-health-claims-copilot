from pathlib import Path

from app.db import Database
from app.fraud import bill_content_fingerprints, detect_fraud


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


def test_detects_lightly_altered_bill_from_ocr_content(tmp_path: Path):
    database = Database(tmp_path / "test.db")
    database.initialize()
    database.execute("INSERT INTO claims(claim_id,policy_number,status,created_at,updated_at) VALUES(?,?,?,?,?)", ("CLM001", "P1", "ready", "now", "now"))
    database.execute("INSERT INTO claims(claim_id,policy_number,status,created_at,updated_at) VALUES(?,?,?,?,?)", ("CLM002", "P2", "queued", "now", "now"))
    original_text = "STAR CITY HOSPITAL FINAL BILL Patient Name: Anil Kumar Invoice No: SC-1907 Admission Date: 12/04/2026 Procedure: endoscopy room rent nursing pharmacy charges total amount 12450 rupees paid in full authorized billing department"
    changed_text = original_text.replace("12450", "12500")
    original = {"pages": [{"filename": "bill-one.jpg", "page": 1, "page_type": "bill"}], "raw_page_text": [{"filename": "bill-one.jpg", "page": 1, "text": original_text}]}
    current = {"pages": [{"filename": "bill-copy.png", "page": 1, "page_type": "bill"}], "raw_page_text": [{"filename": "bill-copy.png", "page": 1, "text": changed_text}], "fields": {}, "line_items": []}
    fingerprint = bill_content_fingerprints(original)["bill-one.jpg"]
    database.execute("INSERT INTO documents(claim_id,filename,path,sha256,content_fingerprint,created_at) VALUES(?,?,?,?,?,?)", ("CLM001", "bill-one.jpg", "x", "original-hash", fingerprint, "now"))

    result = detect_fraud("CLM002", current, [("changed-hash", "bill-copy.png")], database)

    assert result == ["duplicate_bill"]


def test_different_bill_text_is_not_flagged_as_duplicate(tmp_path: Path):
    database = Database(tmp_path / "test.db")
    database.initialize()
    database.execute("INSERT INTO claims(claim_id,policy_number,status,created_at,updated_at) VALUES(?,?,?,?,?)", ("CLM001", "P1", "ready", "now", "now"))
    database.execute("INSERT INTO claims(claim_id,policy_number,status,created_at,updated_at) VALUES(?,?,?,?,?)", ("CLM002", "P2", "queued", "now", "now"))
    old = {"pages": [{"filename": "old.jpg", "page": 1, "page_type": "bill"}], "raw_page_text": [{"filename": "old.jpg", "page": 1, "text": "STAR CITY HOSPITAL FINAL BILL patient name anil kumar invoice sc-1907 endoscopy nursing pharmacy total amount 12450 billing department"}]}
    new = {"pages": [{"filename": "new.jpg", "page": 1, "page_type": "bill"}], "raw_page_text": [{"filename": "new.jpg", "page": 1, "text": "NORTH CLINIC BILL patient name meera sharma invoice nc-7732 laboratory xray consultation total amount 9380 finance office"}], "fields": {}, "line_items": []}
    database.execute("INSERT INTO documents(claim_id,filename,path,sha256,content_fingerprint,created_at) VALUES(?,?,?,?,?,?)", ("CLM001", "old.jpg", "x", "old-hash", bill_content_fingerprints(old)["old.jpg"], "now"))

    result = detect_fraud("CLM002", new, [("new-hash", "new.jpg")], database)

    assert "duplicate_bill" not in result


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


