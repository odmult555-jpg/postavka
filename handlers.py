"""Приём постов из тем, команды и кнопки."""
import logging

from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.types import (CallbackQuery, InlineKeyboardButton as Button,
                           InlineKeyboardMarkup, Message)

import actions
import db
import posts
import publisher

router = Router()
log = logging.getLogger("handlers")
GROUP = F.chat.type.in_({"group", "supergroup"})
PRIVATE = F.chat.type == "private"

HELP = """/menu — меню с кнопками
/cancel — отменить ввод

СЕТКИ
/grids
/newgrid @канал Название
/renamegrid ID Название
/setchannel ID @канал
/on ID · /off ID · /delgrid ID
/link ID https://... Текст ссылки
/link ID off

ЧАТЫ (темы-источники)
/addsource СЕТКА ссылка_на_тему [название]
/bind СЕТКА [название] — написать прямо в теме
/renamesource ЧАТ Название
/sourcelink ЧАТ on|off
/queue ЧАТ — очередь и предпросмотр
/resetsource ЧАТ · /delsource ЧАТ
/del — ответом на пост в теме: убрать из очереди

РАСПИСАНИЕ (МСК)
/addslot СЕТКА ЧАТ 10:00-11:00 [N дней]
/editslot СЛОТ 14:00-15:00 [N дней]
/delslot СЛОТ · /postnow СЛОТ
/schedule · /pause · /resume

АДМИНЫ
/admins · /addadmin id|@username · /deladmin id|@username
/notify on|off — уведомления об ошибках"""


def find_admin(user):
    admin = db.one("SELECT * FROM admins WHERE user_id=?", user.id)
    username = (user.username or "").lower()
    if admin:
        if username and admin["username"] != username:
            db.run("UPDATE OR IGNORE admins SET username=? WHERE id=?", username, admin["id"])
        return admin
    if not db.one("SELECT 1 FROM admins"):
        db.run("INSERT INTO admins(user_id, username, owner) VALUES(?,?,1)", user.id, username or None)
    elif username:
        db.run("UPDATE admins SET user_id=? WHERE username=? AND user_id IS NULL", user.id, username)
    return db.one("SELECT * FROM admins WHERE user_id=?", user.id)


def kb(*rows) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [Button(text=t, callback_data=d) for t, d in r] for r in rows if r])


# ---------- группа: команды и приём постов ----------
def thread_of(m: Message) -> int:
    return m.message_thread_id if m.is_topic_message else 0


def is_group_admin(m: Message) -> bool:
    if m.sender_chat and m.sender_chat.id == m.chat.id:  # анонимный админ группы
        return True
    return bool(m.from_user and find_admin_existing(m.from_user.id))


def find_admin_existing(user_id: int):
    return db.one("SELECT 1 FROM admins WHERE user_id=?", user_id)


@router.message(GROUP, Command("bind"))
async def bind(m: Message, command: CommandObject):
    if not is_group_admin(m):
        return
    try:
        parts = (command.args or "").split(maxsplit=1)
        if not parts:
            raise ValueError("Формат: /bind ID_СЕТКИ [название]")
        grid = actions.row("grids", parts[0])
        text = actions.add_source(grid["id"], m.chat.id, thread_of(m),
                                  parts[1] if len(parts) > 1 else "")
    except ValueError as e:
        text = str(e)
    await m.reply(text)


@router.message(GROUP, Command("del"))
async def delete_from_queue(m: Message):
    if not is_group_admin(m) or not m.reply_to_message:
        return
    n = db.run("""DELETE FROM posts WHERE message_id=? AND source_id IN
                  (SELECT id FROM sources WHERE chat_id=?)""",
               m.reply_to_message.message_id, m.chat.id).rowcount
    await m.reply("Убрано из очереди." if n else "Этого поста нет в очереди.")


@router.message(GROUP)
@router.edited_message(GROUP)
async def ingest(m: Message, bot: Bot):
    source = db.one("SELECT * FROM sources WHERE chat_id=? AND thread_id=?", m.chat.id, thread_of(m))
    if not source or (m.text or "").startswith("/"):
        return
    if m.media_group_id:
        await publisher.notify(bot, f"«{source['name']}»: альбомы не поддерживаются "
                                    f"(сообщение {m.message_id} пропущено).")
        return
    data = posts.parse(m)
    if not data:
        return
    db.run("""INSERT OR REPLACE INTO posts(source_id, message_id, type, file_id, uid, html,
              stars, buttons) VALUES(?,?,?,?,?,?,?,?)""",
           source["id"], m.message_id, data["type"], data["file_id"], data["uid"],
           data["html"], data["stars"], data["buttons"])
    if data["stars"] and (data["type"] not in ("photo", "video") or data["stars"] > posts.MAX_STARS):
        await publisher.notify(bot, f"«{source['name']}», сообщение {m.message_id}: такой платный пост "
                                    f"выложить нельзя (только фото/видео, до {posts.MAX_STARS}⭐).")


