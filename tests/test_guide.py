"""`guide` (`app/mcp/tools/guide.py`): sections of the file and of `state.guide`, `all` within
`page_chars`, errors; `app/cli/guide.py` (`ops/guide.sh`): set, clear, show."""

import io

import pytest

from app.cli import guide as cli
from app.cli.guide import Refused, check
from app.common.db import connect
from app.common.state import get_state, set_state
from app.mcp.tools.guide import FILE, SECTIONS, guide, render, split

pytestmark = pytest.mark.anyio

SECRET = "SECRETPASSWORD"
OVERRIDE = "\n".join(
    f"## {name}\n\n{name.title()} rule one. {name.title()} rule two.\n\n### Sub\nMore {name}.\n"
    for name in SECTIONS
)


def test_file_has_the_sections():
    assert list(split(FILE.read_text(encoding="utf-8"))) == list(SECTIONS)


async def test_sections_from_file(db):
    text = FILE.read_text(encoding="utf-8")
    for name in SECTIONS:
        out = await render(db, name)
        assert out.startswith(f"## {name}\n")
        assert out == split(text)[name]
        assert out.count("\n## ") == 0
    assert await guide(db) == await render(db, "digest")
    full = await render(db, "all")
    assert full == "\n".join(split(text)[name] for name in SECTIONS)
    assert len(full) <= await get_state(db, "page_chars")
    assert "left " not in full.splitlines()[-1]


async def test_state_guide_overrides_file(db, snapshot):
    await set_state(db, "guide", OVERRIDE)
    assert (
        await render(db, "deep")
        == "## deep\n\nDeep rule one. Deep rule two.\n\n### Sub\nMore deep."
    )
    snapshot("guide_all", await render(db, "all"))
    await set_state(db, "guide", "")  # an empty override falls back to the file
    assert (await render(db, "digest")).startswith("## digest\n\nRules for «тг: что нового»")


async def test_all_pages_by_page_chars(db, small_pages, snapshot):
    await set_state(db, "guide", OVERRIDE)
    limit = 260
    await set_state(db, "page_chars", limit)
    out = await render(db, "all")
    assert len(out) <= limit
    snapshot("guide_all_left", out)
    assert out.splitlines()[-1].startswith("left ")
    # Every section alone still fits; a section longer than the page is cut.
    for name in SECTIONS:
        assert len(await render(db, name)) <= limit
    await set_state(db, "page_chars", 120)
    out = await render(db, "digest")
    assert len(out) <= 120 and out.endswith(f"[cut, {len(split(OVERRIDE)['digest'])}]")


async def test_errors(db):
    out = await guide(db, section="intro")
    assert out == (
        "ERROR bad_args: section=intro is unknown."
        " Pass section as one of: digest, channel, deep, memory, all."
    )
    await set_state(db, "guide", "## digest\nOnly digest.\n")
    assert (await guide(db, section="deep")).startswith(
        "ERROR bad_args: section=deep is missing from the guide."
    )
    assert await guide(db, section="all") == "## digest\nOnly digest."


@pytest.mark.parametrize(
    ("text", "error"),
    [
        ("", "sections must be digest, channel, deep, memory, each once; found: none."),
        ("Intro\n" + OVERRIDE, "text before the first '## ' heading."),
        (OVERRIDE + "## deep\nagain\n", "found: digest, channel, deep x2, memory."),
        (OVERRIDE.replace("## memory", "## mem"), "found: digest, channel, deep, mem."),
    ],
)
def test_check_refuses(text, error):
    with pytest.raises(Refused, match=r"^ERROR: ") as e:
        check(text)
    assert error in str(e.value)


def test_check_accepts():
    check(OVERRIDE)
    check("\n\n" + FILE.read_text(encoding="utf-8"))


async def state_guide(url: str):
    async with await connect(url) as conn:
        cur = await conn.execute("SELECT value FROM state WHERE key = 'guide'")
        row = await cur.fetchone()
    return row and row[0]


async def test_cli_set_show_clear(db_commit):
    out, err = [], []
    code = await cli.run(["set"], db_commit, out.append, io.StringIO(OVERRIDE), err.append)
    assert code == 0 and await state_guide(db_commit) == OVERRIDE
    assert out == [
        "OK: state.guide set, served from the next call · digest 66 · channel 70 · deep 58"
        " · memory 66 chars"
    ]
    out = []
    assert await cli.run(["show"], db_commit, out.append, err=err.append) == 0
    assert out == [OVERRIDE.rstrip("\n")] and err == ["source: state.guide"]

    out = []
    bad = io.StringIO("## digest\nonly\n")
    assert await cli.run(["set"], db_commit, out.append, bad) == 1
    assert out[0].startswith("ERROR: sections must be")
    assert await state_guide(db_commit) == OVERRIDE

    out, err = [], []
    assert await cli.run(["clear"], db_commit, out.append) == 0
    assert out == ["OK: state.guide cleared, the file app/mcp/guide.md is served"]
    assert await state_guide(db_commit) is None
    assert await cli.run(["clear"], db_commit, out.append) == 0
    assert out[-1] == "OK: state.guide was not set, the file app/mcp/guide.md is served"
    out = []
    assert await cli.run(["show"], db_commit, out.append, err=err.append) == 0
    assert out == [FILE.read_text(encoding="utf-8").rstrip("\n")]
    assert err == ["source: file app/mcp/guide.md"]


def test_main_prints_class_name_only(monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["guide", "clear"])
    monkeypatch.setenv("DATABASE_URL", f"postgresql://u:{SECRET}@/x?host=/nonexistent")
    assert cli.main() == 1
    out = capsys.readouterr().out
    assert out.startswith("ERROR: guide command failed (")
    assert SECRET not in out
