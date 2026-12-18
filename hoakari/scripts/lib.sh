#!/usr/bin/env bash
# Shared settings and helpers for the TOLO staging deployment scripts.
# Sourced by build.sh / deploy.sh / bootstrap.sh.

set -euo pipefail

KIT_DIR="${HOAKARI_KIT_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
DATA_DIR="${HOAKARI_DATA_DIR:-/opt/hoakari}"
ETC_DIR="${HOAKARI_ETC_DIR:-/etc/hoakari/staging}"
REPOS_DIR="$DATA_DIR/repos"
STATE_DIR="$DATA_DIR/state"
BUILD_DIR="$DATA_DIR/build"
VERSIONS_FILE="${HOAKARI_VERSIONS_FILE:-$KIT_DIR/versions.md}"
COMPOSE_FILE="$KIT_DIR/compose.staging.yml"

# Repository list. Must match versions.md.
REPOS=(
  tolo-manifest
  tolo-service-gateway
  jetstream-http-push
  tolo-tenant-management
  tolo-graph-authoring
  tolo-observation
  tolo-operation
  tolo-flow-control
  tolo-edge-bridge
  tolo-guest
  tolo-realtime
  tolo-web
  tolo-idp
)

# Fixed tolo-fixture values (same as tolo-manifest base + components/idp).
TOLO_TENANT_ID_VALUE="0123456789abcdef"
TOLO_TENANT_SUBDOMAIN_VALUE="test"
TOLO_EVENT_ID_VALUE="fedcba9876543210"
TOLO_OWNER_SUB_VALUE="e55e987a-c0db-4d9a-926f-3d4d2aef1da1"

# Secret keys stored in $ETC_DIR/secrets.env.
SECRET_KEYS=(
  TOLO_INTROSPECTION_CLIENT_SECRET
  TOLO_TM_DB_PASSWORD
  TOLO_GA_DB_PASSWORD
  TOLO_OBS_DB_PASSWORD
  TOLO_OP_DB_PASSWORD
  TOLO_GUEST_DB_PASSWORD
  TOLO_RT_DB_PASSWORD
  TOLO_IDP_DB_PASSWORD
  TOLO_WEB_AUTH_DB_PASSWORD
  TOLO_IDP_CONSOLE_UI_CLIENT_SECRET
  TOLO_IDP_EDGE_PAGE_CLIENT_SECRET
  TOLO_IDP_OBSERVATION_CONNECTION_CLIENT_SECRET
  TOLO_WEB_AUTH_SECRET
)

# Reproducible build target mapping for a repository.
# Format: ENV_VAR_FOR_IMAGE|image_name|target|build_secret
# An empty target means the Dockerfile's final stage.
image_specs_for_repo() {
  case "$1" in
    tolo-service-gateway)
      echo "TOLO_SERVICE_GATEWAY_IMAGE|tolo-service-gateway||"
      ;;
    jetstream-http-push)
      echo "TOLO_PUSH_RELAY_IMAGE|jetstream-http-push||"
      ;;
    tolo-tenant-management)
      echo "TOLO_TM_IMAGE|tolo-tenant-management||"
      echo "TOLO_TM_MIGRATE_IMAGE|tolo-tenant-management-migrate|migrate|"
      ;;
    tolo-graph-authoring)
      echo "TOLO_GA_IMAGE|tolo-graph-authoring||"
      echo "TOLO_GA_MIGRATE_IMAGE|tolo-graph-authoring-migrate|migrate|"
      ;;
    tolo-observation)
      echo "TOLO_OBS_IMAGE|tolo-observation||"
      echo "TOLO_OBS_MIGRATE_IMAGE|tolo-observation-migrate|migrate|"
      ;;
    tolo-operation)
      echo "TOLO_OP_IMAGE|tolo-operation||"
      echo "TOLO_OP_MIGRATE_IMAGE|tolo-operation-migrate|migrate|"
      ;;
    tolo-flow-control)
      echo "TOLO_FLOW_IMAGE|tolo-flow-control||"
      ;;
    tolo-edge-bridge)
      echo "TOLO_EDGE_BRIDGE_IMAGE|tolo-edge-bridge||"
      ;;
    tolo-guest)
      echo "TOLO_GUEST_IMAGE|tolo-guest||"
      echo "TOLO_GUEST_MIGRATE_IMAGE|tolo-guest-migrate|migrate|"
      ;;
    tolo-realtime)
      echo "TOLO_RT_IMAGE|tolo-realtime||"
      echo "TOLO_RT_MIGRATE_IMAGE|tolo-realtime-migrate|migrate|"
      ;;
    tolo-web)
      echo "TOLO_WEB_IMAGE|tolo-web||npm_token"
      ;;
    tolo-idp)
      # Locally built JVM image (same layout as ghcr.io/pj-hoakari/tolo-idp-jvm).
      echo "TOLO_IDP_IMAGE|tolo-idp-jvm||"
      ;;
    tolo-manifest)
      ;;
    *)
      die "unknown repository: $1"
      ;;
  esac
}

log() {
  printf '[hoakari] %s\n' "$*" >&2
}

warn() {
  printf '[hoakari] WARNING: %s\n' "$*" >&2
}

die() {
  printf '[hoakari] ERROR: %s\n' "$*" >&2
  exit 1
}

require_cmd() {
  local c
  for c in "$@"; do
    command -v "$c" >/dev/null 2>&1 || die "required command not found: $c"
  done
}

repo_url() {
  printf 'https://github.com/pj-hoakari/%s.git\n' "$1"
}

