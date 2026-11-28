#!/usr/bin/env python3
"""ASF Telegram Bot — control ArchiSteamFarm from Telegram.

A rewrite of dmcallejo/ASFBot (GPL-3.0) with an owner-ID allowlist,
persisted idle-game management, a public-IP helper and a generic
command passthrough.

Licensed under GPL-3.0. See README.md.
"""

from __future__ import annotations

import functools
import html
import logging
import os
import sys
from typing import Any, Dict, List, Optional

import requests
import telebot

from asf_client import ASFAuthError, ASFClient, ASFError, ASFUnreachable

__version__ = "1.0.0"

MAX_MESSAGE_LEN = 4000
MAX_IDLE_GAMES = 32  # Steam's own limit for GamesPlayedWhileIdle

LOG = logging.getLogger("asfbot")


# --------------------------------------------------------------------- config


def _env(name: str, default: str = "") -> str:
    return (os.environ.get(name) or default).strip()


def _split(value: str) -> List[str]:
    return [part.strip() for part in value.replace(";", ",").split(",") if part.strip()]


LOG_LEVEL = _env("LOG_LEVEL", "INFO").upper()

TOKEN = _env("TELEGRAM_BOT_TOKEN")
ALLOWED_IDS = {int(item) for item in _split(_env("ALLOWED_USER_IDS")) if item.isdigit()}
ALLOWED_NAMES = {item.lstrip("@").lower() for item in _split(_env("ALLOWED_USERNAMES"))}
# Legacy variable from the original ASFBot, kept for backwards compatibility.
ALLOWED_NAMES |= {item.lstrip("@").lower() for item in _split(_env("TELEGRAM_USER_ALIAS"))}

ASF_BASE_URL = _env("ASF_IPC_URL") or "http://{}:{}".format(
    _env("ASF_IPC_HOST", "127.0.0.1"), _env("ASF_IPC_PORT", "1242")
)
ASF_PASSWORD = _env("ASF_IPC_PASSWORD") or None
DEFAULT_BOT = _env("ASF_BOT_NAME") or None

logging.basicConfig(
    level=getattr(logging, LOG_LEVEL, logging.INFO),
    format="%(asctime)s %(levelname)-7s %(name)s | %(message)s",
    stream=sys.stdout,
)

ASF = ASFClient(ASF_BASE_URL, password=ASF_PASSWORD)
bot = telebot.TeleBot(TOKEN, parse_mode="HTML", disable_web_page_preview=True)


# --------------------------------------------------------------------- helpers


def authorized(message: telebot.types.Message) -> bool:
    """Owner check. Numeric IDs are preferred: usernames can be changed."""
    user = message.from_user
    if user is None:
        return False
    if ALLOWED_IDS and user.id in ALLOWED_IDS:
        return True
    return bool(ALLOWED_NAMES and (user.username or "").lower() in ALLOWED_NAMES)


def esc(value: Any) -> str:
    return html.escape(str(value), quote=False)


def reply(message: telebot.types.Message, text: str) -> None:
    """Send HTML, falling back to chunked plain text for very long output."""
    if len(text) <= MAX_MESSAGE_LEN:
        bot.reply_to(message, text, parse_mode="HTML", disable_web_page_preview=True)
        return
    for offset in range(0, len(text), MAX_MESSAGE_LEN):
        bot.send_message(
            message.chat.id,
            text[offset : offset + MAX_MESSAGE_LEN],
            parse_mode=None,
            disable_web_page_preview=True,
        )


def safe(handler):
    """Owner gate + uniform error handling for every command."""

    @functools.wraps(handler)
    def wrapper(message: telebot.types.Message, *args, **kwargs):
        user = message.from_user
        if not authorized(message):
            LOG.warning(
                "Rejected command from id=%s username=%s text=%r",
                getattr(user, "id", None),
                getattr(user, "username", None),
                (message.text or "")[:80],
            )
            return
        try:
            return handler(message, *args, **kwargs)
        except ASFUnreachable:
            reply(message, "⚠️ ASF is unreachable. Is the container running?")
        except ASFAuthError:
            reply(message, "⚠️ ASF rejected the IPC password (401/403).")
        except ASFError as exc:
            reply(message, f"⚠️ ASF error: {esc(exc)}")
        except Exception:  # noqa: BLE001 - last-resort guard
            LOG.exception("Handler %s failed", handler.__name__)
            reply(message, "⚠️ Unexpected error, check the bot logs.")

    return wrapper


