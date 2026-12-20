"""Telegram notifications. Never raises: a failed message must not break printing."""
import logging
import sqlite3
import urllib.parse
import urllib.request

from . import db

log = logging.getLogger(__name__)


def send(conn: sqlite3.Connection, text: str) -> bool:
    token, chat = db.get_setting(conn, "telegram_token"), db.get_setting(conn, "telegram_chat_id")
    if not token or not chat:
        return False
    data = urllib.parse.urlencode({"chat_id": chat, "text": text}).encode()
    req = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage", data=data)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            resp.read()
        return True
    except Exception as e:  # noqa: BLE001
        # don't log the URL: it contains the bot token
        log.warning("Telegram message failed: %s", type(e).__name__)
        return False
