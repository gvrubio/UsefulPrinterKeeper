import urllib.parse

from app import db, notify


class FakeResp:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        return b'{"ok":true}'


def _config(conn):
    db.set_setting(conn, "telegram_token", "123:ABC")
    db.set_setting(conn, "telegram_chat_id", "42")


def test_send_posts_message(conn, monkeypatch):
    _config(conn)
    seen = {}

    def fake_urlopen(req, timeout):
        seen["url"], seen["body"], seen["timeout"] = req.full_url, req.data, timeout
        return FakeResp()

    monkeypatch.setattr(notify.urllib.request, "urlopen", fake_urlopen)
    assert notify.send(conn, "Tile printed") is True
    assert seen["url"] == "https://api.telegram.org/bot123:ABC/sendMessage"
    body = urllib.parse.parse_qs(seen["body"].decode())
    assert body == {"chat_id": ["42"], "text": ["Tile printed"]}
    assert seen["timeout"] == 10


def test_send_noop_without_token(conn, monkeypatch):
    def fail(*a, **k):
        raise AssertionError("must not call")
    monkeypatch.setattr(notify.urllib.request, "urlopen", fail)
    assert notify.send(conn, "x") is False


def test_send_swallows_errors(conn, monkeypatch):
    _config(conn)

    def boom(*a, **k):
        raise OSError("network down")
    monkeypatch.setattr(notify.urllib.request, "urlopen", boom)
    assert notify.send(conn, "x") is False
