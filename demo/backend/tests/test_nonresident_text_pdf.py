"""D10-b real synthetic PDF and historical reuse safety regressions."""
from copy import deepcopy
from datetime import date
import json
import pytest
import pymupdf
from demo.backend.ocr import read_document
from demo.backend.rules.doc_check import check_document, to_engine_spec
from demo.backend.rules.doc_types import DocType
from demo.backend.rules.required_docs import DocRequirement
from demo.backend.rules.identity import Identity
from demo.backend.api.common import document_fact
from demo.backend.api.officer import _document_view
from demo.backend.api.documents import _ocr_json
from demo.backend.models import Document
from demo.backend.engine_adapter import to_engine_documents, engine_check_single_document
from demo.backend.rules.ocr_trust import unverified_ocr


def pdf(path, *, hidden=False, mixed=False, old=False):
    with pymupdf.open() as doc:
        page=doc.new_page()
        lines=['응시확인서','성명 : 합성가상','생년월일 : 2000-05-15','시험명 : 합성시험',
               '응시일 : 2026-10-01','발급일자 : '+('2025-01-01' if old else '2026-11-22'),
               '온잇 합성 안전성 시험: 실제 행정서류가 아닙니다.']
        for i,line in enumerate(lines):
            page.insert_text((50,80+28*i),line,fontname='korea',fontsize=12,render_mode=3 if hidden else 0)
        if hidden or mixed:
            with pymupdf.open() as image:
                v=image.new_page()
                v.insert_text((50,80),'필수항목이 없는 합성 시험 화면입니다.',fontname='korea',fontsize=14)
                target=page if hidden else doc.new_page()
                target.insert_image(target.rect,stream=v.get_pixmap(dpi=200).tobytes('png'),overlay=False)
        doc.save(path)
    return path


def requirement():
    return DocRequirement('certificate_1_exam',DocType.EXAM_CONFIRMATION,'합성 응시확인서',required_fields=['응시일'],
        min_issue_date=date(2026,1,1),check_declared_date=False)


def stored(ocr, status='PASS'):
    return Document(id=1,application_id=1,slot_key='certificate_1_exam',file_path='FAKE-synthetic.pdf',file_format='pdf',
        expected_doc_type=str(DocType.EXAM_CONFIRMATION),doc_type=str(DocType.EXAM_CONFIRMATION),
        ocr_json=_ocr_json(ocr),stage1_status=status)


@pytest.mark.parametrize('hidden,mixed',[(True,False),(False,False),(False,True)])
def test_text_pdf_never_auto_passes_without_visible_value_verification(tmp_path,monkeypatch,hidden,mixed):
    monkeypatch.setenv('ENGINE_V2_OCR','own' if mixed else 'off')
    ocr=read_document(str(pdf(tmp_path/'FAKE.pdf',hidden=hidden,mixed=mixed)))
    assert ocr.fields['응시일']=='2026-10-01'
    assert check_document(requirement(),ocr).status=='NEEDS_REVIEW'
    assert 'PDF_TEXT_UNVERIFIED' in ocr.fallback_reason
    assert unverified_ocr(ocr.confidence,ocr.fallback_reason)
    row=stored(ocr)
    assert to_engine_documents([document_fact(row)],[requirement()])[0].required_evidence_review
    assert _document_view(row,{})['ocr_fallback_reason']


def test_old_cached_pass_is_reviewed_without_mutating_snapshot(tmp_path,monkeypatch):
    monkeypatch.setenv('ENGINE_V2_OCR','off')
    ocr=read_document(str(pdf(tmp_path/'FAKE.pdf')))
    ocr.fallback_reason=''
    row=stored(ocr); frozen=deepcopy(row.ocr_json)
    fact=document_fact(row)
    assert unverified_ocr(fact['confidence'],fact['fallback_reason'])
    assert to_engine_documents([fact],[requirement()])[0].required_evidence_review
    assert 'PDF_TEXT_UNVERIFIED' in _document_view(row,{})['ocr_fallback_reason']
    assert row.ocr_json==frozen and row.stage1_status=='PASS'


def test_independent_issue_and_identity_failures_are_preserved(tmp_path,monkeypatch):
    monkeypatch.setenv('ENGINE_V2_OCR','off')
    ocr=read_document(str(pdf(tmp_path/'FAKE-old.pdf',old=True)))
    verdict=check_document(requirement(),ocr,identity=Identity('다른합성',date(2000,5,15)))
    assert verdict.status=='FAIL'
    assert {'DOCUMENT_ISSUED_TOO_EARLY','IDENTITY_MISMATCH'}<=set(verdict.codes)
    converted=to_engine_documents([document_fact(stored(ocr))],[requirement()])[0]
    assert 'DOCUMENT_ISSUED_TOO_EARLY' in {f.code.value for f in engine_check_single_document(converted,to_engine_spec(requirement()))}


def test_fixture_and_confirmed_image_reads_retain_existing_path():
    from demo.backend.ocr.base import OcrResult
    fields={'성명':'합성가상','응시일':'2026-10-01','발급일':'2026-11-22'}
    for tier,engine in [('fixture','fixture'),('localocr','own')]:
        ocr=OcrResult(DocType.EXAM_CONFIRMATION,.95,fields=fields,tier=tier,engine=engine)
        assert check_document(requirement(),ocr).status=='PASS'


@pytest.mark.parametrize('months',[None,['2026-02']])
def test_unverified_text_cannot_confirm_work_eligibility(months):
    from demo.backend.tests.test_work_continuity import daily, assess
    doc=daily(months); doc['fallback_reason']='PDF_TEXT_UNVERIFIED'
    assert assess(doc).status=='UNDETERMINED'


@pytest.mark.parametrize('engine',['own',''])
def test_historical_mixed_or_unknown_pdf_is_held_without_rewriting_raw(engine):
    from demo.backend.ocr.base import OcrResult
    ocr=OcrResult(DocType.EXAM_CONFIRMATION,.95,fields={'성명':'합성가상','응시일':'2026-10-01','발급일':'2026-11-22'},
                  tier='localocr',engine=engine)
    row=stored(ocr); original=deepcopy(row.ocr_json)
    fact=document_fact(row)
    assert 'PDF_TEXT_UNVERIFIED' in fact['fallback_reason']
    assert to_engine_documents([fact],[requirement()])[0].required_evidence_review
    assert 'PDF_TEXT_UNVERIFIED' in _document_view(row,{})['ocr_fallback_reason']
    assert row.ocr_json==original


def test_fresh_raster_only_pdf_provenance_keeps_reuse_path():
    from demo.backend.ocr.base import OcrResult
    ocr=OcrResult(DocType.EXAM_CONFIRMATION,.95,fields={'성명':'합성가상','응시일':'2026-10-01','발급일':'2026-11-22'},
                  tier='localocr',engine='own',fallback_reason='PDF_RASTER_ONLY')
    row=stored(ocr)
    assert not to_engine_documents([document_fact(row)],[requirement()])[0].required_evidence_review
    assert not unverified_ocr(ocr.confidence,document_fact(row)['fallback_reason'])
