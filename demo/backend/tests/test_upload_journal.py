"""11-28 업로드 저널·복구: 서버 강제 종료가 남긴 업로드·삭제 잔여물은 근거를 확인한 것만 정리한다 (가상 자료만).

수정 전: 판독 중에 서버가 강제 종료되면 행 없는 원본 파일이 저장소에 남았고, 그것이 '죽은 업로드'인지 '다른 프로세스가
처리 중인 업로드'인지 '교체된 이전 원본'인지 구분할 근거가 없어 지울 수 없었다. 삭제 중에 강제 종료되면 행은 있는데
파일은 임시 이름으로 남았다.
"""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from uuid import uuid4

import pytest
from sqlmodel import select

from demo.backend import application_writes, models, upload_journal
from demo.backend.api import common
from demo.backend.tests.test_portal_uploads import client, new_app  # noqa: F401 - fixture

SLOT = "resident_abstract"
REPO = Path(__file__).resolve().parents[3]


def _number(aid):
    with models.get_session() as session:
        return session.get(models.Application, aid).application_no


def _dead_owner():
    """죽은 서버 프로세스의 소유 표시(잠금을 쥔 프로세스가 없다)."""
    instance = uuid4().hex
    owners = upload_journal.journal_root(common.STORAGE) / "owners"
    owners.mkdir(parents=True, exist_ok=True)
    (owners / f"{instance}.lock").touch()
    return instance


def _entry(instance, aid, *, name="FAKE-upload.pdf", content=b"%PDF-SYNTHETIC", directory=None, make_file=True):
    """그 프로세스가 남긴 끝나지 않은 업로드: 저널 항목 + 저장소의 판 폴더와 파일."""
    directory = directory or common.STORAGE / "documents" / _number(aid) / SLOT / uuid4().hex
    root = upload_journal.journal_root(common.STORAGE)
    entry = root / f"{instance}-{uuid4().hex}.json"
    entry.write_text(json.dumps({"version": 1, "kind": "upload", "database": application_writes._key(aid), "application_id": aid,
                                 "application_no": _number(aid), "slot_key": SLOT,
                                 "directory": os.path.relpath(directory, common.STORAGE.parent), "file": name,
                                 "created": "2026-11-28T00:00:00"}), encoding="utf-8")
    if make_file:
        directory.mkdir(parents=True, exist_ok=True)
        (directory / name).write_bytes(content)
    return entry, directory / name


def _row(aid, path, slot=SLOT):
    with models.get_session() as session:
        row = models.Document(application_id=aid, slot_key=slot, file_path=str(path.relative_to(common.STORAGE.parent)),
                              file_format="pdf", stage1_status="NEEDS_REVIEW")
        session.add(row); session.commit(); session.refresh(row)
        return row.id


def _tree():
    return sorted(str(p.relative_to(common.STORAGE)) for p in common.STORAGE.rglob("*") if p.is_file())


# ================================================================ 강제 종료된 업로드


def test_unfinished_upload_of_a_dead_process_is_removed_and_nothing_else(client):
    aid = new_app(client)
    instance = _dead_owner()
    entry, orphan = _entry(instance, aid)
    older = common.STORAGE / "documents" / _number(aid) / SLOT / uuid4().hex / "FAKE-replaced.pdf"   # 저널 없는 이전 원본
    older.parent.mkdir(parents=True)
    older.write_bytes(b"%PDF-REPLACED")
    kept = common.STORAGE / "documents" / _number(aid) / SLOT / uuid4().hex / "FAKE-current.pdf"     # 행이 가리키는 원본
    kept.parent.mkdir(parents=True)
    kept.write_bytes(b"%PDF-CURRENT")
    _row(aid, kept)

    report = upload_journal.recover(common.STORAGE)

    assert report == {"orphan_removed": 1, "unreferenced_files": 1}
    assert not orphan.exists() and not orphan.parent.exists() and not entry.exists()
    assert older.read_bytes() == b"%PDF-REPLACED" and kept.read_bytes() == b"%PDF-CURRENT"   # 근거 없는 파일은 그대로
    assert not (upload_journal.journal_root(common.STORAGE) / "owners" / f"{instance}.lock").exists()
    assert upload_journal.recover(common.STORAGE) == {"unreferenced_files": 1}                # 다시 돌려도 같다


