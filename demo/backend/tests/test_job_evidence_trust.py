"""Job adapter cannot promote unverified identity or omit bounded page evidence."""
import pytest
from dataclasses import replace
from demo.backend.ocr.localocr import _from_job_doc
from engine_v2.tests.test_interview_confirmation import page,wd
from engine_v2.extractors.interview_confirmation import extract


def test_unverified_optional_birth_is_not_promoted_to_document_confidence():
    words=[wd(10,12,'면접확인서',30),wd(10,18,'성명 김가상',30),
           wd(10,24,'생년월일 1999-01-01',40),wd(10,30,'회사명 온잇합성',35),
           wd(10,36,'면접일 2026-11-01',40),wd(10,42,'발급일자 2026-11-22',40)]
    words[2]=replace(words[2],confidence=.1)
    pages=[page(words)]
    ex=extract(pages)
    assert ex.fields['생년월일'].confidence<.85
    result=_from_job_doc(ex,pages)
    assert result.confidence<.85
    assert result.fields['생년월일']=='1999-01-01'  # preserved as an observation


def test_bounded_job_page_marker_is_preserved():
    import json
    words=[wd(10,12,'면접확인서',30),wd(10,18,'성명 김가상',30),
           wd(10,24,'회사명 온잇합성',35),wd(10,30,'면접일 2026-11-01',40),
           wd(75,5,'1 / 2',12)]
    pages=[page(words)]
    result=_from_job_doc(extract(pages),pages)
    assert json.loads(result.fields['추가서류쪽표기자료'])['markers']==[[1,2]]


def test_low_confidence_required_exam_dates_remain_unverified():
    from engine_v2.extractors.exam_docs import extract as exam
    for index in (3,4):
        words=[wd(10,12,'응시확인서',30),wd(10,18,'성명 김가상',30),
               wd(10,24,'시험명 합성시험',40),wd(10,30,'응시일자 2026-10-01',40),
               wd(10,36,'발급일자 2026-11-22',40)]
        words[index]=replace(words[index],confidence=.1)
        pages=[page(words)]
        result=_from_job_doc(exam(pages),pages)
        assert result.confidence<.85


def test_known_folio_survives_an_unmarked_attachment():
    import json
    words=[wd(10,12,'면접확인서',30),wd(10,18,'성명 김가상',30),
           wd(10,24,'회사명 온잇합성',35),wd(10,30,'면접일 2026-11-01',40),
           wd(75,5,'1 / 3',12)]
    first=page(words)
    second_page,second_read=page([wd(10,20,'합성 메모입니다',40)])
    second_page=replace(second_page,page=1)
    pages=[first,(second_page,second_read)]
    result=_from_job_doc(extract(pages),pages)
    assert '추가서류쪽표기자료' in result.fields
    assert json.loads(result.fields['추가서류쪽표기자료'])['markers']==[[1,3],None]


@pytest.mark.parametrize('uncertain_index',[2,4])
@pytest.mark.parametrize('kind,code',[('min','DOCUMENT_ISSUED_TOO_EARLY'),('max','DOCUMENT_ISSUED_AFTER_APPLICATION'),('declared','DECLARED_DATE_MISMATCH')])
def test_independent_issue_failure_survives_other_unverified_fields(uncertain_index,kind,code):
    from datetime import date
    from demo.backend.rules.required_docs import DocRequirement
    from demo.backend.rules.doc_types import DocType
    from demo.backend.rules.doc_check import check_document,to_engine_spec
    from demo.backend.engine_adapter import to_engine_documents,engine_check_single_document
    issued='2025-01-01' if kind=='min' else '2026-11-22'
    words=[wd(10,10,'면접확인서',40),wd(10,20,'성명 김가상',40),
           wd(10,30,'생년월일 1999-01-01',40),wd(10,40,'회사명 온잇합성',40),
           wd(10,50,'면접일 2024-12-01',40),wd(10,60,'발급일자 '+issued,40)]
    words[uncertain_index]=replace(words[uncertain_index],confidence=.1)
    pages=[page(words)];read=_from_job_doc(extract(pages),pages)
    req=DocRequirement('interview_1_confirmation',DocType.INTERVIEW_CONFIRMATION,'면접확인서',
        min_issue_date=date(2026,1,1) if kind=='min' else None,
        max_issue_date=date(2026,11,21) if kind=='max' else None,
        check_declared_date=kind=='declared')
    declared=date(2026,11,21) if kind=='declared' else None
    result=check_document(req,read,declared)
    assert read.confidence<.85
    assert result.status=='FAIL' and code in result.codes
    row={'doc_type':str(read.detected_doc_type),'slot_key':req.slot_key,'confidence':read.confidence,
         'fields':read.fields,'image_quality':1,'status':result.status,'ocr_tier':read.tier,
         'declared_issue_date':declared,'fallback_reason':read.fallback_reason}
    converted=to_engine_documents([row],[req])[0]
    codes={f.code.value for f in engine_check_single_document(converted,to_engine_spec(req))}
    assert code in codes and 'LOW_OCR_CONFIDENCE' in codes
    # Raw uncertainty remains available to downstream fact gates.
    assert converted.ocr_confidence==read.confidence


