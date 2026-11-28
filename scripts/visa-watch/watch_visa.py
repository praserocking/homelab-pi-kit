#!/usr/bin/env python3
"""Watch Ireland New Delhi visa decisions ODS and Telegram results for AVATS numbers.

Embassy page publishes an .ods each morning by ~11:00 IST covering decisions
up to the previous calendar day. Cron starts this at 10:15 IST; we poll every
5 minutes until 11:00, download when the list covers yesterday, search configured
application numbers, and notify. Stops for the day once yesterday's list is in.
Stops daily Telegram once every number has a decision.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Optional
from zoneinfo import ZoneInfo

DIR = Path(__file__).resolve().parent
CONFIG_PATH = DIR / "config.json"
STATE_PATH = DIR / "state.json"
DATA_DIR = DIR / "data"
TG_NOTIFY = Path(
    os.environ.get(
        "TG_NOTIFY",
        str(Path(__file__).resolve().parents[2] / "notify" / "tg-notify"),
    )
)
ODS_HREF_RE = re.compile(r'href="([^"]+\.ods[^"]*)"', re.I)
FILENAME_DATE_RE = re.compile(r"(20\d{6})_NDVO_Visa_Decisions", re.I)
LABEL_TO_RE = re.compile(
    r"Visa decisions made from\s+(.+?)\s+to\s+(.+?)(?:</|\(|\.ods)",
    re.I | re.S,
)
def log(msg: str) -> None:
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    print(f"[{ts}] {msg}", flush=True)


def load_json(path: Path, default: Any) -> Any:
    if not path.is_file():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as e:
        log(f"WARN could not read {path}: {e}")
        return default


def save_json(path: Path, data: Any) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(path)


def load_config() -> dict[str, Any]:
    cfg = {
        "app_numbers": [],
        "page_url": (
            "https://www.ireland.ie/en/india/newdelhi/services/visas/"
            "processing-times-and-decisions/"
        ),
        "window_start": "10:15",
        "window_end": "11:00",
        "poll_seconds": 300,
        "timezone": "Asia/Kolkata",
        "user_agent": (
            "Mozilla/5.0 (X11; Linux aarch64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        ),
    }
    cfg.update(load_json(CONFIG_PATH, {}))
    cfg["poll_seconds"] = int(cfg["poll_seconds"])
    cfg["app_numbers"] = app_numbers(cfg)
    return cfg


def app_numbers(cfg: dict[str, Any]) -> list[str]:
    raw = cfg.get("app_numbers")
    if raw is None:
        raw = cfg.get("app_number")
    if raw is None:
        raw = []
    if isinstance(raw, (str, int)):
        raw = [raw]
    out: list[str] = []
    for n in raw:
        s = str(n).strip()
        if s and s not in out:
            out.append(s)
    if not out:
        raise RuntimeError("config has no app_numbers")
    return out


def tzinfo(cfg: dict[str, Any]) -> ZoneInfo:
    return ZoneInfo(str(cfg["timezone"]))


def now_local(cfg: dict[str, Any]) -> datetime:
    return datetime.now(tzinfo(cfg))


def parse_hhmm(s: str) -> tuple[int, int]:
    h, m = s.strip().split(":")
    return int(h), int(m)


def window_bounds(cfg: dict[str, Any], day: Optional[date] = None) -> tuple[datetime, datetime]:
    tz = tzinfo(cfg)
    d = day or now_local(cfg).date()
    sh, sm = parse_hhmm(str(cfg["window_start"]))
    eh, em = parse_hhmm(str(cfg["window_end"]))
    start = datetime(d.year, d.month, d.day, sh, sm, tzinfo=tz)
    end = datetime(d.year, d.month, d.day, eh, em, tzinfo=tz)
    return start, end


def parse_human_date(text: str) -> Optional[date]:
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text).strip(" .,")
    text = text.replace("\xa0", " ")
    for fmt in ("%d %B %Y", "%d %b %Y", "%B %d %Y", "%d/%m/%Y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    m = re.search(r"(\d{1,2})\s+([A-Za-z]+)\s+(20\d{2})", text)
    if m:
        try:
            return datetime.strptime(f"{m.group(1)} {m.group(2)} {m.group(3)}", "%d %B %Y").date()
        except ValueError:
            try:
                return datetime.strptime(f"{m.group(1)} {m.group(2)} {m.group(3)}", "%d %b %Y").date()
            except ValueError:
                return None
    return None


def parse_yyyymmdd(s: str) -> Optional[date]:
    try:
        return datetime.strptime(s, "%Y%m%d").date()
    except ValueError:
        return None


def abs_url(page_url: str, href: str) -> str:
    href = href.replace("&amp;", "&").strip()
    if href.startswith("http://") or href.startswith("https://"):
        return href
    return urllib.parse.urljoin(page_url, href)


def fetch_bytes(url: str, ua: str, timeout: int = 45) -> bytes:
    headers = {
        "User-Agent": ua,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-IN,en;q=0.9",
    }
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read()
    except urllib.error.HTTPError as e:
        if e.code != 403:
            raise
        # Some edges 403 python-urllib; curl with the same UA often still works.
        r = subprocess.run(
            [
                "curl",
                "-fsSL",
                "--max-time",
                str(timeout),
                "-A",
                ua,
                "-H",
                "Accept-Language: en-IN,en;q=0.9",
                url,
            ],
            capture_output=True,
            timeout=timeout + 5,
        )
        if r.returncode != 0 or not r.stdout:
            raise
        log("fetch via curl fallback after HTTP 403")
        return r.stdout


def fetch_text(url: str, ua: str, timeout: int = 45) -> str:
    data = fetch_bytes(url, ua, timeout=timeout)
    return data.decode("utf-8", errors="replace")


def parse_page(html: str, page_url: str) -> dict[str, Any]:
    href_m = ODS_HREF_RE.search(html)
    if not href_m:
        raise RuntimeError("no .ods link on visa decisions page")
    href = href_m.group(1)
    url = abs_url(page_url, href)
    filename = url.rsplit("/", 1)[-1].split("?", 1)[0]
    cover: Optional[date] = None
    label = ""
    lab = LABEL_TO_RE.search(html)
    if lab:
        start_s = re.sub(r"<[^>]+>", " ", lab.group(1))
        end_s = re.sub(r"<[^>]+>", " ", lab.group(2))
        start_s = re.sub(r"\s+", " ", start_s).strip(" ./<>")
        end_s = re.sub(r"\s+", " ", end_s).strip(" ./<>")
        label = f"Visa decisions made from {start_s} to {end_s}"
        cover = parse_human_date(end_s)
    fn = FILENAME_DATE_RE.search(filename) or FILENAME_DATE_RE.search(url)
    fn_date = parse_yyyymmdd(fn.group(1)) if fn else None
    if cover and fn_date:
        cover_date = max(cover, fn_date)
    else:
        cover_date = cover or fn_date
    return {
        "ods_url": url,
        "filename": filename,
        "label": label,
        "cover_date": cover_date.isoformat() if cover_date else None,
        "cover_date_obj": cover_date,
        "fn_date": fn_date.isoformat() if fn_date else None,
    }


def search_one(xml: bytes, text: str, app_number: str) -> Optional[str]:
    """Return decision text if application number is present, else None."""
    if app_number.encode("ascii") not in xml:
        return None
    pat = re.compile(
        re.escape(app_number)
        + r"</text:p>\s*</table:table-cell>\s*<table:table-cell[^>]*>\s*<text:p>([^<]+)</text:p>",
        re.I,
    )
    m = pat.search(text)
    if m:
        return m.group(1).strip()
    idx = text.find(app_number)
    snippet = text[idx : idx + 800]
    m2 = re.search(
        r"<text:p>(Approved|Refused|Granted|Rejected|Pending)[^<]*</text:p>",
        snippet,
        re.I,
    )
    if m2:
        return m2.group(1).strip()
    return "listed (status column not parsed)"


def search_ods_many(path: Path, apps: list[str]) -> dict[str, Optional[str]]:
    with zipfile.ZipFile(path) as zf:
        xml = zf.read("content.xml")
    text = xml.decode("utf-8", errors="replace")
    return {app: search_one(xml, text, app) for app in apps}


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def prune_data(keep: int = 10) -> None:
    files = sorted(DATA_DIR.glob("*.ods"), key=lambda p: p.stat().st_mtime, reverse=True)
    for old in files[keep:]:
        try:
            old.unlink()
            log(f"pruned old ODS {old.name}")
        except OSError as e:
            log(f"WARN prune {old}: {e}")


def notify(body: str, dry: bool) -> None:
    if dry:
        log("DRY notify skipped")
        log(body.replace("\n", " | "))
        return
    if not TG_NOTIFY.is_file():
        raise RuntimeError(f"tg-notify missing: {TG_NOTIFY}")
    # --raw so we do not wrap with a title that could look like a bot command.
    r = subprocess.run(
        [str(TG_NOTIFY), "--raw", "--no-hostname", body],
        capture_output=True,
        text=True,
        timeout=60,
    )
    if r.returncode != 0:
        raise RuntimeError(f"tg-notify failed ({r.returncode}): {(r.stderr or r.stdout or '').strip()}")
    log("Telegram sent")


def already_decided(state: dict[str, Any], apps: list[str]) -> bool:
    results = state.get("results") if isinstance(state.get("results"), dict) else {}
    if list(state.get("app_numbers") or []) != apps:
        return False
    return bool(state.get("stopped")) and all(results.get(a) for a in apps)


def day_already_done(cfg: dict[str, Any], state: dict[str, Any]) -> bool:
    """True if we already ingested yesterday's ODS today — do not poll again."""
    today = now_local(cfg).date()
    if state.get("done_day") == today.isoformat():
        return True
    wanted = today - timedelta(days=1)
    cover_s = state.get("last_cover_date")
    run = str(state.get("last_run") or "")
    if not cover_s or not run.startswith(today.isoformat()):
        return False
    try:
        cover = date.fromisoformat(str(cover_s))
    except ValueError:
        return False
    return cover >= wanted


