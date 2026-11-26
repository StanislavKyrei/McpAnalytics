"""Telethon message -> `Post`: the fields the concept «Что сохраняется» keeps, nothing else.

Service messages, empty slots and posts with neither text nor media give `None` (not stored).
Media itself is never stored, only its kind.
"""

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
    text = msg.message or ""
    kind = media_kind(msg.media)
    if not text.strip() and kind is None:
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


def _utc(d: datetime) -> datetime:
    """Telethon gives aware UTC dates; a naive one is taken as UTC."""
    return d.replace(tzinfo=UTC) if d.tzinfo is None else d.astimezone(UTC)
