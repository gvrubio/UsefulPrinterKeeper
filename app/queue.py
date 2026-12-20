"""Images and tiles: upload, ordering, next-tile selection, tile actions, history."""
import random
import secrets
import shutil
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from PIL import Image, ImageOps

from . import config, db, tiling

MAX_PIXELS = 200_000_000
# We enforce our own limit; Pillow's bomb check would fire earlier (~179 MP).
Image.MAX_IMAGE_PIXELS = None
EXTS = {"JPEG": "jpg", "PNG": "png", "WEBP": "webp", "TIFF": "tif", "BMP": "bmp", "GIF": "gif"}


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _inspect(path: Path) -> tuple[int, int, str, int]:
    """Width, height (after EXIF rotation), file extension, EXIF orientation."""
    try:
        with Image.open(path) as im:
            im.verify()
        with Image.open(path) as im:
            w, h, fmt = im.width, im.height, im.format
            orientation = im.getexif().get(0x0112, 1)
    except Exception as e:
        raise ValueError("The file is not an image Pillow can read") from e
    if fmt not in EXTS:
        raise ValueError(f"Unsupported image format {fmt}")
    if w * h > MAX_PIXELS:
        raise ValueError(f"Image too large ({w}x{h}); limit is {MAX_PIXELS // 1_000_000} MP")
    if orientation in (5, 6, 7, 8):  # rotated 90°: phone photos
        w, h = h, w
    return w, h, EXTS[fmt], orientation


def _store(src: Path, dest: Path, orientation: int) -> None:
    if orientation == 1:
        shutil.copyfile(src, dest)
        return
    with Image.open(src) as im:
        fixed = ImageOps.exif_transpose(im)
        fixed.save(dest, im.format, **({"quality": 95} if im.format == "JPEG" else {}))


def _check_grid(rows: int, cols: int) -> None:
    if not (1 <= rows <= 20 and 1 <= cols <= 20):
        raise ValueError("Rows and columns must be between 1 and 20")


def add_image(conn: sqlite3.Connection, src_path: Path, title: str, rows: int, cols: int) -> tuple[int, float]:
    _check_grid(rows, cols)
    w, h, ext, orientation = _inspect(src_path)
    pattern_mm = db.get_setting(conn, "pattern_width_mm")
    layout = tiling.plan_layout(w, h, rows, cols, db.get_setting(conn, "fallback_margin_mm"), pattern_mm)
    # copy before the transaction: a long copy must not hold the database write lock
    staged = config.images_dir() / f"upload-{secrets.token_hex(8)}.{ext}"
    try:
        _store(src_path, staged, orientation)
        with conn:
            pos = conn.execute("SELECT COALESCE(MAX(position), 0) + 1 FROM images").fetchone()[0]
            cur = conn.execute(
                "INSERT INTO images(filename, title, rows, cols, tile_orientation, pattern_mm, "
                "position, created_at) VALUES('', ?, ?, ?, ?, ?, ?, ?)",
                (title, layout.rows, layout.cols, layout.orientation, pattern_mm, pos, now_iso()))
            image_id = cur.lastrowid
            dest = config.images_dir() / f"{image_id}.{ext}"
            conn.execute("UPDATE images SET filename=? WHERE id=?", (dest.name, image_id))
            conn.executemany("INSERT INTO tiles(image_id, row, col) VALUES(?, ?, ?)",
                             [(image_id, r, c) for r in range(layout.rows) for c in range(layout.cols)])
        staged.replace(dest)
    finally:
        staged.unlink(missing_ok=True)
    return image_id, tiling.effective_dpi(layout)


def can_edit(conn: sqlite3.Connection, image_id: int) -> bool:
    """An image can be re-gridded only while none of its tiles is on paper."""
    return conn.execute("SELECT 1 FROM tiles WHERE image_id=? AND status='printed' LIMIT 1",
                        (image_id,)).fetchone() is None


def update_image(conn: sqlite3.Connection, image_id: int, title: str, rows: int, cols: int,
                 pattern_mm: float) -> float:
    """Change title, grid and pattern width of an unprinted image; rebuilds its tiles. Returns DPI."""
    title = title.strip()
    if not title:
        raise ValueError("Title is required")
    _check_grid(rows, cols)
    if not 2 <= pattern_mm <= 30:
        raise ValueError("Pattern width must be between 2 and 30 mm")
    img = conn.execute("SELECT * FROM images WHERE id=?", (image_id,)).fetchone()
    if img is None:
        raise KeyError(image_id)
    if not can_edit(conn, image_id):
        raise ValueError("This image already has printed tiles; its grid can't change any more")
    with Image.open(config.images_dir() / img["filename"]) as im:
        w, h = im.size
    layout = tiling.plan_layout(w, h, rows, cols, db.get_setting(conn, "fallback_margin_mm"), pattern_mm)
    with conn:
        conn.execute("DELETE FROM retry WHERE tile_id IN (SELECT id FROM tiles WHERE image_id=?)", (image_id,))
        conn.execute("DELETE FROM tiles WHERE image_id=?", (image_id,))  # jobs go with them (cascade)
        conn.execute("UPDATE images SET title=?, rows=?, cols=?, tile_orientation=?, pattern_mm=?, "
                     "margin_mm=NULL, status='queued', completed_at=NULL WHERE id=?",
                     (title, layout.rows, layout.cols, layout.orientation, pattern_mm, image_id))
        conn.executemany("INSERT INTO tiles(image_id, row, col) VALUES(?, ?, ?)",
                         [(image_id, r, c) for r in range(layout.rows) for c in range(layout.cols)])
    return tiling.effective_dpi(layout)


