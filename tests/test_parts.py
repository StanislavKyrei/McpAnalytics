"""The plan of parts (`app/mcp/parts.py`): pure, no DB."""

import random
from dataclasses import dataclass, replace

from app.mcp.parts import layout, plan_lines

K = 1000
PART = 90 * K


@dataclass
class Ch:
    id: int
    groups: list[str]
    full: int
    brief: int = 1
    headlines: int = 1

    @property
    def chars(self) -> dict[str, int]:
        return {"full": self.full, "brief": self.brief, "headlines": self.headlines}


# Экономика 88k fits one part; Россия 95k is split in two chunks; #8 is in Китай and Россия
# and belongs to Китай (first by name); #6 has only hidden ads (0 chars) and is left out.
BACKLOG = [
    Ch(1, ["Экономика"], 30 * K),
    Ch(3, ["Экономика"], 30 * K),
    Ch(7, ["Экономика"], 28 * K),
    Ch(5, ["Россия"], 50 * K),
    Ch(4, ["Россия"], 45 * K),
    Ch(2, ["Китай"], 30 * K),
    Ch(8, ["Россия", "Китай"], 10 * K),
    Ch(9, [], 5 * K),
    Ch(6, ["Китай"], 0, 0, 0),
]
BACKLOG_PLAN = [
    "plan full: 3 parts of ≤ 90k chars",
    "  part 1/3 ≈ 88k · Экономика: #1, #3, #7",
    "  part 2/3 ≈ 55k · Россия (1/2), no group: #5, #9",
    "  part 3/3 ≈ 85k · Россия (2/2), Китай: #2, #4, #8",
]


def test_plan_by_groups():
    assert plan_lines(BACKLOG, "full", PART, 3) == BACKLOG_PLAN


def test_same_plan_for_any_input_order():
    rng = random.Random(7)
    for _ in range(20):
        shuffled = [replace(ch, groups=rng.sample(ch.groups, len(ch.groups))) for ch in BACKLOG]
        rng.shuffle(shuffled)
        assert plan_lines(shuffled, "full", PART, 3) == BACKLOG_PLAN


def test_big_group_split_by_channels():
    # Channels by chars desc, each into the first chunk it fits: 40 + 30 + 20, then 25.
    group = [Ch(11, ["R"], 25 * K), Ch(12, ["R"], 40 * K), Ch(13, ["R"], 20 * K)]
    group.append(Ch(14, ["R"], 30 * K))
    assert plan_lines(group, "full", PART, 3) == [
        "plan full: 2 parts of ≤ 90k chars",
        "  part 1/2 ≈ 90k · R (1/2): #12, #13, #14",
        "  part 2/2 ≈ 25k · R (2/2): #11",
    ]


def test_channel_bigger_than_a_part_stands_alone():
    big = [Ch(1, ["A"], 150 * K), Ch(4, ["A"], 10 * K), Ch(2, ["B"], 10 * K)]
    assert plan_lines(big, "full", PART, 3) == [
        "plan full: 2 parts of ≤ 90k chars",
        "  part 1/2 ≈ 150k · A (1/2): #1",
        "  part 2/2 ≈ 20k · A (2/2), B: #2, #4",
    ]
    # A lone big channel keeps its group name; two of them never share a part.
    parts = layout([Ch(1, ["A"], 120 * K), Ch(2, ["B"], 100 * K)], "full", PART)
    assert [(p.labels, p.ids, p.chars) for p in parts] == [
        (["A"], [1], 120 * K),
        (["B"], [2], 100 * K),
    ]


def test_one_part_or_nothing_gives_no_lines():
    small = [Ch(1, ["A"], 50 * K), Ch(2, [], 40 * K)]
    assert len(layout(small, "full", PART)) == 1
    assert plan_lines(small, "full", PART, 3) == []
    assert layout([], "full", PART) == []
    assert plan_lines([], "full", PART, 3) == []
    assert plan_lines([Ch(6, ["A"], 0, 0, 0)], "full", PART, 3) == []


# Five groups: full 80k each (5 parts), brief 30k each (2 parts), headlines 5k each (1 part).
FIVE = [Ch(i, [f"G{i}"], 80 * K, 30 * K, 5 * K) for i in range(1, 6)]


def test_does_not_fit_lists_every_mode():
    assert plan_lines(FIVE, "full", PART, 3) == [
        "plan full: does not fit 3 parts: full 5 parts · brief 2 parts · headlines 1 part"
    ]
    assert plan_lines(FIVE, "brief", PART, 1) == [
        "plan brief: does not fit 1 part: full 5 parts · brief 2 parts · headlines 1 part"
    ]
    assert plan_lines(FIVE, "brief", PART, 3) == [
        "plan brief: 2 parts of ≤ 90k chars",
        "  part 1/2 ≈ 90k · G1, G3, G5: #1, #3, #5",
        "  part 2/2 ≈ 60k · G2, G4: #2, #4",
    ]
    assert plan_lines(FIVE, "headlines", PART, 3) == []


def test_max_parts_turns_does_not_fit_into_a_plan():
    lines = plan_lines(FIVE, "full", PART, 5)
    assert lines[0] == "plan full: 5 parts of ≤ 90k chars"
    assert lines[1:] == [f"  part {i}/5 ≈ 80k · G{i}: #{i}" for i in range(1, 6)]
    assert plan_lines(FIVE, "full", PART, 4)[0].startswith("plan full: does not fit 4 parts")