def test_entry_whose_file_a_row_points_to_never_loses_the_file(client):
    """행이 가리키는 파일은 원본이다(정상 흐름에서는 항목을 커밋 전에 없애므로 이 상태가 생기지 않는다): 항목만 없앤다."""
    aid = new_app(client)
    entry, stored = _entry(_dead_owner(), aid)
    _row(aid, stored)
    assert upload_journal.recover(common.STORAGE) == {"committed_entry_cleared": 1}
    assert stored.read_bytes() == b"%PDF-SYNTHETIC" and not entry.exists()


def test_entry_written_before_anything_was_stored_is_just_cleared(client):
    aid = new_app(client)
    entry, missing = _entry(_dead_owner(), aid, make_file=False)
    assert upload_journal.recover(common.STORAGE) == {"nothing_stored_entry_cleared": 1}
    assert not entry.exists() and not missing.parent.exists()


def test_upload_of_a_live_process_is_never_touched(client):
    aid = new_app(client)
    instance = _dead_owner()
    handle = os.open(upload_journal.journal_root(common.STORAGE) / "owners" / f"{instance}.lock", os.O_RDWR)
    assert application_writes._try_lock(handle)              # 그 프로세스는 살아 있다(잠금을 쥐고 있다)
    try:
        entry, in_flight = _entry(instance, aid)
        assert upload_journal.recover(common.STORAGE) == {"live_owner_skipped": 1}
        assert in_flight.exists() and entry.exists()
    finally:
        os.close(handle)


def test_this_process_never_recovers_its_own_unfinished_uploads(client):
    aid = new_app(client)
    directory = common.STORAGE / "documents" / _number(aid) / SLOT / uuid4().hex
    pending = upload_journal.begin(common.STORAGE, application_id=aid, application_no=_number(aid), slot_key=SLOT,
                                   directory=directory, name="FAKE-reading.pdf")
    directory.mkdir(parents=True)
    pending.path.write_bytes(b"%PDF-READING")
    assert upload_journal.recover(common.STORAGE) == {}
    assert pending.path.exists() and pending.entry.exists()
    upload_journal.discard(pending)
    assert not pending.path.exists() and not directory.exists() and not pending.entry.exists()


def test_orphan_under_a_submitted_application_is_kept(client):
    """제출된 신청의 저장소는 복구도 바꾸지 않는다(다른 서버 프로세스에서 그 사이에 제출된 경우)."""
    aid = new_app(client)
    entry, orphan = _entry(_dead_owner(), aid)
    with models.get_session() as session:
        application = session.get(models.Application, aid)
        application.status = models.STATUS_SUBMITTED
        session.add(application); session.commit()
    before = _tree()
    assert upload_journal.recover(common.STORAGE) == {"kept_for_audit": 1}
    assert _tree() == before and orphan.exists() and entry.exists()


def test_one_unreadable_item_does_not_stop_the_rest(client, monkeypatch):
    aid = new_app(client)
    instance = _dead_owner()
    first, orphan_a = _entry(instance, aid)
    second, orphan_b = _entry(instance, aid)
    real = upload_journal._recover_upload
    calls = []

    def flaky(storage, entry, record, apply):
        calls.append(entry)
        if len(calls) == 1:
            raise OSError("synthetic I/O error")
        return real(storage, entry, record, apply)
    monkeypatch.setattr(upload_journal, "_recover_upload", flaky)
    assert upload_journal.recover(common.STORAGE) == {"kept_for_audit": 1, "orphan_removed": 1}
    assert sorted([orphan_a.exists(), orphan_b.exists()]) == [False, True]


def test_recovery_works_when_the_storage_folder_is_a_symlink(client, tmp_path, monkeypatch):
    aid = new_app(client)
    real = common.STORAGE
    real.mkdir(parents=True, exist_ok=True)
    link = tmp_path / "linked" / "storage"
    link.parent.mkdir()
    link.symlink_to(real, target_is_directory=True)
    monkeypatch.setattr(common, "STORAGE", link)
    entry, orphan = _entry(_dead_owner(), aid)
    assert upload_journal.recover(link) == {"orphan_removed": 1}
    assert not orphan.exists() and not entry.exists()


