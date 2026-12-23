# Starr Health Claims Copilot

An on-premise-oriented claims review prototype for the Starr Health assignment. The system separates document processing, policy arithmetic, fraud/quality signals, officer review, SOAP integration, and evaluation.

## Architecture

```text
Upload / evaluation hook
        │
        ▼
SQLite-backed job queue ──► OCR / page classification / structured extraction
                                      │ fields retain source filename + page
                                      ▼
                       Fraud and quality checks across claims
                                      ▼
                    Deterministic line-level policy calculation
                    + cited clauses + optional India-hosted explainer
                                      ▼
                          Officer workbench and audit log
                                      │ confirmed decision only
                                      ▼
                  SOAP adapter: session / retries / request ID
                                      ▼
                             Status reconciliation
```

The payable amount is computed by explicit rules. The optional clause model can explain how supplied policy clauses relate to those calculations. Its response is citation-validated and cannot change a payable amount. With no configured India-hosted endpoint, deterministic citations still work and no claim data is sent to an LLM provider.

The current deterministic rule set is tagged `rules-v1`. Its version is visible in the workbench and included in automated and officer audit events so a future change can be compared with the baseline.

The supplied labels use `approve` inconsistently for bills with clause 5.1 exclusions. The prototype therefore treats deductions up to 2% of the billed amount as `approve`, and larger deductions as `partial`. This threshold is inferred from the supplied gold set, not stated in the policy wording, and should be confirmed with Starr before production. The payable amount itself always reflects every line-level exclusion and policy calculation. Paise are retained through the line calculations, then the aggregate payable is rounded half-up to whole rupees at the SOAP boundary.

## Run locally

Python 3.12 or newer is recommended. The app uses local RapidOCR as a fallback and Tesseract with English and Hindi language packs when available. Docker Compose includes Tesseract and the OCR dependencies. Neither OCR path sends documents to an external service.

```powershell
Copy-Item .env.example .env
docker compose up --build
```

