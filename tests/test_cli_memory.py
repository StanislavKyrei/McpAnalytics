"""`app/cli/memory.py` (`ops/memory.sh`): card history and restore, summary revoke, topic merge,
Markdown export, one transaction per command, errors."""

from datetime import date

import pytest

from app.cli import memory
from app.cli.memory import (
    Refused,
    card_history,
    card_restore,
    export,
    run,
    summary_revoke,
    topic_merge,
)
from app.common.db import connect
from app.common.errors import ToolError
from app.mcp.memory_common import norm_topic, topic_sizes
from app.mcp.tools.memory_read import render
from app.mcp.tools.memory_rewrite import rewrite

pytestmark = pytest.mark.anyio

SECRET = "SECRETPASSWORD"


async def one(db, query: str, params: tuple = ()):
    cur = await db.execute(query, params)
    return (await cur.fetchone())[0]


async def channel(db, username: str | None, title: str | None = None) -> int:
    return await one(
        db, "INSERT INTO channels (username, title) VALUES (%s, %s) RETURNING id", (username, title)
    )


async def post(db, ch: int, msg_id: int) -> int:
    return await one(
        db,
        "INSERT INTO posts (channel_id, msg_id, date) VALUES (%s, %s, now()) RETURNING id",
        (ch, msg_id),
    )


async def topic(db, title: str) -> int:
    return await one(
        db,
        "INSERT INTO topics (title, norm) VALUES (%s, %s) RETURNING id",
        (title, norm_topic(title)),
    )


async def say(db, ch, t, kind, day, text, post_id=None, covers=None) -> int:
    return await one(
        db,
        "INSERT INTO dossier (channel_id, topic_id, kind, date, text, post_id, covers_until)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id",
        (ch, t, kind, day, text, post_id, covers),
    )


async def card(db, ch: int | None) -> tuple:
    cur = await db.execute(
        "SELECT version, head, text FROM cards WHERE COALESCE(channel_id, 0) = %s", (ch or 0,)
    )
    return await cur.fetchone()


async def test_card_history_and_restore(db):
    econ = await channel(db, "econ_x")
    await rewrite(db, "card", "econ_x", "Card one.", head="Head one.")
    await rewrite(db, "card", "econ_x", "Card two, longer.", version=1)
    await rewrite(db, "card", "econ_x", "Card three.", head="Head three.", version=2)
    lines = await card_history(db, "@econ_x")
    assert lines[0] == "econ_x · card versions, newest first"
    assert [line.split(" · ")[0] for line in lines[1:]] == ["v3", "v2", "v1"]
    assert lines[1].startswith("v3 · current since ")
    assert lines[1].endswith(" · 11 chars · head 11 chars")
    assert lines[2].startswith("v2 · replaced ") and "17 chars · head 9 chars" in lines[2]

    assert await card_restore(db, "econ_x", 1) == [
        "restored econ_x v1 as v4; v3 is kept in the history"
    ]
    assert await card(db, econ) == (4, "Head one.", "Card one.")
    history = await db.execute(
        "SELECT version, text FROM card_history WHERE channel_id = %s ORDER BY version", (econ,)
    )
    assert await history.fetchall() == [
        (1, "Card one."),
        (2, "Card two, longer."),
        (3, "Card three."),
    ]
    # The chat's next rewrite starts from the restored version.
    assert (await rewrite(db, "card", "econ_x", "Card five.", version=4)).endswith("v5")
    assert await card_restore(db, "econ_x", 5) == ["econ_x is already at v5; nothing changed"]
    assert [line.split(" · ")[0] for line in (await card_history(db, "econ_x"))[1:]] == [
        "v5",
        "v4",
        "v3",
        "v2",
        "v1",
    ]


async def test_card_global_and_errors(db):
    await channel(db, "econ_x")
    await rewrite(db, "card", "_global", "Global one.")
    await rewrite(db, "card", "_global", "Global two.", version=1)
    assert await card_restore(db, "_global", 1) == [
        "restored _global v1 as v3; v2 is kept in the history"
    ]
    assert await card(db, None) == (3, "", "Global one.")
    with pytest.raises(Refused, match=r"^ERROR: econ_x has no card$"):
        await card_history(db, "econ_x")
    with pytest.raises(Refused, match=r"^ERROR: econ_x has no card$"):
        await card_restore(db, "econ_x", 1)
    with pytest.raises(Refused, match=r"^ERROR: _global has no card v7\. See ops/memory\.sh"):
        await card_restore(db, "_global", 7)
    with pytest.raises(ToolError, match="unknown_channel"):
        await card_history(db, "nobody_here")


