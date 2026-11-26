"""`app/collector/normalize.py` (Message -> Post) and `app/collector/login.py` (session file)."""

import stat
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest
from telethon.errors import PhoneCodeInvalidError
from telethon.tl.types import (
    Document,
    DocumentAttributeAudio,
    DocumentAttributeFilename,
    DocumentAttributeVideo,
    GeoPointEmpty,
    MessageActionPinMessage,
    MessageEmpty,
    MessageFwdHeader,
    MessageMediaDocument,
    MessageMediaEmpty,
    MessageMediaGeo,
    MessageMediaPhoto,
    MessageMediaPoll,
    MessageMediaWebPage,
    MessageService,
    PeerChannel,
    PeerUser,
    Poll,
    PollResults,
    TextWithEntities,
    WebPageEmpty,
)

from app.collector.login import login
from app.collector.normalize import MEDIA_KINDS, Post, media_kind, normalize
from app.common.config import Config
from tests.fakes import message

DATE = datetime(2026, 11, 24, 10, 0, tzinfo=UTC)


def doc(*attrs) -> MessageMediaDocument:
    d = Document(1, 2, b"", DATE, "application/octet-stream", 10, 2, list(attrs))
    return MessageMediaDocument(document=d)


def test_text_post_all_fields():
    msg = message(
        5,
        42,
        "Hello",
        views=1200,
        forwards=7,
        grouped_id=99,
        fwd_from=MessageFwdHeader(DATE, from_id=PeerChannel(777), channel_post=13),
    )
    assert normalize(msg) == Post(
        msg_id=42,
        date=DATE,
        text="Hello",
        media_kind=None,
        views=1200,
        forwards=7,
        fwd_from_chat_id=777,
        fwd_from_msg_id=13,
        grouped_id=99,
    )


def test_date_is_utc():
    tbilisi = timezone(timedelta(hours=4))
    post = normalize(message(5, 1, "x", date=datetime(2026, 11, 24, 14, 0, tzinfo=tbilisi)))
    assert post.date == DATE and post.date.utcoffset() == timedelta(0)
    assert normalize(message(5, 1, "x", date=DATE.replace(tzinfo=None))).date == DATE


@pytest.mark.parametrize(
    "media, kind",
    [
        (None, None),
        (MessageMediaEmpty(), None),
        (MessageMediaPhoto(), "photo"),
        (MessageMediaDocument(video=True), "video"),
        (MessageMediaDocument(round=True), "video"),
        (MessageMediaDocument(voice=True), "voice"),
        (doc(DocumentAttributeVideo(10, 640, 480)), "video"),
        (doc(DocumentAttributeAudio(10, voice=True)), "voice"),
        (doc(DocumentAttributeAudio(10, title="Song")), "audio"),
        (doc(DocumentAttributeFilename("report.pdf")), "document"),
        (MessageMediaDocument(), "document"),
        (MessageMediaPoll(Poll(1, TextWithEntities("Q?", []), [], 0), PollResults()), "poll"),
        (MessageMediaWebPage(WebPageEmpty(1)), "webpage"),
        (MessageMediaGeo(GeoPointEmpty()), "other"),
    ],
)
def test_media_kind(media, kind):
    assert media_kind(media) == kind
    assert kind is None or kind in MEDIA_KINDS


def test_caption_kept_with_media():
    post = normalize(message(5, 3, "Caption", media=MessageMediaPhoto()))
    assert (post.text, post.media_kind) == ("Caption", "photo")


def test_media_without_text_kept():
    post = normalize(message(5, 3, "", media=MessageMediaPhoto(), grouped_id=8))
    assert (post.text, post.media_kind, post.grouped_id) == ("", "photo", 8)


