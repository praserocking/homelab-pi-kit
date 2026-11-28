#!/usr/bin/env python3
"""Raspberry Pi OLED stats slideshow for SSD1306 128x64 (I2C).

Always-on slides:
  1. CPU stats + temperature
  2. Memory + disk
  3. Pi-hole DNS queries today + % blocked
  4. Uptime + IP address
  5. Internet OK / DOWN (plain-language status)

Conditional slides (inserted when relevant):
  - Alerts: pi-monitor /api/health reports warning/critical issues
  - Torrents: Transmission has active downloads
  - Plex: someone is watching
  - Internet DOWN is also pinned to the front of the rotation

Uptime/IP shows an "All good" chip when health + internet are healthy.

Slides rotate every SLIDE_SECONDS. Metrics refresh every REFRESH_SECONDS.
"""

from __future__ import annotations

import base64
import json
import os
import socket
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Callable

from luma.core.interface.serial import i2c
from luma.core.render import canvas
from luma.oled.device import ssd1306
from PIL import ImageFont

I2C_PORT = 1
I2C_ADDRESS = 0x3C
WIDTH = 128
HEIGHT = 64

SLIDE_SECONDS = 5
REFRESH_SECONDS = 60

BASE_DIR = Path(__file__).resolve().parent
ENV_FILE = BASE_DIR / ".env"

PIHOLE_SUMMARY_URL = "http://127.0.0.1/api/stats/summary"
HEALTH_URL = "http://127.0.0.1:8080/api/health"
PLEX_DEFAULT_URL = "http://127.0.0.1:32400"

FONT_PATH = Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")
FONT_BOLD_PATH = Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf")

# Transmission torrent status codes
TR_STATUS_DOWNLOAD_WAIT = 3
TR_STATUS_DOWNLOAD = 4

DrawFn = Callable[[object, "Stats", int, int], None]


def _font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    path = FONT_BOLD_PATH if bold else FONT_PATH
    try:
        return ImageFont.truetype(str(path), size)
    except OSError:
        return ImageFont.load_default()


FONT_TITLE = _font(11, bold=True)
FONT_BODY = _font(12)
FONT_SMALL = _font(10)
FONT_BIG = _font(16, bold=True)
FONT_HUGE = _font(22, bold=True)

# External endpoints used to decide if the home internet path works.
INTERNET_TARGETS = (
    ("1.1.1.1", 443),
    ("8.8.8.8", 53),
    ("9.9.9.9", 53),
)


def _load_env_file(path: Path) -> None:
    """Load KEY=VALUE pairs into os.environ if not already set."""
    if not path.is_file():
        return
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip("'").strip('"')
        if key and key not in os.environ:
            os.environ[key] = value


@dataclass
class TorrentActive:
    name: str
    percent: float
    rate_down: int  # bytes/sec
    rate_up: int


@dataclass
class PlexSession:
    title: str
    user: str
    player: str
    progress_pct: float | None


@dataclass
class Stats:
    uptime_sec: float = 0.0
    load_1: float = 0.0
    load_5: float = 0.0
    load_15: float = 0.0
    cpu_percent: float = 0.0
    cpu_temp_c: float | None = None
    mem_total: int = 0
    mem_available: int = 0
    disk_total: int = 0
    disk_used: int = 0
    ipv4: str = "—"
    dns_queries_today: int | None = None
    dns_blocked_today: int | None = None
    dns_percent_blocked: float | None = None
    health_status: str = "unknown"
    health_summary: str = ""
    health_issues: list[str] = field(default_factory=list)
    torrents_active: list[TorrentActive] = field(default_factory=list)
    torrent_rate_down: int = 0
    torrent_rate_up: int = 0
    plex_sessions: list[PlexSession] = field(default_factory=list)
    internet_ok: bool = False
    internet_latency_ms: int | None = None
    internet_detail: str = ""
    collected_at: float = 0.0


def _read_text(path: str) -> str:
    with open(path, "r", encoding="utf-8") as fh:
        return fh.read().strip()


def _cpu_times() -> tuple[int, int]:
    fields = _read_text("/proc/stat").splitlines()[0].split()
    values = [int(x) for x in fields[1:]]
    idle = values[3] + (values[4] if len(values) > 4 else 0)
    total = sum(values)
    return idle, total


# Rolling /proc/stat sample — avoids sleeping during each refresh.
_cpu_sample: tuple[int, int] | None = None


