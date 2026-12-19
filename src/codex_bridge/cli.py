"""Command-line entry point for the bridge and agent setup."""

import argparse
import json
import math
import os
import platform
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional

from . import __version__, installers, platform_utils, server


def _doctor() -> int:
    print(f"OS: {platform.platform()}")
    print(f"Python: {platform.python_version()}")
    found = False
    try:
        command, env, path = platform_utils.find_codex_command()
        found = True
        print(f"Codex executable: {path}")
        print(f"Codex command: {json.dumps(command, ensure_ascii=False)}")
        version = subprocess.run(command + ["--version"], env=env, capture_output=True,
                                 text=True, errors="replace", timeout=5)
        if version.returncode == 0:
            print(f"Codex version: {version.stdout.strip() or version.stderr.strip() or 'No output'}")
        else:
            print(f"Codex version: command exited with {version.returncode}")
    except (RuntimeError, OSError, subprocess.TimeoutExpired) as exc:
        print(f"Codex check: {exc}")

    data_dir = platform_utils.resolve_data_dir().absolute()
    parent = next((path for path in (data_dir, *data_dir.parents) if path.exists()), data_dir)
    writable = parent.is_dir() and os.access(parent, os.W_OK | os.X_OK)
    print(f"Data directory: {data_dir} ({'writable' if writable else 'not writable'})")
    agents = installers.detect_installed_agents()
    print(f"Detected agents: {', '.join(agents) or 'none'}")
    return 0 if found and sys.version_info >= (3, 9) else 1


def _status() -> int:
    path = server.get_heartbeat_path()
    try:
        heartbeat = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        print(f"No telemetry yet ({path}). Runs appear after an MCP tool call.")
        return 0
    if not isinstance(heartbeat, dict):
        raise ValueError(f"Invalid heartbeat in {path}: expected a JSON object")
    active, recent = heartbeat.get("active", {}), heartbeat.get("recent", [])
    if not isinstance(active, dict) or not isinstance(recent, list):
        raise ValueError(f"Invalid active or recent runs in {path}")
    print(f"Heartbeat: {path}")
    for heading, runs in (("Active runs", active.values()), ("Recent runs", recent)):
        print(f"{heading} ({len(runs)}):")
        for run in runs:
            if isinstance(run, dict):
                print(json.dumps({k: v for k, v in run.items() if not k.startswith("_")},
                                 ensure_ascii=False, indent=2))
    return 0


def _wait_json(payload: dict, code: int) -> int:
    print(json.dumps(payload, ensure_ascii=True, separators=(",", ":")))
    return code


def _wait_result(path: Path, entry: dict, code: int, *, state: Optional[str] = None) -> int:
    summary = {key: entry.get(key) for key in (
        "run_id", "tool", "label", "state", "ok", "exit_code", "elapsed_seconds", "session_id", "audit_log_path",
    )}
    if "parent_session_id" in entry:
        summary["parent_session_id"] = entry["parent_session_id"]
    if state is not None:
        summary.update(state=state, ok=False)
    return _wait_json({**summary, "heartbeat_path": str(path)}, code)


def _iso_epoch(value: object) -> float:
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed.timestamp()
        except (ValueError, OverflowError, OSError):
            pass
    return 0.0


def _orphaned(entry: dict, stale_seconds: float) -> bool:
    epoch = entry.get("heartbeat_epoch")
    if type(epoch) not in (int, float):
        epoch = _iso_epoch(entry.get("last_event_at"))
    if time.time() - epoch > stale_seconds:
        return True
    pid = entry.get("server_pid")
    if os.name != "nt" and type(pid) is int and pid > 0:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        except PermissionError:
            pass
    return False


def _wait(args: argparse.Namespace) -> int:
    data_dir = args.data_dir if args.data_dir is not None else platform_utils.resolve_data_dir()
    path = platform_utils.resolve_path(data_dir) / "logs" / "heartbeat.json"
    if (not all(math.isfinite(value) and value >= 0 for value in (args.stale_seconds, args.max_wait))
            or not math.isfinite(args.poll_interval) or args.poll_interval <= 0):
        raise ValueError("Wait durations must be finite and non-negative, and --poll-interval must be positive.")

    def read(*, watching: bool = False):
        snapshot = server.read_heartbeat(path, retry_missing=watching)
        active = {run_id: {**entry, "run_id": run_id} for run_id, entry in snapshot.get("active", {}).items()
                  if isinstance(entry, dict)}
        recent = {entry["run_id"]: entry for entry in snapshot.get("recent", [])
                  if isinstance(entry, dict) and isinstance(entry.get("run_id"), str)}
        return active, recent

    active, recent = read()
    run_id = args.run_id
    if run_id is None:
        cwd = os.path.normcase(str(platform_utils.resolve_path(args.cwd)))
        now = time.time()
        fresh_recent = (entry for entry in recent.values() if 0 <= now - _iso_epoch(entry.get("finished_at")) <= 120)
        candidates = [
            entry for entry in (*active.values(), *fresh_recent)
            if isinstance(entry.get("cwd"), str) and os.path.normcase(entry["cwd"]) == cwd
        ]
        if len(candidates) > 1:
            return _wait_json({
                "ok": False, "state": "ambiguous", "error": "Multiple runs match --cwd. Pass a run_id.",
                "heartbeat_path": str(path),
                "candidates": [{key: entry.get(key) for key in ("run_id", "state", "label")} for entry in candidates],
            }, 2)
        if candidates:
            run_id = candidates[0]["run_id"]

    if run_id not in active and run_id not in recent:
        return _wait_json({"ok": False, "state": "missing", "run_id": run_id,
                           "heartbeat_path": str(path), "error": "No matching run."}, 2)

    deadline = time.monotonic() + args.max_wait
    last_entry = active.get(run_id)
    while True:
        if run_id in recent:
            entry = recent[run_id]
            return _wait_result(path, entry, 0 if entry.get("ok") is True else 1)
        entry = active.get(run_id)
        if entry is None:
            return _wait_result(path, last_entry, 1, state="lost")
        last_entry = entry
        if _orphaned(entry, args.stale_seconds):
            active, recent = read(watching=True)
            if run_id in active and run_id not in recent and _orphaned(active[run_id], args.stale_seconds):
                return _wait_result(path, active[run_id], 1, state="orphaned")
            continue
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return _wait_result(path, entry, 2, state="still_running")
        time.sleep(min(args.poll_interval, remaining))
        active, recent = read(watching=True)


