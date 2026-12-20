import random

import pytest

from app import config, db, queue


def _statuses(conn, image_id):
    return [r["status"] for r in conn.execute(
        "SELECT status FROM tiles WHERE image_id=? ORDER BY row, col", (image_id,))]


def test_add_image_creates_tiles(conn, sample_image):
    image_id, dpi = queue.add_image(conn, sample_image(3000, 2000), "Sunset", 2, 3)
    img = conn.execute("SELECT * FROM images WHERE id=?", (image_id,)).fetchone()
    assert img["rows"] * img["cols"] == 6
    assert len(_statuses(conn, image_id)) == 6
    assert (config.images_dir() / img["filename"]).exists()
    assert dpi > 0


def test_add_image_low_dpi_reported(conn, sample_image):
    _, dpi = queue.add_image(conn, sample_image(300, 200), "Tiny", 2, 3)
    assert dpi < 150


def test_upload_rejects_non_image(conn, tmp_path):
    bad = tmp_path / "evil.jpg"
    bad.write_text("not an image")
    with pytest.raises(ValueError):
        queue.add_image(conn, bad, "Bad", 2, 3)
    assert conn.execute("SELECT COUNT(*) FROM images").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM tiles").fetchone()[0] == 0
    assert list(config.images_dir().iterdir()) == []


def test_upload_rejects_huge_image(conn, monkeypatch, sample_image):
    monkeypatch.setattr(queue, "MAX_PIXELS", 1000)
    with pytest.raises(ValueError, match="too large"):
        queue.add_image(conn, sample_image(100, 100), "Big", 2, 3)
    assert list(config.images_dir().iterdir()) == []


def test_next_tile_row_order(conn, sample_image):
    image_id, _ = queue.add_image(conn, sample_image(3000, 2000), "A", 2, 3)
    t = queue.next_tile(conn)
    assert (t["image_id"], t["row"], t["col"]) == (image_id, 0, 0)
    queue.mark_printed(conn, t["id"])
    t = queue.next_tile(conn)
    assert (t["row"], t["col"]) == (0, 1)


def test_next_tile_random_uses_rng(conn, sample_image):
    queue.add_image(conn, sample_image(3000, 2000), "A", 2, 3)
    db.set_setting(conn, "order_mode", "random")
    picks = {(queue.next_tile(conn, random.Random(s))["row"],
              queue.next_tile(conn, random.Random(s))["col"]) for s in range(20)}
    assert len(picks) > 1
    a = queue.next_tile(conn, random.Random(5))["id"]
    assert queue.next_tile(conn, random.Random(5))["id"] == a


def test_queue_order_one_image_at_a_time(conn, sample_image):
    first, _ = queue.add_image(conn, sample_image(3000, 2000), "A", 1, 2)
    second, _ = queue.add_image(conn, sample_image(3000, 2000, name="b.jpg"), "B", 1, 2)
    seen = []
    while (t := queue.next_tile(conn)) is not None:
        seen.append(t["image_id"])
        queue.mark_printed(conn, t["id"])
    assert seen == [first, first, second, second]


def test_mark_printed_completes_image(conn, sample_image):
    image_id, _ = queue.add_image(conn, sample_image(3000, 2000), "A", 1, 2)
    t1 = queue.next_tile(conn)
    assert queue.mark_printed(conn, t1["id"]) is False
    t2 = queue.next_tile(conn)
    assert queue.mark_printed(conn, t2["id"]) is True
    img = conn.execute("SELECT * FROM images WHERE id=?", (image_id,)).fetchone()
    assert img["status"] == "complete" and img["completed_at"]
    assert queue.current_image(conn) is None


def test_skip_and_reprint(conn, sample_image):
    image_id, _ = queue.add_image(conn, sample_image(3000, 2000), "A", 1, 2)
    t1 = queue.next_tile(conn)
    queue.skip_tile(conn, t1["id"])
    t2 = queue.next_tile(conn)
    assert t2["id"] != t1["id"]
    assert queue.mark_printed(conn, t2["id"]) is True  # skipped counts as done
    queue.reprint_tile(conn, t1["id"])
    assert queue.current_image(conn)["id"] == image_id
    assert queue.next_tile(conn)["id"] == t1["id"]


def test_failed_tile_goes_first(conn, sample_image):
    queue.add_image(conn, sample_image(3000, 2000), "A", 1, 3)
    tiles = [r["id"] for r in conn.execute("SELECT id FROM tiles ORDER BY row, col")]
    queue.mark_failed(conn, tiles[2])
    assert queue.next_tile(conn)["id"] == tiles[2]


def test_move_image(conn, sample_image):
    a, _ = queue.add_image(conn, sample_image(3000, 2000), "A", 1, 2)
    b, _ = queue.add_image(conn, sample_image(3000, 2000, name="b.jpg"), "B", 1, 2)
    queue.move_image(conn, b, "up")
    assert queue.current_image(conn)["id"] == b
    queue.move_image(conn, b, "up")  # already first: no-op
    assert queue.current_image(conn)["id"] == b
    queue.move_image(conn, b, "down")
    assert queue.current_image(conn)["id"] == a


