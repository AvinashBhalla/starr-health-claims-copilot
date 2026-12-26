import sys
from types import SimpleNamespace

from app import ingestion
from app.adjudication import adjudicate
from app.db import Database
from app.fraud import detect_fraud
from app.ingestion import _amount, _extract_lines, _parse_date


def test_dates_are_extracted_as_fields_not_bill_amounts():
    page = {
        "text": "Admission Date: 2026-11-21\nDischarge Date: 2026-11-23\nRoom rent 2 days 10,000\nMedicine 2,000",
        "filename": "bill.pdf",
        "page": 1,
    }
    lines = _extract_lines(page)
    assert [(item["description"], item["amount"]) for item in lines] == [
        ("Room rent 2 days", 10000),
        ("Medicine", 2000),
    ]
    paired_page = {"text": "Room rent\n30,000.00\nTOTAL\n30,000.00", "filename": "bill.pdf", "page": 2}
    assert _extract_lines(paired_page) == [{"description": "Room rent", "amount": 30000.0, "source": {"filename": "bill.pdf", "page": 2}}]
    reverse_order_page = {"text": "10,000.00\nRoom rent\n1,200:00\nNursing charges\nTOTAL\n11,200.00\nAuthorisedsignatory", "filename": "bill.pdf", "page": 3}
    assert [(item["description"], item["amount"]) for item in _extract_lines(reverse_order_page)] == [
        ("Room rent", 10000),
        ("Nursing charges", 1200),
    ]
    assert _parse_date("2026-11-21") == "2026-11-21"


def test_ocr_punctuation_and_multiple_labels_before_amounts_are_recovered():
    page = {
        "text": "Nursing charges\nOT charges\n2;400.00\n18,000.00\nConsumables / 2,500..00\nDoctor visit 7.200.00",
        "filename": "bill.jpg",
        "page": 1,
    }
    assert [(item["description"], item["amount"]) for item in _extract_lines(page)] == [
        ("Nursing charges", 2400.0),
        ("OT charges", 18000.0),
        ("Consumables /", 2500.0),
        ("Doctor visit", 7200.0),
    ]


def test_amount_parser_rejects_non_finite_and_negative_values():
    assert _amount("1e9999") is None
    assert _amount("NaN") is None
    assert _amount("-100.00") is None
    assert _amount("1,250.50") == 1250.5


def test_daycare_indicator_uses_discharge_summary_text(tmp_path, monkeypatch):
    monkeypatch.setattr(ingestion, "document_pages", lambda path: [{
        "page": 1, "page_type": "discharge", "text": "Discharge summary\nDay-care procedure\nAdmission date: 2027-01-01",
        "source_kind": "pdf", "filename": path.name,
    }])

    result = ingestion.extract_claim([tmp_path / "discharge.pdf"])

    assert result["day_care_indicated"] is True


def test_policy_and_claim_references_are_extracted_with_page_sources(tmp_path, monkeypatch):
    monkeypatch.setattr(ingestion, "document_pages", lambda path: [{
        "page": 2,
        "page_type": "id",
        "text": "Member ID: STH-ABC-2027\nClaim Reference: CLM-7742\nPatient Name: Anita Sharma",
        "source_kind": "pdf",
        "filename": path.name,
    }])

    result = ingestion.extract_claim([tmp_path / "member-card.pdf"])

    assert result["fields"]["policy_number"] == "STH-ABC-2027"
    assert result["fields"]["claim_reference"] == "CLM-7742"
    assert result["field_sources"]["policy_number"] == {"filename": "member-card.pdf", "page": 2}
    assert result["field_sources"]["claim_reference"] == {"filename": "member-card.pdf", "page": 2}


