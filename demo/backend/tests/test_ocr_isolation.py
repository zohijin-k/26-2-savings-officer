"""11-28 판독 실행 격리: 올린 파일을 여는 판독은 전용 작업 프로세스에서 돌고, 취소·시한 초과 때 실제로 멈춘다 (가상 입력만).

수정 전: 판독은 서버 프로세스의 스레드에서 돌았다. PyMuPDF가 GIL을 쥔 채 한 쪽을 렌더링하는 동안(복잡한 쪽 26초) 그
프로세스의 이벤트 루프가 멈췄고, 시작한 판독은 요청이 취소돼도 끝까지 돌았다.
여기서는 실제 작업 프로세스를 띄워 실행 모델을 확인한다(실제 OCR 없음): 루프 응답성, 실행 중 취소, 강제 시한, 작업
프로세스 비정상 종료, 호스트 전체 동시 실행 상한, 연결 끊김, 서버가 죽었을 때 작업 프로세스가 남지 않는 것.
"""
import asyncio
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pymupdf
import pytest
from sqlmodel import select

from demo.backend import application_writes, models, ocr_gate, upload_journal
from demo.backend.api import common, documents
from demo.backend.ocr import isolated_reader
from demo.backend.tests import isolation_jobs as jobs
from demo.backend.tests.test_portal_uploads import client, new_app  # noqa: F401 - fixture

SLOT = "resident_abstract"
REPO = Path(__file__).resolve().parents[3]


@pytest.fixture(autouse=True)
def own_host_slots(monkeypatch, tmp_path):
    """호스트 전체 판독 자리의 잠금 파일을 이 시험만의 폴더에 둔다(같은 기기에서 도는 서버와 서로 막지 않는다)."""
    monkeypatch.setattr(ocr_gate._host, "directory", tmp_path / "host-read-slots")


@pytest.fixture
def isolation(monkeypatch):
    """실제 작업 프로세스를 띄운다(모델은 불러오지 않는다). 끝나면 종료하고 자리가 모두 비었는지 확인한다."""
    monkeypatch.setenv(ocr_gate.ISOLATION_ENV, "process")
    monkeypatch.setenv("ENGINE_V2_OCR", "off")
    ocr_gate.shutdown()
    assert ocr_gate.start_isolation(preload=False) == "process"
    try:
        yield
    finally:
        ocr_gate.stop_isolation()
        deadline = time.monotonic() + 5
        while ocr_gate.admitted() and time.monotonic() < deadline:
            time.sleep(.01)
        assert ocr_gate.admitted() == 0 and not ocr_gate.isolated()


def _until(predicate, seconds=15):
    """조건이 참이 될 때까지 기다린다. 시한 안에 참이 되지 않으면 실패(멈춰 서지 않는다)."""
    deadline = time.monotonic() + seconds
    while not predicate():
        assert time.monotonic() < deadline, "condition was not reached in time"
        time.sleep(.01)


async def _reading(seconds=15):
    # The outer gate can be active while journal fsync/setup still precedes
    # dispatch. Cancellation tests require a job assigned to the worker.
    deadline = time.monotonic() + seconds
    while ocr_gate.status()["worker"] != "reading":
        assert time.monotonic() < deadline, "the read did not start in time"
        await asyncio.sleep(.01)


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def _gone(pid: int, seconds: float = 5) -> bool:
    deadline = time.monotonic() + seconds
    while _alive(pid) and time.monotonic() < deadline:
        time.sleep(.02)
    return not _alive(pid)


async def _gap_while(work):
    """``work``를 기다리는 동안 이벤트 루프가 돌지 못한 가장 긴 시간."""
    gaps, last, stop = [0.0], time.monotonic(), False

    async def ticker():
        nonlocal last
        while not stop:
            await asyncio.sleep(.01)
            now = time.monotonic(); gaps.append(now - last); last = now
    tick = asyncio.create_task(ticker())
    result = await work
    stop = True
    await tick
    return result, max(gaps)


