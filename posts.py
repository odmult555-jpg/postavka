"""Разбор сообщений из тем-источников."""
import hashlib
import json
import re

from aiogram.types import Message
from aiogram.utils.text_decorations import html_decoration

STARS_RE = re.compile(
    r"^\s*(?:[⭐🌟]\ufe0f?\s*)?(\d+)\s*(?:[⭐🌟]\ufe0f?|зв[её]зд[а-я]*|stars?)?\s*$", re.I)
MAX_STARS = 25000


def utf16_len(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def split_stars(text: str, entities: list) -> tuple[str, int]:
    """Отрезает последнюю строку с числом звёзд, сохраняя форматирование. -> (html, stars)"""
    lines = (text or "").rstrip().split("\n")
    match = STARS_RE.match(lines[-1])
    stars = 0
    if match:
        stars = int(match.group(1))
        lines = lines[:-1]
    body = "\n".join(lines).rstrip()
    limit = utf16_len(body)
    kept = [e.model_copy(update={"length": min(e.length, limit - e.offset)})
            for e in (entities or []) if e.offset < limit]
    return (html_decoration.unparse(body, kept) if body else ""), stars


def parse(message: Message) -> dict | None:
    """None — такой тип сообщения не публикуется (служебное, опрос, стикер и т.п.)."""
    m = message
    if m.photo:
        kind, media = "photo", m.photo[-1]
    elif m.video:
        kind, media = "video", m.video
    elif m.animation:
        kind, media = "animation", m.animation
    elif m.video_note:
        kind, media = "video_note", m.video_note
    elif m.voice:
        kind, media = "voice", m.voice
    elif m.audio:
        kind, media = "audio", m.audio
    elif m.document:
        kind, media = "document", m.document
    elif m.text:
        kind, media = "text", None
    else:
        return None
    html, stars = split_stars(m.text or m.caption, m.entities or m.caption_entities)
    if media is None:
        stars = 0  # посты без медиа всегда бесплатные
        if not html:
            return None
    buttons = []
    if m.reply_markup:
        for row in m.reply_markup.inline_keyboard:
            line = [{"text": b.text, "url": b.url} for b in row if b.url]
            if line:
                buttons.append(line)
    uid = media.file_unique_id if media else "t:" + hashlib.sha1(html.encode()).hexdigest()
    return {"type": kind, "file_id": media.file_id if media else None, "uid": uid,
            "html": html, "stars": stars, "buttons": json.dumps(buttons, ensure_ascii=False)}
