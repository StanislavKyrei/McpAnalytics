"""`app/collector/normalize.py` (Message -> Post) and `app/collector/login.py` (session file)."""

import logging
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
    DocumentEmpty,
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
    PageBlockAuthorDate,
    PageBlockBlockquote,
    PageBlockCollage,
    PageBlockDetails,
    PageBlockDivider,
    PageBlockEmbed,
    PageBlockHeading2,
    PageBlockList,
    PageBlockMath,
    PageBlockOrderedList,
    PageBlockParagraph,
    PageBlockPhoto,
    PageBlockPullquote,
    PageBlockTable,
    PageBlockTitle,
    PageBlockVideo,
    PageCaption,
    PageListItemBlocks,
    PageListItemText,
    PageListOrderedItemText,
    PageTableCell,
    PageTableRow,
    PeerChannel,
    PeerUser,
    PhotoEmpty,
    Poll,
    PollResults,
    RichMessage,
    TextBold,
    TextConcat,
    TextCustomEmoji,
    TextEmpty,
    TextImage,
    TextMath,
    TextPlain,
    TextUrl,
    TextWithEntities,
    WebPageEmpty,
)

from app.collector.login import login
from app.collector.normalize import MEDIA_KINDS, Post, media_kind, normalize, rich_text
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


# --- rich_text ----------------------------------------------------------------------------


def rich(*blocks) -> RichMessage:
    return RichMessage(list(blocks), [], [])


def p(text: str) -> PageBlockParagraph:
    return PageBlockParagraph(TextPlain(text))


def cap(text: str = "", credit: str = "") -> PageCaption:
    return PageCaption(TextPlain(text) if text else TextEmpty(), TextPlain(credit))


def test_rich_text_headings_links_markup():
    para = TextConcat(
        [
            TextPlain("See "),
            TextBold(TextPlain("this")),
            TextPlain(" "),
            TextUrl(TextPlain("site"), "https://x.org", 0),
            TextPlain(" "),
            TextCustomEmoji(1, ":fire:"),
            TextImage(2, 10, 10),
            TextPlain(", "),
            TextMath("a+b"),
        ]
    )
    shown = TextUrl(TextPlain("https://y.org/a"), "https://y.org/a", 0)
    text = rich_text(
        rich(
            PageBlockTitle(TextPlain("Title")),
            PageBlockHeading2(TextPlain("Head")),
            PageBlockAuthorDate(TextPlain("Ivan"), DATE),
            PageBlockParagraph(para),
            PageBlockParagraph(shown),
        )
    )
    assert text == "Title\nHead\nIvan\nSee this site (https://x.org) :fire:, a+b\nhttps://y.org/a"


def test_rich_text_lists():
    nested = PageBlockList(
        [
            PageListItemText(TextPlain("one")),
            PageListItemBlocks(
                [
                    p("two"),
                    PageBlockList(
                        [
                            PageListItemText(TextPlain("deep")),
                            PageListItemBlocks(
                                [p("p"), PageBlockList([PageListItemText(TextPlain("deeper"))])]
                            ),
                        ]
                    ),
                ]
            ),
        ]
    )
    assert rich_text(rich(nested)) == "• one\n• two\n  • deep\n  • p\n    • deeper"
    items = [PageListOrderedItemText(TextPlain("a")), PageListOrderedItemText(TextPlain("b"))]
    assert rich_text(rich(PageBlockOrderedList(items))) == "1. a\n2. b"
    assert rich_text(rich(PageBlockOrderedList(items, start=3))) == "3. a\n4. b"
    numbered = [PageListOrderedItemText(TextPlain("x"), num="IV"), items[0]]
    assert rich_text(rich(PageBlockOrderedList(numbered))) == "IV. x\n2. a"


def test_rich_text_table_media_quotes():
    rows = [
        PageTableRow([PageTableCell(text=TextPlain("a")), PageTableCell(text=TextPlain("1"))]),
        PageTableRow([PageTableCell(text=TextPlain("b")), PageTableCell()]),
    ]
    collage = PageBlockCollage(
        [PageBlockPhoto(1, cap("p1")), PageBlockVideo(2, cap("v2"))], cap("All")
    )
    embed = PageBlockEmbed(cap("Clip"), url="https://e.org/x", html="<iframe src=x>")
    text = rich_text(
        rich(
            PageBlockTable(TextPlain("Results"), rows),
            PageBlockTable(TextEmpty(), rows[:1]),
            PageBlockPhoto(3, cap("Cap", "Reuters")),
            PageBlockPhoto(4, cap()),
            collage,
            embed,
            PageBlockBlockquote(TextPlain("Quote"), TextPlain("Author")),
            PageBlockPullquote(TextPlain("Pull"), TextEmpty()),
            PageBlockDetails([p("hidden")], TextPlain("More")),
            PageBlockMath("E=mc^2"),
        )
    )
    assert text == (
        "Results\na | 1\nb |\na | 1\n[photo]\nCap\nReuters\n[photo]\n[photo]\np1\n[video]\nv2\n"
        "All\n[embed]\nClip\nQuote\n— Author\nPull\nMore\nhidden\nE=mc^2"
    )