def _gil_hold():
    """GIL을 약 2초 쥐는 호출의 크기와 그 시간(이 기기에서 잰 값). 짧은 흔들림(수백 ms)에 판정이 뒤집히지 않게 길게 잡는다."""
    started = time.monotonic()
    jobs.hold_gil(20_000_000)
    count = int(20_000_000 * 2.0 / max(time.monotonic() - started, .01))
    started = time.monotonic()
    jobs.hold_gil(count)
    return count, time.monotonic() - started


# ================================================================ 실행 모델


def test_without_isolation_a_call_that_holds_the_gil_stops_the_event_loop():
    """대조(수정 전 동작): 격리가 없으면 판독 스레드의 GIL 구간만큼 루프가 멈춘다."""
    count, held = _gil_hold()

    async def exercise():
        with ocr_gate.reserve() as ticket:
            return await _gap_while(ticket.run(ocr_gate.run_isolated, jobs.hold_gil, count))
    worker, gap = asyncio.run(exercise())
    assert worker == os.getpid() and not ocr_gate.isolated()
    assert gap > held * .5, (gap, held)                      # 루프가 그 호출 시간(약 2초)의 절반 이상 멈췄다


def test_isolated_read_runs_in_another_process_and_the_loop_keeps_running(isolation):
    count, held = _gil_hold()

    async def exercise():
        with ocr_gate.reserve() as ticket:
            return await _gap_while(ticket.run(ocr_gate.run_isolated, jobs.hold_gil, count))
    worker, gap = asyncio.run(exercise())
    assert worker != os.getpid() and _alive(worker)          # 작업 프로세스에서 돌았고, 그 프로세스는 다음 작업을 기다린다
    assert gap < held * .5, (gap, held)                      # 약 2초짜리 호출 동안 루프가 1초도 멈추지 않았다
    assert ocr_gate.run_isolated(jobs.pid) == worker         # 정상 종료한 작업 뒤에는 같은 프로세스를 다시 쓴다
    assert ocr_gate.status()["worker_restarts"] == 0


def test_cancelled_running_read_is_really_stopped_and_cleanup_follows(isolation):
    """실행 중 취소: 작업 프로세스를 종료한다. 자리는 곧 비고, 파일 정리가 불리고, 다음 판독은 새 프로세스에서 돈다."""
    worker = ocr_gate.run_isolated(jobs.pid)
    order = []

    async def exercise():
        async def abandoned():
            with ocr_gate.reserve() as ticket:
                try:
                    await ticket.run(ocr_gate.run_isolated, jobs.sleep, 60, seconds=120)
                finally:
                    ticket.after_read(lambda: order.append("cleanup"))
        task = asyncio.create_task(abandoned())
        await _reading()
        await asyncio.sleep(.2)
        started = time.monotonic()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        cleaned_when_the_request_ended = list(order)        # 판독이 멈춘 뒤에 요청이 끝난다: 정리가 그 안에서 돌았다
        while ocr_gate.admitted():
            await asyncio.sleep(.01)
        return time.monotonic() - started, cleaned_when_the_request_ended
    freed, cleaned = asyncio.run(exercise())
    assert freed < 8 and order == ["cleanup"] == cleaned     # 60초짜리 판독이 끝나기를 기다리지 않았다
    assert _gone(worker)                                     # 그 작업 프로세스는 없다
    assert ocr_gate.status()["worker_stops"] == {"CANCELLED": 1}
    following = ocr_gate.run_isolated(jobs.pid)
    assert following != worker and _alive(following)


def test_read_over_its_deadline_is_killed_and_reported_as_stopped(isolation):
    worker = ocr_gate.run_isolated(jobs.pid)
    started = time.monotonic()
    with pytest.raises(ocr_gate.ReadStopped) as stopped:
        ocr_gate.run_isolated(jobs.sleep, 60, seconds=.5)
    assert stopped.value.code == "READ_TIMEOUT" and time.monotonic() - started < 10
    assert _gone(worker) and ocr_gate.run_isolated(jobs.pid) != worker


def test_worker_that_dies_is_reported_and_replaced(isolation):
    worker = ocr_gate.run_isolated(jobs.pid)
    with pytest.raises(ocr_gate.ReadStopped) as stopped:
        ocr_gate.run_isolated(jobs.crash, seconds=30)
    assert stopped.value.code == "READ_FAILED"
    assert ocr_gate.run_isolated(jobs.pid) != worker         # 서버는 살아 있고 다음 판독은 새 프로세스에서 된다
    assert ocr_gate.status()["worker_stops"] == {"READ_FAILED": 1}


