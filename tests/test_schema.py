"""Schema of `db/migrations/` (CHECKs, unique indexes, triggers, tsv, OAuth) and `state`."""

import re
from pathlib import Path

import psycopg
import pytest

from app.common.errors import CODES
from app.common.state import DEFAULTS, PAGE_MIN, get_state, set_state
from app.mcp.tools.channels import channels
from app.mcp.tools.fetch_new import fetch_new
from app.mcp.tools.guide import guide
from app.mcp.tools.memory_read import memory_read
from app.mcp.tools.posts import channel_posts, get_posts
from app.mcp.tools.remember import remember
from app.mcp.tools.search import search
from app.mcp.tools.status import status

pytestmark = pytest.mark.anyio

CONCEPT = Path(__file__).resolve().parents[1] / "docs" / "concept.md"


async def one(db, query: str, params: tuple = ()):
    cur = await db.execute(query, params)
    return await cur.fetchone()


async def channel(db, username: str = "chan") -> int:
    return (await one(db, "INSERT INTO channels (username) VALUES (%s) RETURNING id", (username,)))[
        0
    ]


async def post(db, channel_id: int, msg_id: int = 1, text: str = "") -> int:
    row = await one(
        db,
        "INSERT INTO posts (channel_id, msg_id, date, text) VALUES (%s, %s, now(), %s)"
        " RETURNING id",
        (channel_id, msg_id, text),
    )
    return row[0]


async def topic(db, norm: str = "rate") -> int:
    row = await one(
        db, "INSERT INTO topics (title, norm) VALUES (%s, %s) RETURNING id", (norm, norm)
    )
    return row[0]


async def fails(db, exc: type[Exception], query: str, params: tuple = ()) -> None:
    """The statement fails with `exc`; a savepoint keeps the test transaction usable."""
    with pytest.raises(exc):
        async with db.transaction():
            await db.execute(query, params)


DOSSIER = (
    "INSERT INTO dossier (channel_id, topic_id, kind, date, text, post_id, covers_until)"
    " VALUES (%s, %s, %s, current_date, 'x', %s, %s)"
)


async def test_reader_row(db):
    assert await one(db, "SELECT id, name FROM readers") == (1, "owner")


async def test_channel_checks_and_username_unique(db):
    ch = await channel(db, "Econ_X")
    assert await one(
        db, "SELECT status, kind, last_collected_id FROM channels WHERE id = %s", (ch,)
    ) == (
        "new",
        "telegram",
        0,
    )
    await fails(db, psycopg.errors.CheckViolation, "UPDATE channels SET status = 'gone'")
    await fails(
        db, psycopg.errors.UniqueViolation, "INSERT INTO channels (username) VALUES ('econ_x')"
    )
    await db.execute("INSERT INTO channels (username) VALUES (NULL), (NULL)")


async def test_channel_history_days_check(db):
    ch = await channel(db)
    depth = "UPDATE channels SET history_days = %s WHERE id = %s"
    for bad in (0, 366):
        await fails(db, psycopg.errors.CheckViolation, depth, (bad, ch))
    for good in (1, 365, None):
        await db.execute(depth, (good, ch))
    assert await one(db, "SELECT history_days FROM channels WHERE id = %s", (ch,)) == (None,)


async def test_post_unique_and_tsv(db):
    ch = await channel(db)
    p = await post(db, ch, 1, "Центробанк повысил ключевую ставку. Inflation is rising.")
    await fails(
        db,
        psycopg.errors.UniqueViolation,
        "INSERT INTO posts (channel_id, msg_id, date) VALUES (%s, 1, now())",
        (ch,),
    )
    found = await one(
        db,
        "SELECT id FROM posts WHERE tsv @@ plainto_tsquery('russian', 'ставки')"
        " AND tsv @@ plainto_tsquery('english', 'inflations')",
    )
    assert found == (p,)
    await db.execute("UPDATE posts SET text = 'Новый текст' WHERE id = %s", (p,))
    assert await one(db, "SELECT tsv @@ plainto_tsquery('russian', 'новые') FROM posts") == (True,)


