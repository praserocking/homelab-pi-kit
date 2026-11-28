# homelab-pi-kit

Reusable scripts and notes for running a Raspberry Pi as a small homelab.

Copy what you need. Paths and hostnames are placeholders (`pi`, `/mnt/media`, `/mnt/bulk`, `http://pi.local`). Put real values in a local env file that is not committed.

How the box is wired (DNS, disks, Samba, Plex, status, cron): **[docs/setup.md](docs/setup.md)**.

## What’s in here

- `scripts/daily_cleanup.sh` — nightly housekeeping: journal vacuum, apt, log/temp prune, optional Plex cache trim, disk/service snapshot, eth0 bounce if a 1G link stuck at 100 Mb/s (never force speed)
- `scripts/sync_docs_to_disk.sh` — copy a list of notes onto a bulk disk
- `scripts/post_reboot_verify.sh` — after boot, print service + health snapshot
- `status/pi-monitor` — web dashboard + `/api/health` + thermal history
- `status/oled-stats` — SSD1306 desk slideshow that can read that health API
- `notify/` — Telegram send CLI + optional boot “Pi is up” (no chat agent)
- `scripts/plex_subs.py` — English `.en.srt` sidecars via OpenSubtitles hash search
- `notes/` — USB UAS quirks, Samba wait-for-mounts, Pi-hole + dnscrypt
- `docs/setup.md` — base layout of the hub and which util does what
- `examples/` — fstab (`nofail` USB disks), Plex device-name drop-in
- `cron.example` and `config.example.env`
- MIT `LICENSE`

See `status/README.md` for the dashboards.

## What this repo is not

No live credentials, no personal inventory, no private lab history.

## Cron sketch

Nightly cleanup in the small hours, docs sync after that, dashboard always-on. Times are yours — set `CRON_TZ` to the zone you actually live in.
