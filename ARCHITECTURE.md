# Starr Health Claims Copilot Architecture

## System flow

```mermaid
flowchart LR
    A[Officer upload or eval hook] --> B[FastAPI intake]
    B --> C[(SQLite jobs and claims)]
    C --> D[Async worker]
    D --> E[PDF text extraction and OCR]
    E --> F[Page classification and structured extraction]
    F --> G[Fraud and quality signals]
    G --> H[Deterministic policy rules]
    H --> I[Clause citations and optional LLM explanation]
    I --> J[Officer workbench]
    J --> K[Human decision with reason]
    K --> L[SOAP adapter]
    L --> M[Core status reconciliation]
    B -. every lifecycle action .-> N[(Audit events)]
    D -. automated decision and metrics .-> N
    J -. officer decision .-> N
    L -. submission and reconciliation .-> N
```

## Data model

| Table | Key fields | Purpose |
| --- | --- | --- |
| `claims` | `claim_id`, policy number, status, decision, payable amount, network status, extracted JSON, policy JSON, metrics, SOAP status | Current claim state, policy version and latest automated or officer decision |
| `jobs` | `job_id`, `claim_id`, status, progress, stage, input files, network status, error | Queued work and visible processing progress |
| `documents` | `id`, `claim_id`, filename, local path, SHA-256, page count | Source documents and duplicate matching across claims |
| `audit_events` | `id`, `claim_id`, event type, actor, details JSON, timestamp | Append-only record of queueing, automated decisions, officer actions, errors, and core reconciliation |

Extracted fields and line items retain source filename and page references in the claim JSON. Original files remain under the configured local data directory. SQLite and claim files are outside the public repository.

## Design decisions and trade-offs

- **Amounts use deterministic rules.** The LLM is limited to explaining policy text supplied by the rule engine. Its citations are checked against that text, and the model cannot write amounts, change a decision, raise a fraud finding, or submit to the core.
- **Human review precedes core writes.** Automated decisions are presented for officer review. An officer action includes a reason, is audited, and is the only action that calls the SOAP submit operation.
- **The hosted prototype uses SQLite and one worker.** This keeps local setup simple and is sufficient for the synthetic evaluation. It is not a 40,000-claims-per-month production topology. A production deployment needs a durable queue, worker pool, database service, monitoring, backups, and tested disaster recovery.
- **OCR runs locally by default.** Tesseract can use English and Hindi language data, with RapidOCR available as a local fallback. Faint scans and handwriting require officer verification. Hindi handwriting accuracy has not been independently benchmarked.
- **The SOAP adapter is isolated.** It owns session refresh, bounded retry behavior, stable request IDs, and status reconciliation. Sandbox policy reads were exercised. End-to-end decision submission against the hosted sandbox remains unverified, so production integration needs a contract test with the core owner.
- **Uncertain evidence should query.** A source conflict or material fraud signal routes the claim for review. Signals are not declarations of fraud.
- **The current decision label threshold is provisional.** The supplied gold labels use `approve` inconsistently for small clause 5.1 deductions. `rules-v1` maps deductions no greater than 2% of billed amount to `approve` and larger deductions to `partial`. Starr must confirm this convention before production.
- **The M7 rules are date-versioned.** `rules-v2` applies only to admissions on or after 1 Jan 2027. Day-care inference uses discharge-summary text or same-date admission and discharge. Room-rent capping and proportional deductions are skipped for day-care, while waiting periods, non-payables, cataract sub-limits, and co-pay remain active. Non-network status adds 15 percentage points after other deductions, combined with age co-pay up to 30%.
- **Queued claims keep their admission-date rules.** Workers select the rules from the extracted admission date at processing time, not the queue date. If effective-date network status is unknown, the result goes to officer query. An officer network-status change recalculates and audits the result; it does not submit to SOAP. A decision still requires officer confirmation.

## Data residency and security

Run the application, database, source documents, logs, backups, OCR, and any clause model endpoint in the insurer's India-controlled environment. The default path sends no claim documents to an external model. If clause reasoning is enabled, configure an approved India-hosted OpenAI-compatible endpoint and confirm its logging and retention behavior with the client. Store secrets outside Git using a secret manager or a local untracked environment file. The app has optional local accounts and role checks but no Starr SSO/MFA or tenant isolation. The current single-worker SQLite topology is not validated for 40,000 claims a month. Protect the VM with encrypted storage, network controls, backups, and an authenticated gateway before real-claim use.

## Oracle VM deployment

The Compose file is suitable for a Linux Oracle VM with Docker Engine and the Compose plugin. It binds port `8000` to VM loopback by default and supports `HOST_PORT=8003` for a second service on a host that already uses port 8000. For a private demo, access it through an SSH tunnel. To provide the required public evaluation link, configure a separate TLS reverse proxy route and expose only the required network ports without replacing any existing service or data volume. Select an India region and verify the VM, attached storage, backups, and any model endpoint remain in India. The container has not been built on this Windows workstation because Docker CLI is unavailable here.

## Five-officer pilot

Use the pilot stages, success gates, and risk mitigations in [docs/architecture.md](docs/architecture.md). Begin with shadow processing on synthetic claims, move to supervised assisted review only after claims owners approve the rules and source quality, then expand under measured gates. Keep a manual fallback and require officer confirmation for every SOAP submission.

