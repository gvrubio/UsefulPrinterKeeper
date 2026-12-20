"""Single user account: scrypt password hash, session login."""
import hashlib
import hmac
import secrets
import sqlite3

from fastapi import Request

from . import db

N, R, P = 2**14, 8, 1


class LoginRequired(Exception):
    def __init__(self, next_path: str):
        self.next_path = next_path


def hash_password(pw: str) -> str:
    salt = secrets.token_bytes(16)
    h = hashlib.scrypt(pw.encode(), salt=salt, n=N, r=R, p=P)
    return f"scrypt${salt.hex()}${h.hex()}"


def verify_password(pw: str, stored: str) -> bool:
    try:
        algo, salt, h = stored.split("$")
        if algo != "scrypt":
            return False
        calc = hashlib.scrypt(pw.encode(), salt=bytes.fromhex(salt), n=N, r=R, p=P)
        return hmac.compare_digest(calc.hex(), h)
    except ValueError:
        return False


def set_user(conn: sqlite3.Connection, username: str, password: str) -> None:
    with conn:
        conn.execute("INSERT OR REPLACE INTO user(id, username, pw_hash) VALUES(1, ?, ?)",
                     (username, hash_password(password)))


def has_user(conn: sqlite3.Connection) -> bool:
    return conn.execute("SELECT 1 FROM user").fetchone() is not None


def check_login(conn: sqlite3.Connection, username: str, password: str) -> bool:
    row = conn.execute("SELECT username, pw_hash FROM user").fetchone()
    if row is None:
        return False
    ok = verify_password(password, row["pw_hash"])  # always hash, so timing doesn't leak the username
    return ok and hmac.compare_digest(username, row["username"])


def get_secret_key(conn: sqlite3.Connection) -> str:
    key = db.get_setting(conn, "secret_key")
    if not key:
        key = secrets.token_hex(32)
        db.set_setting(conn, "secret_key", key)
    return key


def require_user(request: Request) -> str:
    user = request.session.get("user")
    if not user:
        raise LoginRequired(request.url.path)
    return user