async def test_cards_checks_unique_and_history(db):
    ch = await channel(db)
    await db.execute("INSERT INTO cards (channel_id, text, head) VALUES (NULL, 'g', 'gh')")
    await db.execute("INSERT INTO cards (channel_id, text, head) VALUES (%s, 'c', 'ch')", (ch,))
    # `_global` (NULL) is unique too, through COALESCE(channel_id, 0).
    await fails(
        db,
        psycopg.errors.UniqueViolation,
        "INSERT INTO cards (channel_id, text, head) VALUES (NULL, 'g2', 'gh2')",
    )
    await fails(
        db,
        psycopg.errors.UniqueViolation,
        "INSERT INTO cards (channel_id, text, head) VALUES (%s, 'c', 'h')",
        (ch,),
    )
    # Card length is limited only by state.card_max / head_max (005, A15): the DB takes more.
    await db.execute(
        "INSERT INTO cards (channel_id, text, head)"
        " VALUES (%s, repeat('a', 9000), repeat('h', 2000))",
        (await channel(db, "long"),),
    )
    assert await one(db, "SELECT count(*) FROM card_history") == (0,)

    await db.execute(
        "UPDATE cards SET text = 'c2', head = 'ch2', version = version + 1 WHERE channel_id = %s",
        (ch,),
    )
    await db.execute(
        "UPDATE cards SET text = 'c3', version = version + 1 WHERE channel_id = %s", (ch,)
    )
    cur = await db.execute(
        "SELECT channel_id, version, text, head FROM card_history ORDER BY version"
    )
    assert await cur.fetchall() == [(ch, 1, "c", "ch"), (ch, 2, "c2", "ch2")]
    assert await one(db, "SELECT version, text FROM cards WHERE channel_id = %s", (ch,)) == (
        3,
        "c3",
    )


async def test_dossier_checks(db):
    ch = await channel(db)
    p, p2 = await post(db, ch), await post(db, ch, 2)
    t = await topic(db)
    # A channel entry or shift must reference a post; _global may not.
    await fails(db, psycopg.errors.CheckViolation, DOSSIER, (ch, t, "entry", None, None))
    await fails(db, psycopg.errors.CheckViolation, DOSSIER, (ch, t, "shift", None, None))
    await db.execute(DOSSIER, (ch, t, "entry", p, None))
    await db.execute(DOSSIER, (ch, t, "shift", p2, None))
    await db.execute(DOSSIER, (None, t, "entry", None, None))
    # note: _global only.
    await fails(db, psycopg.errors.CheckViolation, DOSSIER, (ch, t, "note", p, None))
    await db.execute(DOSSIER, (None, t, "note", None, None))
    # summary <-> covers_until.
    await fails(db, psycopg.errors.CheckViolation, DOSSIER, (ch, t, "summary", None, None))
    await fails(db, psycopg.errors.CheckViolation, DOSSIER, (ch, t, "entry", p, "2026-11-01"))
    await db.execute(DOSSIER, (ch, t, "summary", None, "2026-11-01"))
    await fails(db, psycopg.errors.CheckViolation, DOSSIER, (None, t, "other", None, None))
    assert await one(db, "SELECT count(*) FROM dossier") == (5,)


async def test_dossier_ref_unique_with_text(db):
    """006 (`dossier_ref_text_uq`): one post in a topic takes rows with different texts only."""
    ch = await channel(db)
    p = await post(db, ch)
    t, t2 = await topic(db, "rate"), await topic(db, "oil")
    row = (
        "INSERT INTO dossier (channel_id, topic_id, kind, date, text, post_id)"
        " VALUES (%s, %s, %s, current_date, %s, %s)"
    )
    await db.execute(row, (ch, t, "entry", "a", p))
    await db.execute(row, (ch, t, "entry", "b", p))
    await fails(db, psycopg.errors.UniqueViolation, row, (ch, t, "entry", "a", p))
    # The key has no kind: a shift with the text of an entry is a repeat too.
    await fails(db, psycopg.errors.UniqueViolation, row, (ch, t, "shift", "a", p))
    await db.execute(row, (ch, t, "shift", "c", p))
    await db.execute(row, (ch, t2, "entry", "a", p))  # another topic
    await db.execute(row, (None, t, "entry", "a", p))  # _global = channel key 0
    await fails(db, psycopg.errors.UniqueViolation, row, (None, t, "shift", "a", p))
    # A long text is keyed by md5, so it fits the btree key.
    await db.execute(row, (ch, t, "entry", "x" * 10000, p))
    assert await one(db, "SELECT count(*) FROM dossier") == (6,)