def test_reply_carrying_an_unexpected_type_is_not_unpickled(isolation):
    """작업 프로세스(신청자 파일을 여는 곳)가 보낸 답에서는 판독 결과에 쓰는 자료형만 복원한다."""
    worker = ocr_gate.run_isolated(jobs.pid)
    with pytest.raises(ocr_gate.ReadStopped) as stopped:
        ocr_gate.run_isolated(jobs.forbidden_reply, seconds=30)
    assert stopped.value.code == "READ_FAILED" and _gone(worker)   # 그 프로세스는 더 쓰지 않는다
    from demo.backend.ocr.base import OcrResult
    result = ocr_gate.run_isolated(jobs.quick_reader, "FAKE.pdf", None)
    assert isinstance(result, OcrResult) and result.fields == {"합성판독": "끝까지 읽음"}    # 판독 결과는 그대로 온다


def test_worker_that_cannot_be_started_is_reported_as_a_failed_read(isolation, monkeypatch):
    ocr_gate.run_isolated(jobs.pid)

    def refuse():
        raise BlockingIOError("synthetic: no more processes")
    monkeypatch.setattr(ocr_gate._process, "_launch", refuse)
    ocr_gate._process._restart("READ_FAILED")                # 지금 프로세스를 잃었고 새로 띄우지 못한다
    with pytest.raises(ocr_gate.ReadStopped) as stopped:
        ocr_gate.run_isolated(jobs.pid)
    assert stopped.value.code == "READ_FAILED"
    result = isolated_reader(jobs.quick_reader)("FAKE.pdf", None)
    assert result.tier == "none" and result.fallback_reason == "RESOURCE_LIMIT:READ_FAILED"   # 500이 아니라 담당자 확인
    monkeypatch.undo()
    monkeypatch.setenv(ocr_gate.ISOLATION_ENV, "process")
    assert ocr_gate.run_isolated(jobs.pid) != os.getpid()    # 다시 띄울 수 있게 되면 회복한다


def test_worker_ignores_group_wide_termination_signals_and_stops_itself_at_its_deadline(isolation):
    """서버와 같은 프로세스 묶음에 종료 신호가 와도(Ctrl-C, systemd) 판독 중인 작업 프로세스는 먼저 죽지 않는다.
    서버가 사라져 아무도 끝내 주지 않으면 작업마다 건 OS 타이머가 끝낸다."""
    worker = ocr_gate.run_isolated(jobs.pid)
    os.kill(worker, signal.SIGTERM); os.kill(worker, signal.SIGINT)
    time.sleep(.2)
    assert ocr_gate.run_isolated(jobs.pid) == worker and ocr_gate.status()["worker_restarts"] == 0

    from demo.backend import ocr_worker
    orphan = subprocess.Popen([sys.executable, "-B", "-m", "demo.backend.ocr_worker", str(os.getpid()), "0"], cwd=REPO,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=dict(os.environ, ENGINE_V2_OCR="off"))
    try:
        assert ocr_worker.receive(orphan.stdout)[0] == "ready"
        ocr_worker.send(orphan.stdin, (1, "demo.backend.tests.isolation_jobs:sleep", (60,), {}, .5))   # 0.5초 뒤 스스로 종료
        assert orphan.wait(10) == -signal.SIGALRM
    finally:
        if orphan.poll() is None:
            orphan.kill()


def test_only_the_exception_class_name_crosses_the_process_boundary(isolation):
    with pytest.raises(ocr_gate.ReadError) as error:
        ocr_gate.run_isolated(jobs.fail_with_path)
    assert str(error.value) == "ValueError"                  # 예외 문장(저장 경로·파일 이름)은 넘어오지 않는다
    assert "/srv/" not in repr(error.value) and "secret-name" not in repr(error.value)
    assert ocr_gate.status()["worker_restarts"] == 0         # 예외는 작업 프로세스를 죽이지 않는다


def test_output_printed_by_reading_code_does_not_corrupt_results(isolation, capfd):
    assert ocr_gate.run_isolated(jobs.noisy, "synthetic") == "SYNTHETIC"
    assert ocr_gate.run_isolated(jobs.noisy, "again") == "AGAIN"