def format_cover(cover: Optional[date]) -> str:
    if not cover:
        return "unknown date"
    return cover.strftime("%d %b %Y")


def build_message(
    *,
    apps: list[str],
    results: dict[str, Optional[str]],
    cover: Optional[date],
    wanted: date,
    filename: str,
    stale: bool,
    error: Optional[str] = None,
) -> str:
    lines = ["Ireland visa watch (New Delhi)"]
    if error:
        lines.append(f"Error: {error}")
        lines.append(f"Wanted list through {format_cover(wanted)} (yesterday).")
        lines.append("Will try again tomorrow 10:15–11:00 IST (every 5 min).")
        return "\n".join(lines)
    lines.append(f"List on the page: through {format_cover(cover)}")
    lines.append(f"File: {filename}")
    pending: list[str] = []
    for app in apps:
        decision = results.get(app)
        if decision:
            lines.append(f"{app}: {decision}")
        else:
            lines.append(f"{app}: not on this list yet")
            pending.append(app)
    if not pending:
        lines.append("All listed numbers have a published decision. Daily checks will stop.")
    else:
        if stale:
            lines.append(
                f"By 11:00 IST the file was not yet updated through {format_cover(wanted)}."
            )
        elif cover and cover >= wanted:
            lines.append(f"File covers yesterday ({format_cover(wanted)}).")
        lines.append("Next check: tomorrow 10:15–11:00 IST (every 5 min).")
    return "\n".join(lines)


