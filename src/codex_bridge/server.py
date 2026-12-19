"""Stdio MCP bridge for the official local Codex CLI."""

from __future__ import annotations

import json
import os
import re
import shlex
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections import deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from codex_bridge import __version__, installers, platform_utils
from codex_bridge.platform_utils import (
    find_codex_command,
    popen_platform_kwargs,
    resolve_data_dir,
    resolve_path,
    terminate_process_tree,
    validate_cwd,
)

SCHEMAS_DIR = Path(__file__).resolve().parent / "schemas"

SERVER_NAME = "codex-bridge"
SERVER_VERSION = __version__
DEFAULT_PROTOCOL_VERSION = "2025-03-26"

ALLOWED_EFFORTS = {"low", "medium", "high", "xhigh"}
SCHEMA_FILES = {
    "plan_review": SCHEMAS_DIR / "plan_review.schema.json",
    "impl_report": SCHEMAS_DIR / "impl_report.schema.json",
}
MODEL_SLUG_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
# Reject leading '-' or '.' so a session_id can never be parsed as a CLI option.
SESSION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
EXTRA_CONFIG_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z0-9_-]+)*=.*")

_HEARTBEAT_LOCK = threading.Lock()
_STDOUT_LOCK = threading.Lock()
_ACTIVE_JOB_THREADS: set[threading.Thread] = set()
_ACTIVE_JOB_LOCK = threading.Lock()
_SHUTDOWN_EVENT = threading.Event()
ProgressCallback = Optional[Callable[[str], None]]
_MAX_RECENT_HEARTBEATS = 5
_STALE_ACTIVE_SECONDS = 7200
_HEARTBEAT_MIN_INTERVAL_SEC = 3.0
_POLL_INTERVAL_SEC = 0.5
_IDLE_HEARTBEAT_SEC = 5.0

_KEY_NAME_GROUP = r"(?:[A-Z0-9_-]*[_-])?(?:x-goog-api-key|api[_-]?key|authorization|access[_-]?token|auth[_-]?token|secret[_-]?key|token|secret|password)"
_SENSITIVE_KEY = re.compile(_KEY_NAME_GROUP, re.IGNORECASE)

_SECRET_PATTERNS: Tuple[Tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bsk-[A-Za-z0-9_-]{12,}\b"), "[REDACTED_KEY]"),
    (re.compile(r"\bAIza[A-Za-z0-9_-]{20,}\b"), "[REDACTED_KEY]"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9_]{20,}\b"), "[REDACTED_KEY]"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[REDACTED_KEY]"),
    (
        re.compile(r"(?i)\b(Bearer|Basic|Token|ApiKey)\s+(?!\[REDACTED)[A-Za-z0-9._~+/=-]{8,}"),
        r"\1 [REDACTED]",
    ),
    (
        # Quoted value (allows spaces inside quotes, e.g. {"Authorization": "Basic dXNlcjpwYXNz"}).
        re.compile(
            rf'(?i)(["\']?{_KEY_NAME_GROUP}["\']?\s*[:=]\s*)(["\'])'
            r'(?!\[REDACTED(?:_KEY)?\]\2)(?:\\[^\n]|(?!\2)[^\\\n])+\2'
        ),
        r"\1\2[REDACTED]\2",
    ),
    (
        # Unquoted value: handles auth scheme prefixes (e.g. `Authorization: Basic xyz`) and plain `KEY=val`.
        re.compile(
            rf'(?i)(["\']?{_KEY_NAME_GROUP}["\']?\s*[:=]\s*)(?!\[REDACTED)(?:(?:Bearer|Basic|Token|ApiKey)\s+)?[^\s"\',;}}\]]+'
        ),
        r"\1[REDACTED]",
    ),
)


def get_logs_dir() -> Path:
    return resolve_path(resolve_data_dir()) / "logs"


def get_heartbeat_path() -> Path:
    return get_logs_dir() / "heartbeat.json"


def _config_args() -> List[str]:
    args = ["-c", "notify=[]"] if os.environ.get("CODEX_DISABLE_NOTIFY", "1") != "0" else []
    extra = os.environ.get("CODEX_EXTRA_CONFIG", "")
    if extra.strip():
        for raw_entry in re.split(r"\r\n|[\r\n;]", extra):
            entry = raw_entry.strip()
            if not EXTRA_CONFIG_RE.fullmatch(entry):
                raise ValueError("Invalid CODEX_EXTRA_CONFIG entry. Expected a non-empty dotted key=value pair.")
            args.extend(["-c", entry])
    return args


def _language() -> str:
    language = os.environ.get("CODEX_LANGUAGE", "auto")
    return language if language in {"en", "zh"} else "auto"


def _output_instruction(language: str, schema_path: Optional[Path]) -> str:
    if language == "zh":
        output = "请用中文回答。"
        return output + (
            "严格遵循输出 JSON Schema，补充观察写入 `notes_markdown`，无补充则留空。"
            if schema_path else "请使用清晰的 Markdown。"
        )
    output = "Respond in English." if language == "en" else "Respond in the same language as the input documents or prompt."
    return output + (
        " Follow the output JSON Schema and put additional observations in `notes_markdown` (empty if none)."
        if schema_path else " Use clear Markdown."
    )


def _git_write_instruction(language: str) -> str:
    commands = "`git add`, `git commit`, `git reset`, `git checkout`, `git stash`, `git push`"
    if language == "zh":
        return f"禁止 Git 写操作，包括 {commands}。"
    return f"Do not run Git write operations, including {commands}."


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def redact_text(text: str, *, max_len: Optional[int] = None, single_line: bool = False) -> str:
    """Redact common credential/secret patterns and optionally compact to a short preview."""
    cleaned = text or ""
    for pattern, repl in _SECRET_PATTERNS:
        cleaned = pattern.sub(repl, cleaned)
    if single_line:
        cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if max_len is not None and len(cleaned) > max_len:
        cleaned = cleaned[: max(0, max_len - 1)].rstrip() + "…"
    return cleaned


