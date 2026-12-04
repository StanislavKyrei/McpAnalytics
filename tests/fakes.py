"""Fake Telegram for collector tests: no network, no real time."""

from collections.abc import Callable
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

from telethon.errors import FloodWaitError
from telethon.tl.types import (
    Channel,
    ChannelForbidden,
    ChatPhotoEmpty,
    Message,
    MessageEmpty,
    PageBlockParagraph,
    PeerChannel,
    RichMessage,
    TextPlain,
    User,
)


def rich(*blocks: Any, photos: Any = (), documents: Any = ()) -> RichMessage:
    """A `RichMessage` for `message(..., rich_message=...)`; a `str` block is a paragraph."""
    return RichMessage(
        [PageBlockParagraph(TextPlain(b)) if isinstance(b, str) else b for b in blocks],
        list(photos),
        list(documents),
    )


def message(channel_id: int, msg_id: int, text: str = "", **kw: Any) -> Message:
    """A Telethon channel post built offline; extra fields (views, media, ...) via `kw`."""
    kw.setdefault("date", datetime(2026, 11, 24, 10, 0, tzinfo=UTC))
    return Message(id=msg_id, peer_id=PeerChannel(channel_id), message=text, post=True, **kw)


def tg_channel(
    tg_id: int, username: str | None = None, *, left: bool = False, **kw: Any
) -> Channel:
    """A Telethon `Channel` as in `.chats` of lookups and invites; `left` = not a member."""
    kw.setdefault("title", f"Channel {tg_id}")
    kw.setdefault("access_hash", tg_id * 10)
    return Channel(
        id=tg_id,
        photo=ChatPhotoEmpty(),
        date=None,
        username=username,
        left=left,
        broadcast=True,
        **kw,
    )


class FakeClient:
    """Stands in for `TelegramClient` in `Tg`: `await client(request)`.

    - `messages`: channel id -> fixture messages; `GetHistoryRequest` and (channels)
      `GetMessagesRequest` answer from them.
    - `channels`: tg_id -> `Channel` or `ChannelForbidden`; `GetChannelsRequest` answers the
      asked ones found there in `.chats` (others are left out).
    - `floods`: FloodWait seconds raised by the next calls, one per call, in order.
    - `floods_by`: request class name -> FloodWait seconds raised by its next calls, in order.
    - `GetUsersRequest` (the session probe of a pass) answers one stub `User` (the account);
      `ReadHistoryRequest` (a read mark) answers `True`.
    - `handlers`: request class name -> function(request) -> response, for other requests.
    - `calls`: every request received, in order (also the flooded and the disconnected ones).
    - Link: `is_connected()` = `connected`; `disconnect_after` = N -> N more calls are answered,
      then the link drops (as after Telethon spent its retries): every call raises
      `ConnectionError`. `connect()` raises the next of `connect_fails`, else restores the link
      (`disconnect_after` cleared); `connects` counts its calls.
    """

    def __init__(self, messages: dict[int, list[Message]] | None = None) -> None:
        self.messages = messages or {}
        self.channels: dict[int, Channel | ChannelForbidden] = {}
        self.floods: list[int] = []
        self.floods_by: dict[str, list[int]] = {}
        self.handlers: dict[str, Callable[[Any], Any]] = {}
        self.calls: list[Any] = []
        self.flood_sleep_threshold = 60
        self.connected = True
        self.disconnect_after: int | None = None
        self.connect_fails: list[Exception] = []
        self.connects = 0

    @property
    def names(self) -> list[str]:
        return [type(r).__name__ for r in self.calls]

    def is_connected(self) -> bool:
        return self.connected

    async def connect(self) -> None:
        self.connects += 1
        if self.connect_fails:
            raise self.connect_fails.pop(0)
        self.connected = True
        self.disconnect_after = None

    async def __call__(self, request: Any) -> Any:
        self.calls.append(request)
        if self.disconnect_after is not None:
            if self.disconnect_after == 0:
                self.connected = False
            else:
                self.disconnect_after -= 1
        if not self.connected:
            raise ConnectionError("Cannot send requests while disconnected")
        if self.floods:
            raise FloodWaitError(request, capture=self.floods.pop(0))
        name = type(request).__name__
        if self.floods_by.get(name):
            raise FloodWaitError(request, capture=self.floods_by[name].pop(0))
        if name in self.handlers:
            return self.handlers[name](request)
        if name == "GetHistoryRequest":
            return self._history(request)
        if name == "GetMessagesRequest":
            return self._by_id(request)
        if name == "GetUsersRequest":
            return [User(id=1, is_self=True)]
        if name == "ReadHistoryRequest":
            return True
        if name == "GetChannelsRequest":
            have = [self.channels.get(c.channel_id) for c in request.id]
            return SimpleNamespace(chats=[c for c in have if c is not None], users=[])
        raise NotImplementedError(f"FakeClient has no answer for {name}. Set handlers[{name!r}].")

    def _history(self, r: Any) -> SimpleNamespace:
        """Telegram order: newest first, below `offset_id`, shifted by `add_offset`."""
        key = getattr(r.peer, "channel_id", r.peer)
        msgs = sorted(self.messages.get(key, []), key=lambda m: m.id, reverse=True)
        start = 0
        if r.offset_id:
            start = next((i for i, m in enumerate(msgs) if m.id < r.offset_id), len(msgs))
        start = max(start + r.add_offset, 0)
        page = msgs[start : start + r.limit]
        page = [m for m in page if m.id > r.min_id and (not r.max_id or m.id < r.max_id)]
        return SimpleNamespace(messages=page, chats=[], users=[])

    def _by_id(self, r: Any) -> SimpleNamespace:
        """`channels.GetMessagesRequest`: the asked ids in order, missing ones as `MessageEmpty`."""
        key = r.channel.channel_id
        have = {m.id: m for m in self.messages.get(key, [])}
        msgs = [have.get(i.id) or MessageEmpty(id=i.id, peer_id=PeerChannel(key)) for i in r.id]
        return SimpleNamespace(messages=msgs, chats=[], users=[])


class FakeClock:
    """`clock` and `sleep` for `Tg`: sleeping only moves the clock and is recorded."""

    def __init__(self) -> None:
        self.t = 0.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.t

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.t += seconds
