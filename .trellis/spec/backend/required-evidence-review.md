# Required evidence and diagnostic warnings (2026-11-30)

The former fresh28 youth missing-interview-date PDF produced interview_date_found=false, .9 confidence and a review warning but stored PASS: the active requirement had no required fields. Preserve its original failed evaluation; it is now regression data.

Youth interview evidence requires observed name, company and a full valid interview day. Missing, invalid, unreadable or competing interview dates request NEEDS_REVIEW, never invented dates or automatic administrative FAIL. Repeated equal dates are consistent. Issue/confirmation/birth dates cannot fill interview day. Exam mandatory-date absence retains its existing policy; ambiguous dates are unconfirmed and request review. Warning prose is diagnostic; do not turn every warning/failed optional check into review.

The shared job adapter propagates confidence of any emitted identity evidence and its source words (including an unlocated RRN fallback), even when outside its mandatory-field tuple. Preserve raw fields for original inspection; uncertain values cannot establish downstream facts/confirmed identity failures. Bounded top-right page folios are evidence; arbitrary body fractions are not.

Unsupported actual evidence remains original review: youth photo copy, savings farm/fishery certificate and labor contract. These are app-specific reader coverage sets, not a merged program policy or a new rejection rule.

Engine required_evidence_review carries a review request separately from OCR confidence. Upload and database reuse must both apply required evidence/coverage predicates, including historical cached PASS without rewriting snapshots. Never erase independent certain FAIL by lowering its confidence. Existing receipt manual route, resident hold, file quality, FixtureOcr isolation, common parity, access/CAS/file recovery are unchanged. Tests: test_interview_required_evidence, test_interview_api_consistency (youth); test_job_evidence_trust and test_manual_evidence_review (both); required CI lists include them.

## Independent selected-date certainty

Global OCR trust must remain low when identity/event evidence is unverified. It must not erase an independently confirmed issue-day failure. Fresh job adapters record `판정날짜신뢰도` as label -> `{value: observed full ISO day, confidence: minimum of field and bounded source-word certainty}`. `decision_date_confidence` accepts it only for the selected semantic date basis and exactly matching current value; malformed/nonfinite/boolean/out-of-range data and hidden/unshown-text provenance cannot upgrade trust. Legacy absence of metadata retains scalar behavior. Date absence remains governed by existing policy and never invents an optional-date requirement.

`engine.Document.date_confidence` qualifies only min/max/declared-date checks; `ocr_confidence` and downstream fact gates retain original uncertainty. Upload findings, declared mismatch detail and persisted-document engine conversion use the same selected-date certainty. Keep compound low-birth/event + reliable early/late/mismatching issue regressions, hidden/value-rebound negatives, real upload/SQLite/submit blocking and default legacy thresholds.

A low global score no longer permits skipping the shared visible-text check when date-specific evidence exists. Hidden/unshown or unchecked text must invalidate selected-date trust too. Preserve the old low-score skip only without date evidence; verify visible-old-date FAIL vs hidden-old-date REVIEW and bounded-check failure controls.
