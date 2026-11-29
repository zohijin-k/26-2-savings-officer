"""11-29: 같은 칸에 다시 올린 서류는 이전 서류와 다른 문서 번호를 받는다 (가상 자료만).

신청 화면은 업로드 응답을 120초까지만 기다리고, 그 뒤에는 칸의 문서 번호가 업로드 전과 달라졌는지로 '서버가 그 사이에
저장했는가'를 판단한다(applicant-mutation.ts `slotChange`, DocumentUpload.tsx `reconcileUpload`). 그 화면에서 미리 본 파일도
문서 번호로 서버 서류에 묶는다.

수정 전(두배적금): 교체가 이전 행을 먼저 지우고 커밋한 뒤 새 행을 넣었다. SQLite는 가장 큰 번호의 행을 지우면 그 번호를
다음 행에 다시 준다 → 교체된 서류가 이전 서류의 번호를 그대로 받았다. 응답을 놓친 업로드가 서버에 저장돼도 화면은
'바뀌지 않음'으로 보고 같은 파일을 다시 보내라고 안내했고, 이전 파일의 미리보기가 새 서류에 묶여 남았다
(실제 서버: 글자층 초본 PASS → 복잡한 문서 NEEDS_REVIEW로 바뀌었는데 번호는 그대로 55).
"""
import pymupdf
from sqlmodel import select

from demo.backend import models
from demo.backend.tests.test_portal_uploads import client, new_app  # noqa: F401 - fixture

SLOT = "resident_abstract"


def _pdf(text: str) -> bytes:
    with pymupdf.open() as document:
        document.new_page().insert_text((40, 50), text, fontname="korea")
        return document.tobytes()


def _post(client, aid, content, name):
    response = client.post(f"/api/applications/{aid}/documents", data={"slot_key": SLOT},
                           files={"file": (name, content, "application/pdf")})
    assert response.status_code == 200
    return response.json()


def _slot_ids(client, aid):
    listing = client.get(f"/api/applications/{aid}/required-documents").json()
    return [doc["document_id"] for item in listing["items"] if item["slot_key"] == SLOT for doc in item["documents"]]


def test_replacement_gets_a_new_document_id_even_when_the_old_one_was_the_newest(client):
    aid = new_app(client)
    first = _post(client, aid, _pdf("SYNTHETIC FIRST"), "FAKE-first.pdf")
    with models.get_session() as session:                     # 이전 서류가 표에서 가장 큰 번호다(번호 재사용이 일어나는 조건)
        assert max(row.id for row in session.exec(select(models.Document)).all()) == first["document_id"]
    second = _post(client, aid, _pdf("SYNTHETIC SECOND"), "FAKE-second.pdf")
    assert second["document_id"] != first["document_id"]
    assert _slot_ids(client, aid) == [second["document_id"]]  # 칸에는 새 서류 하나뿐
    # 이전 번호는 더 이상 어떤 서류도 가리키지 않는다(새 파일을 이전 번호로 열 수 없다)
    assert client.get(f"/api/files/{first['document_id']}").status_code in (403, 404)
    assert client.get(f"/api/files/{second['document_id']}").status_code == 200


def test_every_replacement_in_a_row_gets_its_own_number(client):
    aid = new_app(client)
    seen = [_post(client, aid, _pdf(f"SYNTHETIC {index}"), f"FAKE-{index}.pdf")["document_id"] for index in range(4)]
    assert len(set(seen)) == 4 and seen == sorted(seen)
    assert _slot_ids(client, aid) == [seen[-1]]
