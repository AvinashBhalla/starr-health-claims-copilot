from scripts.evaluate import evaluate


def test_evaluator_reports_decision_field_and_payable_scores():
    result = evaluate(
        [{"claim_id": "C1", "decision": "approve", "payable_amount": 1000, "patient_name": "Geeta Menon", "admission_date": "2026-01-01", "discharge_date": "2026-01-02", "diagnosis": "Dengue fever", "total_billed": 1000}],
        [{"claim_id": "C1", "decision": "approve", "payable_amount": 900, "fields": {"patient_name": "Geeta Menon", "admission_date": "2026-01-01", "discharge_date": "2026-01-02", "diagnosis": "Dengue fever", "total_billed": 1000}, "metrics": {"rules_seconds": 0.02}}],
    )
    assert result["decision_accuracy"] == 1
    assert result["payable_amount_mae_inr"] == 100
    assert result["field_f1"]["patient_name"] == 1
    assert result["average_step_latency_seconds"]["rules_seconds"] == 0.02

