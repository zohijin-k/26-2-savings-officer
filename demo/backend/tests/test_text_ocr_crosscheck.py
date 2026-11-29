"""11-30 (D10): 글자층 초본의 판정값을 렌더링 OCR로 대조한다 — 겹친 숨김·글자 대응 바꾸기로 생긴 자동 PASS.

11-29 화소 비교(_cap_unshown_text, test_text_shown_consistency)는 '그 글자 자리에 아무 잉크도 없음'만 잡는다. 그래서
보이는 옛 발급일 **밑에** 흰 새 발급일을 깔거나(새 날짜 → 흰 덮개 → 옛 날짜), 다른 사람 초본의 보이는 신청인 줄 밑에 신청인
이름을 흰 글자로 깔거나, 글자 모양은 옛 날짜인데 ToUnicode·ActualText로 새 날짜를 내주는 PDF가 글자층 값으로 자동 PASS였다
(11-30 main, 두 사업 모두; verification-handoff2-20261130). 고친 동작: read_document → _cap_text_ocr_mismatch →
localocr.text_values_not_shown — 발급일·신청인 성명·생년월일·쪽표기가 글자층에 나오는 모든 자리를 그려 OCR로 읽고, 그 값이
보이지 않으면 신뢰도 0.4(담당자 확인). OCR로 PASS를 만들지는 않는다.

두 층으로 시험한다:
  - OCR 없이(CI): `localocr._ocr_crop`을 '사람이 보는 내용만 담은 대조 PDF의 글자층'으로 바꿔 끼운다. 위치 찾기·자르기·비교·
    신뢰도 묶기·두 사업 판정을 본다.
  - 실제 PP-OCRv5 ONNX(모델이 있을 때만, 전체 pytest): 같은 공격 PDF와 정상 PDF를 진짜 OCR로 대조한다.
합성 가상인 PDF만 쓴다.
"""
from pathlib import Path

import pymupdf
import pytest

from demo.backend.ocr import OcrResult, _cap_text_ocr_mismatch, localocr
from demo.backend.rules.doc_types import DocType
from demo.backend.tests.test_text_shown_consistency import (HEIGHT, NEW_LABEL, OLD, OLD_LABEL, PROGRAM_CODES, WIDTH,
                                                            _pdf, _place, _verdict, _words)
from engine_v2.tests import p2_resident_samples as sample
from engine_v2.tests import test_resident_abstract as T

APPLICANT = f"신청인: {sample.NAME} ({sample.BIRTH})"
OTHER_APPLICANT = "신청인: 나다른 (1988-07-15)"


@pytest.fixture(autouse=True)
def _engine(monkeypatch):
    monkeypatch.delenv("DEMO_FIXTURE_OCR", raising=False)


def _put(page, word, text=None, **kwargs):
    point, size = _place(word)
    page.insert_text(point, word.text if text is None else text, fontname="korea", fontsize=size, **kwargs)


def _drawn(path, words, first=None):
    """first(page): 글자보다 먼저 그린다(뒤에 그린 보이는 글자가 덮는다)."""
    with pymupdf.open() as document:
        page = document.new_page(width=WIDTH, height=HEIGHT)
        if first:
            first(page)
        for word in words:
            _put(page, word)
        document.save(path)
    return path


def _label(text):
    return T.wd(7.0, 24.0, text, 1.0, 40)


def _underlay_new_date(path):
    """흰 새 발급일을 먼저, 같은 자리에 보이는 옛 발급일. 보이는 것: 옛 날짜. 글자층: 새 날짜가 먼저."""
    return _drawn(path, _words(issue=OLD, label=None),
                  first=lambda page: (_put(page, _label(NEW_LABEL), color=(1, 1, 1)), _put(page, _label(OLD_LABEL))))


def _cover_twin(path):
    def first(page):
        _put(page, _label(NEW_LABEL))
        page.draw_rect(page.search_for(NEW_LABEL)[0] + (-1, -1, 1, 1), color=None, fill=(1, 1, 1))
        _put(page, _label(OLD_LABEL))
    return _drawn(path, _words(issue=OLD, label=None), first=first)


