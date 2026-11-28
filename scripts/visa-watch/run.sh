#!/usr/bin/env bash
# Poll the Ireland New Delhi visa ODS during the embassy morning window.
set -u

export HOME="${HOME:-/home/pi}"
export PATH="${HOME}/.local/bin:/usr/local/bin:/usr/bin:/bin"
export TZ="${VISA_TZ:-Asia/Kolkata}"
export TERM="${TERM:-dumb}"

DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$DIR" || exit 1

if [[ ! -f "$DIR/config.json" ]]; then
  echo "copy config.example.json to config.json and put your AVATS numbers in it" >&2
  exit 1
fi

exec /usr/bin/flock -n "$DIR/watch.lock" /usr/bin/python3 "$DIR/watch_visa.py" --window "$@"
