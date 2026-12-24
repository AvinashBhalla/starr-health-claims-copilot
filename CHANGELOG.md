# Changelog

## 0.2.0 — M7 day-care and non-network rules (2026-12-24)

- Added admission-date rule selection: `rules-v2` starts on 1 Jan 2027 while earlier admissions continue to use `rules-v1`, including queued work processed after the cutoff.
- Added day-care classification from discharge-summary text or same-date admission and discharge. Eligible day-care claims skip room-rent caps and proportionate deductions while retaining waiting periods, non-payables, cataract sub-limits, and co-pay.
- Added the 15% non-network co-pay after other deductions, combined with age-based co-pay and capped at 30%.
- Persisted hospital network status from the evaluation hook and workbench. Officer updates recalculate the claim and create audit events.
- Added `claim_type` to ready evaluation results and visible workbench claim details.
- Added six M7 synthetic regression cases with before-and-after amount checks. All six pass; the full unit suite has 54 passing tests, including worker-to-rules and ready-result contract checks.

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
