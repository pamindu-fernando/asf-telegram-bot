# ASF Telegram Bot

Control [ArchiSteamFarm](https://github.com/JustArchiNET/ArchiSteamFarm) from Telegram.

A small, self-hosted bot that talks to ASF's IPC API: check status, manage the
persistent **idle game list**, and forward any ASF command — from your phone.

- **Owner-only by numeric user ID** — no "anyone can command my bots" default.
- **`/idle` management** — ASF has no command for `GamesPlayedWhileIdle`; this does.
- **Full ASF command passthrough** — `!fq`, `!2fa`, `!owns`, `!redeem`, anything.
- **No inbound ports** — outbound long-poll to Telegram only.
- **Tiny**: two Python files, two dependencies, one `Dockerfile`.

Tested against **ASF 7.0.0.10** (`justarchi/archisteamfarm:released`).

```text
> /status
<steam_helper> Bot is farming game: 1218900 (Zup! Z, 2 card drops remaining) ...

> /idle
GamesPlayedWhileIdle for steam_helper:
730, 359550, 714010

> /idle add 440
GamesPlayedWhileIdle for steam_helper:
730, 359550, 714010, 440
```

---

## Requirements

- ArchiSteamFarm reachable over its **IPC** API (Docker or bare metal).
- A Telegram bot token from [@BotFather](https://t.me/BotFather).
- Your numeric Telegram user ID (from [@userinfobot](https://t.me/userinfobot)).

### ASF prerequisites

1. `IPC` enabled (default `true` in `ASF.json`).
2. **`IPCPassword` set.** ASF refuses non-loopback API access without one, and
   with Docker every request arrives from the bridge network.
3. ASF listening on a non-loopback interface *inside its container*. The default
   is `localhost`, which Docker cannot route to — create `config/IPC.config`:

   ```json
   {
     "Kestrel": {
       "Endpoints": { "HTTP": { "Url": "http://*:1242" } }
     }
   }
   ```

   Then keep the port published to loopback only, so it is not exposed:

   ```yaml
   ports:
     - "127.0.0.1:1242:1242"
   ```

---

## Quickstart (Docker)

```bash
git clone https://github.com/pamindu-fernando/asf-telegram-bot.git
cd asf-telegram-bot
cp .env.example .env
$EDITOR .env          # token, your user ID, IPC password
docker compose up -d --build
docker logs -f asfbot
```

Expected startup log:

```text
INFO asfbot | Authenticated as @your_bot (id=123456789)
INFO asfbot | ASF 7.0.0.10 reachable at http://asf:1242
INFO asfbot | Allowed user IDs: [7216446521] | usernames: []
INFO asfbot | Polling started
```

Then send `/start` to your bot.

### Using an existing ASF stack

If ASF already runs in another compose project, attach the bot to its network
instead of starting a second ASF. The repo ships a ready-made file for this:

```bash
cp .env.example .env
$EDITOR .env                 # set ASF_IPC_HOST to the ASF container name, e.g. asf
docker compose -f docker-compose.existing-asf.yml up -d --build
```

It contains no `asf` service, so it can never restart or reconfigure your farm:

```yaml
services:
  asfbot:
    build: .
    image: asf-telegram-bot:latest
    container_name: asfbot
    restart: unless-stopped
    env_file: .env
    networks: [asfnet]

networks:
  asfnet:
    external: true
    name: ${ASF_NETWORK:-asf_default}   # <compose-project>_default
```

The bot needs no published ports.

### Bare metal

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
set -a; . ./.env; set +a
python bot.py
```

### From zero on a cloud VM

Step-by-step runbook for a fresh Ubuntu VM (Azure, but the same applies
anywhere): VM + firewall, swap, Docker, ASF config, this bot, cron heartbeat,
backups and cost control — see [`docs/azure-vm-setup.md`](docs/azure-vm-setup.md).

---

## Configuration

All configuration is environment variables (or `.env` with compose).

| Variable | Required | Default | Description |
|---|---|---|---|
| `TELEGRAM_BOT_TOKEN` | yes | — | Token from @BotFather. |
| `ALLOWED_USER_IDS` | one of these | — | Comma-separated numeric Telegram IDs allowed to use the bot. **Recommended.** |
| `ALLOWED_USERNAMES` | one of these | — | Comma-separated usernames (with or without `@`). Mutable — fallback only. |
| `ASF_IPC_HOST` | no | `127.0.0.1` | ASF host. Use the compose service name (`asf`) when containerised. |
| `ASF_IPC_PORT` | no | `1242` | ASF IPC port. |
| `ASF_IPC_PASSWORD` | recommended | — | Must match `IPCPassword` in `ASF.json`. |
| `ASF_IPC_URL` | no | — | Full base URL; overrides host/port. |
| `ASF_BOT_NAME` | no | auto | Bot to target when ASF has several. |
| `LOG_LEVEL` | no | `INFO` | `CRITICAL`, `ERROR`, `WARNING`, `INFO`, `DEBUG`. |
| `TELEGRAM_USER_ALIAS` | no | — | Legacy alias of `ALLOWED_USERNAMES` (compatibility with the original ASFBot). |

The bot **refuses to start** if no allowlist is configured, rather than
defaulting to "anyone can control my Steam account".

---

## Commands

Every command is restricted to allowlisted users; everything else is ignored
(and logged with the sender's ID).

| Command | Description |
|---|---|
| `/start`, `/help` | Command reference. |
| `/status [bot]` | ASF status for one bot (defaults to `ASF_BOT_NAME`). |
| `/bots` | All bots with online/disabled state and idle-game count. |
| `/version` | ASF version and bot version. |
| `/idle` | Show `GamesPlayedWhileIdle`. |
| `/idle add <appid...>` | Append AppIDs (deduplicated, max 32). |
| `/idle rm <appid...>` | Remove AppIDs. |
| `/play <appid...>` | Manual play until `/reset` or `/resume`. |
| `/pause`, `/resume`, `/reset` | Card-farming controls. |
| `/ip` | Public IPv4 of the ASF host (handy without an Elastic IP). |
| `!<anything>` | Forwarded verbatim to ASF: `!fq`, `!2fa`, `!owns ASF name/Witcher`, … |

### Idle games vs. farming

They are different things, which is why ASF has no command for the first:

| Setting | Meaning | Persisted |
|---|---|---|
| `GamesPlayedWhileIdle` (`/idle`) | Games the account appears to play while **not** farming cards. | yes, in bot config |
| `!play <appid>` | Manual play **right now**, overriding the farming module. | no, until `/reset` |
| `!fq`, `!fqadd`, `!fqrm` | Priority queue for **card farming**. | yes |

`/idle` edits the bot config through `POST /Api/Bot/{bot}` with a
read-modify-write of the full config, so unrelated properties (`Enabled`,
credentials, …) are preserved. ASF restarts the bot to apply it; the bot then
waits for it to come back and warns you if it does not (usually because the bot
is `"Enabled": false`).

### Heartbeat without the bot

`scripts/status-push.sh` posts the same `!status` output plus the host's public
IP to Telegram, so you get a periodic "still alive" message even if you never
open the chat:

```bash
mkdir -p ~/asf-status && cp scripts/status-push.sh ~/asf-status/
cd ~/asf-status
umask 077 && cat > .env <<'EOF'
TG_TOKEN=123456:ABC...
TG_CHAT_ID=7216446521
ASF_IPC_PASSWORD=same-as-IPCPassword
EOF
chmod 600 .env

DRY_RUN=1 ./status-push.sh          # preview, sends nothing
( crontab -l 2>/dev/null; \
  echo "0 */6 * * * $HOME/asf-status/status-push.sh >> $HOME/asf-status/cron.log 2>&1" ) | crontab -
```

---

## Security

- **Allowlist by numeric ID.** Usernames can be changed and re-registered; IDs
  cannot. The legacy username option exists for convenience, not safety.
- **Keep IPC on loopback.** Publish ASF as `127.0.0.1:1242:1242` and reach it via
  an SSH tunnel or this bot. Never `-p 1242:1242` on a public host.
- **Set `IPCPassword`.** Without it, anything on the Docker bridge can drive ASF.
- **The bot opens no ports.** It only makes outbound HTTPS calls to Telegram and
  HTTP calls to ASF.
- **`/redeem` is not implemented.** Use `!redeem` (owner-only) if you want it;
  the original project shipped an unauthenticated redeem handler, which was
  removed here deliberately.

---

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| `ASF is unreachable` | Wrong `ASF_IPC_HOST`/port, or ASF container down. From the bot container: `python -c "import requests;print(requests.get('http://asf:1242/Api/ASF').status_code)"`. |
| `ASF rejected the IPC password` | `ASF_IPC_PASSWORD` ≠ `IPCPassword`. |
| `403 Forbidden` from ASF | No `IPCPassword`, or the caller is outside `KnownNetworks` in `IPC.config`. |
| Bot answers `/status` with **Offline** | The ASF bot is stopped or `"Enabled": false` in its config. Start it with `!start`, or set `Enabled` to `true`. |
| Telegram `409 Conflict` | Another process polls the same token (or a webhook is set). The bot calls `remove_webhook()` at startup; make sure only one instance runs. |
| Idle change did not stick | ASF restarted the bot but it is disabled in config — the bot warns about this. |
| `IPCPassword` in logs | Never; `LOG_LEVEL=DEBUG` does not print secrets. |

---

## Project layout

```text
.
├── bot.py             # handlers, allowlist, formatting
├── asf_client.py      # ASF IPC client (requests)
├── requirements.txt
├── Dockerfile
├── docker-compose.yml              # ASF + bot together
├── docker-compose.existing-asf.yml # bot only, joins an existing ASF network
├── scripts/status-push.sh          # cron heartbeat -> Telegram
├── docs/azure-vm-setup.md          # full VM runbook
├── .env.example
└── README.md
```

---

## License

GPL-3.0. Derived from [dmcallejo/ASFBot](https://github.com/dmcallejo/ASFBot)
(GPL-3.0), rewritten and hardened. Not affiliated with the ArchiSteamFarm
project; ASF is licensed under Apache-2.0.
