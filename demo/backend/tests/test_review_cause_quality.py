"""Review causes describe missing evidence, independently of global confidence."""
from copy import deepcopy
from datetime import date

import pytest

from demo.backend.ocr.base import OcrResult
from demo.backend.review_reasons import annotate_findings
from demo.backend.rules.doc_check import check_document
from demo.backend.rules.doc_types import DocType
from demo.backend.rules.required_docs import DocRequirement


def requirement(**changes):
    values = dict(slot_key="nhis_qualification", label="건강보험 자격확인서",
                  doc_type=DocType.NHIS_QUALIFICATION, min_issue_date=date(2026, 1, 1))
    values.update(changes)
    return DocRequirement(**values)


@pytest.mark.parametrize("tier,engine", [("pdftext", "pdftext"), ("localocr", "own")])
@pytest.mark.parametrize("confidence", [.0, .4, .8, .95])
def test_missing_required_date_is_specific_even_when_global_confidence_is_low(tier, engine, confidence):
    ocr = OcrResult(detected_doc_type=DocType.NHIS_QUALIFICATION,
                    confidence=confidence, image_quality=1., tier=tier, engine=engine)
    before = deepcopy(ocr)
    result = check_document(requirement(), ocr, date(2026, 9, 18), "pdf")
    specific = [f for f in result.findings if f.code == "REQUIRED_FIELD_UNREADABLE"]
    assert any("발급일" in f.message for f in specific)
    assert all(f.severity == "NEEDS_REVIEW" for f in specific)
    assert result.status == "NEEDS_REVIEW"
    assert not {"DECLARED_DATE_MISMATCH", "DECLARED_DATE_UNCERTAIN"} & set(result.codes)
    assert ocr == before  # No date invention, confidence mutation, or field backfill.


def test_date_free_policy_does_not_create_date_review():
    ocr = OcrResult(detected_doc_type=DocType.NHIS_QUALIFICATION, confidence=.8, tier="pdftext")
    result = check_document(requirement(date_basis="none", min_issue_date=None,
                                     check_declared_date=False), ocr, None, "pdf")
    assert not any(f.code == "REQUIRED_FIELD_UNREADABLE" and "날짜" in f.message for f in result.findings)


def test_unopenable_file_keeps_confirmed_failure():
    ocr = OcrResult(is_encrypted=True, confidence=0., tier="pdftext")
    result = check_document(requirement(), ocr, date(2026, 9, 18), "pdf")
    assert result.status == "FAIL" and result.codes == ["UNREADABLE_FILE"]


@pytest.mark.parametrize("code,category", [
    ("UNKNOWN_DOCUMENT_TYPE", "doc_type"),
    ("RESIDENT_APPLICANT_UNREADABLE", "identity"),
    ("NHIS_SUBSCRIBER_IDENTITY_REVIEW", "identity"),
    ("IDENTITY_UNCERTAIN", "identity"),
    ("REQUIRED_FIELD_UNREADABLE", "missing"),
    ("LOW_OCR_CONFIDENCE", "ocr"),
    ("ADDRESS_HISTORY_INCOMPLETE", "completeness"),
    ("PDF_TEXT_UNVERIFIED", "source"),
    ("RESIDENT_ABSTRACT_MANUAL_REVIEW", "manual"),
])
def test_review_categories_separate_identity_date_source_and_policy(code, category):
    original = {"code": code, "message": "합성 원본 확인", "severity": "NEEDS_REVIEW", "detail": "합성 감사 근거"}
    [view] = annotate_findings([original], {})
    assert view["category"] == category
    assert view["code"] == code and view["severity"] == "NEEDS_REVIEW"
    assert view["detail"] == original["detail"]
    assert original["message"] == "합성 원본 확인"
    if category == "missing":
        assert view["category_label"] == "필수 정보 확인 필요"


@pytest.mark.parametrize("title,expected", [
    ("가족관계증명서", "가족관계증명서"),
    ("가 족 관 계 증 명 서 (상세)", "가족관계증명서"),
    ("근로소득 원천징수영수증", "원천징수영수증"),
    ("사업소득 원천징수영수증", "원천징수영수증"),
])
def test_recognized_nonaccepted_titles_are_not_unknown_or_payment_receipts(title, expected):
    from demo.backend.ocr.pdftext import read_page_text
    ocr = read_page_text(title + "\n발급일자: 2026-09-18", None, 0)
    assert ocr.detected_doc_type is not None
    assert str(ocr.detected_doc_type) == expected
    assert ocr.detected_doc_type != DocType.PAYMENT_RECEIPT
    result = check_document(requirement(), ocr, date(2026, 9, 18), "pdf")
    assert result.status == "FAIL" and result.codes == ["WRONG_DOCUMENT_TYPE"]
    assert expected in result.findings[0].message


@pytest.mark.parametrize("title", ["결제영수증", "카드 매출전표", "신용승인", "이체확인증"])
def test_real_payment_receipt_keywords_keep_their_existing_type(title):
    from demo.backend.ocr.pdftext import classify
    assert classify(title) == DocType.PAYMENT_RECEIPT


@pytest.mark.parametrize("doc_type", ["건강보험자격확인서", "건강보험료납부확인서"])
@pytest.mark.parametrize("fields", [{"발급일": "2026-10-15"}, {"성명": "합성가입자", "가구원목록": "[]"}])
def test_nhis_identity_review_guides_original_birth_check_without_changing_evidence(doc_type, fields):
    from demo.backend.review_reasons import project_reasons

    stored = {"code": "NHIS_SUBSCRIBER_IDENTITY_REVIEW", "severity": "NEEDS_REVIEW",
              "message": "가입자 명의 확인이 필요해 담당자가 확인합니다.",
              "detail": "건강보험 서류의 가입자 성명을 읽지 못했습니다."}
    reasons = [{"stage": "stage1_document", "code": "LOW_OCR_CONFIDENCE",
                "message": "합성 엔진 사유", "doc_type": doc_type}]
    document = {"document_id": 42, "slot_key": "nhis_qualification", "status": "NEEDS_REVIEW",
                "detected_doc_type": doc_type, "ocr_confidence": .8,
                "findings": [stored], "extracted": fields}
    before = deepcopy((reasons, document))
    [view] = annotate_findings(document["findings"], fields)
    [reason] = project_reasons(reasons, [document])
    for item in (view, reason):
        assert "생년월일" in item["explanation"] and "성명" in item["explanation"]
        assert "원본" in item["explanation"] and "피부양자" in item["explanation"]
        assert "가구원" in " ".join(item["details"])
        assert item["code"] == stored["code"] and item["severity"] == stored["severity"]
        assert item["stored_message"] == stored["message"]
    assert view["message"] == stored["message"] and view["detail"] == stored["detail"]
    assert reason["document_id"] == 42 and reason["message"] == view["explanation"]
    assert reason["origin"] == {"code": "LOW_OCR_CONFIDENCE", "message": "합성 엔진 사유"}
    assert (reasons, document) == before