@pytest.mark.parametrize('bad',[True,'0.99',-1,2,None,float('nan')])
def test_malformed_date_certainty_never_upgrades_global_uncertainty(bad):
    import json
    from demo.backend.rules.document_dates import decision_date_confidence
    fields={'발급일':'2025-01-01','판정날짜신뢰도':json.dumps({'발급일':{'value':'2025-01-01','confidence':bad}})}
    assert decision_date_confidence(fields,'issue_date')==0


def test_date_certainty_is_bound_to_selected_value_and_visible_evidence():
    import json
    from demo.backend.rules.document_dates import decision_date_confidence
    fields={'발급일':'2025-01-01','면접일':'2024-12-01','판정날짜신뢰도':json.dumps({'발급일':{'value':'2025-01-01','confidence':.99}})}
    assert decision_date_confidence(fields,'issue_date')==.99
    assert decision_date_confidence(fields,'interview_date')==0
    assert decision_date_confidence({**fields,'발급일':'2026-11-22'},'issue_date')==0
    assert decision_date_confidence(fields,'issue_date','TEXT_NOT_SHOWN')==0
    assert decision_date_confidence(fields,'none') is None
    assert decision_date_confidence({'발급일':'2025-01-01'},'issue_date') is None


@pytest.mark.parametrize('hidden',[False,True])
def test_low_global_trust_cannot_skip_visibility_of_independent_date(tmp_path,monkeypatch,hidden):
    import pymupdf
    from datetime import date
    from demo.backend.ocr import read_document
    from demo.backend.rules.doc_types import DocType
    from demo.backend.rules.required_docs import DocRequirement
    from demo.backend.rules.doc_check import check_document
    monkeypatch.setenv('ENGINE_V2_OCR','off')
    path=tmp_path/'unverified-identity.pdf'
    with pymupdf.open() as doc:
        p=doc.new_page();writer=pymupdf.TextWriter(p.rect);font=pymupdf.Font('cjk')
        for i,line in enumerate(['면접확인서','성명 김가상','주민등록번호 990101-1******','회사명 온잇합성','면접일 2024-12-01']):
            writer.append((60,80+24*i),line,font=font,fontsize=11)
        writer.write_text(p)
        issue=pymupdf.TextWriter(p.rect);issue.append((60,230),'발급일자 2025-01-01',font=font,fontsize=11)
        issue.write_text(p,color=(1,1,1) if hidden else (0,0,0));doc.save(path)
    read=read_document(str(path),DocType.INTERVIEW_CONFIRMATION)
    assert read.confidence<=.4
    req=DocRequirement('interview_1_confirmation',DocType.INTERVIEW_CONFIRMATION,'면접확인서',min_issue_date=date(2026,1,1))
    result=check_document(req,read)
    assert result.status==('NEEDS_REVIEW' if hidden else 'FAIL')
    assert ('DOCUMENT_ISSUED_TOO_EARLY' in result.codes)==(not hidden)
    if hidden:assert 'TEXT_NOT_SHOWN' in read.fallback_reason


def test_unchecked_visibility_cannot_keep_date_certainty(tmp_path,monkeypatch):
    import json
    from demo.backend.ocr import OcrResult,_cap_unshown_text
    from demo.backend.ocr import localocr
    from demo.backend.rules.document_dates import decision_date_confidence
    p=tmp_path/'synthetic.pdf';p.write_bytes(b'synthetic controlled visibility failure')
    r=OcrResult(confidence=.4,fields={'발급일':'2025-01-01','판정날짜신뢰도':json.dumps({'발급일':{'value':'2025-01-01','confidence':1}})})
    def unavailable(*args):raise ValueError('synthetic failure')
    monkeypatch.setattr(localocr,'unshown_text_pages',unavailable)
    _cap_unshown_text(r,str(p))
    assert 'TEXT_SHOWN_UNCHECKED' in r.fallback_reason
    assert decision_date_confidence(r.fields,'issue_date',r.fallback_reason)==0
