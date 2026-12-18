#!/usr/bin/env bash
# Deploy the TOLO staging dashboard to the PVE LGTM Grafana (LXC 200 on pve2).
# Run from a machine that can SSH to the PVE host as root (e.g. the Mac).
#
# Usage: PVE_HOST=root@<pve2-host> scripts/apply-dashboard.sh

set -euo pipefail

KIT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PVE_HOST="${PVE_HOST:-}"
[[ -n "$PVE_HOST" ]] || { echo "set PVE_HOST=root@<pve2-host>" >&2; exit 1; }
LXC_ID="${LXC_ID:-200}"
DASHBOARD="$KIT_DIR/dashboards/tolo-staging.json"
DEST_DIR="/opt/lgtm/config/grafana/provisioning/dashboards/usbharu-lab"
GRAFANA_URL="${GRAFANA_URL:-http://127.0.0.1:3000}"

[[ -f "$DASHBOARD" ]] || { echo "dashboard not found: $DASHBOARD" >&2; exit 1; }

tmp="/tmp/tolo-staging-dashboard.json"
scp -q "$DASHBOARD" "$PVE_HOST:$tmp"
ssh -o BatchMode=yes "$PVE_HOST" "pct push $LXC_ID $tmp $DEST_DIR/tolo-staging.json --perms 644 && rm -f $tmp"

ssh -o BatchMode=yes "$PVE_HOST" "pct exec $LXC_ID -- bash -lc '
  PASS=\$(grep -m1 \"^GF_SECURITY_ADMIN_PASSWORD=\" /opt/lgtm/.env | cut -d= -f2-)
  curl -fsS -u \"admin:\$PASS\" -X POST $GRAFANA_URL/api/admin/provisioning/dashboards/reload >/dev/null
  echo \"dashboard reloaded: $GRAFANA_URL/d/tolo-staging\"
  python3 /usr/local/lib/lgtm-canary/config_canary.py --update-baseline
'"
