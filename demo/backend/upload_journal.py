"""업로드 저널: 서버가 강제 종료된 뒤 남은 업로드·삭제 잔여물을, 근거를 확인한 것만 정리한다 (11-28).

업로드 원본은 판독 전에 저장소(`storage/documents/<신청번호>/<칸>/<판 uuid>/<파일>`)에 놓이고, DB 행은 판독·판정이 끝난
뒤 한 트랜잭션으로 생긴다. 그 사이에 서버 프로세스가 강제 종료(SIGKILL·전원 차단)되면 **행 없는 파일**이 남는다.
그 파일만 보고는 '저장하다 죽은 업로드'인지 '다른 프로세스가 지금 처리 중인 업로드'인지 '교체되어 행만 지워진 이전
원본'인지 알 수 없다. 그래서 파일을 만들기 전에 저널 항목을 남기고, 정리는 저널이 증명하는 것에만 한다.

- **저널 폴더**는 저장소 **옆**이다(`demo/storage.upload-journal/`, 저장소 `demo/storage/` 안이 아니다). 저장소에는 신청
  자료만 둔다 — 제출된 신청의 저장소는 한 바이트도 바뀌지 않아야 하고, 저널은 진행 중인 요청의 운영 상태일 뿐이다.
  시스템 임시 폴더에 두지 않는 이유: 임시 폴더 청소가 살아 있는 서버의 소유 표시를 지우면 죽은 것으로 오인한다.
- **업로드 항목**(`<저널 폴더>/<서버 프로세스 id>-<id>.json`): 저장소에 폴더·파일을 만들기 **전에** 쓰고, 행을 커밋하기
  **직전에**(같은 DB 트랜잭션 안의 마지막 일로) 없앤다(`settle`). 저장하지 못한 업로드는 파일을 지운 뒤 없앤다(`discard`).
  그래서 **항목이 남아 있다 = 그 업로드의 행은 커밋된 적이 없다**(신청자가 성공 응답을 받은 적도 없다). 항목을 없앤 뒤
  커밋 전에 죽으면 행도 항목도 없는 파일이 남는데, 그것은 지우지 않고 보고만 한다(아래).
- **삭제 항목**: 서류 삭제는 파일 이름을 임시 이름으로 바꾼 뒤 행을 지우고 커밋하고, 그 뒤 파일을 지운다. 이름을 바꾸기
  **전에** 원래 경로와 임시 경로를 적은 항목을 쓰고, 파일을 지운(또는 되돌린) 뒤에 없앤다.
- **소유 표시**(`<저널 폴더>/owners/<서버 프로세스 id>.lock`): 서버 프로세스가 사는 동안 OS 파일 잠금을 쥔다.
  프로세스가 죽으면(강제 종료 포함) OS가 잠금을 푼다. 잠금을 잡을 수 있다 = 그 항목을 만든 프로세스는 죽었다
  (pid 재사용과 무관). 살아 있는 프로세스의 항목은 건드리지 않는다.
- **정리 규칙**(`recover`, 서버 기동 때): 죽은 프로세스의 항목마다, 그 항목을 쓴 서버와 **같은 DB**이고 그 신청이 DB에 같은
  번호로 있을 때만 판단한다('행이 없다'는 같은 DB에서만 근거가 된다).
  - 업로드 항목: 판 폴더가 없으면 항목만 없앤다. 그 파일을 가리키는 행이 없고, 판 폴더에 그 파일 말고 다른 것이 없고,
    신청이 초안이면 → 그 파일과 빈 판 폴더를 지운다. (행이 가리키면 — 정상 흐름에서는 생기지 않는다 — 항목만 없앤다.)
  - 삭제 항목: 임시 이름의 파일이 없으면 항목만 없앤다. 행이 원래 경로를 가리키고 원래 파일이 없으면(커밋 전에 죽음) →
    원래 이름으로 되돌린다. 그 판 폴더를 가리키는 행이 없고 신청이 초안이면(커밋 뒤에 죽음) → 남은 파일을 지운다.
  - 그 밖(경로가 저장소 밖, 폴더에 모르는 파일, 읽을 수 없는 항목, 다른 DB, DB에 없는 신청, **제출된 신청**, 처리 중 오류)
    → **지우지 않고** 항목째 남겨 보고한다. 제출된 신청의 저장소는 복구도 바꾸지 않는다(되돌리기만 예외).
- **저널 없는 파일은 지우지 않는다.** 교체로 행만 지워진 이전 원본, 이 기능 이전의 잔여 파일, 손으로 넣은 파일은
  개수만 보고한다(`unreferenced_files`). 행은 있는데 파일이 없는 경우도 보고만 한다(`rows_missing_file`).
- 경로 비교는 유니코드 정규화(NFC)한 문자열로 한다(파일 시스템이 이름을 다른 정규형으로 돌려줘도 같은 파일로 본다).

두배적금·youth 백엔드에서 같은 내용이다. 여러 호스트가 한 저장소를 나눠 쓰는 구성은 다루지 않는다(파일 잠금은 한 호스트 안).
근거·범위: .trellis/spec/backend/upload-recovery.md. 회귀 시험: demo/backend/tests/test_upload_journal.py (CI 필수, 11-29 복구 경합 포함).
"""
from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
import time
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from uuid import uuid4

