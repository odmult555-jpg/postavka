"""Публикация, удаление повторов и расписание."""
import asyncio
import html
import json
import logging
import random
from datetime import date, datetime, time, timedelta

from aiogram import Bot
from aiogram.exceptions import (TelegramAPIError, TelegramBadRequest, TelegramRetryAfter)
from aiogram.types import (InlineKeyboardButton, InlineKeyboardMarkup,
                           InputPaidMediaPhoto, InputPaidMediaVideo)

import db
from config import MSK
from posts import MAX_STARS

log = logging.getLogger("publisher")
lock = asyncio.Lock()
RIGHTS_ERRORS = ("chat not found", "not enough rights", "need administrator",
                 "chat_admin_required", "have no rights")


async def notify(bot: Bot, text: str) -> None:
    log.warning(text)
    for a in db.all_("SELECT user_id FROM admins WHERE notify=1 AND user_id IS NOT NULL"):
        try:
            await bot.send_message(a["user_id"], "⚠️ " + text)
        except TelegramAPIError:
            pass


def build(post, source, grid) -> tuple[str, InlineKeyboardMarkup | None]:
    caption = post["html"]
    if grid["link_url"] and source["link_on"]:
        link = f'<a href="{html.escape(grid["link_url"])}">{html.escape(grid["link_text"])}</a>'
        caption = f"{caption}\n\n{link}" if caption else link
    rows = json.loads(post["buttons"])
    markup = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(**b) for b in row] for row in rows]) if rows else None
    return caption, markup


async def send(bot: Bot, chat_id: int, post, caption: str, markup, paid: bool = True):
    kind, common = post["type"], {"reply_markup": markup}
    if kind == "text":
        return await bot.send_message(chat_id, caption, parse_mode="HTML", **common)
    if paid and post["stars"]:
        if kind not in ("photo", "video"):
            raise ValueError(f"за звёзды можно выложить только фото или видео, а это {kind}")
        if post["stars"] > MAX_STARS:
            raise ValueError(f"максимальная цена — {MAX_STARS} звёзд")
        cls = InputPaidMediaPhoto if kind == "photo" else InputPaidMediaVideo
        return await bot.send_paid_media(
            chat_id, star_count=post["stars"], media=[cls(media=post["file_id"])],
            caption=caption or None, parse_mode="HTML", **common)
    method = getattr(bot, f"send_{kind}")
    if kind == "video_note":  # у кружков не бывает подписи
        return await method(chat_id, post["file_id"], **common)
    return await method(chat_id, post["file_id"], caption=caption or None,
                        parse_mode="HTML", **common)


def queue(source, limit: int) -> list:
    """Следующие посты источника: от старых к новым, по кругу."""
    rows = db.all_("SELECT * FROM posts WHERE source_id=? ORDER BY message_id", source["id"])
    rows = ([r for r in rows if r["message_id"] > source["cursor"]]
            + [r for r in rows if r["message_id"] <= source["cursor"]])
    return rows[:limit]


async def delete_old(bot: Bot, channel_id: int, uid: str, new_id: int) -> None:
    for old in db.all_("SELECT * FROM published WHERE channel_id=? AND uid=? AND message_id!=?",
                       channel_id, uid, new_id):
        try:
            await bot.delete_message(channel_id, old["message_id"])
        except TelegramBadRequest as e:
            if "not found" not in e.message.lower():
                await notify(bot, f"Не удалось удалить старый пост {old['message_id']}: {e.message}")
                continue
        except TelegramAPIError as e:
            await notify(bot, f"Не удалось удалить старый пост: {e}")
            continue
        db.run("DELETE FROM published WHERE id=?", old["id"])


async def publish_next(bot: Bot, source_id: int) -> str:
    async with lock:
        source = db.one("SELECT * FROM sources WHERE id=?", source_id)
        grid = db.one("SELECT * FROM grids WHERE id=?", source["grid_id"])
        where = f"Сетка «{grid['name']}», «{source['name']}»"
        candidates = queue(source, 5)
        if not candidates:
            await notify(bot, f"{where}: в очереди нет постов.")
            return "Очередь пуста."
        for post in candidates:
            caption, markup = build(post, source, grid)
            try:
                try:
                    msg = await send(bot, grid["channel_id"], post, caption, markup)
                except TelegramRetryAfter as e:
                    await asyncio.sleep(e.retry_after + 1)
                    msg = await send(bot, grid["channel_id"], post, caption, markup)
            except (TelegramBadRequest, ValueError) as e:
                text = str(e)
                await notify(bot, f"{where}: пост {post['message_id']} не вышел: {text}")
                if any(x in text.lower() for x in RIGHTS_ERRORS):
                    return "Ошибка: проверьте права бота в канале."
                db.run("UPDATE sources SET cursor=? WHERE id=?", post["message_id"], source_id)
                continue
            except TelegramAPIError as e:
                await notify(bot, f"{where}: ошибка Telegram: {e}")
                return "Ошибка Telegram, пост не выложен (проверьте канал)."
            db.run("UPDATE sources SET cursor=? WHERE id=?", post["message_id"], source_id)
            db.run("INSERT INTO published(channel_id, uid, message_id) VALUES(?,?,?)",
                   grid["channel_id"], post["uid"], msg.message_id)
            await delete_old(bot, grid["channel_id"], post["uid"], msg.message_id)
            return "✅ Пост выложен."
        return "Не удалось выложить пост, подробности в уведомлениях."


def at(day: date, minutes: int) -> float:
    return datetime.combine(day, time(minutes // 60, minutes % 60), MSK).timestamp()


async def tick(bot: Bot, now: datetime | None = None) -> None:
    if db.paused():
        return
    now = now or datetime.now(MSK)
    today = now.date()
    slots = db.all_("SELECT s.* FROM slots s JOIN grids g ON g.id=s.grid_id WHERE g.enabled=1")
    for slot in slots:
        if slot["last_date"] and today - date.fromisoformat(slot["last_date"]) < timedelta(days=slot["every"]):
            continue
        end = at(today, slot["finish"]) + 59
        plan = slot["plan_ts"]
        if slot["plan_date"] != today.isoformat():
            earliest = max(now.timestamp(), at(today, slot["start"]))
            if earliest > end:
                continue
            plan = random.uniform(earliest, end)
            db.run("UPDATE slots SET plan_date=?, plan_ts=? WHERE id=?",
                   today.isoformat(), plan, slot["id"])
        # если бот лежал всё окно, пост не «догоняется» (запас 5 минут)
        if plan <= now.timestamp() <= end + 300:
            # отметка до отправки: после сбоя не будет дубля
            db.run("UPDATE slots SET last_date=? WHERE id=?", today.isoformat(), slot["id"])
            await publish_next(bot, slot["source_id"])


async def scheduler(bot: Bot) -> None:
    while True:
        try:
            await tick(bot)
        except Exception as e:  # цикл не должен умирать
            log.exception("tick")
            await notify(bot, f"Ошибка планировщика: {e}")
        await asyncio.sleep(15)