def test_explicit_clause_5_2_text_is_flagged_for_officer_review(tmp_path, monkeypatch):
    monkeypatch.setattr(ingestion, "document_pages", lambda path: [{
        "page": 1,
        "page_type": "discharge",
        "text": "Discharge summary. Cosmetic treatment. Self-inflicted injury. Treatment outside India.",
        "source_kind": "pdf",
        "filename": path.name,
    }])

    result = ingestion.extract_claim([tmp_path / "discharge.pdf"])

    assert set(result["fields"]["policy_exclusion_flags"]) == {
        "cosmetic_treatment", "self_inflicted_injury", "treatment_outside_india",
    }


def test_sarvam_ocr_pages_keep_page_numbers_confidence_and_classification(tmp_path, monkeypatch):
    image_block = {"text": "Discharge summary\nPatient Name: Demo Member", "reading_order": 1, "confidence": 0.91}
    page = {"page_num": 1, "blocks": [image_block]}
    result = {"documents": [{"pages": [page]}]}

    class FakeDocAI:
        def parse(self, **kwargs):
            return SimpleNamespace(job_id="job-1", status="completed")

        def get_results(self, job_id):
            assert job_id == "job-1"
            return result

    class FakeSarvam:
        def __init__(self, api_subscription_key):
            assert api_subscription_key == "synthetic-test-key"
            self.doc_ai = FakeDocAI()

    monkeypatch.setitem(sys.modules, "sarvamai", SimpleNamespace(SarvamAI=FakeSarvam))
    monkeypatch.setenv("OCR_ENGINE", "sarvam")
    monkeypatch.setenv("SARVAM_API_KEY", "synthetic-test-key")
    path = tmp_path / "handwritten.pdf"
    document = ingestion.fitz.open()
    document.new_page()
    document.save(path)
    document.close()

    pages = ingestion.document_pages(path)

    assert pages[0]["page_type"] == "discharge"
    assert pages[0]["text"] == "Discharge summary\nPatient Name: Demo Member"
    assert pages[0]["ocr_engine"] == "sarvam-document-ai"
    assert pages[0]["ocr_confidence"] == 0.91
    assert pages[0]["page"] == 1


def test_explicit_sarvam_mode_without_key_returns_warning_instead_of_silent_ocr(tmp_path, monkeypatch):
    monkeypatch.setenv("OCR_ENGINE", "sarvam")
    monkeypatch.delenv("SARVAM_API_KEY", raising=False)

    result = ingestion.extract_claim([tmp_path / "handwritten.jpg"])

    assert any("SARVAM_API_KEY is not configured" in warning for warning in result["ocr_warnings"])


def test_inline_total_row_is_not_counted_twice_and_mismatch_requires_query(tmp_path, monkeypatch):
    text = """FINAL BILL / INVOICE
Patient: Geeta Menon
Admitted: 2026-11-21
Discharged: 2026-11-27
Room rent 30000
Nursing charges 4800
Doctor visit charges 7200
Pharmacy 5300
Diagnostics 2800
Consumables 1200
Diet charges for attendant 400
Gloves 250
TOTAL 51950
Grand total 103900
"""
    monkeypatch.setattr(ingestion, "document_pages", lambda path: [{
        "page": 1, "page_type": "bill", "text": text, "source_kind": "pdf", "filename": path.name,
    }])

    extracted = ingestion.extract_claim([tmp_path / "bill.pdf"])
    database = Database(tmp_path / "claims.sqlite3")
    database.initialize()
    flags = detect_fraud("CLM-TOTAL-CHECK", extracted, [], database)
    result = adjudicate(
        extracted["fields"], extracted["line_items"],
        {"plan": "SMART", "sum_insured": 500_000, "age": 52, "first_policy_start_date": "2024-01-20"},
        flags, network_status="network",
    )

    assert [(line["description"], line["amount"]) for line in extracted["line_items"]][-1] == ("Gloves", 250)
    assert sum(line["amount"] for line in extracted["line_items"]) == 51_950
    assert extracted["fields"]["printed_bill_total"] == 103_900
    assert extracted["fields"]["total_billed"] == 51_950
    assert "total_mismatch" in flags
    assert result["payable_amount"] == 51_300
    assert result["decision"] == "query"