def delete_image(conn: sqlite3.Connection, image_id: int) -> None:
    row = conn.execute("SELECT filename FROM images WHERE id=?", (image_id,)).fetchone()
    if row is None:
        return
    with conn:
        conn.execute("DELETE FROM retry WHERE tile_id IN (SELECT id FROM tiles WHERE image_id=?)", (image_id,))
        conn.execute("DELETE FROM images WHERE id=?", (image_id,))
    (config.images_dir() / row["filename"]).unlink(missing_ok=True)
    (config.thumbs_dir() / f"{image_id}.jpg").unlink(missing_ok=True)


def move_image(conn: sqlite3.Connection, image_id: int, direction: Literal["up", "down"]) -> None:
    me = conn.execute("SELECT id, position FROM images WHERE id=?", (image_id,)).fetchone()
    if me is None:
        return
    op, order = ("<", "DESC") if direction == "up" else (">", "ASC")
    other = conn.execute(
        f"SELECT id, position FROM images WHERE status != 'complete' AND position {op} ? "
        f"ORDER BY position {order} LIMIT 1", (me["position"],)).fetchone()
    if other is None:
        return
    with conn:
        conn.execute("UPDATE images SET position=? WHERE id=?", (other["position"], me["id"]))
        conn.execute("UPDATE images SET position=? WHERE id=?", (me["position"], other["id"]))


def current_image(conn: sqlite3.Connection) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM images WHERE status != 'complete' ORDER BY position LIMIT 1").fetchone()


def next_tile(conn: sqlite3.Connection, rng: random.Random = random) -> sqlite3.Row | None:
    img = current_image(conn)
    if img is None:
        return None
    # failed tiles first, so a tile that failed stays at the front of the queue
    failed = conn.execute("SELECT * FROM tiles WHERE image_id=? AND status='failed' "
                          "ORDER BY row, col LIMIT 1", (img["id"],)).fetchone()
    if failed:
        return failed
    pending = conn.execute("SELECT * FROM tiles WHERE image_id=? AND status='pending' "
                           "ORDER BY row, col", (img["id"],)).fetchall()
    if not pending:
        return None
    if db.get_setting(conn, "order_mode") == "random":
        return rng.choice(pending)
    return pending[0]


def _refresh_image(conn: sqlite3.Connection, image_id: int) -> bool:
    """Set the image's status from its tiles; True if it is complete."""
    left = conn.execute("SELECT COUNT(*) FROM tiles WHERE image_id=? AND status IN ('pending','failed')",
                        (image_id,)).fetchone()[0]
    done = conn.execute("SELECT COUNT(*) FROM tiles WHERE image_id=? AND status='printed'",
                        (image_id,)).fetchone()[0]
    if left == 0:
        conn.execute("UPDATE images SET status='complete', completed_at=COALESCE(completed_at, ?) "
                     "WHERE id=?", (now_iso(), image_id))
        return True
    conn.execute("UPDATE images SET status=?, completed_at=NULL WHERE id=?",
                 ("active" if done else "queued", image_id))
    return False


def _set_tile(conn, tile_id: int, status: str, printed_at: str | None = None) -> bool:
    with conn:
        row = conn.execute("SELECT image_id FROM tiles WHERE id=?", (tile_id,)).fetchone()
        if row is None:
            return False
        conn.execute("UPDATE tiles SET status=?, printed_at=? WHERE id=?", (status, printed_at, tile_id))
        if status in ("printed", "skipped"):
            conn.execute("DELETE FROM retry WHERE tile_id=?", (tile_id,))
        return _refresh_image(conn, row["image_id"])


def mark_printed(conn: sqlite3.Connection, tile_id: int) -> bool:
    completed = _set_tile(conn, tile_id, "printed", now_iso())
    if completed:
        prune_history(conn)
    return completed


def mark_failed(conn: sqlite3.Connection, tile_id: int) -> None:
    _set_tile(conn, tile_id, "failed")


def skip_tile(conn: sqlite3.Connection, tile_id: int) -> bool:
    completed = _set_tile(conn, tile_id, "skipped")
    if completed:
        prune_history(conn)
    return completed


def reprint_tile(conn: sqlite3.Connection, tile_id: int) -> None:
    _set_tile(conn, tile_id, "pending")


def log_job(conn: sqlite3.Connection, tile_id: int, started_at: str, finished_at: str,
            result: str, message: str) -> None:
    with conn:
        conn.execute("INSERT INTO jobs(tile_id, started_at, finished_at, result, message) "
                     "VALUES(?, ?, ?, ?, ?)", (tile_id, started_at, finished_at, result, message))


def prune_history(conn: sqlite3.Connection) -> None:
    keep = db.get_setting(conn, "history_images")
    old = conn.execute("SELECT id FROM images WHERE status='complete' "
                       "ORDER BY completed_at DESC, id DESC LIMIT -1 OFFSET ?", (keep,)).fetchall()
    for row in old:
        delete_image(conn, row["id"])