def resolve_bot(name: Optional[str] = None) -> str:
    if name:
        return name
    if DEFAULT_BOT:
        return DEFAULT_BOT
    names = sorted(ASF.bots().keys())
    if len(names) == 1:
        return names[0]
    raise ASFError(
        "Multiple bots configured — name one or set ASF_BOT_NAME. Known: " + ", ".join(names)
    )


def run_command(command: str) -> str:
    result = ASF.command(command)
    text = result.get("Result") or result.get("Message") or "(no output)"
    return str(text).strip()


# -------------------------------------------------------------------- commands

HELP_TEXT = """<b>ASF Telegram Bot</b> v{version}

<b>Status</b>
/status [bot] — ASF status of a bot
/bots — every bot with its online state
/version — ASF and bot version

<b>Idle games</b> (<code>GamesPlayedWhileIdle</code>, persisted)
/idle — show the list
/idle add &lt;appid...&gt; — add games
/idle rm &lt;appid...&gt; — remove games

<b>Control</b>
/play &lt;appid...&gt; — manual play (until /reset or /resume)
/pause — pause card farming
/resume — resume card farming
/reset — reset manual play

<b>Utilities</b>
/ip — public IP of the ASF host

<b>Anything else</b>
<code>!command args</code> is forwarded to ASF as-is,
e.g. <code>!fq</code>, <code>!2fa</code>, <code>!owns ASF name/Witcher</code>.
""".format(version=__version__)


@bot.message_handler(commands=["start", "help"])
@safe
def cmd_help(message: telebot.types.Message) -> None:
    reply(message, HELP_TEXT)


@bot.message_handler(commands=["status"])
@safe
def cmd_status(message: telebot.types.Message) -> None:
    parts = message.text.split(maxsplit=1)
    name = parts[1].strip() if len(parts) > 1 else resolve_bot()
    reply(message, "<pre>" + esc(run_command(f"status {name}")) + "</pre>")


@bot.message_handler(commands=["bots"])
@safe
def cmd_bots(message: telebot.types.Message) -> None:
    lines = []
    for name, data in sorted(ASF.bots().items()):
        state = "🟢 online" if data.get("IsConnectedAndLoggedOn") else "🔴 offline"
        config = data.get("BotConfig") or {}
        enabled = "enabled" if config.get("Enabled") else "disabled in config"
        lines.append(
            f"<b>{esc(name)}</b> — {state}, {enabled}, "
            f"{len(config.get('GamesPlayedWhileIdle') or [])} idle game(s)"
        )
    reply(message, "\n".join(lines) or "No bots configured.")


@bot.message_handler(commands=["version"])
@safe
def cmd_version(message: telebot.types.Message) -> None:
    info = ASF.asf_info()
    reply(
        message,
        f"ASF <b>{esc(info.get('Version'))}</b> ({esc(info.get('BuildVariant'))})\n"
        f"Bot <b>{__version__}</b>",
    )


@bot.message_handler(commands=["ip"])
@safe
def cmd_ip(message: telebot.types.Message) -> None:
    address = None
    for url in ("https://checkip.amazonaws.com", "https://api.ipify.org"):
        try:
            response = requests.get(url, timeout=10)
            response.raise_for_status()
            address = response.text.strip()
            break
        except requests.RequestException:
            continue
    if not address:
        reply(message, "⚠️ Could not determine the public IP.")
        return
    reply(message, f"Public IP: <code>{esc(address)}</code>")


