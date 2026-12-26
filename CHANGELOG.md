# Changelog

## Unreleased — officer access and production gates

- Added a visible “Ask about this claim” chat to the review page, backed by the configured Sarvam Chat provider. It receives minimized structured claim facts, line calculations, and the cited clauses; it does not receive raw uploads or direct patient/policy identifiers, cannot change calculations, and keeps the chat transcript out of the audit database. Added bounded, claim-grounded API responses and citation allow-listing.
- Fixed review controls being replaced during four-second polling: active controls pause polling and open policy/audit panels stay open across refreshes. Reworked audit details into readable labels and values, allowed policy text to expand further, separated the M7 badge from the claim title, and title-cased claim-type/decision labels. Clarified the claim-reference placeholder.
- Added claim-chat provider, citation, data-minimization, and ready-claim regressions; the full suite now has 83 passing tests.
- Hardened attachment-only intake: the workbench claim reference remains optional and is extracted with a source page when present. Missing, conflicting, or unresolved policy identity now sets every payable line to ₹0. Officers can verify the policy from the review screen against SOAP, with a reason and audit event; document conflicts require explicit confirmation. The decision API allows only a query until policy coverage is verified.
- Added privacy-minimized OCR text fingerprints for bill pages, so high-similarity rescans or lightly changed copies can raise the existing duplicate review signal alongside exact file hashes. It does not change a decision by itself. Altered-copy positive and distinct-bill negative regressions pass.
- Simplified the workbench header, title-cased queue status pills, moved native select arrows inward, and clarified that the workbench generates its own tracking number while policy identity must be resolved before payment. Added an explicit day-care procedure-list verification notice because Annexure II was missing from the supplied policies.
- Added text signals for explicit clause 5.2 exclusions. A possible cosmetic-treatment, self-inflicted-injury, or outside-India treatment mention now sets the suggested payable to ₹0 and routes the case to officer query; it does not auto-reject on OCR text alone.
- Added `scripts/run_local_eval.py --all-claims` for full 60-claim pipeline coverage and `scripts/smoke_soap_sandbox.py` for a synthetic no-payment submit, reconciliation, and idempotency check.
- Increased the workbench’s base and form text sizes, raised table and queue readability, and changed intake wording to plain claim/policy/document labels. Fixed the public-sample benchmark so direct `python scripts/...` execution finds the app package from the project root.
- Added a local, cost-confirmed Hindi handwriting benchmark over 11 public IIIT training-gallery word crops (not a held-out test set). User-reported Sarvam result: 7/11 exact words and CER 0.115; local OCR was 0/11 exact. The script asks before sending samples, reads the key through a hidden prompt, and does not store it. This does not establish full claim-page accuracy. The complete local suite now has 65 passing tests.
- Added an optional India-hosted Sarvam Document AI OCR path for handwritten/mixed Hindi documents. It sends up to 20 pages per async parse job, reads page blocks back with source page numbers, and surfaces provider failures as warnings; local OCR remains the no-key fallback. The public demo currently uses local OCR; handwriting gains are not active there.
- Made officer intake attachment-first: claim ID and policy number are optional, an internal tracking ID is generated when needed, and policy/claim references extracted from documents retain source-page links. A missing policy number or a conflict with manually entered data is surfaced for officer review; the evaluation hook contract is unchanged.
- Added API and extraction regressions for attachment-only intake and source-linked policy/claim references; the full suite now has 61 passing tests.
- Added optional signed officer login with role checks for reviewers, approvers, auditors and administrators; PBKDF2 password hashes; CSRF checks; secure cookie settings; sign-out; and basic failed-login throttling.
- Kept the required evaluation hook available only when `EVAL_HOOK_ENABLED=true`, independently of officer sessions.
- Added `docs/production-readiness.md` to state the concrete rollout evidence still needed, including the missing day-care Annexure II procedure list and policy-owner review.
- Added four authentication/security regression tests; the full suite now has 59 passing tests.
- Added regressions for the unverified-policy zero-pay hold, officer verification/recalculation, mismatch confirmation, server-side decision gate, and near-duplicate bills; the current suite passes 79 tests.

## 0.3.0 — safer bill review and compact workbench (2026-12-25)

