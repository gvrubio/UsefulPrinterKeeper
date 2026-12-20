import io
import re

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app import db, ipp, scheduler

SETUP = {"username": "gv", "password": "longpass1", "password2": "longpass1",
         "timezone": "Europe/Madrid", "printer_uri": "ipp://printer.local/ipp/print",
         "days": ["0", "3"], "time": "10:00", "telegram_token": "", "telegram_chat_id": ""}


@pytest.fixture
def client(data_dir, monkeypatch):
    monkeypatch.setenv("UPK_NO_SCHEDULER", "1")
    monkeypatch.setenv("UPK_INSECURE_COOKIE", "1")
    monkeypatch.setattr(ipp, "get_printer_info", lambda uri, timeout=20: ipp.PrinterInfo(
        "idle", [], ["image/jpeg"], 3.0,
        [{"name": "Cyan", "color": "#00FFFF", "level": 55}]))
    from app.web import create_app
    with TestClient(create_app(), follow_redirects=False) as c:
        yield c


@pytest.fixture
def logged_in(client):
    r = client.post("/setup", data=SETUP)
    assert r.status_code == 303
    return client


def _jpeg(w=3000, h=2000):
    buf = io.BytesIO()
    Image.new("RGB", (w, h), (10, 120, 200)).save(buf, "JPEG")
    return buf.getvalue()


def _upload(c, data=None, name="poster.jpg", rows="2", cols="3"):
    return c.post("/images", data={"title": "Poster", "rows": rows, "cols": cols},
                  files={"file": (name, data if data is not None else _jpeg(), "image/jpeg")})


def test_redirects_to_setup(client):
    r = client.get("/")
    assert r.status_code == 303 and r.headers["location"] == "/setup"
    assert client.get("/login").headers["location"] == "/setup"


def test_setup_creates_user_then_404(client):
    assert client.get("/setup").status_code == 200
    r = client.post("/setup", data=SETUP)
    assert r.status_code == 303 and r.headers["location"] == "/"
    assert client.get("/").status_code == 200  # logged in right away
    assert client.get("/setup").status_code == 404
    assert client.post("/setup", data=SETUP).status_code == 404
    conn = db.connect()
    assert db.get_setting(conn, "timezone") == "Europe/Madrid"
    assert db.get_setting(conn, "schedule") == [{"day": 0, "time": "10:00"}, {"day": 3, "time": "10:00"}]


def test_setup_rejects_mismatched_passwords(client):
    r = client.post("/setup", data={**SETUP, "password2": "other-pass"})
    assert r.status_code == 400 and "match" in r.text
    assert client.get("/setup").status_code == 200


def test_setup_rejects_bad_timezone(client):
    r = client.post("/setup", data={**SETUP, "timezone": "Mars/Base"})
    assert r.status_code == 400


def test_requires_login_redirect(logged_in):
    logged_in.post("/logout")
    r = logged_in.get("/settings")
    assert r.status_code == 303 and r.headers["location"] == "/login?next=/settings"


def test_login_wrong_password(logged_in):
    logged_in.post("/logout")
    r = logged_in.post("/login", data={"username": "gv", "password": "wrong-pass"})
    assert r.status_code == 401 and "Wrong username or password" in r.text


def test_login_then_dashboard(logged_in):
    logged_in.post("/logout")
    r = logged_in.post("/login", data={"username": "gv", "password": "longpass1", "next": "/history"})
    assert r.status_code == 303 and r.headers["location"] == "/history"
    assert logged_in.get("/").status_code == 200


def test_login_rejects_external_next(logged_in):
    logged_in.post("/logout")
    for bad in ("https://evil.example", "//evil.example", "/\\evil.example"):
        r = logged_in.post("/login", data={"username": "gv", "password": "longpass1", "next": bad})
        assert r.headers["location"] == "/"


def test_upload_and_dashboard_shows_grid(logged_in):
    r = _upload(logged_in)
    assert r.status_code == 303
    page = logged_in.get("/").text
    assert len(re.findall(r'class="tile tile-pending', page)) == 6
    assert "Cyan" in page and "55%" in page  # ink level shown


def test_upload_rejects_non_image(logged_in):
    r = _upload(logged_in, data=b"%PDF-1.4 not really", name="doc.jpg")
    assert r.status_code == 400
    assert "not an image" in r.text
    assert db.connect().execute("SELECT COUNT(*) FROM images").fetchone()[0] == 0


