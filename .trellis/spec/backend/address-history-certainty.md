# Address history evidence certainty

Apply when changing PDF fallback fields or resident history findings. This is a technical evidence contract, not an agency policy decision.

- `has_address_history(text) -> bool | None`: True retains the existing hint heuristic; False requires the history label's explicit negative value; None means unobserved. No other region's absence word establishes history omission.
- `_fields` serializes unknown as `주소변동내역=불확실`, `주소이력상태=불확실`, `주소이력불확실사유=HISTORY_NOT_OBSERVED`. Positive hints do not prove completeness.
- A trusted explicit absence retains the existing history FAIL. If OCR trust or the history region is uncertain, downgrade only the history absence finding. Preserve independent identity/date/type/page/quality FAILs and whole-document confidence.
- LocalOcr structure extraction and D10 no-auto-PASS hold stay unchanged. Missing hints never authorize PASS.
- Old raw `미포함` lacks origin provenance. No blanket backfill or stored-FAIL relaxation. Agency decides historical re-review and preservation before replacement uploads.
- Common OCR changes must be synchronized in both apps with updated manifests and SOURCES hash. Business requirements remain separate.
- Regression: `test_address_history_certainty.py`, savings `test_uncertain_absence.py`, D10, real ONNX, API/SQLite/officer/browser consistency. Add boundary tests to mandatory backend CI.

## Standalone regression fixtures

The frozen n08 synthetic PDF is copied byte-for-byte into
`demo/backend/tests/fixtures/` and its SHA-256 is asserted before reading.
Regression tests must not reach above the app root to a monorepo-only handoff
directory. Select this app's program explicitly; folder names may be changed and
`26-2-youth` is not a path component named `youth`. Missing test assets must fail
as fixture errors rather than look like document-policy failures.
