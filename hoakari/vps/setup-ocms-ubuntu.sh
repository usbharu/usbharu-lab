#!/usr/bin/env bash
# Add TOLO staging ingress to the existing ocms-ubuntu VPS.
#
# ocms-ubuntu already runs nginx (80/443), WireGuard wg0, and certbot with
# the Cloudflare DNS plugin. This script only adds:
#   - a WireGuard peer for vm-123 (VM_WG_ADDRESS, e.g. <vm-wg-ip>/32)
#   - Cloudflare DNS A records for tolo.usbharu.dev and *.tolo.usbharu.dev (DNS only)
#   - a Let's Encrypt wildcard certificate via Cloudflare DNS-01
#   - the nginx vhost that forwards to vm-123 over WireGuard
#
# Run on ocms-ubuntu as root from the hoakari kit directory:
#   sudo CLOUDFLARE_API_TOKEN=... CERTBOT_EMAIL=you@example.com \
#     VPS_IP=<ocms-ubuntu-public-ip> TOLO_WG_IP=<vm-wg-ip> \
#     VM_WG_PUBLIC_KEY=... bash vps/setup-ocms-ubuntu.sh
#
# Required: VPS_IP, TOLO_WG_IP. Optional: VM_WG_ADDRESS (default: ${TOLO_WG_IP}/32)

set -euo pipefail

KIT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DOMAIN="tolo.usbharu.dev"

[[ "${EUID:-$(id -u)}" -eq 0 ]] || { echo "run as root" >&2; exit 1; }

: "${CLOUDFLARE_API_TOKEN:?set CLOUDFLARE_API_TOKEN (Zone:DNS:Edit for usbharu.dev)}"
: "${CERTBOT_EMAIL:?set CERTBOT_EMAIL}"
: "${VM_WG_PUBLIC_KEY:?set VM_WG_PUBLIC_KEY (wg pubkey of vm-123)}"
: "${VPS_IP:?set VPS_IP (public IP of this host)}"
: "${TOLO_WG_IP:?set TOLO_WG_IP (WireGuard IP of vm-123)}"

VM_WG_ADDRESS="${VM_WG_ADDRESS:-${TOLO_WG_IP}/32}"

command -v nginx >/dev/null 2>&1 || { echo "nginx is not installed" >&2; exit 1; }
command -v wg >/dev/null 2>&1 || { echo "wireguard-tools is not installed" >&2; exit 1; }
command -v jq >/dev/null 2>&1 || { echo "jq is not installed" >&2; exit 1; }
[[ -f /etc/wireguard/wg0.conf ]] || { echo "/etc/wireguard/wg0.conf not found" >&2; exit 1; }

if ! certbot plugins 2>/dev/null | grep -q 'dns-cloudflare'; then
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -qq
  apt-get install -y -qq python3-certbot-dns-cloudflare >/dev/null
fi

# ---------------------------------------------------------------------------
# 1. WireGuard peer for vm-123
# ---------------------------------------------------------------------------
CONF=/etc/wireguard/wg0.conf
if ! grep -qF "PublicKey = $VM_WG_PUBLIC_KEY" "$CONF"; then
  cp -a "$CONF" "$CONF.bak.$(date -u +%Y%m%dT%H%M%SZ)"
  cat >>"$CONF" <<EOF

[Peer]
# tolo staging vm-123
PublicKey = $VM_WG_PUBLIC_KEY
AllowedIPs = $VM_WG_ADDRESS
EOF
fi
wg set wg0 peer "$VM_WG_PUBLIC_KEY" allowed-ips "$VM_WG_ADDRESS"
echo "WireGuard peer ready: $VM_WG_PUBLIC_KEY -> $VM_WG_ADDRESS"

# ---------------------------------------------------------------------------
# 2. Cloudflare DNS records (DNS only; avoids the paid multi-level Edge cert)
# ---------------------------------------------------------------------------
install -d -m 0700 /etc/cloudflare
umask 077
cat >/etc/cloudflare/tolo-credentials.ini <<EOF
dns_cloudflare_api_token = $CLOUDFLARE_API_TOKEN
EOF
chmod 600 /etc/cloudflare/tolo-credentials.ini

ZONE_ID="$(curl -fsS -H "Authorization: Bearer $CLOUDFLARE_API_TOKEN" \
  'https://api.cloudflare.com/client/v4/zones?name=usbharu.dev' | jq -r '.result[0].id // empty')"
[[ -n "$ZONE_ID" ]] || { echo "cannot find Cloudflare zone usbharu.dev with this token" >&2; exit 1; }

upsert_a() {
  local name="$1" record_id
  record_id="$(curl -fsS -H "Authorization: Bearer $CLOUDFLARE_API_TOKEN" \
    "https://api.cloudflare.com/client/v4/zones/$ZONE_ID/dns_records?type=A&name=$name" |
    jq -r '.result[0].id // empty')"
  local body
  body="$(jq -nc --arg name "$name" --arg ip "$VPS_IP" \
    '{type: "A", name: $name, content: $ip, ttl: 1, proxied: false}')"
  if [[ -n "$record_id" ]]; then
    curl -fsS -X PUT -H "Authorization: Bearer $CLOUDFLARE_API_TOKEN" \
      -H 'Content-Type: application/json' \
      "https://api.cloudflare.com/client/v4/zones/$ZONE_ID/dns_records/$record_id" \
      --data "$body" >/dev/null
    echo "DNS updated: $name -> $VPS_IP (DNS only)"
  else
    curl -fsS -X POST -H "Authorization: Bearer $CLOUDFLARE_API_TOKEN" \
      -H 'Content-Type: application/json' \
      "https://api.cloudflare.com/client/v4/zones/$ZONE_ID/dns_records" \
      --data "$body" >/dev/null
    echo "DNS created: $name -> $VPS_IP (DNS only)"
  fi
}
upsert_a "$DOMAIN"
upsert_a "*.$DOMAIN"

# ---------------------------------------------------------------------------
# 3. Wildcard certificate via Cloudflare DNS-01
# ---------------------------------------------------------------------------
if [[ ! -f "/etc/letsencrypt/live/$DOMAIN/fullchain.pem" ]]; then
  certbot certonly --non-interactive --agree-tos --email "$CERTBOT_EMAIL" \
    --dns-cloudflare \
    --dns-cloudflare-credentials /etc/cloudflare/tolo-credentials.ini \
    --dns-cloudflare-propagation-seconds 30 \
    -d "$DOMAIN" -d "*.$DOMAIN"
fi

# ---------------------------------------------------------------------------
# 4. nginx vhost + reload hook
# ---------------------------------------------------------------------------
# Render __TOLO_WG_IP__ into the nginx vhost; the repo file contains no host IPs.
tmp_conf="$(mktemp)"
sed "s|__TOLO_WG_IP__|$TOLO_WG_IP|g" "$KIT_DIR/vps/nginx/tolo.conf" >"$tmp_conf"
install -m 0644 "$tmp_conf" /etc/nginx/conf.d/tolo.conf
rm -f "$tmp_conf"

install -d -m 0755 /etc/letsencrypt/renewal-hooks/deploy
cat >/etc/letsencrypt/renewal-hooks/deploy/reload-nginx.sh <<'EOF'
#!/bin/sh
systemctl reload nginx
EOF
chmod 0755 /etc/letsencrypt/renewal-hooks/deploy/reload-nginx.sh

nginx -t
systemctl reload nginx

echo "ocms-ubuntu TOLO ingress finished."
echo "  https://$DOMAIN -> http://$TOLO_WG_IP:80 (WireGuard)"
echo "  Check: curl -fsS -I https://$DOMAIN/login"