class _CommandParser(argparse.ArgumentParser):
    def error(self, message):
        if self.prog.endswith(" wait"):
            raise SystemExit(_wait_json({"ok": False, "error": message}, 2))
        super().error(message)


def _selected_agents(values: List[str]) -> List[str]:
    selected = {}
    for value in values:
        for agent in value.split(","):
            agent = agent.strip()
            if agent == "all":
                selected.update(dict.fromkeys(installers.AGENTS))
            elif agent in installers.AGENTS:
                selected[agent] = None
            else:
                raise ValueError(f"Unknown agent {agent!r}. Choose from {', '.join((*installers.AGENTS, 'all'))}.")
    return list(selected)


def _configure(args: argparse.Namespace) -> int:
    setup = args.command == "setup"
    values = args.agent
    if not values:
        options = ", ".join((*installers.AGENTS, "all"))
        if not setup or not sys.stdin.isatty():
            raise ValueError(f"Pass --agent with one or more agents: {options}.")
        default = ",".join(installers.detect_installed_agents()) or "generic"
        if args.yes:
            values = [default]
        else:
            print(f"Select agents (comma-separated): {options}")
            try:
                values = [input(f"Agents [{default}]: ").strip() or default]
            except EOFError:
                raise ValueError("No selection received. Pass --agent to select agents explicitly.") from None

    options = {"scope": args.scope, "project_dir": args.project_dir, "dry_run": args.dry_run}
    for agent in _selected_agents(values):
        snippets = {}
        if setup:
            paths, snippets = installers.install_agent(
                agent, **options, launcher=args.launcher, review_model=args.review_model,
                impl_model=args.impl_model, language=args.language,
            )
        else:
            paths = installers.uninstall_agent(agent, **options)
        action = ("Would update" if setup else "Would change") if args.dry_run else ("Updated" if setup else "Changed")
        print(f"{agent} ({args.scope}): {action + ' paths' if paths else 'No changes needed'}")
        for path in paths:
            print(f"  {path}")
        if agent == "windsurf" and args.scope == "project":
            if setup:
                print("Configure MCP in Windsurf's user settings with the JSON below, or run "
                      "`codex-bridge setup --agent windsurf --scope user`.")
            else:
                print("To remove a user-scoped MCP entry, run `codex-bridge uninstall --agent windsurf --scope user`.")
        for label, snippet in snippets.items():
            print(f"{label}:\n{json.dumps(snippet, ensure_ascii=False, indent=2)}")
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="codex-bridge", description=__doc__)
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    commands = parser.add_subparsers(dest="command", required=True, parser_class=_CommandParser)
    commands.add_parser("mcp", help="run the stdio MCP server")
    commands.add_parser("doctor", help="check the local Codex and bridge environment")
    commands.add_parser("status", help="show active and recent bridge runs")
    wait = commands.add_parser("wait", help="wait locally for a bridge run to finish")
    wait.add_argument("run_id", nargs="?")
    wait.add_argument("--cwd", type=Path, default=Path("."))
    wait.add_argument("--data-dir", type=Path)
    wait.add_argument("--stale-seconds", type=float, default=60)
    wait.add_argument("--max-wait", type=float, default=1800)
    wait.add_argument("--poll-interval", type=float, default=1.0)
    setup = commands.add_parser("setup", help="install the skill and MCP configuration")
    uninstall = commands.add_parser("uninstall", help="remove the skill and MCP configuration")
    for command in (setup, uninstall):
        command.add_argument("--agent", action="append", help="agent name(s), comma-separated or repeatable; supports all")
        command.add_argument("--scope", choices=("user", "project"), default="user")
        command.add_argument("--project-dir", type=Path, default=Path("."))
        command.add_argument("--dry-run", action="store_true", help="preview changes without writing files")
    setup.add_argument("--launcher", choices=installers.LAUNCHERS, default="auto")
    setup.add_argument("--review-model")
    setup.add_argument("--impl-model")
    setup.add_argument("--language", choices=("auto", "en", "zh"))
    setup.add_argument("--yes", action="store_true", help="accept the detected default selection in interactive setup")

    args, extra = parser.parse_known_args(argv)
    if extra:
        (wait if args.command == "wait" else parser).error(f"unrecognized arguments: {' '.join(extra)}")
    if args.command == "wait":
        try:
            return _wait(args)
        except (OSError, RuntimeError, ValueError) as exc:
            return _wait_json({"ok": False, "run_id": args.run_id, "error": str(exc)}, 2)
    try:
        if args.command == "mcp":
            return server.main()
        for stream in (sys.stdout, sys.stderr):
            if hasattr(stream, "reconfigure"):
                try:
                    stream.reconfigure(errors="replace")
                except (OSError, ValueError):
                    pass
        if args.command == "doctor":
            return _doctor()
        if args.command == "status":
            return _status()
        return _configure(args)
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"codex-bridge: {exc}", file=sys.stderr)
        return 1
