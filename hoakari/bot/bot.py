#!/usr/bin/env python3
"""Discord bot for TOLO staging on vm-123.

Slash commands:
  /status                       current environment overview
  /versions                     desired vs last successful versions
  /deploy repo=ref [repo=ref]   update versions.md and run scripts/deploy.sh
  /rollback                     restore versions.md from last-good.md and deploy
  /logs service:<name>          recent container logs

The bot runs on vm-123 as the ubuntu user (docker group). It edits
/opt/hoakari/kit/versions.md and invokes the same scripts as manual deploys.
"""

from __future__ import annotations

import asyncio
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path

import discord
from discord import app_commands

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
KIT_DIR = Path(os.environ.get("HOAKARI_KIT_DIR", "/opt/hoakari/kit"))
DATA_DIR = Path(os.environ.get("HOAKARI_DATA_DIR", "/opt/hoakari"))
ETC_DIR = Path(os.environ.get("HOAKARI_ETC_DIR", "/etc/hoakari/staging"))
STATE_DIR = DATA_DIR / "state"
VERSIONS_FILE = KIT_DIR / "versions.md"
HISTORY_DIR = STATE_DIR / "versions-history"
LOG_DIR = STATE_DIR / "logs"
LAST_GOOD_MD = STATE_DIR / "last-good.md"
LAST_GOOD_ENV = STATE_DIR / "last-good.env"
LAST_GOOD_RESOLVED = STATE_DIR / "last-good.resolved.md"
LAST_GOOD_TS = STATE_DIR / "last-good.timestamp"
SETTINGS_FILE = ETC_DIR / "settings.env"
DEPLOY_SCRIPT = KIT_DIR / "scripts/deploy.sh"
DASHBOARD_URL = "https://grafana.usbharu.dev/d/tolo-staging/tolo-staging-c2b7-vm-123"

REPOS = [
    "tolo-manifest",
    "tolo-service-gateway",
    "jetstream-http-push",
    "tolo-tenant-management",
    "tolo-graph-authoring",
    "tolo-observation",
    "tolo-operation",
    "tolo-flow-control",
    "tolo-edge-bridge",
    "tolo-guest",
    "tolo-realtime",
    "tolo-web",
    "tolo-idp",
]

COMPOSE_SERVICES = [
    "alloy",
    "ingress",
    "service-gateway",
    "nats",
    "push-relay",
    "tenant-management-db",
    "tenant-management-migrate",
    "tenant-management-seed",
    "tenant-management",
    "graph-authoring-db",
    "graph-authoring-migrate",
    "graph-authoring",
    "observation-db",
    "observation-migrate",
    "observation",
    "operation-db",
    "operation-migrate",
    "operation",
    "flow-control",
    "edge-bridge",
    "guest-db",
    "guest-migrate",
    "guest",
    "realtime-db",
    "realtime-migrate",
    "realtime",
    "web-auth-db",
    "web-auth-schema",
    "web-auth-migrate",
    "tolo-idp-db",
    "tolo-idp-redis",
    "tolo-idp",
    "web",
]


def _id_set(name: str) -> set[int]:
    values = set()
    for part in os.environ.get(name, "").replace(",", " ").split():
        try:
            values.add(int(part))
        except ValueError:
            pass
    return values


ADMIN_IDS = _id_set("HOAKARI_ADMIN_USER_IDS")
ALLOWED_CHANNELS = _id_set("HOAKARI_ALLOWED_CHANNEL_IDS")

BULLET_RE = re.compile(r"^(\s*-\s*)([A-Za-z0-9._-]+)(:\s*)(\S+)(\s*)$")
REF_RE = re.compile(r"^[A-Za-z0-9._/-]{1,120}$")

ACTIVE_DEPLOY: asyncio.Task | None = None


# ---------------------------------------------------------------------------
# File helpers
# ---------------------------------------------------------------------------
def load_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return values
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip()
    return values


def parse_versions_file(path: Path) -> dict[str, str]:
    result: dict[str, str] = {}
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return result
    for line in text.splitlines():
        m = BULLET_RE.match(line)
        if not m:
            continue
        repo, ref = m.group(2), m.group(4)
        if repo in REPOS:
            result[repo] = ref
    return result


def parse_resolved_md(path: Path) -> dict[str, tuple[str, str]]:
    """Parse '- repo: fullsha (requested: ref)' lines into repo -> (sha, ref)."""
    result: dict[str, tuple[str, str]] = {}
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return result
    pat = re.compile(r"^-\s*([A-Za-z0-9._-]+):\s*([0-9a-f]{40})\s*\(requested:\s*([^)]+)\)\s*$")
    for line in text.splitlines():
        m = pat.match(line.strip())
        if m:
            result[m.group(1)] = (m.group(2), m.group(3))
    return result