def redact_obj(value: Any) -> Any:
    """Redact credentials in structured telemetry and its text values."""
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, dict):
        return {
            k: "[REDACTED]" if isinstance(k, str) and isinstance(v, str) and _SENSITIVE_KEY.fullmatch(k) else redact_obj(v)
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [redact_obj(item) for item in value]
    if isinstance(value, tuple):
        return [redact_obj(item) for item in value]
    return value


def validate_session_id(session_id: Any) -> str:
    if not isinstance(session_id, str) or not SESSION_ID_RE.fullmatch(session_id):
        raise ValueError("`session_id` must be a valid non-flag Codex session UUID/id.")
    return session_id


def _text_arg(value: Any, name: str) -> str:
    if value is None:
        return ""
    if not isinstance(value, str) or "\x00" in value:
        raise ValueError(f"`{name}` must be a valid string.")
    return value.strip()


def resolve_model(requested: Any, role: str) -> Optional[str]:
    default_model = os.environ.get(f"CODEX_{role.upper()}_MODEL", "").strip()
    value = _text_arg(requested, "model") or default_model
    if not value:
        return None
    if value.startswith("-") or not MODEL_SLUG_RE.fullmatch(value):
        raise ValueError("Invalid model identifier.")
    return value


def resolve_effort(requested: Any, role: str) -> Optional[str]:
    default_effort = os.environ.get(
        f"CODEX_{role.upper()}_REASONING_EFFORT", os.environ.get("CODEX_DEFAULT_REASONING_EFFORT", "high")
    )
    raw = _text_arg(default_effort if requested is None else requested, "reasoning_effort").lower()
    if not raw:
        return None
    if raw not in ALLOWED_EFFORTS:
        raise ValueError(f"Invalid reasoning_effort {raw!r}; expected one of {sorted(ALLOWED_EFFORTS)}")
    return raw


def resolve_timeout(requested: Any, default_sec: int = 900) -> int:
    if requested is None:
        return default_sec
    if isinstance(requested, bool) or not isinstance(requested, (int, float)):
        raise ValueError("`timeout_seconds` must be a positive integer.")
    val = int(requested)
    if not 30 <= val <= 1800:
        raise ValueError("`timeout_seconds` must be between 30 and 1800 seconds.")
    return val


def resolve_bool(requested: Any, default: bool, name: str) -> bool:
    if requested is None:
        return default
    if not isinstance(requested, bool):
        raise ValueError(f"`{name}` must be a boolean.")
    return requested


def resolve_schema_path(
    requested: Any, *, default_name: str, allowed_names: Sequence[str]
) -> Tuple[str, Optional[Path]]:
    name = _text_arg(requested, "schema") or default_name
    if name not in allowed_names:
        raise ValueError(f"`schema` must be one of: {', '.join(repr(n) for n in allowed_names)}.")
    return name, (None if name == "none" else SCHEMA_FILES[name])


class StreamEventTracker:
    """Incremental JSONL event parser for `codex exec --json` streams."""

    def __init__(self) -> None:
        self.session_id: Optional[str] = None
        self.usage: Optional[Dict[str, Any]] = None
        self.last_agent_message: Optional[str] = None
        self.event_errors: List[str] = []
        self.event_count = 0
        self.commands_count = 0
        self.files_touched: List[str] = []
        self.last_activity = "starting"
        self.last_event_at = _utc_now_iso()
        self._seen_cmd_ids: set[str] = set()
        self._seen_files: set[str] = set()

    def _add_file(self, path_val: Any) -> None:
        if isinstance(path_val, str) and path_val.strip():
            cleaned = redact_text(path_val.strip(), max_len=120, single_line=True)
            if cleaned not in self._seen_files:
                self._seen_files.add(cleaned)
                self.files_touched.append(cleaned)

    def feed_line(self, raw_line: str) -> bool:
        """Process one stdout line; return True on a significant progress transition."""
        line = raw_line.strip()
        if not line.startswith("{"):
            return False
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            return False
        if not isinstance(event, dict):
            return False

        significant = False
        self.event_count += 1
        self.last_event_at = _utc_now_iso()
        ev_type = str(event.get("type") or "")

        if not self.session_id:
            thread = event.get("thread")
            tid = (
                event.get("thread_id")
                or event.get("session_id")
                or event.get("conversation_id")
                or (thread.get("id") if isinstance(thread, dict) else None)
            )
            if isinstance(tid, str) and tid.strip():
                self.session_id = tid.strip()
                significant = True

        if isinstance(event.get("usage"), dict):
            self.usage = event["usage"]

        if ev_type in {"thread.started", "turn.completed"}:
            self.last_activity = "session started" if ev_type == "thread.started" else "turn completed"
            significant = True
        elif ev_type == "turn.started":
            self.last_activity = "turn started"
        elif ev_type in {"error", "turn.failed"}:
            detail = redact_obj(event.get("message") or event.get("error") or event)
            msg = redact_text(str(detail), max_len=240, single_line=True)
            self.event_errors.append(msg)
            self.last_activity = f"error: {msg[:100]}"
            significant = True

        item = event.get("item")
        if isinstance(item, dict):
            item_type = str(item.get("type") or "")
            item_id = str(item.get("id") or f"{item_type}:{self.event_count}")
            if item_type == "agent_message":
                text = item.get("text")
                if isinstance(text, str) and text.strip():
                    self.last_agent_message = text
                self.last_activity = "agent_message"
                significant = True
            elif item_type == "command_execution":
                if item_id not in self._seen_cmd_ids:
                    self._seen_cmd_ids.add(item_id)
                    self.commands_count += 1
                cmd_val = item.get("command") or item.get("cmd") or ""
                cmd_str = " ".join(str(x) for x in cmd_val) if isinstance(cmd_val, list) else str(cmd_val)
                prefix = "cmd done" if ev_type == "item.completed" or item.get("status") == "completed" else "cmd"
                self.last_activity = f"{prefix}: {redact_text(cmd_str, max_len=96, single_line=True)}"
                significant = True
            elif item_type == "file_change":
                changes = item.get("changes")
                for ch in (changes if isinstance(changes, list) else [item]):
                    if isinstance(ch, dict):
                        self._add_file(ch.get("path"))
                self.last_activity = f"file_change: {self.files_touched[-1] if self.files_touched else 'files'}"
                significant = True
            elif item_type == "mcp_tool_call":
                self.last_activity = f"mcp: {redact_text(str(item.get('tool') or item.get('name') or 'tool'), max_len=80, single_line=True)}"
                significant = True
            elif item_type in {"web_search", "reasoning"}:
                self.last_activity = item_type
                significant = item_type == "web_search"

        return significant

    def to_summary(self) -> Dict[str, Any]:
        return {
            "session_id": self.session_id,
            "usage": self.usage,
            "last_agent_message": self.last_agent_message,
            "event_errors": self.event_errors,
            "event_count": self.event_count,
            "commands_count": self.commands_count,
            "files_touched": list(self.files_touched),
            "last_activity": self.last_activity,
            "last_event_at": self.last_event_at,
        }


def _atomic_write_json(path: Path, payload: Dict[str, Any]) -> None:
    tmp_path = path.parent / f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        tmp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        for attempt in range(8):
            try:
                os.replace(tmp_path, path)
                break
            except OSError:
                if attempt == 7:
                    raise
                time.sleep(min(0.01 * (2 ** attempt), 0.1))
    finally:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass


def read_heartbeat(path: Path, *, retry_missing: bool = False) -> Dict[str, Any]:
    attempt = 0
    while True:
        try:
            state = json.loads(path.read_text(encoding="utf-8-sig"))
            if (not isinstance(state, dict) or not isinstance(state.get("active", {}), dict)
                    or not isinstance(state.get("recent", []), list)):
                raise ValueError(f"Invalid heartbeat snapshot: {path}")
            return state
        except FileNotFoundError:
            try:
                path.lstat()
            except FileNotFoundError:
                if not retry_missing or attempt == 6:
                    return {}
            if attempt == 6:
                raise
        except (OSError, ValueError):
            if attempt == 6:
                raise
        attempt += 1
        time.sleep(0.01 * attempt)


def _clean_recent(entry: Dict[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in entry.items() if not k.startswith("_") and k not in {"board_file", "heartbeat_epoch"}}


def update_heartbeat(
    run_id: str, entry: Dict[str, Any], *, finished: bool = False, require_success: bool = False,
    starting: bool = False,
) -> Optional[str]:
    """Atomically update `logs/heartbeat.json` with lightweight active/recent run progress."""
    try:
        heartbeat_path = get_heartbeat_path()
        heartbeat_path.parent.mkdir(parents=True, exist_ok=True)
        with _HEARTBEAT_LOCK, platform_utils.file_lock(heartbeat_path.with_suffix(".lock")):
            state = read_heartbeat(heartbeat_path)
            now_epoch = time.time()
            state["active"] = {
                k: {field: value for field, value in v.items() if field != "board_file"}
                for k, v in state.get("active", {}).items()
                if isinstance(v, dict)
                and not (isinstance(v.get("heartbeat_epoch", v.get("_started_epoch")), (int, float))
                         and now_epoch - v.get("heartbeat_epoch", v.get("_started_epoch")) > _STALE_ACTIVE_SECONDS)
            }
            if starting and run_id in state["active"]:
                raise RuntimeError(f"Run ID already active: {run_id}")
            state["recent"] = [
                _clean_recent(r) for r in state.get("recent", [])
                if isinstance(r, dict) and not ((starting or finished) and r.get("run_id") == run_id)
            ]

            redacted = redact_obj(entry)
            # Preserve the fields readers use to locate a run, session or audit file.
            for key in ("cwd", "audit_log", "audit_log_path", "session_id", "parent_session_id"):
                if key in entry:
                    redacted[key] = entry[key]
            entry = redacted
            entry.pop("board_file", None)
            entry["run_id"] = run_id
            if finished:
                state["active"].pop(run_id, None)
                state["recent"].insert(0, _clean_recent(entry))
            else:
                state["active"][run_id] = entry

            state["recent"] = state["recent"][:_MAX_RECENT_HEARTBEATS]
            state["updated_at"] = _utc_now_iso()
            _atomic_write_json(heartbeat_path, state)
            return str(heartbeat_path)
    except (OSError, ValueError) as exc:
        if require_success:
            raise RuntimeError(f"Could not update heartbeat: {exc}") from exc
        return None


def write_audit_log(tool_name: str, record: Dict[str, Any]) -> Optional[str]:
    """Persist a recursively redacted JSON audit record under `logs/`."""
    try:
        logs_dir = get_logs_dir()
        logs_dir.mkdir(parents=True, exist_ok=True)
        timestamp = datetime.now(timezone.utc)
        safe_tool = re.sub(r"[^a-zA-Z0-9_-]", "_", tool_name)
        payload = json.dumps(redact_obj(record), ensure_ascii=False, indent=2)
        while True:
            stamp = timestamp.strftime("%Y%m%dT%H%M%S.%fZ")
            log_path = logs_dir / f"{stamp}_{safe_tool}_{os.getpid()}.json"
            try:
                with log_path.open("x", encoding="utf-8", errors="backslashreplace") as handle:
                    handle.write(payload)
                return str(log_path)
            except FileExistsError:
                timestamp += timedelta(microseconds=1)
    except OSError:
        return None


def build_codex_exec_cmd(
    *,
    cmd_prefix: Sequence[str],
    exec_mode: str,
    cwd: str,
    sandbox: str,
    approve_for_me: bool,
    schema_path: Optional[Path],
    model: Optional[str],
    reasoning_effort: Optional[str],
    profile: Optional[str],
    worktree: bool,
    out_file: Path,
    target_session_id: Optional[str] = None,
    config_args: Optional[List[str]] = None,
) -> List[str]:
    """Construct compliant argv for `codex exec`, `codex exec resume`, or `codex exec fork`."""
    if exec_mode not in {"new", "resume", "fork"}:
        raise ValueError(f"Invalid exec mode: {exec_mode}")
    cmd = [*cmd_prefix, "exec"]
    if exec_mode == "new":
        cmd.extend(["-C", cwd])
        if profile:
            cmd.append(f"--profile={profile}")

    # Sandbox and approval flags belong to the parent exec command.
    if approve_for_me:
        cmd.append("--approve-for-me")
    elif sandbox in {"read-only", "workspace-write"}:
        cmd.extend(["-s", sandbox])
    elif sandbox != "inherited" or exec_mode == "new":
        raise ValueError(f"Invalid sandbox: {sandbox}")
    if exec_mode != "new":
        target_session_id = validate_session_id(target_session_id)
        cmd.append(exec_mode)

    cmd.extend(_config_args() if config_args is None else config_args)
    if model:
        cmd.extend(["-m", model])
    if reasoning_effort:
        cmd.extend(["-c", f'model_reasoning_effort="{reasoning_effort}"'])
    if schema_path is not None:
        cmd.extend(["--output-schema", str(schema_path)])
    if worktree:
        cmd.append("--worktree")

    if target_session_id is not None and exec_mode != "new":
        # `--` prevents any session_id from ever being parsed as an option.
        cmd.extend(["--json", "-o", str(out_file), "--", target_session_id, "-"])
    else:
        cmd.extend(["--json", "--color", "never", "-o", str(out_file), "-"])
    return cmd


def _run_subprocess_with_heartbeat(
    *,
    cmd: List[str],
    cwd: str,
    env: Dict[str, str],
    stdin_data: Optional[str],
    timeout_seconds: int,
    on_stdout_line: Callable[[str], bool],
    emit_heartbeat: Callable[[int, bool], None],
) -> Tuple[int, bool, bool, float, str]:
    """Run a child process with non-blocking stdin/stdout/stderr threads, timeout, and throttled heartbeats."""
    started_mono = time.monotonic()
    last_hb_mono = 0.0
    sent_transition = False
    hb_lock = threading.Lock()
    finished = False
    stderr_chunks: deque[str] = deque(maxlen=80)
    stdout_error: Optional[Exception] = None
    if _SHUTDOWN_EVENT.is_set():
        return 130, False, True, 0.0, ""

    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE if stdin_data is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
        cwd=cwd,
        env=env,
        **popen_platform_kwargs(),
    )

    def _write_stdin() -> None:
        if stdin_data is None or proc.stdin is None:
            return
        try:
            proc.stdin.write(stdin_data)
            proc.stdin.flush()
        except OSError:
            pass
        finally:
            try:
                proc.stdin.close()
            except OSError:
                pass

    def _read_stdout() -> None:
        nonlocal last_hb_mono, sent_transition, stdout_error
        if proc.stdout is None:
            return
        try:
            for line in proc.stdout:
                with hb_lock:
                    if finished:
                        return
                    now = time.monotonic()
                    if on_stdout_line(line) and (
                        not sent_transition or now - last_hb_mono >= _HEARTBEAT_MIN_INTERVAL_SEC
                    ):
                        emit_heartbeat(proc.pid, True)
                        last_hb_mono = now
                        sent_transition = True
        except OSError:
            pass
        except Exception as exc:
            stdout_error = exc
        finally:
            try:
                proc.stdout.close()
            except OSError:
                pass

    def _read_stderr() -> None:
        if proc.stderr is None:
            return
        try:
            for chunk in proc.stderr:
                stderr_chunks.append(chunk)
        except OSError:
            pass
        finally:
            try:
                proc.stderr.close()
            except OSError:
                pass

    threads = [
        threading.Thread(target=_write_stdin, daemon=True),
        threading.Thread(target=_read_stdout, daemon=True),
        threading.Thread(target=_read_stderr, daemon=True),
    ]
    deadline = started_mono + timeout_seconds
    timed_out = False
    cancelled = False
    try:
        emit_heartbeat(proc.pid, False)
        last_hb_mono = time.monotonic()
        for thread in threads:
            thread.start()
        while not _SHUTDOWN_EVENT.is_set():
            if stdout_error is not None:
                raise stdout_error
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                timed_out = True
                break
            try:
                proc.wait(timeout=min(_POLL_INTERVAL_SEC, remaining))
                break
            except subprocess.TimeoutExpired:
                with hb_lock:
                    now = time.monotonic()
                    if not _SHUTDOWN_EVENT.is_set() and now - last_hb_mono >= _IDLE_HEARTBEAT_SEC:
                        emit_heartbeat(proc.pid, True)
                        last_hb_mono = now
        cancelled = _SHUTDOWN_EVENT.is_set()
    finally:
        if proc.poll() is None:
            terminate_process_tree(proc)

        for thread in threads:
            if thread.ident is not None:
                thread.join(timeout=2.0)
        # Late stdout must not re-insert an active heartbeat after completion.
        with hb_lock:
            finished = True

    if stdout_error is not None and not cancelled:
        raise stdout_error
    exit_code = 130 if cancelled else (124 if timed_out else (proc.returncode if proc.returncode is not None else 1))
    elapsed_sec = round(time.monotonic() - started_mono, 2)
    return exit_code, timed_out and not cancelled, cancelled, elapsed_sec, "".join(stderr_chunks)


def _wait_argv(run_id: str, data_dir: Path) -> List[str]:
    shim = Path(__file__).resolve().parents[2] / "server" / "codex_mcp_server.py"
    binary = installers._stable_executable("codex-bridge", Path(sys.executable).parent, os.environ, sys.platform)
    if binary is not None:
        launcher = [str(binary)]
    elif shim.is_file():
        launcher = [sys.executable, str(shim)]
    elif not platform_utils.is_ephemeral_env(sys.executable):
        launcher = [sys.executable, "-m", "codex_bridge"]
    else:
        command, args = installers.resolve_launcher("uvx")
        launcher = [command, *args[:-1], "codex-bridge"]
    return [*launcher, "wait", run_id, "--data-dir", str(data_dir)]


def _quote_powershell(argv: Sequence[str]) -> str:
    return "& " + " ".join("'" + arg.replace("'", "''") + "'" for arg in argv)


def _dispatch_run(
    *,
    tool_name: str,
    label: str,
    cwd: str,
    model: str,
    effort: str,
    run_id: Optional[str],
    background: bool,
    progress: ProgressCallback,
    execute: Callable[[Dict[str, Any], ProgressCallback], Tuple[Dict[str, Any], Dict[str, Any]]],
    session_id: Optional[str] = None,
    parent_session_id: Optional[str] = None,
) -> Dict[str, Any]:
    if run_id is not None and (not isinstance(run_id, str) or not SESSION_ID_RE.fullmatch(run_id)):
        raise ValueError("`run_id` must be a valid non-flag identifier.")
    supplied_id = run_id is not None
    run_id = run_id or f"{tool_name}_{os.getpid()}_{time.time_ns()}"
    started_at = _utc_now_iso()
    started_mono = time.monotonic()
    started_epoch = time.time()
    entry = {
        "run_id": run_id, "tool": tool_name, "label": redact_text(label, max_len=64, single_line=True),
        "cwd": cwd, "model": model, "reasoning_effort": effort, "state": "running",
        "session_id": session_id, "started_at": started_at, "last_event_at": started_at,
        "elapsed_seconds": 0.0, "event_count": 0, "commands_count": 0, "files_touched_count": 0,
        "last_activity": "starting", "server_pid": os.getpid(),
        "heartbeat_epoch": round(started_epoch, 3), "_started_epoch": started_epoch,
    }
    if parent_session_id:
        entry["parent_session_id"] = parent_session_id

    def run() -> Dict[str, Any]:
        try:
            result, audit = execute(entry, None if background else progress)
            log_path = write_audit_log(tool_name, {**audit, "run_id": run_id, "state": result["state"]})
        except Exception as exc:
            result = {
                "ok": False, "state": "failed", "exit_code": 1,
                "elapsed_seconds": round(time.monotonic() - started_mono, 2),
                "error": redact_text(str(exc)),
            }
            audit = {**_clean_recent(entry), **result, "timestamp": _utc_now_iso()}
            try:
                log_path = write_audit_log(tool_name, audit)
            except Exception:
                log_path = None
        result["run_id"] = run_id
        entry.update(
            state=result["state"], ok=result["ok"], exit_code=result["exit_code"],
            elapsed_seconds=result["elapsed_seconds"], finished_at=_utc_now_iso(),
        )
        if log_path:
            entry.update(audit_log=Path(log_path).name, audit_log_path=log_path)
            result["audit_log_path"] = log_path
        hb_path = update_heartbeat(run_id, entry, finished=True)
        if hb_path:
            result["heartbeat_path"] = hb_path
        return result

    if not background:
        if supplied_id:
            update_heartbeat(run_id, entry, starting=True)
        return run()

    data_dir = get_heartbeat_path().parent.parent
    wait_argv = _wait_argv(run_id, data_dir)
    wait_command = _quote_powershell(wait_argv) if os.name == "nt" else shlex.join(wait_argv)
    heartbeat_path = update_heartbeat(run_id, entry, starting=True, require_success=True)

    def worker() -> None:
        try:
            run()
        finally:
            with _ACTIVE_JOB_LOCK:
                _ACTIVE_JOB_THREADS.discard(threading.current_thread())

    thread = threading.Thread(target=worker, name=run_id, daemon=True)
    with _ACTIVE_JOB_LOCK:
        _ACTIVE_JOB_THREADS.add(thread)
        try:
            thread.start()
        except RuntimeError:
            _ACTIVE_JOB_THREADS.discard(thread)
            update_heartbeat(run_id, {**entry, "state": "failed", "ok": False, "exit_code": 1,
                                      "finished_at": _utc_now_iso()}, finished=True)
            raise
    return {
        "ok": True, "background": True, "state": "running", "run_id": run_id, "cwd": cwd,
        "model": model, "reasoning_effort": effort, "heartbeat_path": heartbeat_path,
        "data_dir": str(data_dir), "wait_argv": wait_argv, "wait_command": wait_command,
    }


def _run_job_process(
    entry: Dict[str, Any],
    progress: ProgressCallback,
    tracker: StreamEventTracker,
    *,
    cmd: List[str],
    env: Dict[str, str],
    stdin_data: Optional[str],
    timeout_seconds: int,
    on_stdout_line: Callable[[str], bool],
) -> Tuple[Dict[str, Any], str]:
    started_mono = time.monotonic()

    def update_entry() -> None:
        entry.update(
            session_id=tracker.session_id or entry["session_id"], last_event_at=tracker.last_event_at,
            event_count=tracker.event_count, commands_count=tracker.commands_count,
            files_touched_count=len(tracker.files_touched), last_activity=tracker.last_activity,
        )

    def emit(pid: int, notify: bool) -> None:
        update_entry()
        entry.update(codex_pid=pid, heartbeat_epoch=round(time.time(), 3),
                     elapsed_seconds=round(time.monotonic() - started_mono, 2))
        update_heartbeat(entry["run_id"], entry)
        if notify and progress is not None:
            progress(f"{tracker.last_activity} ({entry['elapsed_seconds']}s)")

    exit_code, timed_out, cancelled, elapsed_sec, stderr_text = _run_subprocess_with_heartbeat(
        cmd=cmd, cwd=entry["cwd"], env=env, stdin_data=stdin_data, timeout_seconds=timeout_seconds,
        on_stdout_line=on_stdout_line, emit_heartbeat=emit,
    )
    update_entry()
    ok = exit_code == 0
    state = "cancelled" if cancelled else ("timed_out" if timed_out else ("completed" if ok else "failed"))
    return {"ok": ok, "state": state, "timed_out": timed_out, "exit_code": exit_code,
            "elapsed_seconds": elapsed_sec}, stderr_text


def run_codex_exec(
    *,
    tool_name: str,
    cwd: str,
    prompt: str,
    sandbox: str,
    approve_for_me: bool,
    schema_path: Optional[Path],
    model: Optional[str],
    reasoning_effort: Optional[str],
    profile: Optional[str],
    worktree: bool,
    timeout_seconds: int,
    exec_mode: str = "new",
    target_session_id: Optional[str] = None,
    label: str = "",
    prompt_brief: str = "",
    background: bool = False,
    run_id: Optional[str] = None,
    progress: ProgressCallback = None,
) -> Dict[str, Any]:
    cmd_prefix, env, codex_bin = find_codex_command()
    config_args = _config_args()
    effective_label = label or tool_name
    effective_model = model or "(codex default)"
    effective_effort = reasoning_effort or "(codex default)"
    parent_session_id = target_session_id if exec_mode == "fork" else None

    def execute(entry: Dict[str, Any], notify: ProgressCallback) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        with tempfile.TemporaryDirectory(prefix="codex_bridge_") as tmpdir:
            out_file = Path(tmpdir) / "last_message.txt"
            cmd = build_codex_exec_cmd(
                cmd_prefix=cmd_prefix,
                exec_mode=exec_mode,
                cwd=cwd,
                sandbox=sandbox,
                approve_for_me=approve_for_me,
                schema_path=schema_path,
                model=model,
                reasoning_effort=reasoning_effort,
                profile=profile,
                worktree=worktree,
                out_file=out_file,
                target_session_id=target_session_id,
                config_args=config_args,
            )

            tracker = StreamEventTracker()
            outcome, stderr_text = _run_job_process(
                entry, notify, tracker, cmd=cmd, env=env, stdin_data=prompt, timeout_seconds=timeout_seconds,
                on_stdout_line=tracker.feed_line,
            )
            try:
                raw_report = out_file.read_text(encoding="utf-8-sig", errors="replace").strip()
            except OSError:
                raw_report = (tracker.last_agent_message or "").strip()

        parsed = tracker.to_summary()
        structured_report: Optional[Any] = None
        if raw_report and schema_path is not None:
            try:
                structured_report = json.loads(raw_report)
            except json.JSONDecodeError:
                structured_report = None

        stderr_tail = "\n".join(redact_text(stderr_text).splitlines()[-40:]).strip()
        final_session_id = entry["session_id"]
        final_report: Any = structured_report if structured_report is not None else raw_report

        result: Dict[str, Any] = {
            **outcome,
            "codex_bin": codex_bin,
            "model": effective_model,
            "reasoning_effort": effective_effort,
            "sandbox": sandbox,
            "cwd": cwd,
            "session_id": final_session_id,
            "usage": parsed["usage"],
            "report": final_report,
            "event_errors": parsed["event_errors"],
            "stderr_tail": stderr_tail,
        }
        if parent_session_id:
            result["parent_session_id"] = parent_session_id

        audit_record: Dict[str, Any] = {
            "timestamp": _utc_now_iso(),
            "tool": tool_name,
            "label": effective_label,
            "exec_mode": exec_mode,
            "cwd": cwd,
            "model": effective_model,
            "reasoning_effort": effective_effort,
            "sandbox": sandbox,
            "worktree": worktree,
            **outcome,
            "session_id": final_session_id,
            "usage": parsed["usage"],
            "prompt_chars": len(prompt),
            "prompt_preview": redact_text(prompt_brief or prompt, max_len=240, single_line=True),
            "event_count": parsed["event_count"],
            "commands_count": parsed["commands_count"],
            "report": final_report,
            "event_errors": parsed["event_errors"],
            "stderr_tail": stderr_tail,
        }
        if parent_session_id:
            audit_record["parent_session_id"] = parent_session_id

        return result, audit_record

    return _dispatch_run(
        tool_name=tool_name, label=effective_label, cwd=cwd, model=effective_model, effort=effective_effort,
        run_id=run_id, background=background, progress=progress, execute=execute,
        session_id=target_session_id if exec_mode == "resume" else None, parent_session_id=parent_session_id,
    )


def handle_review_plan(args: Dict[str, Any], *, progress: ProgressCallback = None) -> Dict[str, Any]:
    cwd = validate_cwd(args.get("cwd"))
    doc_paths = args.get("doc_paths") or []
    if not isinstance(doc_paths, list) or not doc_paths or not all(isinstance(p, str) and p.strip() for p in doc_paths):
        raise ValueError("`doc_paths` must be a non-empty list of file paths.")

    focus = _text_arg(args.get("focus"), "focus")
    extra_instructions = _text_arg(args.get("extra_instructions"), "extra_instructions")
    _, schema_path = resolve_schema_path(args.get("schema"), default_name="plan_review", allowed_names=("plan_review", "none"))
    model = resolve_model(args.get("model"), role="review")
    effort = resolve_effort(args.get("reasoning_effort"), role="review")
    profile = _text_arg(args.get("profile"), "profile") or None
    timeout_seconds = resolve_timeout(args.get("timeout_seconds"), default_sec=900)

    language = _language()
    if language == "zh":
        instructions = (
            "只读审查下列方案文档。核查相关代码、调用方、协议和依赖。仅报告符合项目定位、"
            "可触发且附有可核验一手证据的 P0/P1 缺陷。没有此类问题时，批准方案并列出已核验的要点。"
        )
    else:
        instructions = (
            "Review the following plan documents in read-only mode. Verify relevant code, callers, "
            "contracts, and dependencies. Report only demonstrable P0/P1 defects in scope, each with "
            "verifiable primary evidence. If there are none, approve and list what you verified."
        )
    prompt_parts = [instructions, "\n".join(f"- `{p}`" for p in doc_paths)]
    if focus:
        prompt_parts.append(f"{'审查重点' if language == 'zh' else 'Review focus'}: {focus}")
    if extra_instructions:
        prompt_parts.append(extra_instructions)
    prompt_parts.append(_output_instruction(language, schema_path))

    brief_docs = ", ".join(Path(p).name for p in doc_paths[:3]) + (f" (+{len(doc_paths) - 3})" if len(doc_paths) > 3 else "")
    return run_codex_exec(
        background=resolve_bool(args.get("background"), False, "background"),
        run_id=args.get("run_id"),
        progress=progress,
        tool_name="codex_review_plan",
        cwd=cwd,
        prompt="\n\n".join(prompt_parts),
        sandbox="read-only",
        approve_for_me=False,
        schema_path=schema_path,
        model=model,
        reasoning_effort=effort,
        profile=profile,
        worktree=False,
        timeout_seconds=timeout_seconds,
        exec_mode="new",
        label=f"plan-review:{brief_docs}",
        prompt_brief=f"Review {brief_docs}" + (f" | {focus}" if focus else ""),
    )


def handle_run_task(args: Dict[str, Any], *, progress: ProgressCallback = None) -> Dict[str, Any]:
    cwd = validate_cwd(args.get("cwd"))
    task = _text_arg(args.get("task"), "task")
    if not task:
        raise ValueError("`task` must be a non-empty instruction string.")

    milestone = _text_arg(args.get("milestone"), "milestone") or "implementation"
    allowed_paths = args.get("allowed_paths")
    allowed_paths = [] if allowed_paths is None else allowed_paths
    if not isinstance(allowed_paths, list) or not all(isinstance(p, str) for p in allowed_paths):
        raise ValueError("`allowed_paths` must be a list of relative paths.")
    verification_commands = args.get("verification_commands")
    verification_commands = [] if verification_commands is None else verification_commands
    if not isinstance(verification_commands, list) or not all(isinstance(c, str) for c in verification_commands):
        raise ValueError("`verification_commands` must be a list of command strings.")

    read_only = resolve_bool(args.get("read_only"), False, "read_only")
    worktree = resolve_bool(args.get("worktree"), False, "worktree")
    forbid_git_write = resolve_bool(args.get("forbid_git_write"), True, "forbid_git_write")
    _, schema_path = resolve_schema_path(args.get("schema"), default_name="impl_report", allowed_names=("impl_report", "none"))
    model = resolve_model(args.get("model"), role="impl")
    effort = resolve_effort(args.get("reasoning_effort"), role="impl")
    profile = _text_arg(args.get("profile"), "profile") or None
    timeout_seconds = resolve_timeout(args.get("timeout_seconds"), default_sec=1200)

    language = _language()
    if language == "zh":
        prompt_parts = [f"执行工程里程碑：{milestone}。", task]
        path_label = "仅允许创建或修改以下路径"
        verification_label = "完成前执行以下命令"
        reporting = "执行要求的验证，不得弱化断言。如实列出变更文件、实际运行的验证命令及退出码。"
    else:
        prompt_parts = [f"Implement the engineering milestone: {milestone}.", task]
        path_label = "Create or modify only these paths"
        verification_label = "Run these commands before reporting completion"
        reporting = (
            "Run the required checks without weakening assertions. Report changed files, "
            "the verification commands actually run, and their exit codes."
        )
    if allowed_paths:
        prompt_parts.append(f"{path_label}: " + ", ".join(f"`{p}`" for p in allowed_paths))
    if forbid_git_write:
        prompt_parts.append(_git_write_instruction(language))
    if verification_commands:
        prompt_parts.append(f"{verification_label}:\n" + "\n".join(f"- `{c}`" for c in verification_commands))
    prompt_parts.extend([reporting, _output_instruction(language, schema_path)])

    return run_codex_exec(
        background=resolve_bool(args.get("background"), False, "background"),
        run_id=args.get("run_id"),
        progress=progress,
        tool_name="codex_run_task",
        cwd=cwd,
        prompt="\n\n".join(prompt_parts),
        sandbox="read-only" if read_only else "workspace-write",
        approve_for_me=not read_only,
        schema_path=schema_path,
        model=model,
        reasoning_effort=effort,
        profile=profile,
        worktree=worktree,
        timeout_seconds=timeout_seconds,
        exec_mode="new",
        label=milestone,
        prompt_brief=task.splitlines()[0] if task.splitlines() else milestone,
    )


def handle_resume_task(args: Dict[str, Any], *, progress: ProgressCallback = None) -> Dict[str, Any]:
    cwd = validate_cwd(args.get("cwd"))
    session_id = validate_session_id(args.get("session_id"))
    prompt = _text_arg(args.get("prompt"), "prompt")
    if not prompt:
        raise ValueError("`prompt` must be a non-empty follow-up instruction.")

    schema_name, schema_path = resolve_schema_path(
        args.get("schema"), default_name="impl_report", allowed_names=("impl_report", "plan_review", "none")
    )
    role = "review" if schema_name == "plan_review" else "impl"
    # Match declared sandbox to actual CLI enforcement (`impl_report` -> workspace-write via --approve-for-me,
    # `plan_review` -> read-only, `none` -> inherit saved session policy honestly).
    if schema_name == "plan_review":
        sandbox, approve_for_me = "read-only", False
    elif schema_name == "impl_report":
        sandbox, approve_for_me = "workspace-write", True
    else:
        sandbox, approve_for_me = "inherited", False

    return run_codex_exec(
        background=resolve_bool(args.get("background"), False, "background"),
        run_id=args.get("run_id"),
        progress=progress,
        tool_name="codex_resume_task",
        cwd=cwd,
        prompt=f"{prompt}\n\n{_output_instruction(_language(), schema_path)}",
        sandbox=sandbox,
        approve_for_me=approve_for_me,
        schema_path=schema_path,
        model=resolve_model(args.get("model"), role=role),
        reasoning_effort=resolve_effort(args.get("reasoning_effort"), role=role),
        profile=None,
        worktree=False,
        timeout_seconds=resolve_timeout(args.get("timeout_seconds"), default_sec=900),
        exec_mode="resume",
        target_session_id=session_id,
        label=f"resume:{session_id[:8]}",
        prompt_brief=prompt.splitlines()[0] if prompt.splitlines() else prompt,
    )


def handle_fork_task(args: Dict[str, Any], *, progress: ProgressCallback = None) -> Dict[str, Any]:
    cwd = validate_cwd(args.get("cwd"))
    session_id = validate_session_id(args.get("session_id"))
    prompt = _text_arg(args.get("prompt"), "prompt")
    if not prompt:
        raise ValueError("`prompt` must be a non-empty prompt for the forked session.")

    purpose = _text_arg(args.get("purpose"), "purpose") or f"fork:{session_id[:8]}"
    read_only = resolve_bool(args.get("read_only"), True, "read_only")
    forbid_git_write = resolve_bool(args.get("forbid_git_write"), True, "forbid_git_write")
    worktree = resolve_bool(args.get("worktree"), False, "worktree")
    _, schema_path = resolve_schema_path(
        args.get("schema"), default_name="none", allowed_names=("none", "impl_report", "plan_review")
    )
    role = "review" if read_only else "impl"
    language = _language()
    if language == "zh":
        intro = f"在会话 `{session_id}` 的独立分支中执行任务（用途：{purpose}）。复用已有仓库上下文。"
        read_only_constraint = "仅执行只读操作。禁止更改工作区文件。"
    else:
        intro = f"Work in an independent fork of session `{session_id}` ({purpose}). Reuse the existing repository context."
        read_only_constraint = "Use read-only operations. Do not change any workspace files."
    prompt_parts = [intro, prompt]
    if read_only:
        prompt_parts.append(read_only_constraint)
    if forbid_git_write:
        prompt_parts.append(_git_write_instruction(language))
    prompt_parts.append(_output_instruction(language, schema_path))

    return run_codex_exec(
        background=resolve_bool(args.get("background"), False, "background"),
        run_id=args.get("run_id"),
        progress=progress,
        tool_name="codex_fork_task",
        cwd=cwd,
        prompt="\n\n".join(prompt_parts),
        sandbox="read-only" if read_only else "workspace-write",
        approve_for_me=not read_only,
        schema_path=schema_path,
        model=resolve_model(args.get("model"), role=role),
        reasoning_effort=resolve_effort(args.get("reasoning_effort"), role=role),
        profile=None,
        worktree=worktree,
        timeout_seconds=resolve_timeout(args.get("timeout_seconds"), default_sec=900),
        exec_mode="fork",
        target_session_id=session_id,
        label=purpose,
        prompt_brief=prompt.splitlines()[0] if prompt.splitlines() else purpose,
    )


def handle_code_review(args: Dict[str, Any], *, progress: ProgressCallback = None) -> Dict[str, Any]:
    cwd = validate_cwd(args.get("cwd"))
    cmd_prefix, env, _ = find_codex_command()
    model = resolve_model(args.get("model"), role="review")
    effort = resolve_effort(args.get("reasoning_effort"), role="review")
    timeout_seconds = resolve_timeout(args.get("timeout_seconds"), default_sec=900)

    cmd: List[str] = [*cmd_prefix, "review", *_config_args()]
    if model:
        cmd.extend(["-c", f'review_model="{model}"'])
    if effort:
        cmd.extend(["-c", f'model_reasoning_effort="{effort}"'])

    base = _text_arg(args.get("base"), "base")
    commit = _text_arg(args.get("commit"), "commit")
    uncommitted = resolve_bool(args.get("uncommitted"), False, "uncommitted")
    prompt = _text_arg(args.get("prompt"), "prompt")

    language = _language()
    if not uncommitted and base:
        scope_label, scope_flag = f"base:{base}", ["--base", base]
        scope_hint = f"changes against base branch `{base}`, including uncommitted changes"
        scope_hint_zh = f"相对于基准分支 `{base}` 的变更，包括未提交的变更"
    elif not uncommitted and commit:
        scope_label, scope_flag = f"commit:{commit[:8]}", ["--commit", commit]
        scope_hint = f"changes introduced by commit `{commit}`"
        scope_hint_zh = f"提交 `{commit}` 引入的变更"
    else:
        scope_label, scope_flag = "uncommitted", ["--uncommitted"]
        scope_hint = "uncommitted changes (staged, unstaged, and untracked)"
        scope_hint_zh = "工作区未提交的变更（暂存、未暂存和未跟踪）"
    if len(scope_flag) == 2 and scope_flag[1].startswith("-"):
        raise ValueError("The review base or commit must not start with a hyphen.")

    # Native scope flags conflict with a positional review prompt.
    stdin_data: Optional[str] = None
    if prompt:
        cmd.append("-")
        scope = f"审查范围：{scope_hint_zh}。" if language == "zh" else f"Review scope: {scope_hint}."
        stdin_data = f"{scope}\n\n{prompt}\n\n{_output_instruction(language, None)}"
    else:
        cmd.extend(scope_flag)

    effective_model = model or "(codex default)"
    effective_effort = effort or "(codex default)"

    def execute(entry: Dict[str, Any], notify: ProgressCallback) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        stdout_chunks: List[str] = []
        tracker = StreamEventTracker()
        tracker.last_activity = f"reviewing ({scope_label})"

        def on_line(line: str) -> bool:
            stdout_chunks.append(line)
            return False

        outcome, stderr_text = _run_job_process(
            entry, notify, tracker, cmd=cmd, env=env, stdin_data=stdin_data, timeout_seconds=timeout_seconds,
            on_stdout_line=on_line,
        )
        result = {
            **outcome, "model": effective_model, "reasoning_effort": effective_effort, "cwd": cwd,
            "review_output": "".join(stdout_chunks).strip(),
            "stderr_tail": "\n".join(redact_text(stderr_text).splitlines()[-40:]).strip(),
        }
        return result, {**result, "timestamp": _utc_now_iso(), "scope": scope_label}

    return _dispatch_run(
        tool_name="codex_code_review", label=f"code-review:{scope_label}", cwd=cwd,
        model=effective_model, effort=effective_effort, execute=execute, run_id=args.get("run_id"),
        background=resolve_bool(args.get("background"), False, "background"), progress=progress,
    )


TOOLS_SPEC: List[Dict[str, Any]] = [
    {
        "name": "codex_review_plan",
        "description": (
            "Run a read-only, evidence-based architecture/spec review using the official local Codex CLI. "
            "Supports structured plan_review JSON "
            "(with free-form notes_markdown) or schema='none' for open Markdown discussion."
        ),
        "inputSchema": {
            "type": "object",
            "required": ["cwd", "doc_paths"],
            "properties": {
                "cwd": {"type": "string", "description": "Absolute path to the repository root."},
                "doc_paths": {"type": "array", "items": {"type": "string"}, "description": "Design/spec document paths (relative to cwd or absolute)."},
                "focus": {"type": "string", "description": "Specific verification dimensions to emphasize."},
                "extra_instructions": {"type": "string", "description": "Additional context (e.g., project positioning, git baseline notes, upstream modules to check)."},
                "schema": {"type": "string", "enum": ["plan_review", "none"], "description": "Output format: structured 'plan_review' JSON (default, includes notes_markdown) or 'none' for free Markdown."},
                "model": {"type": "string", "description": "Optional model override."},
                "reasoning_effort": {"type": "string", "enum": ["low", "medium", "high", "xhigh", ""], "description": "Optional reasoning effort override. Use an empty string to omit it."},
                "profile": {"type": "string", "description": "Optional Codex config profile."},
                "timeout_seconds": {"type": "integer", "description": "Execution timeout in seconds (30-1800, default: 900)."},
            },
        },
    },
    {
        "name": "codex_run_task",
        "description": (
            "Delegate a bounded implementation or test milestone to the official local Codex CLI in a "
            "workspace-write sandbox with --approve-for-me or in read-only mode. "
            "Returns a structured implementation report (or free Markdown with schema='none') and session_id for follow-up."
        ),
        "inputSchema": {
            "type": "object",
            "required": ["cwd", "task"],
            "properties": {
                "cwd": {"type": "string", "description": "Absolute path to the repository root."},
                "milestone": {"type": "string", "description": "Short milestone name/identifier."},
                "task": {"type": "string", "description": "Detailed task contract, references, and acceptance criteria."},
                "allowed_paths": {"type": "array", "items": {"type": "string"}, "description": "Relative paths Codex is allowed to create/modify."},
                "verification_commands": {"type": "array", "items": {"type": "string"}, "description": "Commands Codex must run before reporting completion."},
                "read_only": {"type": "boolean", "description": "Run in read-only sandbox instead of workspace-write (default: false)."},
                "worktree": {"type": "boolean", "description": "Run inside an isolated Git worktree (only use when baseline is committed; default: false)."},
                "forbid_git_write": {"type": "boolean", "description": "Instruct Codex not to run git add/commit/reset/checkout (default: true)."},
                "schema": {"type": "string", "enum": ["impl_report", "none"], "description": "Output format: structured 'impl_report' JSON (default, includes notes_markdown) or 'none' for free Markdown."},
                "model": {"type": "string", "description": "Optional model override."},
                "reasoning_effort": {"type": "string", "enum": ["low", "medium", "high", "xhigh", ""], "description": "Optional reasoning effort override. Use an empty string to omit it."},
                "profile": {"type": "string", "description": "Optional Codex config profile."},
                "timeout_seconds": {"type": "integer", "description": "Execution timeout in seconds (30-1800, default: 1200)."},
            },
        },
    },
    {
        "name": "codex_resume_task",
        "description": "Resume an existing Codex session by session_id for targeted defect fixes or follow-up questions.",
        "inputSchema": {
            "type": "object",
            "required": ["cwd", "session_id", "prompt"],
            "properties": {
                "cwd": {"type": "string", "description": "Absolute path to the repository root."},
                "session_id": {"type": "string", "description": "Session/thread UUID returned by a prior call."},
                "prompt": {"type": "string", "description": "Targeted defect report or follow-up prompt."},
                "schema": {"type": "string", "enum": ["impl_report", "plan_review", "none"], "description": "Output JSON schema to enforce (default: impl_report)."},
                "model": {"type": "string", "description": "Optional model override."},
                "reasoning_effort": {"type": "string", "enum": ["low", "medium", "high", "xhigh", ""], "description": "Optional reasoning effort override. Use an empty string to omit it."},
                "timeout_seconds": {"type": "integer", "description": "Execution timeout in seconds (30-1800, default: 900)."},
            },
        },
    },
    {
        "name": "codex_fork_task",
        "description": (
            "Fork an existing Codex session into a brand-new independent session using `codex exec fork`. "
            "Ideal for reusing already-loaded repo context to compare design options or diagnose tricky defects "
            "without polluting the parent session. Defaults to read_only=true and schema='none'."
        ),
        "inputSchema": {
            "type": "object",
            "required": ["cwd", "session_id", "prompt"],
            "properties": {
                "cwd": {"type": "string", "description": "Absolute path to the repository root."},
                "session_id": {"type": "string", "description": "Parent session/thread UUID to fork from."},
                "prompt": {"type": "string", "description": "Prompt for the forked branch."},
                "purpose": {"type": "string", "description": "Short label for heartbeat and audit logs"},
                "read_only": {"type": "boolean", "description": "Enforce read-only sandbox on the forked branch (default: true)."},
                "forbid_git_write": {"type": "boolean", "description": "Instruct Codex not to run git write commands (default: true)."},
                "worktree": {"type": "boolean", "description": "Run the forked session in a Git worktree (only when baseline is committed; default: false)."},
                "schema": {"type": "string", "enum": ["none", "impl_report", "plan_review"], "description": "Output format (default: 'none' for free Markdown expression)."},
                "model": {"type": "string", "description": "Optional model override (defaults to review model when read_only=true, else impl model)."},
                "reasoning_effort": {"type": "string", "enum": ["low", "medium", "high", "xhigh", ""], "description": "Optional reasoning effort override. Use an empty string to omit it."},
                "timeout_seconds": {"type": "integer", "description": "Execution timeout in seconds (30-1800, default: 900)."},
            },
        },
    },
    {
        "name": "codex_code_review",
        "description": "Run a non-interactive read-only code review using `codex review`.",
        "inputSchema": {
            "type": "object",
            "required": ["cwd"],
            "properties": {
                "cwd": {"type": "string", "description": "Absolute path to the repository root."},
                "uncommitted": {"type": "boolean", "description": "Review uncommitted changes against HEAD."},
                "base": {"type": "string", "description": "Review changes against the specified base branch."},
                "commit": {"type": "string", "description": "Review changes introduced by a specific commit SHA."},
                "prompt": {"type": "string", "description": "Optional custom review instructions (e.g., SPEC path & project positioning guardrail)."},
                "model": {"type": "string", "description": "Optional model override."},
                "reasoning_effort": {"type": "string", "enum": ["low", "medium", "high", "xhigh", ""], "description": "Optional reasoning effort override. Use an empty string to omit it."},
                "timeout_seconds": {"type": "integer", "description": "Execution timeout in seconds (30-1800, default: 900)."},
            },
        },
    },
]

for tool in TOOLS_SPEC:
    tool["inputSchema"]["properties"].update({
        "background": {
            "type": "boolean",
            "description": "Start asynchronously and return run_id and wait command immediately (default: false).",
        },
        "run_id": {
            "type": "string",
            "description": "Optional caller-supplied non-flag run identifier for deterministic wait correlation.",
        },
    })


TOOL_HANDLERS = {
    "codex_review_plan": handle_review_plan,
    "codex_run_task": handle_run_task,
    "codex_resume_task": handle_resume_task,
    "codex_fork_task": handle_fork_task,
    "codex_code_review": handle_code_review,
}


_HTTP_HEADER_RE = re.compile(rb"^[A-Za-z][A-Za-z0-9-]*:\s*")


def read_mcp_message() -> Tuple[Optional[Dict[str, Any]], str]:
    """Read one JSON-RPC object from stdin, supporting both JSONL and Content-Length framing."""
    stdin = sys.stdin.buffer
    while True:
        line = stdin.readline()
        if not line:
            return None, "jsonl"
        stripped = line.removeprefix(b"\xef\xbb\xbf").strip()
        if not stripped:
            continue
        if _HTTP_HEADER_RE.match(stripped):
            headers: Dict[str, str] = {}
            cur = line.removeprefix(b"\xef\xbb\xbf")
            while cur and cur.strip():
                decoded = cur.decode("ascii", errors="replace")
                if ":" in decoded:
                    k, v = decoded.split(":", 1)
                    headers[k.strip().lower()] = v.strip()
                cur = stdin.readline()
            length = int(headers.get("content-length", "0"))
            if length <= 0:
                raise ValueError("Missing or non-positive Content-Length header.")
            body = stdin.read(length)
            if len(body) != length:
                raise ValueError("Incomplete Content-Length body.")
            parsed = json.loads(body.decode("utf-8-sig"))
            if not isinstance(parsed, dict):
                raise ValueError("JSON-RPC message must be a JSON object.")
            return parsed, "content-length"

        parsed = json.loads(stripped.decode("utf-8"))
        if not isinstance(parsed, dict):
            raise ValueError("JSON-RPC message must be a JSON object.")
        return parsed, "jsonl"


def write_mcp_message(payload: Dict[str, Any], framing: str) -> None:
    encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    with _STDOUT_LOCK:
        stdout = sys.stdout.buffer
        if framing == "content-length":
            stdout.write(f"Content-Length: {len(encoded)}\r\n\r\n".encode("ascii") + encoded)
        else:
            stdout.write(encoded + b"\n")
        stdout.flush()


def handle_rpc_request(msg: Dict[str, Any], *, framing: str = "jsonl") -> Optional[Dict[str, Any]]:
    if "id" not in msg:
        return None
    msg_id = msg["id"]
    method = msg.get("method")
    params = msg.get("params") or {}

    if method == "initialize":
        req_ver = params.get("protocolVersion") if isinstance(params, dict) else None
        proto_ver = req_ver if isinstance(req_ver, str) and req_ver.strip() else DEFAULT_PROTOCOL_VERSION
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {
                "protocolVersion": proto_ver,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            },
        }
    if method == "ping":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": TOOLS_SPEC}}
    if method == "tools/call":
        name = params.get("name") if isinstance(params, dict) else None
        arguments = params.get("arguments") if isinstance(params, dict) and isinstance(params.get("arguments"), dict) else {}
        handler = TOOL_HANDLERS.get(name) if isinstance(name, str) else None
        if handler is None:
            return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": -32601, "message": f"Unknown tool: {name}"}}
        meta = params.get("_meta")
        token = meta.get("progressToken") if isinstance(meta, dict) else None
        valid_token = type(token) is int or (isinstance(token, str) and bool(token))
        progress_count = 0
        progress_disabled = False

        def notify(message: str) -> None:
            nonlocal progress_count, progress_disabled
            if progress_disabled:
                return
            progress_count += 1
            try:
                write_mcp_message({
                    "jsonrpc": "2.0", "method": "notifications/progress",
                    "params": {"progressToken": token, "progress": progress_count,
                               "message": redact_text(message, max_len=200, single_line=True)},
                }, framing)
            except OSError:
                progress_disabled = True

        try:
            outcome = handler(arguments, progress=notify if valid_token else None)
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(outcome, ensure_ascii=False, indent=2)}],
                    "isError": not bool(outcome.get("ok", True)),
                },
            }
        except Exception as exc:
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps({"ok": False, "error": redact_text(str(exc))}, ensure_ascii=False, indent=2)}],
                    "isError": True,
                },
            }
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": -32601, "message": f"Method not found: {method}"}}