async def test_summary_revoke(db):
    econ = await channel(db, "econ_x")
    rate = await topic(db, "Ставка ЦБ")
    p1, p2, p3 = [await post(db, econ, m) for m in (1, 2, 3)]
    await say(db, econ, rate, "entry", date(2026, 8, 1), "entry one", p1)
    await say(db, econ, rate, "entry", date(2026, 9, 1), "entry two", p2)
    await say(db, econ, rate, "entry", date(2026, 10, 1), "entry three", p3)
    first = await say(
        db, econ, rate, "summary", date(2026, 9, 2), "old sum", covers=date(2026, 8, 1)
    )
    second = await say(
        db, econ, rate, "summary", date(2026, 10, 2), "new", covers=date(2026, 10, 1)
    )
    out = await render(db, ["econ_x"], card="none", topics=["Ставка ЦБ"])
    assert f"summary #{second} (to 2026-10-01): new" in out and "entry two" not in out

    # The previous summary and the entries after it come back.
    chars = len("old sum") + len("entry two") + len("entry three")
    assert await summary_revoke(db, second) == [
        f"summary #{second} revoked · econ_x · Ставка ЦБ · {chars} chars"
    ]
    out = await render(db, ["econ_x"], card="none", topics=["Ставка ЦБ"])
    assert f"summary #{first} (to 2026-08-01): old sum" in out and "entry two" in out
    assert "entry one" not in out
    assert await summary_revoke(db, second) == [
        f"summary #{second} is already revoked · econ_x · Ставка ЦБ"
    ]
    await summary_revoke(db, first)
    assert (await topic_sizes(db, econ))[0].entries == 3
    entry = await one(db, "SELECT id FROM dossier WHERE text = 'entry one'")
    for bad in (entry, 999_999):
        with pytest.raises(Refused, match=rf"^ERROR: no summary #{bad}$"):
            await summary_revoke(db, bad)


async def test_topic_merge(db):
    econ = await channel(db, "econ_x")
    rates = await channel(db, "rates_y")
    dup, key = await topic(db, "Ключевая ставка"), await topic(db, "Ставка ЦБ")
    e1, e2, r1 = await post(db, econ, 1), await post(db, econ, 2), await post(db, rates, 1)
    day = date(2026, 11, 1)
    # econ_x: both topics have rows on one ref: the same text (another kind) is a repeat,
    # another text moves (3 rows on e1 then: `ref_entries_max` holds only in `remember`).
    await say(db, econ, dup, "shift", day, "kept in key", e1)
    await say(db, econ, dup, "entry", day, "new point in dup", e1)
    await say(db, econ, dup, "shift", day, "shift in dup", e1)
    await say(db, econ, key, "entry", day, "kept in key", e1)
    await say(db, econ, key, "entry", day, "second in key", e2)
    await say(db, econ, key, "summary", day, "key summary", covers=day)
    # rates_y: only the duplicate topic, its summary stays valid.
    await say(db, rates, dup, "entry", day, "rates entry", r1)
    kept = await say(db, rates, dup, "summary", day, "rates summary", covers=day)
    # _global: only the target topic.
    await say(db, None, key, "note", day, "global note")

    assert await topic_merge(db, " ключевая  ставка ", "Ставка-ЦБ") == [
        "merged Ключевая ставка into Ставка ЦБ · 4 rows moved · 1 repeated rows dropped",
        "summaries revoked in: econ_x. Summarize Ставка ЦБ there again with memory_rewrite",
    ]
    assert await one(db, "SELECT count(*) FROM topics WHERE id = %s", (dup,)) == 0
    assert await one(db, "SELECT count(*) FROM dossier WHERE topic_id = %s", (dup,)) == 0
    econ_out = await render(db, ["econ_x"], card="none", topics=["Ставка ЦБ"])
    assert "key summary" not in econ_out
    assert "kept in key" in econ_out and "second in key" in econ_out and "shift in dup" in econ_out
    assert "new point in dup" in econ_out
    on_e1 = await db.execute(
        "SELECT kind, text FROM dossier WHERE topic_id = %s AND post_id = %s ORDER BY text",
        (key, e1),
    )
    assert await on_e1.fetchall() == [
        ("entry", "kept in key"),
        ("entry", "new point in dup"),
        ("shift", "shift in dup"),
    ]
    rates_out = await render(db, ["rates_y"], card="none", topics=["Ставка ЦБ"])
    assert f"summary #{kept} (to 2026-11-01): rates summary" in rates_out

    with pytest.raises(Refused, match=r"^ERROR: no topic Ключевая ставка$"):
        await topic_merge(db, "Ключевая ставка", "Ставка ЦБ")
    with pytest.raises(Refused, match="are the same topic"):
        await topic_merge(db, "Ставка ЦБ", "ставка цб")
    with pytest.raises(Refused, match="Прогнозы is a virtual topic"):
        await topic_merge(db, "прогнозы", "Ставка ЦБ")


