"""시나리오 테스트 공통 준비."""

import os
from pathlib import Path

from demo.backend.ocr.fixture import enable_synthetic_fixture_ocr_for_tests

# 판독 실행 격리(11-28, demo/backend/ocr_gate.py): 서버는 올린 파일을 전용 작업 프로세스에서 읽는다. 이 패키지의 시험과
# 시나리오 실행기는 판독기·합성 판독(fixture)·저장소·DB를 이 프로세스 안에서 바꿔 끼우므로, 판독을 다른 프로세스로 넘기면
# 그 대체가 적용되지 않는다. 그래서 여기서 기동하는 서버(TestClient(app)의 수명 훅)는 판독을 전처럼 이 프로세스의 판독
# 스레드에서 돌린다(환경변수를 직접 준 실행은 그 값을 따른다). 격리 자체는 test_ocr_isolation.py가 실제 작업 프로세스를
# 띄워 확인하고, 실제 서버·실제 OCR 검증은 격리를 켠 채로 한다.
os.environ.setdefault("OCR_READ_ISOLATION", "thread")

# 합성 시나리오 시험은 생성기 샘플의 고정 판독 결과에 기대므로 이 시험 패키지 안에서만
# fixture 판독을 명시적으로 켠다. 앱을 정상 실행하면 꺼져 있다(test_fixture_ocr_isolation).
enable_synthetic_fixture_ocr_for_tests()

SAMPLES_DIR = Path(__file__).resolve().parents[2] / "fixtures" / "samples"


def ensure_demo_samples() -> None:
    """깨끗한 체크아웃에서 첫 시나리오 실행 전 시연 PDF를 생성한다."""
    if SAMPLES_DIR.is_dir() and any(SAMPLES_DIR.glob("*.pdf")):
        return
    from demo.fixtures.make_samples import main as make_samples

    make_samples()


ensure_demo_samples()