# ---------- экраны меню ----------
def main_menu():
    rows = [[(f"{'🟢' if g['enabled'] else '⚪️'} {g['name']}", f"g:{g['id']}")]
            for g in db.all_("SELECT * FROM grids")]
    rows += [[("➕ Новая сетка", "a:newgrid")],
             [("📅 Расписание", "r:schedule"),
              ("▶️ Снять паузу", "r:resume") if db.paused() else ("⏸ Пауза всего", "r:pause")],
             [("👥 Админы", "admins"), ("🔔 Уведомления", "notify")]]
    return "Главное меню", kb(*rows)


def grid_menu(gid: int):
    g = actions.row("grids", str(gid))
    rows = [[("⚪️ Выключить", f"r:off {gid}") if g["enabled"] else ("🟢 Включить", f"r:on {gid}")]]
    for s in db.all_("SELECT * FROM sources WHERE grid_id=?", gid):
        rows.append([(f"💬 {s['name']}", f"s:{s['id']}")])
    for t in db.all_("""SELECT s.*, c.name source FROM slots s JOIN sources c ON c.id=s.source_id
                        WHERE s.grid_id=? ORDER BY start""", gid):
        rows.append([(f"🕒 {actions.hm(t['start'])}-{actions.hm(t['finish'])} "
                      f"{t['source']} /{t['every']}д", f"t:{t['id']}")])
    rows += [[("➕ Чат", f"a:addsource {gid}"), ("➕ Слот", f"pick:{gid}")],
             [("🔗 Ссылка", f"a:link {gid}"), ("✏️ Имя", f"a:renamegrid {gid}")],
             [("📢 Канал", f"a:setchannel {gid}"), ("🗑 Удалить", f"c:delgrid {gid}")],
             [("⬅️ Назад", "m")]]
    link = f"{g['link_text']} → {g['link_url']}" if g["link_url"] else "нет"
    return f"Сетка «{g['name']}» (id {gid})\nКанал: {g['channel_title']}\nСсылка: {link}", kb(*rows)


def source_menu(sid: int):
    s = actions.row("sources", str(sid))
    count = db.one("SELECT COUNT(*) c FROM posts WHERE source_id=?", sid)["c"]
    return f"«{s['name']}» (id {sid})\nПостов в очереди: {count}", kb(
        [("👀 Очередь и предпросмотр", f"q:{sid}")],
        [("✏️ Имя", f"a:renamesource {sid}"),
         ("🔗 Ссылка: вкл", f"r:sourcelink {sid} off") if s["link_on"]
         else ("🔗 Ссылка: выкл", f"r:sourcelink {sid} on")],
        [("⏮ Сначала", f"r:resetsource {sid}"), ("🗑 Отключить", f"c:delsource {sid}")],
        [("⬅️ Назад", f"g:{s['grid_id']}")])


def slot_menu(tid: int):
    t = actions.row("slots", str(tid))
    s = actions.row("sources", str(t["source_id"]))
    return (f"Слот #{tid}: {actions.hm(t['start'])}-{actions.hm(t['finish'])}, "
            f"раз в {t['every']} дн.\nЧат: {s['name']}"), kb(
        [("🚀 Выложить сейчас", f"c:postnow {tid}")],
        [("✏️ Изменить", f"a:editslot {tid}"), ("🗑 Удалить", f"c:delslot {tid}")],
        [("⬅️ Назад", f"g:{t['grid_id']}")])


def admin_menu():
    rows = [[(f"❌ {a['username'] or a['user_id']}", f"c:deladmin {a['user_id'] or a['username']}")]
            for a in db.all_("SELECT * FROM admins WHERE owner=0")]
    return "Админы (нажмите, чтобы удалить)", kb(*rows, [("➕ Добавить", "a:addadmin")], [("⬅️ Назад", "m")])


PROMPTS = {
    "newgrid": "Пришлите: @канал Название",
    "addsource": "Пришлите: ссылку_на_тему [название]",
    "link": "Пришлите: https://ссылка Текст (или off)",
    "renamegrid": "Новое название:", "renamesource": "Новое название:",
    "setchannel": "Пришлите @канал или id канала:",
    "addslot": "Пришлите: 10:00-11:00 [раз в N дней]",
    "editslot": "Пришлите: 10:00-11:00 [раз в N дней]",
    "addadmin": "Пришлите id или @username:",
}


