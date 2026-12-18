#!/usr/bin/env bash
# Install / update the TOLO staging Discord bot on vm-123.
# Run on vm-123 as root: sudo bash /opt/hoakari/kit/scripts/install-bot.sh
#
# The bot code stays in /opt/hoakari/kit/bot; only the Python venv, env file,
# and systemd unit are installed here. After putting DISCORD_BOT_TOKEN into
# /etc/hoakari/bot.env, enable and start the service.

set -euo pipefail

KIT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
[[ "${EUID:-$(id -u)}" -eq 0 ]] || { echo "run as root: sudo bash $0" >&2; exit 1; }

BOT_DIR="/opt/hoakari/bot"
ENV_FILE="/etc/hoakari/bot.env"
UNIT_FILE="/etc/systemd/system/hoakari-bot.service"

export DEBIAN_FRONTEND=noninteractive
if ! python3 -m venv --help >/dev/null 2>&1 || ! dpkg -s python3-venv >/dev/null 2>&1; then
  apt-get update -qq
  apt-get install -y -qq python3-venv >/dev/null
fi

install -d -m 0755 -o ubuntu -g ubuntu "$BOT_DIR"
if [[ ! -x "$BOT_DIR/venv/bin/python" ]]; then
  python3 -m venv "$BOT_DIR/venv"
fi
"$BOT_DIR/venv/bin/pip" install --quiet --upgrade pip
"$BOT_DIR/venv/bin/pip" install --quiet -r "$KIT_DIR/bot/requirements.txt"
chown -R ubuntu:ubuntu "$BOT_DIR"

install -d -m 0755 -o ubuntu -g ubuntu /opt/hoakari/state/logs /opt/hoakari/state/versions-history

if [[ ! -f "$ENV_FILE" ]]; then
  umask 077
  cat >"$ENV_FILE" <<'EOF'
# Discord bot for TOLO staging (owned by root, mode 600)
DISCORD_BOT_TOKEN=
# Optional: comma-separated Discord user IDs allowed to deploy/rollback.
# Users with Manage Server / Administrator can also deploy even when empty.
HOAKARI_ADMIN_USER_IDS=
# Optional: comma-separated channel IDs where commands are accepted. Empty = any channel.
HOAKARI_ALLOWED_CHANNEL_IDS=
HOAKARI_KIT_DIR=/opt/hoakari/kit
HOAKARI_DATA_DIR=/opt/hoakari
HOAKARI_ETC_DIR=/etc/hoakari/staging
EOF
  chmod 600 "$ENV_FILE"
fi

cat >"$UNIT_FILE" <<'EOF'
[Unit]
Description=TOLO staging deploy/status Discord bot
After=network-online.target docker.service
Wants=network-online.target

[Service]
Type=simple
User=ubuntu
Group=ubuntu
SupplementaryGroups=docker
WorkingDirectory=/opt/hoakari/kit
EnvironmentFile=/etc/hoakari/bot.env
Environment=PYTHONUNBUFFERED=1
ExecStart=/opt/hoakari/bot/venv/bin/python /opt/hoakari/kit/bot/bot.py
Restart=on-failure
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload

if grep -qE '^DISCORD_BOT_TOKEN=.+' "$ENV_FILE"; then
  systemctl enable --now hoakari-bot.service
  systemctl --no-pager --lines=5 status hoakari-bot.service || true
  echo "hoakari-bot started; logs: journalctl -u hoakari-bot -f"
else
  echo "Discord bot installed, but DISCORD_BOT_TOKEN is empty."
  echo "1. Create a Discord application/bot and invite it to your server."
  echo "2. Set DISCORD_BOT_TOKEN (and optionally HOAKARI_ADMIN_USER_IDS / HOAKARI_ALLOWED_CHANNEL_IDS) in $ENV_FILE"
  echo "3. Run: sudo systemctl enable --now hoakari-bot.service"
fi
