"""Current synthetic replacement for P16's skipped issue-date adapter checks.

The historical manual runner requires institution-template anchors and remains
untouched. These authored receipt/interview PDFs prove that event dates cannot
be reused as an unobserved issue date; no institution PDF bytes are needed.
"""
from dataclasses import replace
from datetime import date
import random

import pytest

from engine_v2.tests.synthetic_form_templates import interview_template
from engine_v2.tools import make_job_docs
from demo.backend.ocr.localocr import LocalOcr
from demo.backend.rules.doc_check import check_document
from demo.backend.rules.doc_types import DocType
from demo.backend.rules.identity import Identity
from demo.backend.rules.programs import JOB_PACKAGE, PROGRAMS
from demo.backend.rules.required_docs import ApplicantDocInput, build_checklist, find_slot
from demo.backend.rules.subsidy import Selection, SubsidyType


@pytest.mark.parametrize("layout, doc_type, slot_key, event_key", [
    ("receipt_card", DocType.PAYMENT_RECEIPT, "suit_1_receipt", "결제일"),
    ("interview_official", DocType.INTERVIEW_CONFIRMATION, "interview_1_confirmation", "면접일"),
])
def test_event_date_does_not_establish_an_unobserved_issue_date(
    tmp_path, monkeypatch, layout, doc_type, slot_key, event_key,
):
    monkeypatch.setenv("ENGINE_V2_OCR", "off")
    template = interview_template(tmp_path / "authored-template.pdf", make_job_docs)
    monkeypatch.setattr(make_job_docs, "INTERVIEW_TEMPLATE", template)
    pdf, gold, _, _ = getattr(make_job_docs, layout)(random.Random(1))
    path = tmp_path / "authored-document.pdf"
    pdf.save(path)
    pdf.close()
    ocr = LocalOcr().read(str(path), doc_type)
    assert ocr.detected_doc_type == doc_type
    assert ocr.engine == "pdftext" and ocr.confidence >= .85
    assert ocr.fields.get(event_key)
    assert "발급일" not in ocr.fields
    # The legacy issue_date alias carries an event/confirmation date. It is
    # preserved for compatibility and must not satisfy an explicit issue rule.
    checklist = build_checklist(PROGRAMS[JOB_PACKAGE], ApplicantDocInput(subsidy_selections=[
        Selection(SubsidyType.INTERVIEW, 1), Selection(SubsidyType.SUIT, 1, receipts=[45000]),
    ]))
    slot = find_slot(checklist, slot_key)
    owner = Identity(gold.get("name", "김가상"), date.fromisoformat(gold.get("birth_date", "1999-01-01")))
    result = check_document(slot, ocr, None, "pdf", owner)
    assert result.status == "NEEDS_REVIEW"
    assert [finding.code for finding in result.findings] == ["REQUIRED_FIELD_UNREADABLE"]
    # A separately observed issue field is different evidence. Existing normal
    # behavior remains available without inventing an issue date in the reader.
    import json
    evidence = json.loads(ocr.fields.get("판정날짜신뢰도", "{}"))
    evidence["발급일"] = {"value": "2026-04-30", "confidence": .95}
    observed = replace(ocr, fields={**ocr.fields, "발급일": "2026-04-30",
                                  "판정날짜신뢰도": json.dumps(evidence)})
    assert check_document(slot, observed, None, "pdf", owner).status == "PASS"


# Preserve this module's original parser/policy predicate independently of D10-b.
# The production-default hold is exercised in test_nonresident_text_pdf.
from demo.backend.tests.text_pdf_hold import text_pdf_hold_off  # noqa: F401,E402
import pytest as _d10b_pytest
pytestmark = [*(globals().get("pytestmark", []) if isinstance(globals().get("pytestmark", []), list)
               else [globals()["pytestmark"]]), _d10b_pytest.mark.usefixtures("text_pdf_hold_off")]
