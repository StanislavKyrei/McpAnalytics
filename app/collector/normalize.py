"""Telethon message -> `Post`: the fields kept by the concept «What is stored and how it is marked».

Service messages, empty slots and posts with neither text nor media give `None` (not stored);
a blank `Message` is logged with its field names (never texts). Rich posts (`rich_message`)
give the plain text of their blocks, a media block as a `[photo]`-style label line. Media itself
is never stored, only its kind.
"""

import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from telethon.tl.types import (
    DocumentAttributeAudio,
    DocumentAttributeVideo,
    Message,
    MessageMediaDocument,
    MessageMediaEmpty,
    MessageMediaPhoto,
    MessageMediaPoll,
    MessageMediaWebPage,
    PeerChannel,
)

log = logging.getLogger(__name__)

MEDIA_KINDS = ("photo", "video", "document", "audio", "voice", "poll", "webpage", "other")


@dataclass(frozen=True)
class Post:
    msg_id: int
    date: datetime  # UTC
    text: str  # text or media caption, '' if none
    media_kind: str | None  # one of MEDIA_KINDS, None = no media
    views: int | None
    forwards: int | None
    fwd_from_chat_id: int | None  # source channel id (Telegram's, as in `channels.tg_id`)
    fwd_from_msg_id: int | None
    grouped_id: int | None  # album id; albums are glued on output


def normalize(msg: Any) -> Post | None:
    """`Post` for a channel message; `None` for service/empty messages and blank posts."""
    if not isinstance(msg, Message):  # MessageService, MessageEmpty
        return None
    rich = getattr(msg, "rich_message", None)
    text = rich_text(rich) or msg.message or ""
    kind = media_kind(msg.media)
    if kind is None and rich is not None:
        kind = "photo" if rich.photos else "document" if rich.documents else None
    if not text.strip() and kind is None:
        names = [k for k, v in msg.to_dict().items() if k != "_" and v]
        channel = getattr(msg.peer_id, "channel_id", None)
        fields = ", ".join(names)
        log.warning("blank message %s in channel %s dropped; fields: %s", msg.id, channel, fields)
        return None
    chat_id = msg_id = None
    fwd = msg.fwd_from
    if fwd is not None and isinstance(fwd.from_id, PeerChannel):
        chat_id, msg_id = fwd.from_id.channel_id, fwd.channel_post
    return Post(
        msg_id=msg.id,
        date=_utc(msg.date),
        text=text,
        media_kind=kind,
        views=msg.views,
        forwards=msg.forwards,
        fwd_from_chat_id=chat_id,
        fwd_from_msg_id=msg_id,
        grouped_id=msg.grouped_id,
    )


def media_kind(media: Any) -> str | None:
    """One of `MEDIA_KINDS`, or `None` when the message has no media."""
    if media is None or isinstance(media, MessageMediaEmpty):
        return None
    if isinstance(media, MessageMediaPhoto):
        return "photo"
    if isinstance(media, MessageMediaPoll):
        return "poll"
    if isinstance(media, MessageMediaWebPage):
        return "webpage"
    if not isinstance(media, MessageMediaDocument):
        return "other"
    if media.voice:
        return "voice"
    if media.video or media.round:
        return "video"
    for attr in getattr(media.document, "attributes", None) or []:
        if isinstance(attr, DocumentAttributeAudio):
            return "voice" if attr.voice else "audio"
        if isinstance(attr, DocumentAttributeVideo):
            return "video"
    return "document"


# --- rich messages: `RichMessage` block tree -> plain text --------------------------------

# RichText types that show their `text` as is (markup dropped)
WRAPPED = {
    f"Text{n}"
    for n in (
        "Plain Email Phone Diff Bold Italic Underline Strike Fixed Marked Spoiler Subscript"
        " Superscript Anchor Date Mention MentionName Hashtag Cashtag BotCommand BankCard"
        " AutoUrl AutoEmail AutoPhone TonAddress Button"
    ).split()
}
# blocks of one `text` line
LINE_BLOCKS = {
    f"PageBlock{n}"
    for n in (
        "Title Subtitle Header Subheader Heading1 Heading2 Heading3 Heading4 Heading5 Heading6"
        " Kicker Paragraph Footer Preformatted Thinking"
    ).split()
}
# blocks shown as a `[<kind>]` label line (kind = type name without `PageBlock`, lowercased),
# then their `PageCaption`
MEDIA_BLOCKS = {f"PageBlock{n}" for n in "Photo Video Audio Document Embed Map".split()}
SKIP_BLOCKS = {"PageBlockAnchor", "PageBlockButtonRow", "PageBlockUnsupported"}
# fields the generic walk reads in unknown types (never `html`, `url`)
WALK_FIELDS = "text title caption credit author source alt items blocks rows cells cover".split()


