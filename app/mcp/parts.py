"""The plan of parts for a big backlog (`status`): pure, no DB.

Elements are groups: a channel in several groups belongs to the first by name, a channel
without groups to `no group`. A group above `part_chars` is split into chunks by channels
(channels by chars desc, then id, each into the first chunk it fits, else a new one), labelled
`<group> (i/n)`. K starts at `min(element count, ceil(total / part_chars))`: the elements by
chars desc, then label, go one by one into the part with the least chars (ties → the lower
number); K fits when every
part stays within `part_chars`, except a part holding a single channel above `part_chars`,
which takes no other element. A K above `max_parts` → «does not fit» with the K of every mode.

    plan full: 3 parts of ≤ 90k chars
      part 1/3 ≈ 88k · Экономика: #1, #3, #7
      part 2/3 ≈ 61k · Китай, Россия (1/2): #2, #5
      part 3/3 ≈ 35k · Россия (2/2), no group: #4, #9
    plan brief: does not fit 3 parts: full 5 parts · brief 3 parts · headlines 1 part
"""

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from math import ceil
from typing import Protocol

from app.mcp.formatters import SEP

NO_GROUP = "no group"


class Channel(Protocol):
    """What the plan reads of a channel (`status.Unread` fits)."""

    id: int
    groups: list[str]
    chars: dict[str, int]  # estimated `fetch_new` chars per mode; 0 = nothing to read


@dataclass
class Part:
    chars: int = 0
    labels: list[str] = field(default_factory=list)  # in layout order
    ids: list[int] = field(default_factory=list)  # ascending once laid out
    alone: bool = False  # one channel above `part_chars`


@dataclass(frozen=True)
class _Element:
    label: str
    chars: int
    ids: tuple[int, ...]
    alone: bool


def _chunks(members: list[tuple[int, int]], part_chars: int) -> list[list[tuple[int, int]]]:
    """(chars, id) of one group cut into chunks within `part_chars` (a bigger channel alone)."""
    chunks: list[list[tuple[int, int]]] = []
    for chars, cid in sorted(members, key=lambda m: (-m[0], m[1])):
        room = next((c for c in chunks if sum(x for x, _ in c) + chars <= part_chars), None)
        if room is None:
            chunks.append([(chars, cid)])
        else:
            room.append((chars, cid))
    return chunks


def _elements(channels: Sequence[Channel], mode: str, part_chars: int) -> list[_Element]:
    groups: dict[str, list[tuple[int, int]]] = defaultdict(list)
    for ch in channels:
        if ch.chars[mode] > 0:
            groups[min(ch.groups, default=NO_GROUP)].append((ch.chars[mode], ch.id))
    out = []
    for name, members in groups.items():
        chunks = _chunks(members, part_chars) if sum(c for c, _ in members) > part_chars else []
        if len(chunks) < 2:
            chars = sum(c for c, _ in members)
            out.append(_Element(name, chars, tuple(i for _, i in members), chars > part_chars))
            continue
        for i, chunk in enumerate(chunks, 1):
            chars = sum(c for c, _ in chunk)
            label = f"{name} ({i}/{len(chunks)})"
            out.append(_Element(label, chars, tuple(c for _, c in chunk), chars > part_chars))
    return sorted(out, key=lambda e: (-e.chars, e.label))


def _fill(elements: list[_Element], k: int, part_chars: int) -> list[Part] | None:
    """The elements laid into `k` parts, or None when they do not fit."""
    parts = [Part() for _ in range(k)]
    for e in elements:
        free = [p for p in parts if not p.alone and not (e.alone and p.labels)]
        if not free:
            return None
        part = min(free, key=lambda p: p.chars)  # min keeps the first (lower number) on ties
        part.chars += e.chars
        part.labels.append(e.label)
        part.ids.extend(e.ids)
        part.alone = e.alone
    if any(p.chars > part_chars for p in parts if not p.alone):
        return None
    for p in parts:
        p.ids.sort()
    return parts


def layout(channels: Sequence[Channel], mode: str, part_chars: int) -> list[Part]:
    """The parts of the smallest K that fits; empty when there is nothing to read in `mode`."""
    elements = _elements(channels, mode, part_chars)
    if not elements:
        return []
    k = min(len(elements), ceil(sum(e.chars for e in elements) / part_chars))
    while (parts := _fill(elements, k, part_chars)) is None:
        k += 1  # one element per part (k = len(elements)) always fits
    return parts


def _n_parts(n: int) -> str:
    return f"{n} part{'' if n == 1 else 's'}"


def _k(chars: int) -> str:
    return f"{ceil(chars / 1000)}k"


def plan_lines(
    channels: Sequence[Channel], mode: str, part_chars: int, max_parts: int
) -> list[str]:
    """The `status` plan lines of `mode`: none when everything fits one part or nothing is
    unread; «does not fit» lists the K of every mode in the order of the `chars` keys."""
    parts = layout(channels, mode, part_chars)
    if len(parts) <= 1:
        return []
    if len(parts) > max_parts:
        needed = SEP.join(
            f"{m} {_n_parts(len(layout(channels, m, part_chars)))}" for m in channels[0].chars
        )
        return [f"plan {mode}: does not fit {_n_parts(max_parts)}: {needed}"]
    lines = [f"plan {mode}: {_n_parts(len(parts))} of ≤ {_k(part_chars)} chars"]
    for i, p in enumerate(parts, 1):
        ids = ", ".join(f"#{cid}" for cid in p.ids)
        lines.append(f"  part {i}/{len(parts)} ≈ {_k(p.chars)}{SEP}{', '.join(p.labels)}: {ids}")
    return lines
