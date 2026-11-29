"""문서 판독 전용 작업 프로세스 (11-28 실행 격리). 서버 프로세스가 아니라 이 프로세스가 올린 파일을 연다.

왜 프로세스인가(.trellis/spec/backend/ocr-execution.md '실행 격리'): 판독을 작업 스레드로 옮긴 뒤에도 PyMuPDF 호출은
GIL을 쥔 채 돈다. 가는 선 6만 개를 그린 쪽 하나를 렌더링하는 약 26초 동안 서버 프로세스의 이벤트 루프와 다른 모든
파이썬 스레드가 멈췄다(실측: 루프 정지 26.5초, 같은 판독을 다른 프로세스에서 돌리면 0.02초). 스레드는 밖에서 멈출 수도
없다. 프로세스는 GIL을 나누지 않고, 취소·시한 초과 때 실제로 종료할 수 있고, 비정상 파일로 죽어도 서버는 남는다.

이 파일은 두배적금·youth 백엔드에서 같은 내용이다(공통 OCR 일치 검사 대상). 서버 쪽 관리(기동·작업 전달·종료)는
`ocr_gate.py`가 한다. 여기는 작업 프로세스 안에서 도는 코드만 둔다.

- **시작 방식**: 새 파이썬 인터프리터(`python -m demo.backend.ocr_worker`). fork로 서버를 복제하지 않는다 — 서버가 이미
  띄운 스레드·잠금·ONNX 세션 상태를 물려받지 않고, 서버의 `__main__`(기동 스크립트)도 다시 실행하지 않는다. 모델은 이
  프로세스가 직접 불러온다(`localocr.preload_own`). 서버와는 표준 입출력 파이프로 길이 머리표 + pickle 메시지를 주고받는다
  (두 끝 모두 이 저장소의 코드다). 판독 코드가 표준 출력에 쓰는 글자는 표준 오류로 돌려 메시지와 섞이지 않게 한다.
- **한 번에 한 건**: 작업 하나를 받아 끝낸 뒤 다음 작업을 받는다. 판독용 작업 프로세스는 서버 프로세스당 하나이고,
  `ocr_gate.run_isolated_aside`(미리보기)를 쓰면 같은 코드로 두 번째 프로세스가 따로 뜬다.
- **DB를 쓰지 않는다**: 받는 것은 파일 경로와 서류 종류, 돌려주는 것은 판독 결과뿐이다.
- **스스로 끝나는 조건**(서버가 강제 종료돼 아무도 이 프로세스를 정리하지 못할 때):
  부모 프로세스가 사라지면 끝난다(Linux는 커널이 즉시 종료시키고, 그 밖의 OS는 감시 스레드가 1초마다 확인한다 — 감시
  스레드는 GIL이 필요하므로 GIL을 쥔 호출이 끝난 뒤에 동작한다). 작업마다 건 시한(`seconds` + 여유)이 지나면 OS 타이머
  (SIGALRM, 기본 동작 = 종료)가 GIL과 무관하게 이 프로세스를 끝낸다.
  Linux의 부모 종료 신호는 이 프로세스를 만든 **스레드**가 끝날 때 온다. 그래서 서버는 프로세스가 사는 동안 유지하는
  전용 스레드에서만 이 프로세스를 만든다(`ocr_gate._ReadProcess`).
"""
from __future__ import annotations

import importlib
import os
import pickle
import signal
import struct
import sys
import threading
import time

def send_bytes(stream, data: bytes) -> None:
    """이미 직렬화한 메시지 하나를 쓴다: 4바이트 길이 + 내용."""
    stream.write(struct.pack("!I", len(data)) + data)
    stream.flush()


def send(stream, message) -> None:
    """메시지 하나를 쓴다: 4바이트 길이 + pickle."""
    send_bytes(stream, pickle.dumps(message, protocol=pickle.HIGHEST_PROTOCOL))


class _Restricted(pickle.Unpickler):
    """허용한 클래스만 복원한다(그 밖의 전역 이름을 가리키는 메시지는 거부)."""

    def __init__(self, data: bytes, allowed) -> None:
        import io

        super().__init__(io.BytesIO(data))
        self._allowed = allowed

    def find_class(self, module: str, name: str):
        if (module, name) not in self._allowed:
            raise pickle.UnpicklingError("message carries a type that is not accepted")
        return super().find_class(module, name)


def receive(stream, allowed=None):
    """메시지 하나를 읽는다. 상대가 닫았으면 EOFError.

    ``allowed``: (모듈, 이름) 집합. 주면 그 클래스만 복원한다 — 서버가 작업 프로세스의 답을 읽을 때 쓴다(작업 프로세스는
    신청자의 파일을 여는 곳이라, 그곳에서 온 바이트를 제한 없이 풀지 않는다). 작업 프로세스는 서버의 메시지를 그대로 푼다.
    """
    head = stream.read(4)
    if len(head) < 4:
        raise EOFError
    (size,) = struct.unpack("!I", head)
    data = stream.read(size)
    if len(data) < size:
        raise EOFError
    return pickle.loads(data) if allowed is None else _Restricted(data, allowed).load()


