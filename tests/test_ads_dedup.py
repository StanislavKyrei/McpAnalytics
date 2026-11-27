"""Ads (`app/collector/ads.py`) and duplicates (`app/collector/dedup.py`) via `upsert_posts`."""

from datetime import UTC, datetime, timedelta

import pytest

from app.collector.ads import is_ad
from app.collector.dedup import MIN_CHARS
from app.collector.normalize import Post
from app.collector.store import upsert_posts
from app.common.state import set_state

pytestmark = pytest.mark.anyio

T0 = datetime(2026, 11, 24, 10, 0, tzinfo=UTC)

NEWS = (
    "Центральный банк повысил ключевую ставку на два процентных пункта, до двадцати одного "
    "процента годовых. Регулятор объяснил решение ускорением инфляции и ростом кредитования; "
    "следующее заседание пройдёт в декабре, аналитики ждут паузы и сохранения жёсткой политики."
)
REPRINT = "⚡️ " + NEWS + "\n\n👉 Подписывайтесь: https://t.me/some_news_chan #новости #ставка"
OTHER = (
    "Футбольный клуб объявил о подписании нового нападающего из бразильской лиги. Контракт "
    "рассчитан на четыре сезона, сумма трансфера не раскрывается; игрок присоединится к команде "
    "на сборах в январе и может дебютировать уже в первом весеннем туре чемпионата страны."
)


@pytest.mark.parametrize(
    "text",
    [
        "Скидки на курсы\n\nerid: 2VtzqwXYZ",
        "Реклама. ООО «Ромашка», ИНН 7700000000, Erid 2Vtzqv",
        "Лучшие кроссовки сезона #реклама",
        "Материал опубликован на правах рекламы",
        "Партнёрский пост\nНовый банковский вклад",
        "Партнерский  пост: вклад",
        "Новый вклад под 20%\n\nРеклама\n",
        "Новый вклад\n— Реклама —",
    ],
)
def test_ad_markers(text):
    assert is_ad(text)


@pytest.mark.parametrize(
    "text",
    [
        "Рынок рекламы упал на 15% за квартал",
        "Реклама в метро подорожала вдвое",
        "Запрет рекламы у иноагентов вступил в силу",
        "Sheridan and Meridian banks merged",
        "",
    ],
)
def test_not_ads(text):
    assert not is_ad(text)


async def one(db, query: str, params: tuple = ()):
    cur = await db.execute(query, params)
    return await cur.fetchone()


async def channel(db, username: str, tg_id: int) -> int:
    return (
        await one(
            db,
            "INSERT INTO channels (username, tg_id) VALUES (%s, %s) RETURNING id",
            (username, tg_id),
        )
    )[0]


def post(msg_id: int, text: str, at: datetime = T0, **kw) -> Post:
    fields = {
        "msg_id": msg_id,
        "date": at,
        "text": text,
        "media_kind": None,
        "views": 10,
        "forwards": 1,
        "fwd_from_chat_id": None,
        "fwd_from_msg_id": None,
        "grouped_id": None,
    }
    return Post(**(fields | kw))


async def pid(db, ch: int, msg_id: int) -> int:
    return (
        await one(db, "SELECT id FROM posts WHERE channel_id = %s AND msg_id = %s", (ch, msg_id))
    )[0]


async def dup_of(db, ch: int, msg_id: int) -> int | None:
    return (
        await one(
            db, "SELECT dup_of FROM posts WHERE channel_id = %s AND msg_id = %s", (ch, msg_id)
        )
    )[0]


async def test_upsert_marks_ads_on_insert(db):
    a = await channel(db, "chan_a", 1001)
    await upsert_posts(db, a, [post(1, "Рынок рекламы упал"), post(2, "Вклад\n#реклама")])
    cur = await db.execute("SELECT msg_id, is_ad FROM posts ORDER BY msg_id")
    assert await cur.fetchall() == [(1, False), (2, True)]


