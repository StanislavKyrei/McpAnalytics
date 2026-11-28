"""`status` (`app/mcp/tools/status.py`): every line of the concept example, empty tables, limits,
the volume estimate against `fetch_new`."""

import re
from datetime import UTC, date, datetime, timedelta
from math import ceil

import pytest

from app.collector import joins
from app.common.db import connect
from app.common.state import set_state
from app.mcp.tools.fetch_new import render as fetch_new
from app.mcp.tools.status import render, status, unread_channels

pytestmark = pytest.mark.anyio

NOW = datetime(2026, 11, 25, 5, 12, tzinfo=UTC)  # 09:12 in Tbilisi
PAGE = re.compile(r"· ([\d ]+) chars · left (\d+) · cursor=(\S+)")


async def one(conn, query: str, params: tuple = ()):
    cur = await conn.execute(query, params)
    return (await cur.fetchone())[0]


async def channel(
    conn, username, groups=(), *, title=None, status="active", error=None, tg_id=None
) -> int:
    cid = await one(
        conn,
        "INSERT INTO channels (username, title, status, error, tg_id)"
        " VALUES (%s, %s, %s, %s, %s) RETURNING id",
        (username, title, status, error, tg_id),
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
        "INSERT INTO forecasts (channel_id, post_id, made_at, deadline, statement, status,"
        " closed_at) VALUES (%s, %s, '2026-10-01', %s, %s, %s,"
        " CASE WHEN %s = 'open' THEN NULL ELSE %s::timestamptz END)",
        (cid, post_id, deadline, f"ставку не снизят до {deadline}", status, status, deadline),
    )


async def fill(conn) -> None:
    """Fixture: 4 channels with unread posts, errors, forecasts, dossier topics, state marks."""
    econ = await channel(conn, "econ_x", ["Экономика"])
    rates = await channel(conn, "rates_y", ["Экономика", "Китай"])
    china = await channel(conn, "china_w", ["Китай"])
    noname = await channel(conn, None, title="Без имени")
    await channel(conn, "closed_chan", status="error", error="инвайт истёк или неверен")
    await channel(conn, "old_arch", status="archived", error="канал закрыт для аккаунта")
    broken = await channel(conn, "broken_z", error="TimeoutError")
    await channel(conn, "queued_q", status="new", tg_id=1008)  # join queue: 1
    await conn.execute("UPDATE channels SET joined_at = now() WHERE id = ANY(%s)", ([econ, rates],))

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
    rates_1 = await post(conn, rates, 1)
    await post(conn, rates, 2, dup_of=econ_101)
    await post(conn, rates, 3)
    china_10 = await post(conn, china, 10)
    await post(conn, china, 11)
    await post(conn, noname, 1)  # no read_state row: everything is unread
    await read_until(conn, broken, 3)  # broken_z: id 2 missing, nothing unread
    await post(conn, broken, 1)
    await post(conn, broken, 3)

    await forecast(conn, econ, econ_101, "2026-11-20")
    await forecast(conn, china, china_10, "2026-10-30")
    await forecast(conn, rates, rates_1, "2026-11-25")  # due today: not overdue yet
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
    await set_state(conn, "join_flood_until", (NOW + timedelta(hours=5)).isoformat())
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


async def test_no_pass_yet(db):
    """N33: before the collector's first pass the errors line does not call it idle."""
    lines = (await render(db, NOW)).splitlines()
    assert lines[3] == "errors: none · collector: no pass yet"
    await channel(db, "closed_chan", status="error", error="канал закрыт для аккаунта")
    lines = (await render(db, NOW)).splitlines()
    assert lines[3] == "errors: closed_chan (канал закрыт для аккаунта) · collector: no pass yet"


def gaps_line(out: str) -> str:
    return next(line for line in out.splitlines() if line.startswith("gaps "))