def rich_text(rich: Any) -> str:
    """Plain text of a `RichMessage`: a line per block, no markup; '' for `None` or no text.

    A media block (`MEDIA_BLOCKS`) gives a label line `[photo]`, `[video]`, `[audio]`,
    `[document]`, `[embed]` or `[map]`, then its caption and credit lines.
    """
    if rich is None:
        return ""
    out: list[str] = []
    for line in "\n".join(_lines(rich.to_dict().get("blocks"))).split("\n"):
        line = line.rstrip()
        if line or (out and out[-1]):  # runs of blank lines -> one
            out.append(line)
    return "\n".join(out).strip()


def _text(x: Any) -> str:
    """RichText node (a `to_dict()` dict or a plain str) -> str."""
    if isinstance(x, str):
        return x
    if not isinstance(x, dict):
        return ""
    t = x.get("_")
    if t in WRAPPED:
        return _text(x.get("text"))
    if t == "TextConcat":
        return "".join(_text(p) for p in x.get("texts") or [])
    if t == "TextUrl":
        text, url = _text(x.get("text")), x.get("url") or ""
        return text if url in text else f"{text} ({url})"
    if t == "TextCustomEmoji":
        return x.get("alt") or ""
    if t == "TextMath":
        return x.get("source") or ""
    if t in ("TextImage", "TextEmpty"):
        return ""
    return "\n".join(_walk(x))


def _lines(x: Any) -> list[str]:
    """Block, list of blocks or any node -> lines."""
    if isinstance(x, list):
        return [s for e in x for s in _lines(e)]
    if isinstance(x, dict):
        return _block(x)
    return _one(x) if isinstance(x, str) else []


def _block(b: dict) -> list[str]:
    t = b.get("_")
    if t in LINE_BLOCKS:
        return _one(_text(b.get("text")))
    if t in MEDIA_BLOCKS:
        return [f"[{t.removeprefix('PageBlock').lower()}]"] + _caption(b.get("caption"))
    if t in SKIP_BLOCKS:
        return []
    match t:
        case "PageBlockAuthorDate":
            return _one(_text(b.get("author")))
        case "PageBlockMath":
            return _one(b.get("source") or "")
        case "PageBlockDivider":
            return [""]
        case "PageBlockList" | "PageBlockOrderedList":
            return _list(b)
        case "PageBlockTable":
            rows = [r.get("cells") or [] for r in b.get("rows") or []]
            return _one(_text(b.get("title"))) + [
                " | ".join(_text(c.get("text")) for c in cells) for cells in rows
            ]
        case "PageBlockBlockquote" | "PageBlockPullquote":
            return _one(_text(b.get("text"))) + _quote(b.get("caption"))
        case "PageBlockBlockquoteBlocks":
            return _lines(b.get("blocks")) + _quote(b.get("caption"))
        case "PageBlockCollage" | "PageBlockSlideshow":
            return _lines(b.get("items")) + _caption(b.get("caption"))
        case "PageBlockDetails":
            return _one(_text(b.get("title"))) + _lines(b.get("blocks"))
        case "PageBlockCover":
            return _lines(b.get("cover"))
        case "PageBlockEmbedPost":
            head = _one(b.get("author") or "")
            return head + _lines(b.get("blocks")) + _caption(b.get("caption"))
        case "PageBlockRelatedArticles":
            titles = [s for a in b.get("articles") or [] for s in _one(a.get("title") or "")]
            return _one(_text(b.get("title"))) + titles
        case "PageBlockChannel":
            return _one((b.get("channel") or {}).get("title") or "")
    return _one(_text(b))  # RichText or an unknown type (generic walk)


def _list(b: dict) -> list[str]:
    """`• ` or `N. ` items; an item's further lines are indented by 2 spaces per level."""
    ordered = b.get("_") == "PageBlockOrderedList"
    start = b.get("start") or 1
    out: list[str] = []
    for i, item in enumerate(b.get("items") or []):
        mark = f"{item.get('num') or start + i}. " if ordered else "• "
        lines = _one(_text(item.get("text"))) if "text" in item else _lines(item.get("blocks"))
        lines = lines or [""]
        out.append(mark + lines[0])
        out += ["  " + s if s else s for s in lines[1:]]
    return out


def _caption(c: Any) -> list[str]:
    """`PageCaption`: its text, then its credit."""
    return _one(_text(c.get("text"))) + _one(_text(c.get("credit"))) if c else []


def _quote(c: Any) -> list[str]:
    text = _text(c)
    return [f"— {text}"] if text.strip() else []


def _walk(x: dict) -> list[str]:
    """Unknown type: lines of the `WALK_FIELDS` it has, recursively."""
    return [s for f in WALK_FIELDS for s in _lines(x.get(f))]


def _one(s: str) -> list[str]:
    return s.split("\n") if s.strip() else []


def _utc(d: datetime) -> datetime:
    """Telethon gives aware UTC dates; a naive one is taken as UTC."""
    return d.replace(tzinfo=UTC) if d.tzinfo is None else d.astimezone(UTC)