def test_delete_image(conn, sample_image):
    a, _ = queue.add_image(conn, sample_image(3000, 2000), "A", 1, 2)
    fn = conn.execute("SELECT filename FROM images WHERE id=?", (a,)).fetchone()[0]
    queue.delete_image(conn, a)
    assert conn.execute("SELECT COUNT(*) FROM tiles").fetchone()[0] == 0
    assert not (config.images_dir() / fn).exists()


def test_prune_keeps_six(conn, sample_image):
    ids = []
    for i in range(8):
        image_id, _ = queue.add_image(conn, sample_image(300, 200, name=f"{i}.jpg"), str(i), 1, 1)
        t = queue.next_tile(conn)
        queue.log_job(conn, t["id"], "2026-01-01T00:00:00", "2026-01-01T00:01:00", "ok", "")
        queue.mark_printed(conn, t["id"])
        conn.execute("UPDATE images SET completed_at=? WHERE id=?", (f"2026-01-0{i + 1}T00:00:00", image_id))
        ids.append(image_id)
    queue.prune_history(conn)
    left = [r[0] for r in conn.execute("SELECT id FROM images ORDER BY id")]
    assert left == ids[2:]
    assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 6
    assert len(list(config.images_dir().iterdir())) == 6


def test_exif_orientation_applied(conn, tmp_path):
    # I4: phone photo stored landscape with Orientation=6 is really portrait
    from PIL import Image
    p = tmp_path / "phone.jpg"
    im = Image.new("RGB", (300, 200), (1, 2, 3))
    exif = im.getexif()
    exif[0x0112] = 6
    im.save(p, exif=exif)
    image_id, _ = queue.add_image(conn, p, "Phone", 1, 1)
    fn = conn.execute("SELECT filename FROM images WHERE id=?", (image_id,)).fetchone()[0]
    with Image.open(config.images_dir() / fn) as stored:
        assert stored.size == (200, 300)


def test_pattern_width_locked_at_upload(conn, sample_image):
    # I2
    image_id, _ = queue.add_image(conn, sample_image(3000, 2000), "A", 2, 3)
    db.set_setting(conn, "pattern_width_mm", 12.0)
    img = conn.execute("SELECT * FROM images WHERE id=?", (image_id,)).fetchone()
    assert img["pattern_mm"] == 8.0 and img["margin_mm"] is None


# --- editing an image before it prints ---

def test_update_image_regenerates_tiles(conn, sample_image):
    image_id, _ = queue.add_image(conn, sample_image(3000, 2000), "Old", 2, 3)
    dpi = queue.update_image(conn, image_id, "New", 1, 2, 10.0)
    img = conn.execute("SELECT * FROM images WHERE id=?", (image_id,)).fetchone()
    assert img["title"] == "New" and img["pattern_mm"] == 10.0
    assert img["rows"] * img["cols"] == 2
    assert conn.execute("SELECT COUNT(*) FROM tiles WHERE image_id=?", (image_id,)).fetchone()[0] == 2
    assert dpi > 0


def test_update_image_refused_after_print(conn, sample_image):
    image_id, _ = queue.add_image(conn, sample_image(3000, 2000), "A", 2, 3)
    queue.mark_printed(conn, queue.next_tile(conn)["id"])
    assert not queue.can_edit(conn, image_id)
    with pytest.raises(ValueError, match="printed"):
        queue.update_image(conn, image_id, "B", 1, 1, 8.0)
    assert conn.execute("SELECT title FROM images WHERE id=?", (image_id,)).fetchone()[0] == "A"


def test_update_image_resets_failures_and_retry(conn, sample_image):
    image_id, _ = queue.add_image(conn, sample_image(3000, 2000), "A", 1, 2)
    t = queue.next_tile(conn)
    queue.log_job(conn, t["id"], "s", "f", "error", "printer off")
    queue.mark_failed(conn, t["id"])
    conn.execute("INSERT INTO retry(id, tile_id, deadline, next_attempt) VALUES(1, ?, 'x', 'y')", (t["id"],))
    conn.execute("UPDATE images SET margin_mm=4 WHERE id=?", (image_id,))
    conn.commit()
    assert queue.can_edit(conn, image_id)
    queue.update_image(conn, image_id, "A", 1, 3, 8.0)
    assert conn.execute("SELECT COUNT(*) FROM retry").fetchone()[0] == 0
    assert conn.execute("SELECT margin_mm FROM images WHERE id=?", (image_id,)).fetchone()[0] is None
    assert {r[0] for r in conn.execute("SELECT status FROM tiles WHERE image_id=?", (image_id,))} == {"pending"}


def test_update_image_validates(conn, sample_image):
    image_id, _ = queue.add_image(conn, sample_image(3000, 2000), "A", 2, 3)
    with pytest.raises(ValueError):
        queue.update_image(conn, image_id, "A", 0, 3, 8.0)
    with pytest.raises(ValueError):
        queue.update_image(conn, image_id, "A", 2, 3, 100.0)
    with pytest.raises(ValueError):
        queue.update_image(conn, image_id, "", 2, 3, 8.0)
