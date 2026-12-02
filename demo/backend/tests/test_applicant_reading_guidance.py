"""Public correction/reading guidance must agree across upload and submission views."""
from copy import deepcopy

import pytest
from sqlmodel import select

from demo.backend import models
from demo.backend.api.common import document_dict
from demo.backend.tests.security_support import claim_synthetic_application
from demo.backend.tests.test_eligibility_blockers import ready
from demo.backend.tests.test_income_review import make_application
from demo.backend.tests.test_portal_uploads import client


def finding(code, severity="NEEDS_REVIEW"):
    return {"code": code, "severity": severity, "message": "PRIVATE 999999 score",
            "detail": "/private/storage/internal.pdf", "how_to_fix": "PRIVATE threshold"}


@pytest.mark.parametrize("code,public_code", [
    ("RESIDENT_APPLICANT_UNREADABLE", "IDENTITY_CHECK_REQUIRED"),
    ("IDENTITY_UNCERTAIN", "IDENTITY_CHECK_REQUIRED"),
    ("NHIS_SUBSCRIBER_IDENTITY_REVIEW", "DOCUMENT_CHECK_REQUIRED"),
    ("REQUIRED_FIELD_UNREADABLE", "FIELDS_CHECK_REQUIRED"),
    ("DECLARED_DATE_UNCERTAIN", "DATE_CHECK_REQUIRED"),
    ("LOW_OCR_CONFIDENCE", "DOCUMENT_CHECK_REQUIRED"),
    ("PDF_TEXT_UNVERIFIED", "DOCUMENT_CHECK_REQUIRED"),
    ("RESIDENT_ABSTRACT_MANUAL_REVIEW", "DOCUMENT_CHECK_REQUIRED"),
    ("UNKNOWN_DOCUMENT_TYPE", "DOCUMENT_CHECK_REQUIRED"),
    ("WRONG_DOCUMENT_TYPE", "DOCUMENT_CHECK_REQUIRED"),
    ("MISSING_BILLING_MONTHS", "DOCUMENT_CHECK_REQUIRED"),
])
def test_uncertain_reading_has_safe_individual_nonblocking_notice(code, public_code):
    source = [finding(code), finding("OVER_LIMIT", "FAIL")]
    original = deepcopy(source)
    doc = models.Document(application_id=1, slot_key="work_proof", file_path="FAKE.pdf",
                          file_format="pdf", stage1_status="NEEDS_REVIEW", findings_json=source)
    shown = document_dict(doc)
    assert shown["status"] == "REVIEW_REQUIRED"
    assert shown["findings"] == []
    assert len(shown["review_notices"]) == 1
    notice = shown["review_notices"][0]
    assert notice["code"] == public_code
    assert set(notice) == {"code", "message", "how_to_fix"}
    assert "담당자" in notice["message"]
    assert "제출" in notice["how_to_fix"]
    assert not any(value in str(shown) for value in ["PRIVATE", "999999", "threshold", "/private/storage"])
    assert doc.findings_json == original and doc.stage1_status == "NEEDS_REVIEW"


def test_review_notices_deduplicate_and_specific_guidance_replaces_generic():
    doc = models.Document(application_id=1, slot_key="resident_abstract", file_path="FAKE.pdf",
                          file_format="pdf", findings_json=[finding("RESIDENT_APPLICANT_UNREADABLE"),
                            finding("IDENTITY_UNCERTAIN"), finding("LOW_OCR_CONFIDENCE"),
                            finding("RESIDENT_ABSTRACT_MANUAL_REVIEW")])
    shown = document_dict(doc)
    assert [n["code"] for n in shown["review_notices"]] == ["IDENTITY_CHECK_REQUIRED"]
    doc.findings_json = [finding("OVER_LIMIT", "FAIL"), finding("UNKNOWN_CODE")]
    assert document_dict(doc)["review_notices"] == []
    assert document_dict(doc)["status"] == "UPLOADED"