async def test_forward_gets_dup_of_both_orders(db):
    a = await channel(db, "chan_a", 1001)
    b = await channel(db, "chan_b", 1002)
    c = await channel(db, "chan_c", 1003)
    fwd = {"fwd_from_chat_id": 1001, "fwd_from_msg_id": 5}
    await upsert_posts(db, a, [post(5, "Коротко: ставка 21%")])
    await upsert_posts(db, b, [post(7, "Коротко: ставка 21%", T0 + timedelta(hours=1), **fwd)])
    assert await dup_of(db, b, 7) == await pid(db, a, 5)

    # The forward is collected before its source (channels are polled by id).
    await upsert_posts(
        db, b, [post(8, "Итоги дня", T0 + timedelta(hours=2), **fwd | {"fwd_from_msg_id": 6})]
    )
    await upsert_posts(
        db, c, [post(3, "Итоги дня", T0 + timedelta(hours=3), **fwd | {"fwd_from_msg_id": 6})]
    )
    assert await dup_of(db, b, 8) is None
    await upsert_posts(db, a, [post(6, "Итоги дня", T0 + timedelta(hours=1))])
    orig = await pid(db, a, 6)
    assert (await dup_of(db, b, 8), await dup_of(db, c, 3), await dup_of(db, a, 6)) == (
        orig,
        orig,
        None,
    )


async def test_forward_from_unknown_channel_or_post_is_not_dup(db):
    b = await channel(db, "chan_b", 1002)
    await upsert_posts(db, b, [post(1, "x", fwd_from_chat_id=999, fwd_from_msg_id=5)])
    await upsert_posts(db, b, [post(2, "y", fwd_from_chat_id=1002, fwd_from_msg_id=77)])
    assert await one(db, "SELECT count(*) FROM posts WHERE dup_of IS NOT NULL") == (0,)


async def test_reprint_gets_dup_of_earliest(db):
    a = await channel(db, "chan_a", 1001)
    b = await channel(db, "chan_b", 1002)
    c = await channel(db, "chan_c", 1003)
    # Collected out of date order: the later reprint first, then the original, then a forward
    # of the reprint; everything points at the earliest post, no chains.
    await upsert_posts(db, b, [post(1, REPRINT, T0 + timedelta(hours=2))])
    await upsert_posts(db, a, [post(1, NEWS, T0)])
    fwd = {"fwd_from_chat_id": 1002, "fwd_from_msg_id": 1}
    await upsert_posts(db, c, [post(1, REPRINT, T0 + timedelta(hours=3), **fwd)])
    orig = await pid(db, a, 1)
    assert [await dup_of(db, ch, 1) for ch in (a, b, c)] == [None, orig, orig]


async def test_no_reprint_for_short_text_same_channel_other_text_or_window(db):
    a = await channel(db, "chan_a", 1001)
    b = await channel(db, "chan_b", 1002)
    short = NEWS[: MIN_CHARS - 10]
    padded = short + " https://t.me/some_news_chan/" + "x" * 40 + " #новости"
    assert len(padded) >= MIN_CHARS
    await upsert_posts(db, a, [post(1, short), post(2, NEWS)])
    await upsert_posts(db, a, [post(4, NEWS, T0 + timedelta(hours=1))])  # same channel
    await upsert_posts(
        db,
        b,
        [
            post(1, padded, T0 + timedelta(hours=1)),
            post(2, OTHER, T0 + timedelta(hours=1)),
            post(3, NEWS, T0 + timedelta(days=8)),  # outside dup_window_days
        ],
    )
    assert await one(db, "SELECT count(*) FROM posts WHERE dup_of IS NOT NULL") == (0,)


async def test_reprint_threshold_from_state(db):
    a = await channel(db, "chan_a", 1001)
    b = await channel(db, "chan_b", 1002)
    await set_state(db, "dup_window_days", 10)
    await upsert_posts(db, a, [post(1, NEWS)])
    await upsert_posts(db, b, [post(1, NEWS, T0 + timedelta(days=8))])
    assert await dup_of(db, b, 1) == await pid(db, a, 1)
    # dup_similarity 1.0: only an identical normalized text is a reprint.
    c = await channel(db, "chan_c", 1003)
    await set_state(db, "dup_similarity", 1.0)
    await upsert_posts(db, c, [post(1, REPRINT, T0 + timedelta(hours=1)), post(2, NEWS + " ⚡️")])
    assert (await dup_of(db, c, 1), await dup_of(db, c, 2)) == (None, await pid(db, a, 1))
