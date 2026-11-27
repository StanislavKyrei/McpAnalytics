"""Collector healthcheck (`app/collector/health.py`): age of `last_pass` vs `pass_stale_min`."""

from datetime import UTC, datetime, timedelta

import pytest

from app.collector.health import check, main
from app.collector.store import write_last_pass
from app.common.db import connect
from app.common.state import set_state

pytestmark = pytest.mark.anyio

NOW = datetime(2026, 11, 25, 12, 0, tzinfo=UTC)


async def test_no_pass_yet_is_healthy(db):
    assert await check(db, NOW) == (True, "no pass yet (waiting for login or the first pass)")


async def test_fresh_pass_is_healthy_stale_is_not(db):
    await write_last_pass(db, NOW - timedelta(minutes=59), 3, {})
    assert await check(db, NOW) == (True, "last pass 59 min ago")

    await write_last_pass(db, NOW - timedelta(minutes=60), 3, {})
    assert await check(db, NOW) == (False, "last pass 60 min ago, limit 60 min")


async def test_failed_pass_is_unhealthy(db):
    await write_last_pass(db, NOW - timedelta(minutes=1), 0, {}, fatal="AuthKeyUnregisteredError")
    assert await check(db, NOW) == (False, "last pass failed: AuthKeyUnregisteredError")
    await write_last_pass(db, NOW - timedelta(minutes=1), 0, {}, fatal="OSError", net=True)
    assert await check(db, NOW) == (False, "last pass failed: OSError")


async def test_limit_comes_from_state(db):
    await write_last_pass(db, NOW - timedelta(minutes=90), 0, {"econ": "TimeoutError"})
    await set_state(db, "pass_stale_min", 120)
    assert await check(db, NOW) == (True, "last pass 90 min ago")


async def test_main_exit_codes(db_commit, capsys):
    assert await main(db_commit, now=lambda: NOW) == 0
    async with await connect(db_commit) as conn:
        await write_last_pass(conn, NOW - timedelta(hours=2), 0, {})
    assert await main(db_commit, now=lambda: NOW) == 1
    async with await connect(db_commit) as conn:
        await write_last_pass(conn, NOW, 0, {}, fatal="AuthKeyUnregisteredError")
    assert await main(db_commit, now=lambda: NOW) == 1
    assert capsys.readouterr().out.splitlines() == [
        "no pass yet (waiting for login or the first pass)",
        "unhealthy: last pass 120 min ago, limit 60 min",
        "unhealthy: last pass failed: AuthKeyUnregisteredError",
    ]


async def test_unreachable_db_prints_class_name_only(capsys):
    url = "postgresql://tgreader:s3cret-pw@127.0.0.1:1/tgreader?connect_timeout=2"
    assert await main(url) == 1
    out = capsys.readouterr().out
    assert out == "unhealthy: OperationalError\n"