def test_upload_warns_low_dpi(logged_in):
    _upload(logged_in, data=_jpeg(300, 200))
    assert "DPI" in logged_in.get("/images").text


def test_preview_returns_jpeg(logged_in):
    _upload(logged_in)
    tile_id = db.connect().execute("SELECT id FROM tiles ORDER BY id LIMIT 1").fetchone()[0]
    r = logged_in.get(f"/tiles/{tile_id}/preview.jpg")
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg"
    assert r.content[:2] == b"\xff\xd8"
    assert logged_in.get("/tiles/9999/preview.jpg").status_code == 404


def test_thumbnail(logged_in):
    _upload(logged_in)
    image_id = db.connect().execute("SELECT id FROM images").fetchone()[0]
    r = logged_in.get(f"/images/{image_id}/thumb.jpg")
    assert r.status_code == 200 and r.content[:2] == b"\xff\xd8"


def test_tile_actions(logged_in, monkeypatch):
    _upload(logged_in)
    conn = db.connect()
    tile_id = conn.execute("SELECT id FROM tiles ORDER BY id LIMIT 1").fetchone()[0]
    assert logged_in.post(f"/tiles/{tile_id}/skip").status_code == 303
    assert conn.execute("SELECT status FROM tiles WHERE id=?", (tile_id,)).fetchone()[0] == "skipped"
    logged_in.post(f"/tiles/{tile_id}/reprint")
    assert conn.execute("SELECT status FROM tiles WHERE id=?", (tile_id,)).fetchone()[0] == "pending"

    called = []

    async def fake_print(c, tid=None, now=None):
        called.append(tid)
        return "ok"
    monkeypatch.setattr(scheduler, "print_tile", fake_print)
    logged_in.post(f"/tiles/{tile_id}/print-now")
    logged_in.post("/print-next")
    assert called == [tile_id, None]


def test_image_reorder_and_delete(logged_in):
    _upload(logged_in)
    _upload(logged_in)
    conn = db.connect()
    a, b = [r[0] for r in conn.execute("SELECT id FROM images ORDER BY position")]
    logged_in.post(f"/images/{b}/up")
    assert [r[0] for r in conn.execute("SELECT id FROM images ORDER BY position")] == [b, a]
    logged_in.post(f"/images/{a}/delete")
    assert [r[0] for r in conn.execute("SELECT id FROM images")] == [b]


def test_settings_roundtrip(logged_in):
    conn = db.connect()
    db.set_setting(conn, "next_run", "2027-01-01T00:00:00+00:00")
    form = {"printer_uri": "ipps://printer.local/ipp/print", "timezone": "UTC",
            "days": ["1", "4"], "time": "08:30", "order_mode": "random",
            "pattern_width_mm": "6", "fallback_margin_mm": "4", "min_dpi": "200",
            "default_rows": "3", "default_cols": "2",
            "telegram_token": "123:ABC", "telegram_chat_id": "42"}
    r = logged_in.post("/settings", data=form)
    assert r.status_code == 303
    assert db.get_setting(conn, "printer_uri") == "ipps://printer.local/ipp/print"
    assert db.get_setting(conn, "schedule") == [{"day": 1, "time": "08:30"}, {"day": 4, "time": "08:30"}]
    assert db.get_setting(conn, "order_mode") == "random"
    assert db.get_setting(conn, "pattern_width_mm") == 6.0
    assert db.get_setting(conn, "default_rows") == 3
    assert db.get_setting(conn, "next_run") is None  # schedule changed → recomputed
    page = logged_in.get("/settings").text
    assert "ipps://printer.local/ipp/print" in page and "123:ABC" not in page  # token not echoed


def test_settings_keeps_token_when_left_blank(logged_in):
    conn = db.connect()
    db.set_setting(conn, "telegram_token", "123:ABC")
    form = {"printer_uri": "ipp://p/ipp/print", "timezone": "UTC", "days": ["0"], "time": "10:00",
            "order_mode": "row", "pattern_width_mm": "8", "fallback_margin_mm": "3", "min_dpi": "150",
            "default_rows": "2", "default_cols": "3", "telegram_token": "", "telegram_chat_id": "42"}
    logged_in.post("/settings", data=form)
    assert db.get_setting(conn, "telegram_token") == "123:ABC"


