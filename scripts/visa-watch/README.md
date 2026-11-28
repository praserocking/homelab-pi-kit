# Ireland New Delhi visa ODS watcher

The embassy page publishes a spreadsheet most mornings (about 10:15–11:00 India time) with decisions through the previous day. This script polls that window, downloads the `.ods` once it covers yesterday, looks up the AVATS numbers in `config.json`, and can send the result through `notify/tg-notify`.

It stops polling for the day when yesterday’s list is in. Daily Telegram stops after every configured number has a published decision.

## Setup

    cd scripts/visa-watch
    cp config.example.json config.json
    # put your application numbers in app_numbers — do not commit config.json

Optional: point `TG_NOTIFY` at the send CLI if it is not at `notify/tg-notify`.

## Run

    python3 watch_visa.py --once --dry-run
    python3 watch_visa.py --once --notify
    ./run.sh

Cron (India morning window). If `CRON_TZ` is already Asia/Kolkata:

    15 10 * * * /home/pi/homelab-pi-kit/scripts/visa-watch/run.sh

If `CRON_TZ` is Europe/Dublin, start at 04:45 so the India window is covered year-round (Irish summer starts an hour early; the script waits until 11:00 IST).

Do not commit `config.json`, `state.json`, or downloaded `.ods` files. Dummy number in the example is `00000000`.
