from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.adjudication import RULE_VERSION, adjudicate


CASES = [
    {
        "name": "day-care waives room and proportionate deduction",
        "fields": {"admission_date": "2027-01-02", "discharge_date": "2027-01-02", "diagnosis": "Endoscopy", "total_billed": 48_000},
        "lines": [{"description": "Room rent", "amount": 12_000}, {"description": "Nursing charges", "amount": 6_000}, {"description": "Endoscopy procedure", "amount": 30_000}],
        "policy": {"plan": "FAMILY", "sum_insured": 500_000, "age": 45}, "network": "network", "expected": (39_000, 48_000), "claim_type": "daycare",
    },
    {
        "name": "non-network adds 15 percent",
        "fields": {"admission_date": "2027-02-10", "discharge_date": "2027-02-12", "diagnosis": "Pneumonia", "total_billed": 20_000},
        "lines": [{"description": "Medicines", "amount": 20_000}],
        "policy": {"plan": "FAMILY", "sum_insured": 500_000, "age": 45}, "network": "non-network", "expected": (20_000, 17_000), "claim_type": "inpatient",
    },
    {
        "name": "age and network co-pay cap at 30 percent",
        "fields": {"admission_date": "2027-03-01", "discharge_date": "2027-03-03", "diagnosis": "Pneumonia", "total_billed": 50_000},
        "lines": [{"description": "Medicines", "amount": 50_000}],
        "policy": {"plan": "SENIOR", "sum_insured": 500_000, "age": 74}, "network": "non-network", "expected": (40_000, 35_000), "claim_type": "inpatient",
    },
    {
        "name": "pre-effective-date same-day admission retains old rules",
        "fields": {"admission_date": "2026-12-31", "discharge_date": "2026-12-31", "diagnosis": "Pneumonia", "total_billed": 20_000},
        "lines": [{"description": "Medicines", "amount": 20_000}],
        "policy": {"plan": "FAMILY", "sum_insured": 500_000, "age": 45}, "network": "non-network", "expected": (20_000, 20_000), "claim_type": "inpatient",
    },
    {
        "name": "day-care retains non-payable and cataract sub-limit",
        "fields": {"admission_date": "2027-04-02", "discharge_date": "2027-04-02", "diagnosis": "Cataract", "total_billed": 41_000},
        "lines": [{"description": "Cataract procedure", "amount": 40_000}, {"description": "Attendant charges", "amount": 1_000}],
        "policy": {"plan": "FAMILY", "sum_insured": 500_000, "age": 45}, "network": "network", "day_care": True, "expected": (35_000, 35_000), "claim_type": "daycare",
    },
    {
        "name": "non-network co-pay follows sum-insured cap",
        "fields": {"admission_date": "2027-05-01", "discharge_date": "2027-05-03", "diagnosis": "Pneumonia", "total_billed": 120_000},
        "lines": [{"description": "Medicines", "amount": 120_000}],
        "policy": {"plan": "FAMILY", "sum_insured": 100_000, "age": 45}, "network": "non-network", "expected": (100_000, 85_000), "claim_type": "inpatient",
    },
]


def evaluate() -> bool:
    passed = 0
    print("M7 synthetic regression cases")
    print("case | before M7 | after M7 | expected | claim type | result")
    for case in CASES:
        baseline = adjudicate(
            case["fields"], case["lines"], case["policy"], [], network_status=case["network"],
            day_care_indicated=case.get("day_care", False), rule_version_override=RULE_VERSION,
        )
        current = adjudicate(
            case["fields"], case["lines"], case["policy"], [], network_status=case["network"],
            day_care_indicated=case.get("day_care", False),
        )
        expected_before, expected_after = case["expected"]
        ok = (
            baseline["payable_amount"] == expected_before
            and current["payable_amount"] == expected_after
            and current["claim_type"] == case["claim_type"]
        )
        passed += int(ok)
        print(f"{case['name']} | INR {baseline['payable_amount']:,} | INR {current['payable_amount']:,} | INR {expected_before:,} / {expected_after:,} | {current['claim_type']} | {'PASS' if ok else 'FAIL'}")
    print(f"Passed {passed}/{len(CASES)}")
    return passed == len(CASES)


if __name__ == "__main__":
    raise SystemExit(0 if evaluate() else 1)
