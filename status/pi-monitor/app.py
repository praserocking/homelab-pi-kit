#!/usr/bin/env python3
"""pi-monitor — Raspberry Pi homelab status API + dashboard."""

from __future__ import annotations

import os
import re
import time
import platform
import subprocess
import threading
from datetime import datetime
from pathlib import Path

import psutil
import requests
from flask import Flask, jsonify, render_template, request

import history as temp_history

app = Flask(__name__)

# ── Config (override with env; see config.example.env) ─────────────────────────

LAN_URL = os.environ.get("PI_LAN_URL", "http://pi.local").rstrip("/")
MONITOR_PORT = int(os.environ.get("PI_MONITOR_PORT", "8080"))

KEY_SERVICES = [
    {"id": "plex", "unit": "plexmediaserver", "label": "Plex", "url": f"{LAN_URL}:32400/web", "critical": True},
    {"id": "samba", "unit": "smbd", "label": "Samba", "url": None, "critical": True},
    {"id": "pihole", "unit": "pihole-FTL", "label": "Pi-hole", "url": f"{LAN_URL}/admin", "critical": True},
    {"id": "dnscrypt", "unit": "dnscrypt-proxy", "label": "dnscrypt-proxy", "url": None, "critical": True},
    {"id": "transmission", "unit": "transmission-daemon", "label": "Transmission", "url": f"{LAN_URL}:9091", "critical": True},
    {"id": "ssh", "unit": "ssh", "label": "SSH", "url": None, "critical": True},
    {"id": "wayvnc", "unit": "wayvnc", "label": "WayVNC", "url": None, "critical": False},
    {"id": "pi_monitor", "unit": "pi-monitor", "label": "pi-monitor", "url": f"{LAN_URL}:{MONITOR_PORT}", "critical": False},
]

WATCHED_DISKS = [
    {"path": "/", "label": "Root (microSD)", "role": "OS, packages, app data", "warn": 80, "crit": 90},
    {"path": os.environ.get("PI_MEDIA_MOUNT", "/mnt/media"), "label": "Media disk", "role": "Plex / media library", "warn": 80, "crit": 90},
    {"path": os.environ.get("PI_BULK_MOUNT", "/mnt/bulk"), "label": "Bulk disk", "role": "shares / downloads", "warn": 80, "crit": 90},
]

TEMP_WARN = 70.0
TEMP_CRIT = 80.0
SWAP_WARN = 50.0
LOAD_WARN_PER_CORE = 1.5  # warn if 1m load > cores * this

MAINTENANCE_LOG = Path(os.environ.get("MAINTENANCE_LOG", str(Path.home() / "pi_maintenance.log")))
PRIMARY_IFACE = "eth0"

# Cache TTLs (seconds) — keep dashboard snappy without hammering the Pi
STATS_CACHE_TTL = 2.5
PROCESS_CACHE_TTL = 30.0
MAINT_CACHE_TTL = 60.0
SYSTEM_CACHE_TTL = 300.0

# Network rate samples (bytes, timestamp)
_net_prev = None
_cache_lock = threading.Lock()
_stats_cache: dict = {"t": 0.0, "data": None}
_proc_cache: dict = {"t": 0.0, "data": []}
_maint_cache: dict = {"t": 0.0, "data": None}
_system_cache: dict = {"t": 0.0, "data": None}

# Prime non-blocking CPU counters at import
psutil.cpu_percent(interval=None)


# ── Helpers ───────────────────────────────────────────────────────────────────

def _run(cmd: list[str], timeout: float = 2.0) -> str:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return (r.stdout or "").strip()
    except Exception:
        return ""


def get_cpu_temp() -> float | None:
    out = _run(["vcgencmd", "measure_temp"])
    m = re.search(r"temp=([\d.]+)", out)
    return float(m.group(1)) if m else None


def get_throttled() -> dict:
    """Decode vcgencmd get_throttled bitfield."""
    out = _run(["vcgencmd", "get_throttled"])
    m = re.search(r"0x([0-9a-fA-F]+)", out)
    raw = int(m.group(1), 16) if m else 0
    # bit meanings (current | sticky/history)
    flags = {
        "undervoltage_now": bool(raw & (1 << 0)),
        "freq_capped_now": bool(raw & (1 << 1)),
        "throttled_now": bool(raw & (1 << 2)),
        "soft_temp_limit_now": bool(raw & (1 << 3)),
        "undervoltage_ever": bool(raw & (1 << 16)),
        "freq_capped_ever": bool(raw & (1 << 17)),
        "throttled_ever": bool(raw & (1 << 18)),
        "soft_temp_limit_ever": bool(raw & (1 << 19)),
        "raw": f"0x{raw:x}",
        "ok": raw == 0,
    }
    return flags


