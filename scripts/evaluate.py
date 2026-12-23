from __future__ import annotations

import argparse
import json
import re
from collections import defaultdict
from pathlib import Path
from typing import Any

FIELDS = ("patient_name", "admission_date", "discharge_date", "diagnosis", "total_billed")


def normalize(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (int, float)):
        return f"{float(value):.2f}"
    return " ".join(re.sub(r"[^a-z0-9]+", " ", str(value).lower()).split())


def load_records(path: Path) -> list[dict[str, Any]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, dict):
        if "items" in data:
            data = data["items"]
        elif "predictions" in data:
            data = data["predictions"]
        else:
            data = list(data.values())
    if not isinstance(data, list):
        raise ValueError(f"Expected a JSON list in {path}")
    return data


def evaluate(gold: list[dict[str, Any]], predictions: list[dict[str, Any]]) -> dict[str, Any]:
    predicted = {record["claim_id"]: record for record in predictions if "claim_id" in record}
    correct_decisions = 0
    absolute_errors = []
    relative_errors = []
    field_counts: dict[str, dict[str, int]] = defaultdict(lambda: {"tp": 0, "fp": 0, "fn": 0})
    latency: dict[str, list[float]] = defaultdict(list)
    costs: list[float] = []
    for expected in gold:
        actual = predicted.get(expected["claim_id"], {})
        if actual.get("decision") == expected.get("decision"):
            correct_decisions += 1
        try:
            error = abs(float(actual.get("payable_amount", 0)) - float(expected.get("payable_amount", 0)))
            absolute_errors.append(error)
            relative_errors.append(error / max(1.0, float(expected.get("payable_amount", 0))))
        except (TypeError, ValueError):
            absolute_errors.append(float(expected.get("payable_amount", 0)))
            relative_errors.append(1.0)
        fields = actual.get("fields") or actual
        if actual.get("cost_inr") is not None:
            try:
                costs.append(float(actual["cost_inr"]))
            except (TypeError, ValueError):
                pass
        for field in FIELDS:
            expected_value, actual_value = normalize(expected.get(field)), normalize(fields.get(field))
            if expected_value and expected_value == actual_value:
                field_counts[field]["tp"] += 1
            elif actual_value and actual_value != expected_value:
                field_counts[field]["fp"] += 1
                if expected_value:
                    field_counts[field]["fn"] += 1
            elif expected_value:
                field_counts[field]["fn"] += 1
        metrics = actual.get("metrics") or {}
        for name, value in metrics.items():
            if name.endswith("_seconds"):
                try:
                    latency[name].append(float(value))
                except (TypeError, ValueError):
                    pass
    f1 = {}
    for field, counts in field_counts.items():
        denominator = 2 * counts["tp"] + counts["fp"] + counts["fn"]
        f1[field] = round((2 * counts["tp"] / denominator) if denominator else 0, 4)
    return {
        "claims_evaluated": len(gold),
        "decision_accuracy": round(correct_decisions / len(gold), 4) if gold else None,
        "payable_amount_mae_inr": round(sum(absolute_errors) / len(absolute_errors), 2) if absolute_errors else None,
        "payable_amount_mean_relative_error": round(sum(relative_errors) / len(relative_errors), 4) if relative_errors else None,
        "field_f1": f1,
        "average_step_latency_seconds": {name: round(sum(values) / len(values), 3) for name, values in latency.items() if values},
        "cost_inr_per_claim": round(sum(costs) / len(costs), 4) if costs else None,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Compare local claim predictions against the gold set")
    parser.add_argument("--gold", type=Path, required=True)
    parser.add_argument("--predictions", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    result = evaluate(load_records(args.gold), load_records(args.predictions))
    rendered = json.dumps(result, indent=2)
    if args.output:
        args.output.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)


if __name__ == "__main__":
    main()

