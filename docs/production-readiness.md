# Production readiness status

This is a deployment checklist for the Starr claims copilot. A passing synthetic evaluation is not production approval.

## Implemented in the application

- Optional officer sign-in with signed, time-limited sessions, PBKDF2 password hashes, reviewer/approver/auditor/admin roles, CSRF checks, logout, and basic per-account/IP login throttling. Authentication is disabled on the public synthetic assignment demo to avoid blocking evaluator access.
- Security response headers and fail-closed startup when authentication is enabled without a signing key and user records.
- Docker process runs directly as an unprivileged UID, drops all Linux capabilities, and enables `no-new-privileges`.
- The required evaluation hook is enabled on the public synthetic demo and controlled by `EVAL_HOOK_ENABLED` on other deployments. It is unauthenticated by contract, so it must stay isolated from real claim data.
- OCR and deterministic rules run locally. The checked Oracle instance metadata reports `ap-mumbai-1` (Mumbai, India). The public demo has Sarvam Chat enabled for clause explanations only; it sends a minimized rule result and retrieved policy text, validates citations against supplied clauses, and cannot change the deterministic decision or amount. Raw documents, patient fields, diagnosis, and OCR text are omitted from that request.
- The queue, source-page evidence, officer decision/override audit and SOAP reconciliation remain available.

## Required before any real-claim pilot

| Gate | Current state | Required evidence or action |
|---|---|---|
| Officer identity | Login is disabled on the public synthetic demo. Optional local accounts and roles exist, but Starr staff identities and MFA are not integrated | Before real claims, Starr chooses SSO/MFA or accepts local account operations; provision named accounts and test reviewer/approver separation |
| Core claim identity | The sandbox contract has no claim-registration operation; the workbench tracking ID is submitted as `ClaimId` | Map each case to the insurer core's registered claim ID before connecting a real core; confirm whether claim registration happens upstream |
| Transport and perimeter | Public HTTPS route and certificate validation work; proxy trust, network allowlists, and independent penetration testing remain unverified | Confirm trusted proxy configuration, network allowlists, gateway throttling, vulnerability scan and CERT-In-empanelled assessment as required by Starr |
| Storage and recovery | Application data is stored on the Mumbai VM volume | Confirm OCI volume encryption/key ownership, backup residency, retention/deletion schedule, restore test, access monitoring and key rotation |
| Policy approval | Rule arithmetic is coded and synthetic/gold-tested | Policy owner signs off rule order, labels, exclusions, claim timing and inferred approve/partial threshold |
| Day-care list | Supplied wording refers to Annexure II, but the supplied PDFs contain only one page and omit the list | Obtain the actual Annexure II or portal release list; validate procedure matching and add regression cases before automated day-care approval |
| Initial waiting period | Current behavior uses admission timing as a conservative proxy | Wording speaks about when illness was contracted. Confirm the business interpretation or provide onset-date extraction and officer review flow |
| General exclusions | Explicit OCR mentions of cosmetic treatment, self-inflicted injury, or treatment outside India set payable to zero and route to officer query under clause 5.2. Implicit evidence, negation, and country/location extraction are not fully supported | Validate explicit and ambiguous evidence with policy owners; add reliable structured location/injury evidence and tests before automated decisions |
| Claim filing timeline | The policy PDFs state a 30-day submission window and further-document handling | Define source dates and whether this rule must block or query; add tests and UI evidence |
| OCR | Sarvam Parse was measured on 11 public, isolated IIIT Hindi word crops from the training-sample gallery: 7/11 exact words, CER 9/78 = 0.115. Local OCR was 0/11 exact. This is neither a held-out test nor a full claim-page benchmark; the public demo uses local OCR | Evaluate a larger, representative and licensed page/form sample; report field accuracy and officer correction/abstention rate before relying on Hindi handwriting |
| Clause model | Sarvam Chat V2 is configured on the public demo and a synthetic live adapter call returned a clause explanation with an allowlisted citation. It receives a minimized result and policy text, not raw claim documents. Provider terms and data handling still need insurer approval | Complete provider and data-handling review before a real-claim pilot; monitor citation validity and model failures |
| Operations | Docker Compose and the app were exercised on the VM | Add monitored worker service, durable queue, tested backups/restore, alerting, incident response and deployment rollback before scale |

## Verified test evidence

- 79 unit/API/security tests passed locally, including missing-policy amount hold, same-page officer verification, document-conflict confirmation, API decision-gate, and OCR near-duplicate regressions.
- Six M7 synthetic rule regressions passed.
- All 60 supplied claims, 286 files/pages, and 604 bill lines were exercised with local OCR and SOAP policy lookup. Page classes were 72 bill, 60 discharge, 60 prescription, 60 ID, and 34 other. All five required fields and their source links were present for 60/60; there were no OCR or policy lookup warnings. Only the 20 gold cases are scored for accuracy.
- The 60-claim pass produced 6 total-mismatch, 1 impossible-date, and 2 name/age signals. No exact or high-similarity duplicate was flagged in the pack. Exact and lightly altered bill-copy synthetic tests pass, but the pack has no labelled fraud answers to calculate precision/recall.
- All 60 supplied claims predate M7, so the pack run exercises only `rules-v1`. M7 amount/decision behavior is covered by six synthetic regressions and a separately labelled live synthetic claim.
- All 20 supplied gold decisions matched in the final synthetic-data run; payable mean absolute error was ₹0.10. Discharge-date F1 was 0.95.
- The user ran the local Sarvam benchmark on 11 public IIIT handwritten Hindi word crops from the training-sample gallery. Exact word match was 7/11 and CER was 0.115 over 78 reference characters; local OCR exact match was 0/11. No claim-pack files were sent. These crops are not a held-out test set and do not measure full-page claim extraction.
- These results cover the supplied cases and a small training-gallery word-crop smoke check. They do not replace policy-owner sign-off, a representative held-out handwritten-page evaluation, external security assessment or pilot monitoring.

## Dependency scan

`pip-audit` on both runtime and development requirements reports one moderate Pillow advisory, CVE-2026-137940, against Pillow 13.0.0. The reviewed advisory describes a crash when applications run ImageMath integer divide/modulo on crafted mode-I image pixels; this repository does not call Pillow ImageMath. The advisory currently lists no patched Pillow release, so this remains visible to dependency scanners and must be rechecked when Pillow publishes a fix. This is not a zero-findings security scan.

## Release gate

Do not call the service production-ready until Starr has approved the policy interpretations and identity/security controls above, the missing day-care annexure is resolved, and the deployment has passed the insurer's security and operational acceptance checks. Keep `EVAL_HOOK_ENABLED=false` in a production deployment.

