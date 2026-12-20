import pytest

from app import auth, cli, db


def test_hash_roundtrip():
    h = auth.hash_password("s3cret")
    assert h.startswith("scrypt$") and "s3cret" not in h
    assert auth.verify_password("s3cret", h)


def test_wrong_password():
    assert not auth.verify_password("nope", auth.hash_password("s3cret"))
    assert not auth.verify_password("x", "garbage")


def test_set_and_check_user(conn):
    assert not auth.has_user(conn)
    auth.set_user(conn, "gv", "pw1")
    assert auth.has_user(conn)
    assert auth.check_login(conn, "gv", "pw1")
    assert not auth.check_login(conn, "other", "pw1")
    assert not auth.check_login(conn, "gv", "bad")


def test_secret_key_stable(conn):
    k = auth.get_secret_key(conn)
    assert len(k) == 64 and auth.get_secret_key(conn) == k


def test_cli_reset_password(conn, monkeypatch):
    auth.set_user(conn, "gv", "old")
    answers = iter(["newpass1", "newpass1"])
    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt="": next(answers))
    assert cli.main(["reset-password"]) == 0
    c = db.connect()
    assert auth.check_login(c, "gv", "newpass1")
    assert not auth.check_login(c, "gv", "old")


def test_cli_reset_password_mismatch(conn, monkeypatch):
    auth.set_user(conn, "gv", "old")
    answers = iter(["a-long-one", "different"])
    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt="": next(answers))
    assert cli.main(["reset-password"]) == 1
    assert auth.check_login(db.connect(), "gv", "old")


def test_cli_reset_password_username(conn, monkeypatch):
    auth.set_user(conn, "gv", "old")
    answers = iter(["newpass1", "newpass1"])
    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt="": next(answers))
    assert cli.main(["reset-password", "--username", "admin"]) == 0
    assert auth.check_login(db.connect(), "admin", "newpass1")


def test_cli_reset_password_logs_out_sessions(conn, monkeypatch):
    auth.set_user(conn, "gv", "old")
    key = auth.get_secret_key(conn)
    answers = iter(["newpass1", "newpass1"])
    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt="": next(answers))
    cli.main(["reset-password"])
    assert auth.get_secret_key(db.connect()) != key
