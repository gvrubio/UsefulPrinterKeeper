import os
from pathlib import Path


# Read lazily so tests (and the CLI) can point DATA_DIR elsewhere.
def data_dir() -> Path:
    return Path(os.environ.get("DATA_DIR", "/data"))


def images_dir() -> Path:
    return data_dir() / "images"


def thumbs_dir() -> Path:
    return data_dir() / "thumbs"


def db_path() -> Path:
    return data_dir() / "upk.sqlite3"


DEFAULTS = {
    "timezone": None,
    "printer_uri": "",
    "schedule": [{"day": 0, "time": "10:00"}, {"day": 3, "time": "10:00"}],  # 0 = Monday
    "order_mode": "row",  # "row" | "random"
    "pattern_width_mm": 8.0,
    "fallback_margin_mm": 3.0,
    "min_dpi": 150,
    "default_rows": 2,
    "default_cols": 3,
    "telegram_token": "",
    "telegram_chat_id": "",
    "history_images": 6,
    "retry_interval_min": 15,
    "retry_window_h": 6,
}