async def test_gaps_in_window(db):
    """Missing ids among stored posts dated within `gap_days`, by count desc; ads and deleted
    posts are stored, so no gap; a post older than the window is not counted."""
    assert gaps_line(await render(db, NOW)) == "gaps 7d: none"
    econ = await channel(db, "econ_x")
    rates = await channel(db, "rates_y")
    await post(db, econ, 1, date=NOW - timedelta(days=8))  # outside the window: 2-4 not counted
    await post(db, econ, 5)
    await post(db, econ, 6, is_ad=True)
    await post(db, econ, 7, deleted_at=NOW)
    await post(db, econ, 9)  # id 8 missing
    await post(db, rates, 10)
    await post(db, rates, 13)  # ids 11, 12 missing
    lines = (await render(db, NOW)).splitlines()
    at = lines.index("errors: none · collector: no pass yet")
    assert lines[at + 1] == "gaps 7d: 3 missing ids · rates_y 2 · econ_x 1"
    await set_state(db, "gap_days", 10)
    assert gaps_line(await render(db, NOW)) == "gaps 10d: 6 missing ids · econ_x 4 · rates_y 2"


async def test_gaps_more_than_three_channels(db):
    for name, last in [("a_ch", 3), ("b_ch", 4), ("c_ch", 5), ("d_ch", 3), ("e_ch", 3)]:
        cid = await channel(db, name)
        await post(db, cid, 1)
        await post(db, cid, last)
    assert gaps_line(await render(db, NOW)) == (
        "gaps 7d: 8 missing ids · c_ch 3 · b_ch 2 · a_ch 1 · +2 channels"
    )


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
    """A pass older than `pass_stale_min` (state) and a pass of another day; floods over."""
    await set_state(db, "pass_stale_min", 30)
    at = NOW - timedelta(hours=10)  # 11-24 23:12 in Tbilisi
    await set_state(db, "last_pass", {"at": at.isoformat(), "new_posts": 0, "errors": {}})
    await set_state(db, "flood_until", (NOW - timedelta(minutes=1)).isoformat())
    await set_state(db, "join_flood_until", (NOW - timedelta(minutes=1)).isoformat())
    lines = (await render(db, NOW)).splitlines()
    assert "last pass 11-24 23:12 (ok, 0 new) · flood: none" in lines[0]
    assert lines[1] == "joins: 0 queued · 0 to identify · 0/15 in 24 h · join flood: none"
    assert lines[3] == "errors: none · collector idle > 30 min: yes"

    await set_state(db, "pass_stale_min", 700)
    assert (await render(db, NOW)).splitlines()[3].endswith("idle > 700 min: no")


async def test_failed_pass(db):
    """A pass with `fatal` (dead session) says FAILED and names `ops/login.sh` (N9)."""
    at = NOW - timedelta(minutes=12)  # 09:00 in Tbilisi
    last = {"at": at.isoformat(), "new_posts": 0, "errors": {}}
    await set_state(db, "last_pass", last | {"fatal": "AuthKeyUnregisteredError"})
    head = (await render(db, NOW)).splitlines()[0]
    assert (
        " · last pass 09:00 (FAILED: AuthKeyUnregisteredError; check the session: ops/login.sh)"
        " · flood: none" in head
    )


async def test_unreachable_pass(db):
    """A pass failed on the network (`net`) says Telegram is unreachable, no login advice (N20)."""
    at = NOW - timedelta(minutes=12)  # 09:00 in Tbilisi
    last = {"at": at.isoformat(), "new_posts": 0, "errors": {}, "fatal": "ConnectionError"}
    await set_state(db, "last_pass", last | {"net": True})
    head = (await render(db, NOW)).splitlines()[0]
    assert (
        " · last pass 09:00 (FAILED: Telegram unreachable: ConnectionError) · flood: none" in head
    )
    assert "login" not in head


