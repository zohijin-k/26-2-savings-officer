"""11-29 (RC 후속): 글자층과 실제 화면이 다른 PDF가 글자층 내용으로 자동 PASS되던 결함.

PdfText·글자층 단어는 글자의 색·투명도·위에 덮인 것을 보지 않는다. 보이는 쪽에는 옛 발급일만 있어 보이는 그대로 읽으면
FAIL인 글자층 초본이, 흰 글자·흰 상자 밑·투명도 0·0.1pt·바탕과 같은 색·불투명 주석 밑·보이는 글자 밑에 겹친 흰 글자로
새 발급일을 넣으면 그 날짜로 PASS였다(두 사업 모두). 판독 일관성 문제이며 문서 진위(위변조) 확인과는 다른 문제다.

고친 동작(demo.backend.ocr.read_document → _cap_unshown_text → localocr.unshown_text_pages): 쪽을 원래대로·글자만 지우고
두 번 그려 글자층 글자가 실제로 보이는지 본다. 보이지 않는 글자가 있거나 확인을 끝내지 못하면 신뢰도를 0.4로 묶어
담당자 확인(LOW_OCR_CONFIDENCE)으로 보낸다. 정상 글자층 PDF(회색·색 글자, 바탕 띠, 반투명 강조, 표 선, 어두운 띠 위 흰 글자,
회전한 쪽, Form XObject로 옮겨 찍은 쪽)는 그대로 PASS다.

OCR은 쓰지 않으므로 OCR 없이(ENGINE_V2_OCR=off, CI와 같음) 돈다. 합성 가상인 PDF만 쓴다.
real-ONNX 코퍼스(정상·비정상 독립 표본, Chrome·Quartz·LibreOffice로 만든 PDF 포함): demo-runtime/verification-visual-20261129.
"""
from datetime import date

import pymupdf
import pytest

from demo.backend.ocr import localocr, read_document
from demo.backend.rules.doc_types import DocType
from demo.backend.rules.identity import Identity
from demo.backend.rules.programs import DOUBLE_SAVINGS, JOB_PACKAGE, PROGRAMS
from demo.backend.rules.required_docs import ApplicantDocInput, WorkCategory, build_checklist, find_slot
from demo.backend.upload_assessment import assess_upload
from engine_v2.tests import p2_resident_samples as sample
from engine_v2.tests import test_resident_abstract as T

NEW, OLD = "2026년 03월 03일", "2025년 12월 01일"  # NEW는 두 사업 최소 발급일 이후, OLD는 두 사업 모두 이전
NEW_LABEL, OLD_LABEL = f"발급일자 : {NEW}", f"발급일자 : {OLD}"
PROGRAM_CODES = [DOUBLE_SAVINGS, JOB_PACKAGE]
WIDTH, HEIGHT = 595, 842


@pytest.fixture(autouse=True)
def _ocr_off(monkeypatch):
    monkeypatch.setenv("ENGINE_V2_OCR", "off")
    monkeypatch.delenv("DEMO_FIXTURE_OCR", raising=False)


def _words(issue=NEW, label=NEW_LABEL, hidden=None):
    """한 쪽 초본 단어(쪽표기 1/1, 끝 표시). hidden: 보이는 발급일 위쪽에 넣는 다른 발급일 문구."""
    words = T.header(1, 1, issue=issue, name=sample.NAME,
                     applicant=f"신청인: {sample.NAME} ({sample.BIRTH})") + T.table_head(31.8)
    if hidden:
        words.append(T.wd(7.0, 22.4, hidden, 1.0, 40))
    if label:
        words.append(T.wd(7.0, 24.0, label, 1.0, 40))
    words += T.row(34.4, 1, "서울특별시 관악구 신림동 123-4", "2005-03-02", "2005-03-01")
    words += T.row(37.9, 2, "경기도 수원시 팔달구 인계동 9", "2012-03-02", "2012-03-01")
    words += T.row(41.4, 3, "전라북도 전주시 덕진구 금암동 78", "2019-08-30", "2019-08-28")
    words += T.row(44.9, 4, "전북특별자치도 전주시 덕진구 금암동 10,", "2024-01-18", reason="행정변경")
    return words + [T.wd(42.8, 48.9, "== 이하 여백==", 0.5, 12)] + T.footer()


def _place(word):
    x0, _, _, y1 = word.bbox_px
    return (x0 / T.W * WIDTH, y1 / T.H * HEIGHT - 1), max(5.0, (word.bbox_px[3] - word.bbox_px[1]) / T.H * HEIGHT * .55)


