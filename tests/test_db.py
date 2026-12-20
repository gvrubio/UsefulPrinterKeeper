from app import db


def test_schema_created(conn):
    names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"settings", "user", "images", "tiles", "jobs", "retry"} <= names


def test_setting_default(conn):
    assert db.get_setting(conn, "pattern_width_mm") == 8.0


def test_setting_roundtrip(conn):
    sched = [{"day": 1, "time": "09:30"}]
    db.set_setting(conn, "schedule", sched)
    assert db.get_setting(conn, "schedule") == sched
