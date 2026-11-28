"""SQLite thermal history — 15-minute samples, 30-day retention."""

from __future__ import annotations

import sqlite3
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable

# Defaults
DB_PATH = Path(__file__).resolve().parent / "data" / "metrics.db"
SAMPLE_INTERVAL_SEC = 15 * 60  # 15 minutes
RETENTION_DAYS = 30

_lock = threading.Lock()
_collector_started = False


def _connect(db_path: Path = DB_PATH) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=10, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


def init_db(db_path: Path = DB_PATH) -> None:
    with _lock:
        conn = _connect(db_path)
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS temperature_samples (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts INTEGER NOT NULL,
                    temperature REAL,
                    cpu_percent REAL,
                    frequency_mhz REAL,
                    throttled_raw TEXT
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_temp_samples_ts "
                "ON temperature_samples(ts)"
            )
            conn.commit()
        finally:
            conn.close()


def record_sample(
    temperature: float | None,
    cpu_percent: float | None = None,
    frequency_mhz: float | None = None,
    throttled_raw: str | None = None,
    ts: int | None = None,
    db_path: Path = DB_PATH,
) -> dict:
    """Insert one sample. Returns the stored row as a dict."""
    when = int(ts if ts is not None else time.time())
    with _lock:
        conn = _connect(db_path)
        try:
            cur = conn.execute(
                """
                INSERT INTO temperature_samples
                    (ts, temperature, cpu_percent, frequency_mhz, throttled_raw)
                VALUES (?, ?, ?, ?, ?)
                """,
                (when, temperature, cpu_percent, frequency_mhz, throttled_raw),
            )
            conn.commit()
            row_id = cur.lastrowid
        finally:
            conn.close()
    return {
        "id": row_id,
        "ts": when,
        "timestamp": datetime.fromtimestamp(when).strftime("%Y-%m-%d %H:%M:%S"),
        "temperature": temperature,
        "cpu_percent": cpu_percent,
        "frequency_mhz": frequency_mhz,
        "throttled_raw": throttled_raw,
    }


def purge_old(retention_days: int = RETENTION_DAYS, db_path: Path = DB_PATH) -> int:
    """Delete samples older than retention window. Returns rows deleted."""
    cutoff = int(time.time()) - retention_days * 86400
    with _lock:
        conn = _connect(db_path)
        try:
            cur = conn.execute(
                "DELETE FROM temperature_samples WHERE ts < ?", (cutoff,)
            )
            conn.commit()
            return cur.rowcount or 0
        finally:
            conn.close()


def get_samples(
    days: float = RETENTION_DAYS,
    since_ts: int | None = None,
    until_ts: int | None = None,
    db_path: Path = DB_PATH,
) -> list[dict]:
    """Return samples newest-last (chronological) for charting."""
    now = int(time.time())
    start = since_ts if since_ts is not None else now - int(days * 86400)
    end = until_ts if until_ts is not None else now + 60

    with _lock:
        conn = _connect(db_path)
        try:
            rows = conn.execute(
                """
                SELECT id, ts, temperature, cpu_percent, frequency_mhz, throttled_raw
                FROM temperature_samples
                WHERE ts >= ? AND ts <= ?
                ORDER BY ts ASC
                """,
                (start, end),
            ).fetchall()
        finally:
            conn.close()

    out = []
    for r in rows:
        out.append(
            {
                "id": r["id"],
                "ts": r["ts"],
                "timestamp": datetime.fromtimestamp(r["ts"]).strftime(
                    "%Y-%m-%d %H:%M:%S"
                ),
                "temperature": r["temperature"],
                "cpu_percent": r["cpu_percent"],
                "frequency_mhz": r["frequency_mhz"],
                "throttled_raw": r["throttled_raw"],
            }
        )
    return out


def get_summary(days: float = RETENTION_DAYS, db_path: Path = DB_PATH) -> dict:
    """Min/max/avg/count over the window (non-null temperatures only)."""
    samples = get_samples(days=days, db_path=db_path)
    temps = [s["temperature"] for s in samples if s["temperature"] is not None]
    if not temps:
        return {
            "count": 0,
            "min": None,
            "max": None,
            "avg": None,
            "latest": None,
            "oldest_ts": None,
            "newest_ts": None,
            "days_requested": days,
        }
    return {
        "count": len(temps),
        "min": round(min(temps), 1),
        "max": round(max(temps), 1),
        "avg": round(sum(temps) / len(temps), 1),
        "latest": round(temps[-1], 1),
        "oldest_ts": samples[0]["ts"] if samples else None,
        "newest_ts": samples[-1]["ts"] if samples else None,
        "days_requested": days,
    }


def collect_once(
    get_temp: Callable[[], float | None],
    get_cpu: Callable[[], tuple[float | None, float | None]] | None = None,
    get_throttle_raw: Callable[[], str | None] | None = None,
    db_path: Path = DB_PATH,
    retention_days: int = RETENTION_DAYS,
) -> dict:
    """
    Take one sample via provided callables, store it, purge old rows.

    get_cpu should return (cpu_percent, frequency_mhz).
    """
    init_db(db_path)
    temperature = get_temp()
    cpu_percent = frequency_mhz = None
    if get_cpu is not None:
        try:
            cpu_percent, frequency_mhz = get_cpu()
        except Exception:
            pass
    throttled_raw = None
    if get_throttle_raw is not None:
        try:
            throttled_raw = get_throttle_raw()
        except Exception:
            pass

    sample = record_sample(
        temperature=temperature,
        cpu_percent=cpu_percent,
        frequency_mhz=frequency_mhz,
        throttled_raw=throttled_raw,
        db_path=db_path,
    )
    deleted = purge_old(retention_days=retention_days, db_path=db_path)
    sample["purged"] = deleted
    return sample


def start_collector(
    get_temp: Callable[[], float | None],
    get_cpu: Callable[[], tuple[float | None, float | None]] | None = None,
    get_throttle_raw: Callable[[], str | None] | None = None,
    interval_sec: int = SAMPLE_INTERVAL_SEC,
    retention_days: int = RETENTION_DAYS,
    db_path: Path = DB_PATH,
    collect_immediately: bool = True,
) -> None:
    """
    Daemon thread: sample every interval_sec. Safe to call once per process.
    """
    global _collector_started
    if _collector_started:
        return
    _collector_started = True
    init_db(db_path)

    def _loop() -> None:
        if collect_immediately:
            try:
                collect_once(
                    get_temp=get_temp,
                    get_cpu=get_cpu,
                    get_throttle_raw=get_throttle_raw,
                    db_path=db_path,
                    retention_days=retention_days,
                )
            except Exception as exc:
                print(f"[history] initial sample failed: {exc}", flush=True)

        while True:
            time.sleep(interval_sec)
            try:
                collect_once(
                    get_temp=get_temp,
                    get_cpu=get_cpu,
                    get_throttle_raw=get_throttle_raw,
                    db_path=db_path,
                    retention_days=retention_days,
                )
            except Exception as exc:
                print(f"[history] sample failed: {exc}", flush=True)

    t = threading.Thread(target=_loop, name="temp-collector", daemon=True)
    t.start()