async def test_topics_and_forecasts_checks(db):
    ch = await channel(db)
    p = await post(db, ch)
    await topic(db, "rate")
    await fails(
        db,
        psycopg.errors.UniqueViolation,
        "INSERT INTO topics (title, norm) VALUES ('Rate', 'rate')",
    )
    forecast = (
        "INSERT INTO forecasts (channel_id, post_id, made_at, deadline, statement, status)"
        " VALUES (%s, %s, current_date, current_date + 30, %s, %s)"
    )
    await db.execute(forecast, (ch, p, "x" * 400, "open"))
    await fails(db, psycopg.errors.CheckViolation, forecast, (ch, p, "x" * 401, "open"))
    await fails(db, psycopg.errors.CheckViolation, forecast, (ch, p, "x", "maybe"))
    await fails(db, psycopg.errors.NotNullViolation, forecast, (ch, None, "x", "open"))


async def test_memory_ref_must_be_a_post_of_its_channel(db):
    """005 (N26, A17): `(channel_id, post_id)` of `dossier`, `forecasts` = a post of the channel."""
    ch, other = await channel(db, "a"), await channel(db, "b")
    p, foreign = await post(db, ch), await post(db, other)
    t = await topic(db)
    await fails(db, psycopg.errors.ForeignKeyViolation, DOSSIER, (ch, t, "entry", foreign, None))
    await db.execute(DOSSIER, (ch, t, "entry", p, None))
    await db.execute(DOSSIER, (None, t, "entry", foreign, None))  # _global: any channel's post
    forecast = (
        "INSERT INTO forecasts (channel_id, post_id, made_at, deadline, statement)"
        " VALUES (%s, %s, current_date, current_date + 30, 'x')"
    )
    await fails(db, psycopg.errors.ForeignKeyViolation, forecast, (ch, foreign))
    await db.execute(forecast, (ch, p))


async def test_forecast_closed_at_matches_status(db):
    ch = await channel(db)
    p = await post(db, ch)
    forecast = (
        "INSERT INTO forecasts (channel_id, post_id, made_at, deadline, statement, status,"
        " closed_at) VALUES (%s, %s, current_date, current_date + 30, %s, %s, %s)"
    )
    await fails(db, psycopg.errors.CheckViolation, forecast, (ch, p, "a", "open", "2026-11-01"))
    await fails(db, psycopg.errors.CheckViolation, forecast, (ch, p, "b", "hit", None))
    await db.execute(forecast, (ch, p, "c", "open", None))
    await db.execute(forecast, (ch, p, "d", "miss", "2026-11-01"))


async def test_note_unique_per_topic(db):
    t, t2 = await topic(db, "rate"), await topic(db, "oil")
    await db.execute(DOSSIER, (None, t, "note", None, None))
    await fails(db, psycopg.errors.UniqueViolation, DOSSIER, (None, t, "note", None, None))
    await db.execute(DOSSIER, (None, t2, "note", None, None))
    await db.execute(DOSSIER, (None, t, "entry", None, None))
    await db.execute(DOSSIER, (None, t, "entry", None, None))  # only notes are unique


async def test_read_state_never_moves_back(db):
    ch = await channel(db)
    mark = "INSERT INTO read_state (reader_id, channel_id, read_until_id) VALUES (1, %s, %s)"
    await db.execute(mark, (ch, 50))
    await db.execute("UPDATE read_state SET read_until_id = 10 WHERE channel_id = %s", (ch,))
    upsert = mark + (
        " ON CONFLICT (reader_id, channel_id) DO UPDATE SET read_until_id = EXCLUDED.read_until_id"
    )
    await db.execute(upsert, (ch, 20))
    assert await one(db, "SELECT read_until_id FROM read_state") == (50,)
    await db.execute(upsert, (ch, 70))
    assert await one(db, "SELECT read_until_id FROM read_state") == (70,)


