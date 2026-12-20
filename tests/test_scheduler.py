import asyncio
import time
from datetime import UTC, datetime, timedelta

import pytest

from app import db, ipp, notify, queue, scheduler

T0 = datetime(2026, 12, 21, 10, 0, tzinfo=UTC)  # a Monday


@pytest.fixture
def env(conn, sample_image, monkeypatch):
    db.set_setting(conn, "printer_uri", "ipp://printer.local/ipp/print")
    db.set_setting(conn, "timezone", "UTC")
    image_id, _ = queue.add_image(conn, sample_image(600, 400), "Sunset", 1, 2)
    state = {"info": ipp.PrinterInfo("idle", [], ["image/jpeg"], 3.0, []),
             "fail": None, "printed": [], "sent": []}
    monkeypatch.setattr(ipp, "get_printer_info", lambda uri: state["info"])

    def fake_print(uri, data, fmt, name, **kw):
        if state["fail"]:
            raise ipp.IppError(state["fail"])
        state["printed"].append((fmt, name, data[:2]))
    monkeypatch.setattr(ipp, "print_and_wait", fake_print)
    monkeypatch.setattr(notify, "send", lambda c, text: state["sent"].append(text) or True)
    state["image_id"] = image_id
    return state


def run(coro):
    return asyncio.run(coro)


def _retry(conn):
    return conn.execute("SELECT * FROM retry").fetchone()


def test_next_slot_basic():
    sched = [{"day": 0, "time": "10:00"}, {"day": 3, "time": "10:00"}]
    now = datetime(2026, 12, 21, 11, 0, tzinfo=UTC)  # Mon 11:00
    assert scheduler.next_slot(sched, "UTC", now) == datetime(2026, 12, 24, 10, 0, tzinfo=UTC)


def test_next_slot_same_day_later():
    sched = [{"day": 0, "time": "10:00"}]
    now = datetime(2026, 12, 21, 9, 0, tzinfo=UTC)
    assert scheduler.next_slot(sched, "UTC", now) == datetime(2026, 12, 21, 10, 0, tzinfo=UTC)


def test_next_slot_is_strictly_after_now():
    sched = [{"day": 0, "time": "10:00"}]
    assert scheduler.next_slot(sched, "UTC", T0) == T0 + timedelta(days=7)


def test_next_slot_across_dst():
    sched = [{"day": 0, "time": "10:00"}]
    now = datetime(2027, 3, 27, 12, 0, tzinfo=UTC)  # Sat; Madrid switches to CEST on Sun 28th
    assert scheduler.next_slot(sched, "Europe/Madrid", now) == datetime(2027, 3, 29, 8, 0, tzinfo=UTC)


def test_print_ok_marks_and_notifies(conn, env):
    assert run(scheduler.print_tile(conn, now=T0)) == "ok"
    fmt, name, magic = env["printed"][0]
    assert fmt == "image/jpeg" and magic == b"\xff\xd8"
    assert name == f"Image {env['image_id']} – A1"
    assert env["sent"] == [f"Tile Image {env['image_id']} – A1 printed"]
    assert conn.execute("SELECT result FROM jobs").fetchone()[0] == "ok"
    assert run(scheduler.print_tile(conn, now=T0)) == "ok"
    assert env["sent"][-1] == "Image “Sunset” complete"
    assert run(scheduler.print_tile(conn, now=T0)) == "empty"


def test_print_uses_pdf_when_no_jpeg(conn, env):
    env["info"] = ipp.PrinterInfo("idle", [], ["application/pdf"], None, [])
    assert run(scheduler.print_tile(conn, now=T0)) == "ok"
    assert env["printed"][0][0] == "application/pdf"


def test_print_error_starts_retry(conn, env):
    env["fail"] = "printer off"
    assert run(scheduler.print_tile(conn, now=T0)) == "retry"
    r = _retry(conn)
    assert datetime.fromisoformat(r["deadline"]) == T0 + timedelta(hours=6)
    assert datetime.fromisoformat(r["next_attempt"]) == T0 + timedelta(minutes=15)
    assert conn.execute("SELECT result, message FROM jobs").fetchone()[:] == ("error", "printer off")
    assert env["sent"] == []


def test_unsupported_format_goes_through_retry(conn, env):
    env["info"] = ipp.PrinterInfo("idle", [], ["image/pwg-raster"], None, [])
    assert run(scheduler.print_tile(conn, now=T0)) == "retry"
    assert "JPEG" in conn.execute("SELECT message FROM jobs").fetchone()[0]