def get_service_status(unit: str) -> bool:
    try:
        r = subprocess.run(
            ["systemctl", "is-active", unit],
            capture_output=True, text=True, timeout=2,
        )
        return r.stdout.strip() == "active"
    except Exception:
        return False


def get_services_active_map(units: list[str]) -> dict[str, bool]:
    """One systemctl call for all units (much cheaper than N separate calls)."""
    if not units:
        return {}
    try:
        r = subprocess.run(
            ["systemctl", "is-active", "--", *units],
            capture_output=True, text=True, timeout=3,
        )
        # systemctl prints one line per unit even when exit status is non-zero
        lines = (r.stdout or "").strip().splitlines()
        result = {}
        for i, unit in enumerate(units):
            state = lines[i].strip() if i < len(lines) else ""
            result[unit] = state == "active"
        return result
    except Exception:
        return {u: get_service_status(u) for u in units}


def bytes_to_gb(n: int) -> float:
    return round(n / (1024 ** 3), 1)


def bytes_to_mb(n: int) -> float:
    return round(n / (1024 ** 2), 1)


def get_disk(path: str, label: str = "", role: str = "", warn: int = 80, crit: int = 90) -> dict | None:
    try:
        u = psutil.disk_usage(path)
        pct = u.percent
        if pct >= crit:
            level = "critical"
        elif pct >= warn:
            level = "warning"
        else:
            level = "ok"
        return {
            "path": path,
            "label": label or path,
            "role": role,
            "total_gb": bytes_to_gb(u.total),
            "used_gb": bytes_to_gb(u.used),
            "free_gb": bytes_to_gb(u.free),
            "percent": pct,
            "mounted": True,
            "level": level,
        }
    except Exception:
        return {
            "path": path,
            "label": label or path,
            "role": role,
            "total_gb": 0,
            "used_gb": 0,
            "free_gb": 0,
            "percent": 0,
            "mounted": False,
            "level": "critical",
        }


def get_watched_disks() -> list[dict]:
    return [get_disk(**spec) for spec in WATCHED_DISKS]


def get_all_partitions() -> list[dict]:
    out = []
    seen = set()
    for part in psutil.disk_partitions(all=False):
        if "loop" in part.device or "snap" in part.mountpoint:
            continue
        if part.mountpoint in seen:
            continue
        seen.add(part.mountpoint)
        d = get_disk(part.mountpoint)
        if d and d["total_gb"] > 0:
            d["device"] = part.device
            d["fstype"] = part.fstype
            out.append(d)
    return out