def test_skipped():
    service = MessageService(4, PeerChannel(5), DATE, action=MessageActionPinMessage())
    assert normalize(service) is None
    assert normalize(MessageEmpty(6, PeerChannel(5))) is None  # Telethon's patched class
    assert normalize(message(5, 7, "")) is None
    assert normalize(message(5, 8, "  \n ", media=MessageMediaEmpty())) is None


def test_forward_from_user_has_no_source():
    fwd = MessageFwdHeader(DATE, from_id=PeerUser(3))
    post = normalize(message(5, 9, "x", fwd_from=fwd))
    assert (post.fwd_from_chat_id, post.fwd_from_msg_id) == (None, None)
    hidden = normalize(message(5, 10, "x", fwd_from=MessageFwdHeader(DATE, from_name="Anon")))
    assert hidden.fwd_from_chat_id is None


# --- login ------------------------------------------------------------------------------

HASH = "0123456789abcdef0123456789abcdef"
CFG = Config(database_url="postgresql://x", tg_api_id=12345, tg_api_hash=HASH)


class FakeLoginClient:
    """Creates the session file like Telethon's SQLiteSession; `start` may raise `error`."""

    def __init__(self, session: Path, error: Exception | None = None) -> None:
        session.write_bytes(b"sqlite")
        self.error = error
        self.kw: dict = {}
        self.disconnected = False

    async def start(self, **kw) -> None:
        self.kw = kw
        if self.error:
            raise self.error

    async def disconnect(self) -> None:
        self.disconnected = True


@pytest.mark.anyio
async def test_login_saves_session_600(tmp_path):
    session = tmp_path / "tg.session"
    lines: list[str] = []
    clients: list[FakeLoginClient] = []

    def make(path: Path, api_id: int, api_hash: str) -> FakeLoginClient:
        assert (path, api_id, api_hash) == (session, 12345, HASH)
        clients.append(FakeLoginClient(path))
        return clients[-1]

    assert await login(CFG, session=session, make_client=make, out=lines.append) == 0
    assert stat.S_IMODE(session.stat().st_mode) == 0o600
    (client,) = clients
    assert client.disconnected
    assert {"phone", "code_callback", "password"} <= client.kw.keys()
    assert all(callable(client.kw[k]) for k in ("phone", "code_callback", "password"))
    assert lines == [f"Logged in. Session saved to {session} (mode 600)."]


@pytest.mark.anyio
async def test_login_error_shows_class_only(tmp_path):
    session = tmp_path / "tg.session"
    lines: list[str] = []
    error = PhoneCodeInvalidError(request=None)
    error.args = (f"secret {HASH} +995555000000",)
    clients: list[FakeLoginClient] = []

    def make(path: Path, api_id: int, api_hash: str) -> FakeLoginClient:
        clients.append(FakeLoginClient(path, error))
        return clients[-1]

    assert await login(CFG, session=session, make_client=make, out=lines.append) == 1
    assert clients[0].disconnected
    assert stat.S_IMODE(session.stat().st_mode) == 0o600
    (line,) = lines
    assert line.startswith("ERROR: login failed (PhoneCodeInvalidError)")
    assert HASH not in line and "+995" not in line


@pytest.mark.anyio
@pytest.mark.parametrize("cfg", [Config(database_url="x"), Config(database_url="x", tg_api_id=1)])
async def test_login_needs_api_keys(tmp_path, cfg):
    lines: list[str] = []

    def make(*a):
        raise AssertionError("no client without TG_API_ID/TG_API_HASH")

    assert await login(cfg, session=tmp_path / "tg.session", make_client=make, out=lines.append)
    assert lines[0].startswith("ERROR: TG_API_ID or TG_API_HASH is not set.")


@pytest.mark.anyio
async def test_login_needs_session_dir(tmp_path):
    lines: list[str] = []
    session = tmp_path / "missing" / "tg.session"
    assert await login(CFG, session=session, make_client=FakeLoginClient, out=lines.append) == 1
    assert lines[0].startswith(f"ERROR: {session.parent} does not exist.")
