# Base setup — Pi as a home hub

This is the pattern the scripts in this repo assume. It is a **LAN hub**, not the router: DHCP and default gateway stay on the home router. `ip_forward` stays off.

Placeholders used everywhere: user `pi`, hostname `pi.local`, media disk `/mnt/media`, bulk disk `/mnt/bulk`. Swap in your own.

## Hardware sketch

- Raspberry Pi 5 (4 GB is enough for this stack), Debian Bookworm
- Wired Ethernet on `eth0` at **1 Gb/s**. Leave Wi‑Fi down if you do not need it.
- OS on microSD. Two USB disks: a faster one for media, a slower one for downloads and notes.
- Optional: SSD1306 128×64 OLED on I2C1 address `0x3C` — **3.3 V only**

If `eth0` comes back at 100 Mb/s after a flap, bounce the link (`ip link down` / 5s / `up`). Do **not** force `ethtool` speed 1000 — a bad cable then fails to link at all. Nightly cleanup does that bounce when needed. See `scripts/daily_cleanup.sh`.

## Disks

Mount USB volumes by UUID, `nofail`, so a missing disk does not stall boot.

| Mount | Typical role |
|-------|----------------|
| `/` | OS, home, Plex metadata |
| `/mnt/media` | Plex library + Samba media share (`noatime` is fine on SSD) |
| `/mnt/bulk` | Downloads, extra Samba share, a copy of lab notes |

Some USB–SATA bridges drop under UAS. If the media disk vanishes under load, see `notes/usb-storage-quirks.md`. Example fstab lines: `examples/fstab.example`.

Give the media tree an ACL so Plex can write sidecars (`u:plex:rwx` and a default ACL). “File missing” in Plex is almost always an unmounted disk, not ACL.

## Service stack

| What | Port | Notes |
|------|------|--------|
| SSH | 22 | |
| Pi-hole | 53, 80 | v6 serves its own admin UI on :80 — do not also run lighttpd |
| dnscrypt-proxy | 5053 localhost | Pi-hole upstream (DoH) |
| Samba | 139, 445 | `smbd` waits for both USB mounts |
| Plex | 32400 | Library on `/mnt/media` |
| Transmission | 9091 web, 51413 peer | Downloads on `/mnt/bulk`. RPC often **blocks localhost** — use the LAN hostname |
| pi-monitor | 8080 | Dashboard + `/api/health` |
| OLED slideshow | — | `status/oled-stats` |
| WayVNC (optional) | 5900 | Desktop, if you installed one |

DNS path (detail: `notes/pihole-dnscrypt.md`):

    clients → Pi-hole :53 → dnscrypt-proxy :5053 → a DoH resolver

If the LAN has no useful IPv6, Pi-hole `filter-AAAA` avoids broken AAAA answers. Leave gravity updates to Pi-hole’s own cron.

## Samba

Two shares is enough: media disk and bulk disk, plus `homes` if you want it. SMB2+, sendfile, AIO, `strict sync = no`, and `fruit` if you have Macs.

Make `smbd` wait on the USB mounts (`notes/samba-wait-mounts.md`). If `nmbd` is up and `smbd` is down, a required mount dropped — remount, then start `smbd`.

A healthy 1G wired copy to the media share is roughly 80–110 MB/s. `iperf3` from a wired PC around 900 Mbps means the link is fine; Samba will not hit line rate.

## Plex and Transmission

- Install Plex from `https://repo.plex.tv/deb/` (the old `downloads.plex.tv/repo/deb` path 404s).
- If outbound Plex fetches fail, set `PLEX_MEDIA_SERVER_INFO_DEVICE` in a systemd drop-in to a boring stable name. The stock device-tree string has broken fetches on some Pi 5s. Copy `examples/plexmediaserver.service.d/device-name.conf`.
- In-app OpenSubtitles can RST the TLS handshake (`RemoteAssetFetcher` **-35**). Use `scripts/plex_subs.py` instead: hash search, write `Movie.en.srt`, refresh the item.
- 4K Direct Play is fine on 1G. Transcode is CPU-bound on a Pi 5 — avoid it when you can.
- Transmission RPC: whitelist the LAN, not `127.0.0.1`, if the daemon is set that way. OLED and scripts should use `PI_LAN_URL`.

## Status pages (this repo)

Two views of the same box — see `status/README.md`.

1. **pi-monitor** — browser dashboard, `/api/stats`, `/api/health` (503 only if critical), `/thermal` history.
2. **OLED** — CPU, memory/disk, Pi-hole today, uptime/IP, internet up/down; extra slides when health is bad, torrents are active, or Plex is playing. Cap the unit (Nice 10, 10% CPU, 64M).

`curl -sS http://127.0.0.1:8080/api/health` is the cheap check scripts and the OLED use.

## Home utilities in this kit

| Util | What it does |
|------|----------------|
| `scripts/daily_cleanup.sh` | Journal vacuum, apt, log/temp prune, optional Plex cache trim, disk/service snapshot, eth0 1G bounce |
| `scripts/sync_docs_to_disk.sh` | Copy a list of notes onto the bulk disk (survives a dead microSD) |
| `scripts/post_reboot_verify.sh` | After boot: services + health API |
| `scripts/plex_subs.py` | English sidecar SRTs for Plex |
| `scripts/visa-watch` | Poll Ireland New Delhi visa ODS; local `config.json` only |
| `notify/tg-notify` | One-way Telegram messages from cron/scripts |
| `notify/reboot_notify.sh` | “Pi is up” after network-online |
| `status/pi-monitor` | Web status |
| `status/oled-stats` | Desk panel |
| `notes/usb-storage-quirks.md` | UAS drop workaround |
| `notes/samba-wait-mounts.md` | smbd vs USB mounts |
| `notes/pihole-dnscrypt.md` | Pi-hole in front of local DoH |
| `examples/fstab.example` | USB disks by UUID, `nofail` |
| `examples/plexmediaserver.service.d/device-name.conf` | Plex X-Plex-Device workaround |

Wire them with `cron.example` and `config.example.env`. Set `CRON_TZ` to the zone you actually live in. Cleanup in the small hours, docs sync after that, optional weekly subs scan.

Telegram here is **send-only**. A bot token belongs in `~/.config/homelab-pi-kit/telegram.env` (`chmod 600`), never in git.

## Optional extras (not in this repo)

A second tiny Pi can be a watchdog that is not this machine (probe DNS/Plex/Samba). Do not clone the whole hub onto it.

Keep the router doing DHCP. Give the hub a reserved LAN address on the router if you want a stable `pi.local` / DNS target.

## What not to copy blindly

Do not publish live tokens, chat ids, disk UUIDs, or a dump of your real crontab. This repo’s examples are placeholders on purpose.