def _cpu_percent() -> float:
    """CPU % since the previous call (no blocking sleep)."""
    global _cpu_sample
    idle, total = _cpu_times()
    prev = _cpu_sample
    _cpu_sample = (idle, total)
    if prev is None:
        return 0.0
    idle1, total1 = prev
    d_total = total - total1
    d_idle = idle - idle1
    if d_total <= 0:
        return 0.0
    return max(0.0, min(100.0, (1.0 - d_idle / d_total) * 100.0))


def _meminfo() -> tuple[int, int]:
    total = available = 0
    with open("/proc/meminfo", "r", encoding="utf-8") as fh:
        for line in fh:
            if line.startswith("MemTotal:"):
                total = int(line.split()[1]) * 1024
            elif line.startswith("MemAvailable:"):
                available = int(line.split()[1]) * 1024
    return total, available


def _disk_usage(path: str = "/") -> tuple[int, int]:
    st = os.statvfs(path)
    total = st.f_blocks * st.f_frsize
    free = st.f_bavail * st.f_frsize
    used = total - free
    return total, used


def _primary_ipv4() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("8.8.8.8", 80))
            return sock.getsockname()[0]
    except OSError:
        pass
    try:
        out = subprocess.check_output(["hostname", "-I"], text=True, timeout=2).strip()
        for tok in out.split():
            if "." in tok and not tok.startswith("127."):
                return tok
    except (OSError, subprocess.SubprocessError):
        pass
    return "—"


def _cpu_temp_c() -> float | None:
    try:
        out = subprocess.check_output(["vcgencmd", "measure_temp"], text=True, timeout=2)
        return float(out.split("=")[1].split("'")[0])
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        thermal = Path("/sys/class/thermal/thermal_zone0/temp")
        if thermal.exists():
            try:
                return int(thermal.read_text().strip()) / 1000.0
            except (OSError, ValueError):
                return None
        return None


def _http_json(url: str, timeout: float = 2.0) -> dict | None:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _pihole_dns_today() -> tuple[int | None, int | None, float | None]:
    data = _http_json(PIHOLE_SUMMARY_URL)
    if not data:
        return None, None, None
    queries = data.get("queries")
    if not isinstance(queries, dict):
        return None, None, None
    try:
        total = int(queries.get("total") or 0)
        blocked = int(queries.get("blocked") or 0)
        pct = float(queries.get("percent_blocked") or 0.0)
    except (TypeError, ValueError):
        return None, None, None
    return total, blocked, pct


def _check_internet(timeout: float = 1.5) -> tuple[bool, int | None, str]:
    """Probe public DNS/HTTPS endpoints beyond the LAN.

    Returns (ok, latency_ms, detail). Any successful TCP connect means internet works.
    """
    last_error = "no route"
    for host, port in INTERNET_TARGETS:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(timeout)
        started = time.monotonic()
        try:
            sock.connect((host, port))
            latency_ms = int((time.monotonic() - started) * 1000)
            return True, latency_ms, f"via {host}"
        except OSError as exc:
            last_error = exc.__class__.__name__
        finally:
            sock.close()
    return False, None, last_error


def _pi_monitor_health() -> tuple[str, str, list[str]]:
    """Return (status, summary, issue messages) from pi-monitor."""
    data = _http_json(HEALTH_URL, timeout=3.0)
    if not data:
        return "unknown", "pi-monitor unreachable", ["pi-monitor API down"]
    status = str(data.get("status") or "unknown")
    summary = str(data.get("summary") or "")
    issues_raw = data.get("issues") or []
    messages: list[str] = []
    if isinstance(issues_raw, list):
        for item in issues_raw:
            if isinstance(item, dict):
                msg = str(item.get("message") or "").strip()
                if msg:
                    messages.append(msg)
            elif isinstance(item, str) and item.strip():
                messages.append(item.strip())
    return status, summary, messages