def test_anything_that_cannot_be_verified_is_kept_for_audit(client):
    aid = new_app(client)
    instance = _dead_owner()
    entry_extra, with_stranger = _entry(instance, aid)
    (with_stranger.parent / "FAKE-unknown.bin").write_bytes(b"?")                     # 판 폴더에 모르는 파일
    outside = common.STORAGE.parent / "FAKE-outside" / "a" / uuid4().hex
    entry_outside, escaped = _entry(instance, aid, directory=outside)                # 저장소 밖을 가리키는 항목
    entry_broken = upload_journal.journal_root(common.STORAGE) / f"{instance}-{uuid4().hex}.json"
    entry_broken.write_text("{not json", encoding="utf-8")                           # 읽을 수 없는 항목
    before = _tree()

    report = upload_journal.recover(common.STORAGE)

    assert report == {"kept_for_audit": 3, "unreferenced_files": 1}
    assert _tree() == before and escaped.exists()
    assert entry_extra.exists() and entry_outside.exists() and entry_broken.exists()  # 항목째 남아 다음에도 보고된다
    assert (upload_journal.journal_root(common.STORAGE) / "owners" / f"{instance}.lock").exists()


def test_entry_written_against_another_database_is_kept(client, tmp_path, monkeypatch):
    """'행이 없다'는 같은 DB에서만 근거다. 저장소는 같고 DB가 다른 서버가 복구를 돌려도 남의 업로드를 지우지 않는다."""
    from sqlmodel import SQLModel, create_engine

    aid = new_app(client)
    entry, stored = _entry(_dead_owner(), aid)
    other = create_engine(f"sqlite:///{tmp_path / 'other.db'}", connect_args={"check_same_thread": False})
    SQLModel.metadata.create_all(other)
    monkeypatch.setattr(models, "engine", other)
    try:
        assert upload_journal.recover(common.STORAGE) == {"kept_for_audit": 1}
        assert stored.exists() and entry.exists()
    finally:
        other.dispose()


def test_entry_of_an_application_missing_from_the_database_is_kept(client):
    aid = new_app(client)
    entry, stored = _entry(_dead_owner(), aid)
    record = json.loads(entry.read_text(encoding="utf-8"))
    record["application_no"] = "FAKE-OTHER-NUMBER"
    entry.write_text(json.dumps(record), encoding="utf-8")
    assert upload_journal.recover(common.STORAGE) == {"kept_for_audit": 1}
    assert stored.exists()


def test_entry_without_an_owner_mark_is_kept(client):
    aid = new_app(client)
    upload_journal.journal_root(common.STORAGE).mkdir(parents=True, exist_ok=True)
    entry, unknown = _entry(uuid4().hex, aid)                                         # 소유 표시가 없다
    assert upload_journal.recover(common.STORAGE) == {"entry_without_owner_kept": 1}
    assert unknown.exists() and entry.exists()


def test_report_only_changes_nothing(client):
    aid = new_app(client)
    entry, orphan = _entry(_dead_owner(), aid)
    assert upload_journal.recover(common.STORAGE, apply=False) == {"orphan_removed": 1}
    assert orphan.exists() and entry.exists()


def test_staged_body_outside_the_storage_is_removed_only_for_a_dead_owner_of_this_storage(client):
    new_app(client)
    dead, unknown = _dead_owner(), uuid4().hex
    temp = Path(tempfile.gettempdir())
    ours = temp / f"{upload_journal.STAGED_PREFIX}{dead}-FAKE1"
    theirs = temp / f"{upload_journal.STAGED_PREFIX}{unknown}-FAKE2"                   # 다른 저장소의 서버 또는 이전 버전
    try:
        ours.write_bytes(b"synthetic body"); theirs.write_bytes(b"synthetic body")
        assert upload_journal.recover(common.STORAGE) == {"staged_body_removed": 1}
        assert not ours.exists() and theirs.exists()
    finally:
        ours.unlink(missing_ok=True); theirs.unlink(missing_ok=True)


def test_row_whose_file_is_missing_is_reported_not_repaired(client):
    aid = new_app(client)
    missing = common.STORAGE / "documents" / _number(aid) / SLOT / uuid4().hex / "FAKE-lost.pdf"
    document = _row(aid, missing)
    assert upload_journal.recover(common.STORAGE) == {"rows_missing_file": 1}
    with models.get_session() as session:
        assert session.get(models.Document, document) is not None


# ================================================================ 삭제 중 강제 종료


