# Quality Guidelines

> Code quality standards for backend development.

---

## Overview

<!--
Document your project's quality standards here.

Questions to answer:
- What patterns are forbidden?
- What linting rules do you enforce?
- What are your testing requirements?
- What code review standards apply?
-->

(To be filled by the team)

---

## Forbidden Patterns

<!-- Patterns that should never be used and why -->

(To be filled by the team)

---

## Required Patterns

<!-- Patterns that must always be used -->

(To be filled by the team)

---

## Testing Requirements

<!-- What level of testing is expected -->

(To be filled by the team)

---

## Code Review Checklist

<!-- What reviewers should check -->

(To be filled by the team)

## OCR engine compatibility

- Preserve `engine_v2.pipeline.ocr` imports and top-left pixel OcrWord bounds when adding adapters.
- Own OCR uses CPU ONNX Runtime, pinned weights/dictionary hashes and no inference-time downloads.
- Synthetic CER and extracted field accuracy are separate: perspective can preserve text while breaking coordinate-based extraction.
- Keep real-document masking enabled by default; only explicitly synthetic evaluation may opt out.
- Model assets and generated evaluation images/results are ignored, never staged.

## Synthetic evidence tags across privacy boundaries

A plain SHA-256 hex digest can contain a valid birth-date-shaped 13-digit run.
OCR fields pass through `engine_v2.pipeline.privacy.mask_data`; redacting that run is intentional and must not be disabled for a test.
Use `hashlib.sha256(content).digest().hex(":")` for synthetic file-to-result tags carried in OCR fields. Keep real file-byte equality checks.
`demo/backend/tests/test_ocr_gate.py::test_reader_tag_survives_privacy_masking_with_fixed_digest_collision` fixes the collision input and verifies that an actual resident-number suffix is still masked.
The concurrent-owner and replacement tests must continue asserting that the final stored result matches the final original.
