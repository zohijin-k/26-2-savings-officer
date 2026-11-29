"""담당자 Review 저장의 낙관적 잠금(CAS, 11-23). 오류 응답에 메모·신원 정보를 싣지 않는다.

왜: 오래 열어 둔 화면이나 다른 담당자의 저장이 최신 판단·메모를 말없이 덮어쓰지 않게, 모든 판단 저장은 화면이 본
revision(expected_revision)과 함께 오고 DB 값과 같을 때만 revision+1로 바뀐다.
응답 계약(docs/review-revision.md): 토큰 없음·일괄 토큰 집합 불일치 428 REVIEW_REVISION_REQUIRED, HTTP 본문의 잘못된 값은
FastAPI 422(서비스 직접 호출은 400), 경쟁에서 짐 409 REVIEW_REVISION_CONFLICT. 거절될 때 DB는 바뀌지 않는다.
불변식: revision은 서버만 올린다. ORM 쓰기는 version_id_col, 그 밖의 쓰기는 models.py의 SQLite 트리거가 '정확히 +1'을 강제한다.
두배적금·youth에 같은 파일로 둔다(공통 OCR manifest 밖이라 손으로 맞춘다).
시험: tests/test_review_revision.py·test_review_bulk_revision_contract.py·test_review_write_guard.py·test_integrity_closure.py (CI 필수).
"""
from fastapi import HTTPException
from sqlalchemy import update
from .models import Review

# Keep accepted tokens and their successor exact in JSON/JavaScript and SQLite.
MAX_EXPECTED_REVISION = 9_007_199_254_740_990


def require_revision(expected: int | None) -> int:
    if expected is None:
        raise HTTPException(428, {"code": "REVIEW_REVISION_REQUIRED",
                                  "message": "최신 심사 버전을 조회한 뒤 저장해 주세요."})
    if type(expected) is not int or not 1 <= expected <= MAX_EXPECTED_REVISION:
        raise HTTPException(400, {"code": "REVIEW_REVISION_INVALID",
                                  "message": "유효하지 않은 심사 버전입니다."})
    return expected


def update_review(session, application_id: int, expected: int | None, **values) -> int:
    """Called under session_transaction after authorization/resource/policy checks.

    Application changes and this CAS commit together in the caller's transaction.
    Other ORM writers are covered by Review's version_id_col mapping.
    """
    expected = require_revision(expected)
    if "revision" in values or "application_id" in values or "id" in values:
        raise ValueError("Review identity and revision are server managed")
    result = session.execute(update(Review).where(
        Review.application_id == application_id, Review.revision == expected,
    ).values(**values, revision=Review.revision + 1).execution_options(synchronize_session=False))
    if result.rowcount != 1:
        raise HTTPException(409, {"code": "REVIEW_REVISION_CONFLICT",
                                  "message": "다른 변경과 충돌했습니다. 최신 심사 상태를 확인해 주세요."})
    return expected + 1
