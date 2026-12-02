"""Accepted alternatives must survive final review without changing observed types."""
from datetime import date
from copy import deepcopy

import pytest

from demo.backend import engine_adapter as adapter
from demo.backend.rules.doc_types import DocType
from demo.backend.rules.programs import JOB_PACKAGE, get_program
from demo.backend.rules.required_docs import DocRequirement
from engine.models import Document


@pytest.fixture(autouse=True)
def runtime_policy(monkeypatch):
    # Match the real server lifespan, without leaking its overrides to other tests.
    for name in ("DOCUMENT_ISSUE_CUTOFF", "REQUIRED_DOCUMENTS",
                 "DOCUMENT_TYPE_CONFUSION_GROUPS", "INCOME_DECILE_LIMIT"):
        monkeypatch.setattr(adapter.engine_config, name,
                            deepcopy(getattr(adapter.engine_config, name)))
    adapter.apply_runtime_overrides()


def requirement(slot="certificate_1_exam"):
    return DocRequirement(
        slot, DocType.EXAM_CONFIRMATION, "응시확인서 또는 성적표",
        accepted_doc_types=[DocType.EXAM_CONFIRMATION, DocType.EXAM_TRANSCRIPT],
        required_fields=["응시일"], min_issue_date=date(2026, 1, 1),
    )


def document(kind=DocType.EXAM_TRANSCRIPT, slot="certificate_1_exam", confidence=.95,
             issued=date(2026, 9, 18), review=False):
    return Document(
        doc_type=str(kind), file_format="pdf", ocr_confidence=confidence,
        image_quality_score=1, has_signature=None, issue_date=issued, slot_key=slot,
        required_evidence_review=review,
    )


def run(docs, requirements):
    person = adapter.to_engine_applicant(
        application_no="SYNTHETIC-ACCEPTED-TYPES", name="가상검증",
        birth_date=date(1998, 4, 17), residence_region="전주시",
        program=get_program(JOB_PACKAGE), income_percent=None,
    )
    return adapter.run_pipeline(person, docs, requirements).stage1


@pytest.mark.parametrize("kind", [DocType.EXAM_CONFIRMATION, DocType.EXAM_TRANSCRIPT])
def test_accepted_type_survives_final_stage_without_rewriting_document(kind):
    doc = document(kind)
    result = run([doc], [requirement()])
    assert result.status.value == "PASS"
    assert doc.doc_type == str(kind)


@pytest.mark.parametrize("confidence,review", [(.4, False), (.95, True)])
def test_accepted_transcript_preserves_uncertain_review(confidence, review):
    result = run([document(confidence=confidence, review=review)], [requirement()])
    assert result.status.value == "NEEDS_REVIEW"
    assert "WRONG_DOCUMENT_TYPE" not in {f.code.value for f in result.findings}


def test_accepted_transcript_does_not_erase_independent_issue_date_fail():
    result = run([document(issued=date(2025, 12, 31))], [requirement()])
    assert result.status.value == "FAIL"
    assert "DOCUMENT_ISSUED_TOO_EARLY" in {f.code.value for f in result.findings}


def test_accepted_type_in_another_slot_cannot_fill_missing_first_slot():
    result = run([document(slot="certificate_2_exam")],
                 [requirement(), requirement("certificate_2_exam")])
    assert result.status.value == "FAIL"
    assert "MISSING_REQUIRED_DOC" in {f.code.value for f in result.findings}


def test_nonaccepted_type_remains_wrong_document():
    result = run([document(DocType.INTERVIEW_CONFIRMATION)], [requirement()])
    assert result.status.value == "FAIL"
    assert {"WRONG_DOCUMENT_TYPE", "MISSING_REQUIRED_DOC"} & {
        f.code.value for f in result.findings
    }