def test_rich_text_media_labels():
    collage = PageBlockCollage([PageBlockPhoto(1, cap()), PageBlockPhoto(2, cap("b"))], cap("Both"))
    blocks = [p("Text"), PageBlockPhoto(3, cap("Cap")), PageBlockPhoto(4, cap()), collage]
    assert rich_text(rich(*blocks)) == "Text\n[photo]\nCap\n[photo]\n[photo]\n[photo]\nb\nBoth"
    assert rich_text(rich(PageBlockVideo(5, cap("Clip")))) == "[video]\nClip"


def test_rich_text_dividers_and_blanks():
    blocks = [p("a"), PageBlockDivider(), PageBlockDivider(), p(""), p("b\n\n\nc"), p("  ")]
    assert rich_text(rich(PageBlockDivider(), *blocks, PageBlockDivider())) == "a\n\nb\n\nc"


def test_rich_text_unknown_types_walked():
    block = {
        "_": "PageBlockFuture",
        "text": TextPlain("new").to_dict(),
        "caption": cap("cap", "cred").to_dict(),
        "url": "https://u.org",
        "html": "<b>x</b>",
        "items": [p("item").to_dict(), "raw"],
    }
    inline = TextConcat([TextPlain("a "), {"_": "TextFuture", "text": "b", "url": "https://v"}])
    text = rich_text(rich(block, PageBlockParagraph(inline)))
    assert text == "new\ncap\ncred\nitem\nraw\na b"


@pytest.mark.parametrize("value", [None, rich(), rich(p(""), PageBlockDivider(), cap().to_dict())])
def test_rich_text_empty(value):
    assert rich_text(value) == ""


# --- normalize of rich posts and blank messages ---------------------------------------------


def test_rich_post_text():
    msg = message(5, 11, "", views=3, rich_message=rich(PageBlockTitle(TextPlain("T")), p("body")))
    post = normalize(msg)
    assert (post.msg_id, post.text, post.media_kind, post.views) == (11, "T\nbody", None, 3)


def test_rich_post_media_without_caption():
    photo = normalize(message(5, 12, "", rich_message=RichMessage([], [PhotoEmpty(1)], [])))
    assert (photo.text, photo.media_kind) == ("", "photo")
    blocks = [PageBlockPhoto(1, cap())]
    document = normalize(
        message(5, 13, "", rich_message=RichMessage(blocks, [], [DocumentEmpty(2)]))
    )
    assert (document.text, document.media_kind) == ("[photo]", "document")
    both = RichMessage([], [PhotoEmpty(1)], [DocumentEmpty(2)])
    assert normalize(message(5, 14, "", rich_message=both)).media_kind == "photo"
    video = MessageMediaDocument(video=True)
    assert normalize(message(5, 15, "", media=video, rich_message=both)).media_kind == "video"
    only_photo = RichMessage([PageBlockPhoto(1, cap())], [PhotoEmpty(1)], [])
    post = normalize(message(5, 18, "", rich_message=only_photo))
    assert (post.text, post.media_kind) == ("[photo]", "photo")


def test_rich_post_empty_falls_back_to_message():
    post = normalize(message(5, 16, "plain", rich_message=rich(p(""))))
    assert post.text == "plain"


def test_blank_message_logged_without_text(caplog):
    caplog.set_level(logging.WARNING, logger="app.collector.normalize")
    msg = message(5, 17, "  \n ", views=4, media=MessageMediaEmpty(), rich_message=rich(p(" ")))
    assert normalize(msg) is None
    (record,) = caplog.records
    line = record.getMessage()
    assert line.startswith("blank message 17 in channel 5 dropped; fields: ")
    fields = line.split("fields: ")[1].split(", ")
    assert {"id", "peer_id", "date", "message", "views", "rich_message"} <= set(fields)
    assert "_" not in fields and "forwards" not in fields


def test_service_and_empty_not_logged(caplog):
    caplog.set_level(logging.WARNING, logger="app.collector.normalize")
    service = MessageService(4, PeerChannel(5), DATE, action=MessageActionPinMessage())
    assert normalize(service) is None
    assert normalize(MessageEmpty(6, PeerChannel(5))) is None
    assert caplog.records == []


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