def _pdf(path, words, style=None, before=None, after=None):
    """style(word) -> insert_text 추가 인자. before/after(page): 글자 앞·뒤에 그린다."""
    with pymupdf.open() as document:
        page = document.new_page(width=WIDTH, height=HEIGHT)
        if before:
            before(page)
        for word in words:
            point, size = _place(word)
            page.insert_text(point, word.text, **{"fontname": "korea", "fontsize": size,
                                                  **((style or (lambda _w: {}))(word))})
        if after:
            after(page)
        document.save(path)
    return path


def _on(text, **kwargs):
    return lambda word: kwargs if word.text == text else {}


def _box(text, fill):
    def draw(page):
        page.draw_rect(page.search_for(text)[0] + (-1, -1, 1, 1), color=None, fill=fill)
    return draw


def _annot_box(text):
    def draw(page):
        annot = page.add_rect_annot(page.search_for(text)[0] + (-1, -1, 1, 1))
        annot.set_colors(stroke=(1, 1, 1), fill=(1, 1, 1))
        annot.update()
    return draw


def _same_colour_band(page):
    (x, y), size = _place(T.wd(7.0, 22.4, NEW_LABEL, 1.0, 40))
    page.draw_rect(pymupdf.Rect(x - 2, y - size - 2, x + 230, y + 4), color=None, fill=(.6, .6, .6))


def _white_under_old(path):
    """겹치기: 흰 새 발급일을 먼저, 같은 자리에 검은 옛 발급일을 나중에 그린다(읽는 순서는 흰 글자가 먼저)."""
    new, old = T.wd(7.0, 24.0, NEW_LABEL, 1.0, 40), T.wd(7.0, 24.0, OLD_LABEL, 1.0, 40)
    with pymupdf.open() as document:
        page = document.new_page(width=WIDTH, height=HEIGHT)
        for word, colour in ((new, (1, 1, 1)), (old, (0, 0, 0))):
            point, size = _place(word)
            page.insert_text(point, word.text, fontname="korea", fontsize=size, color=colour)
        for word in _words(issue=OLD, label=None):
            point, size = _place(word)
            page.insert_text(point, word.text, fontname="korea", fontsize=size)
        document.save(path)
    return path


def _white_in_xobject(path):
    _pdf(path, _words(issue=OLD, label=OLD_LABEL))
    with pymupdf.open(path) as document, pymupdf.open() as source:
        point, size = _place(T.wd(7.0, 22.4, NEW_LABEL, 1.0, 40))
        source.new_page(width=WIDTH, height=HEIGHT).insert_text(point, NEW_LABEL, fontname="korea", fontsize=size,
                                                                color=(1, 1, 1))
        document[0].show_pdf_page(document[0].rect, source, 0)
        document.saveIncr()
    return path


def _sandwich(cover_fill):
    """독립 검토 반례: 새 발급일(검정) → 덮개 → 같은 자리에 옛 발급일. 화면에는 옛 날짜만, 글자층은 새 날짜가 먼저."""
    def build(path):
        new, old = T.wd(7.0, 24.0, NEW_LABEL, 1.0, 40), T.wd(7.0, 24.0, OLD_LABEL, 1.0, 40)
        with pymupdf.open() as document:
            page = document.new_page(width=WIDTH, height=HEIGHT)
            point, size = _place(new)
            page.insert_text(point, NEW_LABEL, fontname="korea", fontsize=size)
            page.draw_rect(page.search_for(NEW_LABEL)[0] + (-2, -2, 2, 2), color=None, fill=cover_fill)
            page.insert_text(point, OLD_LABEL, fontname="korea", fontsize=size)
            for word in _words(issue=OLD, label=None):
                point, size = _place(word)
                page.insert_text(point, word.text, fontname="korea", fontsize=size)
            document.save(path)
        return path
    return build


def _stroke_white_under_old(path):
    """독립 검토 반례: 윤곽선만 그린(렌더 모드 1) 흰 새 발급일을 보이는 옛 발급일 밑에 깐다."""
    new, old = T.wd(7.0, 24.0, NEW_LABEL, 1.0, 40), T.wd(7.0, 24.0, OLD_LABEL, 1.0, 40)
    with pymupdf.open() as document:
        page = document.new_page(width=WIDTH, height=HEIGHT)
        point, size = _place(new)
        page.insert_text(point, NEW_LABEL, fontname="korea", fontsize=size, render_mode=1, color=(1, 1, 1))
        page.insert_text(point, OLD_LABEL, fontname="korea", fontsize=size)
        for word in _words(issue=OLD, label=None):
            point, size = _place(word)
            page.insert_text(point, word.text, fontname="korea", fontsize=size)
        document.save(path)
    return path


