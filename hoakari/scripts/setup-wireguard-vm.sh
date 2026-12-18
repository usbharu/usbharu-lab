#!/usr/bin/env bash
# Configure raw WireGuard on vm-123 to join ocms-ubuntu's existing wg0.
#
# Usage (on vm-123):
#   sudo WG_VM_PRIVATE_KEY=... WG_VPS_PUBLIC_KEY=<ocms-ubuntu-wg-public-key> \
#     WG_VPS_ENDPOINT=<ocms-ubuntu-public-ip>:51820 \
#     WG_VM_ADDRESS=<vm-wg-ip>/32 WG_VPS_ADDRESS=<vps-wg-ip>/32 \
#     bash scripts/setup-wireguard-vm.sh

set -euo pipefail

[[ "${EUID:-$(id -u)}" -eq 0 ]] || { echo "run as root" >&2; exit 1; }

: "${WG_VM_PRIVATE_KEY:?set WG_VM_PRIVATE_KEY (wg genkey)}"
: "${WG_VPS_PUBLIC_KEY:?set WG_VPS_PUBLIC_KEY (ocms-ubuntu wg0 public key)}"
: "${WG_VPS_ENDPOINT:?set WG_VPS_ENDPOINT (<ocms-ubuntu-public-ip>:51820)}"
: "${WG_VM_ADDRESS:?set WG_VM_ADDRESS (<vm-wg-ip>/32)}"
: "${WG_VPS_ADDRESS:?set WG_VPS_ADDRESS (<vps-wg-ip>/32)}"

umask 077
install -d -m 0755 /etc/wireguard
cat >/etc/wireguard/wg0.conf <<EOF
[Interface]
Address = $WG_VM_ADDRESS
PrivateKey = $WG_VM_PRIVATE_KEY

[Peer]
PublicKey = $WG_VPS_PUBLIC_KEY
Endpoint = $WG_VPS_ENDPOINT
AllowedIPs = $WG_VPS_ADDRESS
PersistentKeepalive = 25
EOF
chmod 600 /etc/wireguard/wg0.conf

systemctl enable wg-quick@wg0 >/dev/null
systemctl restart wg-quick@wg0
wg show wg0
