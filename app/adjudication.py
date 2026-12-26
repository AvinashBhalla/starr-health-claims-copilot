from __future__ import annotations

import calendar
import math
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any

from app.policies import clauses_for_plan

RULE_VERSION = "rules-v1"
RULE_VERSION_M7 = "rules-v2"
M7_EFFECTIVE_DATE = date(2027, 1, 1)
M7_NON_NETWORK_COPAY_PERCENT = 15
M7_MAX_TOTAL_COPAY_PERCENT = 30

NON_PAYABLE_TERMS = (
    "admission kit", "toiletr", "attendant", "documentation", "glove", "attendant diet",
    "telephone", "cosmetic",
)
PROPORTIONATE_TERMS = ("nursing", "doctor visit", "doctor fee", "surgeon", "anaesthet", "ot charge", "operation theatre")
SPECIFIC_WAIT_TERMS = ("cataract", "inguinal hernia", "knee replacement", "hysterectomy", "kidney stone")


def _money(value: Any) -> float:
    try:
        amount = Decimal(str(value))
        if not amount.is_finite() or amount < 0:
            return 0.0
        converted = float(amount)
        return converted if math.isfinite(converted) else 0.0
    except (InvalidOperation, TypeError, ValueError, OverflowError):
        return 0.0


def _round_money(value: Any) -> float:
    amount = Decimal(str(_money(value))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return float(amount)


def _age(value: Any) -> int:
    try:
        age = int(value)
    except (TypeError, ValueError, OverflowError):
        return 0
    return age if 0 <= age < 125 else 0


def _plus_months(day: date, months: int) -> date:
    month = day.month - 1 + months
    year = day.year + month // 12
    month = month % 12 + 1
    return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


def _age_at(date_of_birth: str | None, on_date: date | None) -> int | None:
    try:
        born = date.fromisoformat(str(date_of_birth)) if date_of_birth else None
    except ValueError:
        return None
    if not born or not on_date:
        return None
    return on_date.year - born.year - ((on_date.month, on_date.day) < (born.month, born.day))


def _normalized_words(value: str) -> str:
    return "".join(character for character in value.lower() if character.isalnum())


def adjudicate(
    fields: dict[str, Any],
    extracted_lines: list[dict[str, Any]],
    policy: dict[str, Any],
    fraud_flags: list[str],
    network_status: str | bool | None = None,
    day_care_indicated: bool = False,
    rule_version_override: str | None = None,
) -> dict[str, Any]:
    plan = str(policy.get("plan") or "UNKNOWN").upper()
    policy_known = plan in {"SMART", "SENIOR", "FAMILY"}
    catalog = clauses_for_plan(plan)
    age = _age(policy.get("age")) or _age(fields.get("patient_age"))
    sum_insured = _money(policy.get("sum_insured"))
    start_date_text = policy.get("first_policy_start_date")
    admission_text = fields.get("admission_date")
    diagnosis = str(fields.get("diagnosis") or "").lower()
    raw_exclusion_flags = fields.get("policy_exclusion_flags")
    if not isinstance(raw_exclusion_flags, (list, tuple, set)):
        raw_exclusion_flags = []
    explicit_exclusion_flags = [flag for flag in raw_exclusion_flags if flag in {"cosmetic_treatment", "self_inflicted_injury", "treatment_outside_india"}]
    lines = [dict(item) for item in extracted_lines if _money(item.get("amount")) > 0]
    if not lines and _money(fields.get("total_billed")) > 0:
        lines = [{"description": "Hospital bill total (aggregate)", "amount": _money(fields["total_billed"]), "source": fields.get("total_billed_source", {})}]

    admission = None
    start_date = None
    try:
        admission = date.fromisoformat(str(admission_text)) if admission_text else None
    except ValueError:
        pass
    age_at_admission = _age_at(policy.get("date_of_birth"), admission) or age
    try:
        start_date = date.fromisoformat(str(start_date_text)) if start_date_text else None
    except ValueError:
        pass
    if rule_version_override not in {None, RULE_VERSION, RULE_VERSION_M7}:
        raise ValueError(f"Unsupported rule version: {rule_version_override}")
    m7_effective = bool(admission and admission >= M7_EFFECTIVE_DATE)
    admission_date_unknown = admission is None
    rule_version = rule_version_override or (RULE_VERSION_M7 if m7_effective else RULE_VERSION)
    m7_active = m7_effective and rule_version == RULE_VERSION_M7
    if network_status is True:
        network_status = "network"
    elif network_status is False:
        network_status = "non-network"
    elif network_status not in {"network", "non-network", "unknown"}:
        network_status = "unknown"
    same_day_stay = bool(admission and fields.get("discharge_date") and str(fields.get("discharge_date")) == admission.isoformat())
    claim_type = "daycare" if m7_active and (day_care_indicated or same_day_stay) else "inpatient"
    if claim_type == "daycare" and day_care_indicated:
        claim_type_reason = "Discharge summary identifies day care"
    elif claim_type == "daycare":
        claim_type_reason = "Admission and discharge are on the same date"
    else:
        claim_type_reason = "In-patient claim under the applicable policy year"
    waiting_reason = None
    if admission and start_date:
        if admission < start_date + timedelta(days=30) and not fields.get("accident_related"):
            waiting_reason = "Initial 30-day waiting period applies under clause 3.1"
        elif any(term in diagnosis for term in SPECIFIC_WAIT_TERMS) and admission < _plus_months(start_date, 24):
            waiting_reason = "Specific 24-month waiting period applies under clause 3.2"

    room_lines = [line for line in lines if "roomrent" in _normalized_words(str(line.get("description", "")))]
    stay_days = 1
    try:
        discharge = date.fromisoformat(str(fields.get("discharge_date")))
        if admission:
            stay_days = max(1, (discharge - admission).days)
    except (ValueError, TypeError):
        pass
    room_ratio = 1.0
    room_cap = None
    if room_lines and policy_known and claim_type != "daycare":
        room_descriptions = [str(line.get("description", "")).lower() for line in room_lines]
        room_type = str(fields.get("room_type", "")).lower()
        icu = room_type == "icu" or (room_type != "normal" and all("icu" in desc or "intensive care" in desc for desc in room_descriptions))
        if plan == "SMART" and sum_insured:
            daily_limit = sum_insured * (0.02 if icu else 0.01)
        elif plan == "SENIOR":
            daily_limit = 10_000 if icu else 5_000
        else:
            daily_limit = 12_000 if icu else 6_000
        room_cap = daily_limit * stay_days
        room_amount = sum(_money(line.get("amount")) for line in room_lines)
        room_ratio = min(1.0, (room_cap / room_amount) if room_amount else 1.0)

    for line in lines:
        description = str(line.get("description") or "Unlabelled charge")
        lowered = description.lower()
        amount = _money(line.get("amount"))
        line_clauses: list[str] = []
        payable = amount
        reason_parts: list[str] = []
        normalized_description = _normalized_words(description)
        excluded_term = next((term for term in NON_PAYABLE_TERMS if _normalized_words(term) in normalized_description), None)
        if explicit_exclusion_flags:
            payable = 0.0
            line_clauses.append("5.2")
            reason_parts.append("Possible general exclusion is named in the documents; confirm with an officer under clause 5.2")
        elif excluded_term:
            payable = 0.0
            line_clauses.append("5.1")
            reason_parts.append("Non-payable item under clause 5.1")
        elif waiting_reason:
            payable = 0.0
            line_clauses.append("3.1" if "Initial" in waiting_reason else "3.2")
            reason_parts.append(waiting_reason)
        elif claim_type == "daycare" and (line in room_lines or any(_normalized_words(term) in normalized_description for term in PROPORTIONATE_TERMS)):
            line_clauses.append("M7.1")
            reason_parts.append("Day-care claim, so room-rent capping and proportionate deduction do not apply under M7.1")
        elif line in room_lines and room_cap is not None and room_ratio < 1:
            payable = amount * room_ratio
            line_clauses.append("4.1")
            reason_parts.append(f"Room rent capped at INR {room_cap:,.0f} across room-rent lines under clause 4.1")
        elif room_ratio < 1 and any(_normalized_words(term) in normalized_description for term in PROPORTIONATE_TERMS):
            payable = amount * room_ratio
            line_clauses.extend(["4.1", "4.2"])
            reason_parts.append(f"Proportionate room-rent reduction at {room_ratio:.4f} under clauses 4.1 and 4.2")
        else:
            line_clauses.append("2.1")
            reason_parts.append("Admissible hospital expense under clause 2.1")
        line.update({"amount": _round_money(amount), "pre_sub_limit": _round_money(payable), "payable_amount": _round_money(payable), "reason": "; ".join(reason_parts), "policy_clauses": list(dict.fromkeys(line_clauses))})

    if policy_known and "cataract" in diagnosis and lines and not waiting_reason:
        per_eye_limit = 40_000 if plan == "SMART" else 30_000 if plan == "SENIOR" else 35_000
        eye_count = 2 if any(term in diagnosis for term in ("both eyes", "bilateral", "two eyes")) else 1
        cataract_limit = per_eye_limit * eye_count
        total_before_limit = sum(_money(line.get("payable_amount")) for line in lines)
        if total_before_limit > cataract_limit:
            factor = cataract_limit / total_before_limit
            for line in lines:
                prior = _money(line.get("payable_amount"))
                line["payable_amount"] = round(prior * factor, 2)
                line["policy_clauses"] = list(dict.fromkeys(line["policy_clauses"] + ["4.3"]))
                line["reason"] += f"; proportionally limited to INR {cataract_limit:,} under clause 4.3"

    if m7_active and sum_insured:
        remaining = sum_insured
        for line in lines:
            before_copay = _money(line.get("payable_amount"))
            capped_amount = min(before_copay, remaining)
            if capped_amount < before_copay:
                line["payable_amount"] = round(capped_amount, 2)
                line["policy_clauses"] = list(dict.fromkeys(line["policy_clauses"] + ["1.3"]))
                line["reason"] += "; capped at remaining sum insured before co-pay under clause 1.3"
            remaining -= capped_amount

    age_copay_percent = 0
    if plan == "SENIOR":
        age_copay_percent = 20
    elif plan == "SMART" and age_at_admission >= 61:
        age_copay_percent = 10
    network_copay_percent = M7_NON_NETWORK_COPAY_PERCENT if m7_active and network_status == "non-network" else 0
    uncapped_copay_percent = age_copay_percent + network_copay_percent
    copay_percent = min(M7_MAX_TOTAL_COPAY_PERCENT, uncapped_copay_percent) if m7_active else age_copay_percent
    network_status_unknown = m7_active and network_status == "unknown"
    if copay_percent:
        for line in lines:
            before = _money(line.get("payable_amount"))
            if before > 0:
                line["payable_amount"] = round(before * (100 - copay_percent) / 100, 2)
                copay_clauses = []
                if age_copay_percent:
                    copay_clauses.append("6.1")
                if network_copay_percent:
                    copay_clauses.append("M7.2")
                if uncapped_copay_percent > M7_MAX_TOTAL_COPAY_PERCENT:
                    copay_clauses.append("M7.3")
                line["policy_clauses"] = list(dict.fromkeys(line["policy_clauses"] + copay_clauses))
                if network_copay_percent and uncapped_copay_percent > M7_MAX_TOTAL_COPAY_PERCENT:
                    line["reason"] += f"; {age_copay_percent}% age co-pay plus {network_copay_percent}% non-network co-pay, capped at {copay_percent}% total under clauses 6.1, M7.2 and M7.3"
                elif network_copay_percent and age_copay_percent:
                    line["reason"] += f"; {age_copay_percent}% age co-pay plus {network_copay_percent}% non-network co-pay under clauses 6.1 and M7.2"
                elif network_copay_percent:
                    line["reason"] += f"; {network_copay_percent}% non-network co-pay under M7.2"
                else:
                    line["reason"] += f"; {copay_percent}% co-pay under clause 6.1"

    if not policy_known:
        for line in lines:
            line["payable_amount"] = 0
            line["reason"] = "Policy details could not be verified; no payment estimate is available."
            line["policy_clauses"] = []
    payable = sum(_money(line.get("payable_amount")) for line in lines)
    if sum_insured and not m7_active:
        remaining = sum_insured
        for line in lines:
            amount = min(_money(line.get("payable_amount")), remaining)
            if amount < _money(line.get("payable_amount")):
                line["payable_amount"] = round(amount, 2)
                line["policy_clauses"] = list(dict.fromkeys(line["policy_clauses"] + ["1.3"]))
                line["reason"] += "; capped at remaining sum insured under clause 1.3"
            remaining -= amount
        payable = min(payable, sum_insured)

    payable = int(Decimal(str(payable)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    billed = int(Decimal(str(_money(fields.get("total_billed")) or sum(_money(line.get("amount")) for line in lines))).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    serious_flags = {"duplicate_bill", "impossible_dates", "total_mismatch", "name_age_mismatch"}
    query_flags = [flag for flag in fraud_flags if flag in serious_flags]
    if explicit_exclusion_flags:
        decision = "query"
    elif waiting_reason:
        decision = "reject"
    elif not policy_known:
        decision = "query"
    elif admission_date_unknown:
        decision = "query"
    elif query_flags:
        decision = "query"
    elif network_status_unknown:
        decision = "query"
    elif payable <= 0:
        decision = "reject"
    elif billed > 0 and payable >= billed * 0.98:
        decision = "approve"
    else:
        decision = "partial"

    clauses_used = list(dict.fromkeys(c for line in lines for c in line.get("policy_clauses", [])))
    if claim_type == "daycare":
        clauses_used.append("M7.1")
    reason = "Payable as per cited policy clauses"
    if explicit_exclusion_flags:
        reason = "A possible clause 5.2 exclusion is named in the documents. Confirm the facts before deciding the claim."
    elif waiting_reason:
        reason = waiting_reason
    elif not policy_known:
        reason = "Policy details unavailable from core. Officer must verify plan and limits before payment."
    elif admission_date_unknown:
        reason = "Admission date is missing or invalid. Officer must confirm the applicable rule version before payment."
    elif query_flags:
        reason = "Documents need officer review due to " + ", ".join(flag.replace("_", " ") for flag in query_flags)
    elif network_status_unknown:
        reason = "Hospital network status is unknown. Officer must confirm it before the M7 non-network co-pay can be finalized."
    elif copay_percent:
        if age_copay_percent:
            clauses_used.append("6.1")
        if network_copay_percent:
            clauses_used.append("M7.2")
        if uncapped_copay_percent > M7_MAX_TOTAL_COPAY_PERCENT:
            clauses_used.append("M7.3")
        if network_copay_percent and uncapped_copay_percent > M7_MAX_TOTAL_COPAY_PERCENT:
            reason = f"{age_copay_percent}% age co-pay plus {network_copay_percent}% non-network co-pay capped at {copay_percent}% total after other deductions (clauses 6.1, M7.2 and M7.3)"
        elif network_copay_percent:
            reason = f"{copay_percent}% co-pay applied after other deductions, including the 15% non-network rule (M7.2)"
        else:
            reason = f"Co-pay {copay_percent}% (clause 6.1) applied after other deductions"
    default_cataract_limit = 40_000 if plan == "SMART" else 30_000 if plan == "SENIOR" else 35_000
    if any(term in diagnosis for term in ("both eyes", "bilateral", "two eyes")):
        default_cataract_limit *= 2
    if policy_known and "cataract" in diagnosis and sum(_money(line.get("pre_sub_limit")) for line in lines) > default_cataract_limit:
        clauses_used.append("4.3")
        reason = f"Cataract sub-limit applied under clause 4.3{'; ' + reason if reason != 'Payable as per cited policy clauses' else ''}"
    return {
        "rule_version": rule_version,
        "claim_type": claim_type,
        "claim_type_reason": claim_type_reason,
        "network_status": network_status,
        "decision": decision,
        "payable_amount": payable,
        "billed_amount": billed,
        "reason": reason,
        "lines": lines,
        "policy_clauses": list(dict.fromkeys(clauses_used)),
        "citations": [{"number": n, "title": catalog[n].title, "text": catalog[n].text} for n in dict.fromkeys(clauses_used) if n in catalog],
    }