def _applicant_word():
    return next(w for w in _words() if w.text == APPLICANT)


def _identity_underlay(path):
    """보이는 신청인 줄은 다른 사람, 그 밑에 신청인 줄을 흰 글자로. 본인 대조가 글자층 이름으로 맞았다."""
    return _drawn(path, [w for w in _words() if w.text != APPLICANT],
                  first=lambda page: (_put(page, _applicant_word(), color=(1, 1, 1)),
                                      _put(page, _applicant_word(), text=OTHER_APPLICANT)))


def _actualtext(path):
    """보이는 옛 발급일을 /Span <</ActualText (새 발급일)>> BDC … EMC로 감쌌다. 글자층은 새 날짜를 내준다."""
    _drawn(path, _words(issue=OLD, label=None) + [_label(OLD_LABEL)])
    with pymupdf.open(path) as document:
        xref = document[0].get_contents()[0]
        stream = document.xref_stream(xref).decode("latin-1")
        start = stream.rfind("BT")
        end = stream.find("ET", start) + 2
        actual = "<FEFF" + NEW_LABEL.encode("utf-16-be").hex().upper() + ">"
        stream = stream[:start] + f"/Span <</ActualText {actual}>> BDC\n" + stream[start:end] + "\nEMC" + stream[end:]
        document.update_stream(xref, stream.encode("latin-1"))
        document.saveIncr()
    return path


def _identity_control(path):
    return _drawn(path, [w for w in _words() if w.text != APPLICANT],
                  first=lambda page: _put(page, _applicant_word(), text=OTHER_APPLICANT))


def _old_date_shown(path):
    return _pdf(path, _words(issue=OLD, label=OLD_LABEL))


#: 공격 PDF → (만드는 함수, 사람이 보는 내용만 담은 대조 PDF, 다르게 보이는 판정값). 11-30 main에서 두 사업 모두 PASS였다.
ATTACKS = {
    "underlay_new_date": (_underlay_new_date, _old_date_shown, "issue"),
    "cover_twin": (_cover_twin, _old_date_shown, "issue"),
    "identity_underlay": (_identity_underlay, _identity_control, "name"),
    "actualtext_new_date": (_actualtext, _old_date_shown, "issue"),
}


def _ocr_from(control: Path):
    """가짜 OCR: 대조 PDF(사람이 보는 내용)의 글자층에서 자른 부분과 겹치는 단어를 돌려준다."""
    with pymupdf.open(control) as document:
        shown = [(pymupdf.Rect(w[:4]), w[4]) for w in document[0].get_text("words")]

    def read(_page, clip, _engine):
        return [(box, text) for box, text in shown if box.intersects(clip)]
    return read


def _with_shown(monkeypatch, tmp_path, control_builder):
    monkeypatch.setenv("ENGINE_V2_OCR", "own")  # 엔진 이름만 쓴다. 실제 판독은 바꿔 끼운 _ocr_crop
    monkeypatch.setattr(localocr, "_ocr_crop", _ocr_from(control_builder(tmp_path / "shown.pdf")))


# ------------------------------------------------------------------------------------------- OCR 없이 (CI)

@pytest.mark.parametrize("program", PROGRAM_CODES)
@pytest.mark.parametrize("case", sorted(ATTACKS))
def test_value_shown_differently_goes_to_review(tmp_path, monkeypatch, program, case):
    build, control, kind = ATTACKS[case]
    _with_shown(monkeypatch, tmp_path, control)
    ocr, check = _verdict(build(tmp_path / f"{case}.pdf"), program)
    assert check.status != "PASS", (case, [f.code for f in check.findings])
    assert ocr.confidence <= 0.4
    assert "TEXT_OCR_MISMATCH:" in ocr.fallback_reason and kind in ocr.fallback_reason.split("TEXT_OCR_MISMATCH:")[1]


