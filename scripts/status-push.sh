#!/usr/bin/env bash
# Posts ASF status + the host's public IP to Telegram. Meant for cron, so you
# get a heartbeat without keeping the bot open.
#
#   */30 * * * * /opt/asf-bot/scripts/status-push.sh >> /opt/asf-bot/scripts/cron.log 2>&1
#
# Configuration comes from the environment, or from a .env sitting next to this
# script (mode 600):
#
#   TG_TOKEN=<bot token from @BotFather>
#   TG_CHAT_ID=<your numeric chat id>
#   ASF_IPC_PASSWORD=<IPCPassword from ASF.json>
#   ASF_IPC_URL=http://127.0.0.1:1242     # optional
#   ASF_BOT_NAME=asf                      # optional, "asf" = all bots
#
# DRY_RUN=1 prints the message instead of sending it.
set -uo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [ -f "$DIR/.env" ]; then
  set -a
  # shellcheck disable=SC1091
  . "$DIR/.env"
  set +a
fi

: "${TG_TOKEN:?TG_TOKEN is required}"
: "${TG_CHAT_ID:?TG_CHAT_ID is required}"

ASF_URL="${ASF_IPC_URL:-http://127.0.0.1:1242}"
BOT="${ASF_BOT_NAME:-asf}"

TMP="$(mktemp)"
trap 'rm -f "$TMP"' EXIT

HTTP_CODE=$(curl -sS -m 15 -o "$TMP" -w '%{http_code}' \
  -X POST "$ASF_URL/Api/Command" \
  -H "Authentication: ${ASF_IPC_PASSWORD:-}" \
  -H "Content-Type: application/json" \
  -d "{\"Command\":\"!status ${BOT}\"}" 2>/dev/null) || HTTP_CODE="000"

TEXT=""
if [ "$HTTP_CODE" = "200" ]; then
  TEXT=$(python3 - "$TMP" <<'PY'
import json, sys
try:
    with open(sys.argv[1], "r", encoding="utf-8", errors="replace") as fh:
        data = json.load(fh)
except Exception:
    sys.exit(0)

result = data.get("Result")
if isinstance(result, str) and result.strip():
    print(result.strip())
elif result is not None:
    print(json.dumps(result, ensure_ascii=False))
else:
    message = data.get("Message") or ""
    print(message.strip() if isinstance(message, str) else "")
PY
)
fi

if [ -z "${TEXT//[[:space:]]/}" ]; then
  TEXT="ASF unreachable (HTTP ${HTTP_CODE})"
fi

# A cloud VM without a static IP changes address on stop/start; surface it.
PUBLIC_IP=$(curl -4 -sS -m 8 https://checkip.amazonaws.com 2>/dev/null | tr -d '[:space:]')
TEXT="${TEXT}"$'\n'"Public IP: ${PUBLIC_IP:-unknown}"

if [ -n "${DRY_RUN:-}" ]; then
  printf '%s\n' "$TEXT"
  exit 0
fi

curl -sS -m 20 -X POST "https://api.telegram.org/bot${TG_TOKEN}/sendMessage" \
  --data-urlencode "chat_id=${TG_CHAT_ID}" \
  --data-urlencode "text=${TEXT}"
echo
