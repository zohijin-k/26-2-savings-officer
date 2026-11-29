"""원본 파일 인라인 스트리밍 (R4.1).

이 파일의 금칙은 하나다 — **다운로드 경로를 만들지 않는다.**

담당자가 심사 1건을 처리하는 동안 파일 다운로드는 0회여야 한다. 원본이 로컬
디스크로 내려가는 순간 보관·파기 책임이 개인 PC로 옮겨가고, "브라우저 안에서
끝낸다"는 이 데모의 논점 자체가 사라진다.

그래서 `Content-Disposition`은 **항상 `inline`**이다. 그 외의 값을 쓰는 분기는 이
모듈 어디에도 없고, 추가해서도 안 된다. 프론트에도 파일 저장 링크나 blob 저장이
없다 — 뷰어(pdf.js / img 태그)가 이 URL을 직접 읽는다.

검증 스크립트(`tests/run_p4_scenarios.py`)가 `demo/` 소스 전체를 훑어 파일 저장을
유발하는 토큰이 하나도 없는지 정적으로도 확인한다.
"""

from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse

from ..models import Document, get_session
from .common import STORAGE

router = APIRouter(prefix="/api/files", tags=["files"])

#: 확장자 → MIME. 브라우저가 인라인으로 렌더할 수 있는 형식만 둔다.
#: 알 수 없는 형식을 application/octet-stream으로 내보내면 브라우저가 곧바로
#: 파일 저장을 시작한다 — 그래서 목록에 없는 형식은 아예 거절한다.
INLINE_MEDIA_TYPES = {
    "pdf": "application/pdf",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "png": "image/png",
}

#: 반드시 이 값이어야 한다. 검증 스크립트가 응답 헤더로 직접 확인한다.
DISPOSITION = "inline"

#: 신청자 접근 검사(applicant_access / generic_access)가 이 요청에 허락한 신청 번호를 남기는 요청 상태 이름.
#: 담당자 열람은 남기지 않는다(담당자는 모든 원본을 볼 수 있다).
#: 이 값이 없으면 처리기의 재확인은 하지 않는다. 신청자 경로를 여는 접근 검사를 새로 만들면 반드시 남긴다
#: (11-29 문서 번호 재사용, tests/test_file_owner_recheck.py, CI 필수).
AUTHORIZED_APPLICATION = "applicant_authorized_application"


def _resolve(file_path: str) -> Path:
    """DB의 상대 경로 → 실제 파일. 저장소 밖으로 나가는 경로는 막는다."""
    root = STORAGE.resolve()
    target = (STORAGE.parent / file_path).resolve()
    if not target.is_relative_to(root):
        raise HTTPException(400, "허용되지 않은 파일 경로입니다.")
    if not target.is_file():
        raise HTTPException(404, "원본 파일을 찾을 수 없습니다.")
    return target


@router.get("/{document_id}")
def stream_document(document_id: int, request: Request = None) -> FileResponse:
    """업로드 원본을 브라우저 안에서 그대로 연다.

    `review_payload.documents[].file_ref`가 가리키는 주소가 이것이다
    (`engine_adapter.inject_file_refs`).

    11-29: 신청자 요청이면, 여기서 찾은 서류가 접근 검사가 허락한 **그 신청의 것**인지 다시 확인한다. 접근 검사와 이
    조회는 같은 문서 번호로 따로 찾는데, SQLite는 가장 큰 번호의 행을 지우면 그 번호를 다음 행에 다시 준다 — 그 사이에
    신청자가 자기 서류를 지우고 다른 신청자의 업로드가 그 번호를 받으면 다른 사람의 원본이 나갔다(실제 서버 재현).
    ``request``는 서버가 넣는다(요청 없이 직접 부르는 내부 도구는 검사 대상이 아니다).
    """
    authorized = getattr(request.state, AUTHORIZED_APPLICATION, None) if request is not None else None
    with get_session() as s:
        row = s.get(Document, document_id)
        if row is None:
            raise HTTPException(404, "서류를 찾을 수 없습니다.")
        if authorized is not None and row.application_id != authorized:
            # 접근 검사의 거절과 같은 응답(없는 서류·남의 서류를 구별해 드러내지 않는다).
            raise HTTPException(403, "신청자 본인만 접근할 수 있습니다.", headers={"Cache-Control": "private, no-store"})
        file_path = row.file_path
        file_format = (row.file_format or "").lower()

    media_type = INLINE_MEDIA_TYPES.get(file_format)
    if media_type is None:
        raise HTTPException(
            415, f"브라우저에서 바로 볼 수 없는 형식입니다: {file_format or '알 수 없음'}"
        )

    target = _resolve(file_path)
    # 한글 파일명이 그대로 들어간다. RFC 5987 표기를 함께 실어 브라우저가 깨진
    # 이름으로 저장 대화상자를 띄우는 일을 막는다.
    name = quote(target.name)
    return FileResponse(
        target,
        media_type=media_type,
        headers={
            "Content-Disposition": f"{DISPOSITION}; filename*=UTF-8''{name}",
            # 시연 중 캐시된 예전 파일이 보이면 판독 결과와 원본이 어긋나 보인다.
            "Cache-Control": "no-store",
        },
    )