image_tag() {
  local image="$1" sha="$2"
  printf 'ghcr.io/pj-hoakari/%s:sha-%s\n' "$image" "${sha:0:12}"
}

load_versions() {
  declare -gA VERSIONS=()
  local line key val repo known
  [[ -f "$VERSIONS_FILE" ]] || die "versions file not found: $VERSIONS_FILE"
  while IFS= read -r line || [[ -n "$line" ]]; do
    line="${line#"${line%%[![:space:]]*}"}"
    line="${line%"${line##*[![:space:]]}"}"
    [[ -z "$line" ]] && continue
    [[ "$line" == \#* ]] && continue
    if [[ "$line" =~ ^-[[:space:]]*([A-Za-z0-9._-]+):[[:space:]]*([^[:space:]]+)$ ]]; then
      key="${BASH_REMATCH[1]}"
      val="${BASH_REMATCH[2]}"
    else
      die "invalid line in $VERSIONS_FILE: $line"
    fi
    [[ -n "${VERSIONS[$key]:-}" ]] && die "duplicate repository in $VERSIONS_FILE: $key"
    known=0
    for repo in "${REPOS[@]}"; do
      [[ "$repo" == "$key" ]] && known=1
    done
    [[ "$known" == 1 ]] || die "unknown repository in $VERSIONS_FILE: $key"
    VERSIONS[$key]="$val"
  done <"$VERSIONS_FILE"
  for repo in "${REPOS[@]}"; do
    [[ -n "${VERSIONS[$repo]:-}" ]] || die "missing repository in $VERSIONS_FILE: $repo"
  done
}

resolve_ref() {
  local repo="$1" ref="$2" url out head tag peeled sha
  url="$(repo_url "$repo")"

  if [[ "$ref" =~ ^[0-9a-f]{40}$ ]]; then
    printf '%s\n' "$ref"
    return 0
  fi

  case "$ref" in
    pull/*)
      out="$(git ls-remote "$url" "refs/$ref" || true)"
      sha="$(printf '%s\n' "$out" | awk -v r="refs/$ref" '$2 == r { print $1 }')"
      [[ -n "$sha" ]] && { printf '%s\n' "$sha"; return 0; }
      ;;
    *)
      out="$(git ls-remote "$url" \
        "refs/heads/$ref" \
        "refs/tags/$ref" \
        "refs/tags/$ref^{}" || true)"
      head="$(printf '%s\n' "$out" | awk -v r="refs/heads/$ref" '$2 == r { print $1 }')"
      tag="$(printf '%s\n' "$out" | awk -v r="refs/tags/$ref" '$2 == r { print $1 }')"
      peeled="$(printf '%s\n' "$out" | awk -v r="refs/tags/$ref^{}" '$2 == r { print $1 }')"
      if [[ -n "$head" ]]; then
        printf '%s\n' "$head"
        return 0
      fi
      if [[ -n "$peeled" ]]; then
        printf '%s\n' "$peeled"
        return 0
      fi
      if [[ -n "$tag" ]]; then
        printf '%s\n' "$tag"
        return 0
      fi
      ;;
  esac

  # Short commit hash: ask GitHub for the full sha.
  if [[ "$ref" =~ ^[0-9a-fA-F]{7,39}$ ]]; then
    sha="$(curl -fsSL -H 'Accept: application/vnd.github+json' \
      "https://api.github.com/repos/pj-hoakari/$repo/commits/$ref" 2>/dev/null |
      jq -r '.sha // empty' 2>/dev/null || true)"
    if [[ "$sha" =~ ^[0-9a-f]{40}$ ]]; then
      printf '%s\n' "$sha"
      return 0
    fi
  fi

  die "cannot resolve $repo ref '$ref' (use a full sha if resolution fails)"
}

ensure_mirror() {
  local repo="$1" dir url
  dir="$REPOS_DIR/$repo.git"
  url="$(repo_url "$repo")"
  if [[ ! -d "$dir" ]]; then
    mkdir -p "$REPOS_DIR"
    git init --quiet --bare "$dir"
    git --git-dir="$dir" remote add origin "$url"
  else
    git --git-dir="$dir" remote set-url origin "$url"
  fi
}

fetch_commit() {
  local repo="$1" sha="$2" dir
  dir="$REPOS_DIR/$repo.git"
  ensure_mirror "$repo"
  if git --git-dir="$dir" cat-file -e "$sha^{commit}" 2>/dev/null; then
    return 0
  fi
  log "fetch $repo $sha"
  if ! git --git-dir="$dir" fetch --quiet --depth=1 origin "$sha" 2>/dev/null; then
    die "failed to fetch $repo at $sha (commit may not be reachable from a public ref)"
  fi
  git --git-dir="$dir" cat-file -e "$sha^{commit}" 2>/dev/null ||
    die "fetched $repo but commit $sha is still missing"
}

export_tree() {
  local repo="$1" sha="$2" dest="$3"
  rm -rf "$dest"
  mkdir -p "$dest"
  git --git-dir="$REPOS_DIR/$repo.git" archive "$sha" | tar -x -C "$dest"
}

dockerfile_has_stage() {
  local dockerfile="$1" stage="$2"
  grep -qiE "^[[:space:]]*FROM[[:space:]].+[[:space:]]+AS[[:space:]]+${stage}([[:space:]]|$)" "$dockerfile"
}

load_env_file() {
  local file="$1"
  [[ -f "$file" ]] || die "env file not found: $file"
  set -a
  # shellcheck disable=SC1090
  source "$file"
  set +a
}