def test_worker_does_not_receive_officer_credentials(monkeypatch):
    monkeypatch.setenv("OFFICER_PASSWORD", "synthetic-password")
    monkeypatch.setenv("OFFICER_SESSION_SECRET", "synthetic-session-secret-0123456789")
    monkeypatch.setenv(ocr_gate.ISOLATION_ENV, "process")
    monkeypatch.setenv("ENGINE_V2_OCR", "off")
    ocr_gate.start_isolation(preload=False)
    try:
        seen = ocr_gate.run_isolated(jobs.environment, ["OFFICER_PASSWORD", "OFFICER_SESSION_SECRET", "ENGINE_V2_OCR"])
    finally:
        ocr_gate.stop_isolation()
    assert seen == {"OFFICER_PASSWORD": None, "OFFICER_SESSION_SECRET": None, "ENGINE_V2_OCR": "off"}


def test_only_module_level_functions_are_sent_to_the_worker(isolation):
    with pytest.raises(TypeError):
        ocr_gate.run_isolated(lambda: 1)                     # 이 프로세스에서 조용히 돌리지 않는다


def test_status_reports_states_and_counts_only(isolation):
    ocr_gate.run_isolated(jobs.pid)
    status = ocr_gate.status()
    assert status["mode"] == "process" and status["worker"] == "idle" and status["reading"] is False
    assert status["host_max_reads"] == ocr_gate.MAX_HOST_READS and status["max_waiting"] == ocr_gate.MAX_WAITING_READS
    assert "/" not in str(status) and "\\" not in str(status)   # 경로가 될 만한 값이 없다


# ================================================================ 판독이 아닌 파일 작업 (미리보기 렌더링 등)


def test_light_file_work_runs_beside_a_long_read_and_is_stopped_at_its_deadline(isolation):
    """판독이 오래 걸려도 미리보기 같은 가벼운 작업은 기다리지 않는다. 시한을 넘기면 그 프로세스만 종료된다."""
    payload = bytes(range(256)) * 4096                       # 1MB: 통로로 큰 값이 오간다
    reader = ocr_gate.run_isolated(jobs.pid)

    async def exercise():
        with ocr_gate.reserve() as ticket:
            reading = asyncio.ensure_future(ticket.run(ocr_gate.run_isolated, jobs.sleep, 6, seconds=60))
            await _reading()
            rendered = await asyncio.to_thread(ocr_gate.run_isolated_aside, jobs.render_like, payload, seconds=30)
            still_reading = not reading.done()                # 6초짜리 판독이 끝나기 전에 미리보기가 끝났다
            with pytest.raises(ocr_gate.ReadStopped) as stopped:
                await asyncio.to_thread(ocr_gate.run_isolated_aside, jobs.render_like, payload, 30, seconds=.3)
            return rendered, still_reading, stopped.value.code, await reading
    rendered, still_reading, code, read_pid = asyncio.run(exercise())
    assert rendered == payload[::-1] and still_reading
    assert code == "READ_TIMEOUT" and read_pid == reader                     # 판독 프로세스는 건드리지 않았다
    status = ocr_gate.status()
    assert status["worker_restarts"] == 0 and status["aside_worker_restarts"] == 1
    assert ocr_gate.run_isolated_aside(jobs.render_like, b"ab", seconds=10) == b"ba"   # 새 프로세스로 다시 된다


def test_light_file_work_does_not_queue_without_bound(isolation):
    """앞선 미리보기가 오래 걸리면 뒤의 요청은 자기 시한만큼만 기다리고 돌아간다(요청 스레드를 붙잡지 않는다)."""
    first = threading.Thread(target=lambda: ocr_gate.run_isolated_aside(jobs.sleep, 3, seconds=30))
    first.start()
    _until(lambda: ocr_gate._aside._busy_since is not None)
    started = time.monotonic()
    with pytest.raises(ocr_gate.ReadStopped) as stopped:
        ocr_gate.run_isolated_aside(jobs.render_like, b"ab", seconds=.3)
    assert stopped.value.code == "READ_BUSY" and time.monotonic() - started < 2
    first.join(20)
    assert ocr_gate.status()["aside_worker_restarts"] == 0   # 기다리다 돌아간 것이지 종료시킨 것이 아니다


