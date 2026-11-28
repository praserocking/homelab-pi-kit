#!/usr/bin/env python3
"""Generic Telegram channel notifier for the Pi.

Usage (CLI):
  tg-notify "Disk almost full on media disk"
  tg-notify --title "Plex" --level warn "Transcoder stalled"
  tg-notify --parse-mode HTML "<b>OK</b> backup finished"
  echo "from stdin" | tg-notify -
  python3 notify.py --test

Usage (Python):
  from notify import send, TelegramNotifier
  send("Hello from a script")
  TelegramNotifier().send("Alert", title="pi-monitor", level="crit")
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

# ── defaults ─────────────────────────────────────────────────────────────────

DEFAULT_CONFIG_PATHS = (
    Path.home() / ".config" / "homelab-pi-kit" / "telegram.env",
    Path(__file__).resolve().parent / "config.env",
    Path("/etc/homelab-pi-kit/telegram.env"),
)

API_BASE = "https://api.telegram.org"
MAX_MESSAGE_LEN = 4096  # Telegram hard limit

LEVEL_PREFIX = {
    "info": "ℹ️",
    "ok": "✅",
    "warn": "⚠️",
    "crit": "🚨",
    "error": "❌",
    "debug": "🔧",
}


# ── config ───────────────────────────────────────────────────────────────────

def _parse_env_file(path: Path) -> dict[str, str]:
    """Minimal KEY=VALUE loader (no shell expansion)."""
    out: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            continue
        key, _, val = line.partition("=")
        key = key.strip()
        val = val.strip()
        # strip matching quotes
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        out[key] = val
    return out


def load_config(config_path: Optional[str | Path] = None) -> dict[str, str]:
    """Load bot token + chat id from env file and process environment.

    Process env wins over file values so systemd/cron can override.
    """
    cfg: dict[str, str] = {}

    if config_path:
        p = Path(config_path).expanduser()
        if not p.is_file():
            raise FileNotFoundError(f"Config file not found: {p}")
        cfg.update(_parse_env_file(p))
    else:
        for p in DEFAULT_CONFIG_PATHS:
            if p.is_file():
                cfg.update(_parse_env_file(p))
                break

    # Environment overrides file
    for key in (
        "TELEGRAM_BOT_TOKEN",
        "TELEGRAM_CHAT_ID",
        "TELEGRAM_PARSE_MODE",
        "TELEGRAM_DISABLE_NOTIFICATION",
        "TELEGRAM_MESSAGE_THREAD_ID",
    ):
        if key in os.environ and os.environ[key] != "":
            cfg[key] = os.environ[key]

    return cfg


# ── client ───────────────────────────────────────────────────────────────────

@dataclass
class TelegramNotifier:
    bot_token: str
    chat_id: str
    parse_mode: str = ""  # "", "HTML", or "MarkdownV2"
    disable_notification: bool = False
    message_thread_id: Optional[int] = None
    timeout: float = 15.0

    @classmethod
    def from_config(cls, config_path: Optional[str | Path] = None) -> "TelegramNotifier":
        cfg = load_config(config_path)
        token = (cfg.get("TELEGRAM_BOT_TOKEN") or "").strip()
        chat_id = (cfg.get("TELEGRAM_CHAT_ID") or "").strip()
        if not token:
            raise ValueError(
                "TELEGRAM_BOT_TOKEN is missing. "
                "Create a bot with @BotFather and put the token in config.env"
            )
        if not chat_id:
            raise ValueError(
                "TELEGRAM_CHAT_ID is missing. "
                "Add the bot as channel admin and set the channel id (often -100…)"
            )
        parse_mode = (cfg.get("TELEGRAM_PARSE_MODE") or "").strip()
        quiet = (cfg.get("TELEGRAM_DISABLE_NOTIFICATION") or "").strip().lower() in (
            "1",
            "true",
            "yes",
            "on",
        )
        thread_raw = (cfg.get("TELEGRAM_MESSAGE_THREAD_ID") or "").strip()
        thread_id = int(thread_raw) if thread_raw else None
        return cls(
            bot_token=token,
            chat_id=chat_id,
            parse_mode=parse_mode,
            disable_notification=quiet,
            message_thread_id=thread_id,
        )

    def _api(
        self,
        method: str,
        payload: Optional[dict[str, Any]] = None,
        *,
        timeout: Optional[float] = None,
    ) -> dict[str, Any]:
        url = f"{API_BASE}/bot{self.bot_token}/{method}"
        payload = payload or {}
        data = urllib.parse.urlencode(
            {k: v for k, v in payload.items() if v is not None and v != ""}
        ).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=data,
            method="POST",
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        t = self.timeout if timeout is None else timeout
        try:
            with urllib.request.urlopen(req, timeout=t) as resp:
                body = resp.read().decode("utf-8")
        except urllib.error.HTTPError as e:
            err_body = e.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"Telegram API HTTP {e.code}: {err_body}") from e
        except urllib.error.URLError as e:
            raise RuntimeError(f"Network error calling Telegram: {e.reason}") from e

        try:
            parsed = json.loads(body)
        except json.JSONDecodeError as e:
            raise RuntimeError(f"Invalid JSON from Telegram: {body[:200]}") from e

        if not parsed.get("ok"):
            raise RuntimeError(f"Telegram API error: {parsed}")
        return parsed

    def format_message(
        self,
        text: str,
        *,
        title: Optional[str] = None,
        level: Optional[str] = None,
        hostname: bool = True,
    ) -> str:
        parts: list[str] = []
        if level:
            icon = LEVEL_PREFIX.get(level.lower(), "")
            label = level.upper()
            parts.append(f"{icon} {label}".strip() if icon else label)
        if title:
            parts.append(title)
        if hostname:
            host = os.uname().nodename
            parts.append(f"[{host}]")
        header = " · ".join(parts)
        if header:
            return f"{header}\n{text}".strip()
        return text.strip()

    def send(
        self,
        text: str,
        *,
        title: Optional[str] = None,
        level: Optional[str] = None,
        parse_mode: Optional[str] = None,
        disable_notification: Optional[bool] = None,
        hostname: bool = True,
        raw: bool = False,
    ) -> dict[str, Any]:
        """Send a message to the configured channel. Returns Telegram API result."""
        if not raw:
            text = self.format_message(text, title=title, level=level, hostname=hostname)

        # Truncate safely (keep end for most recent context in long logs)
        if len(text) > MAX_MESSAGE_LEN:
            text = "…\n" + text[-(MAX_MESSAGE_LEN - 2) :]

        payload: dict[str, Any] = {
            "chat_id": self.chat_id,
            "text": text,
            "disable_web_page_preview": "true",
        }
        mode = parse_mode if parse_mode is not None else self.parse_mode
        if mode:
            payload["parse_mode"] = mode
        quiet = (
            self.disable_notification
            if disable_notification is None
            else disable_notification
        )
        if quiet:
            payload["disable_notification"] = "true"
        if self.message_thread_id is not None:
            payload["message_thread_id"] = str(self.message_thread_id)

        return self._api("sendMessage", payload)

    def get_me(self) -> dict[str, Any]:
        return self._api("getMe", {})

    def get_chat(self) -> dict[str, Any]:
        return self._api("getChat", {"chat_id": self.chat_id})

    def delete_webhook(self, *, drop_pending: bool = False) -> dict[str, Any]:
        return self._api(
            "deleteWebhook",
            {"drop_pending_updates": "true" if drop_pending else "false"},
        )

    def get_updates(
        self,
        *,
        offset: Optional[int] = None,
        timeout: int = 25,
        allowed_updates: Optional[list[str]] = None,
    ) -> list[dict[str, Any]]:
        """Long-poll getUpdates. `timeout` is Telegram's long-poll seconds."""
        payload: dict[str, Any] = {
            "timeout": str(timeout),
            "limit": "50",
        }
        if offset is not None:
            payload["offset"] = str(offset)
        if allowed_updates is not None:
            payload["allowed_updates"] = json.dumps(allowed_updates)
        # HTTP timeout must exceed Telegram long-poll timeout
        http_timeout = float(timeout) + 15.0
        result = self._api("getUpdates", payload, timeout=http_timeout)
        return list(result.get("result") or [])

    def send_chat(
        self,
        chat_id: str | int,
        text: str,
        *,
        reply_to_message_id: Optional[int] = None,
        disable_notification: bool = False,
    ) -> dict[str, Any]:
        """Send a plain message to any chat (channel, group, or DM)."""
        if len(text) > MAX_MESSAGE_LEN:
            text = text[: MAX_MESSAGE_LEN - 20] + "\n…(truncated)"
        payload: dict[str, Any] = {
            "chat_id": str(chat_id),
            "text": text,
            "disable_web_page_preview": "true",
        }
        if reply_to_message_id is not None:
            payload["reply_to_message_id"] = str(reply_to_message_id)
        if disable_notification:
            payload["disable_notification"] = "true"
        return self._api("sendMessage", payload)

    def set_my_commands(self, commands: list[tuple[str, str]]) -> dict[str, Any]:
        body = [{"command": c, "description": d} for c, d in commands]
        return self._api("setMyCommands", {"commands": json.dumps(body)})


