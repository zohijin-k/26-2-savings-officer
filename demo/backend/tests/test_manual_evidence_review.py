"""Title and issue date cannot verify unsupported mandatory evidence."""
from datetime import date
import pytest
from demo.backend.ocr.base import OcrResult
from demo.backend.ocr import read_document
from demo.backend.rules.doc_types import DocType
from demo.backend.rules.doc_check import check_document,to_engine_spec
from demo.backend.rules.required_docs import DocRequirement
from demo.backend.engine_adapter import to_engine_documents,engine_check_single_document

@pytest.mark.parametrize('kind',[DocType.FARM_BIZ_CERT,DocType.FISHERY_BIZ_CERT,DocType.LABOR_CONTRACT])
def test_unsupported_evidence_review_and_independent_fail(kind):
    req=DocRequirement('work_proof',kind,'합성증빙',min_issue_date=date(2026,1,1))
    ocr=OcrResult(kind,.95,fields={'발급일':'2026-11-22'},tier='pdftext',engine='pdftext')
    result=check_document(req,ocr)
    assert result.status=='NEEDS_REVIEW' and 'MANUAL_EVIDENCE_REVIEW' in result.codes
    old=OcrResult(kind,.95,fields={'발급일':'2025-01-01'},tier='pdftext',engine='pdftext')
    assert check_document(req,old).status=='FAIL'
    row={'doc_type':str(kind),'slot_key':'work_proof','confidence':.95,'image_quality':1,'fields':old.fields,'status':'PASS','ocr_tier':'pdftext'}
    converted=to_engine_documents([row],[req])[0]
    assert converted.required_evidence_review and converted.ocr_confidence==.95
    assert 'DOCUMENT_ISSUED_TOO_EARLY' in {f.code.value for f in engine_check_single_document(converted,to_engine_spec(req))}