_log = logging.getLogger(__name__)

#: 저널 폴더 이름에 붙는 꼬리: 저장소 ``…/storage`` → ``…/storage.upload-journal``.
JOURNAL_SUFFIX = ".upload-journal"
#: 저장소 밖(시스템 임시 폴더)에 잠시 두는 업로드 본문 파일 이름의 머리.
STAGED_PREFIX = "jeonbuk-upload-"
_HEX = frozenset("0123456789abcdef")

_guard = threading.Lock()
_instances: dict[int, str] = {}        # pid → 이 서버 프로세스의 id (fork로 복제된 프로세스는 자기 id를 새로 받는다)
_owned: dict[tuple[int, Path], int] = {}  # (pid, 저널 폴더) → 이 프로세스가 쥔 소유 표시 잠금


def journal_root(storage: Path) -> Path:
    """저장소 옆의 저널 폴더."""
    storage = Path(storage)
    return storage.with_name(storage.name + JOURNAL_SUFFIX)


def instance() -> str:
    """이 서버 프로세스의 id. 저널 항목·소유 표시·저장소 밖 임시 파일 이름에 들어간다."""
    with _guard:
        return _instances.setdefault(os.getpid(), uuid4().hex)


def _hex32(value: str) -> bool:
    return len(value) == 32 and set(value) <= _HEX


def _own(storage: Path) -> Path:
    """이 프로세스의 소유 표시를 만들고 잠금을 쥔다(프로세스가 끝날 때까지). 저널 폴더를 돌려준다."""
    from . import application_writes as locks

    root = journal_root(storage)
    mine = instance()
    with _guard:
        if (os.getpid(), root) in _owned:
            return root
        (root / "owners").mkdir(parents=True, exist_ok=True)
        mark = root / "owners" / f"{mine}.lock"
        # 11-29: 같은 id를 쓰는 다른 서버 프로세스는 없지만, 다른 프로세스의 **복구**가 만들어 둔 표시를 잠그기 전에 잠깐
        # 잡을 수 있다(잠금이 없어 죽은 프로세스의 표시로 보인다). 전에는 그때 업로드가 500으로 실패했다. 복구는 잠금을 쥔
        # 채로 표시를 지우고 놓으므로, 잠시 기다렸다가 새로 만든다.
        for _ in range(500):
            handle = os.open(mark, os.O_CREAT | os.O_RDWR, 0o600)
            if not locks._try_lock(handle):
                os.close(handle)
                time.sleep(.01)
                continue
            try:  # 만들고 잠그는 사이에 다른 프로세스의 복구가 이 표시를 지웠으면(잠금이 없어 죽은 것으로 보였다) 다시 만든다
                current = os.stat(mark).st_ino == os.fstat(handle).st_ino
            except FileNotFoundError:
                current = False
            if current:
                _owned[(os.getpid(), root)] = handle
                return root
            os.close(handle)
        raise RuntimeError("upload journal owner mark could not be established")