def write_versions(changes: dict[str, str]) -> list[str]:
    """Update repo refs in versions.md preserving comments and line order."""
    if not VERSIONS_FILE.exists():
        raise RuntimeError(f"versions file not found: {VERSIONS_FILE}")
    original = VERSIONS_FILE.read_text(encoding="utf-8")
    lines = original.splitlines()
    pending = dict(changes)
    out: list[str] = []
    for line in lines:
        m = BULLET_RE.match(line)
        if m and m.group(2) in pending:
            repo = m.group(2)
            out.append(f"{m.group(1)}{repo}{m.group(3)}{pending.pop(repo)}{m.group(5)}")
        else:
            out.append(line)
    if pending:
        raise ValueError("repository not found in versions.md: " + ", ".join(sorted(pending)))

    HISTORY_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    (HISTORY_DIR / f"{stamp}.md").write_text(original, encoding="utf-8")

    new_text = "\n".join(out) + ("\n" if original.endswith("\n") or not original else "")
    tmp = VERSIONS_FILE.with_name(VERSIONS_FILE.name + ".tmp")
    tmp.write_text(new_text, encoding="utf-8")
    os.chmod(tmp, VERSIONS_FILE.stat().st_mode)
    os.replace(tmp, VERSIONS_FILE)
    return sorted(changes)


def parse_changes(text: str) -> dict[str, str]:
    changes: dict[str, str] = {}
    for token in re.split(r"[\s,]+", text.strip()):
        if not token:
            continue
        if "=" not in token:
            raise ValueError(f"invalid entry '{token}' (expected repo=ref)")
        repo, ref = token.split("=", 1)
        if repo not in REPOS:
            raise ValueError(f"unknown repository: {repo}")
        if not REF_RE.fullmatch(ref):
            raise ValueError(f"invalid ref for {repo}: {ref}")
        changes[repo] = ref
    if not changes:
        raise ValueError("no repository=ref entries given")
    return changes


def desired_changes(desired: dict[str, str], last_good_req: dict[str, str]) -> list[str]:
    changed = []
    for repo in REPOS:
        if desired.get(repo) != last_good_req.get(repo):
            changed.append(repo)
    return changed


def short(sha: str) -> str:
    return sha[:12]