async def test_joins_line(db):
    """Queue = `QUEUED` (identified, no pending request, not a member), not yet identified
    (`tg_id` NULL) apart (N33); joins by `joined_at` in 24 h; an active join flood of another
    local day; the limit from `state.join_per_day`."""
    await set_state(db, "join_per_day", 4)
    await set_state(db, "join_flood_until", (NOW + timedelta(hours=20)).isoformat())
    await channel(db, "new_a", status="new")
    await channel(db, "joining_b", status="joining")
    await channel(db, "known_g", status="joining", tg_id=1007)
    member = await channel(db, "member_h", status="new", tg_id=1008)
    await db.execute("UPDATE channels SET member = true WHERE id = %s", (member,))
    await channel(db, "pending_c", status="new", error="заявка подана, ждём одобрения")
    await channel(db, "paused_d", status="paused")
    joined = await channel(db, "joined_e")
    old = await channel(db, "joined_f")
    await db.execute("UPDATE channels SET joined_at = now() WHERE id = %s", (joined,))
    await db.execute(
        "UPDATE channels SET joined_at = now() - interval '25 hours' WHERE id = %s", (old,)
    )
    assert (await render(db, NOW)).splitlines()[1] == (
        "joins: 1 queued · 2 to identify · 1/4 in 24 h · join flood: until 11-26 05:12"
    )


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


async def test_answer_within_page_chars(db, small_pages):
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
    assert (await render(db, NOW)).splitlines()[2].startswith("unread 1 posts in 1 channels")
    await read_until(db, econ, 5)
    assert (
        (await render(db, NOW))
        .splitlines()[2]
        .startswith("unread 1 posts in 1 channels (ads hidden: 0) · full ≈ ")
    )
    assert (await render(db, NOW)).splitlines()[3] == "  no group 1: rates_y 1"


async def test_paused_and_archived_not_counted(db):
    """A11: unread posts and ads of `paused` and `archived` channels are not counted."""
    econ = await channel(db, "econ_x", ["Экономика"])
    paused = await channel(db, "rates_y", ["Экономика"], status="paused")
    archived = await channel(db, "old_arch", status="archived")
    await post(db, econ, 1)
    for cid in (paused, archived):
        await post(db, cid, 1)
        await post(db, cid, 2, is_ad=True)
    lines = (await render(db, NOW)).splitlines()
    assert lines[2].startswith("unread 1 posts in 1 channels (ads hidden: 0) · full ≈ ")
    assert lines[3:5] == ["  Экономика 1: econ_x 1", "errors: none · collector: no pass yet"]


async def test_loading_channels_not_counted(db):
    """N8: posts of `new` and `joining` channels (history loading, no read mark yet) are not
    counted; `active` after `READ_ALL` (end of history) has nothing unread."""
    econ = await channel(db, "econ_x", ["Экономика"])
    fresh = await channel(db, "fresh_n", ["Экономика"], status="new")
    loading = await channel(db, "load_j", ["Экономика"], status="joining")
    await post(db, econ, 1)
    for cid in (fresh, loading):
        await post(db, cid, 1)
        await post(db, cid, 2, is_ad=True)
    lines = (await render(db, NOW)).splitlines()
    assert lines[2].startswith("unread 1 posts in 1 channels (ads hidden: 0) · full ≈ ")
    assert lines[3] == "  Экономика 1: econ_x 1"

    await db.execute(joins.READ_ALL, {"ch": loading, "last": 2})
    await db.execute(joins.ACTIVATE, (loading,))
    assert [(r.name, r.posts, r.ads) for r in await unread_channels(db)] == [("econ_x", 1, 0)]


def text(chars: int, seed: int = 0) -> str:
    """Sentences of a few words, at least `chars` long."""
    words = ["ставка", "инфляция", "бюджет", "рубль", "нефть", "экспорт", "решение", "банк"]
    out, i = [], seed
    while sum(len(w) + 1 for w in out) < chars:
        out.append(words[i % len(words)] + ("." if i % 7 == 6 else ""))
        i += 1
    return " ".join(out).capitalize() + "."


