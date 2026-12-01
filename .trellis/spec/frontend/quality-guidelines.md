# Quality Guidelines

> Code quality standards for frontend development.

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

## Uncertain extracted values (2026-11-30)

On the document review panel, `ocrFieldCaution` maps stored TEXT_NOT_SHOWN/TEXT_SHOWN_UNCHECKED reasons to plain Korean source-review guidance, even for historical rows with high confidence. Low/nonfinite numeric confidence also marks uncertainty. Show the guidance before the extracted fields and mark every displayed value as 미확인 보조값; retain values, original-location navigation and stored verdicts. A clean high-confidence read has no such warning. This is presentation only: never recompute policy or write a verdict. The shared helper and CSS are identical in the two active backends' frontends.

Use `handoff/verification/field_visibility.e2e.mjs` from the monorepo root with isolated synthetic actors: real login/API/PDF.js canvas, byte-identical original, both mobile and desktop, hidden and ordinary text controls. Native Node tests cover reason boundaries; browser checks cover the actual rendered panels.