def download_ods(url: str, filename: str, ua: str) -> Path:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", filename) or "visa_decisions.ods"
    dest = DATA_DIR / safe
    log(f"downloading {url} -> {dest.name}")
    data = fetch_bytes(url, ua, timeout=90)
    if len(data) < 1000:
        raise RuntimeError(f"ODS too small ({len(data)} bytes)")
    dest.write_bytes(data)
    return dest


def process_ods(
    meta: dict[str, Any],
    cfg: dict[str, Any],
    state: dict[str, Any],
    *,
    dry: bool,
    send_telegram: bool,
    stale: bool,
) -> dict[str, Any]:
    apps = cfg["app_numbers"]
    ua = str(cfg["user_agent"])
    wanted = now_local(cfg).date() - timedelta(days=1)
    cover: Optional[date] = meta.get("cover_date_obj")
    path = download_ods(meta["ods_url"], meta["filename"], ua)
    digest = sha256_file(path)
    results = search_ods_many(path, apps)
    log(
        f"ODS {path.name} sha256={digest[:12]}… cover={cover} results={results}"
    )
    prune_data()

    today = now_local(cfg).date().isoformat()
    apps_changed = list(state.get("app_numbers") or []) != apps
    same_file_notified = (
        state.get("last_sha256") == digest
        and state.get("last_notify_day") == today
        and not apps_changed
    )

    found_at = now_local(cfg).isoformat(timespec="seconds")
    prev = state.get("results") if isinstance(state.get("results"), dict) else {}
    merged = dict(prev)
    decided_at = dict(state.get("decided_at") or {})
    for app, decision in results.items():
        if decision:
            merged[app] = decision
            if not decided_at.get(app):
                decided_at[app] = found_at
        else:
            merged.setdefault(app, None)

    all_found = all(merged.get(a) for a in apps)
    state.update(
        {
            "app_numbers": apps,
            "results": {a: merged.get(a) for a in apps},
            "decided_at": {a: decided_at.get(a) for a in apps if decided_at.get(a)},
            "last_ods_url": meta["ods_url"],
            "last_filename": meta["filename"],
            "last_cover_date": meta.get("cover_date"),
            "last_label": meta.get("label") or "",
            "last_sha256": digest,
            "last_run": found_at,
            "stopped": all_found,
        }
    )
    if all_found:
        state["all_decided_at"] = found_at
    if cover and cover >= wanted:
        state["done_day"] = today
    state.pop("app_number", None)
    state.pop("last_decision_search", None)
    state.pop("decision", None)
    state.pop("decision_found_at", None)

    should_notify = send_telegram and not same_file_notified
    if should_notify:
        body = build_message(
            apps=apps,
            results=state["results"],
            cover=cover,
            wanted=wanted,
            filename=meta["filename"],
            stale=stale,
        )
        notify(body, dry)
        state["last_notify_day"] = today
        state["last_notify"] = now_local(cfg).isoformat(timespec="seconds")
    elif send_telegram:
        log("already notified for this ODS today — skip Telegram")
    else:
        log("Telegram not requested (--once without --notify)")

    save_json(STATE_PATH, {k: v for k, v in state.items() if k != "cover_date_obj"})
    return state