def send(text: str, **kwargs: Any) -> dict[str, Any]:
    """One-liner helper using default config paths / env."""
    return TelegramNotifier.from_config().send(text, **kwargs)


# ── CLI ──────────────────────────────────────────────────────────────────────

def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="tg-notify",
        description="Send a notification to your Telegram channel.",
    )
    p.add_argument(
        "message",
        nargs="?",
        help='Message text. Use "-" to read from stdin.',
    )
    p.add_argument(
        "-c",
        "--config",
        help="Path to config.env (default: ~/.config/homelab-pi-kit/telegram.env)",
    )
    p.add_argument("-t", "--title", help="Optional title prefix")
    p.add_argument(
        "-l",
        "--level",
        choices=sorted(LEVEL_PREFIX.keys()),
        help="Severity icon/label",
    )
    p.add_argument(
        "--parse-mode",
        choices=["", "HTML", "MarkdownV2", "Markdown"],
        default=None,
        help="Override parse mode for this message",
    )
    p.add_argument(
        "--quiet",
        action="store_true",
        help="Send silently (no phone notification sound)",
    )
    p.add_argument(
        "--no-hostname",
        action="store_true",
        help="Do not prepend the machine hostname",
    )
    p.add_argument(
        "--raw",
        action="store_true",
        help="Send message text as-is (no title/level/hostname formatting)",
    )
    p.add_argument(
        "--test",
        action="store_true",
        help="Verify bot token + chat and send a test message",
    )
    p.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Print raw Telegram API JSON response",
    )
    return p