def test_declared_date_failure_is_actionable_and_blocks_current_direct_submit(client):
    app = ready(make_application(premium=1))
    claim_synthetic_application(client, app.id)
    assert client.get(f"/api/applications/{app.id}/final-check").json()["can_submit"]
    with models.get_session() as session:
        doc = session.exec(select(models.Document).where(models.Document.application_id == app.id,
                            models.Document.slot_key == "nhis_qualification")).one()
        doc.stage1_status = "FAIL"
        doc.findings_json = [{**finding("DECLARED_DATE_MISMATCH", "FAIL"),
                              "message": "입력한 발급일을 확인해 주세요.", "how_to_fix": "서류 발급일과 입력일을 맞춰 다시 올려 주세요."},
                             finding("LOW_OCR_CONFIDENCE")]
        session.add(doc)
        session.commit()
        document_id = doc.id
        original = deepcopy(doc.findings_json)
    listing = client.get(f"/api/applications/{app.id}/documents").json()
    prepared = client.get(f"/api/applications/{app.id}/final-check").json()
    public = next(d for d in listing if d["document_id"] == document_id)
    final_doc = next(d for d in prepared["documents"] if d["document_id"] == document_id)
    assert public == final_doc
    assert public["status"] == "REUPLOAD_REQUIRED"
    assert public["review_notices"] == []
    assert [f["code"] for f in public["findings"]] == ["DECLARED_DATE_MISMATCH"]
    assert "detail" not in public["findings"][0]
    assert not prepared["can_submit"]
    assert any(b["target"] == "nhis_qualification" for b in prepared["blockers"])
    assert client.post(f"/api/applications/{app.id}/submit").status_code == 400
    with models.get_session() as session:
        assert session.get(models.Document, document_id).findings_json == original
        assert session.get(models.Document, document_id).stage1_status == "FAIL"
        assert session.get(models.Application, app.id).status == models.STATUS_DRAFT


def test_confirmed_missing_field_requires_repair_but_uncertain_reading_does_not():
    source = {"code": "MISSING_REQUIRED_FIELD", "severity": "FAIL",
              "message": "필수 항목이 빠졌습니다.", "how_to_fix": "모든 항목이 있는 원본을 올려 주세요.",
              "detail": "PRIVATE source evidence"}
    doc = models.Document(application_id=1, slot_key="work_proof", file_path="FAKE.pdf",
                          file_format="pdf", stage1_status="FAIL", findings_json=[source])
    shown = document_dict(doc)
    assert shown["status"] == "REUPLOAD_REQUIRED"
    assert shown["findings"] == [{key: source[key] for key in ("code", "severity", "message", "how_to_fix")}]
    assert "detail" not in str(shown)
    assert doc.stage1_status == "FAIL" and doc.findings_json == [source]


def test_subscriber_review_does_not_tell_a_legitimate_dependent_to_replace_the_insured_document():
    # An insured subscriber can legitimately differ from the dependent applicant.
    # A reading-review source must not assert that the applicant needs a self-name
    # replacement document. No household relationship or name is exposed either.
    source = [finding("NHIS_SUBSCRIBER_IDENTITY_REVIEW")]
    doc = models.Document(application_id=1, slot_key="nhis_qualification", file_path="FAKE.pdf",
                          file_format="pdf", stage1_status="NEEDS_REVIEW", findings_json=source,
                          ocr_json={"fields": {"가입자성명": "합성가입자", "피부양자": "합성신청자"}})
    shown = document_dict(doc)
    assert shown["status"] == "REVIEW_REQUIRED" and shown["findings"] == []
    assert shown["review_notices"][0]["code"] == "DOCUMENT_CHECK_REQUIRED"
    assert "본인 서류" not in str(shown["review_notices"])
    assert "다른 사람" not in str(shown["review_notices"])
    assert "합성가입자" not in str(shown) and "합성신청자" not in str(shown)
    assert "이대로 제출" in shown["review_notices"][0]["how_to_fix"]
    assert doc.stage1_status == "NEEDS_REVIEW" and doc.findings_json == source


@pytest.mark.parametrize("code", ["RESIDENT_APPLICANT_UNREADABLE", "REQUIRED_FIELD_UNREADABLE",
                                  "WRONG_DOCUMENT_TYPE"])
def test_individual_review_notice_does_not_block_otherwise_ready_application(client, code):
    app = ready(make_application(premium=1))
    claim_synthetic_application(client, app.id)
    with models.get_session() as session:
        doc = session.exec(select(models.Document).where(models.Document.application_id == app.id,
                            models.Document.slot_key == "resident_abstract")).one()
        doc.stage1_status = "NEEDS_REVIEW"
        doc.findings_json = [finding(code)]
        session.add(doc)
        session.commit()
    prepared = client.get(f"/api/applications/{app.id}/final-check").json()
    doc = next(d for d in prepared["documents"] if d["slot_key"] == "resident_abstract")
    assert doc["status"] == "REVIEW_REQUIRED" and doc["review_notices"]
    assert prepared["can_submit"] and prepared["blockers"] == []
    assert client.post(f"/api/applications/{app.id}/submit").status_code == 200
