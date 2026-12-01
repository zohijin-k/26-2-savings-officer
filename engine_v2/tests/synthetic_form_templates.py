"""Authored test forms; no institution artwork, prose or original PDF bytes."""
from dataclasses import replace
import json

import pymupdf


def interview_template(path, make_job_docs):
    coords = json.loads(make_job_docs.INTERVIEW_COORDS.read_text())["fields"]
    with pymupdf.open() as doc:
        page = doc.new_page(width=595, height=841)
        def text(x, y, value, size=10):
            page.insert_text((x, y), value, fontname="korea", fontsize=size)
        text(40, 45, "합성 시험 전용 면접확인서")
        for key, label in (("name", "성명"), ("birth", "생년월일"), ("address", "주소"),
                           ("mobile", "연락처"), ("email", "이메일")):
            field = coords[key]
            text(field["x"] - (65 if key == "birth" else 55), field["y"], label)
        for y, label in ((290, "회사명"), (320, "소재지"), (350, "업태/업종"),
                         (380, "담당자"), (420, "면접일시"), (450, "면접장소"), (480, "응시직군")):
            text(75, y, label)
        text(325, 380, "연락처")
        text(171, 420, "2026. 00. 00. 00:00~00:00", 9)
        text(70, 535, "합성 면접 참석 사실을 확인합니다")
        text(260, 575, "2026년", 12)
        year = page.search_for("2026년")[0]
        text(year.x1 + 35, 575, "월", 12)
        text(year.x1 + 84, 575, "일", 12)
        text(70, 620, "회사명 :", 12)
        text(70, 660, "담당자 :", 12)
        text(420, 660, "(서명/인)", 12)
        doc.set_metadata({"subject": "Independently authored synthetic test fixture"})
        doc.save(path)
    return path


def consent_template(path, original):
    with pymupdf.open() as doc:
        page = doc.new_page(width=595, height=841)
        page.insert_text((40, 40), "합성 시험 전용 행정정보 공동이용 사전동의서", fontname="korea", fontsize=12)
        # Asymmetric registration features make the 8 pt translated scan
        # measurable. Box outlines stress raster resampling without real ink.
        for i in range(16):
            page.draw_rect(pymupdf.Rect(40 + i * 3, 65 + i * 17, 350 + i * 5, 73 + i * 17), width=.8)
        for key in ("agree.동의함", "agree.동의하지 않음"):
            box = pymupdf.Rect(original.fields[key]["box"])
            page.draw_rect(box, width=1.5)
        doc.set_metadata({"subject": "Independently authored synthetic test fixture"})
        doc.save(path)
    return replace(original, template=path)