async def test_post_is_not_its_own_dup_and_invite_unique(db):
    ch = await channel(db)
    p, q = await post(db, ch, 1), await post(db, ch, 2)
    await fails(
        db, psycopg.errors.CheckViolation, "UPDATE posts SET dup_of = id WHERE id = %s", (p,)
    )
    await db.execute("UPDATE posts SET dup_of = %s WHERE id = %s", (p, q))
    invite = "INSERT INTO channels (invite) VALUES (%s)"
    await db.execute(invite, ("+HASH",))
    await fails(db, psycopg.errors.UniqueViolation, invite, ("+HASH",))
    await db.execute("INSERT INTO channels (invite) VALUES (NULL), (NULL)")


OAUTH_CLIENT = "INSERT INTO oauth_clients (client_id, info) VALUES (%s, '{}')"
PENDING = (
    "INSERT INTO oauth_authz_requests (tx_hash, client_id, params, expires_at)"
    " VALUES (%s, %s, '{}', now() + interval '5 minutes')"
)
CODE = (
    "INSERT INTO oauth_codes (code_hash, client_id, subject, scopes, requested_scopes, resource,"
    " code_challenge, redirect_uri, redirect_uri_provided_explicitly, expires_at)"
    " VALUES (%s, %s, '1', '{tg:read}', '{tg:read}', 'https://localhost/mcp', 'ch',"
    " 'https://claude.ai/api/mcp/auth_callback', true, now() + interval '1 minute')"
)
TOKEN = (
    "INSERT INTO oauth_tokens (token_hash, kind, client_id, subject, scopes, requested_scopes,"
    " resource, family_id, code_hash, expires_at)"
    " VALUES (%s, %s, %s, '1', '{tg:read}', '{tg:read}', 'https://localhost/mcp',"
    " gen_random_uuid(), 'c1', now() + interval '1 hour')"
)


async def test_oauth_keys_check_and_client_cascade(db):
    """008: hash PKs, `oauth_tokens.kind` CHECK, deleting a client deletes its rows."""
    await db.execute(OAUTH_CLIENT, ("a",))
    await db.execute(OAUTH_CLIENT, ("b",))
    await fails(db, psycopg.errors.UniqueViolation, OAUTH_CLIENT, ("a",))
    await fails(
        db, psycopg.errors.NotNullViolation, "INSERT INTO oauth_clients (client_id) VALUES ('c')"
    )
    for client in ("a", "b"):
        await db.execute(PENDING, ("tx-" + client, client))
        await db.execute(CODE, ("c-" + client, client))
        await db.execute(TOKEN, ("t-" + client, "access", client))
        await db.execute(TOKEN, ("r-" + client, "refresh", client))
    await fails(db, psycopg.errors.UniqueViolation, PENDING, ("tx-a", "a"))
    await fails(db, psycopg.errors.UniqueViolation, CODE, ("c-a", "a"))
    await fails(db, psycopg.errors.UniqueViolation, TOKEN, ("t-a", "refresh", "a"))
    await fails(db, psycopg.errors.CheckViolation, TOKEN, ("t-x", "id", "a"))
    for query in (PENDING, CODE):
        await fails(db, psycopg.errors.ForeignKeyViolation, query, ("x", "nobody"))
    await fails(db, psycopg.errors.ForeignKeyViolation, TOKEN, ("x", "access", "nobody"))
    await fails(
        db,
        psycopg.errors.NotNullViolation,
        "INSERT INTO oauth_authz_requests (tx_hash, client_id, params) VALUES ('tx', 'a', '{}')",
    )
    row = await one(
        db,
        "SELECT csrf_hash, login_ok_at, created_at <= now() FROM oauth_authz_requests"
        " WHERE tx_hash = 'tx-a'",
    )
    assert row == (None, None, True)
    assert await one(
        db, "SELECT used_at, grace_used_at, revoked_at FROM oauth_tokens WHERE token_hash = 'r-a'"
    ) == (None, None, None)

    await db.execute("DELETE FROM oauth_clients WHERE client_id = 'a'")
    for table in ("oauth_authz_requests", "oauth_codes", "oauth_tokens"):
        cur = await db.execute(f"SELECT DISTINCT client_id FROM {table}")
        assert await cur.fetchall() == [("b",)], table


