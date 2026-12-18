#!/usr/bin/env bash
# One-time setup for vm-123 (Ubuntu 24.04): Docker, buildx, git, WireGuard
# tools, 4GB swap, directories, and staging secrets.
# Usage (on vm-123): sudo bash /opt/hoakari/kit/scripts/bootstrap.sh

source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/lib.sh"

[[ "${EUID:-$(id -u)}" -eq 0 ]] || die "run as root: sudo bash $0"

TARGET_USER="${SUDO_USER:-ubuntu}"
id "$TARGET_USER" >/dev/null 2>&1 || die "target user not found: $TARGET_USER"
TARGET_GROUP="$(id -gn "$TARGET_USER")"

log "installing base packages"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq ca-certificates curl gnupg git jq tar wireguard-tools openssl iproute2 >/dev/null

if ! command -v docker >/dev/null 2>&1; then
  log "installing Docker Engine"
  # shellcheck disable=SC1091
  . /etc/os-release
  install -m 0755 -d /etc/apt/keyrings
  curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
  chmod a+r /etc/apt/keyrings/docker.asc
  cat >/etc/apt/sources.list.d/docker.list <<EOF
deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu $VERSION_CODENAME stable
EOF
  apt-get update -qq
  apt-get install -y -qq docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin >/dev/null
  systemctl enable --now docker
fi

if ! id -nG "$TARGET_USER" | tr ' ' '\n' | grep -qx docker; then
  usermod -aG docker "$TARGET_USER"
  log "added $TARGET_USER to the docker group (re-login required for new shells)"
fi

if ! swapon --show --noheadings | grep -q .; then
  log "creating 4GB swap"
  if [[ ! -f /swapfile ]]; then
    fallocate -l 4G /swapfile
    chmod 600 /swapfile
    mkswap /swapfile >/dev/null
  fi
  swapon /swapfile
  grep -qE '^/swapfile[[:space:]]' /etc/fstab || echo '/swapfile none swap sw 0 0' >>/etc/fstab
fi

log "creating directories"
install -d -m 0755 -o "$TARGET_USER" -g "$TARGET_GROUP" "$DATA_DIR" "$REPOS_DIR" "$STATE_DIR" "$BUILD_DIR"
install -d -m 0750 -o "$TARGET_USER" -g "$TARGET_GROUP" "$ETC_DIR"
install -d -m 0755 -o "$TARGET_USER" -g "$TARGET_GROUP" "$ETC_DIR/models"

secrets_file="$ETC_DIR/secrets.env"
if [[ ! -f "$secrets_file" ]]; then
  log "generating staging secrets in $ETC_DIR"
  tmp="$(mktemp)"
  {
    for key in "${SECRET_KEYS[@]}"; do
      printf '%s=%s\n' "$key" "$(openssl rand -hex 32)"
    done
  } >"$tmp"
  install -m 0600 -o "$TARGET_USER" -g "$TARGET_GROUP" "$tmp" "$secrets_file"
  rm -f "$tmp"
fi

load_env_file "$secrets_file"
for key in "${SECRET_KEYS[@]}"; do
  [[ -n "${!key:-}" ]] || die "$key is empty in $secrets_file"
done

if [[ ! -s "$ETC_DIR/introspection-client-secret" ]]; then
  tmp="$(mktemp)"
  printf '%s\n' "$TOLO_INTROSPECTION_CLIENT_SECRET" >"$tmp"
  install -m 0440 -o root -g 65532 "$tmp" "$ETC_DIR/introspection-client-secret"
  rm -f "$tmp"
fi

if [[ ! -s "$ETC_DIR/signing-key.pem" ]]; then
  log "generating internal JWT signing key (P-256 EC)"
  tmp="$(mktemp)"
  openssl ecparam -name prime256v1 -genkey -noout -out "$tmp"
  install -m 0440 -o root -g 65532 "$tmp" "$ETC_DIR/signing-key.pem"
  rm -f "$tmp"
fi

if [[ ! -s "$ETC_DIR/jwk-private-key.pem" ]]; then
  log "generating tolo-idp RSA signing key"
  tmp="$(mktemp)"
  openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:2048 -out "$tmp" 2>/dev/null
  install -m 0440 -o root -g 65532 "$tmp" "$ETC_DIR/jwk-private-key.pem"
  rm -f "$tmp"
fi

GENERATED_PASSWORD=""
if [[ ! -s "$ETC_DIR/seed-users.json" ]]; then
  log "generating tolo-idp seed user"
  GENERATED_PASSWORD="$(openssl rand -hex 16)"
  tmp="$(mktemp)"
  cat >"$tmp" <<EOF
{
  "users": [
    {
      "id": "$TOLO_OWNER_SUB_VALUE",
      "tenantId": "$TOLO_TENANT_ID_VALUE",
      "username": "owner",
      "password": "$GENERATED_PASSWORD"
    }
  ]
}
EOF
  install -m 0440 -o root -g 65532 "$tmp" "$ETC_DIR/seed-users.json"
  rm -f "$tmp"
fi

if [[ ! -f "$ETC_DIR/settings.env" ]]; then
  log "creating $ETC_DIR/settings.env (edit Firebase values)"
  tmp="$(mktemp)"
  cat >"$tmp" <<'EOF'
# TOLO staging settings (non-secret, host-specific)
TOLO_ROOT_DOMAIN=tolo.usbharu.dev
TOLO_AUTH_HOST=auth.tolo.usbharu.dev
TOLO_API_HOST=api.tolo.usbharu.dev
# WireGuard IP of this VM (configure after /etc/wireguard/wg0.conf)
TOLO_WG_IP=
# OTLP/HTTP endpoint of the PVE LGTM collector (e.g. http://<lgtm-host>:4318)
TOLO_LGTM_OTLP_ENDPOINT=
# Real Firebase project (emulator is not used)
TOLO_FIREBASE_PROJECT_ID=
TOLO_FIREBASE_API_KEY=
EOF
  install -m 0660 -o "$TARGET_USER" -g "$TARGET_GROUP" "$tmp" "$ETC_DIR/settings.env"
  rm -f "$tmp"
fi

if [[ -f /etc/wireguard/wg0.conf ]]; then
  systemctl enable wg-quick@wg0 >/dev/null 2>&1 || true
  systemctl restart wg-quick@wg0 || warn "failed to start wg-quick@wg0; check /etc/wireguard/wg0.conf"
else
  warn "/etc/wireguard/wg0.conf is not configured yet (see wireguard/wg0-vm.conf.example)"
fi

cat <<EOF

vm-123 bootstrap finished.
  data dir    : $DATA_DIR
  secrets dir : $ETC_DIR
EOF
if [[ -n "$GENERATED_PASSWORD" ]]; then
  cat <<EOF
  login       : owner / $GENERATED_PASSWORD
                (saved in $ETC_DIR/seed-users.json)
EOF
fi
cat <<EOF

Remaining manual steps:
  1. WireGuard: create /etc/wireguard/wg0.conf (wireguard/wg0-vm.conf.example) and start wg-quick@wg0
  2. Edit $ETC_DIR/settings.env (TOLO_FIREBASE_PROJECT_ID, TOLO_FIREBASE_API_KEY)
  3. Put a GitHub Packages read token (read:packages) in $ETC_DIR/npm-token (mode 600)
  4. Install real Firebase service account JSON at $ETC_DIR/firebase-credentials.json (mode 0440 root:65532)
  5. Put crowd-detection model files in $ETC_DIR/models
  6. Run scripts/deploy.sh (as $TARGET_USER, after re-login for docker group)
EOF
