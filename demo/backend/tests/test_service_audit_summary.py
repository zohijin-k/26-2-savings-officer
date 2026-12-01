"""Historical eligibility uncertainty cannot be summarized as verified qualification."""
from copy import deepcopy
import json
import pytest
from demo.backend.officer_summary import summary_payload, rule_summary, build_messages
from demo.backend.rules.doc_types import DocType


def test_unverified_eligibility_without_score_item_is_review_not_met_or_failed():
    historical = {'documents': [{'document_id': 73, 'slot_key': 'work_insurance',
        'detected_doc_type': str(DocType.INSURANCE_4), 'expected_doc_type': str(DocType.INSURANCE_4),
        'file_format': 'png', 'ocr_confidence': None, 'status': 'PASS', 'extracted': {}}],
        'ai': {'final_status': 'PASS', 'stage1_status': 'PASS', 'stage2_status': 'PASS',
               'recommended_action': '선정 가능', 'reasons': []},
        'eligibility': [{'key': 'work', 'label': '근로', 'ok': True,
                         'basis': '저장된 근로 근거', 'source_document_ids': [73]}],
        'score_sheet': {'items': []}}
    before = deepcopy(historical)
    projected = summary_payload(historical)
    assert projected['eligibility'][0]['ok'] is None
    summary = rule_summary(projected)
    assert '모든 서류 적합' not in summary['headline']
    assert '자격요건 충족' not in summary['headline']
    assert '미충족' not in summary['status_explanation']
    point = summary['check_points'][0]
    assert '미충족' not in point['title']
    assert '원본' in point['title']
    assert any(row['code'] == point['codes'][0] for row in projected['evidence_codes'])
    assert historical == before


def test_verified_pass_summary_retains_ordinary_headline():
    summary = rule_summary(summary_payload({'ai': {'final_status': 'PASS'},
        'eligibility': [{'key': 'work', 'label': '근로', 'ok': True, 'basis': '확인 근거'}],
        'documents': [], 'score_sheet': {'items': []}}))
    assert summary['headline'] == '모든 서류 적합 · 자격요건 충족'


@pytest.mark.parametrize('status', ['PASS', 'FAIL'])
def test_authoritative_reason_only_review_flag_survives_summary_projection(status):
    # An incoming historical household edge can be uncertain even when the
    # receiver's own retained score and eligibility sources are ordinary.
    detail = {'ai': {'final_status': status, 'stage1_status': status,
        'stage2_status': status, 'evidence_review_required': True,
        'reasons': [{'code': 'HISTORICAL_HOUSEHOLD_SOURCE_REVIEW',
            'severity': 'NEEDS_REVIEW', 'unverified_ocr_source': True,
            'title': '저장 이력 · 가구 근거 재확인 필요',
            'message': '연관 신청의 저장된 가구 근거는 원본 재확인이 필요합니다.'}]},
        'score_sheet': {'items': []}, 'eligibility': [], 'documents': []}
    before = deepcopy(detail)
    payload = summary_payload(detail)
    assert payload['ai']['evidence_review_required'] is True
    assert payload['ai']['final_status'] == status
    assert '저장 이력' in payload['ai']['final_status_label']
    assert '재확인' in payload['ai']['eligibility_check_label']
    summary = rule_summary(payload)
    assert '모든 서류 적합' not in summary['headline']
    assert '재확인' in summary['status_explanation']
    if status == 'FAIL':
        assert summary['headline'].startswith('부적합')
    assert detail == before


@pytest.mark.parametrize('source_number', ['DS-2026-000007', 'JP-2026-1000001'])
def test_summary_provider_messages_scrub_embedded_own_and_source_application_numbers(source_number):
    own_number = 'DS-SECRET-HISTORY'
    detail = {'application_no': own_number, 'ai': {'final_status': 'FAIL',
        'evidence_review_required': True, 'reasons': [
            {'code': 'HISTORICAL_HOUSEHOLD_SOURCE_REVIEW', 'severity': 'NEEDS_REVIEW',
             'message': f'신청 {own_number}의 연관 신청 {source_number}의 가구 연관 기록은 저장 이력입니다. 원본 재확인이 필요합니다.'},
            {'code': 'CONFIRMED_FAILURE', 'severity': 'FAIL',
             'message': '확정 부적합 · 기준일 2026-03-03 · 금액 35000원'}]},
        'documents': [], 'eligibility': [], 'score_sheet': {'items': []}}
    before = deepcopy(detail)
    payload = summary_payload(detail)
    sent = json.dumps(build_messages(payload), ensure_ascii=False)
    assert source_number not in sent
    assert own_number not in sent
    assert '가구 연관 기록' in sent and '원본 재확인' in sent
    assert '2026-03-03' in sent and '35000원' in sent
    assert payload['ai']['final_status'] == 'FAIL'
    assert rule_summary(payload)['headline'].startswith('부적합')
    assert detail == before