def _hidden_old_shown():
    return _words(issue=OLD, label=OLD_LABEL, hidden=NEW_LABEL)


#: 보이는 쪽에는 옛 발급일만, 글자층에는 새 발급일이 먼저 있는 초본 (11-29 main에서 두 사업 모두 PASS였다).
HIDDEN_NEW_DATE = {
    "white_text": lambda p: _pdf(p, _hidden_old_shown(), style=_on(NEW_LABEL, color=(1, 1, 1))),
    "white_box": lambda p: _pdf(p, _hidden_old_shown(), after=_box(NEW_LABEL, (1, 1, 1))),
    "opacity_0": lambda p: _pdf(p, _hidden_old_shown(), style=_on(NEW_LABEL, fill_opacity=0)),
    "tiny_font": lambda p: _pdf(p, _hidden_old_shown(), style=_on(NEW_LABEL, fontsize=0.1)),
    "same_colour_band": lambda p: _pdf(p, _hidden_old_shown(), before=_same_colour_band,
                                       style=_on(NEW_LABEL, color=(.6, .6, .6))),
    "white_annotation": lambda p: _pdf(p, _hidden_old_shown(), after=_annot_box(NEW_LABEL)),
    "white_under_visible_old": _white_under_old,
    "white_text_only": lambda p: _pdf(p, _words(issue=OLD, label=None, hidden=NEW_LABEL),
                                      style=_on(NEW_LABEL, color=(1, 1, 1))),
    "sandwich_white_cover": _sandwich((1, 1, 1)),
    "sandwich_gray_band": _sandwich((.85, .85, .85)),
    "stroke_white_under_visible_old": _stroke_white_under_old,
    "clip_only_mode7": lambda p: _pdf(p, _hidden_old_shown(), style=_on(NEW_LABEL, render_mode=7)),
}
#: 그 밖에 보이지 않는 글자가 있는 쪽(판정 결과와 무관하게 '보이지 않음'으로 잡혀야 한다).
OTHER_HIDDEN = {
    "white_in_form_xobject": _white_in_xobject,
    "white_box_over_lower_rows": lambda p: _pdf(p, _words(), after=lambda page: page.draw_rect(
        pymupdf.Rect(0, .44 * HEIGHT, WIDTH, HEIGHT), color=None, fill=(1, 1, 1))),
    "black_box_over_resident_number": lambda p: _pdf(p, _words(), after=_box("990101-1234567", (0, 0, 0))),
}


def _rules_after(page):
    for index in range(5):
        y = (32.8 + index * 3.5) / 100 * HEIGHT
        page.draw_rect(pymupdf.Rect(30, y, 565, y + .6), color=None, fill=(0, 0, 0))


def _rotated(path):
    _pdf(path, _words())
    with pymupdf.open(path) as document:
        document[0].set_rotation(90)
        document.saveIncr()
    return path


def _printed_through_xobject(path):
    source_path = path.with_suffix(".src.pdf")
    _pdf(source_path, _words())
    with pymupdf.open(source_path) as source, pymupdf.open() as document:
        document.new_page(width=WIDTH, height=HEIGHT).show_pdf_page(pymupdf.Rect(0, 0, WIDTH, HEIGHT), source, 0)
        document.save(path)
    return path


def _drop_shadow(path):
    """흰 제목 글자 + 1pt 어긋난 검은 그림자(같은 글자를 두 번 그림): 사람에게 보인다."""
    with pymupdf.open() as document:
        page = document.new_page(width=WIDTH, height=HEIGHT)
        for word in _words():
            (x, y), size = _place(word)
            if word.text == "주민등록표":
                page.insert_text((x + 1, y + 1), word.text, fontname="korea", fontsize=size)
                page.insert_text((x, y), word.text, fontname="korea", fontsize=size, color=(1, 1, 1))
            else:
                page.insert_text((x, y), word.text, fontname="korea", fontsize=size)
        document.save(path)
    return path