def test_settings_rejects_bad_values(logged_in):
    form = {"printer_uri": "http://x", "timezone": "UTC", "days": ["0"], "time": "25:00",
            "order_mode": "row", "pattern_width_mm": "8", "fallback_margin_mm": "3", "min_dpi": "150",
            "default_rows": "2", "default_cols": "3", "telegram_token": "", "telegram_chat_id": ""}
    r = logged_in.post("/settings", data=form)
    assert r.status_code == 400


def test_history(logged_in):
    assert logged_in.get("/history").status_code == 200


def test_oversized_upload_rejected_before_auth(client, monkeypatch):
    # I3: body size checked from Content-Length before the multipart body is parsed
    from app import web
    monkeypatch.setattr(web, "MAX_REQUEST_BYTES", 1000)
    r = client.post("/images", files={"file": ("x.jpg", b"0" * 5000, "image/jpeg")})
    assert r.status_code == 413


def test_print_now_while_busy_says_busy(logged_in):
    # M3
    import asyncio
    lock = scheduler.PRINT_LOCK
    loop = asyncio.new_event_loop()
    loop.run_until_complete(lock.acquire())
    try:
        logged_in.post("/print-next")
        assert "already printing" in logged_in.get("/").text
    finally:
        lock.release()
        loop.close()


def test_caddy_limits_body():
    from pathlib import Path
    assert "max_size" in Path("Caddyfile").read_text()


# --- editing an image before it prints ---

def _image_id():
    return db.connect().execute("SELECT id FROM images ORDER BY id DESC").fetchone()[0]


def test_edit_image(logged_in):
    _upload(logged_in)
    image_id = _image_id()
    assert f'href="/images/{image_id}/edit"' in logged_in.get("/images").text
    form = logged_in.get(f"/images/{image_id}/edit")
    assert form.status_code == 200 and 'name="pattern_mm"' in form.text
    r = logged_in.post(f"/images/{image_id}/edit", data={"title": "Renamed", "rows": "1", "cols": "2", "pattern_mm": "6"})
    assert r.status_code == 303
    img = db.connect().execute("SELECT * FROM images WHERE id=?", (image_id,)).fetchone()
    assert img["title"] == "Renamed" and img["rows"] * img["cols"] == 2 and img["pattern_mm"] == 6.0


def test_edit_image_refused_after_print(logged_in):
    from app import queue
    _upload(logged_in)
    image_id = _image_id()
    conn = db.connect()
    queue.mark_printed(conn, queue.next_tile(conn)["id"])
    assert f'href="/images/{image_id}/edit"' not in logged_in.get("/images").text
    assert logged_in.get(f"/images/{image_id}/edit").status_code == 409
    r = logged_in.post(f"/images/{image_id}/edit", data={"title": "X", "rows": "1", "cols": "1", "pattern_mm": "8"})
    assert r.status_code == 409


def test_edit_image_bad_values(logged_in):
    _upload(logged_in)
    r = logged_in.post(f"/images/{_image_id()}/edit", data={"title": "X", "rows": "0", "cols": "1", "pattern_mm": "8"})
    assert r.status_code == 400 and "Rows" in r.text


def test_edit_unknown_image_404(logged_in):
    assert logged_in.get("/images/999/edit").status_code == 404


def _pw(c, current="longpass1", new="newpass12", new2=None):
    return c.post("/settings/password", data={"current": current, "new": new,
                                              "new2": new if new2 is None else new2})


def test_change_password(logged_in):
    assert "Change password" in logged_in.get("/settings").text
    r = _pw(logged_in)
    assert r.status_code == 303 and r.headers["location"] == "/settings"
    assert "Password changed" in logged_in.get("/settings").text
    logged_in.post("/logout")
    assert logged_in.post("/login", data={"username": "gv", "password": "longpass1"}).status_code == 401
    assert logged_in.post("/login", data={"username": "gv", "password": "newpass12"}).status_code == 303


@pytest.mark.parametrize("kw, msg", [
    ({"current": "wrongpass"}, "Current password is wrong"),
    ({"new": "short"}, "at least 8 characters"),
    ({"new2": "different1"}, "do not match"),
])
def test_change_password_rejected(logged_in, kw, msg):
    r = _pw(logged_in, **kw)
    assert r.status_code == 400 and msg in r.text
    logged_in.post("/logout")
    assert logged_in.post("/login", data={"username": "gv", "password": "longpass1"}).status_code == 303


def test_change_password_needs_login(client):
    client.post("/setup", data=SETUP)
    client.post("/logout")
    r = _pw(client)
    assert r.status_code == 303 and r.headers["location"].startswith("/login")
