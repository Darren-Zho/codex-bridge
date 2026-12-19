"""Install the bridge and its skill into supported coding agents."""

import json
import os
import shutil
import stat
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple

from . import REPO_GIT_URL, platform_utils

SERVER_NAME = "codex-bridge"
AGENTS = ("antigravity", "claude-code", "cursor", "windsurf", "generic")
LAUNCHERS = ("auto", "binary", "uvx", "python")
SKILL = Path("skills/dual-agent-dev")
PLUGIN_ASSETS = (Path("plugin.json"), Path("assets/logo.svg"))


def _home_path(home: Optional[Path], platform: str, env: Mapping[str, str]) -> Path:
    if home is None and platform == "win32" and env.get("USERPROFILE"):
        home = Path(env["USERPROFILE"])
    return Path(home).expanduser() if home is not None else Path.home()


def _asset(relative: Path) -> Path:
    module = Path(__file__).resolve()
    bundled = module.parent / "_bundled_assets" / relative
    if bundled.exists():
        return bundled
    return module.parents[2] / relative


def _stable_executable(
    name: str, fallback: Path, env: Mapping[str, str], platform: str
) -> Optional[Path]:
    windows = platform == "win32"
    separator = ";" if windows else ":"
    name += ".exe" if windows else ""
    for directory in (*env.get("PATH", "").split(separator), str(fallback)):
        candidate = platform_utils.find_executable_in_path((name,), {"PATH": directory}, platform=platform)
        if candidate is not None and not platform_utils.is_ephemeral_env(candidate):
            return candidate
    return None


def resolve_launcher(
    mode: str = "auto", *, home: Optional[Path] = None, platform: Optional[str] = None,
    env: Optional[Mapping[str, str]] = None,
) -> Tuple[str, List[str]]:
    if mode not in LAUNCHERS:
        raise ValueError(f"Unknown launcher: {mode}")
    platform = platform or sys.platform
    env = os.environ if env is None else env
    install_hint = f"Run `uv tool install {REPO_GIT_URL}`"
    if mode in ("auto", "binary"):
        binary = _stable_executable("codex-bridge-mcp", Path(sys.executable).parent, env, platform)
        if binary is not None:
            return str(binary), []
        if mode == "binary":
            raise RuntimeError(f"No stable codex-bridge-mcp executable found. {install_hint} or use --launcher uvx.")

    if mode in ("auto", "uvx"):
        local_bin = _home_path(home, platform, env) / ".local" / "bin"
        args = ["--from", REPO_GIT_URL, "codex-bridge-mcp"]
        for executable, prefix in (("uvx", []), ("uv", ["tool", "run"])):
            launcher = _stable_executable(executable, local_bin, env, platform)
            if launcher is not None:
                return str(launcher), prefix + args
        if mode == "uvx":
            raise RuntimeError("No stable uvx or uv executable found. Install uv or use a stable binary or Python launcher.")

    if platform_utils.is_ephemeral_env(sys.executable):
        raise RuntimeError(f"Python is in a temporary environment: {sys.executable}. {install_hint} or use --launcher uvx with a stable uv installation.")
    if not Path(sys.executable).is_absolute():
        raise RuntimeError("Python executable path is not absolute. Use --launcher binary or --launcher uvx.")
    return sys.executable, ["-m", "codex_bridge", "mcp"]


def detect_installed_agents(home: Optional[Path] = None) -> List[str]:
    base = _home_path(home, sys.platform, os.environ)
    return [agent for agent, config in (
        ("antigravity", base / ".gemini/config"),
        ("claude-code", base / ".claude"),
        ("cursor", base / ".cursor"),
        ("windsurf", base / ".codeium/windsurf"),
    ) if config.is_dir() or (agent == "claude-code" and (base / ".claude.json").is_file())]


def _locations(
    agent: str, scope: str, project_dir: Path, home: Optional[Path], platform: Optional[str],
) -> Tuple[Path, Path, Optional[Path], Optional[Path]]:
    if scope not in ("user", "project"):
        raise ValueError(f"Unknown scope: {scope}")
    base = (_home_path(home, platform or sys.platform, os.environ) if scope == "user"
            else Path(project_dir).expanduser()).resolve()
    if agent == "antigravity":
        plugin = base / (".gemini/config/plugins" if scope == "user" else ".agents/plugins") / SERVER_NAME
        return base, plugin / SKILL, plugin / "mcp_config.json", plugin
    if agent == "claude-code":
        return base, base / ".claude" / SKILL, base / (".claude.json" if scope == "user" else ".mcp.json"), None
    if agent == "cursor":
        return base, base / ".cursor" / SKILL, base / ".cursor/mcp.json", None
    if agent == "windsurf" and scope == "user":
        root = base / ".codeium/windsurf"
        return base, root / SKILL, root / "mcp_config.json", None
    if agent in ("generic", "windsurf"):
        return base, base / ".agents" / SKILL, None, None
    raise ValueError(f"Unknown agent: {agent}")


def _check_path(path: Path, base: Path) -> None:
    while path != base:
        if path.is_symlink() or path.resolve() != path:
            raise ValueError(f"Managed path redirects outside its location: {path}")
        path = path.parent


