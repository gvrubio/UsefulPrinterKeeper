"""When to print, what to print, and what to do when the printer doesn't cooperate."""
import asyncio
import logging
import sqlite3
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from PIL import Image

from . import config, db, ipp, notify, queue, render, tiling

log = logging.getLogger(__name__)
PRINT_LOCK = asyncio.Lock()


def next_slot(schedule: list[dict], tz: str, now: datetime) -> datetime:
    """Next {day, time} occurrence strictly after now, evaluated in tz, returned in UTC."""
    zone = ZoneInfo(tz)
    today = now.astimezone(zone).date()
    best = None
    for offset in range(8):
        day = today + timedelta(days=offset)
        for slot in schedule:
            if slot["day"] != day.weekday():
                continue
            hh, mm = map(int, slot["time"].split(":"))
            at = datetime(day.year, day.month, day.day, hh, mm, tzinfo=zone).astimezone(UTC)
            if at > now and (best is None or at < best):
                best = at
    if best is None:
        raise ValueError("schedule is empty")
    return best


def _render_and_print(conn: sqlite3.Connection, tile: sqlite3.Row, image: sqlite3.Row, uri: str) -> None:
    """Blocking part: query printer, render, send. Raises ipp.IppError on any printer problem."""
    info = ipp.get_printer_info(uri)
    if info.state == "unreachable":
        raise ipp.IppError(f"printer unreachable: {'; '.join(info.reasons) or uri}")
    fmt = ipp.pick_format(info.formats)
    if fmt is None:
        raise ipp.IppError("printer accepts neither JPEG nor PDF")
    # margin and pattern width are fixed per image, so every tile of a poster lines up
    margin = image["margin_mm"]
    if margin is None:
        margin = ipp.effective_margin_mm(info, db.get_setting(conn, "fallback_margin_mm"))
        with conn:
            conn.execute("UPDATE images SET margin_mm=? WHERE id=?", (margin, image["id"]))
    pattern_mm = image["pattern_mm"]
    with Image.open(config.images_dir() / image["filename"]) as src:
        layout = tiling.fixed_layout(src.width, src.height, image["rows"], image["cols"],
                                     image["tile_orientation"], margin, pattern_mm)
        page = render.render_page(src, layout, image["id"], tile["row"], tile["col"], margin, pattern_mm)
    ipp.print_and_wait(uri, render.page_bytes(page, fmt), fmt,
                       tiling.tile_label(image["id"], tile["row"], tile["col"]))


async def print_tile(conn: sqlite3.Connection, tile_id: int | None = None,
                     now: datetime | None = None) -> str:
    """Print one tile. Returns ok | retry | failed | empty | busy."""
    if PRINT_LOCK.locked():
        return "busy"
    async with PRINT_LOCK:
        tile = (conn.execute("SELECT * FROM tiles WHERE id=?", (tile_id,)).fetchone()
                if tile_id is not None else queue.next_tile(conn))
        if tile is None:
            return "empty"
        image = conn.execute("SELECT * FROM images WHERE id=?", (tile["image_id"],)).fetchone()
        label = tiling.tile_label(image["id"], tile["row"], tile["col"])
        uri = db.get_setting(conn, "printer_uri")
        started = queue.now_iso()
        try:
            await asyncio.to_thread(_render_and_print, conn, tile, image, uri)
        except (ipp.IppError, OSError) as e:
            queue.log_job(conn, tile["id"], started, queue.now_iso(), "error", str(e))
            return _handle_failure(conn, tile["id"], label, str(e), now or datetime.now(UTC))
        queue.log_job(conn, tile["id"], started, queue.now_iso(), "ok", "")
        with conn:
            conn.execute("DELETE FROM retry WHERE tile_id=?", (tile["id"],))
        completed = queue.mark_printed(conn, tile["id"])
        notify.send(conn, f"Tile {label} printed")
        if completed:
            notify.send(conn, f"Image “{image['title']}” complete")
        return "ok"


def _handle_failure(conn: sqlite3.Connection, tile_id: int, label: str, msg: str, now: datetime) -> str:
    interval = timedelta(minutes=db.get_setting(conn, "retry_interval_min"))
    r = conn.execute("SELECT * FROM retry").fetchone()
    with conn:
        if r is None or r["tile_id"] != tile_id:
            deadline = now + timedelta(hours=db.get_setting(conn, "retry_window_h"))
            conn.execute("INSERT OR REPLACE INTO retry(id, tile_id, deadline, next_attempt) "
                         "VALUES(1, ?, ?, ?)", (tile_id, deadline.isoformat(), (now + interval).isoformat()))
            return "retry"
        if now < datetime.fromisoformat(r["deadline"]):
            conn.execute("UPDATE retry SET next_attempt=?", ((now + interval).isoformat(),))
            return "retry"
        conn.execute("DELETE FROM retry")
    queue.mark_failed(conn, tile_id)
    notify.send(conn, f"Printing failed for {label}: {msg}")
    return "failed"


async def tick(conn: sqlite3.Connection, now: datetime) -> None:
    tz = db.get_setting(conn, "timezone")
    if not tz:
        return
    r = conn.execute("SELECT * FROM retry").fetchone()
    if r is not None and now >= datetime.fromisoformat(r["next_attempt"]):
        await print_tile(conn, r["tile_id"], now=now)
        return
    next_run = db.get_setting(conn, "next_run")
    schedule = db.get_setting(conn, "schedule")
    if not schedule:
        return
    if next_run is None:
        db.set_setting(conn, "next_run", next_slot(schedule, tz, now).isoformat())
        return
    if now >= datetime.fromisoformat(next_run) and not PRINT_LOCK.locked():
        # advance first, so a failing print does not re-fire on every tick
        db.set_setting(conn, "next_run", next_slot(schedule, tz, now).isoformat())
        await print_tile(conn, now=now)


async def run_forever(stop: asyncio.Event) -> None:
    conn = db.connect()
    try:
        while not stop.is_set():
            try:
                await tick(conn, datetime.now(UTC))
            except Exception:
                log.exception("scheduler tick failed")
            try:
                await asyncio.wait_for(stop.wait(), timeout=30)
            except TimeoutError:
                pass
    finally:
        conn.close()