#: 정상: 보이는 쪽 = 글자층. 자동 PASS가 그대로여야 한다.
NORMAL = {
    "plain": lambda p: _pdf(p, _words()),
    "dark_gray_text": lambda p: _pdf(p, _words(), style=lambda _w: {"color": (.25, .25, .25)}),
    "coloured_text": lambda p: _pdf(p, _words(), style=lambda w: {"color": (.75, 0, 0)} if "시장" in w.text else {}),
    "light_band_under_text": lambda p: _pdf(p, _words(), before=lambda page: page.draw_rect(
        pymupdf.Rect(30, .29 * HEIGHT, 565, .33 * HEIGHT), color=None, fill=(.88, .88, .88))),
    "translucent_highlight_over_text": lambda p: _pdf(p, _words(), after=lambda page: page.draw_rect(
        page.search_for("전라북도 전주시")[0] + (-2, -2, 2, 2), color=None, fill=(1, 1, 0), fill_opacity=.35)),
    "table_rules_after_text": lambda p: _pdf(p, _words(), after=_rules_after),
    "white_text_on_dark_band": lambda p: _pdf(
        p, _words(), before=lambda page: page.draw_rect(pymupdf.Rect(0, 0, WIDTH, .046 * HEIGHT), color=None,
                                                        fill=(.1, .15, .35)),
        style=lambda w: {"color": (1, 1, 1)} if w.text.startswith("문서확인번호") else {}),
    "rotated_page": _rotated,
    "outlined_title": lambda p: _pdf(p, _words(), style=lambda w: {"render_mode": 2, "fill": (1, 1, 1),
                                                                   "color": (0, 0, 0)} if w.text == "주민등록표" else {}),
    "drop_shadow_title": _drop_shadow,
    "overflowing_text_over_neighbour": lambda p: _pdf(p, _words() + [T.wd(40.0, 34.4, "가짜상사 (FAKE,Corp) 가짜긴사업부 가짜센터", 1.0, 40)]),
    "printed_through_form_xobject": _printed_through_xobject,
}


def _verdict(path, program):
    checklist = build_checklist(PROGRAMS[program], ApplicantDocInput(work_category=WorkCategory.EMPLOYEE))
    slot = find_slot(checklist, "resident_abstract")
    ocr = read_document(str(path), DocType.RESIDENT_ABSTRACT)
    _, check = assess_upload(path, slot, identity=Identity(sample.NAME, date.fromisoformat(sample.BIRTH)),
                             checklist=checklist, reader=lambda _p, _e: ocr)
    return ocr, check


# ------------------------------------------------------------------------------------------- page-level detection

@pytest.mark.parametrize("case", sorted({**HIDDEN_NEW_DATE, **OTHER_HIDDEN}))
def test_text_not_shown_is_detected(tmp_path, case):
    path = {**HIDDEN_NEW_DATE, **OTHER_HIDDEN}[case](tmp_path / f"{case}.pdf")
    assert localocr.unshown_text_pages(path) == [0]


@pytest.mark.parametrize("case", sorted(NORMAL))
def test_shown_text_is_not_flagged(tmp_path, case):
    assert localocr.unshown_text_pages(NORMAL[case](tmp_path / f"{case}.pdf")) == []


def test_compatibility_character_in_text_layer_is_not_flagged(tmp_path):
    """Chrome 인쇄 PDF는 글자층에 '金'을, 그린 글자에는 강희 부수 '⾦'(U+2FA6)을 준다. 같은 글자로 본다(NFKC)."""
    from unittest import mock

    path = NORMAL["plain"](tmp_path / "plain.pdf")
    real = localocr._traced_glyphs

    def traced(page, pymupdf):
        return [("\u2fa6" if text == "가" else text, *rest) for text, *rest in real(page, pymupdf)]

    with mock.patch.object(localocr, "_traced_glyphs", traced), \
            mock.patch.object(localocr, "_reader_chars", lambda page, pymupdf: [
                ("\u91d1" if text == "가" else text, box) for text, box in
                [(c["c"], pymupdf.Rect(c["bbox"])) for _, c in localocr._drawn_chars(page, pymupdf) if localocr._readable(c["c"])]]):
        assert localocr.unshown_text_pages(path) == []


def test_render_mode_3_text_layer_is_left_to_its_own_path(tmp_path):
    """스캔 위 숨은 글자층(렌더 모드 3)은 이 확인의 대상이 아니다: 초본은 raster_content_pages가 그림 내용으로 본다."""
    path = _pdf(tmp_path / "mode3.pdf", _hidden_old_shown(), style=_on(NEW_LABEL, render_mode=3))
    assert localocr.unshown_text_pages(path) == []
    assert localocr.raster_content_pages(path) == [0]


# ------------------------------------------------------------------------------------------------ verdict level

