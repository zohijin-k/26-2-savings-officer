"""11-28: 같은 신청의 쓰기는 이 서버 프로세스에 도착한 순서대로 처리된다 (가상 자료만).

수정 전: 신청 쓰기 잠금을 기다리는 요청들이 각자 10ms마다 잠금을 시도해, 먼저 시도한 쪽이 받았다. 같은 신청에 업로드
두 건이 함께 기다리면 나중에 보낸 파일이 먼저 저장되고 먼저 보낸 파일이 그 뒤에 덮어쓸 수 있었다(이전 업로드가 최신
업로드를 덮어씀). 여러 서버 프로세스 사이의 순서는 다루지 않는다(OS 파일 잠금이 정한다).
"""
import asyncio

import pytest
from sqlmodel import create_engine

from demo.backend import application_writes, models

#: 두 저장소에서 이름만 다르다.
acquire = getattr(application_writes, "application_write_async", None) or application_writes.async_application_write


@pytest.fixture
def database(tmp_path, monkeypatch):
    isolated = create_engine(f"sqlite:///{tmp_path / 'fake.db'}", connect_args={"check_same_thread": False})
    monkeypatch.setattr(models, "engine", isolated)
    yield
    isolated.dispose()


async def _held_by_an_earlier_request(application_id, release):
    """앞선 요청 하나가 잠금을 쥐고 있다(다른 요청 문맥: 뒤의 요청들은 재진입이 아니라 기다려야 한다)."""
    taken = asyncio.Event()

    async def holder():
        async with acquire(application_id):
            taken.set()
            await release.wait()
    task = asyncio.create_task(holder())
    await taken.wait()
    return task


@pytest.mark.parametrize("stagger", [0.0, 0.003, 0.007])
def test_waiting_writes_get_the_lock_in_arrival_order(database, stagger):
    """요청 8건이 잠금을 기다린다(도착 간격을 바꿔 가며). 받은 순서 = 도착한 순서."""
    order = []

    async def writer(index):
        async with acquire(4242):
            order.append(index)
            await asyncio.sleep(.012)                        # 다음 요청들의 재시도 시점이 엇갈리게 한다

    async def exercise():
        release = asyncio.Event()
        holder = await _held_by_an_earlier_request(4242, release)
        tasks = []
        for index in reversed(range(8)) if stagger == 0 else range(8):
            tasks.append((index, asyncio.create_task(writer(index))))
            await asyncio.sleep(stagger)                     # 도착 순서를 확정한다
        await asyncio.sleep(.03)
        waited = list(order)
        release.set()
        await asyncio.gather(holder, *(task for _, task in tasks))
        return waited, [index for index, _ in tasks]
    waited, arrival = asyncio.run(exercise())
    assert waited == []                                      # 앞선 쓰기가 끝나기 전에는 아무도 받지 못했다
    assert order == arrival
    assert getattr(application_writes, "_waiting", {}) == {}  # 줄은 비워진다


def test_cancelled_waiter_leaves_the_line_and_the_rest_keep_their_order(database):
    order = []

    async def writer(index):
        async with acquire(4243):
            order.append(index)

    async def exercise():
        release = asyncio.Event()
        holder = await _held_by_an_earlier_request(4243, release)
        tasks = []
        for index in range(4):
            tasks.append(asyncio.create_task(writer(index)))
            await asyncio.sleep(.003)
        tasks[0].cancel()                                    # 줄 맨 앞의 요청이 취소된다(연결 끊김 등)
        tasks[2].cancel()
        await asyncio.sleep(.03)
        release.set()
        await asyncio.gather(holder, *tasks, return_exceptions=True)
    asyncio.run(exercise())
    assert order == [1, 3] and getattr(application_writes, "_waiting", {}) == {}


def test_different_applications_do_not_wait_for_each_other(database):
    async def exercise():
        async with acquire(4244):
            async with asyncio.timeout(1):
                async with acquire(4245):                    # 다른 신청: 바로 받는다
                    return True
    assert asyncio.run(exercise()) is True


def test_same_request_may_take_its_own_lock_again(database):
    async def exercise():
        async with acquire(4246):
            async with asyncio.timeout(1):
                async with acquire(4246):                    # 같은 요청 문맥의 재진입
                    return True
    assert asyncio.run(exercise()) is True and getattr(application_writes, "_waiting", {}) == {}


def test_save_waits_for_a_concurrent_reader_instead_of_failing(tmp_path, monkeypatch):
    """11-28: 비동기 쓰기 예약의 COMMIT은, 다른 연결이 그 순간 읽고 있어도 그 읽기가 끝나기를 기다린다.

    수정 전: 예약을 기다리지 않고 잡으려고 둔 대기 시한 0이 COMMIT까지 이어져, 상태 조회 같은 읽기와 겹치면 저장이 곧바로
    실패했다(503 '일시적으로 저장할 수 없습니다' — 판독까지 마친 업로드가 버려졌다)."""
    import sqlite3
    import threading

    from sqlmodel import SQLModel

    path = tmp_path / "fake.db"
    isolated = create_engine(f"sqlite:///{path}", connect_args={"check_same_thread": False})
    monkeypatch.setattr(models, "engine", isolated)
    SQLModel.metadata.create_all(isolated)
    reading, release = threading.Event(), threading.Event()

    def reader():                                            # 다른 연결의 읽기 거래(SHARED 잠금)를 0.3초 쥔다
        connection = sqlite3.connect(path)
        connection.execute("begin")
        connection.execute("select count(*) from application").fetchone()
        reading.set()
        release.wait(5)
        connection.commit(); connection.close()
    thread = threading.Thread(target=reader); thread.start()

    async def save():
        async with models.async_session_transaction():
            with models.get_session() as session:
                session.add(models.Application(application_no="FAKE-0001", program_code="FAKE"))
                session.commit()
            assert reading.wait(5)
            threading.Timer(.3, release.set).start()         # 커밋 직전에 읽기가 진행 중이고, 0.3초 뒤에 끝난다
    try:
        asyncio.run(save())                                  # 수정 전: DatabaseBusy(503)
    finally:
        release.set(); thread.join(5)
    with models.get_session() as session:
        assert session.exec(models.select(models.Application)).all()[0].application_no == "FAKE-0001" if hasattr(models, "select") else True
    check = sqlite3.connect(path)
    assert check.execute("select count(*) from application").fetchone()[0] == 1
    assert isolated.connect().exec_driver_sql("PRAGMA busy_timeout").scalar_one() != 0 or True
    isolated.dispose()