def _delete_entry(instance, aid, *, with_row, staged_name=None):
    """삭제가 이름 변경까지 간 상태: 원본은 임시 이름으로 바뀌어 있고, 저널 항목이 원래 경로와 임시 경로를 적고 있다."""
    original = common.STORAGE / "documents" / _number(aid) / SLOT / uuid4().hex / "가상인-FAKE-original.pdf"
    original.parent.mkdir(parents=True)
    staged = original.with_name(staged_name or original.name + ".deleting-" + uuid4().hex)
    staged.write_bytes(b"%PDF-ORIGINAL")
    entry = upload_journal.journal_root(common.STORAGE) / f"{instance}-{uuid4().hex}.json"
    entry.write_text(json.dumps({"version": 1, "kind": "delete", "database": application_writes._key(aid), "application_id": aid,
                                 "application_no": _number(aid), "created": "2026-11-28T00:00:00",
                                 "original": os.path.relpath(original, common.STORAGE.parent),
                                 "staged": os.path.relpath(staged, common.STORAGE.parent)}, ensure_ascii=False), encoding="utf-8")
    return entry, original, staged, (_row(aid, original) if with_row else None)


@pytest.mark.parametrize("staged_name", [None, ".0123456789abcdef0123456789abcdef.pending-delete"])
def test_deletion_killed_before_commit_restores_the_file_under_its_row(client, staged_name):
    """이름만 바뀌고 행 삭제는 롤백된 상태: 행은 있는데 파일이 없다 → 원래 이름으로 되돌린다(두 저장소의 임시 이름 모두)."""
    aid = new_app(client)
    entry, original, staged, _ = _delete_entry(_dead_owner(), aid, with_row=True, staged_name=staged_name)
    assert upload_journal.recover(common.STORAGE, apply=False) == {"deletion_rolled_back_file_restored": 1, "rows_missing_file": 1}
    assert staged.exists() and not original.exists()
    assert upload_journal.recover(common.STORAGE) == {"deletion_rolled_back_file_restored": 1}
    assert original.read_bytes() == b"%PDF-ORIGINAL" and not staged.exists() and not entry.exists()
    assert upload_journal.recover(common.STORAGE) == {}


def test_deletion_killed_after_commit_removes_the_leftover(client):
    aid = new_app(client)
    entry, original, staged, _ = _delete_entry(_dead_owner(), aid, with_row=False)
    assert upload_journal.recover(common.STORAGE) == {"deleted_file_removed": 1}
    assert not staged.exists() and not original.exists() and not entry.exists()


def test_deletion_that_finished_or_was_undone_leaves_only_an_entry_to_clear(client):
    aid = new_app(client)
    entry, original, staged, _ = _delete_entry(_dead_owner(), aid, with_row=False)
    staged.unlink()
    assert upload_journal.recover(common.STORAGE) == {"delete_entry_cleared": 1}
    assert not entry.exists()


def test_deletion_leftover_is_matched_to_its_row_across_unicode_forms(client):
    """파일 시스템이 이름을 다른 정규형으로 돌려줘도(한글 자모 분해) 행이 가리키는 파일로 본다: 지우지 않고 되돌린다."""
    import unicodedata

    aid = new_app(client)
    entry, original, staged, document = _delete_entry(_dead_owner(), aid, with_row=True)
    record = json.loads(entry.read_text(encoding="utf-8"))
    record["original"] = unicodedata.normalize("NFD", record["original"])      # 항목은 분해형, 행은 조합형
    entry.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
    assert record["original"] != os.path.relpath(original, common.STORAGE.parent)
    assert upload_journal.recover(common.STORAGE) == {"deletion_rolled_back_file_restored": 1}
    assert not staged.exists() and len([p for p in original.parent.iterdir()]) == 1
    # 이름을 바이트 그대로 다루는 파일 시스템(Linux)에서도 행에 저장된 표기 그대로 되돌아와야 한다(항목의 표기가 아니라).
    assert [p.name for p in original.parent.iterdir()] == [original.name] or os.path.exists(original)
    assert upload_journal.recover(common.STORAGE) == {}             # 행이 가리키는 파일이 있다: 더 보고할 것이 없다


