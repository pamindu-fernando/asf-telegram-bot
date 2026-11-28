# Running an ASF farm on an Azure VM — full runbook

End state: one Ubuntu VM running ArchiSteamFarm in Docker, a Telegram bot that
controls it from your phone, and a cron heartbeat. Only port 22 is reachable,
and only from your IP.

Everything below is copy-paste. Replace the values in **Step 0** and keep them
consistent.

---

## 0. Values used in this guide

```bash
RG=asf-rg                 # resource group
VM=asf-vm                 # VM name
LOCATION=southeastasia    # pick the region closest to you
SIZE=Standard_B2s         # 2 vCPU / 4 GB — B1s (1 GB) is too small for ASF + bot
ADMIN=azureuser           # Azure's default; NOT "ubuntu"
SSH_KEY=~/.ssh/id_ed25519.pub
```

Prerequisites on your workstation:

- [Azure CLI](https://learn.microsoft.com/cli/azure/install-azure-cli) (`az login`)
- an SSH keypair (`ssh-keygen -t ed25519`)
- a Telegram bot token from [@BotFather](https://t.me/BotFather)
- your numeric Telegram user ID from [@userinfobot](https://t.me/userinfobot)

---

## 1. Create the VM

### 1.1 Resource group and network security group

```bash
az group create -n "$RG" -l "$LOCATION"

# Your current public IP; re-run this step if your ISP changes it.
MYIP=$(curl -s https://ifconfig.me)

az network nsg create -g "$RG" -n asf-nsg

# The ONLY inbound rule. No 1242, no 80, no 443 — the bot makes outbound calls.
az network nsg rule create -g "$RG" --nsg-name asf-nsg -n allow-ssh \
  --priority 1000 --access Allow --protocol Tcp --direction Inbound \
  --source-address-prefixes "$MYIP/32" --destination-port-ranges 22
```

### 1.2 The VM

```bash
az vm create -g "$RG" -n "$VM" -l "$LOCATION" \
  --image Ubuntu2404 \
  --size "$SIZE" \
  --admin-username "$ADMIN" \
  --ssh-key-values "$SSH_KEY" \
  --nsg asf-nsg \
  --public-ip-sku Standard \
  --public-ip-address-allocation static \
  --os-disk-size-gb 30 \
  --storage-sku StandardSSD_LRS
```

`--public-ip-address-allocation static` matters: a **dynamic** IP changes every
time you deallocate the VM, which breaks `known_hosts` and any bookmark. Static
survives deallocation (Azure bills a small fee for an unattached static IP).

```bash
az vm show -d -g "$RG" -n "$VM" --query publicIps -o tsv   # -> connect here
```

### 1.3 Connect

```bash
ssh ${ADMIN}@$(az vm show -d -g "$RG" -n "$VM" --query publicIps -o tsv)
```

Add a shortcut to `~/.ssh/config`:

```sshconfig
Host asf
    HostName <public-ip>
    User azureuser
    IdentityFile ~/.ssh/id_ed25519
    ServerAliveInterval 30
```

If the IP ever changes: `ssh-keygen -R <old-ip>`.

---

## 2. Baseline the machine

```bash
sudo apt-get update && sudo apt-get -y upgrade
sudo apt-get install -y ca-certificates curl git jq unattended-upgrades

# Correct clock matters for Steam Guard / TOTP.
sudo timedatectl set-timezone Asia/Colombo      # your timezone

sudo dpkg-reconfigure -plow unattended-upgrades   # enable security updates
```

### 2.1 Swap

ASF is a .NET process; 4 GB is comfortable, but swap protects you from the
occasional spike and from the bot's `pip`/build steps.

```bash
sudo fallocate -l 2G /swapfile
sudo chmod 600 /swapfile
sudo mkswap /swapfile
sudo swapon /swapfile
echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab

echo 'vm.swappiness=10' | sudo tee /etc/sysctl.d/99-swap.conf
sudo sysctl --system
free -h
```

### 2.2 Docker

```bash
curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker "$USER"
newgrp docker          # or log out and back in
docker run --rm hello-world
```

---

## 3. ArchiSteamFarm

The compose project **directory name becomes the Docker network name**
(`asf` → `asf_default`). Keep it `asf` so the bot's default network matches.

```bash
mkdir -p ~/asf/config && cd ~/asf
```

`~/asf/docker-compose.yml`:

```yaml
services:
  asf:
    image: justarchi/archisteamfarm:released
    container_name: asf
    restart: unless-stopped
    ports:
      # Loopback only. Reach ASF-ui through an SSH tunnel, never the internet.
      - "127.0.0.1:1242:1242"
    volumes:
      - ./config:/app/config
```

`~/asf/config/ASF.json` (global config):

```json
{
  "IPCPassword": "pick-a-long-random-string",
  "AutoRestart": true
}
```

> **Trap:** ASF JSON enums are byte-backed, so they need **numbers**, not names.
> Writing `"OptimizationMode": "MaxPerformance"` crashes ASF at startup with
> `JsonException ... EOptimizationMode`. Use `0` (auto) or omit the key.

`~/asf/config/IPC.config` (make IPC reachable from the Docker bridge):

```json
{
  "Kestrel": {
    "Endpoints": {
      "HTTP": { "Url": "http://*:1242" }
    }
  },
  "KnownNetworks": ["127.0.0.0/8", "::1/128", "172.16.0.0/12"]
}
```

Without this, ASF binds `localhost` **inside** the container, the port mapping
is useless, and requests from the bridge get `401/403`.

`~/asf/config/steam_helper.json` (the bot account):

```json
{
  "Enabled": true,
  "SteamLogin": "your_steam_login",
  "SteamPassword": "your_steam_password",
  "GamesPlayedWhileIdle": [730, 440]
}
```

```bash
chmod 600 ~/asf/config/*.json
docker compose up -d
docker logs -f asf
```

First login may ask for a Steam Guard code:

- **Email code** — it appears in `docker logs asf`; ASF waits, no action needed.
- **Mobile authenticator** — send `!2fa <code>` through the bot, or use ASF-ui.

### 3.1 ASF-ui (optional)

```bash
ssh -N -L 1242:127.0.0.1:1242 azureuser@<public-ip>
# then open http://127.0.0.1:1242 in your browser
```

Log in with the `IPCPassword` you set.

---

## 4. The Telegram bot

```bash
git clone https://github.com/pamindu-fernando/asf-telegram-bot.git ~/asf-telegram-bot
cd ~/asf-telegram-bot
cp .env.example .env
chmod 600 .env
nano .env
```

`.env`:

```dotenv
TELEGRAM_BOT_TOKEN=123456:ABC...        # @BotFather
ALLOWED_USER_IDS=7216446521             # @userinfobot — numeric, immutable
ASF_IPC_HOST=asf                        # the ASF container name
ASF_IPC_PORT=1242
ASF_IPC_PASSWORD=pick-a-long-random-string   # same as ASF.json IPCPassword
LOG_LEVEL=INFO
```

Start it (bot-only compose file, joins the existing `asf_default` network and
never touches the ASF container):

```bash
docker compose -f docker-compose.existing-asf.yml up -d --build
docker logs -f asfbot
```

Expected:

```text
INFO asfbot | Authenticated as @your_bot (id=...)
INFO asfbot | ASF 7.0.0.10 reachable at http://asf:1242
INFO asfbot | Allowed user IDs: [7216446521] | usernames: []
INFO asfbot | Polling started
```

Send `/start` to the bot. Then:

| Command | Does |
|---|---|
| `/status` | ASF status: what is being farmed right now |
| `/bots` | Every bot, online state, idle-game count |
| `/idle` | Show `GamesPlayedWhileIdle` |
| `/idle add 440 570` | Persist new idle games |
| `/idle rm 440` | Remove idle games |
| `/play 440` | Manual play until `/reset` |
| `/pause`, `/resume`, `/reset` | Card-farming control |
| `/ip` | The VM's public IP |
| `!fq`, `!2fa 12345`, `!owns …` | Forwarded verbatim to ASF |

If ASF runs in a project not called `asf`:

```bash
ASF_NETWORK=myproject_default docker compose -f docker-compose.existing-asf.yml up -d
```

---

## 5. Heartbeat without the bot (optional)

The repo ships `scripts/status-push.sh`.

```bash
mkdir -p ~/asf-status && cd ~/asf-status
cp ~/asf-telegram-bot/scripts/status-push.sh .
chmod +x status-push.sh

umask 077
cat > .env <<'EOF'
TG_TOKEN=123456:ABC...
TG_CHAT_ID=7216446521
ASF_IPC_PASSWORD=pick-a-long-random-string
ASF_IPC_URL=http://127.0.0.1:1242
ASF_BOT_NAME=asf
EOF
chmod 600 .env

DRY_RUN=1 ./status-push.sh        # print first, no message sent
./status-push.sh                  # send one real message

( crontab -l 2>/dev/null; \
  echo '0 */6 * * * /home/azureuser/asf-status/status-push.sh >> /home/azureuser/asf-status/cron.log 2>&1' \
) | crontab -
```

The message includes the public IP, which is how you notice an address change.

---

## 6. Verify the whole stack

```bash
docker ps                                        # asf + asfbot, both Up
curl -s -H "Authentication: <IPCPassword>" \
     http://127.0.0.1:1242/Api/ASF | jq '.Result.Version'
curl -s -H "Authentication: <IPCPassword>" \
     http://127.0.0.1:1242/Api/Bot/ASF \
     | jq '.Result[] | {IsConnectedAndLoggedOn, idle: .BotConfig.GamesPlayedWhileIdle}'
ss -tlnp | grep 1242                             # must be 127.0.0.1, not 0.0.0.0
```

Then in Telegram: `/status`, `/idle`, `/ip`.

---

## 7. Day-2 operations

```bash
# logs
docker logs --tail 100 -f asf
docker logs --tail 100 -f asfbot

# update ASF (data lives in ./config, safe)
cd ~/asf && docker compose pull && docker compose up -d

# update the bot
cd ~/asf-telegram-bot && git pull && \
  docker compose -f docker-compose.existing-asf.yml up -d --build

# restart / stop
docker compose -f ~/asf/docker-compose.yml restart
docker compose -f ~/asf/docker-compose.yml down

# backup (config only — never back up the images)
tar czf ~/asf-backup-$(date +%F).tar.gz -C ~ asf/config asf-telegram-bot/.env asf-status/.env
```

Restore = untar into `~`, then `docker compose up -d`.

### Cost control

```bash
# Deallocate when you don't need it; the static IP survives.
az vm deallocate -g "$RG" -n "$VM"
az vm start -g "$RG" -n "$VM"

# Auto-shutdown every night (deallocate, not just power off)
az vm auto-shutdown -g "$RG" -n "$VM" --time 0100 --timezone "Sri Lanka Standard Time"
```

Rough monthly cost: `Standard_B2s` ≈ US$30–35, 30 GB StandardSSD ≈ US$2.5,
static IP ≈ US$3. Cheaper: `B2ls_v2` / spot instances, at the cost of eviction.

---

## 8. Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| SSH times out | NSG has no rule for your current IP | `az network nsg rule update … --source-address-prefixes "$(curl -s ifconfig.me)/32"` |
| `Connection refused` on 1242 from the host | ASF bound to `localhost` inside the container | add `IPC.config` with `http://*:1242` |
| ASF API returns `401`/`403` | no `IPCPassword`, or caller outside `KnownNetworks` | set both |
| ASF restarts in a loop, `JsonException` | enum written as a string | use the numeric value |
| Bot replies **Offline** | ASF bot stopped or `"Enabled": false` | `!start`, or set `Enabled` true |
| Bot: `ASF is unreachable` | wrong `ASF_IPC_HOST`, or wrong network | must be the container name, and both on `asf_default` |
| Bot: `409 Conflict` | two pollers on one token | stop the duplicate, `docker compose down` |
| `/idle add` seems ignored | bot came back disabled | the bot warns you; check `Enabled` |
| `known_hosts` warning after restart | dynamic IP | use a static IP, or `ssh-keygen -R <ip>` |

---

## 9. Teardown

```bash
az group delete -n "$RG" --yes --no-wait    # VM, disk, IP, NSG, everything
```

---

## 10. Why these choices

- **No published ASF port.** IPC has a single shared password and no rate
  limiting; exposing it is how farms get stolen. SSH tunnel or the bot only.
- **Static IP.** ASF doesn't care, but you do: `known_hosts`, bookmarks, and any
  port-forward on your router break on every deallocate with a dynamic IP.
- **Bot by numeric Telegram ID.** Usernames can be changed and re-registered by
  someone else; IDs cannot.
- **Bot joins the ASF network instead of publishing ports.** It talks to
  `http://asf:1242` over the compose bridge; nothing is exposed.
- **Config in `./config`, not in the image.** `docker compose pull` then
  `up -d` upgrades ASF without touching `ASF.db`, bot configs, or sessions.
