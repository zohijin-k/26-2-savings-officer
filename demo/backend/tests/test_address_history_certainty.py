"""History absence needs field evidence; a reading miss is never an omission."""
from datetime import date
import hashlib
from pathlib import Path

import pymupdf
import pytest

from ..ocr import read_document
from ..ocr.base import OcrResult
from ..ocr.pdftext import has_address_history, read_page_text
from ..rules.doc_check import check_document
from ..rules.doc_types import DocType
from ..rules.identity import Identity
from ..rules.programs import PROGRAMS
from ..rules.required_docs import _resident_abstract


def requirement():
    program = 'double_savings'
    return _resident_abstract(PROGRAMS[program])


@pytest.mark.parametrize(('text', 'expected'), [
    ('주민등록표 초본 성명 가상인', None),
    ('주민등록표 초본 병역사항 없음', None),
    ('주소변동내역 : 없음', False),
    ('주소변동내역 : 미포함', False),
    ('주소 변동 내역\n없음', False),
    ('주소변동내역\n번호 주소 발생일 신고일\n병역사항 없음', True),
    ('주소변동내역\n번호 주소 발생일 신고일\n변동사항 미포함', True),
    ('변동사유 전입', True),
])
def test_history_evidence_is_three_state_and_label_scoped(text, expected):
    assert has_address_history(text) is expected


def test_fallback_raw_keeps_unobserved_separate_from_omitted():
    ocr = read_page_text('주민등록표 ( 초 본 )\n발급일 : 2026년 11월 14일\n'
                         + '주소표 영역을 확인할 수 없는 합성 문서입니다.\n' * 8, None, 0)
    assert ocr.confidence >= .85
    assert ocr.fields['주소변동내역'] == '불확실'
    assert ocr.fields['주소이력상태'] == '불확실'
    result = check_document(requirement(), ocr)
    assert result.status == 'NEEDS_REVIEW'
    assert 'MISSING_ADDRESS_HISTORY' not in result.codes
    assert 'ADDRESS_HISTORY_INCOMPLETE' in result.codes


@pytest.mark.parametrize('value', ['미포함', '없음'])
@pytest.mark.parametrize('confidence', [1.0, .4])
def test_explicit_absence_only_fails_with_trusted_reading(value, confidence):
    ocr = OcrResult(DocType.RESIDENT_ABSTRACT, confidence, issue_date=date(2026, 11, 14),
                    fields={'발급일': '2026-11-14', '주소변동내역': value, '성명': '이서율', '생년월일': '1997-04-23',
                            '초본신청인성명': '이서율', '초본신청인생년월일': '1997-04-23'}, tier='pdftext', classification_confidence=1)
    result = check_document(requirement(), ocr)
    assert result.status == ('FAIL' if confidence >= .85 else 'NEEDS_REVIEW')
    if confidence >= .85:
        assert any(f.code == 'MISSING_ADDRESS_HISTORY' and f.severity == 'FAIL'
                   for f in result.findings)
    else:
        assert not any(f.code == 'MISSING_ADDRESS_HISTORY' and f.severity == 'FAIL'
                       for f in result.findings)


def test_history_region_uncertainty_does_not_erase_independent_identity_failure():
    ocr = OcrResult(DocType.RESIDENT_ABSTRACT, 1.0, issue_date=date(2026, 11, 14),
                    fields={'발급일': '2026-11-14', '성명': '다른가상', '생년월일': '1997-04-23',
                            '초본신청인성명': '이서율', '초본신청인생년월일': '1997-04-23',
                            '주소변동내역': '미포함', '주소이력상태': '불확실'},
                    tier='pdftext', classification_confidence=1)
    result = check_document(requirement(), ocr, identity=Identity('이서율', date(1997, 4, 23)))
    assert result.status == 'FAIL'
    assert any(f.code == 'IDENTITY_MISMATCH' and f.severity == 'FAIL' for f in result.findings)
    assert not any(f.code == 'MISSING_ADDRESS_HISTORY' and f.severity == 'FAIL' for f in result.findings)


def test_preserved_n08_counterexample_is_reviewed():
    # Frozen authored synthetic counterexample; keep standalone tests inside the app.
    path = Path(__file__).with_name('fixtures') / 'n08-resident-unconfirmed.pdf'
    assert path.is_file(), 'The pinned synthetic n08 regression fixture is missing'
    assert hashlib.sha256(path.read_bytes()).hexdigest() == 'e7a1d10053cf0cbd02dcc669ba1aa00003bb964a62051a2a3a67381a915baafa'
    ocr = read_document(str(path), DocType.RESIDENT_ABSTRACT)
    result = check_document(requirement(), ocr, identity=Identity('이서율', date(1997, 4, 23)))
    assert result.status == 'NEEDS_REVIEW'
    assert ocr.fields['주소변동내역'] == '불확실'
    assert 'ADDRESS_HISTORY_INCOMPLETE' in result.codes
    assert 'RESIDENT_ABSTRACT_MANUAL_REVIEW' in result.codes
    assert 'MISSING_ADDRESS_HISTORY' not in result.codes


def test_explicit_pdf_omission_keeps_existing_fail(tmp_path):
    path = tmp_path / 'explicit.pdf'
    with pymupdf.open() as document:
        page = document.new_page()
        for i, text in enumerate(['주민등록표 ( 초 본 )', '발급일 : 2026년 11월 14일',
                                   '주소변동내역 : 미포함'] + ['가상 시험용 증명 문서입니다.'] * 8):
            page.insert_text((40, 60 + i * 20), text, fontname='korea', fontsize=10)
        document.save(path)
    ocr = read_document(str(path), DocType.RESIDENT_ABSTRACT)
    result = check_document(requirement(), ocr)
    assert result.status == 'FAIL'
    assert any(f.code == 'MISSING_ADDRESS_HISTORY' and f.severity == 'FAIL' for f in result.findings)


def test_visibility_uncertainty_does_not_establish_history_omission():
    ocr = OcrResult(DocType.RESIDENT_ABSTRACT, 1.0, issue_date=date(2026, 11, 14),
                    fields={'발급일': '2026-11-14', '주소변동내역': '미포함'},
                    tier='pdftext', fallback_reason='TEXT_NOT_SHOWN:synthetic')
    result = check_document(requirement(), ocr)
    assert result.status == 'NEEDS_REVIEW'
    assert not any(f.code == 'MISSING_ADDRESS_HISTORY' and f.severity == 'FAIL' for f in result.findings)
    assert ocr.confidence == 1.0


def test_unread_history_keeps_independent_old_issue_fail():
    ocr = OcrResult(DocType.RESIDENT_ABSTRACT, 1.0, issue_date=date(2024, 1, 1),
                    fields={'발급일': '2024-01-01', '주소변동내역': '불확실', '주소이력상태': '불확실'},
                    tier='pdftext', classification_confidence=1)
    result = check_document(requirement(), ocr)
    assert result.status == 'FAIL'
    assert any(f.code == 'DOCUMENT_ISSUED_TOO_EARLY' and f.severity == 'FAIL' for f in result.findings)
    assert ocr.confidence == 1.0