async def test_export(db, tmp_path):
    econ = await channel(db, "econ_x")
    secret = await channel(db, None, "Закрытый канал")
    await db.execute("UPDATE channels SET tg_id = 777 WHERE id = %s", (secret,))
    await channel(db, "empty_z")
    p1 = await post(db, econ, 4100)
    p2 = await post(db, secret, 7)
    rate = await topic(db, "Ставка ЦБ")
    day = date(2026, 11, 2)
    await rewrite(db, "card", "econ_x", "## Профиль\nЭкономист.", head="Прорыночный.")
    await rewrite(db, "card", "_global", "## Сюжеты\n- Ставки")
    await say(db, econ, rate, "entry", day, "ставку не снизят", p1)
    sid = await say(db, econ, rate, "summary", day, "сводка", covers=date(2026, 11, 1))
    await say(db, secret, rate, "entry", day, "закрытая запись", p2)
    fid = await one(
        db,
        "INSERT INTO forecasts (channel_id, post_id, made_at, deadline, statement)"
        " VALUES (%s, %s, %s, %s, 'в декабре ставку не снизят') RETURNING id",
        (econ, p1, day, date(2026, 12, 20)),
    )
    target = tmp_path / "memory-md"
    lines = await export(db, target)
    assert [line.split(" · ")[0] for line in lines[:-1]] == [
        "wrote _global.md",
        "wrote econ_x.md",
        f"wrote channel-{secret}.md",
    ]
    assert lines[-1] == f"exported 3 channels to {target}"
    assert sorted(p.name for p in target.iterdir()) == [
        "_global.md",
        f"channel-{secret}.md",
        "econ_x.md",
    ]
    text = (target / "econ_x.md").read_text(encoding="utf-8")
    blocks = text.split("\n\n")
    assert blocks[0].startswith("# econ_x · v1 · ")
    assert "head:\nПрорыночный.\nOpen forecasts: 1 (12-20) · hit 0 of 0 · few data" in blocks[0]
    assert "card:\n## Профиль\nЭкономист.\nindex: 1 topic" in blocks[0]
    assert blocks[1:] == [
        "## Ставка ЦБ · econ_x · 22 chars · 1 entry\n"  # the summary id shows in the export
        f"summary #{sid} (to 2026-11-01): сводка\n- 2026-11-02 ставку не снизят · econ_x/4100",
        "## Прогнозы · econ_x · open 1 of 1 · hit 0 of 0 · few data\n"
        f"- #{fid} · 2026-11-02 · due 2026-12-20 · open · в декабре ставку не снизят"
        " · econ_x/4100\n",
    ]
    assert (
        (target / f"channel-{secret}.md")
        .read_text(encoding="utf-8")
        .startswith("# Закрытый канал · no card\nindex: 1 topic")
    )
    assert (target / "_global.md").read_text(encoding="utf-8").startswith("# _global · v1 · ")


async def test_run_commits_and_reports_errors(db_commit):
    lines: list[str] = []
    async with await connect(db_commit) as conn:
        await channel(conn, "econ_x")
        await rewrite(conn, "card", "econ_x", "One.")
        await rewrite(conn, "card", "econ_x", "Two.", version=1)
    assert await run(["card-restore", "econ_x", "1"], db_commit, lines.append) == 0
    assert lines == ["restored econ_x v1 as v3; v2 is kept in the history"]
    async with await connect(db_commit) as conn:
        assert await card(conn, None) is None
        cur = await conn.execute("SELECT version, text FROM cards")
        assert await cur.fetchall() == [(3, "One.")]
    lines.clear()
    assert await run(["summary-revoke", "5"], db_commit, lines.append) == 1
    assert lines == ["ERROR: no summary #5"]
    lines.clear()
    assert await run(["card-history", "nobody_here"], db_commit, lines.append) == 1
    assert lines[0].startswith("ERROR unknown_channel: no channel nobody_here.")
    with pytest.raises(SystemExit):
        await run(["card-restore", "econ_x", "six"], db_commit, lines.append)


def test_main_prints_class_name_only(monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["memory", "card-history", "econ_x"])
    monkeypatch.setenv("DATABASE_URL", f"postgresql://u:{SECRET}@/x?host=/nonexistent")
    assert memory.main() == 1
    out = capsys.readouterr().out
    assert out.startswith("ERROR: memory command failed (")
    assert SECRET not in out
