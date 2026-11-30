"""11-30: 회전한 쪽(/Rotate 90·270)의 글자층 초본 쪽표기.

`_text_layer_pages`가 쪽 크기는 회전한 뒤 값을, 단어 좌표는 회전 전 값을 써서 쪽표기를 찾지 못했다. 그래서 2쪽 가운데 첫 쪽만
올린(보이는 '1/2') 초본이 회전만 해 두면 쪽표기 없는 서식처럼 두 사업 모두 자동 PASS였다(독립 검토 A10, main 90fefb9에서 재현).
OCR 없이 돈다(ENGINE_V2_OCR=off, CI와 같음). 합성 가상인 PDF만 쓴다.
"""
from dataclasses import replace

import pymupdf
import pytest

from demo.backend.tests.test_text_shown_consistency import PROGRAM_CODES, _pdf, _verdict, _words
# 11-30: '정상 서류는 다른 사유가 붙지 않는다(PASS)'를 보는 시험은 초본 자동 PASS 보류(D10, doc_check.RESIDENT_ABSTRACT_AUTO_PASS_HOLD)를
# 끄고 본다(resident_hold_off). 보류 자체는 test_resident_auto_pass_hold.py(CI 필수)가 본다.
from .resident_hold import resident_hold_off  # noqa: E402,F401 (fixture)


@pytest.fixture(autouse=True)
def _ocr_off(monkeypatch):
    monkeypatch.setenv("ENGINE_V2_OCR", "off")
    monkeypatch.delenv("DEMO_FIXTURE_OCR", raising=False)


def _rotated(path, words, rotation):
    _pdf(path, words)
    with pymupdf.open(path) as document:
        document[0].set_rotation(rotation)
        document.saveIncr()
    return path


def _first_of_two():
    words = _words()
    assert any(w.text == "1/1" for w in words)
    return [replace(w, text="1/2") if w.text == "1/1" else w for w in words]


@pytest.mark.parametrize("program", PROGRAM_CODES)
@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_visible_first_of_two_pages_is_not_passed_when_rotated(tmp_path, program, rotation):
    ocr, check = _verdict(_rotated(tmp_path / "half.pdf", _first_of_two(), rotation), program)
    assert check.status == "FAIL", (rotation, [f.code for f in check.findings], ocr.fields.get("쪽표기자료"))
    assert "PAGES_INCOMPLETE" in {f.code for f in check.findings}


@pytest.mark.parametrize("program", PROGRAM_CODES)
@pytest.mark.parametrize("rotation", [90, 270])
@pytest.mark.usefixtures("resident_hold_off")
def test_complete_rotated_abstract_still_passes(tmp_path, program, rotation):
    ocr, check = _verdict(_rotated(tmp_path / "full.pdf", _words(), rotation), program)
    assert check.status == "PASS", (rotation, [f.code for f in check.findings], ocr.fallback_reason)