def resolve(target: str):
    """``"패키지.모듈:함수"`` → 함수. 서버가 보낸 이름만 푼다(서버는 모듈 최상위 판독 함수만 보낸다)."""
    module, _, name = target.partition(":")
    found = importlib.import_module(module)
    for part in name.split("."):
        found = getattr(found, part)
    return found


def _exit_with_parent(parent: int) -> None:
    """부모(서버) 프로세스가 사라지면 이 프로세스도 끝낸다."""
    if os.name == "nt":
        # 윈도우: 가상환경의 python.exe는 실제 인터프리터를 자식으로 띄우는 중계 프로그램이라 부모 pid가 서버가 아니고,
        # 부모가 죽어도 getppid 값이 바뀌지 않는다. 통로가 닫히는 것(쉬는 중)과 서버의 강제 종료에만 기댄다.
        return
    if sys.platform.startswith("linux"):
        try:
            import ctypes

            ctypes.CDLL(None, use_errno=True).prctl(1, int(signal.SIGKILL), 0, 0, 0)  # PR_SET_PDEATHSIG: GIL과 무관, 즉시
        except Exception:  # noqa: BLE001 - 아래 감시 스레드가 대신한다
            pass

    def watch() -> None:
        while os.getppid() == parent:
            time.sleep(1)
        os._exit(0)

    if os.getppid() != parent:  # 기동 중에 부모가 이미 사라졌다
        os._exit(0)
    threading.Thread(target=watch, name="ocr-worker-parent-watch", daemon=True).start()


def _arm(seconds: float | None) -> None:
    """``seconds``(서버가 정한 작업 시한 + 여유)가 지나면 OS가 이 프로세스를 끝내게 한다(GIL을 쥔 호출 중에도 동작).
    0·None이면 끈다."""
    if not hasattr(signal, "setitimer"):
        return  # Windows: 서버의 강제 종료에만 기댄다
    signal.setitimer(signal.ITIMER_REAL, seconds or 0)


def main(parent: int, preload: bool) -> None:
    """작업 프로세스의 진입점. 표준 입력으로 작업을 받고 표준 출력으로 결과를 돌려준다."""
    # 메시지 통로를 따로 잡고, 표준 출력은 표준 오류로 돌린다(라이브러리가 찍는 글자가 메시지에 섞이지 않게).
    inbox = os.fdopen(os.dup(0), "rb")
    outbox = os.fdopen(os.dup(1), "wb")
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    # 터미널 Ctrl-C(SIGINT)와 프로세스 묶음에 보내는 종료 신호(SIGTERM: systemd의 기본 종료, `kill -TERM -<pgid>`)는 서버가
    # 처리한다. 서버는 진행 중인 업로드가 끝나기를 기다렸다가 내려가므로, 그 판독을 하던 이 프로세스가 먼저 죽으면 안 된다.
    # 서버가 이 프로세스를 끝낼 때는 통로를 닫거나 강제 종료(SIGKILL)를 쓴다. 부모가 죽은 경우는 아래 감시가 맡는다.
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    if hasattr(signal, "SIGALRM"):
        signal.signal(signal.SIGALRM, signal.SIG_DFL)
    _exit_with_parent(parent)
    loaded = "SKIPPED"
    if preload:
        try:
            from .ocr.localocr import preload_own

            loaded = preload_own()
        except Exception:  # noqa: BLE001 - 첫 판독이 같은 오류를 낸다
            loaded = "FAILED"
    send(outbox, ("ready", os.getpid(), loaded))
    while True:
        try:
            message = receive(inbox)
        except (EOFError, OSError):
            break  # 서버가 통로를 닫았다(종료했거나 죽었다)
        if message is None:
            break
        job, target, args, kwargs, self_stop = message
        _arm(self_stop)
        try:
            reply = ("ok", job, resolve(target)(*args, **kwargs))
        except BaseException as exc:  # noqa: BLE001 - 예외 문장(파일 경로·서류 내용이 섞일 수 있다)은 넘기지 않는다
            reply = ("error", job, type(exc).__name__)
        finally:
            _arm(None)
        try:
            send(outbox, reply)
        except (pickle.PicklingError, TypeError, AttributeError) as exc:  # 결과를 직렬화하지 못했다
            send(outbox, ("error", job, type(exc).__name__))


if __name__ == "__main__":
    main(int(sys.argv[1]), sys.argv[2] == "1")
