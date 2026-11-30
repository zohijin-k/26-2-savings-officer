"""11-29 image-free text-layer 주민등록초본: two ways a provably incomplete file still reached PASS.

Both read paths below never call OCR, so these tests run with OCR off (as in CI). Synthetic 가상인 PDFs only.

1. Spaced page marker ('1 / 3'): text-layer words split on spaces, so the extractor's one-word ``n/N`` marker was never
   seen, and the first page of a three-page text 초본 passed like a marker-less one-page form. OCR reads the same marker as
   one line box. ``_join_page_marks`` joins only 2-3 adjacent words of one text line that form ``n/N``.
2. Cropped page: text below the crop box (or outside the page, or under a clip path) is not returned by the text layer,
   so a page whose lower history rows were cut away (marker 1/1 kept) passed. Text the text layer drops because it is
   not visible now counts as hidden content (``raster_content_pages``) and the file is read as it is seen, under the
   scan guard.

Real-ONNX evidence (main vs fix, both repositories): demo-runtime/verification-handoff-20261129.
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
# 11-30: '정상 서류는 다른 사유가 붙지 않는다(PASS)'를 보는 시험은 초본 자동 PASS 보류(D10, doc_check.RESIDENT_ABSTRACT_AUTO_PASS_HOLD)를
# 끄고 본다(resident_hold_off). 보류 자체는 test_resident_auto_pass_hold.py(CI 필수)가 본다.
from .resident_hold import resident_hold_off  # noqa: E402,F401 (fixture)

LABEL = "발급일자 : 2026년 03월 03일"  # PdfText reads only labeled issue dates: the label makes PASS reachable
PROGRAM_CODES = [DOUBLE_SAVINGS, JOB_PACKAGE]


@pytest.fixture(autouse=True)
def _ocr_off(monkeypatch):
    monkeypatch.setenv("ENGINE_V2_OCR", "off")
    monkeypatch.delenv("DEMO_FIXTURE_OCR", raising=False)


def _three_pages(marker="{} / {}"):
    pages = sample.resident()
    pages[0][1].words.append(T.wd(7.0, 24.0, LABEL, 1.0, 40))
    for _, result in pages:
        for word in result.words:
            if word.text in ("1/3", "2/3", "3/3"):
                word.text = marker.format(*word.text.split("/"))
    return pages


def _one_page(marker="1/1"):
    words = T.header(1, 1, issue="2026년 03월 03일", name=sample.NAME,
                     applicant=f"신청인: {sample.NAME} ({sample.BIRTH})") + T.table_head(31.8)
    words = [T.wd(79.4, 3.3, marker, 1.0, 3) if word.text == "1/1" else word for word in words]
    words.append(T.wd(7.0, 24.0, LABEL, 1.0, 40))
    words += T.row(34.4, 1, "서울특별시 관악구 신림동 123-4", "2005-03-02", "2005-03-01")
    words += T.row(37.9, 2, "경기도 수원시 팔달구 인계동 9", "2012-03-02", "2012-03-01")
    words += T.row(41.4, 3, "전라북도 전주시 덕진구 금암동 78", "2019-08-30", "2019-08-28")
    words += T.row(44.9, 4, "전북특별자치도 전주시 덕진구 금암동 10,", "2024-01-18", reason="행정변경")
    words += [T.wd(42.8, 48.9, "== 이하 여백==", 0.5, 12)] + T.footer()
    return [T.page(0, words)]


def _pdf(path, pages, crop_bottom=None):
    with pymupdf.open() as document:
        for page_image, result in pages:
            page = document.new_page(width=595, height=842)
            width, height = page_image.pixel_size
            for word in result.words:
                x0, y0, x1, y1 = word.bbox_px
                page.insert_text((x0 / width * 595, y1 / height * 842 - 1), word.text, fontname="korea",
                                 fontsize=max(5.0, (y1 - y0) / height * 842 * .55))
            if crop_bottom is not None:
                page.set_cropbox(pymupdf.Rect(0, 0, 595, crop_bottom * 842))
        document.save(path)
    return path


def _verdict(path, program):
    checklist = build_checklist(PROGRAMS[program], ApplicantDocInput(work_category=WorkCategory.EMPLOYEE))
    slot = find_slot(checklist, "resident_abstract")
    ocr = read_document(str(path), DocType.RESIDENT_ABSTRACT)
    _, check = assess_upload(path, slot, identity=Identity(sample.NAME, date.fromisoformat(sample.BIRTH)),
                             checklist=checklist, reader=lambda _p, _e: ocr)
    return ocr, check


# --------------------------------------------------------------------------------------------- spaced page marker

@pytest.mark.parametrize("program", PROGRAM_CODES)
@pytest.mark.parametrize("marker", ["{} / {}", "{} /{}", "{}/ {}"])
@pytest.mark.parametrize("drop", [[1, 2], [1], [2]])  # only page 1 left; middle page missing; last page missing
def test_spaced_page_marker_still_finds_missing_pages(tmp_path, program, marker, drop):
    pages = [page for index, page in enumerate(_three_pages(marker)) if index not in drop]
    ocr, check = _verdict(_pdf(tmp_path / "FAKE-spaced.pdf", pages), program)
    assert ocr.tier == "pdftext" and ocr.engine == "pdftext"
    assert check.status == "FAIL" and [f.code for f in check.findings] == ["PAGES_INCOMPLETE"], check.findings


@pytest.mark.parametrize("program", PROGRAM_CODES)
@pytest.mark.parametrize("pages", ["three", "one"])
@pytest.mark.usefixtures("resident_hold_off")
def test_complete_text_abstract_with_spaced_markers_still_passes(tmp_path, program, pages):
    built = _three_pages() if pages == "three" else _one_page("1 / 1")
    ocr, check = _verdict(_pdf(tmp_path / "FAKE-spaced-complete.pdf", built), program)
    assert ocr.tier == "pdftext" and ocr.fields["발급일"] == "2026-03-03"
    assert check.status == "PASS", check.findings


def test_join_page_marks_joins_only_page_marker_pieces_of_one_line():
    def word(text, line, number, x=0.0):
        return (x, 0.0, x + 5.0, 5.0, text, 0, line, number)

    joined = localocr._join_page_marks([word("1", 0, 0, 80), word("/", 0, 1, 85), word("3", 0, 2, 90)])
    assert [w[4] for w in joined] == ["1/3"] and joined[0][:4] == (80, 0.0, 95.0, 5.0)
    assert [w[4] for w in localocr._join_page_marks([word("12", 0, 0), word("/12", 0, 1)])] == ["12/12"]
    # pieces on different lines, dates, ranges, other words and an already complete marker stay as they are
    kept = [word("1", 0, 0), word("/", 1, 0), word("3", 1, 1), word("2024-01-18", 2, 0), word("-", 2, 1),
            word("5", 2, 2), word("본인", 3, 0), word("3/", 4, 0), word("100", 4, 1),
            word("1/3", 5, 0), word("2", 5, 1), word("5", 6, 0), word("1/3", 6, 1)]
    assert localocr._join_page_marks(kept) == kept


# ----------------------------------------------------------------------------------------------- cropped page

@pytest.mark.parametrize("program", PROGRAM_CODES)
def test_cropped_text_abstract_is_never_passed(tmp_path, program):
    path = _pdf(tmp_path / "FAKE-cropped.pdf", _one_page(), crop_bottom=.43)  # rows 3-4 and 이하 여백 cut away
    assert localocr.raster_content_pages(path) == [0]
    ocr, check = _verdict(path, program)
    # read as seen (render OCR, off here) → confidence-0 review; never the first-page text layer
    assert ocr.tier == "localocr" and ocr.fallback_reason.startswith("RENDER_RETRY_FAILED:TEXT_RASTER_CONTENT")
    assert check.status == "NEEDS_REVIEW"


@pytest.mark.parametrize("program", PROGRAM_CODES)
def test_rows_hidden_by_a_clip_path_are_never_passed(tmp_path, program):
    """Top 43% of the complete page placed on A4 through a clipped form (print a cropped page): rows 3-4 drop out."""
    source = _pdf(tmp_path / "FAKE-whole.pdf", _one_page())
    with pymupdf.open() as document, pymupdf.open(source) as whole:
        document.new_page(width=595, height=842).show_pdf_page(
            pymupdf.Rect(0, 0, 595, 842 * .43), whole, 0, clip=pymupdf.Rect(0, 0, 595, 842 * .43))
        document.save(tmp_path / "FAKE-clipped.pdf")
    assert localocr.raster_content_pages(tmp_path / "FAKE-clipped.pdf") == [0]
    ocr, check = _verdict(tmp_path / "FAKE-clipped.pdf", program)
    assert ocr.tier == "localocr" and check.status == "NEEDS_REVIEW"


def test_user_unit_does_not_hide_visible_text(tmp_path):
    path = _pdf(tmp_path / "FAKE-whole.pdf", _one_page())
    with pymupdf.open(path) as document:
        document.xref_set_key(document[0].xref, "UserUnit", "2")
        document.save(tmp_path / "FAKE-userunit.pdf")
    assert localocr.raster_content_pages(tmp_path / "FAKE-userunit.pdf") == []


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_text_inside_the_visible_area_is_not_hidden_content(tmp_path, rotation):
    path = _pdf(tmp_path / "FAKE-whole.pdf", _one_page())
    with pymupdf.open(path) as document:
        document[0].set_rotation(rotation)
        document[0].set_cropbox(pymupdf.Rect(20, 20, 575, 822))  # margins only: every word stays visible
        document.save(tmp_path / "FAKE-rotated.pdf")
    assert localocr.raster_content_pages(tmp_path / "FAKE-rotated.pdf") == []
    with pymupdf.open(path) as document:
        document[0].set_rotation(rotation)
        document[0].set_cropbox(pymupdf.Rect(0, 100, 595, 842))  # top cut: header words outside
        document.save(tmp_path / "FAKE-topcut.pdf")
    assert localocr.raster_content_pages(tmp_path / "FAKE-topcut.pdf") == [0]