async def fetched_chars(conn, mode: str) -> int:
    """`chars` of all `fetch_new` pages of `mode` summed (header lines not counted)."""
    total, cursor = 0, None
    while True:
        head = (await fetch_new(conn, NOW, mode=mode, cursor=cursor)).split("\n")[0]
        m = PAGE.search(head)
        total += int(m[1].replace(" ", ""))
        if m[2] == "0":
            return total
        cursor = m[3]


async def test_volume_matches_fetch_new(db):
    """The `full` and `brief` estimates are within 10 % of the chars of all `fetch_new` pages:
    albums, long and short posts, ads, a hidden and a shown duplicate, card heads, a channel
    over `page_per_channel`; a paused channel is left out."""
    names = ["econ_x", "rates_y", "china_w", "macro_long_name", "news_z", "war_v", "tech_t"]
    groups = [["Экономика"], ["Экономика", "Китай"], ["Китай"], [], ["Россия"], ["Россия"], []]
    cids = [await channel(db, n, g) for n, g in zip(names, groups, strict=True)]
    paused = await channel(db, "paused_p", ["Экономика"], status="paused")
    await post(db, paused, 1, text=text(2000))
    for i, cid in enumerate(cids[:4]):  # card heads of 2..5 lines
        head = "\n".join(text(120, i + k) for k in range(i + 2))
        await db.execute(
            "INSERT INTO cards (channel_id, text, head, version) VALUES (%s, 'Карточка.', %s, 3)",
            (cid, head),
        )
    sizes = [40, 90, 200, 350, 700, 1100, 1500, 2600, 4000]
    econ_posts = []
    for i, cid in enumerate(cids):
        msg_id = 0
        for k in range(22 if i == 0 else 3 + 2 * i):  # econ_x: more than page_per_channel
            msg_id += 1
            album = cid * 100 + k if k % 4 == 1 else None
            body = text(sizes[(i * 5 + k * 3) % len(sizes)], k)
            pid = await post(
                db,
                cid,
                msg_id,
                text=body,
                views=1000 * (k + 1),
                media_kind="photo",
                grouped_id=album,
            )
            econ_posts += [pid] if i == 0 else []
            if album:  # two more parts, one with a caption
                await post(db, cid, msg_id + 1, text=text(150, k), grouped_id=album)
                await post(db, cid, msg_id + 2, grouped_id=album, media_kind="video")
                msg_id += 2
            if k % 5 == 2:
                msg_id += 1
                await post(db, cid, msg_id, text=text(500), is_ad=True)
            if k % 6 == 3 and i > 0:  # hidden: its econ_x original is unread
                msg_id += 1
                await post(db, cid, msg_id, text=text(300, k), dup_of=econ_posts[k])
    # A duplicate of a read original is shown: `repost of … (already read)`.
    origin = await channel(db, "origin_o")
    await read_until(db, origin, 5)
    original = await post(db, origin, 5, text=text(400))
    await post(db, cids[5], 1000, text=text(400) + " Комментарий.", dup_of=original)

    rows = await unread_channels(db)
    assert paused not in [r.id for r in rows]
    for mode in ("full", "brief"):
        estimate = sum(r.chars[mode] for r in rows)
        fetched = await fetched_chars(db, mode)
        assert abs(estimate - fetched) <= fetched * 0.1, (mode, estimate, fetched)
    volume = [ceil(sum(r.chars[m] for r in rows) / 1000) for m in ("full", "brief", "headlines")]
    assert (
        (await render(db, NOW))
        .splitlines()[2]
        .endswith("full ≈ {}k chars · brief ≈ {}k · headlines ≈ {}k".format(*volume))
    )