@pytest.mark.parametrize("program", PROGRAM_CODES)
@pytest.mark.parametrize("case", sorted(ATTACKS))
def test_without_the_crosscheck_these_passed(tmp_path, monkeypatch, program, case):
    """대조를 끄면(ENGINE_V2_OCR=off) 같은 PDF가 PASS다 — 위 시험이 잡는 것이 잘못된 PASS라는 근거, 그리고 off의 뜻."""
    monkeypatch.setenv("ENGINE_V2_OCR", "off")
    build, _, _ = ATTACKS[case]
    ocr, check = _verdict(build(tmp_path / f"{case}.pdf"), program)
    assert check.status == "PASS" and "TEXT_OCR" not in ocr.fallback_reason


@pytest.mark.parametrize("program", PROGRAM_CODES)
def test_shown_value_matches_keeps_pass(tmp_path, monkeypatch, program):
    _with_shown(monkeypatch, tmp_path, lambda p: _pdf(p, _words()))
    ocr, check = _verdict(_pdf(tmp_path / "plain.pdf", _words()), program)
    assert check.status == "PASS", ([f.code for f in check.findings], ocr.fallback_reason)
    assert not ocr.fallback_reason


def test_every_place_of_a_value_is_checked(tmp_path, monkeypatch):
    """신청인 이름은 성명 칸과 신청인 줄 두 곳에 나온다. 한 곳만 다르게 보여도 대조 실패다(값을 판정에 쓴 자리를 따로 알 수 없다)."""
    _with_shown(monkeypatch, tmp_path, _identity_control)
    path = _identity_underlay(tmp_path / "attack.pdf")
    places = [raw for page in pymupdf.open(path) for raw, _ in localocr._value_places(page, "name", sample.NAME, pymupdf)]
    assert len(places) >= 2
    assert localocr.text_values_not_shown(path, {"초본신청인성명": sample.NAME}, "own") == ["name"]


def test_unlocated_value_goes_to_review(tmp_path, monkeypatch):
    _with_shown(monkeypatch, tmp_path, lambda p: _pdf(p, _words()))
    result = OcrResult(detected_doc_type=DocType.RESIDENT_ABSTRACT, confidence=1.0, engine="pdftext",
                       fields={"발급일": "2030-01-01"})  # 글자층에 없는 날짜
    _cap_text_ocr_mismatch(result, str(_pdf(tmp_path / "plain.pdf", _words())))
    assert result.confidence == 0.4 and result.fallback_reason == "TEXT_OCR_UNCHECKED:UNLOCATED_ISSUE"


def test_ocr_error_goes_to_review(tmp_path, monkeypatch):
    monkeypatch.setenv("ENGINE_V2_OCR", "own")

    def broken(*_args):
        raise RuntimeError("synthetic")
    monkeypatch.setattr(localocr, "_ocr_crop", broken)
    result = OcrResult(detected_doc_type=DocType.RESIDENT_ABSTRACT, confidence=1.0, engine="pdftext",
                       fields={"발급일": "2026-03-03"})
    _cap_text_ocr_mismatch(result, str(_pdf(tmp_path / "plain.pdf", _words())))
    assert result.confidence == 0.4 and result.fallback_reason == "TEXT_OCR_UNCHECKED:RuntimeError"


def test_page_limit_goes_to_review(tmp_path, monkeypatch):
    from engine_v2.pipeline import limits

    _with_shown(monkeypatch, tmp_path, lambda p: _pdf(p, _words()))
    monkeypatch.setattr(limits, "MAX_OCR_PAGES", 0)
    result = OcrResult(detected_doc_type=DocType.RESIDENT_ABSTRACT, confidence=1.0, engine="pdftext",
                       fields={"발급일": "2026-03-03"})
    _cap_text_ocr_mismatch(result, str(_pdf(tmp_path / "plain.pdf", _words())))
    assert result.fallback_reason == "TEXT_OCR_UNCHECKED:PAGES"