# ---------------------------------------------------------------------------
# Process helpers
# ---------------------------------------------------------------------------
async def run_command(args: list[str], timeout: float = 10.0) -> tuple[int, str]:
    try:
        proc = await asyncio.create_subprocess_exec(
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
    except OSError as exc:
        return 127, str(exc)
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        return 124, f"timeout after {timeout}s"
    return proc.returncode or 0, out.decode("utf-8", "replace")


async def get_containers() -> tuple[dict[str, str] | None, str]:
    rc, out = await run_command(
        [
            "docker",
            "ps",
            "-a",
            "--filter",
            "label=com.docker.compose.project=hoakari-staging",
            "--format",
            '{{.Label "com.docker.compose.service"}}\t{{.Status}}',
        ],
        timeout=10,
    )
    if rc != 0:
        return None, out.strip()
    containers: dict[str, str] = {}
    for line in out.splitlines():
        if "\t" not in line:
            continue
        service, status = line.split("\t", 1)
        if service:
            containers[service.strip()] = status.strip()
    return containers, ""


def container_icon(status: str) -> str:
    s = status.lower()
    if "unhealthy" in s:
        return "❌"
    if s.startswith("up"):
        if "health: starting" in s:
            return "⏳"
        return "✅"
    if s.startswith("exited (0)"):
        return "⚪"
    if s.startswith("created"):
        return "⏳"
    if s.startswith("restarting"):
        return "❌"
    return "❌"


def format_container_status(containers: dict[str, str] | None, error: str = "") -> tuple[str, int]:
    if containers is None:
        return f"docker ps failed: {error[:500]}", 0
    items: list[str] = []
    completed = 0
    for name in COMPOSE_SERVICES:
        status = containers.get(name)
        if status is None:
            items.append(f"{name} ❓")
            continue
        icon = container_icon(status)
        if icon == "⚪":
            completed += 1
        items.append(f"{name} {icon}")
    pairs = ["  ".join(items[i:i + 2]) for i in range(0, len(items), 2)]
    text = f"⚪ one-shot完了: {completed}\n" + "```\n" + "\n".join(pairs) + "\n```"
    if len(text) > 1024:
        text = text[:1019] + "\n```"
    return text, completed


def failed_services_from(containers: dict[str, str] | None) -> list[str]:
    if not containers:
        return []
    return [
        name
        for name in COMPOSE_SERVICES
        if containers.get(name) and container_icon(containers[name]) == "❌"
    ]


async def collect_failed_container_logs(containers: dict[str, str] | None) -> tuple[list[str], str]:
    failed = failed_services_from(containers)
    chunks: list[str] = []
    for name in failed[:4]:
        rc, out = await run_command(
            ["docker", "logs", "--tail", "20", f"hoakari-staging-{name}-1"], timeout=5
        )
        body = out.strip()
        if rc not in (0, 1) or not body:
            body = f"(failed to read logs: rc={rc})"
        chunks.append(f"--- {name} ---\n{body}")
    return failed, "\n".join(chunks)


async def check_health(settings: dict[str, str]) -> list[tuple[str, bool, str]]:
    ip = settings.get("TOLO_WG_IP", "").strip()
    if not ip:
        return [("TOLO_WG_IP", False, "missing in settings.env")]
    root = settings.get("TOLO_ROOT_DOMAIN", "tolo.usbharu.dev")
    auth = settings.get("TOLO_AUTH_HOST", f"auth.{root}")
    api = settings.get("TOLO_API_HOST", f"api.{root}")

    async def probe(name: str, host: str, path: str, ok_codes: set[int]) -> tuple[str, bool, str]:
        rc, out = await run_command(
            [
                "curl", "-sS", "--noproxy", "*", "--max-time", "4",
                "-o", "/dev/null", "-w", "%{http_code}",
                "-H", f"Host: {host}", f"http://{ip}{path}",
            ],
            timeout=6,
        )
        code = out.strip() if rc == 0 else f"ERR({rc})"
        try:
            ok = int(code) in ok_codes
        except ValueError:
            ok = False
        return name, ok, code

    return list(
        await asyncio.gather(
            probe("service-gateway /readyz", api, "/readyz", {200}),
            probe("tolo-idp /actuator/health", auth, "/actuator/health", {200}),
            probe("web /login", root, "/login", set(range(200, 400))),
            probe("tenant /", f"test.{root}", "/", set(range(200, 400))),
        )
    )


# ---------------------------------------------------------------------------
# Embeds
# ---------------------------------------------------------------------------
def build_status_embed(
    desired: dict[str, str],
    last_good_req: dict[str, str],
    resolved: dict[str, tuple[str, str]],
    timestamp: str,
    containers: dict[str, str] | None,
    container_error: str,
    health: list[tuple[str, bool, str]],
    settings: dict[str, str],
    failed_logs: str = "",
) -> discord.Embed:
    root = settings.get("TOLO_ROOT_DOMAIN", "tolo.usbharu.dev")
    auth = settings.get("TOLO_AUTH_HOST", f"auth.{root}")
    api = settings.get("TOLO_API_HOST", f"api.{root}")
    pending = desired_changes(desired, last_good_req)

    problems = False
    icons, _completed = format_container_status(containers, container_error)
    if containers is None or failed_services_from(containers):
        problems = True

    health_lines = []
    for name, ok, code in health:
        if not ok:
            problems = True
        health_lines.append(f"{'✅' if ok else '❌'} {name}: {code}")

    color = discord.Color.orange() if pending or problems else discord.Color.green()
    embed = discord.Embed(title="TOLO staging · vm-123", color=color)
    embed.description = (
        "```\n"
        f"web       https://{root}\n"
        f"tenant    https://test.{root}\n"
        f"auth      https://{auth}\n"
        f"api       https://{api}\n"
        "```\n"
        f"[Grafana dashboard]({DASHBOARD_URL})"
    )
    embed.add_field(name="Health", value="\n".join(health_lines), inline=False)

    if resolved:
        lines = []
        for repo in REPOS:
            if repo in resolved:
                sha, req = resolved[repo]
                lines.append(f"{repo}: {short(sha)} ({req})")
        deployed = "```\n" + "\n".join(lines) + "\n```"
        label = "Deployed (last-good"
        if timestamp:
            label += f" @ {timestamp}"
        label += ")"
        embed.add_field(name=label[:256], value=deployed[:1024], inline=False)
    else:
        embed.add_field(name="Deployed", value="no successful deployment recorded yet", inline=False)

    embed.add_field(name="Containers", value=icons[:1024], inline=False)

    if failed_logs:
        body = failed_logs[-900:].replace("```", "'''")
        embed.add_field(
            name="失敗コンテナのログ（末尾）",
            value="```\n" + body + "\n```",
            inline=False,
        )

    if pending:
        lines = []
        for repo in pending:
            dep = resolved.get(repo)
            dep_text = f"{short(dep[0])}" if dep else "not deployed"
            lines.append(f"{repo}: desired={desired.get(repo)} deployed={dep_text}")
        embed.add_field(
            name="Pending changes (versions.md differs from last-good)",
            value="```\n" + "\n".join(lines)[:960] + "\n```",
            inline=False,
        )

    embed.set_footer(text="Alloy → PVE LGTM (lab_host=vm-123, namespace=tolo-staging)")
    return embed


def build_versions_embed(
    desired: dict[str, str],
    last_good_req: dict[str, str],
    resolved: dict[str, tuple[str, str]],
    timestamp: str,
) -> discord.Embed:
    pending = desired_changes(desired, last_good_req)
    embed = discord.Embed(
        title="TOLO staging versions",
        color=discord.Color.orange() if pending else discord.Color.green(),
    )
    desired_lines = [f"{repo}: {desired.get(repo, '(missing)')}" for repo in REPOS]
    embed.add_field(
        name="Desired (versions.md)",
        value="```\n" + "\n".join(desired_lines)[:990] + "\n```",
        inline=False,
    )
    if resolved:
        deployed_lines = [
            f"{repo}: {short(resolved[repo][0])}" if repo in resolved else f"{repo}: (missing)"
            for repo in REPOS
        ]
        embed.add_field(
            name=f"Deployed (last-good @ {timestamp or 'unknown'})"[:256],
            value="```\n" + "\n".join(deployed_lines)[:990] + "\n```",
            inline=False,
        )
    else:
        embed.add_field(name="Deployed", value="no successful deployment recorded yet", inline=False)
    if pending:
        embed.add_field(
            name="Pending",
            value="\n".join(f"- {repo}: {desired.get(repo)}" for repo in pending)[:1024],
            inline=False,
        )
    return embed


BUILD_ICONS = {
    "pending": "·",
    "building": "🛠",
    "done": "✅",
    "cached": "✅",
    "failed": "❌",
}


def build_deploy_progress_embed(
    summary: str,
    actor: str,
    elapsed: int,
    phase: str,
    build_states: dict[str, str],
    containers: dict[str, str] | None,
    container_error: str,
) -> discord.Embed:
    embed = discord.Embed(
        title="TOLO deploy running",
        color=discord.Color.blurple(),
        description=(
            f"`{summary}` by {actor}\n"
            f"Phase: **{phase}** · {elapsed}s\n"
            "🛠 build中 / ⏳ 起動中 / ✅ healthy / ❌ 失敗 / ⚪ 完了"
        ),
    )
    if any(state != "pending" for state in build_states.values()):
        items = [f"{repo} {BUILD_ICONS.get(build_states.get(repo, 'pending'), '·')}" for repo in REPOS]
        lines = ["  ".join(items[i:i + 2]) for i in range(0, len(items), 2)]
        val = "```\n" + "\n".join(lines) + "\n```"
        if len(val) > 1024:
            val = val[:1019] + "\n```"
        embed.add_field(name="Build (repo)", value=val, inline=False)
    ctext, _ = format_container_status(containers, container_error)
    embed.add_field(name="Containers", value=ctext[:1024], inline=False)
    return embed


def build_deploy_result_embed(
    success: bool,
    summary: str,
    actor: str,
    elapsed: int,
    tail: list[str],
    log_path: Path,
    failed_services: list[str] | None = None,
    failed_logs: str = "",
    containers: dict[str, str] | None = None,
    container_error: str = "",
) -> discord.Embed:
    embed = discord.Embed(
        title="Deploy succeeded" if success else "Deploy failed",
        color=discord.Color.green() if success else discord.Color.red(),
        description=f"{summary}\nby {actor} · {elapsed}s · log: `{log_path}`",
    )
    if failed_services:
        embed.add_field(name="失敗コンテナ", value=", ".join(failed_services)[:1024], inline=False)
    if failed_logs:
        body = failed_logs[-900:].replace("```", "'''")
        embed.add_field(name="失敗コンテナのログ（末尾）", value="```\n" + body + "\n```", inline=False)
    if containers is not None:
        ctext, _ = format_container_status(containers, container_error)
        embed.add_field(name="Containers", value=ctext[:1024], inline=False)
    text = "\n".join(tail[-(10 if failed_logs else 16):])
    if len(text) > 900:
        text = text[-900:]
    if text:
        embed.add_field(name="デプロイログ末尾", value="```\n" + text.replace("```", "'''") + "\n```", inline=False)
    return embed


# ---------------------------------------------------------------------------
# Deployment runner
# ---------------------------------------------------------------------------
async def run_deploy(msg: discord.Message | None, summary: str, actor: str) -> None:
    start = time.monotonic()
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    log_path = LOG_DIR / f"deploy-{stamp}.log"
    env = os.environ.copy()
    env.setdefault("HOME", "/home/ubuntu")
    env["PATH"] = env.get("PATH", "") + ":/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
    env["HOAKARI_KIT_DIR"] = str(KIT_DIR)
    env["HOAKARI_DATA_DIR"] = str(DATA_DIR)
    env["HOAKARI_ETC_DIR"] = str(ETC_DIR)

    try:
        proc = await asyncio.create_subprocess_exec(
            "bash", str(DEPLOY_SCRIPT),
            cwd=str(KIT_DIR),
            env=env,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
    except OSError as exc:
        embed = build_deploy_result_embed(False, summary, actor, 0, [str(exc)], log_path)
        if msg:
            await msg.edit(content=None, embed=embed)
        return

    build_states = {repo: "pending" for repo in REPOS}
    phase = "準備"
    tail: list[str] = []

    def handle_line(line: str) -> None:
        nonlocal phase
        m = re.search(r"\[hoakari\] build start: ([A-Za-z0-9._-]+)@", line)
        if m and m.group(1) in build_states:
            build_states[m.group(1)] = "building"
            phase = "ビルド"
            return
        m = re.search(r"\[hoakari\] build done: ([A-Za-z0-9._-]+)@", line)
        if m and m.group(1) in build_states:
            build_states[m.group(1)] = "done"
            phase = "ビルド"
            return
        m = re.search(r"\[hoakari\] build cached: ([A-Za-z0-9._-]+)@", line)
        if m and m.group(1) in build_states:
            build_states[m.group(1)] = "cached"
            phase = "ビルド"
            return
        if "applying compose stack" in line:
            phase = "Compose 起動"
        elif "[hoakari] phase readiness" in line or "[hoakari] ready:" in line:
            phase = "ヘルスチェック"
        elif "running seed job" in line:
            phase = "seed 実行"
        elif "TOLO staging is up." in line:
            phase = "完了"

    async def pump() -> None:
        assert proc.stdout is not None
        with open(log_path, "w", encoding="utf-8") as logf:
            while True:
                raw = await proc.stdout.readline()
                if not raw:
                    break
                text = raw.decode("utf-8", "replace")
                logf.write(text)
                logf.flush()
                stripped = text.rstrip()
                if stripped:
                    tail.append(stripped)
                    del tail[:-30]
                    handle_line(stripped)

    pump_task = asyncio.create_task(pump())
    wait_task = asyncio.create_task(proc.wait())
    last_update = 0.0
    while True:
        done, _ = await asyncio.wait({wait_task}, timeout=8.0)
        now = time.monotonic()
        if msg and not done and now - last_update >= 8.0:
            last_update = now
            containers, cerr = await get_containers()
            embed = build_deploy_progress_embed(
                summary, actor, int(now - start), phase, build_states, containers, cerr
            )
            try:
                await msg.edit(content=None, embed=embed)
            except discord.HTTPException:
                pass
        if done:
            break
    rc = wait_task.result()
    await pump_task
    elapsed = int(time.monotonic() - start)
    containers, cerr = await get_containers()
    failed: list[str] = []
    failed_logs = ""
    if rc != 0:
        failed, failed_logs = await collect_failed_container_logs(containers)
    embed = build_deploy_result_embed(
        rc == 0, summary, actor, elapsed, tail, log_path, failed, failed_logs, containers, cerr
    )
    if msg:
        try:
            await msg.edit(content=None, embed=embed)
        except discord.HTTPException:
            pass


async def launch_deploy_task(interaction: discord.Interaction, summary: str) -> None:
    """Start the deploy task and post the initial channel message.

    The interaction must already have been responded to (deferred) by the caller.
    """
    global ACTIVE_DEPLOY
    msg = None
    try:
        msg = await interaction.channel.send(f"🚀 TOLO deploy started: {summary}")
    except Exception:
        pass
    actor = str(interaction.user)

    async def wrapper():
        global ACTIVE_DEPLOY
        try:
            await run_deploy(msg, summary, actor)
        finally:
            ACTIVE_DEPLOY = None

    ACTIVE_DEPLOY = asyncio.create_task(wrapper())


async def start_deploy(interaction: discord.Interaction, summary: str) -> None:
    global ACTIVE_DEPLOY
    if ACTIVE_DEPLOY and not ACTIVE_DEPLOY.done():
        await interaction.response.send_message("デプロイが実行中です。完了まで待ってください。", ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True, thinking=True)
    await launch_deploy_task(interaction, summary)
    await interaction.followup.send("デプロイを開始しました。進捗と結果はチャンネルに投稿します。", ephemeral=True)


async def resolve_default_branch(repo: str) -> tuple[str, str]:
    """Return (default_branch, full_sha) for the repository HEAD."""
    rc, out = await run_command(
        ["git", "ls-remote", "--symref", f"https://github.com/pj-hoakari/{repo}.git", "HEAD"],
        timeout=20,
    )
    if rc != 0:
        raise RuntimeError(f"{repo}: git ls-remote failed: {out.strip()[:200]}")
    branch = ""
    sha = ""
    for line in out.splitlines():
        if line.startswith("ref: "):
            left, _, _ = line.partition("\t")
            ref = left[len("ref: "):].strip()
            if ref.startswith("refs/heads/"):
                branch = ref[len("refs/heads/"):]
        elif line.endswith("\tHEAD"):
            candidate = line.split("\t", 1)[0].strip()
            if re.fullmatch(r"[0-9a-f]{40}", candidate):
                sha = candidate
    if not sha:
        raise RuntimeError(f"{repo}: could not resolve HEAD")
    if not branch:
        branch = "(unknown)"
    return branch, sha


# ---------------------------------------------------------------------------
# Discord commands
# ---------------------------------------------------------------------------
client = discord.Client(intents=discord.Intents.default())
tree = app_commands.CommandTree(client)
_synced = False


def channel_denied(interaction: discord.Interaction) -> bool:
    return bool(ALLOWED_CHANNELS) and interaction.channel_id not in ALLOWED_CHANNELS


def can_deploy(user: discord.abc.User) -> bool:
    if user.id in ADMIN_IDS:
        return True
    perms = getattr(user, "guild_permissions", None)
    return bool(perms and (perms.administrator or perms.manage_guild))


@tree.command(name="help", description="使い方とコマンド一覧を表示")
async def help_command(interaction: discord.Interaction) -> None:
    if channel_denied(interaction):
        await interaction.response.send_message("このチャンネルでは利用できません。", ephemeral=True)
        return
    embed = discord.Embed(
        title="TOLO staging Bot の使い方",
        description=(
            "vm-123 の TOLO staging 環境を Discord から操作・確認できます。\n"
            f"ダッシュボード: {DASHBOARD_URL}"
        ),
        color=discord.Color.blurple(),
    )
    embed.add_field(
        name="/status",
        value=(
            "今動いている環境を表示します。\n"
            "- URL・ヘルスチェック・コンテナ状態\n"
            "- 最後に成功したデプロイ（last-good）のコミット\n"
            "- `versions.md` との差分（未反映の変更）"
        ),
        inline=False,
    )
    embed.add_field(
        name="/versions",
        value="`versions.md`（希望するコミット/ブランチ）と last-good（実際にデプロイ済み）の一覧を表示します。",
        inline=False,
    )
    embed.add_field(
        name="/deploy repo=ref ...",
        value=(
            "動かすコミット・ブランチ・タグを指定してデプロイします。\n"
            "例: `/deploy tolo-observation=main`\n"
            "例: `/deploy tolo-web=abc1234 tolo-idp=v0.8.0`\n"
            "- 複数リポジトリは空白区切りで指定\n"
            "- `versions.md` を更新してからビルド・起動（非同期、進捗をチャンネルに投稿）\n"
            "- 実行には Manage Server / Administrator 権限が必要\n"
            "- ビルド失敗時は稼働中の環境を変更しません\n"
            "- 進捗ではリポジトリごとのビルド状態とコンテナごとの状態（🛠 build中 / ⏳ 起動中 / ✅ healthy / ❌ 失敗 / ⚪ 完了）を表示\n"
            "- 失敗した場合は失敗コンテナのログ末尾も表示します"
        ),
        inline=False,
    )
    embed.add_field(
        name="/deploy-latest",
        value=(
            "全リポジトリをデフォルトブランチの最新コミットに一括更新してデプロイします。\n"
            "- 各リポジトリの default branch（main / develop など）の HEAD を取得して `versions.md` に書き込み\n"
            "- そのままビルド・起動を実行（非同期、進捗をチャンネルに投稿）\n"
            "- 実行には Manage Server / Administrator 権限が必要"
        ),
        inline=False,
    )
    embed.add_field(
        name="/rollback",
        value="`versions.md` を最後に成功したデプロイ（last-good）の内容に戻して再デプロイします。",
        inline=False,
    )
    embed.add_field(
        name="/logs service:<name> lines:<n>",
        value=(
            "コンテナのログ末尾を表示します（自分のみに見えます）。\n"
            "例: `/logs service:tolo-idp lines:100`\n"
            "サービス名は入力中に候補が出ます。"
        ),
        inline=False,
    )
    embed.add_field(
        name="補足",
        value=(
            "- デプロイは最初のイメージビルドに時間がかかることがあります（変更コミットのみビルド）\n"
            "- 手動と同じく `/opt/hoakari/kit/versions.md` が管理元です\n"
            "- 管理用の Grafana: [TOLO staging · vm-123](" + DASHBOARD_URL + ")"
        ),
        inline=False,
    )
    embed.set_footer(text="TOLO staging · vm-123")
    await interaction.response.send_message(embed=embed, ephemeral=True)


@tree.command(name="status", description="Show the current TOLO staging environment")
async def status_command(interaction: discord.Interaction) -> None:
    if channel_denied(interaction):
        await interaction.response.send_message("このチャンネルでは利用できません。", ephemeral=True)
        return
    await interaction.response.defer()
    desired = parse_versions_file(VERSIONS_FILE)
    last_good_req = parse_versions_file(LAST_GOOD_MD)
    resolved = parse_resolved_md(LAST_GOOD_RESOLVED)
    timestamp = LAST_GOOD_TS.read_text().strip() if LAST_GOOD_TS.exists() else ""
    settings = load_env_file(SETTINGS_FILE)
    (containers, container_error), health = await asyncio.gather(
        get_containers(), check_health(settings)
    )
    _, failed_logs = await collect_failed_container_logs(containers)
    embed = build_status_embed(
        desired,
        last_good_req,
        resolved,
        timestamp,
        containers,
        container_error,
        health,
        settings,
        failed_logs=failed_logs,
    )
    await interaction.followup.send(embed=embed)


@tree.command(name="versions", description="Show desired versions.md and last successful deployment")
async def versions_command(interaction: discord.Interaction) -> None:
    if channel_denied(interaction):
        await interaction.response.send_message("このチャンネルでは利用できません。", ephemeral=True)
        return
    desired = parse_versions_file(VERSIONS_FILE)
    last_good_req = parse_versions_file(LAST_GOOD_MD)
    resolved = parse_resolved_md(LAST_GOOD_RESOLVED)
    timestamp = LAST_GOOD_TS.read_text().strip() if LAST_GOOD_TS.exists() else ""
    await interaction.response.send_message(
        embed=build_versions_embed(desired, last_good_req, resolved, timestamp)
    )


@tree.command(name="deploy", description="Update versions.md and deploy TOLO staging")
@app_commands.describe(changes="repo=ref を空白区切りで指定 例: tolo-observation=main tolo-web=abc1234")
async def deploy_command(interaction: discord.Interaction, changes: str) -> None:
    if channel_denied(interaction):
        await interaction.response.send_message("このチャンネルでは利用できません。", ephemeral=True)
        return
    if not can_deploy(interaction.user):
        await interaction.response.send_message("デプロイ権限がありません（Manage Server または管理者のみ）。", ephemeral=True)
        return
    if ACTIVE_DEPLOY and not ACTIVE_DEPLOY.done():
        await interaction.response.send_message("デプロイが実行中です。完了まで待ってください。", ephemeral=True)
        return
    try:
        changes_map = parse_changes(changes)
        current = parse_versions_file(VERSIONS_FILE)
        updated_repos = write_versions(changes_map)
    except (ValueError, RuntimeError, OSError) as exc:
        await interaction.response.send_message(f"変更を適用できません: {exc}", ephemeral=True)
        return
    summary = " ".join(f"{r}={changes_map[r]}" for r in updated_repos)
    await start_deploy(interaction, summary)


@tree.command(name="deploy-latest", description="全リポジトリをデフォルトブランチの最新コミットに一括更新してデプロイ")
async def deploy_latest_command(interaction: discord.Interaction) -> None:
    if channel_denied(interaction):
        await interaction.response.send_message("このチャンネルでは利用できません。", ephemeral=True)
        return
    if not can_deploy(interaction.user):
        await interaction.response.send_message("デプロイ権限がありません（Manage Server または管理者のみ）。", ephemeral=True)
        return
    if ACTIVE_DEPLOY and not ACTIVE_DEPLOY.done():
        await interaction.response.send_message("デプロイが実行中です。完了まで待ってください。", ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True, thinking=True)
    results = await asyncio.gather(
        *(resolve_default_branch(repo) for repo in REPOS), return_exceptions=True
    )
    resolved: dict[str, tuple[str, str]] = {}
    errors: list[str] = []
    for repo, res in zip(REPOS, results):
        if isinstance(res, BaseException):
            errors.append(f"{repo}: {res}")
        else:
            resolved[repo] = res
    if errors:
        await interaction.followup.send(
            "デフォルトブランチの解決に失敗したため変更していません:\n```\n"
            + "\n".join(errors)[:1500]
            + "\n```",
            ephemeral=True,
        )
        return
    changes = {repo: sha for repo, (_, sha) in resolved.items()}
    try:
        write_versions(changes)
    except (ValueError, RuntimeError, OSError) as exc:
        await interaction.followup.send(f"versions.md を更新できません: {exc}", ephemeral=True)
        return
    await launch_deploy_task(interaction, "latest default branches (13 repos)")
    lines = [f"{repo}: {branch} {short(sha)}" for repo, (branch, sha) in resolved.items()]
    await interaction.followup.send(
        "最新コミットに更新してデプロイを開始しました:\n```\n"
        + "\n".join(lines)[:1800]
        + "\n```",
        ephemeral=True,
    )


@tree.command(name="rollback", description="Restore versions.md from the last successful deployment and deploy")
async def rollback_command(interaction: discord.Interaction) -> None:
    if channel_denied(interaction):
        await interaction.response.send_message("このチャンネルでは利用できません。", ephemeral=True)
        return
    if not can_deploy(interaction.user):
        await interaction.response.send_message("デプロイ権限がありません（Manage Server または管理者のみ）。", ephemeral=True)
        return
    if ACTIVE_DEPLOY and not ACTIVE_DEPLOY.done():
        await interaction.response.send_message("デプロイが実行中です。完了まで待ってください。", ephemeral=True)
        return
    if not LAST_GOOD_MD.exists():
        await interaction.response.send_message("last-good.md がまだありません。", ephemeral=True)
        return
    desired = parse_versions_file(VERSIONS_FILE)
    last_good = parse_versions_file(LAST_GOOD_MD)
    if not last_good:
        await interaction.response.send_message("last-good.md を読めませんでした。", ephemeral=True)
        return
    diff = {r: last_good[r] for r in REPOS if r in last_good and desired.get(r) != last_good[r]}
    if not diff:
        await interaction.response.send_message("versions.md はすでに last-good と同じです。", ephemeral=True)
        return
    try:
        write_versions(diff)
    except (ValueError, RuntimeError, OSError) as exc:
        await interaction.response.send_message(f"rollback を適用できません: {exc}", ephemeral=True)
        return

    summary = "rollback to last-good (" + " ".join(f"{r}={diff[r]}" for r in sorted(diff)) + ")"
    await start_deploy(interaction, summary[:250])


async def service_autocomplete(
    interaction: discord.Interaction, current: str
) -> list[app_commands.Choice[str]]:
    current = current.lower()
    choices = [
        app_commands.Choice(name=s, value=s)
        for s in COMPOSE_SERVICES
        if current in s.lower()
    ]
    return choices[:25]


@tree.command(name="logs", description="Show recent logs of a TOLO staging container")
@app_commands.describe(service="Compose service name", lines="Number of lines (1-200, default 80)")
@app_commands.autocomplete(service=service_autocomplete)
async def logs_command(
    interaction: discord.Interaction,
    service: str,
    lines: app_commands.Range[int, 1, 200] = 80,
) -> None:
    if channel_denied(interaction):
        await interaction.response.send_message("このチャンネルでは利用できません。", ephemeral=True)
        return
    if service not in COMPOSE_SERVICES:
        await interaction.response.send_message(f"不明なサービス: {service}", ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True)
    rc, out = await run_command(
        ["docker", "logs", "--tail", str(lines), f"hoakari-staging-{service}-1"], timeout=10
    )
    text = out.strip()
    if len(text) > 1800:
        text = text[-1800:]
    text = text.replace("```", "'''")
    await interaction.followup.send(
        f"logs: {service} (last {lines} lines, exit={rc})\n```\n{text}\n```",
        ephemeral=True,
    )


@client.event
async def on_guild_join(guild: discord.Guild) -> None:
    try:
        tree.copy_global_to(guild=guild)
        await tree.sync(guild=guild)
        print(f"synced commands to joined guild {guild.id}", flush=True)
    except Exception as exc:  # pragma: no cover - network dependent
        print(f"guild command sync failed: {exc}", flush=True)


@client.event
async def on_ready() -> None:
    global _synced
    print(f"logged in as {client.user} (id={client.user.id if client.user else '?'})", flush=True)
    if _synced:
        return
    _synced = True
    try:
        for guild in client.guilds:
            tree.copy_global_to(guild=guild)
            await tree.sync(guild=guild)
            print(f"synced commands to guild {guild.id}", flush=True)
        await tree.sync()
        print("synced global commands", flush=True)
    except Exception as exc:  # pragma: no cover - network dependent
        print(f"command sync failed: {exc}", flush=True)


def main() -> None:
    token = os.environ.get("DISCORD_BOT_TOKEN", "").strip()
    if not token:
        raise SystemExit("DISCORD_BOT_TOKEN is not set (edit /etc/hoakari/bot.env)")
    client.run(token)


if __name__ == "__main__":
    main()