def test_light_file_work_runs_in_place_without_isolation():
    assert ocr_gate.run_isolated_aside(lambda value: value * 2, 21, seconds=1) == 42


# ================================================================ 읽지 못한 문서의 결과


def _pdf(text):
    with pymupdf.open() as document:
        document.new_page().insert_text((40, 50), text, fontname="korea")
        return document.tobytes()


def test_stopped_read_becomes_an_officer_review_result_never_a_partial_verdict(isolation, monkeypatch, tmp_path):
    from engine_v2.pipeline import limits

    path = tmp_path / "FAKE-slow.pdf"
    path.write_bytes(_pdf("SYNTHETIC"))
    monkeypatch.setattr(limits, "MAX_READ_WALL_SECONDS", .5)
    result = isolated_reader(jobs.slow_reader)(str(path), None)
    assert result.tier == "none" and result.detected_doc_type is None and result.confidence == 0
    assert result.fallback_reason == "RESOURCE_LIMIT:READ_TIMEOUT" and limits.not_read_by_limit(result.fallback_reason)
    assert "일부만 읽은 결과는 쓰지 않으며" in result.fields["판독실패"] and str(tmp_path) not in str(result)
    assert result.image_quality == 1.0 and "원본이미지크기" not in result.fields   # 파일 근거를 붙이지 않는다: 항상 담당자 확인
    assert ocr_gate.status()["worker_stops"] == {"READ_TIMEOUT": 1}


def test_crashed_read_becomes_an_officer_review_result(isolation, tmp_path):
    path = tmp_path / "FAKE-crash.pdf"
    path.write_bytes(_pdf("SYNTHETIC"))
    result = isolated_reader(jobs.crashing_reader)(str(path), None)
    assert result.tier == "none" and result.fallback_reason == "RESOURCE_LIMIT:READ_FAILED"
    assert "비정상적으로 끝나" in result.fields["판독실패"] and result.image_quality == 1.0


def test_file_check_runs_isolated_and_falls_back_to_unknown(isolation):
    """판독에 덧붙이는 파일 검사(동의서 스캔 표시 확인 등)도 작업 프로세스에서 돈다. 죽거나 실패하면 '확인하지 못함'."""
    from demo.backend.ocr import isolated_file_check

    unknown = {"동의여부": "확인필요"}
    assert isolated_file_check(jobs.environment, ["ENGINE_V2_OCR"], unknown) == {"ENGINE_V2_OCR": "off"}
    assert isolated_file_check(jobs.crashing_reader, "FAKE.pdf", unknown) == unknown
    assert isolated_file_check(jobs.fail_with_path, "FAKE.pdf", unknown) == unknown


def test_without_isolation_the_reader_runs_in_place_with_the_same_result(tmp_path):
    calls = []

    def reader(file_path, expected=None):                    # 시험이 바꿔 끼운 판독기(모듈 함수가 아니어도 된다)
        calls.append((file_path, expected, threading.current_thread().name))
        return "result"
    assert isolated_reader(reader)("FAKE.pdf", None) == "result" and calls[0][:2] == ("FAKE.pdf", None)


# ================================================================ 호스트 전체 동시 실행 상한


def _take_host_slot():
    """다른 서버 프로세스가 호스트 자리를 쥐고 있는 상황을 만든다(같은 잠금 파일을 다른 핸들로 잡는다)."""
    handle = ocr_gate._host._open(0)
    assert application_writes._try_lock(handle)
    return handle


@pytest.mark.skipif(ocr_gate.MAX_HOST_READS != 1, reason="host limit changed by environment")
def test_read_waits_while_another_server_process_reads_and_never_overlaps(isolation):
    handle = _take_host_slot()

    async def exercise():
        with ocr_gate.reserve() as ticket:
            reading = asyncio.ensure_future(ticket.run(ocr_gate.run_isolated, jobs.pid))
            await asyncio.sleep(.4)
            waited = not reading.done() and not ocr_gate.status()["reading"]   # 자리가 없으면 시작하지 않는다
            ocr_gate._host.release(handle)
            return waited, await reading
    waited, worker = asyncio.run(exercise())
    assert waited and worker != os.getpid()