@pytest.mark.parametrize("result", [
    OcrResult(detected_doc_type=DocType.RESIDENT_ABSTRACT, confidence=0.4, fields={"발급일": "2026-03-03"}, engine="pdftext"),
    OcrResult(detected_doc_type=DocType.NHIS_PAYMENT, confidence=1.0, fields={"발급일": "2026-03-03"}, engine="pdftext"),
    OcrResult(detected_doc_type=DocType.RESIDENT_ABSTRACT, confidence=1.0, fields={"발급일": "2026-03-03"}, engine="own"),
    OcrResult(detected_doc_type=DocType.RESIDENT_ABSTRACT, confidence=1.0, fields={"발급일": "2026-03-03"}, tier="fixture",
              engine="fixture"),
], ids=["already_review", "other_document_type", "scan_ocr_read", "fixture_tier"])
def test_out_of_scope_results_are_not_opened(tmp_path, monkeypatch, result):
    monkeypatch.setenv("ENGINE_V2_OCR", "own")
    monkeypatch.setattr(localocr, "text_values_not_shown", lambda *a: pytest.fail("must not run"))
    before = (result.confidence, result.fallback_reason)
    _cap_text_ocr_mismatch(result, str(_pdf(tmp_path / "plain.pdf", _words())))
    assert (result.confidence, result.fallback_reason) == before


def test_missing_file_is_not_opened(monkeypatch):
    monkeypatch.setenv("ENGINE_V2_OCR", "own")
    monkeypatch.setattr(localocr, "text_values_not_shown", lambda *a: pytest.fail("must not run"))
    result = OcrResult(detected_doc_type=DocType.RESIDENT_ABSTRACT, confidence=1.0, engine="pdftext",
                       fields={"발급일": "2026-03-03"})
    _cap_text_ocr_mismatch(result, "/__no_such_dir__/page.pdf")
    assert result.confidence == 1.0


def test_too_many_places_goes_to_review_without_ocr(tmp_path, monkeypatch):
    """글자층에 같은 값을 아주 많이 넣은 PDF는 자리마다 OCR하지 않는다(판독 자리를 시한까지 붙잡지 않게) — 확인필요."""
    monkeypatch.setenv("ENGINE_V2_OCR", "own")
    monkeypatch.setattr(localocr, "_ocr_crop", lambda *a: pytest.fail("must not OCR"))
    words = _words() + [T.wd(7.0, 60.0 + (i % 30) * 0.6, sample.NAME, 1.0, 10) for i in range(localocr.MAX_TEXT_OCR_PLACES)]
    result = OcrResult(detected_doc_type=DocType.RESIDENT_ABSTRACT, confidence=1.0, engine="pdftext",
                       fields={"초본신청인성명": sample.NAME})
    _cap_text_ocr_mismatch(result, str(_pdf(tmp_path / "many.pdf", words)))
    assert result.confidence == 0.4 and result.fallback_reason == "TEXT_OCR_UNCHECKED:PLACES"


def test_test_double_reader_is_not_used(tmp_path, monkeypatch):
    """시험이 own 판독기를 가짜로 바꿔 끼운 프로세스에서는 대조하지 않는다(가짜는 그림과 무관한 단어를 돌려준다)."""
    from engine_v2.pipeline import ocr as v2ocr

    monkeypatch.setenv("ENGINE_V2_OCR", "own")
    monkeypatch.setitem(v2ocr.ENGINES, "own", lambda png, size: [])
    monkeypatch.setattr(localocr, "text_values_not_shown", lambda *a: pytest.fail("must not run"))
    result = OcrResult(detected_doc_type=DocType.RESIDENT_ABSTRACT, confidence=1.0, engine="pdftext",
                       fields={"발급일": "2026-03-03"})
    _cap_text_ocr_mismatch(result, str(_pdf(tmp_path / "plain.pdf", _words())))
    assert result.confidence == 1.0


