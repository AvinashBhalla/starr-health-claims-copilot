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

The payable amount is computed by explicit rules. A clause explainer can describe how supplied policy wording relates to those calculations; a separate claim chat can answer officer questions about the selected claim. Both are citation-constrained and cannot change a payable amount or decision. Set `CLAUSE_LLM_PROVIDER=sarvam`, keep `SARVAM_API_KEY` in the untracked `.env` or a secret manager, and optionally set `CLAUSE_LLM_MODEL=sarvam-105b`. The integration uses the Sarvam Python SDK and Chat Completions V2. When an officer asks a claim-chat question, it sends selected structured dates, diagnosis, bill-line descriptions and amounts, rule reasons, and relevant policy clauses. It omits raw uploads, patient name, and policy number. The provider is disabled by default; the public assignment demo enables Sarvam Chat while document OCR remains local. If the provider call fails, the officer still sees deterministic amounts and citations. Run `python scripts/test_sarvam_chat.py` for one short, synthetic first-call check; it prompts for a hidden key if none is set and never saves it. To enable Sarvam on the Oracle VM, run `python3 scripts/enable_sarvam_chat.py --restart` from the project directory; the script prompts with hidden input, updates only the three Sarvam settings in `.env`, restricts `.env` to mode 600, restarts the claims service, and checks health.

The deterministic rule set is selected from the claim's admission date. `rules-v1` stays in effect before 1 Jan 2027. `rules-v2` applies from that date and includes M7 day-care and non-network co-pay handling. The selected version is visible in the workbench and audit events, so claims already queued with earlier admission dates keep their prior calculation. The supplied policy PDFs refer to an Annexure II day-care procedure list but do not include it; the workbench warns officers to confirm listed-procedure eligibility before approval.

The supplied labels use `approve` inconsistently for bills with clause 5.1 exclusions. The prototype therefore treats deductions up to 2% of the billed amount as `approve`, and larger deductions as `partial`. This threshold is inferred from the supplied gold set, not stated in the policy wording, and should be confirmed with Starr before production. The payable amount itself always reflects every line-level exclusion and policy calculation. Paise are retained through the line calculations, then the aggregate payable is rounded half-up to whole rupees at the SOAP boundary.

## Run locally

Python 3.12 or newer is recommended. The app uses local RapidOCR as a fallback and Tesseract with English and Hindi language packs when available. Docker Compose includes Tesseract and the OCR dependencies. Neither OCR path sends documents to an external service.

```powershell
Copy-Item .env.example .env
docker compose up --build
```