def fetch_meta(cfg: dict[str, Any]) -> dict[str, Any]:
    html = fetch_text(cfg["page_url"], str(cfg["user_agent"]))
    return parse_page(html, cfg["page_url"])


def run_once(cfg: dict[str, Any], state: dict[str, Any], *, dry: bool, force_notify: bool) -> int:
    wanted = now_local(cfg).date() - timedelta(days=1)
    try:
        meta = fetch_meta(cfg)
    except Exception as e:
        log(f"ERR fetch page: {e}")
        if force_notify and not dry:
            notify(
                build_message(
                    apps=cfg["app_numbers"],
                    results={a: None for a in cfg["app_numbers"]},
                    cover=None,
                    wanted=wanted,
                    filename="(none)",
                    stale=True,
                    error=str(e),
                ),
                dry=False,
            )
        elif force_notify and dry:
            log(f"DRY error notify: {e}")
        return 1
    log(f"page ODS {meta['filename']} cover={meta['cover_date']} url={meta['ods_url']}")
    cover = meta.get("cover_date_obj")
    stale = not (cover and cover >= wanted)
    process_ods(meta, cfg, state, dry=dry, send_telegram=force_notify, stale=stale)
    return 0


def run_window(cfg: dict[str, Any], state: dict[str, Any], *, dry: bool) -> int:
    start, end = window_bounds(cfg)
    now = now_local(cfg)
    wanted = now.date() - timedelta(days=1)
    poll = max(15, int(cfg["poll_seconds"]))
    apps = cfg["app_numbers"]

    if now < start:
        wait = (start - now).total_seconds()
        log(f"waiting {int(wait)}s until window {start.strftime('%H:%M')}")
        time.sleep(wait)
        now = now_local(cfg)

    if now > end + timedelta(minutes=5):
        log("past today's window — one catch-up check")
        return run_once(cfg, state, dry=dry, force_notify=True)

    last_url = None
    last_err: Optional[str] = None
    last_meta: Optional[dict[str, Any]] = None
    notified = False

    while now_local(cfg) <= end:
        try:
            meta = fetch_meta(cfg)
            last_meta = meta
            last_err = None
            cover = meta.get("cover_date_obj")
            log(f"poll cover={meta['cover_date']} file={meta['filename']}")
            if meta["ods_url"] != last_url:
                last_url = meta["ods_url"]
                if cover and cover >= wanted:
                    process_ods(meta, cfg, state, dry=dry, send_telegram=True, stale=False)
                    notified = True
                    return 0
                # New file but not yet through yesterday — keep polling, no Telegram yet.
                path = download_ods(meta["ods_url"], meta["filename"], str(cfg["user_agent"]))
                results = search_ods_many(path, apps)
                log(f"early file results={results} (wanted {wanted.isoformat()})")
                if any(results.values()):
                    process_ods(meta, cfg, state, dry=dry, send_telegram=True, stale=False)
                    if all(results.values()):
                        return 0
            elif cover and cover >= wanted and last_url:
                process_ods(meta, cfg, state, dry=dry, send_telegram=True, stale=False)
                notified = True
                return 0
        except Exception as e:
            last_err = str(e)
            log(f"WARN poll: {e}")
        time.sleep(poll)

    if notified:
        return 0

    # Window closed without a current file.
    if last_meta:
        try:
            process_ods(last_meta, cfg, state, dry=dry, send_telegram=True, stale=True)
            return 0
        except Exception as e:
            last_err = str(e)
            log(f"ERR final ODS: {e}")
    body = build_message(
        apps=apps,
        results={a: None for a in apps},
        cover=last_meta.get("cover_date_obj") if last_meta else None,
        wanted=wanted,
        filename=last_meta["filename"] if last_meta else "(none)",
        stale=True,
        error=last_err,
    )
    notify(body, dry)
    state["last_run"] = now_local(cfg).isoformat(timespec="seconds")
    state["last_notify_day"] = now_local(cfg).date().isoformat()
    state["last_notify"] = state["last_run"]
    save_json(STATE_PATH, state)
    return 0 if last_err is None else 1


def main(argv: Optional[list[str]] = None) -> int:
    p = argparse.ArgumentParser(description="Ireland New Delhi visa ODS watcher")
    p.add_argument("--window", action="store_true", help="Poll 10:15–11:00 IST every 5 min (cron)")
    p.add_argument("--once", action="store_true", help="Single fetch + optional notify")
    p.add_argument("--notify", action="store_true", help="Send Telegram on --once")
    p.add_argument("--dry-run", action="store_true", help="Do not send Telegram")
    args = p.parse_args(argv)

    cfg = load_config()
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    state = load_json(STATE_PATH, {})
    if not isinstance(state, dict):
        state = {}

    apps = cfg["app_numbers"]
    log(f"start apps={apps} mode={'window' if args.window else 'once'}")

    if already_decided(state, apps) and not args.once:
        log(f"all numbers already decided {state.get('results')} — skip")
        return 0

    if args.window and day_already_done(cfg, state):
        log("yesterday's list already processed today — skip further polls")
        return 0

    if args.window:
        return run_window(cfg, state, dry=args.dry_run)
    return run_once(cfg, state, dry=args.dry_run, force_notify=args.notify)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
