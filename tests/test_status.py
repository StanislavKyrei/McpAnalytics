"""`status` (`app/mcp/tools/status.py`): every line of the concept example, empty tables, limits."""

from datetime import UTC, date, datetime, timedelta

import pytest

from app.common.db import connect
from app.common.state import set_state
from app.mcp.tools.status import render

pytestmark = pytest.mark.anyio

NOW = datetime(2026, 11, 25, 5, 12, tzinfo=UTC)  # 09:12 in Tbilisi


async def one(conn, query: str, params: tuple = ()):
    cur = await conn.execute(query, params)
    return (await cur.fetchone())[0]


async def channel(conn, username, groups=(), *, title=None, status="active", error=None) -> int:
    cid = await one(
        conn,
        "INSERT INTO channels (username, title, status, error) VALUES (%s, %s, %s, %s)"
        " RETURNING id",
        (username, title, status, error),
    )
    for grp in groups:
        await conn.execute("INSERT INTO channel_groups VALUES (%s, %s)", (cid, grp))
    return cid


async def post(conn, cid: int, msg_id: int, **kw) -> int:
    cols = {"channel_id": cid, "msg_id": msg_id, "date": NOW - timedelta(hours=1), **kw}
    names = ", ".join(cols)
    marks = ", ".join(["%s"] * len(cols))
    return await one(
        conn, f"INSERT INTO posts ({names}) VALUES ({marks}) RETURNING id", tuple(cols.values())
    )


async def read_until(conn, cid: int, msg_id: int) -> None:
    await conn.execute("INSERT INTO read_state VALUES (1, %s, %s)", (cid, msg_id))


async def topic(conn, title: str) -> int:
    return await one(
        conn, "INSERT INTO topics (title, norm) VALUES (%s, lower(%s)) RETURNING id", (title, title)
    )


async def entry(conn, cid, tid, kind, day, chars, post_id=None, covers=None, revoked=None):
    await conn.execute(
        "INSERT INTO dossier (channel_id, topic_id, kind, date, text, post_id, covers_until,"
        " revoked_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
        (cid, tid, kind, day, "я" * chars, post_id, covers, revoked),
    )


async def forecast(conn, cid, post_id, deadline, status="open") -> None:
    await conn.execute(
        "INSERT INTO forecasts (channel_id, post_id, made_at, deadline, statement, status)"
        " VALUES (%s, %s, '2026-10-01', %s, %s, %s)",
        (cid, post_id, deadline, f"ставку не снизят до {deadline}", status),
    )


async def fill(conn) -> None:
    """Fixture: 4 channels with unread posts, errors, forecasts, dossier topics, state marks."""
    econ = await channel(conn, "econ_x", ["Экономика"])
    rates = await channel(conn, "rates_y", ["Экономика", "Китай"])
    china = await channel(conn, "china_w", ["Китай"])
    noname = await channel(conn, None, title="Без имени")
    await channel(conn, "closed_chan", status="error", error="инвайт истёк или неверен")
    await channel(conn, "old_arch", status="archived", error="канал закрыт для аккаунта")
    await channel(conn, "broken_z", error="TimeoutError")

    await read_until(conn, econ, 100)
    await read_until(conn, china, 10)
    await read_until(conn, rates, 0)
    # econ_x: 99, 100 read; 101, 102 unread; ad, deleted; album of 3 = 1 post -> 3 unread.
    await post(conn, econ, 99)
    await post(conn, econ, 100)
    econ_101 = await post(conn, econ, 101)
    econ_102 = await post(conn, econ, 102)
    await post(conn, econ, 103, is_ad=True)
    await post(conn, econ, 104, deleted_at=NOW)
    for msg_id in (105, 106, 107):
        await post(conn, econ, msg_id, grouped_id=555)
    # rates_y: a duplicate of econ_x/101 is hidden -> 2 unread.
    await post(conn, rates, 1)
    await post(conn, rates, 2, dup_of=econ_101)
    await post(conn, rates, 3)
    await post(conn, china, 10)
    await post(conn, china, 11)
    await post(conn, noname, 1)  # no read_state row: everything is unread

    await forecast(conn, econ, econ_101, "2026-11-20")
    await forecast(conn, china, econ_101, "2026-10-30")
    await forecast(conn, rates, econ_101, "2026-11-25")  # due today: not overdue yet
    await forecast(conn, econ, econ_101, "2026-11-01", status="hit")

    rate, budget = await topic(conn, "Ставка ЦБ"), await topic(conn, "Бюджет")
    old, covers = date(2026, 9, 15), date(2026, 10, 1)
    # econ_x / Ставка ЦБ: live = summary 3000 + newer entry 1000 + shift 600 = 4600 > 4500.
    await entry(conn, econ, rate, "summary", covers, 5000, covers=date(2026, 8, 1))
    await entry(conn, econ, rate, "summary", covers, 3000, covers=covers)
    await entry(conn, econ, rate, "summary", covers, 4000, covers=covers, revoked=NOW)
    await entry(conn, econ, rate, "entry", old, 2000, econ_101)
    await entry(conn, econ, rate, "shift", old, 600, econ_101)
    await entry(conn, econ, rate, "entry", date(2026, 11, 2), 1000, econ_102)
    await entry(conn, econ, budget, "entry", old, 2000, econ_101)  # econ_x total 6600
    await entry(conn, None, rate, "entry", old, 4501, econ_101)  # _global: over topic_soft

    await set_state(
        conn,
        "last_pass",
        {
            "at": (NOW - timedelta(minutes=12)).isoformat(),
            "new_posts": 41,
            "errors": {"closed_chan": "инвайт истёк или неверен"},
        },
    )
    await set_state(conn, "flood_until", (NOW + timedelta(minutes=30)).isoformat())
    await set_state(conn, "backup_pulled_at", (NOW - timedelta(days=5, hours=2)).isoformat())


