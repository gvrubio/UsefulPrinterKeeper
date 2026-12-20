import json
import sqlite3
from typing import Any

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS user (
    id INTEGER PRIMARY KEY CHECK (id = 1), username TEXT NOT NULL, pw_hash TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS images (
    id INTEGER PRIMARY KEY, filename TEXT NOT NULL, title TEXT NOT NULL,
    rows INTEGER NOT NULL, cols INTEGER NOT NULL,
    tile_orientation TEXT NOT NULL CHECK (tile_orientation IN ('P','L')),
    margin_mm REAL, pattern_mm REAL NOT NULL DEFAULT 8,  -- locked so all tiles line up
    position INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued' CHECK (status IN ('queued','active','complete')),
    created_at TEXT NOT NULL, completed_at TEXT);
CREATE TABLE IF NOT EXISTS tiles (
    id INTEGER PRIMARY KEY, image_id INTEGER NOT NULL REFERENCES images(id) ON DELETE CASCADE,
    row INTEGER NOT NULL, col INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','printed','failed','skipped')),
    printed_at TEXT);
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY, tile_id INTEGER NOT NULL REFERENCES tiles(id) ON DELETE CASCADE,
    started_at TEXT NOT NULL, finished_at TEXT, result TEXT CHECK (result IN ('ok','error')),
    message TEXT);
CREATE TABLE IF NOT EXISTS retry (
    id INTEGER PRIMARY KEY CHECK (id = 1), tile_id INTEGER NOT NULL,
    deadline TEXT NOT NULL, next_attempt TEXT NOT NULL);
"""


def connect() -> sqlite3.Connection:
    config.images_dir().mkdir(parents=True, exist_ok=True)
    # check_same_thread=False: the web app hands the connection to worker threads.
    conn = sqlite3.connect(config.db_path(), check_same_thread=False, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(SCHEMA)
    return conn


def get_setting(conn: sqlite3.Connection, key: str) -> Any:
    row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return json.loads(row["value"]) if row else config.DEFAULTS.get(key)


def set_setting(conn: sqlite3.Connection, key: str, value: Any) -> None:
    conn.execute(
        "INSERT INTO settings(key, value) VALUES(?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, json.dumps(value)),
    )
    conn.commit()