@pytest.mark.skipif(ocr_gate.MAX_HOST_READS != 1, reason="host limit changed by environment")
def test_queue_deadline_applies_while_waiting_for_the_host_slot(isolation, monkeypatch):
    handle = _take_host_slot()
    monkeypatch.setattr(ocr_gate, "MAX_QUEUE_WAIT_SECONDS", .3)
    started = []

    async def exercise():
        with ocr_gate.reserve() as ticket:
            with pytest.raises(ocr_gate.OcrBusy):
                await ticket.run(lambda: started.append("ran"))
    try:
        asyncio.run(exercise())
    finally:
        ocr_gate._host.release(handle)
    time.sleep(.2)
    assert started == [] and ocr_gate.admitted() == 0        # 읽지 않고 503, 자리는 반납


@pytest.mark.skipif(ocr_gate.MAX_HOST_READS != 1 or os.name == "nt", reason="host limit changed, or no shared file locks")
def test_process_that_reads_continuously_lets_another_waiting_process_in(tmp_path):
    """한 서버 프로세스가 대기열을 쉬지 않고 읽어도, 자리를 기다리는 다른 프로세스가 곧 차례를 받는다.

    수정 전(양보 없음): 방금 읽은 프로세스가 자리를 놓자마자 다시 잡아, 50ms마다 시도하는 다른 프로세스는 계속 밀렸다.
    """
    slots = ocr_gate._host.directory
    script = ("import sys, time\n"
              "from pathlib import Path\n"
              "from demo.backend import ocr_gate\n"
              "ocr_gate._host.directory = Path(sys.argv[1])\n"
              "print('ready', flush=True); sys.stdin.readline()\n"
              "started = time.monotonic()\n"
              "handle = ocr_gate._host.acquire(None)\n"
              "print(time.monotonic() - started, flush=True)\n"
              "ocr_gate._host.release(handle)\n")
    other = subprocess.Popen([sys.executable, "-B", "-c", script, str(slots)], cwd=REPO, stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, text=True)
    stop = threading.Event()
    reads = []

    def busy_server():                                       # 이 프로세스: 판독을 연달아 한다(판독 사이에 쉬지 않는다)
        while not stop.is_set():
            handle = ocr_gate._host.acquire(None)
            time.sleep(.03); reads.append(time.monotonic())
            ocr_gate._host.release(handle)
    thread = threading.Thread(target=busy_server)
    try:
        assert jobs.line_from(other) == "ready"
        thread.start()
        time.sleep(.3)
        other.stdin.write("go\n"); other.stdin.flush()
        waited = float(jobs.line_from(other, 20))            # 20초 안에 차례가 오지 않으면 실패(멈춰 서지 않는다)
        assert waited < 2, waited                            # 연달아 읽는 프로세스 뒤에서 굶지 않았다
    finally:
        stop.set()
        if thread.is_alive():
            thread.join(10)
        other.kill()
    assert len(reads) > 5


# ================================================================ 서버가 죽었을 때


def test_worker_does_not_outlive_a_killed_server():
    """서버 프로세스가 강제 종료되면 작업 프로세스도 끝난다(쉬는 중: 통로가 닫혀서, 읽는 중: 부모 감시로)."""
    script = ("import os, sys, time\n"
              "os.environ['OCR_READ_ISOLATION'] = 'process'\n"
              "from demo.backend import ocr_gate\n"
              "from demo.backend.tests import isolation_jobs as jobs\n"
              "ocr_gate.start_isolation(preload=False)\n"
              "print(ocr_gate.run_isolated(jobs.pid), flush=True)\n"
              "import threading\n"
              "threading.Thread(target=lambda: ocr_gate.run_isolated(jobs.sleep, 60, seconds=120), daemon=True).start()\n"
              "time.sleep(.5); print('reading', flush=True); time.sleep(60)\n")
    server = subprocess.Popen([sys.executable, "-B", "-c", script], cwd=REPO, stdout=subprocess.PIPE, text=True,
                              env=dict(os.environ, ENGINE_V2_OCR="off"))
    try:
        worker = int(jobs.line_from(server, 60))
        assert jobs.line_from(server, 60) == "reading" and _alive(worker)
        server.send_signal(signal.SIGKILL)
        server.wait(5)
        assert _gone(worker, 6)                              # 60초짜리 작업을 붙들고 남지 않는다
    finally:
        if server.poll() is None:
            server.kill()


