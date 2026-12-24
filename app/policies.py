from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Clause:
    number: str
    title: str
    text: str


COMMON_CLAUSES = {
    "1.1": Clause("1.1", "Hospitalisation", "Hospitalisation means admission for at least 24 consecutive hours, except listed day-care procedures."),
    "M7.1": Clause("M7.1", "Day-care procedures", "For admissions on or after 1 Jan 2027, listed day-care treatment completed in under 24 hours is eligible without the usual 24-hour hospitalisation rule. The discharge summary may identify day care, or admission and discharge may be on the same date. Room-rent capping and its proportionate deduction do not apply. Non-payables, waiting periods, cataract sub-limits and co-pay still apply."),
    "M7.2": Clause("M7.2", "Non-network hospital co-pay", "For admissions on or after 1 Jan 2027, treatment at a non-network hospital has an additional 15% co-pay after all other deductions."),
    "M7.3": Clause("M7.3", "Total co-pay cap", "The combined age-based and non-network co-pay is capped at 30% of the amount remaining after all other deductions."),
    "1.3": Clause("1.3", "Sum insured", "The sum insured is the maximum amount payable in a policy year."),
    "3.1": Clause("3.1", "Initial waiting period", "Illness expenses within 30 days of the first policy start date are not payable. This does not apply to accidents."),
    "3.2": Clause("3.2", "Specific waiting period", "Cataract, inguinal hernia, knee replacement, hysterectomy and kidney-stone treatment is payable only after 24 months of continuous coverage."),
    "2.1": Clause("2.1", "In-patient treatment", "In-patient treatment includes room rent, nursing, doctor and surgeon fees, OT charges, medicines, implants, consumables and diagnostics incurred during hospitalisation, subject to Section 4 limits."),
    "4.2": Clause("4.2", "Proportionate deduction", "When room rent exceeds its limit, room rent is paid up to the limit. Nursing, doctor visits, surgeon, anaesthetist and OT charges are reduced in the same ratio. Pharmacy, implants, consumables and diagnostics are not reduced."),
    "5.1": Clause("5.1", "Non-payable items", "Admission kit, toiletries, attendant charges, documentation charges, gloves, attendant diet, telephone and cosmetic charges are not payable."),
    "5.2": Clause("5.2", "General exclusions", "Cosmetic treatment, self-inflicted injury and treatment outside India are excluded."),
    "7.4": Clause("7.4", "Fraud and misrepresentation", "Duplicate, altered or inconsistent documents will be investigated and may be denied."),
}


def clauses_for_plan(plan: str) -> dict[str, Clause]:
    plan_key = (plan or "").strip().upper()
    result = dict(COMMON_CLAUSES)
    result["4.1"] = Clause("4.1", "Room rent limit", "Room rent is payable up to 1% of sum insured per day for a normal room and 2% for ICU." if plan_key == "SMART" else "Room rent is payable up to INR 5,000 per day for a normal room and INR 10,000 for ICU." if plan_key == "SENIOR" else "Room rent is payable up to INR 6,000 per day for a normal room and INR 12,000 for ICU." )
    cataract_limit = 40_000 if plan_key == "SMART" else 30_000 if plan_key == "SENIOR" else 35_000
    result["4.3"] = Clause("4.3", "Cataract sub-limit", f"Cataract surgery is paid up to INR {cataract_limit:,} per eye, inclusive of all charges, after other deductions.")
    if plan_key == "SENIOR":
        copay_text = "A co-payment of 20% applies to every admissible claim, after all other deductions and sub-limits."
    elif plan_key == "SMART":
        copay_text = "A co-payment of 10% applies when the insured person is aged 61 or above at admission, after all other deductions and sub-limits."
    else:
        copay_text = "No co-payment applies."
    result["6.1"] = Clause("6.1", "Cost sharing", copay_text)
    return result


def clause_payload(plan: str, clause_numbers: list[str]) -> list[dict[str, str]]:
    catalog = clauses_for_plan(plan)
    return [
        {"number": n, "title": catalog[n].title, "text": catalog[n].text}
        for n in dict.fromkeys(clause_numbers)
        if n in catalog
    ]

