"""Bounded local diagnostics shared by UI and background services."""

import threading
import time
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
LOG_PATH = BASE_DIR / "SurfaceBatteryWidgetV10.log"
DIARY_DIR = BASE_DIR / "power-diary"
MAX_LOG_BYTES = 2 * 1024 * 1024
MAX_DIARY_BYTES = 8 * 1024 * 1024
_log_lock = threading.Lock()


def rotate_file(path: Path, max_bytes: int) -> None:
    if not path.exists() or path.stat().st_size < max_bytes:
        return
    backup = path.with_name(path.name + ".1")
    backup.unlink(missing_ok=True)
    path.replace(backup)


def log(message: str) -> None:
    try:
        with _log_lock:
            rotate_file(LOG_PATH, MAX_LOG_BYTES)
            with LOG_PATH.open("a", encoding="utf-8") as f:
                f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {message}\n")
    except Exception:
        pass
