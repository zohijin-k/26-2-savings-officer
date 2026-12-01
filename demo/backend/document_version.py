"""Opaque stored-original identity; IDs alone can be reused by SQLite.

No schema/backfill or file read is needed. Upload paths are unique immutable
versions; timestamp microseconds avoid the public seconds-only display precision.
This is a concurrency precondition, never an ownership credential.
"""
from hashlib import sha256
import json
from fastapi import HTTPException


def document_version(row) -> str:
    identity = [row.id, row.application_id, row.file_path,
                row.uploaded_at.isoformat(timespec="microseconds")]
    return sha256(json.dumps(identity, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def require_document_version(row, if_match: str | None) -> None:
    if if_match is None:
        raise HTTPException(428, "서류 목록을 다시 확인한 뒤 삭제해 주세요.",
                            headers={"Cache-Control": "private, no-store"})
    if if_match != '"' + document_version(row) + '"':
        raise HTTPException(412, "서류가 변경되었습니다. 목록과 원본을 다시 확인한 뒤 삭제해 주세요.",
                            headers={"Cache-Control": "private, no-store"})