Open [http://localhost:8000](http://localhost:8000). To run without Docker, use `python -m pip install -r requirements.txt` and `uvicorn app.main:app --reload --env-file .env`. Set `OCR_ENGINE=rapidocr` to choose RapidOCR, `tesseract` to require Tesseract, or `auto` to prefer Tesseract and fall back to RapidOCR.

### Test access

The prototype does not configure a workbench login. Run it on localhost for a single-user demo. Do not expose it to the internet or use real claim data until it is behind Starr's authenticated gateway with role-based access. For SOAP sandbox calls, enter the credentials from the assignment brief in the local `.env`; credentials are intentionally absent from this public source tree.

Compose binds port 8000 to VM loopback by default. For a VM demo, use an SSH local port forward and open localhost on your workstation. Expose it on an officer network only behind the insurer's authenticated gateway.

The Oracle VM that hosts JobBeeper already uses port 8000. Keep its services untouched and run the claims stack on a separate loopback port with `HOST_PORT=8003 docker compose up -d --build`. A private workstation preview can use `ssh -L 18003:127.0.0.1:8003 <ssh-user>@<oracle-vm>` and then open [http://localhost:18003](http://localhost:18003). This tunnel is private and does not satisfy the public live-link requirement by itself. Public routing needs a separate reviewed proxy route and must not replace JobBeeper's existing service or data volumes.

The `.env.example` keeps SOAP credentials blank. Add the assignment's sandbox values locally to the untracked `.env` file, then replace them with secret-manager values for deployment. The database and claim files live under `data/`, which is ignored by Git.

## Evaluation hook

The required hook is disabled by default. Enable it only in an evaluation deployment with `EVAL_HOOK_ENABLED=true`. When the service is routed under `/starr/`, set `PUBLIC_PATH_PREFIX=/starr` so the returned status URL stays under the claims route and does not overlap with other apps on the same host.

```http
POST /api/eval/claims
Content-Type: application/json

{"claim_id":"CLM061","policy_number":"STH2400074","files":["https://example.test/bill.pdf"],"network":true}
```

The API returns a relative `status_url`. Poll it until the status is `ready` or `failed`. The ready result includes `decision`, `payable_amount`, the required extracted fields, and `fraud_flags`, plus line-level reasons and supporting evidence. The hook limits URL downloads to public HTTP(S) hosts, rejects local/private addresses, and caps each file at `MAX_UPLOAD_MB`.

## Evaluation workflow

Keep the provided claim archive and all extracted data outside Git. Set the SOAP sandbox values in the untracked `.env` file before running the gold set. The SOAP URL used by the working sandbox is `https://d1zpa9eaxy19y4.cloudfront.net/core`.

```powershell
$claimData = Join-Path $env:TEMP 'starr-claims-eval'
python scripts/import_pack.py C:\Users\avibh\Downloads\1797832538736-starr_claims_v1.zip --data-dir $claimData
python scripts/run_local_eval.py --data-dir $claimData --output (Join-Path $claimData 'predictions.json')
python scripts/evaluate.py --gold (Join-Path $claimData 'reference\gold_set_20.json') --predictions (Join-Path $claimData 'predictions.json')
```

`run_local_eval.py` processes the first 20 claims in the gold set with the same local OCR and deterministic adjudication path used by the workbench. Prediction records are JSON objects keyed by `claim_id`. The evaluator reports decision accuracy, field-level F1, payable amount MAE and relative error, and average per-step latency from `metrics` when present. It makes no calls to external model services. Without SOAP sandbox credentials, policy lookups return `UNKNOWN` and the results will be officer queries, so configure `.env` first.

Run unit tests with `pytest -q`.

### Local gold-set baseline

The local OCR plus sandbox policy-lookup run evaluated all 20 supplied gold claims. It reached 100% decision accuracy and ₹0.10 payable MAE. Field F1 was 1.00 for patient name, admission date, diagnosis, and billed total, and 0.95 for discharge date. Mean latency was 8.32 seconds for ingestion, 5.36 seconds for policy lookup, and 13.68 seconds end to end in the latest run. These are synthetic-set measurements, not a production accuracy or latency guarantee. The discharge-date miss is retained as a source conflict for officer review rather than silently inferred from other dates.

A separate local OCR smoke run processed all 60 synthetic claims across 286 pages and extracted 605 line items. All five required fields were present on every claim, with no empty OCR pages or document-processing errors. Field presence is a pipeline-completion check, not an accuracy score for the 40 claims outside the gold set.

## Workbench review flow

1. Upload multiple PDFs or phone images, or submit a job through the evaluation hook.
2. Review OCR fields, page types, detected line items, fraud/quality signals, and each amount's explanation.
3. Open a field's linked source page and check the cited clause text.
4. Select an officer decision, enter a reason, and confirm. The override is recorded in the audit log.
5. If SOAP is configured, the adapter submits the decision using a stable request ID and reads the core status back. The workbench has a reconciliation action for later checks.

## Feature status

| Requirement | Status in this prototype |
| --- | --- |
| M1 Discovery, architecture, five-officer rollout, risks, residency | Documented in [ARCHITECTURE.md](ARCHITECTURE.md) and [docs/architecture.md](docs/architecture.md) |
| M2 Queued multi-file ingestion, OCR, page classification, extraction, progress | Implemented. URL downloads retry three times. OCR and handwriting still need broader accuracy validation |
| M3 Deterministic line-level adjudication and policy citations | Implemented as `rules-v1`. Optional clause explainer is disabled unless configured. Gold-set approve/partial mapping remains a provisional inferred threshold |
| M4 Duplicate, date, total, and identity quality signals | Implemented as review signals |
| M5 Officer queue, source-page links, reasoned decisions, audit, turnaround data | Implemented for the local prototype. Production authentication and roles are absent |
| M6 SOAP sessions, retries, idempotency, and reconciliation | Adapter and tests implemented. Read-only policy lookup, a synthetic submit/reconcile, an identical idempotent retry, and expired-session refresh were exercised against the SOAP sandbox |
| M7 Released claim type and co-pay change | Waiting for the exact released specification. The portal page and supplied ZIP do not show its parameters |
| G1 Reproducible evaluation | Local evaluator reports decision accuracy, amount error, field F1, and stage latency. The unit and edge suite has 42 passing tests. Per-claim model cost is zero in the default no-LLM path. No production cost benchmark is claimed |
| G2 Audit trail | Automated, officer, failure, and SOAP reconciliation events are recorded |
| Bonus: Hindi OCR | Hindi Tesseract language data is supported in the container. Handwritten Hindi performance is unverified |
| Bonus: claim-grounded officer chat | Not implemented |
| Bonus: on-prem Docker Compose | Compose configuration is included. The container has not been built on this workstation |

## AI usage log

- OpenAI Codex was used during development for implementation assistance, test debugging, and documentation review.
- The claim-processing default uses local OCR and deterministic policy calculations. It does not send documents or claim data to an external LLM.
- An optional OpenAI-compatible clause explainer can be enabled with an approved India-hosted endpoint. It receives relevant policy clauses and a minimized rule result. It cannot set payable amounts or final decisions.
- No generated model output is treated as a fraud conclusion or submitted to the SOAP core without officer action.

## Pilot and deployment notes

See [ARCHITECTURE.md](ARCHITECTURE.md) for the system diagram, data model, trade-offs, and Oracle VM notes. See [docs/architecture.md](docs/architecture.md) for the five-officer pilot, success criteria, risks, data-residency controls, scaling path, and decisions kept outside the LLM.

## Known prototype boundaries

- OCR quality on faint scans, cursive handwriting, and handwritten Hindi needs measured review. Hindi OCR is included in the container, but OCR output is never assumed correct without source-page review.
- A single-process SQLite queue is suitable for the synthetic pilot. Production scale should use a durable India-region queue and a worker pool while preserving idempotent job state.
- The assignment's change request is scheduled to unlock on 23 Dec at 10:00. The new claim type and rule are not guessed in advance. Add the released specification to `CHANGELOG.md`, implement it as a versioned rule, and extend regression fixtures before submission.
- Public repository publication should contain code and docs only. The supplied claims, gold labels, OCR outputs, local database, and `.env` remain untracked.