def test_unreachable_goes_through_retry(conn, env):
    env["info"] = ipp.PrinterInfo("unreachable", ["no route"], [], None, [])
    assert run(scheduler.print_tile(conn, now=T0)) == "retry"
    assert env["printed"] == []


def test_retry_deadline_alerts_and_fails(conn, env):
    env["fail"] = "printer off"
    run(scheduler.print_tile(conn, now=T0))
    tile_id = _retry(conn)["tile_id"]
    assert run(scheduler.print_tile(conn, tile_id, now=T0 + timedelta(hours=6))) == "failed"
    assert _retry(conn) is None
    assert conn.execute("SELECT status FROM tiles WHERE id=?", (tile_id,)).fetchone()[0] == "failed"
    assert env["sent"] == [f"Printing failed for Image {env['image_id']} – A1: printer off"]
    assert queue.next_tile(conn)["id"] == tile_id


def test_retry_success_clears_retry(conn, env):
    env["fail"] = "printer off"
    run(scheduler.print_tile(conn, now=T0))
    env["fail"] = None
    run(scheduler.tick(conn, T0 + timedelta(minutes=15)))
    assert _retry(conn) is None
    assert len(env["printed"]) == 1


def test_retry_state_survives_reload(conn, env):
    env["fail"] = "printer off"
    run(scheduler.print_tile(conn, now=T0))
    again = db.connect()
    try:
        assert datetime.fromisoformat(_retry(again)["deadline"]) == T0 + timedelta(hours=6)
        run(scheduler.print_tile(again, _retry(again)["tile_id"], now=T0 + timedelta(hours=1)))
        assert datetime.fromisoformat(_retry(again)["deadline"]) == T0 + timedelta(hours=6)
    finally:
        again.close()


def test_concurrent_print_serialized(conn, env, monkeypatch):
    calls = []

    def slow_print(*a, **k):
        calls.append(1)
        time.sleep(0.3)
    monkeypatch.setattr(ipp, "print_and_wait", slow_print)

    async def both():
        return await asyncio.gather(scheduler.print_tile(conn, now=T0), scheduler.print_tile(conn, now=T0))
    results = run(both())
    assert sorted(results) == ["busy", "ok"]
    assert len(calls) == 1


def test_tick_waits_for_timezone(conn, env):
    db.set_setting(conn, "timezone", None)
    run(scheduler.tick(conn, T0))
    assert db.get_setting(conn, "next_run") is None


def test_tick_sets_then_fires_at_next_run(conn, env):
    run(scheduler.tick(conn, T0 - timedelta(hours=1)))  # Mon 09:00 → next run Mon 10:00
    assert datetime.fromisoformat(db.get_setting(conn, "next_run")) == T0
    run(scheduler.tick(conn, T0 - timedelta(minutes=1)))
    assert env["printed"] == []
    run(scheduler.tick(conn, T0))
    assert len(env["printed"]) == 1
    assert datetime.fromisoformat(db.get_setting(conn, "next_run")) == T0 + timedelta(days=3)


def test_skip_cancels_pending_retry(conn, env):
    env["fail"] = "printer off"
    run(scheduler.print_tile(conn, now=T0))
    tile_id = _retry(conn)["tile_id"]
    queue.skip_tile(conn, tile_id)
    assert _retry(conn) is None


def test_layout_locked_per_image(conn, env, monkeypatch):
    # I2: changing pattern width / printer margin mid-image must not change the tiles
    from app import render
    seen = []
    real = render.render_page

    def spy(src, layout, image_id, row, col, margin_mm, pattern_mm, dpi=300):
        seen.append((margin_mm, pattern_mm, layout.tile_w_mm))
        return real(src, layout, image_id, row, col, margin_mm, pattern_mm, dpi)
    monkeypatch.setattr(render, "render_page", spy)
    env["info"] = ipp.PrinterInfo("idle", [], ["image/jpeg"], 3.4, [])
    run(scheduler.print_tile(conn, now=T0))
    db.set_setting(conn, "pattern_width_mm", 12.0)
    env["info"] = ipp.PrinterInfo("idle", [], ["image/jpeg"], 5.0, [])
    run(scheduler.print_tile(conn, now=T0))
    assert seen[0] == seen[1] == (3.4, 8.0, seen[0][2])


def test_busy_does_not_lose_scheduled_slot(conn, env):
    # M3
    db.set_setting(conn, "next_run", T0.isoformat())

    async def go():
        async with scheduler.PRINT_LOCK:
            await scheduler.tick(conn, T0)
    run(go())
    assert datetime.fromisoformat(db.get_setting(conn, "next_run")) == T0
    run(scheduler.tick(conn, T0))
    assert len(env["printed"]) == 1