async def test_users_and_login_attempts(db):
    user = (
        "INSERT INTO users (login, reader_id, password_hash, totp_secret)"
        " VALUES (%s, %s, 'scrypt$x', %s)"
    )
    await db.execute(user, ("owner", 1, b"fernet"))
    assert await one(db, "SELECT last_totp_step, reset_at FROM users") == (0, None)
    await fails(db, psycopg.errors.UniqueViolation, user, ("owner", 2, b"x"))
    await fails(db, psycopg.errors.UniqueViolation, user, ("other", 1, b"x"))  # one per reader
    await fails(db, psycopg.errors.ForeignKeyViolation, user, ("other", 2, b"x"))
    await fails(db, psycopg.errors.NotNullViolation, user, ("other", 1, None))

    attempt = "INSERT INTO login_attempts (key) VALUES (%s)"
    await db.execute(attempt, ("global",))
    await fails(db, psycopg.errors.UniqueViolation, attempt, ("global",))
    assert await one(db, "SELECT count, fails, next_at FROM login_attempts") == (0, 0, None)


async def test_oauth_events_and_tool_call_identity(db):
    event = (
        "INSERT INTO oauth_events (event, client_id, ok, detail, ip) VALUES (%s, %s, %s, %s, %s)"
    )
    await db.execute(event, ("register", None, False, "client_secret_post", "testclient"))
    await db.execute(event, ("token", "a", True, None, None))
    cur = await db.execute("SELECT event, at <= now() FROM oauth_events ORDER BY id")
    assert await cur.fetchall() == [("register", True), ("token", True)]
    await fails(db, psycopg.errors.NotNullViolation, event, ("token", "a", None, None, None))
    await fails(
        db,
        psycopg.errors.UniqueViolation,
        "INSERT INTO oauth_events (id, event, ok) SELECT min(id), 'x', true FROM oauth_events",
    )

    # tool_calls: identity columns are optional (in-memory calls have no token).
    await db.execute("INSERT INTO tool_calls (tool, ok) VALUES ('status', true)")
    await db.execute(
        "INSERT INTO tool_calls (tool, ok, client_id, subject) VALUES ('remember', true, 'a', '1')"
    )
    cur = await db.execute("SELECT tool, client_id, subject FROM tool_calls ORDER BY tool")
    assert await cur.fetchall() == [("remember", "a", "1"), ("status", None, None)]
    assert await one(
        db, "SELECT indexdef FROM pg_indexes WHERE indexname = 'tool_calls_subject_at_idx'"
    ) == ("CREATE INDEX tool_calls_subject_at_idx ON public.tool_calls USING btree (subject, at)",)


# (text, posts.norm): the only definition of the normalization is the column (005).
NORM_SAMPLES = [
    (
        "Ставка 16% https://t.me/econ/1 и www.cbr.ru/press #ЦБ #rates_2026 конец",
        "Ставка 16% и конец",
    ),
    ("HTTP://Example.COM/a?b=c   текст\n\n\tпосле  пробелов ", "текст после пробелов"),
    (
        "Флаг 🇷🇺 огонь 🔥 семья 👨‍👩‍👧 сердце ❤️ стрелка ← → ⬆ звезда ⭐ клавиша 1️⃣ ⯿ 🀀 🫿",
        "Флаг огонь семья сердце стрелка звезда клавиша 1",
    ),
    (
        "Край: ↏ и 🬀 остаются; t.me/+HASH и #tag в начале",
        "Край: ↏ и 🬀 остаются; и в начале",
    ),
    ("", ""),
    ("   ", ""),
]


