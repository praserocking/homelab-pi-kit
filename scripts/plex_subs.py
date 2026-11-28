#!/usr/bin/env python3
"""English sidecar SRTs for Plex films.

Plex's in-app OpenSubtitles download fails from this Pi: PMS follows a 302 to
www.opensubtitles.com, which RSTs the TLS handshake (RemoteAssetFetcher -35).
This talks to rest.opensubtitles.org (hash search) and dl.opensubtitles.org
instead, writes Movie.en.srt next to the file, and refreshes the Plex item.

stdlib only. No secrets on disk — Plex token is read from Preferences.xml.
"""

from __future__ import annotations

import argparse
import gzip
import json
import os
import re
import struct
import subprocess
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

MOVIES_ROOT = Path(os.environ.get("PLEX_MOVIES_ROOT", "/mnt/media/Movies"))
PLEX_PREF = Path(
    "/var/lib/plexmediaserver/Library/Application Support/"
    "Plex Media Server/Preferences.xml"
)
PLEX_BASE = "http://127.0.0.1:32400"
STATE_PATH = Path.home() / ".cache" / "plex-subs" / "state.json"
USER_AGENT = "plex-subs/1.0 (homelab-pi-kit)"
OS_SEARCH_HASH = (
    "https://rest.opensubtitles.org/search/"
    "moviebytesize-{size}/moviehash-{oshash}"
)
OS_SEARCH_IMDB = (
    "https://rest.opensubtitles.org/search/"
    "imdbid-{imdb}/sublanguageid-eng"
)
VIDEO_EXT = {".mp4", ".mkv", ".avi", ".m4v", ".mov"}
MIN_VIDEO_BYTES = 80 * 1024 * 1024
MIN_SRT_BYTES = 200
SLEEP_S = 1.2
STOP_TOKENS = frozenset(
    {
        "the",
        "and",
        "of",
        "a",
        "an",
        "to",
        "in",
        "on",
        "for",
        "hd",
        "movie",
        "full",
        "part",
        "single",
        "extended",
        "remastered",
        "proper",
        "repack",
        "web",
        "webrip",
        "webdl",
        "bluray",
        "bdrip",
        "dvdrip",
        "hdtv",
        "x264",
        "x265",
        "h264",
        "h265",
        "hevc",
        "aac",
        "dts",
        "ddp",
        "ac3",
        "mp4",
        "mkv",
        "yify",
        "yts",
        "rarbg",
        "bon",
        "bone",
        "galaxyrg",
    }
)
AD_NEEDLES = (
    "osdb.link",
    "opensubtitles.org",
    "advertise your product",
    "watch online movies and series for free",
    "www.opensubtitles",
)
SKIP_NAME_RE = re.compile(r"(^sample\b|\bsample\.)", re.I)
SKIP_COUNTRIES = {
    x.strip().lower()
    for x in os.environ.get("PLEX_SUBS_SKIP_COUNTRIES", "").split(",")
    if x.strip()
}
SKIP_FILENAME_NEEDLES = tuple(
    x.strip().lower()
    for x in os.environ.get("PLEX_SUBS_SKIP_FILENAME", "").split(",")
    if x.strip()
)
ENGLISH_IDS = frozenset({"eng", "en", "english"})


def log(msg: str) -> None:
    print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {msg}", flush=True)


def load_state() -> dict[str, Any]:
    if not STATE_PATH.is_file():
        return {}
    try:
        return json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as e:
        log(f"WARN state unreadable ({e}); starting empty")
        return {}


def save_state(state: dict[str, Any]) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(STATE_PATH)