- Treat inline bill-total rows as totals, not charge lines, so OCR cannot count the same bill twice.
- Preserve the printed bill total separately from the itemized total. A material difference produces a `total_mismatch` signal and a query recommendation.
- Reworked the officer view into a single review page with a sticky decision panel, clear exception banner, source-linked item totals, and expandable policy/audit details.
- Added a regression proving that a mismatched printed total cannot become an automatic payment approval. The full suite now has 55 passing tests.
- Verified a live synthetic M7 day-care/non-network claim through upload, extraction, policy lookup, rule calculation, citations, and audit. The claim remains unsubmitted to the SOAP core.

## 0.2.0 — M7 day-care and non-network rules (2026-12-24)

- Added admission-date rule selection: `rules-v2` starts on 1 Jan 2027 while earlier admissions continue to use `rules-v1`, including queued work processed after the cutoff.
- Added day-care classification from discharge-summary text or same-date admission and discharge. Eligible day-care claims skip room-rent caps and proportionate deductions while retaining waiting periods, non-payables, cataract sub-limits, and co-pay.
- Added the 15% non-network co-pay after other deductions, combined with age-based co-pay and capped at 30%.
- Persisted hospital network status from the evaluation hook and workbench. Officer updates recalculate the claim and create audit events.
- Added `claim_type` to ready evaluation results and visible workbench claim details.
- Added six M7 synthetic regression cases with before-and-after amount checks. All six pass; the full unit suite has 54 passing tests at that release, including worker-to-rules and ready-result contract checks.

## 0.1.2 — SOAP session expiry handling

- Parse SOAP faults from HTTP 500 responses so an expired session triggers login and a retry instead of repeating the stale token.
- Treat absent or malformed policy ages and sum-insured values as unknown rather than raising an adapter error.
- Verified live sandbox policy lookup after a forced expired token, a synthetic decision submission, reconciliation, and an identical retry returning the same reference.
- Expanded the local unit and edge suite to 42 passing tests.

## 0.1.1 — reliability hardening

- Reject non-finite OCR, amount, age, and fraud-total values, and flag malformed date or bill-total inputs for officer review.
- Apply one room-rent cap across multiple room-rent lines and prorate related charges from the combined room-rent ratio.
- Make claim, job, and audit-event creation atomic. Clean up partial uploads and downloads when intake or size checks fail.
- Expanded coverage to 41 tests across policy boundaries, malformed inputs, upload rollback, download limits, SSRF checks, and private redirects.
- Re-ran all 20 gold claims with 100% decision accuracy, ₹0.10 payable MAE, and field F1 of 1.00 except discharge date at 0.95.
- Ran an all-60 OCR smoke check over 286 pages and 605 line items. All five required fields were present for each claim, with zero empty OCR pages and zero processing errors. This checks pipeline completion, not field accuracy outside the gold set.
- The M7 specification remains unavailable in the portal and supplied claims pack, so its claim type and co-pay rule remain unimplemented pending exact parameters.

## 0.1.0 — implementation started

- Added asynchronous claim jobs, multi-file uploads, OCR/page classification, structured field and line extraction, and source-page references.
- Added deterministic line-level adjudication and clause citations, fraud and quality signals, officer overrides, audit history, and a SOAP adapter with sessions, retries, request IDs, and reconciliation.
- Added the opt-in evaluation hook, local evaluation utility, container setup, and pilot/data-residency documentation.
- The scheduled 23 Dec claim-type and co-pay change is pending release of its exact specification. No rule has been inferred ahead of that release.
## Unreleased
- Added an opt-in Sarvam Chat V2 clause explainer through the Python SDK. It sends a minimized rule result and retrieved clause text, validates citations against known policy clauses, and cannot alter deterministic payable amounts or decisions. The public deployment stays disabled until its secret and data handling are approved.
- Added unit coverage for provider-off behavior, missing secrets, SDK request shape, privacy minimization, citation allowlisting, and private environment setup. The full local suite passes 71 tests.
- Added a hidden-input VM configuration script that updates only the Sarvam environment entries, keeps `.env` ignored with private file permissions, and can restart/check the claims service.
- Normalized model citation labels such as “Clause 5.1” back to the exact allowlisted policy clause ID and constrained Sarvam output with a strict JSON schema containing only supplied clause IDs.

