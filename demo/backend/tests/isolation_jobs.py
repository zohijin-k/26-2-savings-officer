"""판독 실행 격리 시험(test_ocr_isolation.py)이 작업 프로세스에서 돌리는 가짜 작업. 표준 라이브러리만 쓴다(가상 입력)."""
import os
import time


def pid() -> int:
    return os.getpid()


def line_from(process, seconds: float = 30) -> str:
    """자식 프로세스의 표준 출력에서 한 줄을 읽는다. ``seconds`` 안에 오지 않으면 실패한다(시험이 멈춰 서지 않게)."""
    import select

    ready, _, _ = select.select([process.stdout], [], [], seconds)
    assert ready, "the child process printed nothing in time"
    return process.stdout.readline().strip()


def hold_gil(count: int) -> int:
    """GIL을 쥔 채 도는 C 호출 하나(PyMuPDF 렌더링과 같은 성질). 호출 중에는 같은 프로세스의 다른 스레드가 못 돈다."""
    sum(range(count))
    return os.getpid()


def sleep(seconds: float) -> int:
    time.sleep(seconds)
    return os.getpid()


def crash() -> None:
    os._exit(9)  # 예외 없이 프로세스가 사라진다(비정상 파일로 네이티브 코드가 죽은 경우와 같다)


def fail_with_path() -> None:
    raise ValueError("cannot open /srv/app/demo/storage/documents/FAKE-0001/slot/secret-name.pdf")


def noisy(text: str) -> str:
    print(text)                        # 판독 코드가 표준 출력에 찍는 글자는 결과 통로에 섞이지 않는다
    os.write(1, b"raw stdout bytes\n")
    return text.upper()


def slow_reader(file_path, expected=None):
    """끝나지 않는 판독기(업로드 API 시험용)."""
    time.sleep(120)


def environment(names):
    return {name: os.environ.get(name) for name in names}


def render_like(payload: bytes, seconds: float = 0) -> bytes:
    """원본 쪽 미리보기 렌더링을 흉내 낸다: 바이트를 받아 바이트를 돌려주고, 원하면 오래 걸린다."""
    time.sleep(seconds)
    return payload[::-1]


def crashing_reader(file_path, expected=None):
    crash()


def quick_reader(file_path, expected=None):
    """0.8초 걸려 끝나는 판독기(업로드 API 시험용). 합성 결과를 돌려준다."""
    from demo.backend.ocr.base import OcrResult
    from demo.backend.rules.doc_types import DocType

    time.sleep(.8)
    return OcrResult(detected_doc_type=DocType.RESIDENT_ABSTRACT, confidence=.95, image_quality=.9,
                     fields={"합성판독": "끝까지 읽음"}, page_count=1, tier="localocr", engine="synthetic")


def forbidden_reply():
    """판독 결과에 쓰이지 않는 자료형을 돌려준다(서버는 받지 않아야 한다)."""
    import datetime

    return datetime.timedelta(days=1)
