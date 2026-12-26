from app.adjudication import adjudicate


def test_room_cap_prorates_related_charges_but_not_pharmacy():
    result = adjudicate(
        {"admission_date": "2026-10-01", "discharge_date": "2026-10-03", "diagnosis": "Pneumonia", "total_billed": 45000},
        [
            {"description": "Deluxe room rent", "amount": 30000, "source": {"filename": "bill.pdf", "page": 1}},
            {"description": "Nursing charges", "amount": 10000, "source": {"filename": "bill.pdf", "page": 1}},
            {"description": "Pharmacy medicines", "amount": 5000, "source": {"filename": "bill.pdf", "page": 1}},
        ],
        {"plan": "SMART", "sum_insured": 500000, "age": 45},
        [],
    )
    assert result["payable_amount"] == 18333
    assert result["rule_version"] == "rules-v1"
    assert result["lines"][0]["payable_amount"] == 10000
    assert result["lines"][1]["payable_amount"] == 3333.33
    assert result["lines"][2]["payable_amount"] == 5000
    assert "4.2" in result["lines"][1]["policy_clauses"]


def test_unverified_policy_has_no_payable_estimate():
    result = adjudicate(
        {"admission_date": "2026-10-01", "discharge_date": "2026-10-02", "diagnosis": "Pneumonia", "total_billed": 1000},
        [{"description": "Medicine", "amount": 1000}],
        {"plan": "UNKNOWN"},
        [],
    )
    assert result["decision"] == "query"
    assert result["payable_amount"] == 0
    assert result["lines"][0]["payable_amount"] == 0
    assert "could not be verified" in result["lines"][0]["reason"]


def test_senior_copay_is_applied_after_deduction():
    result = adjudicate(
        {"admission_date": "2026-10-01", "discharge_date": "2026-10-02", "diagnosis": "Pneumonia", "total_billed": 1000},
        [{"description": "Medicine", "amount": 1000}],
        {"plan": "SENIOR", "sum_insured": 500000, "age": 74},
        [],
    )
    assert result["payable_amount"] == 800
    assert "6.1" in result["lines"][0]["policy_clauses"]


def test_family_cataract_cap_has_no_copay():
    result = adjudicate(
        {"admission_date": "2026-10-01", "discharge_date": "2026-10-02", "diagnosis": "Cataract", "total_billed": 100000},
        [{"description": "Cataract procedure and hospital charges", "amount": 100000}],
        {"plan": "FAMILY", "sum_insured": 500000, "age": 45},
        [],
    )
    assert result["payable_amount"] == 35000
    assert result["decision"] == "partial"
    assert "6.1" not in result["lines"][0]["policy_clauses"]


def test_initial_waiting_period_rejects_illness():
    result = adjudicate(
        {"admission_date": "2026-02-01", "discharge_date": "2026-02-03", "diagnosis": "Pneumonia", "total_billed": 1000},
        [{"description": "Medicine", "amount": 1000}],
        {"plan": "SMART", "sum_insured": 500000, "age": 45, "first_policy_start_date": "2026-01-20"},
        [],
    )
    assert result["decision"] == "reject"
    assert result["payable_amount"] == 0
    assert "3.1" in result["policy_clauses"]


def test_whole_rupee_result_uses_half_up_rounding():
    result = adjudicate(
        {"admission_date": "2026-10-01", "discharge_date": "2026-10-02", "diagnosis": "Pneumonia", "total_billed": 10.5},
        [{"description": "Medicine", "amount": 10.5}],
        {"plan": "FAMILY", "sum_insured": 500000, "age": 45},
        [],
    )
    assert result["payable_amount"] == 11


def test_fractional_line_payables_keep_paise_and_total_rounds_half_up():
    result = adjudicate(
        {"admission_date": "2026-10-01", "discharge_date": "2026-10-02", "diagnosis": "Pneumonia", "total_billed": 20.9},
        [{"description": "Medicine A", "amount": 10.4}, {"description": "Medicine B", "amount": 10.5}],
        {"plan": "FAMILY", "sum_insured": 500000, "age": 45},
        [],
    )
    assert result["payable_amount"] == 21
    assert [line["payable_amount"] for line in result["lines"]] == [10.4, 10.5]


def test_fraud_signal_routes_to_query_without_erasing_amount():
    result = adjudicate(
        {"admission_date": "2026-10-01", "discharge_date": "2026-10-02", "diagnosis": "Pneumonia", "total_billed": 1000},
        [{"description": "Medicine", "amount": 1000}],
        {"plan": "FAMILY", "sum_insured": 500000, "age": 45},
        ["duplicate_bill"],
    )
    assert result["decision"] == "query"
    assert result["payable_amount"] == 1000


