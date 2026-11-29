"""Serialize application writes across local workers, before reading draft state.

An OS file lock (flock on macOS/Linux, msvcrt byte-range lock on Windows) is
shared by processes using the same database URL and local temp filesystem. Keep
lock files permanently: unlinking one creates distinct lock files for waiters.
This is not a distributed lock for multiple hosts or a replacement for a
database row lock when deploying to a remote database.
"""
from __future__ import annotations

import asyncio
from collections import deque
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from functools import wraps
from hashlib import sha256
import inspect
import os
from pathlib import Path
import tempfile
import time
from uuid import uuid4

from . import models

_held = ContextVar("application_write_locks", default=frozenset())
#: 신청 쓰기 잠금을 기다리는 비동기 요청의 줄(이 프로세스, 잠금 키별, 도착 순서). 이벤트 루프 스레드에서만 만진다.
_waiting: dict = {}

if os.name == "nt":
    import msvcrt

    def _try_lock(fd: int) -> bool:
        """Take the exclusive lock without waiting. False if another handle holds it."""
        # Lock the first byte; Windows allows locking past end of file.
        os.lseek(fd, 0, os.SEEK_SET)
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        except OSError:
            return False
        return True

    def _unlock(fd: int) -> None:
        # Windows releases locks of a closed handle only eventually; unlock first.
        os.lseek(fd, 0, os.SEEK_SET)
        try:
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        except OSError:
            pass

    def _lock_blocking(fd: int) -> None:
        # msvcrt.LK_LOCK gives up after ~10 seconds, so poll instead.
        while not _try_lock(fd):
            time.sleep(0.01)

    def _user_tag() -> str:
        import getpass

        try:
            user = getpass.getuser()
        except Exception:  # no USERNAME etc.; %TEMP% is per user anyway
            user = "user"
        return "win-" + sha256(user.encode("utf-8")).hexdigest()[:12]
else:
    import fcntl

    def _try_lock(fd: int) -> bool:
        """Take the exclusive lock without waiting. False if another descriptor holds it."""
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        return True

    def _unlock(fd: int) -> None:
        # flock is released by os.close (also on exceptions/process termination).
        pass

    def _lock_blocking(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_EX)

    def _user_tag() -> str:
        return str(os.getuid())


def _key(application_id: int) -> str:
    url = models.engine.url
    # Canonicalize SQLite path aliases so workers agree on the same lock file.
    database = str(Path(url.database).resolve()) if url.drivername.startswith("sqlite") and url.database not in (None, ":memory:") else str(url)
    return sha256(database.encode()).hexdigest() + f"-{application_id}"


def _open(key: str) -> int:
    root = Path(tempfile.gettempdir()) / f"jeonbuk-application-writes-{_user_tag()}"
    root.mkdir(mode=0o700, exist_ok=True)
    return os.open(root / key, os.O_CREAT | os.O_RDWR, 0o600)


# ----------------------------------------------------------------------------------- 11-29: 여러 프로세스에 걸친 도착 순서
# 시험: tests/test_application_write_order.py (두 저장소, CI 필수; 다른 프로세스의 대기자·죽은 대기자 포함).
#
# 같은 신청의 쓰기를 기다리는 요청이 서로 다른 서버 프로세스(uvicorn worker 여러 개)에 있으면, 전에는 OS 파일 잠금을 먼저
# 시도한 쪽이 받았다(도착 순서와 무관). 한 프로세스가 업로드를 읽는 동안 다른 프로세스에 먼저 도착한 업로드와 이 프로세스에
# 나중에 도착한 업로드가 함께 기다리면, 나중 업로드가 먼저 저장되고 먼저 온 업로드가 그 뒤에 덮어썼다(실제 서버 2개에서
# 재현). 그래서 기다리는 요청은 신청 키마다 둔 '줄' 폴더에 도착 표시를 남기고, 자기보다 먼저 도착한 살아 있는 표시가 없을
# 때만 잠금을 시도한다.
# - 표시 이름 = 도착 시각(단조 시계: 같은 호스트의 모든 프로세스가 같은 시계를 본다) + 프로세스 번호 + 임의값. 이름순 = 도착순.
# - 표시는 그 요청이 OS 파일 잠금으로 쥐고 있다. 잠금을 잡을 수 있는 표시 = 그 요청의 프로세스가 죽었다 → 다음 요청이
#   지우고 지나간다(강제 종료가 줄을 막지 않는다). 잠근 뒤에 이름을 붙이므로, 만드는 중인 표시를 죽은 것으로 보지 않는다.
# - 잠금을 받으면 표시를 지운다(기다리는 요청만 줄에 있다). 취소된 요청도 표시를 지우고 떠난다.
# 이 프로세스 안의 순서는 위의 줄(_waiting)이 그대로 정한다(표시도 그 순서로 생긴다). 여러 호스트에 걸친 순서는 다루지 않는다.


def _line(key: str) -> Path:
    line = Path(tempfile.gettempdir()) / f"jeonbuk-application-writes-{_user_tag()}" / f"{key}.line"
    line.mkdir(mode=0o700, parents=True, exist_ok=True)
    return line


