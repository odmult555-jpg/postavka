"""Все действия управления. Их вызывают и команды, и кнопки."""
import re
from datetime import datetime

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError

import db
import publisher
from config import MSK

ACTIONS = {}


def action(fn):
    ACTIONS[fn.__name__] = fn
    return fn


def split(args: str, count: int) -> list[str]:
    parts = args.split(maxsplit=count - 1)
    if len(parts) < count:
        raise ValueError("Не хватает параметров. Справка: /help")
    return parts


def row(table: str, value: str):
    found = db.one(f"SELECT * FROM {table} WHERE id=?", int(value)) if value.isdigit() else None
    if not found:
        names = {"grids": "Сетка", "sources": "Чат", "slots": "Слот"}
        raise ValueError(f"{names[table]} {value} не найден(а).")
    return found


def hm(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def parse_window(text: str) -> tuple[int, int, int]:
    """'10:00-11:00 2' -> (600, 660, 2)"""
    m = re.fullmatch(r"\s*(\d{1,2}):(\d\d)\s*[-–—]\s*(\d{1,2}):(\d\d)(?:\s+(\d+))?\s*", text)
    if not m:
        raise ValueError("Формат: 10:00-11:00 [раз в N дней]")
    h1, m1, h2, m2 = map(int, m.groups()[:4])
    every = int(m.group(5) or 1)
    start, end = h1 * 60 + m1, h2 * 60 + m2
    if h1 > 23 or h2 > 23 or m1 > 59 or m2 > 59 or start > end or every < 1:
        raise ValueError("Неверное время. Диапазон не должен переходить через полночь, N ≥ 1.")
    return start, end, every


async def check_channel(bot: Bot, ref: str):
    try:
        chat = await bot.get_chat(int(ref) if ref.lstrip("-").isdigit() else ref)
        me = await bot.get_chat_member(chat.id, bot.id)
    except TelegramAPIError as e:
        raise ValueError(f"Канал недоступен: {e}. Добавьте бота админом канала.")
    if chat.type != "channel" or me.status != "administrator":
        raise ValueError("Нужен канал, где бот — администратор.")
    if not (me.can_post_messages and me.can_delete_messages):
        raise ValueError("Дайте боту права на публикацию и удаление сообщений.")
    return chat


def add_source(grid_id: int, chat_id: int, thread_id: int, name: str = "") -> str:
    used = db.one("SELECT * FROM sources WHERE chat_id=? AND thread_id=?", chat_id, thread_id)
    if used:
        raise ValueError(f"Эта тема уже подключена (чат id {used['id']}).")
    number = db.one("SELECT COUNT(*) c FROM sources WHERE grid_id=?", grid_id)["c"] + 1
    name = name.strip() or f"чат {number}"
    sid = db.run("INSERT INTO sources(grid_id, chat_id, thread_id, name) VALUES(?,?,?,?)",
                 grid_id, chat_id, thread_id, name).lastrowid
    return f"✅ Подключён «{name}» (id {sid}). Новые посты из темы попадут в очередь."


@action
async def newgrid(bot, args):
    channel, name = split(args, 2)
    chat = await check_channel(bot, channel)
    gid = db.run("INSERT INTO grids(name, channel_id, channel_title) VALUES(?,?,?)",
                 name, chat.id, chat.title).lastrowid
    return f"✅ Сетка «{name}» создана, id {gid}."


@action
async def grids(bot, args):
    return "\n".join(f"{g['id']}. {'🟢' if g['enabled'] else '⚪️'} {g['name']} → {g['channel_title']}"
                     for g in db.all_("SELECT * FROM grids")) or "Сеток пока нет."


@action
async def renamegrid(bot, args):
    gid, name = split(args, 2)
    row("grids", gid)
    db.run("UPDATE grids SET name=? WHERE id=?", name, int(gid))
    return "✅ Переименовано."


@action
async def setchannel(bot, args):
    gid, channel = split(args, 2)
    row("grids", gid)
    chat = await check_channel(bot, channel)
    db.run("UPDATE grids SET channel_id=?, channel_title=? WHERE id=?", chat.id, chat.title, int(gid))
    return f"✅ Канал: {chat.title}"


@action
async def delgrid(bot, args):
    db.run("DELETE FROM grids WHERE id=?", row("grids", args.strip())["id"])
    return "🗑 Сетка удалена."


@action
async def on(bot, args):
    db.run("UPDATE grids SET enabled=1 WHERE id=?", row("grids", args.strip())["id"])
    return "🟢 Сетка включена."


@action
async def off(bot, args):
    db.run("UPDATE grids SET enabled=0 WHERE id=?", row("grids", args.strip())["id"])
    return "⚪️ Сетка выключена."


@action
async def link(bot, args):
    gid, rest = split(args, 2)
    row("grids", gid)
    if rest.strip().lower() == "off":
        db.run("UPDATE grids SET link_url=NULL, link_text=NULL WHERE id=?", int(gid))
        return "Ссылка отключена."
    url, text = split(rest, 2)
    if not url.startswith(("http://", "https://", "tg://")):
        raise ValueError("Ссылка должна начинаться с https://")
    db.run("UPDATE grids SET link_url=?, link_text=? WHERE id=?", url, text, int(gid))
    return "✅ Ссылка будет добавляться к постам этой сетки."


@action
async def addsource(bot, args):
    parts = split(args, 2)
    gid, rest = row("grids", parts[0])["id"], parts[1].split(maxsplit=1)
    m = re.search(r"t\.me/(c/)?([\w]+)(?:/(\d+))?", rest[0])
    if not m:
        raise ValueError("Пришлите ссылку на тему: https://t.me/c/1234567890/12 [название]")
    private, ref, thread = m.groups()
    try:
        chat = await bot.get_chat(int(f"-100{ref}") if private else f"@{ref}")
    except TelegramAPIError as e:
        raise ValueError(f"Бот не видит группу: {e}. Сначала добавьте его туда админом.")
    thread = int(thread or 0)
    if thread == 1:  # тема General
        thread = 0
    return add_source(gid, chat.id, thread, rest[1] if len(rest) > 1 else "")


@action
async def renamesource(bot, args):
    sid, name = split(args, 2)
    row("sources", sid)
    db.run("UPDATE sources SET name=? WHERE id=?", name, int(sid))
    return "✅ Переименовано."


@action
async def delsource(bot, args):
    db.run("DELETE FROM sources WHERE id=?", row("sources", args.strip())["id"])
    return "🗑 Чат отключён вместе с его слотами и очередью."


@action
async def sourcelink(bot, args):
    sid, mode = split(args, 2)
    row("sources", sid)
    if mode not in ("on", "off"):
        raise ValueError("Укажите on или off.")
    db.run("UPDATE sources SET link_on=? WHERE id=?", int(mode == "on"), int(sid))
    return f"Ссылка для этого чата: {mode}."


@action
async def resetsource(bot, args):
    db.run("UPDATE sources SET cursor=0 WHERE id=?", row("sources", args.strip())["id"])
    return "⏮ Очередь начнётся с самого старого поста."


@action
async def addslot(bot, args):
    gid, sid, window = split(args, 3)
    row("grids", gid)
    if row("sources", sid)["grid_id"] != int(gid):
        raise ValueError("Этот чат принадлежит другой сетке.")
    start, end, every = parse_window(window)
    db.run("INSERT INTO slots(grid_id, source_id, start, finish, every) VALUES(?,?,?,?,?)",
           int(gid), int(sid), start, end, every)
    return f"✅ Слот {hm(start)}-{hm(end)}, раз в {every} дн."


@action
async def editslot(bot, args):
    tid, window = split(args, 2)
    row("slots", tid)
    start, end, every = parse_window(window)
    db.run("UPDATE slots SET start=?, finish=?, every=?, plan_date=NULL WHERE id=?",
           start, end, every, int(tid))
    return "✅ Слот изменён."


@action
async def delslot(bot, args):
    db.run("DELETE FROM slots WHERE id=?", row("slots", args.strip())["id"])
    return "🗑 Слот удалён."


@action
async def postnow(bot, args):
    return await publisher.publish_next(bot, row("slots", args.strip())["source_id"])


@action
async def schedule(bot, args):
    today = datetime.now(MSK).date().isoformat()
    lines = []
    for s in db.all_("""SELECT s.*, g.name grid, g.enabled, c.name source FROM slots s
                        JOIN grids g ON g.id=s.grid_id JOIN sources c ON c.id=s.source_id
                        ORDER BY s.start"""):
        if not s["enabled"]:
            state = "сетка выключена"
        elif s["last_date"] == today:
            state = "сегодня отработал"
        elif s["plan_date"] == today:
            planned = datetime.fromtimestamp(s["plan_ts"], MSK)
            state = f"в {planned:%H:%M}" if planned > datetime.now(MSK) else "сегодня пропущен"
        else:
            state = "сегодня не запланирован"
        lines.append(f"#{s['id']} {hm(s['start'])}-{hm(s['finish'])} {s['grid']} / {s['source']}: {state}")
    head = "⏸ ОБЩАЯ ПАУЗА\n" if db.paused() else ""
    return head + ("\n".join(lines) or "Слотов нет.")


@action
async def pause(bot, args):
    db.run("INSERT OR REPLACE INTO settings VALUES('paused', '1')")
    return "⏸ Все публикации на паузе."


@action
async def resume(bot, args):
    db.run("INSERT OR REPLACE INTO settings VALUES('paused', '0')")
    return "▶️ Публикации возобновлены."


@action
async def admins(bot, args):
    return "\n".join(
        f"{a['user_id'] or ''} {'@' + a['username'] if a['username'] else ''}"
        f"{' — владелец' if a['owner'] else ''}" for a in db.all_("SELECT * FROM admins"))


@action
async def addadmin(bot, args):
    ref = args.strip()
    if ref.isdigit():
        db.run("INSERT OR IGNORE INTO admins(user_id) VALUES(?)", int(ref))
    elif re.fullmatch(r"@?[A-Za-z]\w{3,31}", ref):
        db.run("INSERT OR IGNORE INTO admins(username) VALUES(?)", ref.lstrip("@").lower())
    else:
        raise ValueError("Пришлите числовой id или @username.")
    return "✅ Админ добавлен. Пусть напишет боту /start."


@action
async def deladmin(bot, args):
    ref = args.strip().lstrip("@").lower()
    n = db.run("DELETE FROM admins WHERE owner=0 AND (CAST(user_id AS TEXT)=? OR username=?)",
               ref, ref).rowcount
    return "🗑 Удалён." if n else "Не найден (владельца удалить нельзя)."