Open [http://localhost:8000](http://localhost:8000). To run without Docker, use `python -m pip install -r requirements.txt` and `uvicorn app.main:app --reload --env-file .env`. `OCR_ENGINE=auto` uses Sarvam Document AI when `SARVAM_API_KEY` is configured; otherwise it uses local Tesseract and falls back to RapidOCR. Set `OCR_ENGINE=sarvam` to require the handwriting-capable provider, `rapidocr` to choose RapidOCR, or `tesseract` to require Tesseract. Sarvam processes document pages through its India-hosted Document AI API and charges per page; configure it only after reviewing the provider terms and data handling for your deployment.

To compare Sarvam with the local OCR on 11 public IIIT Hindi handwritten word samples, run `python scripts/benchmark_public_hindi_handwriting.py`. These images are from the public training-sample gallery, not a held-out test split. If `SARVAM_API_KEY` is not set, the script asks for it without echoing or saving it. Before sending anything, it shows estimated credit usage and requires you to type `RUN`; it sends only these public sample crops and reports exact-word accuracy and character error rate. This is a small word-crop check, not a full claim-form accuracy measurement.

### Officer access and deployment security

The workbench supports signed, eight-hour officer sessions and role checks (`reviewer`, `approver`, `auditor`, `admin`). Passwords are stored as PBKDF2 hashes, the session cookie is HTTP-only and SameSite strict, and state-changing requests require a CSRF token. `AUTH_ENABLED=true` fails startup unless a signing key and at least one account are configured. Keep the signing key and user JSON in a secret manager or an untracked `.env`; never commit them. Use `python scripts/create_auth_user.py` to create one password-hash record without printing the password. Set `SECURE_COOKIES=true` only when the app is reached over HTTPS.

The assignment evaluation hook is a deliberate exception: it is available without an officer session only when `EVAL_HOOK_ENABLED=true`, as required by the test contract. Keep it enabled only on an isolated synthetic evaluation deployment. The production officer deployment should set it to `false`.

Authentication and role checks in this app are a baseline, not a full insurer identity program. Production rollout still needs Starr SSO/MFA integration or formal acceptance of local account management, gateway rate limits, monitoring, encryption and key rotation, retention/deletion controls, backup restore tests, and a security assessment. Do not use real claimant data until those are approved.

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

The API returns a relative `status_url`. Poll it until the status is `ready` or `failed`. The ready result includes `decision`, `payable_amount`, `claim_type`, the required extracted fields, and `fraud_flags`, plus line-level reasons and supporting evidence. `network=true` marks a network hospital and `network=false` marks a non-network hospital. The hook limits URL downloads to public HTTP(S) hosts, rejects local/private addresses, and caps each file at `MAX_UPLOAD_MB`.

## Evaluation workflow

Keep the provided claim archive and all extracted data outside Git. Set the SOAP sandbox values in the untracked `.env` file before running the gold set. The SOAP URL used by the working sandbox is `https://d1zpa9eaxy19y4.cloudfront.net/core`.

```powershell
$claimData = Join-Path $env:TEMP 'starr-claims-eval'
python scripts/import_pack.py C:\Users\avibh\Downloads\1797832538736-starr_claims_v1.zip --data-dir $claimData
python scripts/run_local_eval.py --data-dir $claimData --output (Join-Path $claimData 'predictions.json')
python scripts/evaluate.py --gold (Join-Path $claimData 'reference\gold_set_20.json') --predictions (Join-Path $claimData 'predictions.json')
```

`run_local_eval.py` processes the first 20 claims in the gold set with the same local OCR and deterministic adjudication path used by the workbench. Add `--all-claims` to process all 60 supplied claims for pipeline coverage; only the 20 gold claims have expected decisions and payable amounts. Prediction records are JSON objects keyed by `claim_id`. The evaluator reports decision accuracy, field-level F1, payable amount MAE and relative error, and average per-step latency from `metrics` when present. It makes no calls to external model services. Without SOAP sandbox credentials, policy lookups return `UNKNOWN` and the results will be officer queries, so configure `.env` first.

Install the development dependencies and run unit tests with `python -m pip install -r requirements-dev.txt` and `pytest -q`. The production image installs only `requirements.txt`.

### Local gold-set baseline

The final local run through OCR and sandbox policy lookup scored all 20 supplied gold claims at 100% decision accuracy and ₹0.10 payable MAE. Field F1 was 1.00 for patient name, admission date, diagnosis, and billed total, and 0.95 for discharge date. Mean latency was 6.18 seconds for ingestion, 5.15 seconds for policy lookup, and 11.33 seconds end to end. These are synthetic-set measurements, not a production accuracy or latency guarantee. The discharge-date miss is retained as a source conflict for officer review rather than silently inferred from other dates.

The final all-claims pass processed 60/60 claims, 286 files/pages, and 604 bill lines. Page classification returned 72 bill, 60 discharge, 60 prescription, 60 ID, and 34 other pages. All five required fields had values and source-page links for all 60 claims, with zero OCR or policy-lookup warnings. Nine claims raised quality signals: six total mismatches, one impossible date, and two name/age mismatches. No exact duplicate-file signal fired; the pack has no byte-identical file pair across claims. These signals have no per-claim fraud gold labels, and the other 40 claims have no expected payable answer, so they are coverage results rather than accuracy scores.

### M7 change request evaluation

`python scripts/evaluate_m7.py` runs six deterministic synthetic regressions without claim-pack data or external services. It compares the previous rules with the admission-date-selected rules and checks both payable amounts and claim type.

| Case | Before M7 | After M7 |
| --- | ---: | ---: |
| Day-care room rent and related deductions | ₹39,000 | ₹48,000 |
| Non-network family claim | ₹20,000 | ₹17,000 |
| Senior plus non-network co-pay, capped at 30% | ₹40,000 | ₹35,000 |
| Same-day admission on 31 Dec 2026 | ₹20,000 | ₹20,000 |
| Day-care cataract with attendant charge | ₹35,000 | ₹35,000 |
| Non-network co-pay after sum-insured cap | ₹100,000 | ₹85,000 |

The latest M7 evaluator run passed 6/6 cases. These fixtures check the 1 Jan 2027 boundary, room-rent waiver, 15% non-network co-pay after other deductions, combined co-pay cap, and retained non-payable and cataract limits. They are rule regressions, not hidden-claim accuracy results.

The live workbench was also exercised with a separately labeled synthetic 2-page claim: same-day admission/discharge on 2 Jan 2027, day-care text in the discharge summary, and non-network status. It was classified as `daycare` under `rules-v2`, cited M7.1 and M7.2, and calculated ₹40,800 payable from ₹48,000 billed. The claim was left unsubmitted. This demonstrates the workflow; it does not add a new gold claim or measure hidden-claim accuracy.

## Workbench review flow

1. Upload multiple PDFs or phone images. A claim reference is optional because the workbench creates its own tracking ID; that ID tracks the workbench case and is not presented as a claim number issued by the insurer's core. If a claim reference is printed on a document, OCR extracts it with a source-page link. A policy number can also be extracted or entered. If it is missing, conflicting, or the policy lookup cannot verify coverage, all payable lines stay at ₹0 and the case is held for review. An officer can verify the number from the same screen against the core, state a reason, and confirm any mismatch with the document; the verification and recalculation are audited. Until that lookup succeeds, the API refuses any decision except query. The evaluation hook keeps its required claim ID and policy number fields unchanged.
2. Review OCR fields, page types, detected line items, fraud/quality signals, and each amount's explanation.
3. Open a field's linked source page and check the cited clause text.
4. Select an officer decision, enter a reason, and confirm. The override is recorded in the audit log.
5. If SOAP is configured, the adapter submits the decision using a stable request ID and reads the core status back. The workbench has a reconciliation action for later checks.

The assignment SOAP sandbox exposes policy lookup, decision submission, and status lookup, but no claim-registration operation. It accepts the workbench claim ID in its decision call. A real insurer core must map the workbench tracking ID to its own registered claim ID before submission; that system-specific mapping is not implemented by this assignment adapter.

## Feature status

| Requirement | Status in this prototype |
| --- | --- |
| M1 Discovery, architecture, five-officer rollout, risks, residency | Documented in [ARCHITECTURE.md](ARCHITECTURE.md) and [docs/architecture.md](docs/architecture.md) |
| M2 Queued multi-file ingestion, OCR, page classification, extraction, progress | Implemented. Workbench intake can start from attachments alone, creates a tracking ID, extracts policy and claim references with source pages, and holds the claim at ₹0/query when policy identity or coverage is missing, conflicting, or unresolved. An officer can verify it against the core from the review page; document conflicts require explicit confirmation and every verification is audited. Non-query decisions are blocked by the API until verified. The evaluation hook contract is unchanged. URL downloads retry three times. OCR and handwriting still need broader accuracy validation |
| M3 Deterministic line-level adjudication and policy citations | `rules-v1` and admission-date-selected `rules-v2` are implemented. Explicit OCR mentions of clause 5.2 exclusions hold payable at ₹0 and route to officer query; implicit evidence and the claim filing window still need policy-owner-confirmed data and handling. Optional Sarvam Chat explanations validate citations and cannot change amounts. Gold-set approve/partial mapping remains an inferred threshold |
| M4 Duplicate, date, total, and identity quality signals | Implemented as review signals. Duplicate checking uses exact file hashes plus high-similarity OCR fingerprints for bill pages, including rescans/light edits. The full pack produced 6 total-mismatch, 1 impossible-date, and 2 name/age signals; no exact or high-similarity duplicate appeared. Positive altered-copy and negative distinct-bill tests pass, but the pack has no labelled fraud answers to measure recall or false-positive rate |
| M5 Officer queue, source-page links, reasoned decisions, audit, turnaround data | Implemented. The review page keeps officer actions visible, highlights total mismatches, and opens readable policy citations and audit details inline. It includes an optional claim-grounded chat for questions about claim facts and cited rules. Session login and reviewer/approver/auditor/admin role checks are available when enabled |
| M6 SOAP sessions, retries, idempotency, and reconciliation | Adapter and tests implemented. Live sandbox smoke test recorded a synthetic zero-pay query, reconciled status, and reused the same reference on an identical retry; session-expiry and retry edge cases are covered by tests |
| M7 Released claim type and co-pay change | Implemented from the portal release. Day-care starts 1 Jan 2027, skips room-rent caps and proportional deductions, and retains other policy rules. Non-network care adds 15% co-pay after deductions, combined with age co-pay up to 30%. The hook returns `claim_type`; six synthetic evals pass |
| G1 Reproducible evaluation | Local evaluator reports decision accuracy, amount error, field F1, and stage latency. The unit/API/security suite has 83 passing tests. Per-claim model cost is not measured in this local no-LLM run. No production cost benchmark is claimed |
| G2 Audit trail | Automated, officer, failure, and SOAP reconciliation events are recorded |
| Bonus: Hindi OCR | On 11 public IIIT training-gallery word crops, Sarvam got 7/11 exact and CER 0.115; local OCR got 0/11 exact. These are not held-out test images or full claim-page evidence; Sarvam Document AI OCR is not enabled on the public demo |
| Bonus: claim-grounded officer chat | Implemented as an on-demand “Ask about this claim” panel. It answers from structured claim facts, line calculations, and cited clauses; citations are restricted to references in the review. It cannot change the deterministic payable amount or officer decision. The transcript stays in the browser session and is not added to the audit database |
| Bonus: on-prem Docker Compose | Compose configuration is included. The container has not been built on this workstation |

## AI usage log

- OpenAI Codex was used during development for implementation assistance, test debugging, and documentation review.
- The claim-processing default uses local OCR and deterministic policy calculations. It does not send uploads to an external LLM.
- When an officer explicitly asks the claim chat a question, the configured Sarvam Chat provider receives selected structured claim facts, line amounts/reasons, and relevant policy clauses. Raw uploads, patient names, policy numbers, and the chat transcript are not sent as context or stored in the audit database. Chat answers cannot set payable amounts or final decisions. Provider use still requires the deployment owner to approve provider terms and data handling.
- No generated model output is treated as a fraud conclusion or submitted to the SOAP core without officer action.

## Pilot and deployment notes

See [ARCHITECTURE.md](ARCHITECTURE.md) for the system diagram, data model, trade-offs, and Oracle VM notes. See [docs/architecture.md](docs/architecture.md) for the five-officer pilot, success criteria, risks, data-residency controls, scaling path, and decisions kept outside the LLM.
See [docs/production-readiness.md](docs/production-readiness.md) for the concrete gates that remain before real-claim use.

## Known rollout boundaries

- OCR quality on faint scans and cursive handwriting needs measured review. The 11-word Hindi benchmark is too small and too unlike full claim pages to treat extracted values as reliable; an officer must verify handwriting-based fields against the source page.
- A single-process SQLite queue is suitable for the synthetic pilot. Production scale should use a durable India-region queue and a worker pool while preserving idempotent job state.
- `rules-v2` is selected from admission date, so jobs processed after the change still use `rules-v1` for admissions before 1 Jan 2027. Unknown network status routes an effective-date claim to officer review until the officer confirms the hospital status.
- Public repository publication should contain code and docs only. The supplied claims, gold labels, OCR outputs, local database, and `.env` remain untracked.
- The built-in accounts are not connected to Starr's identity provider, MFA, or staff lifecycle. These need client-side configuration and security approval.
- Some policy interpretation points need policy-owner sign-off: the 30-day wording refers to when an illness was contracted while the available claim pack mostly provides admission dates, and general exclusions in clause 5.2 do not yet have complete structured evidence extraction. Do not use automated amounts as final decisions for these unresolved cases.

