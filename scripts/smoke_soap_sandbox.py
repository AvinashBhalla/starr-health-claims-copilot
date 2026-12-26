from __future__ import annotations

import asyncio
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import load_settings
from app.soap import CoreClient


async def main() -> None:
    settings = load_settings()
    core = CoreClient(settings.soap_base_url, settings.soap_username, settings.soap_password)
    if not core.configured():
        await core.close()
        raise SystemExit("Set SOAP_BASE_URL, SOAP_USERNAME, and SOAP_PASSWORD before running this sandbox check.")

    claim_id = "SYN-SOAP-SMOKE-" + datetime.now(timezone.utc).strftime("%Y%m%d")
    remarks = "Synthetic integration smoke test; no payment requested."
    try:
        first = await core.submit_decision(claim_id, "query", 0, remarks)
        status = await core.get_claim_status(claim_id)
        second = await core.submit_decision(claim_id, "query", 0, remarks)
    finally:
        await core.close()

    first_reference = first.get("ReferenceNumber")
    second_reference = second.get("ReferenceNumber")
    result = {
        "claim_id": claim_id,
        "first_status": first.get("Status"),
        "reconciled_status": status.get("Status"),
        "idempotent_reference_reused": bool(first_reference and first_reference == second_reference),
    }
    print(json.dumps(result, indent=2))
    if not result["idempotent_reference_reused"] or not status.get("Status"):
        raise SystemExit("SOAP submission or reconciliation smoke check did not pass.")


if __name__ == "__main__":
    asyncio.run(main())