class TransmissionClient:
    """Minimal Transmission RPC client with session-id retry."""

    def __init__(self) -> None:
        self._session_id: str | None = None
        self._warned_auth = False

    def _rpc_url(self, ipv4: str) -> str:
        host = os.environ.get("TRANSMISSION_HOST") or ipv4 or "127.0.0.1"
        port = os.environ.get("TRANSMISSION_PORT") or "9091"
        return f"http://{host}:{port}/transmission/rpc"

    def _credentials(self) -> tuple[str, str] | None:
        user = os.environ.get("TRANSMISSION_USER", "").strip()
        password = os.environ.get("TRANSMISSION_PASSWORD", "").strip()
        if not user or not password:
            return None
        return user, password

    def _call(self, method: str, arguments: dict | None, ipv4: str) -> dict | None:
        creds = self._credentials()
        if creds is None:
            if not self._warned_auth:
                print(
                    "Transmission slide disabled: set TRANSMISSION_USER/PASSWORD in "
                    f"{ENV_FILE}",
                    flush=True,
                )
                self._warned_auth = True
            return None

        url = self._rpc_url(ipv4)
        body = json.dumps({"method": method, "arguments": arguments or {}}).encode()
        user, password = creds
        auth = base64.b64encode(f"{user}:{password}".encode()).decode()

        for _ in range(2):
            req = urllib.request.Request(
                url,
                data=body,
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Basic {auth}",
                },
                method="POST",
            )
            if self._session_id:
                req.add_header("X-Transmission-Session-Id", self._session_id)
            try:
                with urllib.request.urlopen(req, timeout=3.0) as resp:
                    payload = json.loads(resp.read().decode("utf-8"))
                    return payload if isinstance(payload, dict) else None
            except urllib.error.HTTPError as exc:
                if exc.code == 409:
                    self._session_id = exc.headers.get("X-Transmission-Session-Id")
                    if self._session_id:
                        continue
                return None
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError, ValueError):
                return None
        return None

    def active_downloads(self, ipv4: str) -> tuple[list[TorrentActive], int, int]:
        payload = self._call(
            "torrent-get",
            {
                "fields": [
                    "name",
                    "status",
                    "percentDone",
                    "rateDownload",
                    "rateUpload",
                    "isFinished",
                ]
            },
            ipv4,
        )
        if not payload or payload.get("result") != "success":
            return [], 0, 0

        torrents = (payload.get("arguments") or {}).get("torrents") or []
        active: list[TorrentActive] = []
        rate_down = 0
        rate_up = 0
        for t in torrents:
            if not isinstance(t, dict):
                continue
            try:
                status = int(t.get("status") or 0)
                pct = float(t.get("percentDone") or 0.0) * 100.0
                rd = int(t.get("rateDownload") or 0)
                ru = int(t.get("rateUpload") or 0)
            except (TypeError, ValueError):
                continue
            downloading = status in (TR_STATUS_DOWNLOAD, TR_STATUS_DOWNLOAD_WAIT) or (
                pct < 99.9 and rd > 0
            )
            if not downloading:
                continue
            name = str(t.get("name") or "torrent")
            active.append(TorrentActive(name=name, percent=pct, rate_down=rd, rate_up=ru))
            rate_down += rd
            rate_up += ru

        active.sort(key=lambda x: x.rate_down, reverse=True)
        return active, rate_down, rate_up


_transmission = TransmissionClient()
_plex_warned_auth = False


def _plex_sessions() -> list[PlexSession]:
    """Active Plex plays from /status/sessions (needs PLEX_TOKEN in .env)."""
    global _plex_warned_auth
    token = os.environ.get("PLEX_TOKEN", "").strip()
    if not token:
        if not _plex_warned_auth:
            print(f"Plex slide disabled: set PLEX_TOKEN in {ENV_FILE}", flush=True)
            _plex_warned_auth = True
        return []

    base = (os.environ.get("PLEX_URL") or PLEX_DEFAULT_URL).rstrip("/")
    url = f"{base}/status/sessions?{urllib.parse.urlencode({'X-Plex-Token': token})}"
    req = urllib.request.Request(url, headers={"Accept": "application/xml"})
    try:
        with urllib.request.urlopen(req, timeout=2.5) as resp:
            raw = resp.read()
    except (urllib.error.URLError, TimeoutError, OSError):
        return []

    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        return []

    sessions: list[PlexSession] = []
    for node in root.findall("Video") + root.findall("Track") + root.findall("Photo"):
        # TV episodes: "Show - Episode"; movies: title
        show = (node.get("grandparentTitle") or "").strip()
        title = (node.get("title") or "").strip() or "Playing"
        display = f"{show} - {title}" if show else title

        user_el = node.find("User")
        player_el = node.find("Player")
        user = (user_el.get("title") if user_el is not None else None) or "user"
        player = (player_el.get("title") if player_el is not None else None) or ""

        progress: float | None = None
        try:
            duration = int(node.get("duration") or 0)
            offset = int(node.get("viewOffset") or 0)
            if duration > 0:
                progress = max(0.0, min(100.0, offset / duration * 100.0))
        except (TypeError, ValueError):
            progress = None

        sessions.append(
            PlexSession(
                title=display,
                user=str(user),
                player=str(player),
                progress_pct=progress,
            )
        )
    return sessions