async def test_full_snapshot(db_commit, snapshot):
    # A fresh database: identity ids (forecast numbers) are stable.
    async with await connect(db_commit) as conn:
        await fill(conn)
        out = await render(conn, NOW)
    snapshot("status_full", out + "\n")


async def test_empty_tables_give_zeros(db_commit, snapshot):
    async with await connect(db_commit) as conn:
        out = await render(conn, NOW)
    snapshot("status_empty", out + "\n")


@pytest.mark.parametrize(
    ("days", "line"),
    [
        (1, "backup pulled 1 day ago"),
        (7, "backup pulled 7 days ago"),
        (8, "backup pulled 8 days ago, pull a fresh dump (ops/pull-backup.sh)"),
    ],
)
async def test_backup_reminder_after_7_days(db, days, line):
    await set_state(db, "backup_pulled_at", (NOW - timedelta(days=days)).isoformat())
    head = (await render(db, NOW)).splitlines()[0]
    assert head.endswith(" · " + line)


async def test_stale_pass_and_past_flood(db):
    """A pass older than `pass_stale_min` (state) and a pass of another day; flood over."""
    await set_state(db, "pass_stale_min", 30)
    at = NOW - timedelta(hours=10)  # 11-24 23:12 in Tbilisi
    await set_state(db, "last_pass", {"at": at.isoformat(), "new_posts": 0, "errors": {}})
    await set_state(db, "flood_until", (NOW - timedelta(minutes=1)).isoformat())
    lines = (await render(db, NOW)).splitlines()
    assert "last pass 11-24 23:12 (ok, 0 new) · flood: none" in lines[0]
    assert lines[2] == "errors: none · collector idle > 30 min: yes"

    await set_state(db, "pass_stale_min", 700)
    assert (await render(db, NOW)).splitlines()[2].endswith("idle > 700 min: no")


async def test_limits_from_state(db):
    await set_state(db, "topic_soft", 100)
    await set_state(db, "dossier_channel_max", 500)
    econ = await channel(db, "econ_x")
    pid = await post(db, econ, 1)
    tid = await topic(db, "Ставка ЦБ")
    await entry(db, econ, tid, "entry", date(2026, 11, 1), 101, pid)
    assert (await render(db, NOW)).splitlines()[-1] == (
        "memory: 1 topics need compaction · econ_x dossier 101/500"
    )


async def test_answer_within_page_chars(db):
    await set_state(db, "page_chars", 300)
    for i in range(40):
        cid = await channel(db, f"channel_number_{i:02}", ["Группа"])
        await post(db, cid, 1)
    out = await render(db, NOW)
    assert len(out) <= 300
    assert out.endswith("]") and "[cut, " in out


async def test_duplicate_of_a_read_post_counts(db):
    """A duplicate is hidden while its original is unread; then it is a post (fetch_new shows
    it as `repost of … (already read)`)."""
    econ = await channel(db, "econ_x")
    rates = await channel(db, "rates_y")
    original = await post(db, econ, 5)
    await post(db, rates, 1, dup_of=original)
    assert (await render(db, NOW)).splitlines()[1].startswith("unread 1 posts in 1 channels")
    await read_until(db, econ, 5)
    assert (await render(db, NOW)).splitlines()[1] == (
        "unread 1 posts in 1 channels (ads hidden: 0)"
    )
    assert (await render(db, NOW)).splitlines()[2] == "  no group 1: rates_y 1"
