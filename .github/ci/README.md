# Synthetic Review safety CI

## Current required list (read this first)

The backend lane runs `.github/ci/backend.py`: the `shared` list (both repositories) plus a repository-specific list
(officer: access control and applicant submission policy; youth: generic programs, auto-upload policy, OCR-gate bypass and
receipt manual review) plus the CAS/integrity modules when present. It covers the safety guards documented in
`.trellis/spec/backend/` (common OCR parity, OCR gate and isolation, workload limits, upload journal and write order, file
owner re-check, scanned-초본 guard, mixed-PDF boundary, text-layer completeness and visibility, FixtureOcr isolation).
`engine_v2/tests` is not run in CI; run the full suite locally (see the README). Add the regression test of any new safety
guard to the `shared` list. The env vars `JBAI_ENABLED`, `JBAI_LLM_PROVIDER`, `OFFICER_SUMMARY_PROVIDER` and
`ENGINE_V2_OWN_ENABLED` set by the workflow are not read by the code; the real switches are `JBAI_ALLOW_REAL_DOCS`
(external OCR) and `PROGRAM_LLM_ENABLED` (LLM summary, default off). Local equivalent of the backend lane:
`CI_SYNTHETIC_ROOT=$(mktemp -d) PYTHONPATH=.github/ci/safety:. ENGINE_V2_OCR=off python .github/ci/backend.py`.

The sections below record the CAS rollout (11-23) that introduced this workflow.

No deployment, environment binding, production DB, secrets or real documents. External OCR/LLM is disabled. Python tests block network and SQLite outside the synthetic root. Official Actions use full SHA pins, contents read permission, persist-credentials false and disabled npm lifecycle scripts. Transitive Python dependency hash locking and mature dependency scans remain future work.

Six jobs retain three source lanes with backend and frontend checks:

- `event`: the exact event merge ref (`github.sha`) or push SHA.
- `pr-head`: the exact event PR HEAD. For the designated CI-only PR, resolve the current `feat/phase6d-review-cas` remote HEAD to an immutable SHA before checkout instead.
- `latest-main`: latest fetched main plus that same immutable subject HEAD, resolved with `git merge-tree --write-tree`. No synthetic merge commit is created. A merge conflict fails the job.

`SOURCE_PROVENANCE` and the step summary distinguish event PR HEAD/base/merge, subject HEAD/branch, latest main, tested commit/tree, integration parents, check owner SHA and Actions run/attempt. CI-only PR results remain attached to the CI PR. They do not replace the CAS PR's own checks. The CAS PR must contain this workflow and receive its own pull_request event. No workflow_dispatch or pull_request_target is used.

CAS PR lanes and CI PR candidate lanes fail closed if required CAS or bulk 422 regression tests are absent. A CAS implementation detected in any source also requires its bulk correction. Tests preserve 428 missing preconditions, 422 strict types/ranges, 409 stale valid tokens, positive-token success, full DB invariance, migration, writer compatibility, authorization, P0 and Privacy.

The workflow runs on pull requests targeting main or the CAS feature branch and pushes to main. There are no path filters or deployment steps. No branch protection or required checks are changed. Zero teammate approvals is not a self-imposed gate; actual GitHub review requirements apply.

This minimum CI does not replace full synthetic browser E2E, own OCR evaluation or device/screenreader checks. Final integration requires the requested source, CI and independent validation gates. Production DB migration and deployment are prohibited in this stabilization task. External deployment investigation is outside its scope and is not a merge gate.

CAS subjects must include mixed-writer SQLite guard and integrity-closure regressions. The backend lane fails closed if either required module is missing; integrity tests cover cross-application review preservation and DELETE/REPLACE ABA. Production migration and deployment are outside this workflow.