def _replace_bytes(path: Path, data: bytes, mode: Optional[int] = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    stream = tempfile.NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}.", delete=False)
    temp = Path(stream.name)
    try:
        with stream:
            stream.write(data)
        if mode is not None:
            temp.chmod(mode)
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def _atomic_write_json(path: Path, payload: Dict[str, Any], *, dry_run: bool = False) -> None:
    if dry_run:
        return
    data = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    mode = None
    if path.exists():
        mode = stat.S_IMODE(path.stat().st_mode)
        _replace_bytes(path.with_name(path.name + ".bak"), path.read_bytes(), mode)
    _replace_bytes(path, data, mode)


def _load_config(path: Path) -> Dict[str, Any]:
    try:
        config = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}
    except (UnicodeError, ValueError) as exc:
        raise ValueError(f"Invalid JSON in {path}: {exc}") from exc
    if not isinstance(config, dict) or not isinstance(config.get("mcpServers", {}), dict):
        raise ValueError(f"Expected a JSON object with an optional mcpServers object in {path}")
    return config


def install_agent(
    agent: str, *, scope: str = "user", project_dir: Path = Path("."), home: Optional[Path] = None,
    platform: Optional[str] = None, launcher: str = "auto", review_model: Optional[str] = None,
    impl_model: Optional[str] = None, language: Optional[str] = None, dry_run: bool = False,
) -> Tuple[List[Path], Dict[str, Any]]:
    """Return paths changed (or planned) and any manual MCP configurations."""
    base, skill, config, plugin = _locations(agent, scope, project_dir, home, platform)
    command, args = resolve_launcher(launcher, home=home, platform=platform)
    env = {"PYTHONUNBUFFERED": "1"}
    if plugin is not None:
        env["CODEX_BRIDGE_DATA_DIR"] = "${PLUGIN_DATA}"
    env.update({key: value for key, value in (
        ("CODEX_REVIEW_MODEL", review_model), ("CODEX_IMPL_MODEL", impl_model), ("CODEX_LANGUAGE", language),
    ) if value is not None})
    entry = {"command": command, "args": args, "env": env}

    source = _asset(SKILL)
    if not (source / "SKILL.md").is_file():
        raise FileNotFoundError(f"Bundled skill missing: {source / 'SKILL.md'}")
    files = {skill / path.relative_to(source): path for path in sorted(source.rglob("*")) if path.is_file()}
    if plugin is not None:
        files.update({plugin / relative: _asset(relative) for relative in PLUGIN_ASSETS})
    for target, asset in files.items():
        _check_path(target, base)
        if not asset.is_file():
            raise FileNotFoundError(f"Bundled asset missing: {asset}")

    changed = []
    snippets = {}
    if config is not None:
        _check_path(config, base)
        payload = _load_config(config)
        servers = payload.setdefault("mcpServers", {})
        if servers.get(SERVER_NAME) != entry:
            if config.exists():
                changed.append(config.with_name(config.name + ".bak"))
            servers[SERVER_NAME] = entry
            _atomic_write_json(config, payload, dry_run=dry_run)
            changed.append(config)
    else:
        snippets["Standard MCP JSON"] = {"mcpServers": {SERVER_NAME: entry}}
        if agent == "generic":
            snippets["OpenCode (opencode.json)"] = {"mcp": {SERVER_NAME: {
                "type": "local", "command": [command, *args], "environment": env,
            }}}

    for target, asset in files.items():
        contents = asset.read_bytes()
        if not target.is_file() or target.read_bytes() != contents:
            if not dry_run:
                _replace_bytes(target, contents, stat.S_IMODE(asset.stat().st_mode))
            changed.append(target)
    return changed, snippets


def uninstall_agent(
    agent: str, *, scope: str = "user", project_dir: Path = Path("."), home: Optional[Path] = None,
    platform: Optional[str] = None, dry_run: bool = False,
) -> List[Path]:
    base, skill, config, plugin = _locations(agent, scope, project_dir, home, platform)
    managed = [skill]
    if plugin is not None:
        managed.extend((config, *(plugin / relative for relative in PLUGIN_ASSETS),
                        plugin / "server", plugin / "schemas", plugin / "README.md"))
    for path in managed:
        _check_path(path.parent, base)

    changed = []
    if config is not None and plugin is None:
        _check_path(config, base)
        payload = _load_config(config)
        servers = payload.get("mcpServers", {})
        if SERVER_NAME in servers:
            del servers[SERVER_NAME]
            _atomic_write_json(config, payload, dry_run=dry_run)
            changed.extend((config.with_name(config.name + ".bak"), config))

    for path in managed:
        if path.is_symlink() or path.is_file():
            if not dry_run:
                path.unlink()
        elif path.is_dir() and path.name in (SKILL.name, "server", "schemas"):
            if not dry_run:
                shutil.rmtree(path)
        else:
            continue
        changed.append(path)
        if not dry_run and plugin is not None:
            # Prune only inside the plugin installation, including its root.
            for parent in path.parents:
                if parent == plugin.parent:
                    break
                try:
                    parent.rmdir()
                except OSError:
                    break
    return changed