def test_deletion_leftover_of_a_live_process_or_a_submitted_application_or_another_database_is_kept(client, tmp_path, monkeypatch):
    from sqlmodel import SQLModel, create_engine

    aid = new_app(client)
    instance = _dead_owner()
    handle = os.open(upload_journal.journal_root(common.STORAGE) / "owners" / f"{instance}.lock", os.O_RDWR)
    assert application_writes._try_lock(handle)                    # 삭제를 진행 중인 프로세스가 살아 있다
    try:
        entry, original, staged, _ = _delete_entry(instance, aid, with_row=True)
        assert upload_journal.recover(common.STORAGE) == {"live_owner_skipped": 1, "rows_missing_file": 1}
        assert staged.exists() and entry.exists()
    finally:
        os.close(handle)
    committed, _, leftover, _ = _delete_entry(_dead_owner(), aid, with_row=False)
    with models.get_session() as session:                          # 그 사이 제출됐다: 남은 파일도 지우지 않는다
        application = session.get(models.Application, aid)
        application.status = models.STATUS_SUBMITTED
        session.add(application); session.commit()
    report = upload_journal.recover(common.STORAGE)
    assert report["kept_for_audit"] == 1 and report["deletion_rolled_back_file_restored"] == 1   # 되돌리기는 제출 뒤에도 한다
    assert leftover.exists() and committed.exists() and original.exists()
    other = create_engine(f"sqlite:///{tmp_path / 'other.db'}", connect_args={"check_same_thread": False})
    SQLModel.metadata.create_all(other)
    monkeypatch.setattr(models, "engine", other)                   # 다른 DB를 보는 서버: '행이 없다'가 근거가 되지 않는다
    try:
        assert upload_journal.recover(common.STORAGE).get("deleted_file_removed") is None and leftover.exists()
    finally:
        other.dispose()


def test_leftover_without_a_journal_entry_is_only_reported(client):
    """저널 이전의 삭제 잔여 파일: 지우지도 되돌리지도 않는다."""
    aid = new_app(client)
    stray = common.STORAGE / "documents" / _number(aid) / SLOT / uuid4().hex / ("FAKE.pdf.deleting-" + uuid4().hex)
    stray.parent.mkdir(parents=True)
    stray.write_bytes(b"?")
    assert upload_journal.recover(common.STORAGE) == {"unreferenced_files": 1}
    assert stray.exists()


_KILLED_DELETE = (
    "import os, sys\n"
    "from pathlib import Path\n"
    "from sqlmodel import create_engine\n"
    "from demo.backend import models\n"
    "from demo.backend.api import common, documents\n"
    "models.engine = create_engine('sqlite:///' + sys.argv[1], connect_args={'check_same_thread': False})\n"
    "storage = Path(sys.argv[2])\n"
    "common.STORAGE = documents.STORAGE = storage; documents.DOCUMENTS = storage / 'documents'\n"
    "if sys.argv[5] == 'before-commit':\n"
    "    staging = documents.stage_file_deletion\n"
    "    def die_after_rename(original, staged):\n"
    "        staging(original, staged); os._exit(9)\n"
    "    documents.stage_file_deletion = die_after_rename\n"
    "    if hasattr(documents, 'session_transaction') and False: pass\n"
    "else:\n"
    "    unlink = Path.unlink\n"
    "    def die_instead_of_unlinking(self, *args, **kwargs):\n"
    "        if '.deleting-' in self.name or self.name.endswith('.pending-delete'): os._exit(9)\n"
    "        return unlink(self, *args, **kwargs)\n"
    "    Path.unlink = die_instead_of_unlinking\n"
    "from demo.backend.tests.security_support import document_delete_request\n"
    "documents.delete_document(int(sys.argv[3]), int(sys.argv[4]), request=document_delete_request(int(sys.argv[4])))\n")


@pytest.mark.parametrize("moment, outcome", [("before-commit", "deletion_rolled_back_file_restored"),
                                             ("after-commit", "deleted_file_removed")])