def movie_hash(path: Path) -> tuple[str, int]:
    size = path.stat().st_size
    if size < 65536 * 2:
        raise ValueError(f"too small to hash: {path}")
    fmt = "<q"
    n = struct.calcsize(fmt)
    h = size
    with path.open("rb") as f:
        for _ in range(65536 // n):
            (v,) = struct.unpack(fmt, f.read(n))
            h = (h + v) & 0xFFFFFFFFFFFFFFFF
        f.seek(max(0, size - 65536))
        for _ in range(65536 // n):
            (v,) = struct.unpack(fmt, f.read(n))
            h = (h + v) & 0xFFFFFFFFFFFFFFFF
    return f"{h:016x}", size


def sidecar_target(video: Path) -> Path:
    return video.with_name(video.stem + ".en.srt")


def existing_sidecar(video: Path) -> Optional[Path]:
    """True only for this video's sidecar, not some other film in the same folder."""
    parent = video.parent
    stem = video.stem
    named = [
        parent / f"{stem}.en.srt",
        parent / f"{stem}.eng.srt",
        parent / f"{stem}.srt",
        parent / f"{stem}.en.forced.srt",
    ]
    for p in named:
        if p.is_file() and p.stat().st_size >= MIN_SRT_BYTES:
            return p
    subdir = parent / "Subtitles"
    if subdir.is_dir():
        for p in subdir.glob("*.srt"):
            if p.stat().st_size < MIN_SRT_BYTES:
                continue
            n = p.name.lower()
            if stem.lower() in p.stem.lower() or n.startswith(stem.lower()):
                return p
    return None


def http_get(url: str, timeout: int = 30) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def search_os(url: str) -> list[dict[str, Any]]:
    raw = http_get(url)
    data = json.loads(raw.decode("utf-8", errors="replace"))
    if isinstance(data, dict):
        data = data.get("data") or data.get("results") or []
    if not isinstance(data, list):
        raise ValueError(f"unexpected OpenSubtitles payload type {type(data)}")
    return [x for x in data if isinstance(x, dict)]


def tokens(s: str) -> set[str]:
    return {t for t in re.split(r"[^a-z0-9]+", s.lower()) if len(t) >= 2 and t not in STOP_TOKENS}


def imdb_id_from_guid(guid: str) -> Optional[str]:
    g = (guid or "").strip()
    m = re.search(r"(?:imdb://)?tt(\d+)", g, re.I)
    if m:
        return m.group(1)
    m = re.search(r"imdb://(\d+)", g, re.I)
    return m.group(1) if m else None


def pick_imdb(
    hits: list[dict[str, Any]],
    title: str,
    year: Optional[str],
    filename: str,
) -> Optional[dict[str, Any]]:
    title_toks = tokens(title)
    if year:
        title_toks.discard(str(year))
    file_toks = tokens(Path(filename).stem)
    scored: list[tuple[tuple[int, int, int, float], dict[str, Any]]] = []
    for h in hits:
        lang = (h.get("SubLanguageID") or "").lower()
        if lang not in ENGLISH_IDS:
            continue
        if (h.get("SubFormat") or "srt").lower() != "srt":
            continue
        movie = h.get("MovieName") or ""
        blob = " ".join(
            [
                movie,
                h.get("SubFileName") or "",
                h.get("MovieReleaseName") or "",
            ]
        )
        blob_toks = tokens(blob)
        movie_toks = tokens(movie)
        if title_toks:
            covered = title_toks & (movie_toks or blob_toks)
            if len(covered) < max(1, len(title_toks) - 1) and not title_toks.issubset(blob_toks):
                continue
        if year and str(year) not in (
            str(h.get("MovieYear") or ""),
            movie,
            h.get("SubFileName") or "",
        ):
            # year mismatch is a soft skip only when MovieYear is present and wrong
            my = str(h.get("MovieYear") or "").strip()
            if my and my != str(year):
                continue
        hi = 0 if str(h.get("SubHearingImpaired") or "0") in ("0", "false", "") else -1
        overlap = len(file_toks & blob_toks)
        try:
            dl = int(h.get("SubDownloadsCnt") or 0)
        except ValueError:
            dl = 0
        try:
            rating = float(h.get("SubRating") or 0)
        except ValueError:
            rating = 0.0
        scored.append(((hi, overlap, dl, rating), h))
    if not scored:
        return None
    scored.sort(key=lambda x: x[0], reverse=True)
    return scored[0][1]


def pick_english(hits: list[dict[str, Any]], oshash: str) -> Optional[dict[str, Any]]:
    good: list[dict[str, Any]] = []
    for h in hits:
        if (h.get("MovieHash") or "").lower() != oshash.lower():
            continue
        lang = (h.get("SubLanguageID") or h.get("LanguageName") or "").lower()
        if lang not in ENGLISH_IDS:
            continue
        fmt = (h.get("SubFormat") or "srt").lower()
        if fmt != "srt":
            continue
        good.append(h)
    if not good:
        return None

    def score(h: dict[str, Any]) -> tuple[int, int, float]:
        hi = 0 if str(h.get("SubHearingImpaired") or "0") in ("0", "false", "") else -1
        try:
            dl = int(h.get("SubDownloadsCnt") or 0)
        except ValueError:
            dl = 0
        try:
            rating = float(h.get("SubRating") or 0)
        except ValueError:
            rating = 0.0
        return (hi, dl, rating)

    good.sort(key=score, reverse=True)
    return good[0]


def strip_ads(text: str) -> str:
    blocks: list[list[str]] = []
    cur: list[str] = []
    for line in text.splitlines():
        if line.strip() == "":
            if cur:
                blocks.append(cur)
                cur = []
        else:
            cur.append(line)
    if cur:
        blocks.append(cur)

    kept: list[list[str]] = []
    for b in blocks:
        blob = "\n".join(b).lower()
        if any(n in blob for n in AD_NEEDLES):
            continue
        kept.append(b)
    out: list[str] = []
    for i, b in enumerate(kept, 1):
        if b and b[0].strip().isdigit():
            b = [str(i)] + b[1:]
        out.append("\n".join(b))
    return "\n\n".join(out) + ("\n" if out else "")


def decode_srt(blob: bytes) -> str:
    if blob.startswith(b"\x1f\x8b"):
        blob = gzip.decompress(blob)
    if blob.startswith(b"\xef\xbb\xbf"):
        blob = blob[3:]
    return blob.decode("utf-8", errors="replace")


def write_srt(path: Path, text: str) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.chmod(tmp, 0o664)
    tmp.replace(path)
    try:
        subprocess.run(
            ["setfacl", "-m", "u:plex:rw", str(path)],
            check=False,
            capture_output=True,
        )
    except OSError:
        pass


def plex_token() -> Optional[str]:
    try:
        r = subprocess.run(
            ["sudo", "grep", "-oP", r'PlexOnlineToken="\K[^"]+', str(PLEX_PREF)],
            check=False,
            capture_output=True,
            text=True,
        )
    except OSError:
        return None
    tok = (r.stdout or "").strip()
    return tok or None


def plex_get_xml(token: str, path: str) -> Optional[ET.Element]:
    url = PLEX_BASE + path
    req = urllib.request.Request(url, headers={"X-Plex-Token": token})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return ET.fromstring(resp.read())
    except (urllib.error.URLError, OSError, ET.ParseError) as e:
        log(f"WARN Plex GET {path} failed: {e}")
        return None


def plex_put(token: str, path: str) -> bool:
    url = PLEX_BASE + path
    req = urllib.request.Request(url, method="PUT", headers={"X-Plex-Token": token})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            resp.read()
        return True
    except (urllib.error.URLError, OSError) as e:
        log(f"WARN Plex PUT {path} failed: {e}")
        return False


def plex_library_parts(token: str) -> list[dict[str, Any]]:
    root = plex_get_xml(token, "/library/sections")
    if root is None:
        return []
    out: list[dict[str, Any]] = []
    for d in root.findall("Directory"):
        if d.get("type") != "movie":
            continue
        key = d.get("key")
        if not key:
            continue
        listing = plex_get_xml(token, f"/library/sections/{key}/all?includeGuids=1")
        if listing is None:
            continue
        for v in listing.findall("Video"):
            countries = [c.get("tag") or "" for c in v.findall("Country")]
            imdb = None
            for g in v.findall("Guid"):
                imdb = imdb_id_from_guid(g.get("id") or "")
                if imdb:
                    break
            if not imdb:
                imdb = imdb_id_from_guid(v.get("guid") or "")
            for part in v.iter("Part"):
                f = part.get("file")
                if not f:
                    continue
                out.append(
                    {
                        "rating_key": v.get("ratingKey"),
                        "title": v.get("title"),
                        "year": v.get("year"),
                        "file": f,
                        "countries": countries,
                        "imdb": imdb,
                    }
                )
    return out


def skip_by_country(countries: list[str]) -> bool:
    if not SKIP_COUNTRIES:
        return False
    tags = {c.strip().lower() for c in countries if c.strip()}
    if not tags:
        return False
    return tags <= SKIP_COUNTRIES or bool(tags & SKIP_COUNTRIES)


def skip_scan_file(path: Path) -> Optional[str]:
    name = path.name
    if SKIP_NAME_RE.search(name):
        return "sample"
    if path.suffix.lower() not in VIDEO_EXT:
        return "not video"
    try:
        size = path.stat().st_size
    except OSError as e:
        return str(e)
    if size < MIN_VIDEO_BYTES:
        return f"small ({size} bytes)"
    lower = name.lower()
    for needle in SKIP_FILENAME_NEEDLES:
        if needle in lower:
            return "filename skip"
    return None


def download_hit(video: Path, hit: dict[str, Any], how: str) -> Optional[Path]:
    url = hit.get("SubDownloadLink") or ""
    if not url:
        log(f"ERR {video.name}: match has no SubDownloadLink")
        return None
    try:
        blob = http_get(url)
        text = strip_ads(decode_srt(blob))
    except (urllib.error.URLError, OSError, ValueError) as e:
        log(f"ERR download {video.name}: {e}")
        return None
    if len(text.encode("utf-8")) < MIN_SRT_BYTES:
        log(f"ERR {video.name}: subtitle too small ({len(text)} chars)")
        return None
    dest = sidecar_target(video)
    write_srt(dest, text)
    log(
        f"OK {dest.name} cues={text.count('-->')} bytes={dest.stat().st_size} "
        f"via {how} from {hit.get('SubFileName')}"
    )
    return dest


def fetch_one(
    video: Path,
    *,
    dry_run: bool,
    state: dict[str, Any],
    force: bool,
    imdb: Optional[str] = None,
    title: str = "",
    year: Optional[str] = None,
) -> str:
    video = video.resolve()
    if not video.is_file():
        log(f"MISS {video} (not a file)")
        return "missing"

    already = existing_sidecar(video)
    if already and not force:
        log(f"SKIP {video.name} (have {already.name})")
        return "exists"

    try:
        oshash, size = movie_hash(video)
    except (OSError, ValueError) as e:
        log(f"ERR hash {video.name}: {e}")
        return "error"

    key = f"{oshash}:{size}"
    prev = state.get(key) or {}
    if not force and prev.get("status") == "none" and prev.get("imdb_tried"):
        log(f"SKIP {video.name} (cached: no English match)")
        return "none"

    log(
        f"SEARCH {video.name} hash={oshash} size={size}"
        + (f" imdb={imdb}" if imdb else "")
    )
    if dry_run:
        return "dry"

    hit: Optional[dict[str, Any]] = None
    how = "hash"
    try:
        hits = search_os(OS_SEARCH_HASH.format(size=size, oshash=oshash))
        hit = pick_english(hits, oshash)
    except (urllib.error.URLError, OSError, ValueError, json.JSONDecodeError) as e:
        log(f"ERR hash-search {video.name}: {e}")
        state[key] = {"status": "error", "ts": int(time.time()), "error": str(e)}
        return "error"

    if hit is None and imdb:
        time.sleep(SLEEP_S)
        how = "imdb"
        try:
            hits = search_os(OS_SEARCH_IMDB.format(imdb=imdb))
            hit = pick_imdb(hits, title or video.stem, year, video.name)
        except (urllib.error.URLError, OSError, ValueError, json.JSONDecodeError) as e:
            log(f"ERR imdb-search {video.name}: {e}")
            state[key] = {"status": "error", "ts": int(time.time()), "error": str(e)}
            return "error"

    if hit is None:
        log(f"NONE {video.name} (no English hash/imdb match)")
        state[key] = {
            "status": "none",
            "ts": int(time.time()),
            "imdb_tried": bool(imdb),
        }
        return "none"

    dest = download_hit(video, hit, how)
    if dest is None:
        return "error"
    state[key] = {
        "status": "ok",
        "ts": int(time.time()),
        "srt": str(dest),
        "name": hit.get("SubFileName"),
        "how": how,
        "imdb_tried": bool(imdb),
    }
    return "ok"


def refresh_plex(token: str, rating_keys: list[str]) -> None:
    seen: set[str] = set()
    for rk in rating_keys:
        if not rk or rk in seen:
            continue
        seen.add(rk)
        if plex_put(token, f"/library/metadata/{rk}/refresh"):
            log(f"PLEX refresh ratingKey={rk}")


def parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Download English .en.srt sidecars for Plex films "
        "(bypasses broken in-app OpenSubtitles)."
    )
    p.add_argument(
        "paths",
        nargs="*",
        help="Video file or directory. Directories are walked for videos.",
    )
    p.add_argument(
        "--scan",
        action="store_true",
        help="Walk the Plex movie library for titles missing a sidecar.",
    )
    p.add_argument("--dry-run", action="store_true", help="Search/plan only; write nothing.")
    p.add_argument(
        "--force",
        action="store_true",
        help="Re-fetch even if a sidecar or cached miss exists.",
    )
    p.add_argument("--limit", type=int, default=0, help="Stop after N attempts (0 = no cap).")
    return p.parse_args(argv)


def collect_path_videos(paths: list[str]) -> list[Path]:
    out: list[Path] = []
    for raw in paths:
        p = Path(raw).expanduser()
        if p.is_dir():
            for child in sorted(p.rglob("*")):
                if child.is_file() and child.suffix.lower() in VIDEO_EXT:
                    if SKIP_NAME_RE.search(child.name):
                        continue
                    out.append(child)
        elif p.is_file():
            out.append(p)
        else:
            log(f"MISS {p} (not found)")
    return out


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    if not args.scan and not args.paths:
        log("ERR pass a video path or --scan")
        return 2

    state = load_state()
    jobs: list[dict[str, Any]] = []

    if args.paths:
        for video in collect_path_videos(args.paths):
            jobs.append({"path": video, "rating_key": None, "imdb": None, "title": "", "year": None})

    token = plex_token()
    parts: list[dict[str, Any]] = []
    if args.scan:
        if not token:
            log("ERR --scan needs a Plex token (Preferences.xml via sudo)")
            return 1
        parts = plex_library_parts(token)
        if not parts:
            log("ERR Plex library listing empty")
            return 1
        for item in parts:
            path = Path(item["file"])
            why = skip_scan_file(path) if path.is_file() else "missing file"
            if why:
                continue
            if skip_by_country(item["countries"]):
                continue
            if existing_sidecar(path) and not args.force:
                continue
            jobs.append(
                {
                    "path": path,
                    "rating_key": item.get("rating_key"),
                    "imdb": item.get("imdb"),
                    "title": item.get("title") or "",
                    "year": item.get("year"),
                }
            )

    # de-dupe by resolved path, keep first rating key
    seen: set[Path] = set()
    uniq: list[dict[str, Any]] = []
    for job in jobs:
        path = job["path"]
        try:
            keyp = path.resolve()
        except OSError:
            keyp = path
        if keyp in seen:
            continue
        seen.add(keyp)
        uniq.append(job)
    jobs = uniq

    if args.limit and args.limit > 0:
        jobs = jobs[: args.limit]

    log(f"jobs={len(jobs)} dry_run={int(args.dry_run)} force={int(args.force)}")
    counts = {"ok": 0, "exists": 0, "none": 0, "skip": 0, "error": 0, "dry": 0, "missing": 0}
    refresh_keys: list[str] = []

    # Fill IMDB/title from Plex when the user passed raw paths.
    if token and args.paths:
        if not parts:
            parts = plex_library_parts(token)
        by_file = {}
        for p in parts:
            try:
                by_file[Path(p["file"]).resolve()] = p
            except OSError:
                continue
        for job in jobs:
            try:
                meta = by_file.get(job["path"].resolve())
            except OSError:
                meta = None
            if not meta:
                continue
            job["rating_key"] = job["rating_key"] or meta.get("rating_key")
            job["imdb"] = job["imdb"] or meta.get("imdb")
            job["title"] = job["title"] or meta.get("title") or ""
            job["year"] = job["year"] or meta.get("year")

    for i, job in enumerate(jobs, 1):
        if i > 1 and not args.dry_run:
            time.sleep(SLEEP_S)
        status = fetch_one(
            job["path"],
            dry_run=args.dry_run,
            state=state,
            force=args.force,
            imdb=job.get("imdb"),
            title=job.get("title") or "",
            year=job.get("year"),
        )
        counts[status] = counts.get(status, 0) + 1
        if status == "ok" and job.get("rating_key"):
            refresh_keys.append(job["rating_key"])
        if i % 5 == 0 or status in ("ok", "error"):
            save_state(state)

    save_state(state)

    if refresh_keys and token and not args.dry_run:
        refresh_plex(token, refresh_keys)

    # Path-mode jobs have no ratingKey until we map them through the library list.
    if token and not args.dry_run and counts.get("ok"):
        if not parts:
            parts = plex_library_parts(token)
        by_file = {Path(p["file"]).resolve(): p.get("rating_key") for p in parts if p.get("file")}
        extra = []
        for job in jobs:
            if job.get("rating_key"):
                continue
            try:
                mapped = by_file.get(job["path"].resolve())
            except OSError:
                mapped = None
            if mapped:
                extra.append(mapped)
        extra = [k for k in extra if k not in refresh_keys]
        if extra:
            refresh_plex(token, extra)

    log(
        "done "
        + " ".join(f"{k}={v}" for k, v in sorted(counts.items()) if v)
    )
    return 1 if counts.get("error") and not counts.get("ok") and not counts.get("exists") else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