async def execute(bot: Bot, name: str, args: str) -> str:
    try:
        return await actions.ACTIONS[name](bot, args)
    except ValueError as e:
        return str(e)


async def show_queue(bot: Bot, chat_id: int, sid: str):
    try:
        source = actions.row("sources", sid)
    except ValueError as e:
        await bot.send_message(chat_id, str(e))
        return
    items = publisher.queue(source, 10)
    if not items:
        await bot.send_message(chat_id, "Очередь пуста.")
        return
    lines = [f"{i}. #{p['message_id']} {p['type']} {p['stars']}⭐" for i, p in enumerate(items, 1)]
    await bot.send_message(chat_id, "Ближайшие посты:\n" + "\n".join(lines)
                           + f"\n\nНиже следующий пост (цена: {items[0]['stars']}⭐):")
    grid = db.one("SELECT * FROM grids WHERE id=?", source["grid_id"])
    caption, markup = publisher.build(items[0], source, grid)
    try:
        await publisher.send(bot, chat_id, items[0], caption, markup, paid=False)
    except Exception as e:
        await bot.send_message(chat_id, f"Предпросмотр не получился: {e}")


def set_notify(user_id: int, value: str | None) -> str:
    if value not in ("on", "off"):
        current = db.one("SELECT notify FROM admins WHERE user_id=?", user_id)["notify"]
        value = "off" if current else "on"
    db.run("UPDATE admins SET notify=? WHERE user_id=?", int(value == "on"), user_id)
    return f"🔔 Уведомления об ошибках: {'включены' if value == 'on' else 'выключены'}."


# ---------- личка ----------
@router.message(PRIVATE, F.text)
async def private(m: Message, bot: Bot, state: FSMContext):
    if not find_admin(m.from_user):
        await m.answer(f"Нет доступа. Ваш id: {m.from_user.id}")
        return
    text = m.text.strip()
    if text.startswith("/"):
        await state.clear()
        head, _, args = text.partition(" ")
        name = head[1:].split("@")[0].lower()
        if name in ("start", "menu", "cancel"):
            title, markup = main_menu()
            await m.answer(title, reply_markup=markup)
        elif name == "help":
            await m.answer(HELP)
        elif name == "queue":
            await show_queue(bot, m.chat.id, args.strip())
        elif name == "notify":
            await m.answer(set_notify(m.from_user.id, args.strip().lower()))
        elif name in actions.ACTIONS:
            await m.answer(await execute(bot, name, args.strip()))
        else:
            await m.answer("Неизвестная команда. /help")
        return
    data = await state.get_data()
    if not data:
        await m.answer("Откройте /menu или /help")
        return
    await state.clear()
    result = await execute(bot, data["name"], f"{data['args']} {text}".strip())
    await m.answer(result, reply_markup=kb([("🏠 Меню", "m")]))


@router.callback_query()
async def callback(q: CallbackQuery, bot: Bot, state: FSMContext):
    if not find_admin(q.from_user) or not q.message:
        await q.answer("Нет доступа", show_alert=True)
        return
    await q.answer()
    await state.clear()
    kind, _, value = q.data.partition(":")
    chat_id = q.from_user.id
    name, _, args = value.partition(" ")
    try:
        if kind == "m":
            screen = main_menu()
        elif kind in ("g", "s", "t"):
            screen = {"g": grid_menu, "s": source_menu, "t": slot_menu}[kind](int(value))
        elif kind == "admins":
            screen = admin_menu()
        elif kind == "notify":
            screen = set_notify(chat_id, None), kb([("⬅️ Назад", "m")])
        elif kind == "q":
            await show_queue(bot, chat_id, value)
            return
        elif kind == "pick":
            rows = [[(s["name"], f"a:addslot {value} {s['id']}")]
                    for s in db.all_("SELECT * FROM sources WHERE grid_id=?", int(value))]
            screen = ("Из какого чата брать посты?" if rows else "Сначала добавьте чат."), kb(
                *rows, [("⬅️ Назад", f"g:{value}")])
        elif kind == "a":
            await state.set_data({"name": name, "args": args})
            screen = PROMPTS[name] + "\n\n/cancel — отмена", None
        elif kind == "c":
            screen = "Точно?", kb([("✅ Да", f"r:{value}"), ("Отмена", "m")])
        else:  # r: выполнить действие
            screen = await execute(bot, name, args), kb([("🏠 Меню", "m")])
    except ValueError as e:
        screen = str(e), kb([("🏠 Меню", "m")])
    await bot.send_message(chat_id, screen[0][:4000], reply_markup=screen[1])