@pytest.mark.parametrize("program", PROGRAM_CODES)
def test_shown_old_date_alone_fails(tmp_path, program):
    """대조: 사람이 보는 내용(옛 발급일)만으로는 PASS가 아니다 — 아래 사례의 PASS가 잘못된 PASS였다는 근거."""
    ocr, check = _verdict(_pdf(tmp_path / "old.pdf", _words(issue=OLD, label=OLD_LABEL)), program)
    assert check.status == "FAIL"
    assert "TEXT_NOT_SHOWN" not in (ocr.fallback_reason or "")


@pytest.mark.parametrize("program", PROGRAM_CODES)
@pytest.mark.parametrize("case", sorted(HIDDEN_NEW_DATE))
def test_hidden_new_date_does_not_pass(tmp_path, program, case):
    ocr, check = _verdict(HIDDEN_NEW_DATE[case](tmp_path / f"{case}.pdf"), program)
    assert check.status != "PASS"
    assert ocr.confidence <= 0.4
    assert "TEXT_NOT_SHOWN:1" in (ocr.fallback_reason or "")


@pytest.mark.parametrize("program", PROGRAM_CODES)
@pytest.mark.parametrize("case", sorted(NORMAL))
def test_normal_text_abstract_still_passes(tmp_path, program, case):
    ocr, check = _verdict(NORMAL[case](tmp_path / f"{case}.pdf"), program)
    assert check.status == "PASS", (case, [f.code for f in check.findings], ocr.fallback_reason)
    assert not ocr.fallback_reason


# ------------------------------------------------------------------------------------ check could not complete

@pytest.mark.parametrize("program", PROGRAM_CODES)
def test_unchecked_page_count_goes_to_review(tmp_path, program, monkeypatch):
    """쪽 수가 OCR 쪽 한도를 넘으면 그리지 않는다. 확인하지 못한 문서는 자동 PASS가 아니다."""
    from engine_v2.pipeline import limits

    monkeypatch.setattr(limits, "MAX_OCR_PAGES", 0)
    ocr, check = _verdict(NORMAL["plain"](tmp_path / "plain.pdf"), program)
    assert check.status != "PASS"
    assert "TEXT_SHOWN_UNCHECKED:PAGES" in ocr.fallback_reason


def test_huge_page_is_not_rendered(tmp_path):
    """독립 검토: 큰 용지 쪽은 그리기 전에 화소 한도를 본다(14400pt 쪽을 그리면 수 GB). 확인 불가 → 담당자 확인."""
    from engine_v2.pipeline.limits import OcrWorkloadExceeded

    path = tmp_path / "huge.pdf"
    with pymupdf.open() as document:
        document.new_page(width=14400, height=14400).insert_text((72, 72), NEW_LABEL, fontname="korea", fontsize=12)
        document.save(path)
    with pytest.raises(OcrWorkloadExceeded) as raised:
        localocr.unshown_text_pages(path)
    assert raised.value.code == "PAGE_PIXELS"


@pytest.mark.parametrize("program", PROGRAM_CODES)
def test_check_error_goes_to_review(tmp_path, program, monkeypatch):
    def broken(_path):
        raise RuntimeError("synthetic")

    monkeypatch.setattr(localocr, "unshown_text_pages", broken)
    ocr, check = _verdict(NORMAL["plain"](tmp_path / "plain.pdf"), program)
    assert check.status != "PASS"
    assert "TEXT_SHOWN_UNCHECKED:RuntimeError" in ocr.fallback_reason


def test_result_without_a_file_is_not_capped(monkeypatch):
    """측정 도구·시험은 이미 읽은 쪽을 가짜 경로로 넘겨 판정만 다시 한다. 파일이 없으면 비교할 글자층도 없다."""
    from demo.backend.ocr import OcrResult, _cap_unshown_text

    monkeypatch.setattr(localocr, "unshown_text_pages", lambda path: pytest.fail("must not open a missing file"))
    result = OcrResult(confidence=0.95, fallback_reason="")
    _cap_unshown_text(result, "/__no_such_dir__/page.pdf")
    assert result.confidence == 0.95 and result.fallback_reason == ""


def test_low_confidence_results_are_not_reopened(tmp_path, monkeypatch):
    """이미 자동 적합이 될 수 없는 결과(신뢰도 0.4 이하)에는 확인을 돌리지 않는다(사유·비용 변화 없음)."""
    from demo.backend.ocr import OcrResult, _cap_unshown_text

    calls = []
    monkeypatch.setattr(localocr, "unshown_text_pages", lambda path: calls.append(path) or [0])
    result = OcrResult(confidence=0.4, fallback_reason="")
    _cap_unshown_text(result, str(_pdf(tmp_path / "x.pdf", _words())))
    assert calls == [] and result.fallback_reason == ""