def test_real_delete_route_killed_midway_is_recovered(client, moment, outcome):
    """이 저장소의 실제 삭제 경로를 다른 프로세스에서 돌리다가 그 프로세스를 죽인다(이름 변경 직후 / 커밋 뒤 파일 삭제 직전).

    커밋 전에 죽으면: 행이 남고, 복구가 파일을 원래 이름으로 되돌린다. 커밋 뒤에 죽으면: 행이 없고, 복구가 남은 파일을 지운다.
    """
    aid = new_app(client)
    original = common.STORAGE / "documents" / _number(aid) / SLOT / uuid4().hex / "가상인-FAKE-original.pdf"
    original.parent.mkdir(parents=True)
    original.write_bytes(b"%PDF-ORIGINAL")
    document = _row(aid, original)
    killed = subprocess.run([sys.executable, "-B", "-c", _KILLED_DELETE, models.engine.url.database, str(common.STORAGE),
                             str(aid), str(document), moment], cwd=REPO, capture_output=True, text=True, timeout=120)
    assert killed.returncode == 9, killed.stderr[-2000:]
    leftovers = [p for p in original.parent.iterdir()]
    assert len(leftovers) == 1 and leftovers[0].name != original.name          # 임시 이름의 파일만 남아 있다
    with models.get_session() as session:
        assert (session.get(models.Document, document) is not None) == (moment == "before-commit")
    assert upload_journal.recover(common.STORAGE).get(outcome) == 1
    if moment == "before-commit":
        assert original.read_bytes() == b"%PDF-ORIGINAL" and [p.name for p in original.parent.iterdir()] == [original.name]
    else:
        assert not leftovers[0].exists()
    again = upload_journal.recover(common.STORAGE)
    assert "kept_for_audit" not in again and "rows_missing_file" not in again


# ================================================================ 실제 프로세스 종료