class _ShutdownRead(BaseException):
    """Interrupt the blocking stdio read after a shutdown signal."""


def _join_active_jobs() -> None:
    deadline = None
    while True:
        if _SHUTDOWN_EVENT.is_set() and deadline is None:
            deadline = time.monotonic() + 6.0
        with _ACTIVE_JOB_LOCK:
            threads = tuple(_ACTIVE_JOB_THREADS)
        if not threads or (deadline is not None and time.monotonic() >= deadline):
            return
        threads[0].join(timeout=0.05)


def main() -> int:
    reading = False
    _SHUTDOWN_EVENT.clear()

    def shutdown(_signum: int, _frame: Any) -> None:
        _SHUTDOWN_EVENT.set()
        if reading:
            raise _ShutdownRead

    previous_handlers = {}
    if threading.current_thread() is threading.main_thread():
        signals = (signal.SIGINT,) if os.name == "nt" else (signal.SIGINT, signal.SIGTERM)
        for sig in signals:
            previous_handlers[sig] = signal.signal(sig, shutdown)
    try:
        if len(sys.argv) == 3 and sys.argv[1] == "--call-json":
            msg = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8-sig"))
            resp = handle_rpc_request(msg)
            if resp is not None:
                write_mcp_message(resp, "jsonl")
            return 0

        while not _SHUTDOWN_EVENT.is_set():
            try:
                reading = True
                if _SHUTDOWN_EVENT.is_set():
                    break
                msg, framing = read_mcp_message()
            except Exception as exc:
                sys.stderr.write(f"[codex-bridge] Failed to read RPC message: {redact_text(str(exc))}\n")
                sys.stderr.flush()
                continue
            finally:
                reading = False
            if msg is None:
                break
            resp = handle_rpc_request(msg, framing=framing)
            if resp is not None:
                try:
                    write_mcp_message(resp, framing)
                except OSError:
                    break
    except _ShutdownRead:
        pass
    finally:
        _join_active_jobs()
        for sig, previous in previous_handlers.items():
            signal.signal(sig, previous)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
