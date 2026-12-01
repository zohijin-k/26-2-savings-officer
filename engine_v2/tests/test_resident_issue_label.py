"""Explicit issue labels may recover a date without guessing from history."""
from datetime import date

import pytest

from engine_v2.extractors.resident_abstract import extract
from engine_v2.tests.test_resident_abstract import header, page, table_head, row, wd


def document(labels, *, legacy=None, applicant="신청인: 나대리 (1988-02-03)"):
    words = header(1, 1, applicant=applicant)
    words = [w for w in words if "2026년" not in w.text]
    if legacy:
        words.append(wd(58, 12.8, legacy, 1))
    words += table_head(32) + row(38, 1, "전북특별자치도 전주시 합성길 4", "2024-03-02")
    words += [wd(35, 52, "== 이하 여백 ==", 1)]
    for i, label in enumerate(labels):
        words.append(wd(12, 65 + i * 4, label, 1, 45))
    return extract([page(0, words)], today=date(2026, 11, 30))


@pytest.mark.parametrize("label", ["발급일 : 2026-04-09", "발급일자:2026.04.09", "발행일 : 2026/04/09",
                                   "교부일자 : 2026년 4월 9일", "발급년월일 : 2026-04-09"])
def test_explicit_date_outside_old_header_is_recovered(label):
    result = document([label])
    assert result.fields["issue_date"].value == date(2026, 4, 9)
    assert result.fields["issue_date"].bbox is not None
    assert result.fields["name"].value == "김전북"
    assert result.fields["applicant_name"].value == "나대리"
    assert result.fields["birth_date"].value != result.fields["applicant_birth_date"].value


@pytest.mark.parametrize("labels", [[], ["2026-04-09"], ["신고일:2026-04-09"],
    ["예시 발급일:2026-04-09 를 입력"], ["발급일:2026-19-09"], ["발급일:2026-O4-09"],
    ["발급일:2026-04-09", "발급일:2026-04-10"],
    ["발급일:2026-04-09", "발급일:미확인"],
    ["발급일:2026-04-09 생년월일:1999-01-01"]])
def test_missing_ambiguous_invalid_and_prose_are_never_date_sources(labels):
    assert "issue_date" not in document(labels).fields


def test_observed_legacy_header_is_preserved():
    assert document(["발급일:2026-04-09"], legacy="2026년 11월 10일").fields["issue_date"].value == date(2026, 11, 10)


def test_no_subject_is_filled_from_requester():
    words = [w for w in header(1, 1, applicant="신청인: 나대리 (1988-02-03)")
             if w.text != "김전북" and "주민등록번호" not in w.text and "990101" not in w.text]
    result = extract([page(0, words)])
    assert "name" not in result.fields
    assert "birth_date" not in result.fields
    assert result.fields["applicant_name"].value == "나대리"