@bot.message_handler(commands=["idle"])
@safe
def cmd_idle(message: telebot.types.Message) -> None:
    parts = message.text.split()[1:]
    action = parts[0].lower() if parts else "show"

    appids: List[int] = []
    for token in parts[1:]:
        token = token.strip(",")
        if not token.isdigit():
            reply(message, "AppIDs must be numbers.")
            return
        appids.append(int(token))

    name = resolve_bot()
    current = ASF.idle_games(name)

    if action in ("show", "list"):
        listing = ", ".join(str(app) for app in current) or "(empty)"
        reply(message, f"GamesPlayedWhileIdle for <b>{esc(name)}</b>:\n<code>{listing}</code>")
        return

    if action not in ("add", "rm", "remove"):
        reply(message, "Usage:\n/idle\n/idle add &lt;appid...&gt;\n/idle rm &lt;appid...&gt;")
        return
    if not appids:
        reply(message, "No AppID given.")
        return

    if action == "add":
        updated = current + [app for app in appids if app not in current]
    else:
        updated = [app for app in current if app not in appids]

    if len(updated) > MAX_IDLE_GAMES:
        reply(message, f"Steam allows at most {MAX_IDLE_GAMES} idle games; nothing changed.")
        return

    ASF.set_idle_games(name, updated)
    listing = ", ".join(str(app) for app in updated) or "(empty)"
    note = "" if ASF.wait_online(name, timeout=20) else (
        "\n\n⚠️ Bot did not come back online — it may be disabled in its config."
    )
    reply(message, f"GamesPlayedWhileIdle for <b>{esc(name)}</b>:\n<code>{listing}</code>{note}")


@bot.message_handler(commands=["play"])
@safe
def cmd_play(message: telebot.types.Message) -> None:
    parts = message.text.split(maxsplit=1)
    if len(parts) < 2:
        reply(message, "Usage: /play &lt;appid...&gt;")
        return
    reply(message, "<pre>" + esc(run_command(f"play {resolve_bot()} {parts[1]}")) + "</pre>")


@bot.message_handler(commands=["pause", "resume", "reset"])
@safe
def cmd_farming(message: telebot.types.Message) -> None:
    command = message.text.split()[0].lstrip("/").split("@")[0]
    reply(message, "<pre>" + esc(run_command(f"{command} {resolve_bot()}")) + "</pre>")


@bot.message_handler(func=lambda msg: bool(msg.text) and msg.text[0] in "!/")
@safe
def cmd_passthrough(message: telebot.types.Message) -> None:
    command = message.text.lstrip("!/").strip()
    if not command:
        reply(message, "Empty command. See /help.")
        return
    reply(message, "<pre>" + esc(run_command(command)) + "</pre>")


@bot.message_handler(content_types=["text"])
@safe
def cmd_unknown(message: telebot.types.Message) -> None:
    reply(message, "Unknown command. See /help, or send <code>!command args</code>.")


# ----------------------------------------------------------------------- start


def main() -> int:
    if not TOKEN:
        LOG.critical("TELEGRAM_BOT_TOKEN is not set.")
        return 1
    if not ALLOWED_IDS and not ALLOWED_NAMES:
        LOG.critical(
            "No owner allowlist configured. Set ALLOWED_USER_IDS (recommended) "
            "or ALLOWED_USERNAMES — the bot refuses to run open to everyone."
        )
        return 1

    try:
        me = bot.get_me()
        LOG.info("Authenticated as @%s (id=%s)", me.username, me.id)
    except Exception:  # noqa: BLE001
        LOG.exception("Telegram rejected the bot token.")
        return 1

    try:
        bot.remove_webhook()
    except Exception:  # noqa: BLE001
        LOG.warning("Could not remove webhook; polling may fail with 409.")

    try:
        info = ASF.asf_info()
        LOG.info("ASF %s reachable at %s", info.get("Version"), ASF_BASE_URL)
    except ASFError as exc:
        LOG.warning("ASF not reachable yet (%s): %s", ASF_BASE_URL, exc)

    LOG.info("Allowed user IDs: %s | usernames: %s", sorted(ALLOWED_IDS), sorted(ALLOWED_NAMES))
    LOG.info("Polling started")
    bot.infinity_polling(timeout=30, long_polling_timeout=25)
    return 0


if __name__ == "__main__":
    sys.exit(main())
