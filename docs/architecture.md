# Architecture, pilot, and operating model

## System boundaries

| Component | Responsibility | Trust boundary |
|---|---|---|
| Upload/API | Accept multi-file claim input and return job state | Private application network, with request size and file type limits |
| Durable job state | Persist claim/job status, documents, and audit events | Local encrypted disk in an India facility or approved India cloud region |
| Ingestion worker | OCR each page, classify bill/discharge/prescription/ID/other, extract fields and line items with page provenance | OCR is a suggestion. Officer can inspect original page |
| Fraud/quality checks | Detect repeated file hashes across claims, inconsistent dates/names/ages, and bill-total variance | Signals route to review. A signal is not a fraud finding |
| Rules engine | Apply non-payables, room caps and proportional deductions, waiting periods, cataract sub-limits, co-pay, and sum-insured cap | Versioned deterministic arithmetic; M7 version is selected by admission date, with line-level reasons and citations |
| Clause explainer | Interpret relevant supplied wording in plain language | Optional India-hosted model endpoint. It cannot set or change amounts |
| Officer workbench | Review evidence, approve/override/query, record a reason, inspect turnaround | Human decision is required before any core submission |
| SOAP adapter | Login, retrieve policy, submit with request ID, retry transient errors, reconcile status | Only calls the client-approved core URL over TLS |

## Data residency and security approach

- Run OCR, extraction, database, audit log, and the optional LLM endpoint inside the client's India-controlled environment. The Docker install is designed for an on-prem host. For managed infrastructure, use an India region and confirm storage, backups, telemetry, and model endpoint locations with procurement/security.
- No claim document or extracted health data is sent to an external LLM by default. If clause interpretation is enabled, the endpoint must be an approved India-hosted OpenAI-compatible service. Only policy text and a minimized deterministic result are sent to the explainer.
- Keep SOAP credentials, model keys, and operator secrets in a secret manager or untracked environment file. Do not put credentials or claim files in Git.
- Store source files and SQLite on encrypted volumes, restrict host and officer access, and set retention/deletion periods with the insurer's legal and records teams. Back up using India-resident encrypted storage.
- The app has optional local sessions and reviewer/approver/auditor/admin roles, but it does not integrate with Starr SSO/MFA or provide tenant isolation. Place it behind the insurer's authenticated gateway and obtain security approval before real-claim use.
- URL ingestion validates public DNS targets and redirects to reduce server-side request forgery risk. Add a deployment egress allowlist for approved storage hosts.

## Five-officer pilot

### Scope and weeks

1. **Week 0, shadow setup.** Select five experienced officers across the three plans. Import the 60 synthetic claims and policies, connect the sandbox, agree on representative quality categories, and baseline current handling time. No live claimant decisions are submitted.
2. **Week 1, shadow review.** Process a stratified sample across plan, document type, handwritten content, duplicate pages, and planted inconsistencies. Officers independently record corrections and reasons. Compare model suggestions with the supplied gold set.
3. **Week 2, supervised assisted review.** Route every claim through an officer. Enable officer-confirmed SOAP submission only after an officer has compared the amount and sources. Review daily error and disagreement buckets.
4. **Week 3, controlled expansion decision.** Expand only if agreed quality gates hold. Keep manual fallback available and retain a sample-based second review for high-risk signals.

### Success metrics and proposed gates

- Median claim turnaround below 1 business day in the pilot and at least 50% below the measured four-day baseline.
- At least 95% decision agreement on the 20-claim gold set, with no silent mismatch on payable calculations. Report amount error separately and investigate every material outlier.
- At least 95% field F1 for names/dates/diagnoses on clean scans, plus a separate handwritten/Hindi slice. For handwriting, use officer correction rate and abstention rate rather than hide poor OCR behind aggregate accuracy.
- 100% officer-confirmed submissions, stable request IDs, and successful SOAP reconciliation for submitted pilot decisions.
- Zero unreviewed high-risk fraud signals. Track precision and false positives by signal using a labelled review set.
- Record end-to-end and stage latency, retries, per-claim infrastructure cost, and model spend. The pilot starts with no external LLM spend.

These are proposed pilot gates and should be ratified with the claims and compliance leads before live data is used.

## Risks and mitigations

| Risk | Mitigation |
|---|---|
| OCR mistakes a digit, date, or patient identity | Show page provenance, surface uncertainty and mismatches, require officer review, and measure field-level errors per document type |
| Unclear wording is converted into a confident but incorrect amount | Keep calculations in versioned rules, cite exact clauses, test each rule, and route unmatched cases to `query` |
| Room-rent or sub-limit order differs from policy intent | Apply proportional deductions before cataract cap and co-pay, with a test fixture for each order; policy owner signs off the rules |
| Duplicate or altered documents create false fraud alerts | Call them quality signals, preserve evidence, tune thresholds against labelled cases, and make the officer decide |
| SOAP session expiry, transient load, or repeated request | Re-login on session expiry, retry transient errors with bounded backoff, send stable request ID, and reconcile the core status |
| Mid-week scope changes destabilize the baseline | Isolate new product/rule in a versioned rule module, add changelog and fixtures, rerun old and new evaluations, and gate rollout |
| Sensitive data reaches an unapproved service | Default to local OCR and deterministic clauses, require explicit India endpoint configuration, use egress controls, and audit integrations |
| Single process or local disk fails | Pilot on a monitored host with encrypted backups. Before production, move jobs to a durable queue, use redundant workers and tested restore procedures |

## What remains outside the LLM

The LLM does not calculate rupee amounts, decide fraud, override a policy exclusion, approve a claim, submit to SOAP, or resolve identity conflicts. Arithmetic and policy rules are deterministic and testable. Fraud output is a review signal. The officer owns the final action. The optional model only interprets provided policy clauses and its citations are checked against the clause set supplied to it.

## Change request handling

M7 is implemented in `rules-v2`, effective for admissions on or after 1 Jan 2027. Day-care is inferred from discharge-summary wording or a same-date admission and discharge. It skips room-rent capping and proportional deductions while retaining waiting periods, non-payables, cataract limits, and co-pay. Non-network treatment adds 15% after other deductions, combined with age-based co-pay and capped at 30%.

The test hook maps its `network` boolean to hospital network status. Workbench uploads may start with unknown status; the officer can set it and trigger a recalculation, which is audited. Claims with an unknown admission date or effective-date network status route to officer review. `rules-v1` remains selected for pre-2027 admissions regardless of queue or processing time. Six synthetic regression cases compare before-and-after amounts, and the full unit suite is rerun before publication.

