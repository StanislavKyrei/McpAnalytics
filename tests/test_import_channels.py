"""Channel targets (`app/common/targets.py`) and the CSV import (`app/cli/import_channels.py`)."""

import io

import pytest

from app.cli import import_channels
from app.cli.import_channels import run
from app.collector import poll
from app.common.db import connect
from app.common.targets import BAD, Target, invite_hash, parse

pytestmark = pytest.mark.anyio

SECRET = "SECRETHASH"


@pytest.mark.parametrize(
    ("text", "username"),
    [
        ("@econ_x", "econ_x"),
        ("econ_x", "econ_x"),
        (" Econ_X ", "Econ_X"),
        ("t.me/econ_x", "econ_x"),
        ("https://t.me/econ_x/", "econ_x"),
        ("http://www.telegram.me/econ_x", "econ_x"),
    ],
)
def test_parse_username(text, username):
    assert parse(text) == Target(username=username)


@pytest.mark.parametrize(
    "text",
    [
        f"https://t.me/+{SECRET}",
        f"t.me/+{SECRET}",
        f"t.me/joinchat/{SECRET}",
        f"https://t.me/joinchat/{SECRET}/",
    ],
)
def test_parse_invite_keeps_hash_out_of_repr(text):
    target = parse(text)
    assert target == Target(invite=SECRET)
    assert SECRET not in repr(target)
    assert invite_hash(text) == SECRET


@pytest.mark.parametrize(
    "text",
    [
        "",
        "@",
        "abc",  # too short
        "1channel",
        "#12",
        "t.me/",
        "t.me/+",
        "t.me/joinchat/",
        f"t.me/+{SECRET}/x",
        f"https://example.com/+{SECRET}",
        f"t.me/joinchat/{SECRET}!",
        "t.me/econ_x/45",
    ],
)
def test_parse_rejects_without_echo(text):
    with pytest.raises(ValueError) as info:
        parse(text)
    assert str(info.value) == BAD


async def rows(url: str, query: str) -> list[tuple]:
    async with await connect(url) as conn:
        return await (await conn.execute(query)).fetchall()


async def do_import(url: str, text: str) -> tuple[int, str]:
    lines: list[str] = []
    code = await run(io.StringIO(text), url, lines.append)
    return code, "\n".join(lines)


CSV = (
    "﻿target,groups,side\n"
    "@econ_x,Экономика,ru_independent\n"
    f"https://t.me/+{SECRET},Китай; Экономика;Китай,cn\n"
    "\n"
    "t.me/war_y,,\n"
)
CHANNELS = "SELECT id, username, invite, side, status FROM channels ORDER BY id"
GROUPS = "SELECT channel_id, grp FROM channel_groups ORDER BY channel_id, grp"


async def test_import_adds_channels_and_groups(db_commit):
    code, out = await do_import(db_commit, CSV)
    assert code == 0
    chans = await rows(db_commit, CHANNELS)
    assert [c[1:] for c in chans] == [
        ("econ_x", None, "ru_independent", "new"),
        (None, SECRET, "cn", "new"),
        ("war_y", None, None, "new"),
    ]
    a, b, _ = (c[0] for c in chans)
    assert await rows(db_commit, GROUPS) == [(a, "Экономика"), (b, "Китай"), (b, "Экономика")]
    assert out == f"added econ_x\nadded #{b}\nadded war_y\n3 added, 0 already known"
    assert SECRET not in out


async def test_rerun_no_duplicates_keeps_status(db_commit):
    await do_import(db_commit, CSV)
    async with await connect(db_commit) as conn:
        await conn.execute("UPDATE channels SET status = 'active' WHERE username = 'econ_x'")
    code, out = await do_import(
        db_commit,
        f"ECON_X,Россия,ru_state\nt.me/joinchat/{SECRET},,\nnew_z,,\n",
    )
    assert code == 0
    chans = await rows(db_commit, CHANNELS)
    assert len(chans) == 4
    assert chans[0][1:] == ("econ_x", None, "ru_state", "active")
    assert chans[1][3] == "cn"  # empty side keeps the old one
    assert (chans[0][0], "Россия") in await rows(db_commit, GROUPS)
    assert len(await rows(db_commit, GROUPS)) == 4
    assert out.endswith("1 added, 2 already known")
    assert SECRET not in out


async def test_bad_rows_import_nothing(db_commit):
    code, out = await do_import(
        db_commit, f"target,groups,side\n@econ_x,,\nhttps://evil.example/{SECRET},,\na,b,c,d\n"
    )
    assert code == 1
    assert out.splitlines() == [
        f"ERROR line 3: {BAD}.",
        "ERROR line 4: more than 3 columns. Use target,groups,side",
        "Nothing imported. Fix the CSV and run again.",
    ]
    assert SECRET not in out
    assert await rows(db_commit, CHANNELS) == []


async def test_notify_only_when_added(db_commit):
    assert import_channels.NOTIFY == f"NOTIFY {poll.CHANNEL}"
    async with await connect(db_commit, autocommit=True) as listen:
        await listen.execute(f"LISTEN {poll.CHANNEL}")

        async def notified() -> bool:
            gen = listen.notifies(timeout=0.5)
            async for _ in gen:
                return True
            return False

        await do_import(db_commit, "@econ_x,,\n")
        assert await notified()
        await do_import(db_commit, "@econ_x,,\n")
        assert not await notified()


def test_main_prints_class_name_only(monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin", io.StringIO("@econ_x,,\n"))
    monkeypatch.setenv("DATABASE_URL", f"postgresql://u:{SECRET}@/x?host=/nonexistent")
    assert import_channels.main() == 1
    out = capsys.readouterr().out
    assert out.startswith("ERROR: import failed (")
    assert SECRET not in out