def get_memory() -> dict:
    mem = psutil.virtual_memory()
    swap = psutil.swap_memory()
    return {
        "total_mb": int(mem.total // (1024 ** 2)),
        "used_mb": int(mem.used // (1024 ** 2)),
        "available_mb": int(mem.available // (1024 ** 2)),
        "percent": mem.percent,
        "swap_total_mb": int(swap.total // (1024 ** 2)),
        "swap_used_mb": int(swap.used // (1024 ** 2)),
        "swap_percent": swap.percent,
    }


def get_network() -> dict:
    global _net_prev
    counters = psutil.net_io_counters(pernic=True)
    total = psutil.net_io_counters()
    now = time.time()

    send_rate = recv_rate = 0.0
    if _net_prev is not None:
        dt = max(now - _net_prev["t"], 0.001)
        send_rate = (total.bytes_sent - _net_prev["sent"]) / dt
        recv_rate = (total.bytes_recv - _net_prev["recv"]) / dt
    _net_prev = {"t": now, "sent": total.bytes_sent, "recv": total.bytes_recv}

    interfaces = {}
    try:
        import netifaces
        for iface in netifaces.interfaces():
            try:
                addrs = netifaces.ifaddresses(iface)
                if netifaces.AF_INET not in addrs:
                    continue
                info = {
                    "ip": addrs[netifaces.AF_INET][0].get("addr"),
                    "netmask": addrs[netifaces.AF_INET][0].get("netmask"),
                    "mac": None,
                    "is_up": True,
                    "is_primary": iface == PRIMARY_IFACE,
                }
                if netifaces.AF_LINK in addrs:
                    info["mac"] = addrs[netifaces.AF_LINK][0].get("addr")
                # per-iface stats
                if iface in counters:
                    c = counters[iface]
                    info["bytes_sent"] = c.bytes_sent
                    info["bytes_recv"] = c.bytes_recv
                # link state via /sys
                oper = Path(f"/sys/class/net/{iface}/operstate")
                if oper.exists():
                    info["is_up"] = oper.read_text().strip() == "up"
                interfaces[iface] = info
            except Exception:
                continue
    except ImportError:
        # fallback without netifaces
        addrs = psutil.net_if_addrs()
        stats = psutil.net_if_stats()
        for iface, alist in addrs.items():
            ipv4 = next((a for a in alist if a.family.name == "AF_INET"), None)
            if not ipv4:
                continue
            mac = next((a for a in alist if a.family.name == "AF_PACKET"), None)
            st = stats.get(iface)
            interfaces[iface] = {
                "ip": ipv4.address,
                "netmask": ipv4.netmask,
                "mac": mac.address if mac else None,
                "is_up": st.isup if st else True,
                "is_primary": iface == PRIMARY_IFACE,
            }

    return {
        "bytes_sent_mb": bytes_to_mb(total.bytes_sent),
        "bytes_recv_mb": bytes_to_mb(total.bytes_recv),
        "send_rate_bps": max(0.0, send_rate),
        "recv_rate_bps": max(0.0, recv_rate),
        "interfaces": interfaces,
        "primary": interfaces.get(PRIMARY_IFACE),
    }


def _pihole_api_get(path: str, timeout: float = 2.0) -> dict | None:
    """GET a Pi-hole v6 API path; returns parsed JSON or None."""
    try:
        r = requests.get(f"http://127.0.0.1{path}", timeout=timeout)
        if r.status_code != 200:
            return None
        data = r.json()
        if isinstance(data, dict) and "error" in data:
            return None
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def get_pihole_stats() -> dict | None:
    """
    Pi-hole v6 REST API (replaces retired /admin/api.php?summaryRaw).
    Keeps the same field names the dashboard already renders.
    """
    summary = _pihole_api_get("/api/stats/summary")
    if not summary:
        return None

    queries = summary.get("queries") or {}
    clients = summary.get("clients") or {}
    gravity = summary.get("gravity") or {}

    blocking = _pihole_api_get("/api/dns/blocking") or {}
    blocking_state = blocking.get("blocking", "unknown")
    enabled = blocking_state == "enabled"

    # Optional version metadata (non-fatal if missing)
    versions = {"core": None, "web": None, "ftl": None}
    ver = _pihole_api_get("/api/info/version") or {}
    ver_block = ver.get("version") or {}
    for key in ("core", "web", "ftl"):
        local = (ver_block.get(key) or {}).get("local") or {}
        versions[key] = local.get("version")

    gravity_ts = gravity.get("last_update")
    gravity_iso = None
    if isinstance(gravity_ts, (int, float)) and gravity_ts > 0:
        try:
            gravity_iso = datetime.fromtimestamp(gravity_ts).strftime("%Y-%m-%d %H:%M:%S")
        except (OverflowError, OSError, ValueError):
            gravity_iso = None

    return {
        "status": blocking_state,
        "enabled": enabled,
        "domains_blocked": gravity.get("domains_being_blocked", 0),
        "queries_today": queries.get("total", 0),
        "ads_blocked_today": queries.get("blocked", 0),
        "ads_percentage_today": round(float(queries.get("percent_blocked", 0) or 0), 1),
        "unique_clients": clients.get("active", clients.get("total", 0)),
        "clients_total": clients.get("total", 0),
        "queries_cached": queries.get("cached", 0),
        "queries_forwarded": queries.get("forwarded", 0),
        "unique_domains": queries.get("unique_domains", 0),
        "gravity": {
            "file_exists": True,
            "absolute": gravity_ts or 0,
            "last_update": gravity_iso,
        },
        "versions": versions,
        "api": "v6",
    }


def get_services() -> list[dict]:
    units = [svc["unit"] for svc in KEY_SERVICES]
    active_map = get_services_active_map(units)
    result = []
    for svc in KEY_SERVICES:
        active = active_map.get(svc["unit"], False)
        result.append({
            "id": svc["id"],
            "unit": svc["unit"],
            "label": svc["label"],
            "url": svc["url"],
            "critical": svc["critical"],
            "active": active,
            "level": "ok" if active else ("critical" if svc["critical"] else "warning"),
        })
    return result


def get_top_processes(n: int = 8) -> list[dict]:
    """
    Snapshot top processes via a single `ps` call — no sampling sleep,
    no walk of every process twice.
    """
    out = _run(
        ["ps", "-eo", "pid,pcpu,pmem,user:24,comm", "--sort=-pcpu", "--no-headers"],
        timeout=2.0,
    )
    rows = []
    for line in out.splitlines():
        parts = line.split(None, 4)
        if len(parts) < 5:
            continue
        try:
            pid = int(parts[0])
            cpu = float(parts[1])
            mem = float(parts[2])
        except ValueError:
            continue
        rows.append({
            "pid": pid,
            "name": parts[4],
            "username": parts[3],
            "cpu_percent": round(cpu, 1),
            "memory_percent": round(mem, 1),
            "create_time": "—",
        })
        if len(rows) >= n:
            break
    return rows


def get_top_processes_cached(n: int = 8) -> list[dict]:
    now = time.time()
    with _cache_lock:
        if _proc_cache["data"] and (now - _proc_cache["t"]) < PROCESS_CACHE_TTL:
            return _proc_cache["data"]
    rows = get_top_processes(n)
    with _cache_lock:
        _proc_cache["t"] = time.time()
        _proc_cache["data"] = rows
    return rows


def get_maintenance_summary() -> dict:
    """Last lines / status from daily cleanup log."""
    result = {
        "log_exists": MAINTENANCE_LOG.exists(),
        "last_completed": None,
        "last_lines": [],
        "age_hours": None,
        "ok": None,
    }
    if not MAINTENANCE_LOG.exists():
        return result
    try:
        text = MAINTENANCE_LOG.read_text(errors="replace")
        lines = [ln for ln in text.splitlines() if ln.strip()]
        result["last_lines"] = lines[-12:]
        # find last completed marker
        for ln in reversed(lines):
            if "Maintenance completed" in ln or "=== Maintenance" in ln:
                result["last_completed"] = ln
                break
        # last timestamp in log
        ts = None
        for ln in reversed(lines):
            m = re.search(r"\[(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\]", ln)
            if m:
                ts = datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S")
                break
        if ts:
            age = (datetime.now() - ts).total_seconds() / 3600.0
            result["age_hours"] = round(age, 1)
            result["last_run_at"] = ts.strftime("%Y-%m-%d %H:%M:%S")
            result["ok"] = age < 36  # daily cron; warn if > ~1.5 days
        result["had_warnings"] = any("WARN" in ln or "warn" in ln for ln in lines[-40:])
    except Exception:
        pass
    return result


def get_maintenance_summary_cached() -> dict:
    now = time.time()
    with _cache_lock:
        if _maint_cache["data"] is not None and (now - _maint_cache["t"]) < MAINT_CACHE_TTL:
            return _maint_cache["data"]
    data = get_maintenance_summary()
    with _cache_lock:
        _maint_cache["t"] = time.time()
        _maint_cache["data"] = data
    return data


def get_system_info() -> dict:
    pretty = platform.platform()
    try:
        with open("/etc/os-release") as f:
            for line in f:
                if line.startswith("PRETTY_NAME="):
                    pretty = line.split("=", 1)[1].strip().strip('"')
                    break
    except Exception:
        pass
    return {
        "hostname": os.uname().nodename,
        "kernel": os.uname().release,
        "architecture": os.uname().machine,
        "os": pretty,
        "platform": platform.platform(),
    }


def get_system_info_cached() -> dict:
    now = time.time()
    with _cache_lock:
        if _system_cache["data"] is not None and (now - _system_cache["t"]) < SYSTEM_CACHE_TTL:
            return _system_cache["data"]
    data = get_system_info()
    with _cache_lock:
        _system_cache["t"] = time.time()
        _system_cache["data"] = data
    return data


def compute_health(payload: dict) -> dict:
    """Overall health for a quick glance."""
    issues = []  # list of {level, message}
    temp = payload["cpu"]["temperature"]
    if temp is not None:
        if temp >= TEMP_CRIT:
            issues.append({"level": "critical", "message": f"CPU temperature critical ({temp:.0f}°C)"})
        elif temp >= TEMP_WARN:
            issues.append({"level": "warning", "message": f"CPU temperature elevated ({temp:.0f}°C)"})

    thr = payload["throttled"]
    if thr.get("throttled_now") or thr.get("undervoltage_now") or thr.get("freq_capped_now"):
        issues.append({"level": "critical", "message": "Power/thermal throttling active now"})
    elif thr.get("throttled_ever") or thr.get("undervoltage_ever"):
        issues.append({"level": "warning", "message": "Throttling/undervoltage seen since boot"})

    for d in payload["disks"]:
        if not d["mounted"]:
            issues.append({"level": "critical", "message": f"{d['label']} not mounted"})
        elif d["level"] == "critical":
            issues.append({"level": "critical", "message": f"{d['label']} almost full ({d['percent']:.0f}%)"})
        elif d["level"] == "warning":
            issues.append({"level": "warning", "message": f"{d['label']} filling up ({d['percent']:.0f}%)"})

    for s in payload["services"]:
        if not s["active"]:
            lvl = "critical" if s["critical"] else "warning"
            issues.append({"level": lvl, "message": f"{s['label']} is down"})

    mem = payload["memory"]
    if mem["swap_percent"] >= SWAP_WARN and mem["swap_total_mb"] > 0:
        issues.append({"level": "warning", "message": f"Swap in use ({mem['swap_percent']:.0f}%)"})
    if mem["percent"] >= 90:
        issues.append({"level": "critical", "message": f"Memory critically high ({mem['percent']:.0f}%)"})
    elif mem["percent"] >= 80:
        issues.append({"level": "warning", "message": f"Memory high ({mem['percent']:.0f}%)"})

    cores = max(payload["cpu"]["cores"] or 1, 1)
    load1 = payload["load_avg"][0]
    if load1 > cores * LOAD_WARN_PER_CORE:
        issues.append({"level": "warning", "message": f"High load average ({load1:.2f} on {cores} cores)"})

    ph = payload.get("pihole")
    if ph is not None and not ph.get("enabled"):
        issues.append({"level": "warning", "message": "Pi-hole blocking is disabled"})

    maint = payload.get("maintenance") or {}
    if maint.get("ok") is False:
        issues.append({"level": "warning", "message": "Daily maintenance log looks stale"})

    net = payload.get("network") or {}
    primary = net.get("primary")
    if primary is not None and not primary.get("is_up"):
        issues.append({"level": "critical", "message": f"{PRIMARY_IFACE} is down"})

    # overall
    if any(i["level"] == "critical" for i in issues):
        status = "critical"
        summary = "Needs attention"
    elif any(i["level"] == "warning" for i in issues):
        status = "warning"
        summary = "Degraded"
    else:
        status = "healthy"
        summary = "All good"

    return {
        "status": status,
        "summary": summary,
        "issues": issues,
        "issue_count": len(issues),
    }


def build_stats() -> dict:
    freq = psutil.cpu_freq()
    # Non-blocking: uses counters since previous call (primed at import / last poll)
    cpu_pct = psutil.cpu_percent(interval=None)
    temp = get_cpu_temp()
    cores = psutil.cpu_count() or 4

    payload = {
        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "uptime_seconds": int(time.time() - psutil.boot_time()),
        "cpu": {
            "percent": round(cpu_pct, 1),
            "temperature": temp,
            "frequency_mhz": round(freq.current, 0) if freq else 0,
            "freq_min": round(freq.min, 0) if freq else 0,
            "freq_max": round(freq.max, 0) if freq else 0,
            "cores": cores,
        },
        "load_avg": list(os.getloadavg()),
        "memory": get_memory(),
        "disks": get_watched_disks(),
        "partitions": get_all_partitions(),
        "network": get_network(),
        "services": get_services(),
        "pihole": get_pihole_stats(),
        "throttled": get_throttled(),
        "processes": get_top_processes_cached(),
        "system": get_system_info_cached(),
        "maintenance": get_maintenance_summary_cached(),
        "links": [
            {"label": "Pi-hole", "url": f"{LAN_URL}/admin"},
            {"label": "Plex", "url": f"{LAN_URL}:32400/web"},
            {"label": "Transmission", "url": f"{LAN_URL}:9091"},
            {"label": "Thermal history", "url": "/thermal"},
            {"label": "This dashboard", "url": f"{LAN_URL}:{MONITOR_PORT}"},
        ],
        "thresholds": {
            "temp_warn": TEMP_WARN,
            "temp_crit": TEMP_CRIT,
            "disk_warn": 80,
            "disk_crit": 90,
        },
    }
    payload["health"] = compute_health(payload)
    return payload


def get_stats_cached() -> dict:
    """Return full stats, reusing a snapshot for STATS_CACHE_TTL seconds."""
    now = time.time()
    with _cache_lock:
        data = _stats_cache["data"]
        if data is not None and (now - _stats_cache["t"]) < STATS_CACHE_TTL:
            return data
    built = build_stats()
    with _cache_lock:
        _stats_cache["t"] = time.time()
        _stats_cache["data"] = built
    return built


def _primary_iface_up() -> dict:
    """Minimal primary NIC state for health checks (no rate accounting)."""
    oper = Path(f"/sys/class/net/{PRIMARY_IFACE}/operstate")
    is_up = True
    if oper.exists():
        try:
            is_up = oper.read_text().strip() == "up"
        except Exception:
            pass
    else:
        st = psutil.net_if_stats().get(PRIMARY_IFACE)
        is_up = st.isup if st else True
    return {"ip": None, "is_up": is_up}


def build_health_light() -> dict:
    """
    Cheap health snapshot for /api/health — no process list, no partition
    walk, no Pi-hole summary API, no full network counters.
    """
    temp = get_cpu_temp()
    cores = psutil.cpu_count() or 4
    payload = {
        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "cpu": {
            "percent": round(psutil.cpu_percent(interval=None), 1),
            "temperature": temp,
            "cores": cores,
        },
        "load_avg": list(os.getloadavg()),
        "memory": get_memory(),
        "disks": get_watched_disks(),
        "services": get_services(),
        "throttled": get_throttled(),
        "pihole": None,  # skip HTTP to Pi-hole for light checks
        "maintenance": get_maintenance_summary_cached(),
        "network": {"primary": _primary_iface_up()},
    }
    h = compute_health(payload)
    return {
        "status": h["status"],
        "summary": h["summary"],
        "issues": h["issues"],
        "timestamp": payload["timestamp"],
    }


def _collector_cpu() -> tuple[float | None, float | None]:
    """Lightweight CPU snapshot for history samples (no blocking sleep)."""
    pct = psutil.cpu_percent(interval=None)
    freq = psutil.cpu_freq()
    mhz = round(freq.current, 0) if freq else None
    return (round(pct, 1) if pct is not None else None, mhz)


def _collector_throttle_raw() -> str | None:
    return get_throttled().get("raw")


def start_temp_collector() -> None:
    """Start the 15-minute temperature logging agent (idempotent)."""
    temp_history.start_collector(
        get_temp=get_cpu_temp,
        get_cpu=_collector_cpu,
        get_throttle_raw=_collector_throttle_raw,
        interval_sec=temp_history.SAMPLE_INTERVAL_SEC,
        retention_days=temp_history.RETENTION_DAYS,
        collect_immediately=True,
    )


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/thermal")
def thermal_page():
    """Historical thermal (CPU temperature) graph — 30-day SQLite store."""
    return render_template("thermal.html")


@app.route("/api/stats")
def stats():
    return jsonify(get_stats_cached())


@app.route("/api/health")
def health():
    """Lightweight health endpoint for scripts / uptime checks."""
    data = build_health_light()
    code = 200 if data["status"] == "healthy" else (503 if data["status"] == "critical" else 200)
    return jsonify(data), code


@app.route("/api/thermal-history")
def thermal_history():
    """
    Thermal samples for graphing (CPU temperature over time).

    Query params:
      days  — lookback window (default 7, max 30)
    """
    try:
        days = float(request.args.get("days", 7))
    except (TypeError, ValueError):
        days = 7.0
    days = max(0.25, min(days, float(temp_history.RETENTION_DAYS)))

    samples = temp_history.get_samples(days=days)
    summary = temp_history.get_summary(days=days)
    return jsonify({
        "days": days,
        "interval_minutes": temp_history.SAMPLE_INTERVAL_SEC // 60,
        "retention_days": temp_history.RETENTION_DAYS,
        "summary": summary,
        "samples": samples,
        "thresholds": {
            "temp_warn": TEMP_WARN,
            "temp_crit": TEMP_CRIT,
        },
    })


# Start collector when the module is loaded (covers systemd + flask reloader parent)
start_temp_collector()


if __name__ == "__main__":
    # Prime CPU percent so first client request isn't zeroed
    psutil.cpu_percent(interval=None)
    app.run(host=os.environ.get("PI_MONITOR_BIND", "0.0.0.0"), port=MONITOR_PORT)