async def fill_plan(conn) -> dict[str, int]:
    """Plan fixture with `part_chars` 5000: `full` needs 3 parts, Россия splits in two, the
    rest fits one part; a paused and an archived channel with long posts stay out."""
    await set_state(conn, "part_chars", 5000)
    groups = {
        "econ_x": ["Экономика"],
        "rates_y": ["Экономика", "Китай"],  # first group by name: Китай
        "china_w": ["Китай"],
        "news_z": ["Россия"],
        "war_v": ["Россия"],
        "tech_t": [],
    }
    ids = {name: await channel(conn, name, grp) for name, grp in groups.items()}
    ids["paused_p"] = await channel(conn, "paused_p", ["Экономика"], status="paused")
    ids["old_arch"] = await channel(conn, "old_arch", ["Россия"], status="archived")
    sizes = {
        "econ_x": [2000, 200],
        "rates_y": [2000],
        "china_w": [2000],
        "news_z": [2000, 2000, 2000],
        "war_v": [2000, 2000],
        "tech_t": [100],
        "paused_p": [2000] * 3,
        "old_arch": [2000] * 3,
    }
    for name, chars in sizes.items():
        for msg_id, size in enumerate(chars, 1):
            await post(conn, ids[name], msg_id, text=text(size, msg_id))
    return ids


async def test_plan_snapshot(db_commit, snapshot):
    """A fresh database: channel ids in the plan are stable."""
    async with await connect(db_commit) as conn:
        await fill_plan(conn)
        out = await render(conn, NOW)
    snapshot("status_plan", out + "\n")


async def test_plan_max_parts_and_modes(db):
    """`parts_max` is the default limit; `max_parts` turns «does not fit» into the plan; a mode
    that fits one part has no plan line; paused and archived channels are not planned."""
    ids = await fill_plan(db)
    await set_state(db, "parts_max", 2)
    lines = (await render(db, NOW)).splitlines()
    assert lines[7] == (
        "plan full: does not fit 2 parts: full 3 parts · brief 1 part · headlines 1 part"
    )
    assert lines[8].startswith("errors: ")
    out = await render(db, NOW, max_parts=3)
    assert "plan full: 3 parts of ≤ 5k chars" in out.splitlines()
    assert f"#{ids['paused_p']}" not in out and f"#{ids['old_arch']}" not in out
    assert "plan" not in await render(db, NOW, mode="brief", max_parts=1)
    await set_state(db, "part_chars", 1000)
    brief = (await render(db, NOW, mode="brief", max_parts=5)).splitlines()
    assert brief[7].startswith("plan brief: ") and "does not fit" not in brief[7]


async def test_no_plan_for_one_part(db):
    """Everything in one part (the default `part_chars`) or nothing unread → no plan line."""
    assert not any(line.startswith("plan ") for line in (await render(db, NOW)).splitlines())
    await fill_plan(db)
    await set_state(db, "part_chars", 90000)
    assert not any(line.startswith("plan ") for line in (await render(db, NOW)).splitlines())


@pytest.mark.parametrize(
    ("args", "what"),
    [
        ({"mode": "short"}, "mode=short is unknown"),
        ({"max_parts": 0}, "max_parts=0 is below 1"),
    ],
)
async def test_bad_args(db, args, what):
    out = await status(db, **args)
    assert out.startswith(f"ERROR bad_args: {what}. ") and "\n" not in out


@pytest.mark.parametrize("status", ["paused", "archived"])
async def test_duplicate_of_unreadable_original_counts(db, status):
    """N12: a duplicate of an unread original in a `paused` or `archived` channel is counted;
    of an `active` original it stays hidden."""
    gone = await channel(db, "old_arch", status=status)
    econ = await channel(db, "econ_x")
    rates = await channel(db, "rates_y")
    await post(db, rates, 1, dup_of=await post(db, gone, 1))
    await post(db, rates, 2, dup_of=await post(db, econ, 1))
    assert [(r.name, r.posts) for r in await unread_channels(db)] == [
        ("econ_x", 1),
        ("rates_y", 1),
    ]