# ================================================================ 연결 끊김


class _Request:
    """ASGI 수신 채널만 흉내 낸다: ``leave()``를 부르면 연결 종료를 알린다."""

    def __init__(self):
        self._left = asyncio.Event()

    def leave(self):
        self._left.set()

    async def receive(self):
        await self._left.wait()
        return {"type": "http.disconnect"}


def test_work_is_cancelled_when_the_client_disconnects_and_kept_when_it_finishes_first():
    async def exercise():
        seen = []

        async def work(seconds, value):
            try:
                await asyncio.sleep(seconds)
            except asyncio.CancelledError:
                seen.append("cancelled")
                raise
            return value
        assert await ocr_gate.unless_disconnected(None, work(0, "direct")) == "direct"       # 직접 부르는 도구
        request = _Request()
        assert await ocr_gate.unless_disconnected(request, work(.05, "done")) == "done"      # 끝까지 기다린 신청자
        request = _Request()
        asyncio.get_running_loop().call_later(.05, request.leave)
        with pytest.raises(ocr_gate.ClientGone) as gone:
            await ocr_gate.unless_disconnected(request, work(30, "never"))
        return seen, gone.value.status_code
    assert asyncio.run(exercise()) == (["cancelled"], 499)


# ================================================================ 업로드 API (격리 켬)


def _rows(aid):
    with models.get_session() as session:
        return session.exec(select(models.Document).where(models.Document.application_id == aid)).all()


def _stored_files(aid):
    with models.get_session() as session:
        number = session.get(models.Application, aid).application_no
    folder = common.STORAGE / "documents" / number
    return [path for path in folder.rglob("*") if path.is_file()] if folder.exists() else []


def _journal_entries():
    root = upload_journal.journal_root(common.STORAGE)
    return list(root.glob("*.json")) if root.is_dir() else []


def test_upload_is_read_in_the_worker_process_and_stored(client, isolation):
    aid = new_app(client)
    response = client.post(f"/api/applications/{aid}/documents", data={"slot_key": SLOT},
                           files={"file": ("FAKE-upload.pdf", _pdf("SYNTHETIC TEXT"), "application/pdf")})
    assert response.status_code == 200
    (row,) = _rows(aid)
    assert row.ocr_json["tier"] == "pdftext" and "RESOURCE_LIMIT" not in (row.ocr_json.get("fallback_reason") or "")
    assert len(_stored_files(aid)) == 1 and _journal_entries() == []        # 커밋된 업로드의 저널 항목은 남지 않는다
    health = client.get("/api/health").json()
    assert health["status"] == "ok" and health["ocr"]["mode"] == "process" and health["ocr"]["worker_restarts"] == 0


def _upload_task(aid, request, name="FAKE-abandoned.pdf"):
    import io

    from starlette.datastructures import UploadFile

    upload = UploadFile(io.BytesIO(_pdf("SYNTHETIC ABANDONED")), filename=name)
    return asyncio.create_task(documents.upload_document(aid, upload, SLOT, None, request))


@pytest.mark.skipif(ocr_gate.MAX_HOST_READS != 1, reason="host limit changed by environment")
def test_upload_abandoned_before_its_read_starts_is_cancelled_and_leaves_nothing(client, isolation, monkeypatch):
    """신청자가 차례를 기다리다 연결을 끊었다: 읽지 않고, 행·파일·저널 항목이 남지 않는다.

    수정 전에는 연결이 끊겨도 차례가 오면 읽고 저장했다."""
    monkeypatch.setattr(documents, "read_document", jobs.quick_reader)
    aid = new_app(client)
    handle = _take_host_slot()                               # 다른 서버 프로세스가 읽는 중: 이 업로드는 차례를 기다린다

    async def exercise():
        request = _Request()
        task = _upload_task(aid, request)
        await asyncio.to_thread(_until, lambda: ocr_gate.admitted() == 1 and len(_stored_files(aid)) == 1)
        await asyncio.sleep(.2)
        request.leave()
        with pytest.raises(ocr_gate.ClientGone):
            await task
        return len(_stored_files(aid)), len(_journal_entries())
    try:
        left = asyncio.run(exercise())
    finally:
        ocr_gate._host.release(handle)
    _until(lambda: ocr_gate.admitted() == 0)
    assert left == (0, 0) and _rows(aid) == [] and _stored_files(aid) == []
    assert ocr_gate.status()["worker_restarts"] == 0         # 시작하지 않은 판독이라 종료시킬 것도 없었다