def collect_stats() -> Stats:
    load_1, load_5, load_15 = os.getloadavg()
    mem_total, mem_available = _meminfo()
    disk_total, disk_used = _disk_usage("/")
    dns_total, dns_blocked, dns_pct = _pihole_dns_today()
    health_status, health_summary, health_issues = _pi_monitor_health()
    ipv4 = _primary_ipv4()
    torrents, rate_down, rate_up = _transmission.active_downloads(ipv4)
    internet_ok, internet_ms, internet_detail = _check_internet()
    plex = _plex_sessions()
    return Stats(
        uptime_sec=float(_read_text("/proc/uptime").split()[0]),
        load_1=load_1,
        load_5=load_5,
        load_15=load_15,
        cpu_percent=_cpu_percent(),
        cpu_temp_c=_cpu_temp_c(),
        mem_total=mem_total,
        mem_available=mem_available,
        disk_total=disk_total,
        disk_used=disk_used,
        ipv4=ipv4,
        dns_queries_today=dns_total,
        dns_blocked_today=dns_blocked,
        dns_percent_blocked=dns_pct,
        health_status=health_status,
        health_summary=health_summary,
        health_issues=health_issues,
        torrents_active=torrents,
        torrent_rate_down=rate_down,
        torrent_rate_up=rate_up,
        plex_sessions=plex,
        internet_ok=internet_ok,
        internet_latency_ms=internet_ms,
        internet_detail=internet_detail,
        collected_at=time.time(),
    )


def _fmt_bytes(n: int | float) -> str:
    value = float(n)
    for unit in ("B", "K", "M", "G", "T"):
        if value < 1024 or unit == "T":
            if unit in ("B", "K"):
                return f"{int(value)}{unit}"
            return f"{value:.1f}{unit}"
        value /= 1024
    return f"{value:.1f}T"


def _fmt_rate(bps: int) -> str:
    return f"{_fmt_bytes(bps)}/s"


def _fmt_uptime(seconds: float) -> str:
    td = timedelta(seconds=int(seconds))
    days = td.days
    hours, rem = divmod(td.seconds, 3600)
    minutes, _ = divmod(rem, 60)
    if days:
        return f"{days}d {hours:02d}h {minutes:02d}m"
    return f"{hours:02d}h {minutes:02d}m"


def _fmt_count(n: int) -> str:
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 10_000:
        return f"{n / 1_000:.1f}k"
    if n >= 1_000:
        return f"{n:,}"
    return str(n)