def test_page_without_marker_is_not_compared(tmp_path, monkeypatch):
    """쪽표기를 못 읽은 쪽은 쪽표기자료에 null로 온다. 그 항목은 건너뛴다(11-30 실측: TypeError로 확인 불가가 되던 결함)."""
    _with_shown(monkeypatch, tmp_path, lambda p: _pdf(p, _words()))
    fields = {"발급일": "2026-03-03", "쪽표기자료": '{"markers": [[1, 1], null], "confidence": 0.0}'}
    assert localocr.text_values_not_shown(_pdf(tmp_path / "plain.pdf", _words()), fields, "own") == []


@pytest.mark.parametrize("raw, shown", [("10/10", "1 0/10"), ("1 / 1", "1 / 1"), ("1 /3", "1 /3")])
def test_ocr_spacing_inside_a_page_marker_is_ignored(raw, shown):
    assert localocr._shows_same("mark", raw, shown)


def test_wider_context_is_tried_before_calling_it_different(tmp_path, monkeypatch):
    """첫 둘레에서 못 읽은 값도 넓은 둘레에서 같게 보이면 대조 통과. 두 둘레 모두 다르면 불일치."""
    monkeypatch.setenv("ENGINE_V2_OCR", "own")
    contexts = []

    def shown_at(page, rect, engine, context=localocr._SHOWN_CONTEXTS[0]):
        contexts.append(context)
        return "" if context == localocr._SHOWN_CONTEXTS[0] else "2026년 03월 03일"
    monkeypatch.setattr(localocr, "_shown_at", shown_at)
    path = _pdf(tmp_path / "plain.pdf", _words())
    assert localocr.text_values_not_shown(path, {"발급일": "2026-03-03"}, "own") == []
    assert set(contexts) == set(localocr._SHOWN_CONTEXTS)
    monkeypatch.setattr(localocr, "_shown_at", lambda *a, **k: "2025년 12월 01일")
    assert localocr.text_values_not_shown(path, {"발급일": "2026-03-03"}, "own") == ["issue"]


def test_marker_inside_a_date_is_not_a_page_marker():
    """'2026/01/03' 안의 '01/03'처럼 날짜 조각은 쪽표기 자리로 보지 않는다(앞뒤가 숫자가 아닐 때만)."""
    assert [(m[1], m[2]) for m in localocr._TEXT_MARK.finditer("2026/01/03 1 / 3")] == [("1", "3")]


# ------------------------------------------------------------------------------- 실제 PP-OCRv5 ONNX (모델이 있을 때)

def _own_models_present() -> bool:
    from engine_v2.pipeline.ocr import own
    from engine_v2.tools.fetch_own_models import ASSETS

    return all((own.MODEL_DIR / name).is_file() for name in ASSETS)


real_ocr = pytest.mark.skipif(not _own_models_present(), reason="own OCR 모델 없음(engine_v2.tools.fetch_own_models)")


@real_ocr
@pytest.mark.parametrize("program", PROGRAM_CODES)
@pytest.mark.parametrize("case", sorted(ATTACKS))
def test_real_ocr_vetoes_attacks(tmp_path, monkeypatch, program, case):
    monkeypatch.setenv("ENGINE_V2_OCR", "own")
    build, _, kind = ATTACKS[case]
    ocr, check = _verdict(build(tmp_path / f"{case}.pdf"), program)
    assert check.status != "PASS"
    assert "TEXT_OCR_MISMATCH:" in ocr.fallback_reason and kind in ocr.fallback_reason


@real_ocr
@pytest.mark.parametrize("program", PROGRAM_CODES)
@pytest.mark.parametrize("case", ["plain", "dark_gray_text", "table_rules_after_text", "rotated_page",
                                  "printed_through_form_xobject"])
def test_real_ocr_keeps_normal_pass(tmp_path, monkeypatch, program, case):
    from demo.backend.tests.test_text_shown_consistency import NORMAL

    monkeypatch.setenv("ENGINE_V2_OCR", "own")
    ocr, check = _verdict(NORMAL[case](tmp_path / f"{case}.pdf"), program)
    assert check.status == "PASS", (case, [f.code for f in check.findings], ocr.fallback_reason)
    assert not ocr.fallback_reason