def test_non_payable_items_alone_do_not_turn_full_eligible_payment_into_partial():
    result = adjudicate(
        {"admission_date": "2026-11-21", "discharge_date": "2026-11-27", "diagnosis": "Dengue fever", "total_billed": 51950},
        [
            {"description": "Room rent", "amount": 30000},
            {"description": "Nursing charges", "amount": 4800},
            {"description": "Doctor visit charges", "amount": 7200},
            {"description": "Pharmacy", "amount": 5300},
            {"description": "Diagnostics", "amount": 2800},
            {"description": "Consumables", "amount": 1200},
            {"description": "Diet charges for attendant", "amount": 400},
            {"description": "Gloves", "amount": 250},
        ],
        {"plan": "SMART", "sum_insured": 500000, "age": 52},
        [],
    )
    assert result["decision"] == "approve"
    assert result["payable_amount"] == 51300


def test_icu_room_uses_the_icu_limit_and_compact_ocr_labels_are_recognized():
    result = adjudicate(
        {"admission_date": "2026-10-02", "discharge_date": "2026-10-04", "diagnosis": "Pneumonia", "total_billed": 32900, "room_type": "icu"},
        [
            {"description": "Room.rent", "amount": 10800},
            {"description": "Nursingcharges", "amount": 1600},
            {"description": "Doctorvisit.charges", "amount": 2400},
            {"description": "Pharmacy", "amount": 4500},
            {"description": "Diagnostics", "amount": 7000},
            {"description": "Consumables", "amount": 3600},
            {"description": "Toiletries", "amount": 1200},
            {"description": "Diet charges forattendant", "amount": 1200},
            {"description": "Attendant charges", "amount": 600},
        ],
        {"plan": "SMART", "sum_insured": 300000, "age": 40},
        [],
    )
    assert result["payable_amount"] == 29900
    assert result["decision"] == "partial"


def test_multiple_room_rent_lines_share_one_room_cap_and_prorate_related_charges():
    result = adjudicate(
        {"admission_date": "2026-10-01", "discharge_date": "2026-10-03", "diagnosis": "Pneumonia", "room_type": "normal", "total_billed": 30000},
        [
            {"description": "Room rent day 1", "amount": 10000},
            {"description": "Room rent day 2", "amount": 10000},
            {"description": "Nursing charges", "amount": 10000},
        ],
        {"plan": "SMART", "sum_insured": 500000, "age": 45},
        [],
    )

    assert result["payable_amount"] == 15000
    assert [line["payable_amount"] for line in result["lines"]] == [5000, 5000, 5000]
    assert all("4.1" in line["policy_clauses"] for line in result["lines"])
    assert "4.2" in result["lines"][2]["policy_clauses"]


def test_malformed_age_falls_back_to_extracted_age_and_non_finite_amounts_are_ignored():
    result = adjudicate(
        {"admission_date": "2026-10-01", "discharge_date": "2026-10-02", "diagnosis": "Pneumonia", "patient_age": 65, "total_billed": float("inf")},
        [{"description": "Medicine", "amount": 1000}, {"description": "Invalid OCR amount", "amount": float("nan")}],
        {"plan": "SMART", "sum_insured": 500000, "age": "unknown"},
        [],
    )

    assert result["payable_amount"] == 900
    assert result["billed_amount"] == 1000
    assert len(result["lines"]) == 1
    assert "6.1" in result["lines"][0]["policy_clauses"]


def test_billed_amount_uses_half_up_rounding():
    result = adjudicate(
        {"admission_date": "2026-10-01", "discharge_date": "2026-10-02", "diagnosis": "Pneumonia", "total_billed": 10.5},
        [{"description": "Medicine", "amount": 10.5}],
        {"plan": "FAMILY", "sum_insured": 500000, "age": 45},
        [],
    )

    assert result["billed_amount"] == 11


def test_m7_cutoff_starts_on_2027_01_01_and_same_day_claim_is_daycare():
    def run(admission_date):
        return adjudicate(
            {"admission_date": admission_date, "discharge_date": admission_date, "diagnosis": "Pneumonia", "total_billed": 20_000},
            [{"description": "Room rent", "amount": 12_000}, {"description": "Medicine", "amount": 8_000}],
            {"plan": "FAMILY", "sum_insured": 500_000, "age": 45}, [], network_status="network",
        )

    before = run("2026-12-31")
    effective = run("2027-01-01")

    assert before["rule_version"] == "rules-v1"
    assert before["claim_type"] == "inpatient"
    assert before["payable_amount"] == 14_000
    assert effective["rule_version"] == "rules-v2"
    assert effective["claim_type"] == "daycare"
    assert effective["payable_amount"] == 20_000
    assert "M7.1" in effective["policy_clauses"]