async def test_posts_norm(db):
    """`posts.norm` (005): text without links, hashtags and emoji, whitespace collapsed."""
    ch = await channel(db)
    for i, (text, _) in enumerate(NORM_SAMPLES):
        await post(db, ch, i + 1, text)
    cur = await db.execute("SELECT text, norm FROM posts ORDER BY msg_id")
    assert await cur.fetchall() == NORM_SAMPLES
    await db.execute("UPDATE posts SET text = 'новый #тег' WHERE msg_id = 1")
    assert await one(db, "SELECT norm FROM posts WHERE msg_id = 1") == ("новый",)


async def test_state_defaults_and_set(db):
    assert await get_state(db, "poll_minutes") == 20
    assert await get_state(db, "page_chars") == 40000
    assert await get_state(db, "mode_chars") == {"full": 1200, "brief": 300, "headlines": 120}
    assert await get_state(db, "flood_until") is None
    assert await get_state(db, "oauth_login_until") is None
    assert await get_state(db, "legacy_enabled") is True
    assert await get_state(db, "write_limits") == {
        "mark_read": 20,
        "remember": 30,
        "memory_rewrite": 60,
        "channels": 60,
    }
    with pytest.raises(KeyError, match="no_such_key"):
        await get_state(db, "no_such_key")

    await set_state(db, "poll_minutes", 15)
    await set_state(db, "poll_minutes", 25)
    await set_state(db, "last_pass", {"at": "2026-11-24T10:00:00Z", "errors": 0})
    assert await get_state(db, "poll_minutes") == 25
    assert await get_state(db, "last_pass") == {"at": "2026-11-24T10:00:00Z", "errors": 0}
    assert await one(db, "SELECT count(*) FROM state WHERE key = 'poll_minutes'") == (1,)


TOO_SMALL = (
    "ERROR server_error: state.page_chars 100 is below 2000. Tell the user to fix it on the server."
)


@pytest.mark.parametrize(
    "tool, args",
    [
        (status, {}),
        (fetch_new, {}),
        (get_posts, {"refs": ["chan/1"]}),
        (channel_posts, {"channel": "chan"}),
        (search, {"query": "нефть"}),
        (memory_read, {"channels": ["_global"], "index": True}),
        (remember, {"items": [{"type": "note", "topic": "Интересы", "text": "x"}]}),
        (channels, {"action": "list"}),
        (guide, {}),
    ],
)
async def test_page_chars_below_min_is_server_error(db, tool, args):
    """N34: a hand-set `page_chars` below `PAGE_MIN` → one error line, nothing written."""
    await db.execute("UPDATE channels SET status = 'active' WHERE id = %s", (await channel(db),))
    await post(db, (await one(db, "SELECT id FROM channels"))[0], 1, "нефть")
    await set_state(db, "page_chars", PAGE_MIN - 1)
    assert await tool(db, **args) == TOO_SMALL.replace("100", str(PAGE_MIN - 1))
    await set_state(db, "page_chars", 100)
    assert await tool(db, **args) == TOO_SMALL
    assert await one(db, "SELECT count(*) FROM dossier") == (0,)
    await set_state(db, "page_chars", PAGE_MIN)
    assert not (await tool(db, **args)).startswith("ERROR")


def test_defaults_cover_concept_keys():
    """Every key of the concept list «`state` keys» has a default, and nothing else."""
    text = CONCEPT.read_text(encoding="utf-8")
    line = next(s for s in text.splitlines() if s.startswith("**`state` keys"))
    assert set(re.findall(r"`(\w+)`", line)) - {"state"} == set(DEFAULTS)


def test_codes_match_concept():
    """`CODES` = the concept list «General rules» → «Errors» (remarks in brackets skipped)."""
    text = CONCEPT.read_text(encoding="utf-8")
    line = next(s for s in text.splitlines() if s.startswith("- **Errors**"))
    listed = re.sub(r"\([^)]*\)", "", line.split("Codes:", 1)[1])
    assert set(re.findall(r"`(\w+)`", listed)) == CODES