def durable(path: Path, top: Path) -> None:
    """저장소에 놓은 원본을 디스크에 내린다: 파일 내용, 그리고 그 폴더부터 ``top``까지의 폴더 항목(새로 만든 판·칸·신청 폴더).

    그 파일을 가리키는 행을 커밋하기 **전에** 부른다(전원 차단 뒤에도 행이 가리키는 파일이 먼저 디스크에 있다).
    파일 크기만큼 걸릴 수 있으므로 이벤트 루프가 아니라 판독 스레드·요청 스레드에서 부른다(`durably`).
    """
    with open(path, "rb+") as handle:  # 윈도우의 fsync는 쓰기용으로 연 핸들이 필요하다
        os.fsync(handle.fileno())
    if os.name == "nt":
        return
    folder, top = Path(path).parent, Path(top)
    while True:
        descriptor = os.open(folder, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        if folder == top or top not in folder.parents:
            return
        folder = folder.parent


def durably(path: Path, top: Path, function, /, *args, **kwargs):
    """``durable(path, top)``을 한 뒤 ``function(*args, **kwargs)``를 부르고 그 결과를 돌려준다.

    업로드 처리가 판독 작업(`ocr_gate`의 판독 스레드)이나 요청 스레드풀에 맡기는 함수를 이것으로 감싼다: 원본을 디스크에
    내리는 일이 이벤트 루프 밖에서, 행 커밋보다 먼저 끝난다.
    """
    durable(path, top)
    return function(*args, **kwargs)


@dataclass(frozen=True)
class Pending:
    """끝나지 않은 업로드 하나: 저널 항목과 그 업로드가 저장소에 만든 것."""

    entry: Path
    directory: Path
    path: Path


def _write(root: Path, record: dict) -> Path:
    entry = root / f"{instance()}-{uuid4().hex}.json"
    partial = entry.with_suffix(".tmp")
    # 항목은 디스크에 내리지(fsync) 않는다: 전원 차단으로 항목이 사라지면 그 업로드의 파일은 '저널 없는 파일'로 남아
    # 보고만 된다(지우지 않는 쪽으로 기운다). 이벤트 루프에서 부르므로 짧게 끝낸다.
    with open(partial, "w", encoding="utf-8") as out:
        json.dump(record, out, ensure_ascii=False)
    os.replace(partial, entry)
    return entry


def _record(storage: Path, kind: str, application_id: int, application_no: str) -> dict:
    from . import application_writes as locks

    return {
        "version": 1,
        "kind": kind,
        "database": locks._key(application_id),  # 이 서버가 쓰는 DB + 신청 번호의 지문(신청 쓰기 잠금 키와 같다)
        "application_id": application_id,
        "application_no": application_no,
        "created": datetime.now().isoformat(timespec="seconds"),
    }


def begin(storage: Path, *, application_id: int, application_no: str, slot_key: str, directory: Path, name: str) -> Pending:
    """업로드 하나의 저널 항목을 쓴다. ``directory``(판 폴더)와 그 안의 파일을 만들기 **전에** 부른다."""
    root = _own(storage)
    record = _record(storage, "upload", application_id, application_no)
    record.update(slot_key=slot_key, directory=str(Path(directory).relative_to(Path(storage).parent)), file=name)
    return Pending(_write(root, record), Path(directory), Path(directory) / name)


def settle(pending: Pending) -> None:
    """행을 커밋하기 **직전에**(같은 DB 트랜잭션 안에서 마지막으로) 부른다: 항목을 없앤다.

    실패하면 예외를 낸다 — 호출한 트랜잭션이 되돌려지고 업로드는 저장되지 않는다. 그래서 '항목이 남아 있다 = 행이 커밋된
    적 없다'가 항상 참이다. 이 뒤 커밋 전에 프로세스가 죽으면 행도 항목도 없는 파일이 남고, 그것은 보고만 된다.
    """
    pending.entry.unlink(missing_ok=True)


def _referenced(pending: Pending) -> bool:
    """그 업로드 파일을 가리키는 행이 DB에 있는가. 확인하지 못하면 True(지우지 않는 쪽)."""
    from sqlmodel import select

    from .models import Document, get_session

    try:
        relative = pending.path.relative_to(pending.entry.parent.parent).as_posix()
        spellings = {relative, unicodedata.normalize("NFC", relative), unicodedata.normalize("NFD", relative)}
        with get_session() as session:
            return session.exec(select(Document.id).where(Document.file_path.in_(spellings))).first() is not None
    except Exception as exc:  # noqa: BLE001
        _log.warning("저장하지 못한 업로드의 행 확인 실패(파일과 항목을 남겨 둠): %s", type(exc).__name__)
        return True


def discard(pending: Pending) -> None:
    """저장하지 못한 업로드: 그 파일과 판 폴더를 지우고 항목을 없앤다.

    11-29: 그 파일을 가리키는 행이 있으면(커밋은 됐는데 그 뒤의 정리에서 예외가 나 '저장 못 함'으로 보인 경우 등) 지우지
    않는다 — 행이 가리키는 원본은 어떤 경로로도 지우지 않는다. 확인하지 못하면 파일과 항목을 남긴다(다음 기동의 복구가
    행 유무로 판단한다).
    """
    if _referenced(pending):
        return
    pending.path.unlink(missing_ok=True)
    try:
        pending.directory.rmdir()
    except FileNotFoundError:
        pass
    pending.entry.unlink(missing_ok=True)


def begin_delete(storage: Path, *, application_id: int, application_no: str, original: Path, staged: Path) -> Path:
    """서류 삭제 하나의 저널 항목을 쓴다. 원본을 임시 이름(``staged``)으로 바꾸기 **전에** 부른다. 항목 경로를 돌려준다."""
    root = _own(storage)
    base = Path(storage).parent
    record = _record(storage, "delete", application_id, application_no)
    record.update(original=str(Path(original).relative_to(base)), staged=str(Path(staged).relative_to(base)))
    return _write(root, record)


def end_delete(entry: Path | None) -> None:
    """삭제가 끝났다(남은 파일을 지웠거나, 실패해 원래 이름으로 되돌렸다): 항목을 없앤다. 실패해도 예외를 내지 않는다
    (그 요청의 결과는 이미 정해졌다. 남은 항목은 다음 기동의 복구가 상태를 보고 정리한다)."""
    if entry is None:
        return
    try:
        entry.unlink(missing_ok=True)
    except OSError:
        _log.warning("삭제 저널 항목을 지우지 못함(다음 기동 때 정리)")


def staged_prefix(storage: Path) -> str:
    """저장소 밖 임시 파일 이름의 머리. 이 프로세스의 id가 들어가 강제 종료 뒤 주인을 확인할 수 있다."""
    _own(storage)
    return f"{STAGED_PREFIX}{instance()}-"


# ---------------------------------------------------------------------------------------------- 복구


def _same(left: str, right: str) -> bool:
    return unicodedata.normalize("NFC", left.replace("\\", "/")) == unicodedata.normalize("NFC", right.replace("\\", "/"))


def _application(record: dict):
    """항목을 쓴 서버가 지금과 같은 DB를 썼고 그 신청이 이 DB에 같은 번호로 있으면 그 신청(없으면 None)."""
    from . import application_writes as locks
    from .models import Application, get_session

    identifier = record["application_id"]
    if type(identifier) is not int or record.get("database") != locks._key(identifier):
        return None
    with get_session() as session:
        application = session.get(Application, identifier)
        return application if application is not None and application.application_no == record["application_no"] else None


def _row_paths(application_id: int) -> list[str]:
    from sqlmodel import select

    from .models import Document, get_session

    with get_session() as session:
        rows = session.exec(select(Document.file_path, Document.source_file_path)
                            .where(Document.application_id == application_id)).all()
    return [value for row in rows for value in row if value]


def _inside(storage: Path, relative: str, depth: int) -> Path | None:
    """저장소 기준 상대 경로가 ``documents/<신청번호>/<칸>/<판>/…`` 아래(깊이 ``depth``)를 가리키면 그 실제 경로."""
    # 11-29: 항목의 경로는 서버가 만든 정규형(`storage/documents/…`, '..'·'.'·빈 마디 없음)이어야 하고, documents 아래 어느
    # 마디도 심볼릭 링크가 아니어야 한다. 행과의 비교는 항목의 문자열로 하므로, 해석한 경로와 문자열이 다른 항목('..'로 다른
    # 판 폴더를 가리킴, 링크로 다른 신청 폴더를 가리킴)을 받아들이면 행이 가리키는 파일을 '행 없음'으로 보고 지울 수 있다.
    raw = relative.replace("\\", "/")
    pieces = raw.split("/")
    if raw.startswith("/") or any(piece in ("", ".", "..") for piece in pieces) or pieces[:2] != [storage.name, "documents"]:
        return None
    documents = (storage / "documents").resolve()
    target = (storage.parent / relative).resolve()
    try:
        parts = target.relative_to(documents).parts
    except ValueError:
        return None
    if list(parts) != pieces[2:]:
        return None
    walk = storage / "documents"
    for piece in parts:
        walk = walk / piece
        if walk.is_symlink():
            return None
    return storage.parent / relative if len(parts) == depth and _hex32(parts[2]) else None


def _recover_upload(storage: Path, entry: Path, record: dict, apply: bool) -> str:
    name, relative_directory = record["file"], record["directory"]
    directory = _inside(storage, relative_directory, 3)
    application = _application(record)
    if (directory is None or application is None or not isinstance(name, str) or not name or Path(name).name != name
            or Path(relative_directory).parts[-3] != record["application_no"]):
        return "kept_for_audit"
    path = directory / name
    paths = _row_paths(application.id)
    if any(_same(str(Path(relative_directory) / name), stored) for stored in paths):
        if apply:  # 정상 흐름에서는 생기지 않는다(항목은 커밋 전에 없앤다). 행이 가리키는 파일은 원본이다.
            entry.unlink(missing_ok=True)
        return "committed_entry_cleared"
    if not directory.exists():
        if apply:
            entry.unlink(missing_ok=True)
        return "nothing_stored_entry_cleared"
    prefix = unicodedata.normalize("NFC", relative_directory.replace("\\", "/")).rstrip("/") + "/"
    if (application.status != "draft" or not directory.is_dir() or directory.is_symlink() or path.is_symlink()
            or (path.exists() and not path.is_file()) or any(item.name != name for item in directory.iterdir())
            or any(unicodedata.normalize("NFC", stored.replace("\\", "/")).startswith(prefix) for stored in paths)):
        return "kept_for_audit"
    if apply:
        path.unlink(missing_ok=True)
        directory.rmdir()
        entry.unlink(missing_ok=True)
    return "orphan_removed"


def _recover_delete(storage: Path, entry: Path, record: dict, apply: bool) -> str:
    original, staged = _inside(storage, record["original"], 4), _inside(storage, record["staged"], 4)
    application = _application(record)
    if (original is None or staged is None or application is None or original.parent != staged.parent
            or Path(record["original"]).parts[-4] != record["application_no"]):
        return "kept_for_audit"
    if not staged.exists():
        if apply:  # 삭제를 마쳤거나(파일까지 지움) 실패해 되돌린 뒤 항목만 남았다
            entry.unlink(missing_ok=True)
        return "delete_entry_cleared"
    if staged.is_symlink() or not staged.is_file():
        return "kept_for_audit"
    paths = _row_paths(application.id)
    stored = next((value for value in paths if _same(record["original"], value)), None)
    if stored is not None:
        # 되돌릴 이름은 항목의 표기가 아니라 **행에 저장된 경로 그대로**다. 이름을 바이트 그대로 다루는 파일 시스템(Linux)에서는
        # 유니코드 정규형만 달라도 다른 파일이라, 항목의 표기로 되돌리면 행이 가리키는 경로에는 여전히 파일이 없다.
        target = _inside(storage, stored, 4)
        if target is None or target.parent != staged.parent or target.exists() or original.exists():
            return "kept_for_audit"
        if apply:  # 행 삭제가 커밋되기 전에 죽었다: 행은 남았고 파일만 이름이 바뀌어 있다
            staged.rename(target)
            entry.unlink(missing_ok=True)
        return "deletion_rolled_back_file_restored"
    prefix = unicodedata.normalize("NFC", str(Path(record["original"]).parent).replace("\\", "/")).rstrip("/") + "/"
    if application.status != "draft" or any(
            unicodedata.normalize("NFC", stored.replace("\\", "/")).startswith(prefix) for stored in paths):
        return "kept_for_audit"
    if apply:  # 행 삭제는 커밋됐고 남은 파일만 지우지 못했다
        staged.unlink(missing_ok=True)
        entry.unlink(missing_ok=True)
    return "deleted_file_removed"


def _recover_entry(storage: Path, entry: Path, apply: bool) -> str:
    """죽은 프로세스의 저널 항목 하나. 한 일의 이름을 돌려준다. 판단할 수 없거나 처리 중 오류가 나면 그대로 둔다."""
    from . import application_writes as locks

    handle = None
    try:
        record = json.loads(entry.read_text(encoding="utf-8"))
        if record.get("version") != 1:
            return "kept_for_audit"
        handler = {"upload": _recover_upload, "delete": _recover_delete}.get(record.get("kind", "upload"))
        if handler is None or type(record.get("application_id")) is not int:
            return "kept_for_audit"
        # 11-29: 판단(초안인가, 행이 있는가)과 정리를 그 신청의 쓰기 잠금 안에서 한다. 잠금 없이 판단하면, 그 사이 살아 있는
        # 다른 서버 프로세스가 신청을 제출해도 '초안'으로 보고 제출된 신청의 저장소를 바꿀 수 있었다. 잠금은 기다리지 않는다:
        # 다른 프로세스가 그 신청을 쓰는 중이면(긴 판독일 수 있다) 이번에는 손대지 않고, 소유 표시를 남겨 다음 복구가 다시 본다.
        if apply:
            handle = locks._open(locks._key(record["application_id"]))
            if not locks._try_lock(handle):
                os.close(handle)
                handle = None
                return "application_busy_kept"
        return handler(storage, entry, record, apply)
    except Exception as exc:  # noqa: BLE001 - 한 항목의 문제가 나머지 복구를 막지 않는다
        _log.warning("업로드 저널 항목을 처리하지 못해 그대로 둠: %s", type(exc).__name__)
        return "kept_for_audit"
    finally:
        if handle is not None:
            locks._unlock(handle)
            os.close(handle)


def recover(storage: Path, *, apply: bool = True) -> dict[str, int]:
    """강제 종료가 남긴 업로드·삭제 잔여물을 정리하고 한 일의 개수를 돌려준다(``apply=False``: 보고만).

    지우는 것은 (1) 죽은 프로세스의 업로드 항목이 가리키고 같은 DB에 행이 없는 초안 신청의 업로드 파일, (2) 이 저장소에
    소유 표시가 있는 죽은 프로세스가 임시 폴더에 둔 본문 파일, (3) 죽은 프로세스의 삭제 항목이 가리키는, 행 삭제가 커밋된
    초안 신청의 남은 파일뿐이다. 판단할 수 없는 것은 그대로 두고 개수로 보고한다.
    """
    from . import application_writes as locks

    storage = Path(storage)
    root = journal_root(storage)
    mine = instance()
    report: dict[str, int] = {}

    def count(name: str, amount: int = 1) -> None:
        report[name] = report.get(name, 0) + amount

    owners = root / "owners"
    known = set()
    for mark in sorted(owners.glob("*.lock")) if owners.is_dir() else []:
        owner = mark.stem
        known.add(owner)
        if owner == mine or not _hex32(owner):
            continue
        resolved = False
        try:
            handle = os.open(mark, os.O_RDWR)
        except OSError:
            continue  # 다른 프로세스의 복구가 방금 정리했다
        try:
            if not locks._try_lock(handle):
                count("live_owner_skipped")
                continue
            try:
                # 11-29: 잠근 파일이 아직 그 이름의 파일인가. 다른 복구가 이 표시를 지운 뒤 주인(살아 있는 프로세스)이 새로
                # 만들었으면, 잠긴 것은 옛 파일이고 주인은 새 파일을 쥐고 있다 → 죽은 것으로 보면 살아 있는 업로드를 지운다.
                try:
                    current = os.stat(mark).st_ino == os.fstat(handle).st_ino
                except FileNotFoundError:
                    current = False
                if not current:
                    count("owner_mark_replaced_skipped")
                    continue
                resolved = True
                for entry in sorted(root.glob(f"{owner}-*.json")):
                    action = _recover_entry(storage, entry, apply)
                    resolved &= action not in ("kept_for_audit", "application_busy_kept")
                    count(action)
                for partial in root.glob(f"{owner}-*.tmp"):  # 항목을 쓰다 죽었다: 저장소에는 아직 아무것도 없다
                    if apply:
                        partial.unlink(missing_ok=True)
                    count("partial_entry_cleared")
                for staged in Path(tempfile.gettempdir()).glob(f"{STAGED_PREFIX}{owner}-*"):
                    if staged.is_file() and not staged.is_symlink():
                        if apply:
                            staged.unlink(missing_ok=True)
                        count("staged_body_removed")
                if apply and resolved and os.name != "nt":
                    # 11-29: 표시는 잠금을 쥔 채로 지운다. 놓은 뒤에 지우면, 그 사이 같은 이름을 새로 만들어 잠근 살아 있는
                    # 주인의 표시를 지울 수 있다(주인은 소유 표시 없이 업로드를 계속하고, 남은 것은 영영 정리되지 않는다).
                    mark.unlink(missing_ok=True)
                    known.discard(owner)
                    resolved = False  # 이미 지웠다(아래에서 다시 지우지 않는다)
            except OSError as exc:
                resolved = False
                _log.warning("업로드 저널 복구 중 파일 오류: %s", type(exc).__name__)
            finally:
                locks._unlock(handle)
        finally:
            os.close(handle)
        if apply and resolved:  # 윈도우: 열린 파일은 지우지 못하므로 핸들을 닫은 뒤에 지운다
            try:
                mark.unlink(missing_ok=True)
                known.discard(owner)
            except OSError:
                pass
    entries = sorted(root.glob("*.json")) if root.is_dir() else []
    for entry in entries:
        if entry.name[:32] not in known:
            count("entry_without_owner_kept")  # 소유 표시가 없다: 주인이 살아 있는지 알 수 없어 건드리지 않는다

    # 보고만 하는 것: 행도 저널도 없는 파일, 파일 없는 행.
    from sqlmodel import select

    from .models import Document, get_session

    with get_session() as session:
        rows = session.exec(select(Document.file_path, Document.source_file_path)).all()
    referenced = {unicodedata.normalize("NFC", value.replace("\\", "/")) for row in rows for value in row if value}
    journaled = set()
    for entry in entries:
        try:
            record = json.loads(entry.read_text(encoding="utf-8"))
            for value in (str(Path(record["directory"]) / record["file"]) if "file" in record else None,
                          record.get("original"), record.get("staged")):
                if value:
                    journaled.add(unicodedata.normalize("NFC", value.replace("\\", "/")))
        except (OSError, ValueError, KeyError, TypeError):
            pass
    documents = storage / "documents"
    for path in documents.rglob("*") if documents.is_dir() else []:
        if path.is_file() and not path.is_symlink():
            relative = unicodedata.normalize("NFC", path.relative_to(storage.parent).as_posix())
            if relative not in referenced and relative not in journaled:
                count("unreferenced_files")  # 교체된 이전 원본·저널 이전의 잔여 파일: 지우지 않는다
    for file_path, _ in rows:
        target = storage.parent / file_path
        if target.is_relative_to(storage) and not target.exists():
            count("rows_missing_file")  # 행은 있는데 원본이 없다: 고치지 않고 보고만 한다
    if report:
        _log.warning("업로드 저장소 복구%s: %s", "" if apply else "(보고만)",
                     ", ".join(f"{name}={amount}" for name, amount in sorted(report.items())))
    return report


if __name__ == "__main__":
    import sys

    from .api.common import STORAGE

    if sys.argv[1:] not in (["--report"], ["--apply"]):
        raise SystemExit("usage: python -m demo.backend.upload_journal --report | --apply")
    print(json.dumps(recover(STORAGE, apply=sys.argv[1] == "--apply"), ensure_ascii=False, sort_keys=True))