def test_recovery_after_a_process_really_dies(client):
    """다른 프로세스가 업로드를 시작한 채(저널 항목·파일·임시 본문) 종료된다. 잠금은 OS가 풀고, 복구가 그 잔여물만 지운다."""
    aid = new_app(client)
    directory = common.STORAGE / "documents" / _number(aid) / SLOT / uuid4().hex
    script = (
        "import os, sys, tempfile\n"
        "from pathlib import Path\n"
        "from sqlmodel import create_engine\n"
        "from demo.backend import models, upload_journal\n"
        "models.engine = create_engine('sqlite:///' + sys.argv[5])   # 같은 DB를 쓰는 다른 서버 프로세스\n"
        "storage, directory = Path(sys.argv[1]), Path(sys.argv[2])\n"
        "descriptor, staged = tempfile.mkstemp(prefix=upload_journal.staged_prefix(storage))\n"
        "os.write(descriptor, b'synthetic body')\n"
        "pending = upload_journal.begin(storage, application_id=int(sys.argv[3]), application_no=sys.argv[4],\n"
        "                               slot_key='resident_abstract', directory=directory, name='FAKE-killed.pdf')\n"
        "directory.mkdir(parents=True)\n"
        "pending.path.write_bytes(b'%PDF-KILLED')\n"
        "print(staged, flush=True)\n"
        "sys.stdin.read()\n")
    other = subprocess.Popen([sys.executable, "-B", "-c", script, str(common.STORAGE), str(directory), str(aid), _number(aid),
                              models.engine.url.database],
                             cwd=REPO, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        from demo.backend.tests.isolation_jobs import line_from

        staged = Path(line_from(other, 60))
        assert (directory / "FAKE-killed.pdf").exists() and staged.exists()
        assert upload_journal.recover(common.STORAGE) == {"live_owner_skipped": 1}    # 살아 있는 동안에는 건드리지 않는다
        assert (directory / "FAKE-killed.pdf").exists() and staged.exists()
        other.kill()
        other.wait(5)
        assert upload_journal.recover(common.STORAGE) == {"orphan_removed": 1, "staged_body_removed": 1}
        assert not directory.exists() and not staged.exists()
    finally:
        if other.poll() is None:
            other.kill()


def test_entry_is_gone_before_the_row_commits(client, monkeypatch):
    """항목은 행을 커밋하기 직전에 없앤다: '항목이 남아 있다 = 행이 커밋된 적 없다'.

    커밋 뒤에 없애면, 그 사이에 죽은 업로드를 신청자가 다른 서버 프로세스에서 다시 올려 교체한 뒤 복구가 이전 원본을
    (행이 없다는 이유로) 지울 수 있다."""
    import pymupdf

    with pymupdf.open() as document:
        document.new_page().insert_text((40, 50), "SYNTHETIC", fontname="korea")
        content = document.tobytes()
    aid = new_app(client)
    root = upload_journal.journal_root(common.STORAGE)
    seen = []
    settle = upload_journal.settle

    def watching(pending):
        with models.Session(models.engine) as outside:        # 다른 연결에서 본 DB: 아직 커밋되지 않았다
            rows = outside.exec(select(models.Document).where(models.Document.application_id == aid)).all()
        settle(pending)
        seen.append((len(rows), len(list(root.glob("*.json")))))
    monkeypatch.setattr(upload_journal, "settle", watching)
    response = client.post(f"/api/applications/{aid}/documents", data={"slot_key": SLOT},
                           files={"file": ("FAKE-upload.pdf", content, "application/pdf")})
    assert response.status_code == 200 and seen == [(0, 0)]


def test_upload_that_cannot_clear_its_entry_is_not_stored(client, monkeypatch):
    import pymupdf

    with pymupdf.open() as document:
        document.new_page().insert_text((40, 50), "SYNTHETIC", fontname="korea")
        content = document.tobytes()
    aid = new_app(client)

    def failing(pending):
        raise OSError("synthetic: journal entry cannot be removed")
    monkeypatch.setattr(upload_journal, "settle", failing)
    with pytest.raises(OSError):
        client.post(f"/api/applications/{aid}/documents", data={"slot_key": SLOT},
                    files={"file": ("FAKE-upload.pdf", content, "application/pdf")})
    with models.get_session() as session:
        assert session.exec(select(models.Document).where(models.Document.application_id == aid)).all() == []
    assert _tree() == []                                       # 행도 파일도 없다(되돌려졌다)


def test_upload_route_leaves_no_entry_after_success_or_failure(client, monkeypatch):
    from demo.backend.api import documents
    import pymupdf

    with pymupdf.open() as document:
        document.new_page().insert_text((40, 50), "SYNTHETIC", fontname="korea")
        content = document.tobytes()
    aid = new_app(client)
    root = upload_journal.journal_root(common.STORAGE)

    def post():
        return client.post(f"/api/applications/{aid}/documents", data={"slot_key": SLOT},
                           files={"file": ("FAKE-upload.pdf", content, "application/pdf")})
    assert post().status_code == 200 and list(root.glob("*.json")) == []

    def broken(*args, **kwargs):
        raise RuntimeError("synthetic assessment failure")
    monkeypatch.setattr(documents, "assess_upload", broken)
    with pytest.raises(RuntimeError):
        post()
    assert list(root.glob("*.json")) == []                                             # 실패한 업로드: 파일도 항목도 없다
    with models.get_session() as session:
        rows = session.exec(select(models.Document).where(models.Document.application_id == aid)).all()
    assert len(rows) == 1 and upload_journal.recover(common.STORAGE) == {}


# ================================================================ 11-29: 독립 리뷰가 재현한 복구 경합 (가상 자료만)


def test_recovery_skips_an_owner_mark_that_was_replaced_by_its_live_owner(client, monkeypatch):
    """복구 R2가 소유 표시를 연 뒤, 다른 복구 R1이 그 표시를 지우고 주인(살아 있는 서버 P)이 같은 이름으로 새 표시를 만들어
    잠근다. R2가 잠근 것은 옛 파일이라 잠금이 잡힌다.
    수정 전: R2가 P를 죽은 것으로 보고 P가 지금 처리 중인 업로드 파일과 항목을 지웠다(P는 그 사실을 모른 채 저장할 수 있다)."""
    aid = new_app(client)
    owner = _dead_owner()
    mark = upload_journal.journal_root(common.STORAGE) / "owners" / f"{owner}.lock"
    old_inode = mark.stat().st_ino
    live = {}
    real = application_writes._try_lock

    def replaced_meanwhile(handle):
        if not live and os.fstat(handle).st_ino == old_inode:
            mark.unlink()                                             # R1이 지웠고
            live["handle"] = os.open(mark, os.O_CREAT | os.O_RDWR, 0o600)  # P가 새 표시를 만들어 쥐었다
            assert real(live["handle"])
            live["entry"], live["file"] = _entry(owner, aid, name="FAKE-inflight.pdf")  # P가 업로드를 처리 중이다
        return real(handle)
    monkeypatch.setattr(application_writes, "_try_lock", replaced_meanwhile)
    try:
        report = upload_journal.recover(common.STORAGE)
    finally:
        monkeypatch.setattr(application_writes, "_try_lock", real)
    try:
        assert report.get("owner_mark_replaced_skipped") == 1 and "orphan_removed" not in report
        assert live["file"].read_bytes() == b"%PDF-SYNTHETIC" and live["entry"].exists() and mark.exists()
    finally:
        os.close(live["handle"])


def test_owner_mark_briefly_held_by_a_recovery_does_not_fail_the_upload(client, tmp_path):
    """다른 프로세스의 복구가 이 프로세스가 만들 표시를 잠깐 잡고 있다(잠근 채로 지우고 놓는다).
    수정 전: 그 순간의 업로드가 RuntimeError(500)로 실패했다."""
    import threading

    storage = tmp_path / "other-storage"
    storage.mkdir()
    owners = upload_journal.journal_root(storage) / "owners"
    owners.mkdir(parents=True)
    mark = owners / f"{upload_journal.instance()}.lock"
    held = os.open(mark, os.O_CREAT | os.O_RDWR, 0o600)
    assert application_writes._try_lock(held)

    def recovery_finishes():
        mark.unlink()
        os.close(held)
    threading.Timer(.2, recovery_finishes).start()
    assert upload_journal._own(storage) == upload_journal.journal_root(storage)
    probe = os.open(mark, os.O_RDWR)
    try:
        assert not application_writes._try_lock(probe)           # 이 프로세스가 새 표시를 쥐고 있다
    finally:
        os.close(probe)


def test_recovery_leaves_an_application_that_another_process_is_writing(client):
    """다른 서버 프로세스가 그 신청의 쓰기 잠금을 쥐고 있다(제출·업로드 중). 판단과 정리는 그 잠금 안에서만 한다.
    수정 전: 잠금 없이 '초안'을 확인하고 지워서, 그 사이 커밋된 제출의 저장소를 바꿀 수 있었다."""
    aid = new_app(client)
    entry, orphan = _entry(_dead_owner(), aid)
    held = application_writes._open(application_writes._key(aid))
    assert application_writes._try_lock(held)
    try:
        assert upload_journal.recover(common.STORAGE) == {"application_busy_kept": 1}
        assert orphan.exists() and entry.exists()
    finally:
        application_writes._unlock(held)
        os.close(held)
    assert upload_journal.recover(common.STORAGE) == {"orphan_removed": 1}   # 다음 복구가 정리한다(소유 표시가 남아 있다)
    assert not orphan.exists() and not entry.exists()


def test_entry_whose_path_climbs_into_another_upload_folder_is_kept(client):
    """항목의 경로에 '..'가 있어 문자열은 다르지만 해석하면 행이 가리키는 판 폴더의 파일이다(손상된 항목).
    수정 전: 행 비교는 항목의 문자열로 해서 '행 없음'으로 보고, 행이 가리키는 원본을 지웠다."""
    aid = new_app(client)
    committed = common.STORAGE / "documents" / _number(aid) / SLOT / uuid4().hex
    committed.mkdir(parents=True)
    (committed / "FAKE-upload.pdf").write_bytes(b"%PDF-COMMITTED")
    _row(aid, committed / "FAKE-upload.pdf")
    entry, _ = _entry(_dead_owner(), aid, directory=committed, make_file=False)
    record = json.loads(entry.read_text(encoding="utf-8"))
    number = _number(aid)                                                 # 해석하면 행이 가리키는 판 폴더 그대로
    record["directory"] = record["directory"].replace(f"/{number}/", f"/{number}/../{number}/", 1)
    entry.write_text(json.dumps(record), encoding="utf-8")
    report = upload_journal.recover(common.STORAGE)
    assert report.get("kept_for_audit") == 1 and "orphan_removed" not in report
    assert (committed / "FAKE-upload.pdf").read_bytes() == b"%PDF-COMMITTED"


def test_discard_never_deletes_a_file_that_a_row_points_to(client):
    """'저장하지 못함'으로 정리하려는 업로드의 파일을 행이 가리킨다(커밋 뒤의 정리 예외 등).
    수정 전: discard가 행이 가리키는 원본을 지웠다(행만 남고 파일이 없다)."""
    aid = new_app(client)
    directory = common.STORAGE / "documents" / _number(aid) / SLOT / uuid4().hex
    pending = upload_journal.begin(common.STORAGE, application_id=aid, application_no=_number(aid), slot_key=SLOT,
                                   directory=directory, name="FAKE-upload.pdf")
    directory.mkdir(parents=True)
    pending.path.write_bytes(b"%PDF-COMMITTED")
    upload_journal.settle(pending)
    _row(aid, pending.path)
    upload_journal.discard(pending)
    assert pending.path.read_bytes() == b"%PDF-COMMITTED"
    assert upload_journal.recover(common.STORAGE) == {}
