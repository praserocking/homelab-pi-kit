# Telegram notify

Send-only helper for cron and boot. This is not a chat bot and does not run a shell.

    cp config.example.env ~/.config/homelab-pi-kit/telegram.env
    chmod 600 ~/.config/homelab-pi-kit/telegram.env
    ln -sf /home/pi/homelab-pi-kit/notify/tg-notify ~/.local/bin/tg-notify
    tg-notify --test
    tg-notify --level warn "disk is getting full"

Create a bot with @BotFather, add it to a private channel with Post Messages, then put the bot token and chat id in `telegram.env`. Never commit that file.

Optional boot note: install `pi-reboot-notify.service` so a short “Pi is up” message goes out after network is online.