def _join_line(key: str) -> tuple[Path, int]:
    """줄에 선다: 도착 표시를 만들어 잠근 뒤 이름을 붙인다. (표시 경로, 잠금을 쥔 핸들)."""
    line = _line(key)
    name = f"{time.monotonic_ns():020d}-{os.getpid()}-{uuid4().hex[:12]}"
    # 윈도우는 열린 파일의 이름을 바꾸거나 지울 수 없다: 바로 제 이름으로 만든다(잠그기 전의 표시를 남이 지울 수도 없다).
    partial = line / (name if os.name == "nt" else f".{name}")
    fd = os.open(partial, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)
    try:
        if not _try_lock(fd):
            raise RuntimeError("a fresh arrival mark could not be locked")
        if partial.name != name:
            os.replace(partial, line / name)
    except BaseException:
        os.close(fd)
        partial.unlink(missing_ok=True)
        raise
    return line / name, fd


def _first_in_line(mark: Path) -> bool:
    """``mark``보다 먼저 도착한 요청 가운데 살아 있는 것이 없는가. 프로세스가 죽은 요청의 표시는 지운다."""
    try:
        names = sorted(os.listdir(mark.parent))
    except FileNotFoundError:
        return True  # 줄 폴더가 지워졌다(임시 폴더 청소): 지킬 순서가 남아 있지 않다
    for name in names:
        if name.startswith("."):
            continue  # 아직 잠그기 전(이름을 붙이는 중)
        if name >= mark.name:
            return True
        other = mark.parent / name
        try:
            fd = os.open(other, os.O_RDWR)
        except FileNotFoundError:
            continue
        try:
            alive = not _try_lock(fd)
            if not alive:
                _unlock(fd)
        finally:
            os.close(fd)
        if alive:
            return False
        try:
            other.unlink()  # 쥔 프로세스가 없다(죽었다): 이름은 다시 쓰이지 않으므로 살아 있는 표시를 지울 일은 없다
        except OSError:
            pass
    return True


def _leave_line(mark: Path | None, fd: int | None) -> None:
    if mark is None or fd is None:
        return
    _unlock(fd)
    os.close(fd)  # 닫은 뒤에 지운다(윈도우는 열린 파일을 지우지 못한다). 그 사이 남이 먼저 지워도 된다.
    try:
        mark.unlink()
    except OSError:
        pass


@contextmanager
def application_write(application_id: int):
    if models._session_bind.get() is not None:
        # An outer SQLite writer already serializes this service composition.
        # Never acquire a file guard in DB -> file order.
        yield
        return
    key = _key(application_id)
    if key in _held.get():
        yield
        return
    fd = _open(key)
    token = None
    mark = mark_fd = None
    try:
        # 11-29: 다른 프로세스에 먼저 도착한 요청이 있으면 그 뒤에 선다(_join_line).
        mark, mark_fd = _join_line(key)
        while not (_first_in_line(mark) and _try_lock(fd)):
            time.sleep(0.01)
        _leave_line(mark, mark_fd)
        mark = None
        token = _held.set(_held.get() | {key})
        yield
    finally:
        _leave_line(mark, mark_fd)
        if token is not None:
            _held.reset(token)
            _unlock(fd)
        os.close(fd)  # Also releases the lock on exceptions/process termination.


@asynccontextmanager
async def application_write_async(application_id: int):
    if models._session_bind.get() is not None:
        # An outer SQLite writer already serializes this service composition.
        # Never acquire a file guard in DB -> file order.
        yield
        return
    key = _key(application_id)
    if key in _held.get():
        yield
        return
    fd = _open(key)
    token = None
    # 11-28: 이 프로세스 안에서는 도착한 순서대로 잠금을 받는다. 전에는 기다리는 요청들이 각자 10ms마다 잠금을 시도해
    # 먼저 시도한 쪽이 받았다 — 같은 신청에 두 요청이 함께 기다리면 나중에 온 요청이 먼저 처리되고 먼저 온 요청이 그 뒤에
    # 덮어쓸 수 있었다. 11-29: 여러 서버 프로세스 사이에서도 도착한 순서대로 받는다(_join_line).
    queue = _waiting.setdefault(key, deque())
    turn = object()
    queue.append(turn)
    mark = mark_fd = None
    try:
        mark, mark_fd = _join_line(key)
        while queue[0] is not turn or not _first_in_line(mark) or not _try_lock(fd):
            await asyncio.sleep(.01)
        _leave_line(mark, mark_fd)
        mark = None
        token = _held.set(_held.get() | {key})
        yield
    finally:
        _leave_line(mark, mark_fd)
        queue.remove(turn)
        if not queue:
            _waiting.pop(key, None)
        if token is not None:
            _held.reset(token)
            _unlock(fd)
        os.close(fd)


def serialized_application_write(handler):
    """Protect HTTP and direct service calls, including keyword/nested calls."""
    signature = inspect.signature(handler)
    first_parameter = next(iter(signature.parameters))

    def identifier(args, kwargs):
        value = signature.bind(*args, **kwargs).arguments[first_parameter]
        return value.id if isinstance(value, models.Application) else value

    if inspect.iscoroutinefunction(handler):
        @wraps(handler)
        async def asynchronous(*args, **kwargs):
            async with application_write_async(identifier(args, kwargs)):
                return await handler(*args, **kwargs)
        return asynchronous

    @wraps(handler)
    def synchronous(*args, **kwargs):
        with application_write(identifier(args, kwargs)):
            return handler(*args, **kwargs)
    return synchronous