def test_m7_non_network_copay_applies_after_other_deductions_and_caps_total():
    result = adjudicate(
        {"admission_date": "2027-01-01", "discharge_date": "2027-01-03", "diagnosis": "Pneumonia", "total_billed": 50_000},
        [{"description": "Medicine", "amount": 50_000}],
        {"plan": "SENIOR", "sum_insured": 500_000, "age": 74}, [], network_status=False,
    )

    assert result["payable_amount"] == 35_000
    assert result["network_status"] == "non-network"
    assert "M7.2" in result["policy_clauses"]
    assert "M7.3" in result["policy_clauses"]
    assert "capped at 30%" in result["reason"]


def test_m7_non_network_copay_is_applied_after_sum_insured_cap():
    result = adjudicate(
        {"admission_date": "2027-01-01", "discharge_date": "2027-01-03", "diagnosis": "Pneumonia", "total_billed": 120_000},
        [{"description": "Medicine", "amount": 120_000}],
        {"plan": "FAMILY", "sum_insured": 100_000, "age": 45}, [], network_status="non-network",
    )

    assert result["payable_amount"] == 85_000
    assert "1.3" in result["policy_clauses"]
    assert "M7.2" in result["policy_clauses"]


def test_m7_unknown_network_status_queries_and_network_status_has_no_extra_copay():
    fields = {"admission_date": "2027-01-01", "discharge_date": "2027-01-02", "diagnosis": "Pneumonia", "total_billed": 20_000}
    lines = [{"description": "Medicine", "amount": 20_000}]
    policy = {"plan": "FAMILY", "sum_insured": 500_000, "age": 45}

    unknown = adjudicate(fields, lines, policy, [], network_status="unknown")
    network = adjudicate(fields, lines, policy, [], network_status=True)

    assert unknown["decision"] == "query"
    assert unknown["payable_amount"] == 20_000
    assert network["decision"] == "approve"
    assert network["payable_amount"] == 20_000


def test_m7_daycare_keeps_nonpayables_and_cataract_sub_limit():
    result = adjudicate(
        {"admission_date": "2027-01-01", "discharge_date": "2027-01-01", "diagnosis": "Cataract", "total_billed": 41_000},
        [{"description": "Cataract procedure", "amount": 40_000}, {"description": "Attendant charges", "amount": 1_000}],
        {"plan": "FAMILY", "sum_insured": 500_000, "age": 45}, [],
        network_status="network", day_care_indicated=True,
    )

    assert result["claim_type"] == "daycare"
    assert result["payable_amount"] == 35_000
    assert result["lines"][1]["payable_amount"] == 0
    assert "5.1" in result["lines"][1]["policy_clauses"]
    assert "4.3" in result["policy_clauses"]


def test_m7_daycare_still_applies_waiting_period():
    result = adjudicate(
        {"admission_date": "2027-01-10", "discharge_date": "2027-01-10", "diagnosis": "Pneumonia", "total_billed": 20_000},
        [{"description": "Medicine", "amount": 20_000}],
        {"plan": "FAMILY", "sum_insured": 500_000, "age": 45, "first_policy_start_date": "2027-01-01"}, [],
        network_status="network", day_care_indicated=True,
    )

    assert result["claim_type"] == "daycare"
    assert result["decision"] == "reject"
    assert result["payable_amount"] == 0


def test_missing_admission_date_routes_to_officer_review():
    result = adjudicate(
        {"discharge_date": "2027-01-02", "diagnosis": "Pneumonia", "total_billed": 20_000},
        [{"description": "Medicine", "amount": 20_000}],
        {"plan": "FAMILY", "sum_insured": 500_000, "age": 45}, [], network_status="non-network",
    )

    assert result["decision"] == "query"
    assert "applicable rule version" in result["reason"]


def test_explicit_clause_5_2_exclusion_holds_amount_for_officer_review():
    result = adjudicate(
        {"admission_date": "2026-10-01", "discharge_date": "2026-10-02", "diagnosis": "Injury", "total_billed": 10_000,
         "policy_exclusion_flags": ["self_inflicted_injury"]},
        [{"description": "Hospital treatment", "amount": 10_000}],
        {"plan": "FAMILY", "sum_insured": 500_000, "age": 45},
        [],
    )

    assert result["decision"] == "query"
    assert result["payable_amount"] == 0
    assert result["lines"][0]["payable_amount"] == 0
    assert result["lines"][0]["policy_clauses"] == ["5.2"]
    assert "clause 5.2" in result["reason"]