def test_upload_abandoned_during_its_read_is_still_read_to_the_end_and_stored(client, isolation, monkeypatch):
    """신청 화면이 응답을 기다리다 포기했다(120초 제한 등): 이미 시작한 판독은 끝까지 읽고 저장한다.

    신청 화면은 포기한 뒤 서버의 처리 결과를 다시 확인하도록 만들어져 있다. 여기서 판독을 중단하면 차례를 기다린 문서나
    오래 걸리는 문서는 몇 번을 올려도 저장되지 않는다."""
    monkeypatch.setattr(documents, "read_document", jobs.quick_reader)
    aid = new_app(client)

    async def exercise():
        request = _Request()
        task = _upload_task(aid, request)
        await _reading()
        request.leave()
        return await task
    stored = asyncio.run(exercise())
    (row,) = _rows(aid)
    assert stored["document_id"] == row.id and row.ocr_json["fields"] == {"합성판독": "끝까지 읽음"}
    assert len(_stored_files(aid)) == 1 and _journal_entries() == [] and ocr_gate.status()["worker_restarts"] == 0


def test_server_side_cancellation_stops_the_read_and_cleans_up_before_the_request_ends(client, isolation, monkeypatch):
    """서버가 요청을 취소했다(종료 대기 시한 등): 실행 중인 판독을 실제로 멈추고, 그 요청이 끝나기 전에(신청 쓰기 잠금을
    쥔 채로) 파일과 저널 항목을 지운다. 행은 없다.

    수정 전에는 버려진 판독이 끝까지 돌았고, 파일 정리는 요청이 끝난 한참 뒤에 저장소를 바꿨다."""
    monkeypatch.setattr(documents, "read_document", jobs.slow_reader)       # 120초짜리 판독
    aid = new_app(client)
    worker = ocr_gate.run_isolated(jobs.pid)

    async def exercise():
        task = _upload_task(aid, None)
        await _reading()
        await asyncio.sleep(.2)
        during = (len(_stored_files(aid)), len(_journal_entries()))
        started = time.monotonic()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        return during, (len(_stored_files(aid)), len(_journal_entries())), time.monotonic() - started
    during, at_return, took = asyncio.run(exercise())
    assert during == (1, 1)                                  # 읽는 중: 원본 한 벌 + 끝나지 않았다는 저널 항목
    assert at_return == (0, 0) and took < 8 and _gone(worker)   # 요청이 끝난 시점에 이미 정리돼 있다
    _until(lambda: ocr_gate.admitted() == 0)
    assert _rows(aid) == [] and ocr_gate.status()["worker_stops"] == {"CANCELLED": 1}


def test_disconnect_stops_a_started_read_when_the_server_is_configured_to(client, isolation, monkeypatch):
    """`OCR_DISCONNECT_STOPS_READ=1`로 운영하는 서버: 연결이 끊기면 시작한 판독도 중단하고 아무것도 남기지 않는다."""
    monkeypatch.setattr(ocr_gate, "STOP_STARTED_READ_ON_DISCONNECT", True)
    monkeypatch.setattr(documents, "read_document", jobs.slow_reader)
    aid = new_app(client)
    worker = ocr_gate.run_isolated(jobs.pid)

    async def exercise():
        request = _Request()
        task = _upload_task(aid, request)
        await _reading()
        await asyncio.sleep(.2)
        request.leave()
        with pytest.raises(ocr_gate.ClientGone):
            await task
        return len(_stored_files(aid)), len(_journal_entries())
    assert asyncio.run(exercise()) == (0, 0) and _gone(worker)
    _until(lambda: ocr_gate.admitted() == 0)
    assert _rows(aid) == []
