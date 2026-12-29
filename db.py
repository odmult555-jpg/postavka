import sqlite3

from config import DATA_DIR, OWNER_ID

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS admins(id INTEGER PRIMARY KEY, user_id INTEGER UNIQUE,
  username TEXT UNIQUE, owner INTEGER DEFAULT 0, notify INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS grids(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT,
  channel_id INTEGER, channel_title TEXT, enabled INTEGER DEFAULT 1,
  link_text TEXT, link_url TEXT);
CREATE TABLE IF NOT EXISTS sources(id INTEGER PRIMARY KEY AUTOINCREMENT,
  grid_id INTEGER REFERENCES grids(id) ON DELETE CASCADE,
  chat_id INTEGER, thread_id INTEGER, name TEXT, cursor INTEGER DEFAULT 0,
  link_on INTEGER DEFAULT 1, UNIQUE(chat_id, thread_id));
CREATE TABLE IF NOT EXISTS slots(id INTEGER PRIMARY KEY AUTOINCREMENT,
  grid_id INTEGER REFERENCES grids(id) ON DELETE CASCADE,
  source_id INTEGER REFERENCES sources(id) ON DELETE CASCADE,
  start INTEGER, finish INTEGER, every INTEGER DEFAULT 1,
  plan_date TEXT, plan_ts REAL, last_date TEXT);
CREATE TABLE IF NOT EXISTS posts(source_id INTEGER REFERENCES sources(id) ON DELETE CASCADE,
  message_id INTEGER, type TEXT, file_id TEXT, uid TEXT, html TEXT, stars INTEGER,
  buttons TEXT, PRIMARY KEY(source_id, message_id));
CREATE TABLE IF NOT EXISTS published(id INTEGER PRIMARY KEY, channel_id INTEGER,
  uid TEXT, message_id INTEGER);
CREATE INDEX IF NOT EXISTS published_uid ON published(channel_id, uid);
"""

conn: sqlite3.Connection


def init() -> None:
    global conn
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DATA_DIR / "bot.db", isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(SCHEMA)
    if OWNER_ID:
        run("INSERT OR IGNORE INTO admins(user_id, owner) VALUES(?, 1)", OWNER_ID)


def run(sql: str, *args) -> sqlite3.Cursor:
    return conn.execute(sql, args)


def one(sql: str, *args):
    return conn.execute(sql, args).fetchone()


def all_(sql: str, *args) -> list:
    return conn.execute(sql, args).fetchall()


def paused() -> bool:
    row = one("SELECT value FROM settings WHERE key='paused'")
    return bool(row and row["value"] == "1")