def main(argv: Optional[list[str]] = None) -> int:
    args = _build_parser().parse_args(argv)

    try:
        notifier = TelegramNotifier.from_config(args.config)
    except (ValueError, FileNotFoundError) as e:
        print(f"error: {e}", file=sys.stderr)
        print(
            "hint: copy config.example.env → config.env and fill in token + chat id",
            file=sys.stderr,
        )
        return 2

    if args.test:
        try:
            me = notifier.get_me()["result"]
            chat = notifier.get_chat()["result"]
            result = notifier.send(
                "Telegram messenger is configured and working.",
                title="homelab-pi-kit",
                level="ok",
                hostname=True,
            )
        except RuntimeError as e:
            print(f"error: {e}", file=sys.stderr)
            return 1
        uname = me.get("username") or me.get("first_name") or "?"
        chat_title = chat.get("title") or chat.get("username") or chat.get("id")
        print(f"bot: @{uname}  chat: {chat_title} ({notifier.chat_id})")
        print("test message sent.")
        if args.as_json:
            print(json.dumps(result, indent=2))
        return 0

    if args.message is None:
        print("error: message required (or use --test)", file=sys.stderr)
        return 2

    if args.message == "-":
        text = sys.stdin.read()
    else:
        text = args.message

    if not text.strip():
        print("error: empty message", file=sys.stderr)
        return 2

    try:
        result = notifier.send(
            text,
            title=args.title,
            level=args.level,
            parse_mode=args.parse_mode,
            disable_notification=True if args.quiet else None,
            hostname=not args.no_hostname,
            raw=args.raw,
        )
    except RuntimeError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1

    if args.as_json:
        print(json.dumps(result, indent=2))
    else:
        mid = result.get("result", {}).get("message_id", "?")
        print(f"sent (message_id={mid})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