def _truncate(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    if max_chars <= 1:
        return text[:max_chars]
    return text[: max_chars - 1] + "…"


def _bar(draw, x: int, y: int, w: int, h: int, pct: float) -> None:
    pct = max(0.0, min(100.0, pct))
    draw.rectangle((x, y, x + w - 1, y + h - 1), outline="white", fill="black")
    fill_w = int((w - 2) * (pct / 100.0))
    if fill_w > 0:
        draw.rectangle((x + 1, y + 1, x + fill_w, y + h - 2), outline="white", fill="white")


def _header(draw, title: str, slide_idx: int, slide_count: int) -> None:
    draw.text((2, 0), title, font=FONT_TITLE, fill="white")
    draw.text((98, 1), f"{slide_idx + 1}/{slide_count}", font=FONT_SMALL, fill="white")


def slide_cpu(draw, s: Stats, idx: int, count: int) -> None:
    _header(draw, "CPU", idx, count)
    temp = f"{s.cpu_temp_c:.1f}C" if s.cpu_temp_c is not None else "n/a"
    draw.text((2, 14), f"{s.cpu_percent:4.0f}%   {temp}", font=FONT_BIG, fill="white")
    _bar(draw, 2, 36, 124, 10, s.cpu_percent)
    draw.text(
        (2, 50),
        f"load {s.load_1:.2f} {s.load_5:.2f} {s.load_15:.2f}",
        font=FONT_SMALL,
        fill="white",
    )


def slide_memory_disk(draw, s: Stats, idx: int, count: int) -> None:
    _header(draw, "Mem / Disk", idx, count)
    mem_used = max(0, s.mem_total - s.mem_available)
    mem_pct = (mem_used / s.mem_total * 100.0) if s.mem_total else 0.0
    disk_pct = (s.disk_used / s.disk_total * 100.0) if s.disk_total else 0.0

    draw.text(
        (2, 14),
        f"RAM {_fmt_bytes(mem_used)}/{_fmt_bytes(s.mem_total)} {mem_pct:.0f}%",
        font=FONT_SMALL,
        fill="white",
    )
    _bar(draw, 2, 28, 124, 8, mem_pct)

    draw.text(
        (2, 40),
        f"Disk {_fmt_bytes(s.disk_used)}/{_fmt_bytes(s.disk_total)} {disk_pct:.0f}%",
        font=FONT_SMALL,
        fill="white",
    )
    _bar(draw, 2, 54, 124, 8, disk_pct)


def slide_dns(draw, s: Stats, idx: int, count: int) -> None:
    _header(draw, "DNS today", idx, count)
    if s.dns_queries_today is None:
        draw.text((2, 24), "Pi-hole API", font=FONT_BODY, fill="white")
        draw.text((2, 42), "unavailable", font=FONT_BODY, fill="white")
        return

    draw.text((2, 14), f"Q  {_fmt_count(s.dns_queries_today)}", font=FONT_BODY, fill="white")
    blocked = s.dns_blocked_today if s.dns_blocked_today is not None else 0
    pct = s.dns_percent_blocked if s.dns_percent_blocked is not None else 0.0
    draw.text((2, 30), f"Blocked {_fmt_count(blocked)}", font=FONT_BODY, fill="white")
    draw.text((2, 46), f"{pct:.1f}% ads", font=FONT_BIG, fill="white")


def _lab_all_good(s: Stats) -> bool:
    """True when nothing needs attention — used for the quiet 'All good' chip."""
    if not s.internet_ok:
        return False
    if s.health_status not in ("healthy", "ok"):
        return False
    if s.health_issues:
        return False
    return True


def slide_uptime_ip(draw, s: Stats, idx: int, count: int) -> None:
    _header(draw, "Uptime / IP", idx, count)
    draw.text((2, 14), _fmt_uptime(s.uptime_sec), font=FONT_BIG, fill="white")
    draw.text((2, 34), s.ipv4, font=FONT_BODY, fill="white")
    if _lab_all_good(s):
        # Inverted chip so a glance still feels affirmative when everything is fine.
        draw.rectangle((2, 50, 78, 62), outline="white", fill="white")
        draw.text((6, 50), "All good", font=FONT_SMALL, fill="black")
    elif s.health_status in ("warning", "critical"):
        draw.text((2, 50), (s.health_status or "").upper(), font=FONT_SMALL, fill="white")


def slide_internet(draw, s: Stats, idx: int, count: int) -> None:
    """Plain-language internet status for non-technical household members."""
    _header(draw, "Internet", idx, count)
    if s.internet_ok:
        # Filled banner + big OK so it reads clearly across the room.
        draw.rectangle((2, 16, 125, 42), outline="white", fill="white")
        draw.text((18, 18), "WORKS", font=FONT_HUGE, fill="black")
        ms = s.internet_latency_ms
        detail = f"OK · {ms}ms" if ms is not None else "OK"
        draw.text((2, 48), detail, font=FONT_SMALL, fill="white")
    else:
        draw.rectangle((2, 14, 125, 44), outline="white", fill="black")
        draw.text((22, 16), "DOWN", font=FONT_HUGE, fill="white")
        draw.text((2, 48), "Check router / ISP", font=FONT_SMALL, fill="white")


def slide_alerts(draw, s: Stats, idx: int, count: int) -> None:
    label = "ALERT" if s.health_status == "critical" else "Issues"
    _header(draw, label, idx, count)
    status = (s.health_status or "unknown").upper()
    draw.text((2, 14), status, font=FONT_BODY, fill="white")

    lines = s.health_issues[:2] if s.health_issues else [s.health_summary or "problem detected"]
    y = 30
    for msg in lines:
        draw.text((2, y), _truncate(msg, 21), font=FONT_SMALL, fill="white")
        y += 12
    extra = len(s.health_issues) - 2
    if extra > 0:
        draw.text((2, 54), f"+{extra} more", font=FONT_SMALL, fill="white")


def slide_torrents(draw, s: Stats, idx: int, count: int) -> None:
    _header(draw, "Torrents", idx, count)
    n = len(s.torrents_active)
    draw.text((2, 14), f"{n} downloading", font=FONT_BODY, fill="white")
    draw.text(
        (2, 30),
        f"DL {_fmt_rate(s.torrent_rate_down)}  UL {_fmt_rate(s.torrent_rate_up)}",
        font=FONT_SMALL,
        fill="white",
    )
    if s.torrents_active:
        top = s.torrents_active[0]
        draw.text(
            (2, 46),
            f"{_truncate(top.name, 14)} {top.percent:.0f}%",
            font=FONT_SMALL,
            fill="white",
        )
        _bar(draw, 2, 58, 124, 5, top.percent)


def slide_plex(draw, s: Stats, idx: int, count: int) -> None:
    _header(draw, "Plex", idx, count)
    n = len(s.plex_sessions)
    draw.text((2, 14), f"{n} watching" if n != 1 else "1 watching", font=FONT_BODY, fill="white")
    if not s.plex_sessions:
        return
    top = s.plex_sessions[0]
    draw.text((2, 32), _truncate(top.title, 20), font=FONT_SMALL, fill="white")
    who = top.user
    if top.player:
        who = f"{top.user} · {_truncate(top.player, 8)}"
    if top.progress_pct is not None:
        draw.text((2, 46), f"{_truncate(who, 14)} {top.progress_pct:.0f}%", font=FONT_SMALL, fill="white")
        _bar(draw, 2, 58, 124, 5, top.progress_pct)
    else:
        draw.text((2, 48), _truncate(who, 20), font=FONT_SMALL, fill="white")


def _has_alerts(s: Stats) -> bool:
    if s.health_status in ("warning", "critical"):
        return True
    return bool(s.health_issues)


def _has_active_torrents(s: Stats) -> bool:
    return bool(s.torrents_active)


def _has_plex_watching(s: Stats) -> bool:
    return bool(s.plex_sessions)


def build_slides(stats: Stats) -> list[DrawFn]:
    """Always-on slides plus conditional alert/torrent/plex slides."""
    slides: list[DrawFn] = [
        slide_cpu,
        slide_memory_disk,
        slide_dns,
        slide_uptime_ip,
        slide_internet,
    ]
    # Put alerts early so problems are visible quickly.
    if _has_alerts(stats):
        slides.insert(0, slide_alerts)
    # If internet is down, pin that slide to the front so it is impossible to miss.
    if not stats.internet_ok:
        slides = [s for s in slides if s is not slide_internet]
        slides.insert(0, slide_internet)
    if _has_plex_watching(stats):
        slides.append(slide_plex)
    if _has_active_torrents(stats):
        slides.append(slide_torrents)
    return slides


def render_slide(device, stats: Stats, slide_idx: int, slides: list[DrawFn]) -> None:
    painter = slides[slide_idx]
    with canvas(device) as draw:
        painter(draw, stats, slide_idx, len(slides))


def main() -> None:
    _load_env_file(ENV_FILE)

    serial = i2c(port=I2C_PORT, address=I2C_ADDRESS)
    device = ssd1306(serial, width=WIDTH, height=HEIGHT)
    device.contrast(200)

    stats = collect_stats()
    slides = build_slides(stats)
    next_refresh = time.monotonic() + REFRESH_SECONDS
    slide_idx = 0

    device.clear()
    while True:
        now = time.monotonic()
        if now >= next_refresh:
            try:
                stats = collect_stats()
                slides = build_slides(stats)
            except Exception as exc:
                print(f"stats refresh failed: {exc}", flush=True)
            next_refresh = now + REFRESH_SECONDS
            if slides:
                slide_idx %= len(slides)

        if not slides:
            time.sleep(SLIDE_SECONDS)
            continue

        try:
            render_slide(device, stats, slide_idx, slides)
        except Exception as exc:
            print(f"render failed: {exc}", flush=True)
            time.sleep(2)
            continue

        slide_idx = (slide_idx + 1) % len(slides)
        time.sleep(SLIDE_SECONDS)


if __name__ == "__main__":
    main()
