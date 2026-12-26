from __future__ import annotations

import argparse
import difflib
import asyncio
import json
import time
from collections import Counter
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.adjudication import adjudicate
from app.config import load_settings
from app.db import Database, utc_now
from app.fraud import bill_content_fingerprints, detect_fraud
from app.ingestion import extract_claim, sha256_file
from app.reasoner import interpret_clause_rationale
from app.soap import CoreClient, SoapError


async def run(data_dir: Path, count: int, output: Path, all_claims: bool = False) -> None:
    index = json.loads((data_dir / "reference" / "claims_index.json").read_text(encoding="utf-8"))
    gold = json.loads((data_dir / "reference" / "gold_set_20.json").read_text(encoding="utf-8"))
    wanted = None if all_claims else {item["claim_id"] for item in gold[:count]}
    settings = load_settings()
    database = Database(data_dir / "local-eval.sqlite3")
    database.initialize()
    core = CoreClient(settings.soap_base_url, settings.soap_username, settings.soap_password)
    predictions = []
    try:
        selected = index if wanted is None else [claim for claim in index if claim["claim_id"] in wanted]
        for position, claim in enumerate(selected, 1):
            started = time.perf_counter()
            claim_dir = data_dir / "claims" / claim["claim_id"]
            files = [claim_dir / filename for filename in claim["files"]]
            ingestion_started = time.perf_counter()
            extracted = await asyncio.to_thread(extract_claim, files)
            content_fingerprints = bill_content_fingerprints(extracted)
            ingestion_seconds = round(time.perf_counter() - ingestion_started, 3)
            warnings = list(extracted.get("ocr_warnings", []))
            policy_started = time.perf_counter()
            try:
                policy = await core.get_policy(claim["policy_number"]) if core.configured() else {"policy_number": claim["policy_number"], "plan": "UNKNOWN"}
            except SoapError as exc:
                policy = {"policy_number": claim["policy_number"], "plan": "UNKNOWN"}
                warnings.append(f"Core policy lookup failed: {exc}")
            if policy.get("member_name") and extracted["fields"].get("patient_name"):
                similarity = difflib.SequenceMatcher(None, policy["member_name"].lower(), extracted["fields"]["patient_name"].lower()).ratio()
                if similarity >= 0.78:
                    extracted["fields"]["patient_name"] = policy["member_name"]
            file_hashes = [(sha256_file(path), path.name) for path in files]
            now = utc_now()
            database.execute(
                "INSERT INTO claims(claim_id,policy_number,status,created_at,updated_at) VALUES(?,?,?,?,?) "
                "ON CONFLICT(claim_id) DO UPDATE SET policy_number=excluded.policy_number,updated_at=excluded.updated_at",
                (claim["claim_id"], claim["policy_number"], "processing", now, now),
            )
            flags = detect_fraud(claim["claim_id"], extracted, file_hashes, database)
            result = adjudicate(extracted["fields"], extracted["line_items"], policy, flags)
            interpretation = await interpret_clause_rationale(
                base_url=settings.clause_llm_base_url, api_key=settings.clause_llm_api_key,
                model=settings.clause_llm_model, decision=result, plan=str(policy.get("plan") or "UNKNOWN"),
            ) if settings.clause_llm_base_url and settings.clause_llm_model else None
            metrics = {"ingestion_seconds": ingestion_seconds, "policy_lookup_seconds": round(time.perf_counter() - policy_started, 3), "total_seconds": round(time.perf_counter() - started, 3)}
            prediction = {
                "claim_id": claim["claim_id"], "decision": result["decision"], "payable_amount": result["payable_amount"],
                "fields": {key: extracted["fields"].get(key) for key in ("patient_name", "admission_date", "discharge_date", "diagnosis", "total_billed")},
                "policy_plan": policy.get("plan"), "sum_insured": policy.get("sum_insured"),
                "fraud_flags": flags, "metrics": metrics, "lines": result["lines"], "policy_clauses": result["policy_clauses"],
                "claim_type": result["claim_type"], "rule_version": result["rule_version"],
                "document_count": len(files), "page_count": len(extracted["pages"]),
                "page_types": dict(Counter(page.get("page_type", "other") for page in extracted["pages"])),
                "field_sources": extracted["field_sources"],
            }
            if warnings:
                prediction["warnings"] = warnings
            if interpretation:
                prediction["llm_interpretation"] = interpretation
            predictions.append(prediction)
            for path, (digest, _) in zip(files, file_hashes):
                database.execute(
                    "INSERT INTO documents(claim_id,filename,path,sha256,content_fingerprint,created_at) VALUES(?,?,?,?,?,?)",
                    (claim["claim_id"], path.name, str(path), digest, content_fingerprints.get(path.name), now),
                )
            print(f"Processed {position}/{len(selected)} {claim['claim_id']} · {result['decision']} · INR {result['payable_amount']}", flush=True)
    finally:
        await core.close()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(predictions, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {len(predictions)} predictions to {output}", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Run local OCR and deterministic claims processing against the gold sample or all supplied claims")
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--count", type=int, default=20)
    parser.add_argument("--all-claims", action="store_true", help="process all 60 indexed claims instead of only gold claims")
    parser.add_argument("--output", type=Path, default=Path("data/predictions.json"))
    args = parser.parse_args()
    if args.count < 1 or args.count > 20:
        parser.error("--count must be between 1 and 20")
    asyncio.run(run(args.data_dir, args.count, args.output, args.all_claims))


if __name__ == "__main__":
    main()


