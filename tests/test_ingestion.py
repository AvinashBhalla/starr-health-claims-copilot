from app import ingestion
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

