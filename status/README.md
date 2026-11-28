# Status pages

Two views of the same lab: a browser dashboard and a tiny desk OLED.

## pi-monitor (web)

Flask app on port 8080 (override with `PI_MONITOR_PORT`).

- `/` live dashboard (CPU, disks, services, Pi-hole, NIC)
- `/thermal` 15-minute temperature history (SQLite, 30 days)
- `/api/stats` full JSON snapshot
- `/api/health` cheap health for scripts and the OLED (503 only if critical)

Setup:

    cd status/pi-monitor
    python3 -m venv venv
    ./venv/bin/pip install -r requirements.txt
    # edit config.example.env → ~/.config/homelab-pi-kit/env
    sudo cp pi-monitor.service /etc/systemd/system/
    sudo systemctl enable --now pi-monitor

Point `PI_LAN_URL` at the hostname you use on the LAN (`http://pi.local` is the placeholder). Disk paths default to `/mnt/media` and `/mnt/bulk`.

## oled-stats (SSD1306 128×64 I2C)

Slideshow: CPU/temp, memory/disk, Pi-hole today, uptime/IP, internet up/down. Extra slides when pi-monitor is unhappy, Transmission is downloading, or Plex is playing.

Wiring (typical): VDD 3.3 V only, GND, SDA, SCL. Address `0x3C` on I2C1.

    sudo apt install python3-pip python3-pil
    pip3 install --user -r status/oled-stats/requirements.txt
    cp status/oled-stats/env.example status/oled-stats/.env
    chmod 600 status/oled-stats/.env
    sudo cp status/oled-stats/oled-stats.service /etc/systemd/system/
    sudo systemctl enable --now oled-stats

Keep the unit at Nice 10 / 10% CPU / 64M so it stays out of the way of media and DNS.
