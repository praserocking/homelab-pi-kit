# homelab-pi-kit

Scripts and notes for a Raspberry Pi used as a **LAN hub**: DNS, file shares, media, a status page, and boring nightly maintenance.

This is a kit, not an appliance. Copy the pieces you want. Paths and hostnames in the tree are placeholders (`pi`, `/mnt/media`, `/mnt/bulk`, `http://pi.local`). Put real values in a local env file that never gets committed.

The Pi is **not** the router. DHCP and the default gateway stay on the home router.

## Start here

1. Read **[docs/setup.md](docs/setup.md)** — disks, services, and how the parts fit.
2. Copy `config.example.env` to something like `~/.config/homelab-pi-kit/env` and edit it.
3. Pick scripts from `scripts/`, dashboards from `status/`, notify from `notify/`.
4. Wire times in `cron.example`. Set `CRON_TZ` to the zone you actually live in.

## Layout

| Path | Role |
|------|------|
| [docs/setup.md](docs/setup.md) | Base setup: hub pattern, ports, utils |
| [scripts/daily_cleanup.sh](scripts/daily_cleanup.sh) | Nightly housekeeping (journal, apt, logs, optional Plex cache, eth0 1G bounce — never force speed) |
| [scripts/sync_docs_to_disk.sh](scripts/sync_docs_to_disk.sh) | Copy notes onto the bulk disk |
| [scripts/post_reboot_verify.sh](scripts/post_reboot_verify.sh) | After boot: services + health API |
| [scripts/plex_subs.py](scripts/plex_subs.py) | English `.en.srt` sidecars (OpenSubtitles hash search) |
| [scripts/visa-watch/](scripts/visa-watch/README.md) | Ireland New Delhi visa ODS poller (put your own AVATS numbers in local `config.json`) |
| [status/](status/README.md) | Web dashboard (`pi-monitor`) and SSD1306 OLED slideshow |
| [notify/](notify/README.md) | Telegram send CLI + optional boot “Pi is up” (no chat agent) |
| [notes/usb-storage-quirks.md](notes/usb-storage-quirks.md) | USB disks that drop under UAS |
| [notes/samba-wait-mounts.md](notes/samba-wait-mounts.md) | `smbd` waits for USB mounts |
| [notes/pihole-dnscrypt.md](notes/pihole-dnscrypt.md) | Pi-hole in front of local DoH |
| [examples/fstab.example](examples/fstab.example) | USB disks by UUID, `nofail` |
| [examples/plexmediaserver.service.d/device-name.conf](examples/plexmediaserver.service.d/device-name.conf) | Plex X-Plex-Device workaround on Pi 5 |
| `cron.example` / `config.example.env` | Crontab sketch and env template |

## Hub in one line

Clients use Pi-hole for DNS. Pi-hole talks to dnscrypt-proxy on localhost. Media lives on a USB SSD (`/mnt/media`); downloads and a docs copy live on a bulk disk (`/mnt/bulk`). Samba waits for both mounts. Plex, Transmission, pi-monitor, and an optional OLED sit on top.

## Cron sketch

Nightly cleanup in the small hours, docs sync after that, dashboards always-on, optional weekly subtitle scan. Exact hours are yours.

## What this repo is not

No live credentials, no personal inventory, no private lab history. Telegram here is **send-only**. Do not commit `telegram.env`, `.env`, disk UUIDs, real visa application numbers, downloaded `.ods` files, or a dump of a real crontab.

## A note from 35,000 ft

**28 Nov 2026** — first public commits for this kit went up on Qatar Airways **QR17** (Doha → Dublin) over Starlink Wi-Fi, SSH back to a Pi on the ground. In-flight internet that actually works is a quiet revolution. If you can push from a seatback table, you can run a homelab from anywhere.

## License

[MIT](LICENSE)
