# Production readiness status

This is a deployment checklist for the Starr claims copilot. A passing synthetic evaluation is not production approval.

## Implemented in the application

- Officer sign-in with signed, time-limited sessions, PBKDF2 password hashes, reviewer/approver/auditor/admin roles, CSRF checks, logout, and basic per-account/IP login throttling.
- Security response headers and fail-closed startup when authentication is enabled without a signing key and user records.
- Docker process runs directly as an unprivileged UID, drops all Linux capabilities, and enables `no-new-privileges`.
- The required evaluation hook is separate and remains disabled unless `EVAL_HOOK_ENABLED=true`.
- OCR and deterministic rules run locally. The checked Oracle instance metadata reports `ap-mumbai-1` (Mumbai, India). No external LLM is configured.
- Optional Sarvam Chat V2 clause explanation is integrated with the Python SDK. It is opt-in, sends a minimized rule result plus retrieved policy text, validates citations against the clauses supplied, and cannot change the deterministic decision or amount. The public demo does not have `SARVAM_API_KEY` configured, so no live clause-model call is active there.
- The queue, source-page evidence, officer decision/override audit and SOAP reconciliation remain available.

## Required before any real-claim pilot

| Gate | Current state | Required evidence or action |
|---|---|---|
| Officer identity | Local login is enabled on the demo with one bootstrap administrator; Starr staff identities and MFA are not integrated | Starr chooses SSO/MFA or accepts local account operations; provision named accounts and test reviewer/approver separation |
| Transport and perimeter | Public HTTPS route and certificate validation work; proxy trust, network allowlists, and independent penetration testing remain unverified | Confirm trusted proxy configuration, network allowlists, gateway throttling, vulnerability scan and CERT-In-empanelled assessment as required by Starr |
| Storage and recovery | Application data is stored on the Mumbai VM volume | Confirm OCI volume encryption/key ownership, backup residency, retention/deletion schedule, restore test, access monitoring and key rotation |
| Policy approval | Rule arithmetic is coded and synthetic/gold-tested | Policy owner signs off rule order, labels, exclusions, claim timing and inferred approve/partial threshold |
| Day-care list | Supplied wording refers to Annexure II, but the supplied PDFs contain only one page and omit the list | Obtain the actual Annexure II or portal release list; validate procedure matching and add regression cases before automated day-care approval |
| Initial waiting period | Current behavior uses admission timing as a conservative proxy | Wording speaks about when illness was contracted. Confirm the business interpretation or provide onset-date extraction and officer review flow |
| General exclusions | Clause 5.2 is represented in the citation catalog but not fully supported by structured evidence extraction | Define evidence and review path for cosmetic treatment, self-inflicted injury and treatment outside India; test explicit and ambiguous cases |
| Claim filing timeline | The policy PDFs state a 30-day submission window and further-document handling | Define source dates and whether this rule must block or query; add tests and UI evidence |
| OCR | Sarvam Parse was measured on 11 public, isolated IIIT Hindi word crops from the training-sample gallery: 7/11 exact words, CER 9/78 = 0.115. Local OCR was 0/11 exact. This is neither a held-out test nor a full claim-page benchmark; the provider is not enabled on the public demo | Evaluate a larger, representative and licensed page/form sample; report field accuracy and officer correction/abstention rate before relying on Hindi handwriting |
| Clause model | Sarvam Chat V2 adapter is unit-tested against the installed SDK interface; no API key is configured in the public demo and no live clause-reasoning response has been verified there | Configure the key in a private environment after provider/data approval, run a synthetic end-to-end claim, and inspect the returned explanation and allowlisted citations |
| Operations | Docker Compose and the app were exercised on the VM | Add monitored worker service, durable queue, tested backups/restore, alerting, incident response and deployment rollback before scale |

## Verified test evidence

- 71 unit/API/security tests passed locally.
- Six M7 synthetic rule regressions passed.
- All 20 supplied gold decisions matched in the final synthetic-data run; payable mean absolute error was ₹0.10. Discharge-date F1 was 0.95.
- The user ran the local Sarvam benchmark on 11 public IIIT handwritten Hindi word crops from the training-sample gallery. Exact word match was 7/11 and CER was 0.115 over 78 reference characters; local OCR exact match was 0/11. No claim-pack files were sent. These crops are not a held-out test set and do not measure full-page claim extraction.
- These results cover the supplied cases and a small training-gallery word-crop smoke check. They do not replace policy-owner sign-off, a representative held-out handwritten-page evaluation, external security assessment or pilot monitoring.

## Dependency scan

`pip-audit` on both runtime and development requirements reports one moderate Pillow advisory, CVE-2026-137940, against Pillow 13.0.0. The reviewed advisory describes a crash when applications run ImageMath integer divide/modulo on crafted mode-I image pixels; this repository does not call Pillow ImageMath. The advisory currently lists no patched Pillow release, so this remains visible to dependency scanners and must be rechecked when Pillow publishes a fix. This is not a zero-findings security scan.

## Release gate

Do not call the service production-ready until Starr has approved the policy interpretations and identity/security controls above, the missing day-care annexure is resolved, and the deployment has passed the insurer's security and operational acceptance checks. Keep `EVAL_HOOK_ENABLED=false` in a production deployment.

