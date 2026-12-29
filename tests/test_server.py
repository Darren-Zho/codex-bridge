import io
import json
import os
import shlex
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from codex_bridge import __version__, server


REPO_ROOT = Path(__file__).resolve().parents[1]
TOOL_NAMES = {
    "codex_review_plan",
    "codex_run_task",
    "codex_resume_task",
    "codex_fork_task",
    "codex_code_review",
}
USAGE = {
    "input_tokens": 100,
    "output_tokens": 20,
    "cached_input_tokens": 50,
    "reasoning_output_tokens": 10,
    "total_tokens": 120,
    "token_count": "120",
}
STDERR = 'Authorization: Bearer short\n{"api_key": "sample-credential"}\n'


@pytest.fixture(autouse=True)
def clean_config(monkeypatch):
    for suffix in (
        "REVIEW_MODEL", "IMPL_MODEL", "REVIEW_REASONING_EFFORT", "IMPL_REASONING_EFFORT",
        "DEFAULT_REASONING_EFFORT", "LANGUAGE", "DISABLE_NOTIFY", "EXTRA_CONFIG",
    ):
        monkeypatch.delenv(f"CODEX_{suffix}", raising=False)


def _request(method, request_id=1, **params):
    message = {"jsonrpc": "2.0", "method": method, "params": params}
    if request_id is not None:
        message["id"] = request_id
    return message


def _tool_call(name, arguments):
    response = server.handle_rpc_request(_request("tools/call", name=name, arguments=arguments))
    outcome = response["result"]
    report = json.loads(outcome["content"][0]["text"])
    assert not outcome["isError"], report
    assert report["ok"]
    return report


@pytest.mark.parametrize("framing", ["jsonl", "content-length"])
def test_stdio_framing(framing, monkeypatch):
    request = _request("ping", "检查")
    notification = _request("notifications/initialized", request_id=None)
    wire = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", SimpleNamespace(buffer=wire))
    # The stream can start with a BOM, and a framed body can have its own BOM.
    wire.write(b"\xef\xbb\xbf")
    server.write_mcp_message(notification, framing)
    if framing == "content-length":
        body = b"\xef\xbb\xbf" + json.dumps(request, ensure_ascii=False).encode("utf-8")
        wire.write(f"Content-Type: application/json\r\ncontent-length: {len(body)}\r\n\r\n".encode() + body)
    else:
        server.write_mcp_message(request, framing)

    wire.seek(0)
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(buffer=wire))
    message, received = server.read_mcp_message()
    assert (message, received) == (notification, framing)
    assert server.handle_rpc_request(message) is None
    assert server.read_mcp_message() == (request, framing)
    assert server.read_mcp_message()[0] is None

    reply = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", SimpleNamespace(buffer=reply))
    server.write_mcp_message(server.handle_rpc_request(request), framing)
    reply.seek(0)
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(buffer=reply))
    assert server.read_mcp_message() == ({"jsonrpc": "2.0", "id": "检查", "result": {}}, framing)


@pytest.mark.parametrize(
    ("mode", "sandbox", "worktree", "prefix", "disable_notify", "extra"),
    [
        ("new", "read-only", False, ["codex"], None, ""),
        ("new", "workspace-write", True, ["codex"], "0", "hooks.enabled=false; _feature.x-y=1\r\nkey="),
        ("resume", "read-only", False, ["node.exe", "codex.js"], "1", "hooks.enabled=false"),
        ("resume", "workspace-write", False, ["codex"], None, ""),
        ("resume", "inherited", False, ["codex"], None, ""),
        ("fork", "read-only", True, ["node.exe", "codex.js"], "0", ""),
        ("fork", "workspace-write", False, ["codex"], None, ""),
    ],
)
def test_build_codex_exec_cmd(mode, sandbox, worktree, prefix, disable_notify, extra, tmp_path, monkeypatch):
    if disable_notify is not None:
        monkeypatch.setenv("CODEX_DISABLE_NOTIFY", disable_notify)
    monkeypatch.setenv("CODEX_EXTRA_CONFIG", extra)
    schema = server.SCHEMAS_DIR / "impl_report.schema.json"
    out_file = tmp_path / "out.txt"
    session = "session-1" if mode != "new" else None
    cmd = server.build_codex_exec_cmd(
        cmd_prefix=prefix, exec_mode=mode, cwd=str(tmp_path), sandbox=sandbox,
        approve_for_me=sandbox == "workspace-write", schema_path=schema, model="test-model",
        reasoning_effort="low", profile=None, worktree=worktree, out_file=out_file,
        target_session_id=session,
    )
    parent = prefix + ["exec"]
    if mode == "new":
        parent += ["-C", str(tmp_path)]
    if sandbox == "workspace-write":
        parent += ["--approve-for-me"]
    if sandbox == "read-only":
        parent += ["-s", "read-only"]
    if mode != "new":
        parent += [mode]
    config = ["-c", "notify=[]"] if disable_notify != "0" else []
    if extra:
        for entry in extra.replace(";", "\n").splitlines():
            config += ["-c", entry.strip()]
    expected = parent + config + [
        "-m", "test-model", "-c", 'model_reasoning_effort="low"', "--output-schema", str(schema),
    ]
    if worktree:
        expected += ["--worktree"]
    expected += ["--json"]
    if mode == "new":
        expected += ["--color", "never", "-o", str(out_file), "-"]
    else:
        expected += ["-o", str(out_file), "--", session, "-"]
    assert cmd == expected


@pytest.mark.parametrize("extra", ["-flag=1", "--bad=1", "..=y", "a..b=1", "ok=1;;also=2", "ok=1;"])
def test_build_rejects_invalid_config(extra, tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_EXTRA_CONFIG", extra)
    with pytest.raises(ValueError, match="CODEX_EXTRA_CONFIG"):
        server.build_codex_exec_cmd(
            cmd_prefix=["codex"], exec_mode="new", cwd=str(tmp_path), sandbox="read-only",
            approve_for_me=False, schema_path=None, model=None, reasoning_effort=None,
            profile=None, worktree=False, out_file=tmp_path / "out.txt",
        )


@pytest.mark.parametrize("session_id", ["-last", ".hidden", "abc\n", " abc", "a" * 129, 123])
def test_build_rejects_invalid_session_id(session_id, tmp_path):
    with pytest.raises(ValueError, match="session_id"):
        server.build_codex_exec_cmd(
            cmd_prefix=["codex"], exec_mode="resume", cwd=str(tmp_path), sandbox="inherited",
            approve_for_me=False, schema_path=None, model=None, reasoning_effort=None,
            profile=None, worktree=False, out_file=tmp_path / "out.txt", target_session_id=session_id,
        )


def test_config_defaults_and_overrides(monkeypatch):
    assert server.resolve_model(None, "review") is None
    assert server.resolve_effort(None, "impl") == "high"
    monkeypatch.setenv("CODEX_REVIEW_MODEL", "review-model")
    monkeypatch.setenv("CODEX_DEFAULT_REASONING_EFFORT", "medium")
    monkeypatch.setenv("CODEX_IMPL_REASONING_EFFORT", "")
    assert server.resolve_model(None, "review") == "review-model"
    assert server.resolve_model("override", "review") == "override"
    assert server.resolve_model(None, "impl") is None
    assert server.resolve_effort(None, "review") == "medium"
    assert server.resolve_effort(None, "impl") is None
    assert server.resolve_effort("", "review") is None
    assert all(server.resolve_effort(effort, "review") == effort for effort in ("max", "ultra", "persistent"))


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("keys sk-AbCd0123456789 AIza01234567890123456789 AKIA1234567890ABCDEF",
         "keys [REDACTED_KEY] [REDACTED_KEY] [REDACTED_KEY]"),
        ("ghp_01234567890123456789", "[REDACTED_KEY]"),
        ("Bearer abcdefgh Basic abcdefgh Token abcdefgh ApiKey abcdefgh",
         "Bearer [REDACTED] Basic [REDACTED] Token [REDACTED] ApiKey [REDACTED]"),
        ('x-goog-api-key=short Authorization: Basic xyz "password": "abc def"',
         'x-goog-api-key=[REDACTED] Authorization: [REDACTED] "password": "[REDACTED]"'),
        (r'{"token": "abc\"def\'ghi", "token_count": "120"}',
         '{"token": "[REDACTED]", "token_count": "120"}'),
    ],
)
def test_redact_text(text, expected):
    assert server.redact_text(text) == expected
    assert server.redact_text(expected) == expected


def test_redact_obj():
    keys = ("api_key", "X-Goog-Api-Key", "Authorization", "access_token", "secret",
            "secret_key", "password", "token", "auth_token", "MY_SERVICE_TOKEN")
    credentials = dict.fromkeys(keys, "opaque")
    payload = {"nested": [(credentials, "password=opaque")], "usage": USAGE}
    assert server.redact_obj(payload) == {
        "nested": [[dict.fromkeys(keys, "[REDACTED]"), "password=[REDACTED]"]],
        "usage": USAGE,
    }
    assert credentials["api_key"] == "opaque"


def _event(kind, **fields):
    return json.dumps({"type": kind, **fields}) + "\n"


def test_stream_event_tracker():
    tracker = server.StreamEventTracker()
    assert not tracker.feed_line("not JSON")
    assert not tracker.feed_line("{broken")
    assert tracker.feed_line(_event("thread.started", thread_id="session-1"))
    command = {"type": "command_execution", "id": "cmd-1", "command": ["run", "password=opaque"]}
    assert tracker.feed_line(_event("item.started", item=command))
    assert tracker.feed_line(_event("item.completed", item=command))
    assert tracker.last_activity == "cmd done: run password=[REDACTED]"
    assert tracker.feed_line(_event("item.completed", item={
        "type": "file_change", "changes": [{"path": "src/example.py"}, {"path": "src/example.py"}],
    }))
    assert tracker.feed_line(_event("item.completed", item={"type": "agent_message", "text": "报告"}))
    assert tracker.feed_line(_event("turn.completed", usage=USAGE))
    assert tracker.feed_line(_event("turn.failed", error={"message": "Failed", "token": "opaque"}))
    summary = tracker.to_summary()
    assert summary == {
        "session_id": "session-1", "usage": USAGE, "last_agent_message": "报告",
        "event_errors": ["{'message': 'Failed', 'token': '[REDACTED]'}"],
        "event_count": 7, "commands_count": 1, "files_touched": ["src/example.py"],
        "last_activity": "error: {'message': 'Failed', 'token': '[REDACTED]'}",
        "last_event_at": tracker.last_event_at,
    }


@pytest.fixture
def mock_codex(monkeypatch):
    prefix = ["node.exe", "codex.js"]
    child_env = {"PATH": "test-path"}
    tracker = []
    report = {"summary": "password=opaque", "access_token": "opaque", "changed_files": ["app.py"]}
    events = (
        _event("thread.started", thread_id="child-session")
        + _event("item.completed", item={"type": "agent_message", "text": json.dumps(report)})
        + _event("turn.completed", usage=USAGE)
    )

    def spawn(cmd, **kwargs):
        proc = Mock(pid=12345, returncode=0, stdin=Mock(), stderr=io.StringIO(STDERR))
        proc.stdout = io.StringIO("password=opaque\n" if cmd[2] == "review" else events)
        proc.wait.return_value = proc.poll.return_value = 0
        tracker.append((cmd, kwargs, proc))
        return proc

    monkeypatch.setattr(server, "find_codex_command", lambda: (prefix, child_env, "codex.cmd"))
    monkeypatch.setattr(server.subprocess, "Popen", spawn)
    return tracker


@pytest.mark.parametrize(
    ("tool", "args", "sandbox", "schema", "role"),
    [
        ("codex_review_plan", {"doc_paths": ["SPEC.md"]}, "read-only", "plan_review", "review"),
        ("codex_run_task", {"task": "修复问题", "allowed_paths": ["app.py"], "verification_commands": ["pytest"]},
         "workspace-write", "impl_report", "impl"),
        ("codex_resume_task", {"session_id": "parent-session", "prompt": "复核结论"},
         "workspace-write", "impl_report", "impl"),
        ("codex_fork_task", {"session_id": "parent-session", "prompt": "核查变更"}, "read-only", None, "review"),
        ("codex_code_review", {"prompt": "审查代码", "base": "main"}, None, None, "review"),
    ],
)
def test_tools_call_dynamic_telemetry(tool, args, sandbox, schema, role, tmp_path, monkeypatch, mock_codex):
    cwd = tmp_path / "workspace"
    cwd.mkdir()
    monkeypatch.setenv("CODEX_REVIEW_MODEL", "review-model")
    monkeypatch.setenv("CODEX_IMPL_MODEL", "impl-model")
    monkeypatch.setenv("CODEX_DEFAULT_REASONING_EFFORT", "medium")
    path_open = Path.open
    path_mkdir = Path.mkdir
    replace = os.replace

    def checked_open(path, mode="r", *args, **kwargs):
        if any(flag in mode for flag in "wax+"):
            assert path.is_relative_to(data_dir), path
        return path_open(path, mode, *args, **kwargs)

    def checked_mkdir(path, *args, **kwargs):
        assert path.is_relative_to(data_dir), path
        return path_mkdir(path, *args, **kwargs)

    def checked_replace(source, destination):
        assert source.is_relative_to(data_dir) and destination.is_relative_to(data_dir)
        replace(source, destination)

    monkeypatch.setattr(Path, "open", checked_open)
    monkeypatch.setattr(Path, "mkdir", checked_mkdir)
    monkeypatch.setattr(os, "replace", checked_replace)
    languages = [
        ("auto", "Respond in the same language as the input documents or prompt."),
        ("en", "Respond in English."),
        ("zh", "请用中文回答。"),
        ("EN", "Respond in the same language as the input documents or prompt."),
    ]
    for index, (language, instruction) in enumerate(languages):
        data_dir = tmp_path / f"data-{index}"
        monkeypatch.setenv("CODEX_BRIDGE_DATA_DIR", str(data_dir))
        monkeypatch.setenv("CODEX_LANGUAGE", language)
        result = _tool_call(tool, {"cwd": str(cwd), **args})
        cmd, popen_args, proc = mock_codex[-1]
        assert cmd[:2] == ["node.exe", "codex.js"]
        assert popen_args["cwd"] == str(cwd.resolve())
        assert popen_args["env"] == {"PATH": "test-path"}
        assert popen_args["stdin"] == subprocess.PIPE
        assert all(popen_args[key] == value for key, value in server.popen_platform_kwargs().items())
        prompt = proc.stdin.write.call_args.args[0]
        assert instruction in prompt
        assert result["model"] == f"{role}-model"
        assert result["reasoning_effort"] == "medium"
        assert 'model_reasoning_effort="medium"' in cmd

        if tool == "codex_code_review":
            assert cmd[2] == "review" and cmd[-1] == "-"
            assert 'review_model="review-model"' in cmd and "--base" not in cmd
            assert prompt.startswith("审查范围：" if language == "zh" else "Review scope:")
            assert "`main`" in prompt
            assert result["review_output"] == "password=opaque"
        else:
            assert cmd[2] == "exec"
            assert cmd[cmd.index("-m") + 1] == f"{role}-model"
            assert result["codex_bin"] == "codex.cmd"
            assert result["sandbox"] == sandbox
            assert result["session_id"] == "child-session"
            assert result["usage"] == USAGE
            if sandbox == "read-only":
                assert cmd[cmd.index("-s") + 1] == "read-only"
            else:
                assert "--approve-for-me" in cmd and "-s" not in cmd
            if schema:
                assert Path(cmd[cmd.index("--output-schema") + 1]) == server.SCHEMAS_DIR / f"{schema}.schema.json"
                assert isinstance(result["report"], dict)
            else:
                assert "--output-schema" not in cmd
                assert isinstance(result["report"], str)
        if tool in {"codex_resume_task", "codex_fork_task"}:
            assert cmd[-3:] == ["--", "parent-session", "-"]
        if tool == "codex_fork_task":
            assert result["parent_session_id"] == "parent-session"

        logs_dir = data_dir / "logs"
        assert server.get_logs_dir() == logs_dir
        heartbeat = Path(result["heartbeat_path"])
        audit = Path(result["audit_log_path"])
        assert heartbeat == server.get_heartbeat_path() == logs_dir / "heartbeat.json"
        assert audit.parent == logs_dir and audit.name.endswith(f"_{tool}_{os.getpid()}.json")
        assert "board_path" not in result and not (logs_dir / "boards").exists()
        assert set(logs_dir.iterdir()) == {heartbeat, heartbeat.with_suffix(".lock"), audit}
        heartbeat_record = json.loads(heartbeat.read_text(encoding="utf-8"))
        assert heartbeat_record["active"] == {}
        recent, = heartbeat_record["recent"]
        assert recent["tool"] == tool and recent["state"] == "completed"
        assert recent["audit_log"] == audit.name and recent["audit_log_path"] == str(audit)
        assert recent["ok"] and recent["exit_code"] == 0 and recent["finished_at"]
        assert recent["server_pid"] == os.getpid() and recent["codex_pid"] == proc.pid
        assert not any(key.startswith("_") for key in recent)
        assert "board_file" not in recent and "heartbeat_epoch" not in recent
        audit_record = json.loads(audit.read_text(encoding="utf-8"))
        if sandbox:
            assert audit_record["usage"] == USAGE
        if schema:
            assert audit_record["report"]["access_token"] == "[REDACTED]"
        assert result["stderr_tail"] == 'Authorization: [REDACTED]\n{"api_key": "[REDACTED]"}'
        for path in (audit, heartbeat):
            persisted = path.read_text(encoding="utf-8")
            assert "opaque" not in persisted and "sample-credential" not in persisted


@pytest.mark.parametrize(
    ("args", "flags"),
    [
        ({}, ["--uncommitted"]),
        ({"uncommitted": True, "base": "main"}, ["--uncommitted"]),
        ({"base": "main"}, ["--base", "main"]),
        ({"commit": "a1b2c3d4"}, ["--commit", "a1b2c3d4"]),
    ],
)
def test_code_review_native_scopes(args, flags, tmp_path, monkeypatch, mock_codex):
    monkeypatch.setenv("CODEX_BRIDGE_DATA_DIR", str(tmp_path / "data"))
    _tool_call("codex_code_review", {"cwd": str(tmp_path), **args})
    cmd, popen_args, _ = mock_codex[-1]
    assert cmd == ["node.exe", "codex.js", "review", "-c", "notify=[]", "-c",
                   'model_reasoning_effort="high"', *flags]
    assert popen_args["stdin"] == subprocess.DEVNULL


@pytest.mark.parametrize(("schema", "sandbox"), [("none", "inherited"), ("plan_review", "read-only")])
def test_resume_schema_policy(schema, sandbox, tmp_path, monkeypatch, mock_codex):
    monkeypatch.setenv("CODEX_BRIDGE_DATA_DIR", str(tmp_path / "data"))
    result = _tool_call("codex_resume_task", {
        "cwd": str(tmp_path), "session_id": "session-1", "prompt": "Continue", "schema": schema,
    })
    cmd, _, _ = mock_codex[-1]
    assert "--approve-for-me" not in cmd
    assert result["sandbox"] == sandbox
    if schema == "none":
        assert "-s" not in cmd and "--output-schema" not in cmd
    else:
        assert cmd[3:6] == ["-s", "read-only", "resume"]
        assert cmd[cmd.index("--output-schema") + 1] == str(server.SCHEMAS_DIR / "plan_review.schema.json")


def test_heartbeat_redaction_and_finish(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_BRIDGE_DATA_DIR", str(tmp_path))
    entry = {"run_id": "run", "state": "running", "authorization": "opaque",
             "_started_epoch": server.time.time(), "heartbeat_epoch": server.time.time()}
    path = Path(server.update_heartbeat("run", entry))
    state = json.loads(path.read_text(encoding="utf-8"))
    assert state["active"] == {"run": {**entry, "authorization": "[REDACTED]"}}
    state["recent"] = [{"run_id": "legacy", "state": "completed", "board_file": "workspace.md"}]
    path.write_text(json.dumps(state), encoding="utf-8")
    server.update_heartbeat("run", {**entry, "state": "completed"}, finished=True)
    server.update_heartbeat("run", {**entry, "state": "completed"}, finished=True)
    final = json.loads(path.read_text(encoding="utf-8"))
    assert final["active"] == {}
    assert final["recent"] == [
        {"run_id": "run", "state": "completed", "authorization": "[REDACTED]"},
        {"run_id": "legacy", "state": "completed"},
    ]
    assert set(path.parent.iterdir()) == {path, path.with_suffix(".lock")}


def test_timeout_dispatches_process_tree_cleanup(tmp_path, monkeypatch):
    proc = Mock(pid=12345, stdout=io.StringIO(), stderr=io.StringIO())
    proc.poll.return_value = None
    terminate = Mock()
    heartbeat = Mock()
    monkeypatch.setattr(server.subprocess, "Popen", Mock(return_value=proc))
    monkeypatch.setattr(server, "terminate_process_tree", terminate)
    code, timed_out, cancelled, _, stderr = server._run_subprocess_with_heartbeat(
        cmd=["codex"], cwd=str(tmp_path), env={}, stdin_data=None, timeout_seconds=0,
        on_stdout_line=Mock(), emit_heartbeat=heartbeat,
    )
    assert (code, timed_out, cancelled, stderr) == (124, True, False, "")
    heartbeat.assert_called_once_with(proc.pid, False)
    terminate.assert_called_once_with(proc)


@pytest.mark.parametrize(("framing", "token", "broken"), [
    ("jsonl", "progress", False), ("content-length", 0, False), ("jsonl", None, False),
    ("jsonl", False, False), ("jsonl", "", False), ("jsonl", "progress", True),
])
def test_mcp_progress(tmp_path, monkeypatch, mock_codex, framing, token, broken):
    monkeypatch.setenv("CODEX_BRIDGE_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(server, "_HEARTBEAT_MIN_INTERVAL_SEC", 0)
    wire = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", SimpleNamespace(buffer=wire))
    attempted = Mock()
    if broken:
        write = server.write_mcp_message

        def broken_progress(message, framing):
            if message.get("method") == "notifications/progress":
                attempted()
                raise BrokenPipeError
            write(message, framing)

        monkeypatch.setattr(server, "write_mcp_message", broken_progress)
    params = {"name": "codex_run_task", "arguments": {"cwd": str(tmp_path), "task": "Implement"}}
    if token is not None:
        params["_meta"] = {"progressToken": token}
    response = server.handle_rpc_request(_request("tools/call", **params), framing=framing)
    server.write_mcp_message(response, framing)
    wire.seek(0)
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(buffer=wire))
    messages = []
    while (message := server.read_mcp_message()[0]) is not None:
        messages.append(message)
    assert messages.pop() == response
    content = response["result"]
    assert not content["isError"]
    result = json.loads(content["content"][0]["text"])
    assert result["session_id"] == "child-session" and result["usage"] == USAGE
    assert Path(result["audit_log_path"]).is_file()
    assert server.read_heartbeat(Path(result["heartbeat_path"]))["recent"][0]["ok"]
    if broken or token is None or token is False or token == "":
        assert messages == []
    else:
        assert [msg["method"] for msg in messages] == ["notifications/progress"] * 3
        assert [msg["params"]["progressToken"] for msg in messages] == [token] * 3
        assert [msg["params"]["progress"] for msg in messages] == [1, 2, 3]
        assert messages[0]["params"]["message"].startswith("session started")
    if broken:
        attempted.assert_called_once()
        assert mock_codex[0][2].wait.called


def test_main_exits_cleanly_after_stdout_breaks(tmp_path, monkeypatch, mock_codex):
    monkeypatch.setenv("CODEX_BRIDGE_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(sys, "argv", ["codex-bridge"])
    request = _request("tools/call", name="codex_run_task", _meta={"progressToken": "progress"},
                       arguments={"cwd": str(tmp_path), "task": "Implement"})
    pending = _request("ping", request_id=2)
    stdin = io.BytesIO("".join(json.dumps(msg) + "\n" for msg in (request, pending)).encode("utf-8"))
    stdout = Mock()
    stdout.write.side_effect = BrokenPipeError
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(buffer=stdin))
    monkeypatch.setattr(sys, "stdout", SimpleNamespace(buffer=stdout))

    assert server.main() == 0

    progress, response = [json.loads(call.args[0]) for call in stdout.write.call_args_list]
    assert progress["method"] == "notifications/progress"
    assert response["id"] == request["id"] and not response["result"]["isError"]
    assert mock_codex[0][2].wait.called
    snapshot = server.read_heartbeat(server.get_heartbeat_path())
    assert not snapshot["active"]
    recent, = snapshot["recent"]
    assert (recent["state"], recent["ok"], recent["exit_code"]) == ("completed", True, 0)
    audit = json.loads(Path(recent["audit_log_path"]).read_text(encoding="utf-8"))
    assert audit["state"] == "completed" and audit["usage"] == USAGE


def test_idle_progress_refreshes_heartbeat(tmp_path, monkeypatch, mock_codex):
    monkeypatch.setenv("CODEX_BRIDGE_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(server, "_IDLE_HEARTBEAT_SEC", 0)
    notify = Mock()
    monkeypatch.setattr(server, "write_mcp_message", notify)
    spawn = server.subprocess.Popen

    def idle_spawn(*args, **kwargs):
        proc = spawn(*args, **kwargs)
        proc.stdout = io.StringIO("")

        def idle_tick(**_kwargs):
            if proc.wait.call_count == 1:
                time.sleep(0.01)
                raise subprocess.TimeoutExpired(args[0], 0.5)
            return 0

        proc.wait.side_effect = idle_tick
        return proc

    monkeypatch.setattr(server.subprocess, "Popen", idle_spawn)
    update = server.update_heartbeat
    snapshots = []

    def record(run_id, entry, **kwargs):
        snapshots.append(entry.copy())
        return update(run_id, entry, **kwargs)

    monkeypatch.setattr(server, "update_heartbeat", record)
    response = server.handle_rpc_request(_request("tools/call", name="codex_code_review",
        _meta={"progressToken": "idle"}, arguments={"cwd": str(tmp_path)}))
    assert not response["result"]["isError"]
    first, tick, terminal = snapshots
    assert first["heartbeat_epoch"] < tick["heartbeat_epoch"]
    assert first["last_event_at"] == tick["last_event_at"]
    assert terminal["state"] == "completed"
    assert notify.call_args.args[0]["params"]["progress"] == 1
    notify.assert_called_once()


def test_heartbeat_retries_reads_and_replace(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_BRIDGE_DATA_DIR", str(tmp_path))
    path = Path(server.update_heartbeat("first", {"state": "running"}))
    read_text, replace = Path.read_text, os.replace
    failures = ["invalid JSON", PermissionError("reader sharing violation")]

    def transient_read(path, *args, **kwargs):
        if path == server.get_heartbeat_path() and failures:
            failure = failures.pop(0)
            if isinstance(failure, OSError):
                raise failure
            return failure
        return read_text(path, *args, **kwargs)

    def transient_replace(src, dst):
        if attempt.call_count == 1:
            raise PermissionError("reader sharing violation")
        return replace(src, dst)

    attempt = Mock(side_effect=transient_replace)
    monkeypatch.setattr(Path, "read_text", transient_read)
    monkeypatch.setattr(os, "replace", attempt)
    assert server.update_heartbeat("second", {"state": "running"}, require_success=True) == str(path)
    assert attempt.call_count == 2 and failures == []
    assert set(server.read_heartbeat(path)["active"]) == {"first", "second"}


def test_concurrent_heartbeat_processes(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_BRIDGE_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("PYTHONPATH", str(REPO_ROOT / "src"))
    script = """
import sys, time
from pathlib import Path
from codex_bridge import server
run_id, other = sys.argv[1:]
root = server.get_logs_dir().parent
read = server.read_heartbeat
def slow_read(path):
    state = read(path)
    time.sleep(0.1)
    return state
server.read_heartbeat = slow_read
(root / run_id).touch()
deadline = time.monotonic() + 5
while not (root / other).exists():
    assert time.monotonic() < deadline
    time.sleep(0.01)
assert server.update_heartbeat(run_id, {"run_id": run_id, "state": "completed"}, finished=True)
"""
    with subprocess.Popen([sys.executable, "-B", "-c", script, "first", "second"]) as first:
        second = subprocess.run([sys.executable, "-B", "-c", script, "second", "first"], timeout=10)
        assert (first.wait(timeout=10), second.returncode) == (0, 0)
    state = server.read_heartbeat(server.get_heartbeat_path())
    assert state["active"] == {}
    assert {row["run_id"]: row["state"] for row in state["recent"]} == {"first": "completed", "second": "completed"}


@pytest.mark.parametrize(("kind", "invalid", "error"), [
    ("argument", {"task": []}, "task"),
    ("argument", {"run_id": "--bad"}, "run_id"),
    ("argument", {"model": 123}, "model"),
    ("argument", {"reasoning_effort": "bogus"}, "reasoning_effort"),
    ("argument", {"schema": "bogus"}, "schema"),
    ("argument", {"timeout_seconds": 3}, "timeout_seconds"),
    ("config", {}, "CODEX_EXTRA_CONFIG"),
    ("executable", {}, "Missing Codex"),
    ("read-only", {}, "Could not update heartbeat"),
    ("corrupt", {}, "Could not update heartbeat"),
])
def test_background_preflight(tmp_path, monkeypatch, mock_codex, kind, invalid, error):
    monkeypatch.setenv("CODEX_BRIDGE_DATA_DIR", str(tmp_path))
    path = server.get_heartbeat_path()
    if kind == "config":
        monkeypatch.setenv("CODEX_EXTRA_CONFIG", "bad")
    elif kind == "executable":
        monkeypatch.setattr(server, "find_codex_command", Mock(side_effect=RuntimeError("Missing Codex")))
    elif kind == "read-only":
        monkeypatch.setattr(os, "replace", Mock(side_effect=PermissionError("Read-only heartbeat")))
    elif kind == "corrupt":
        path.parent.mkdir()
        path.write_text('{"active":', encoding="utf-8")
    response = server.handle_rpc_request(_request("tools/call", name="codex_run_task", arguments={
        "cwd": str(tmp_path), "task": "Run", "background": True, **invalid,
    }))["result"]
    assert response["isError"] and error in json.loads(response["content"][0]["text"])["error"]
    assert mock_codex == [] and not server._ACTIVE_JOB_THREADS
    if kind == "corrupt":
        assert path.read_text(encoding="utf-8") == '{"active":'
    else:
        assert not path.exists()


def test_quote_powershell_wait_command():
    argv = [r"C:\Program Files\Python312\python.exe", "wait", "r1", "--data-dir", r"C:\O'Brien ($build)\data"]
    assert server._quote_powershell(argv) == (
        r"& 'C:\Program Files\Python312\python.exe' 'wait' 'r1' '--data-dir' 'C:\O''Brien ($build)\data'"
    )


@pytest.mark.parametrize("outcome", ["completed", "cancelled", "failed"])
def test_background_terminal_state(tmp_path, monkeypatch, mock_codex, outcome):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CODEX_BRIDGE_DATA_DIR", "O'Brien's data")
    monkeypatch.setattr(server.installers, "_stable_executable", lambda *args: None)
    shutdown = threading.Event()
    spawned = threading.Event()
    release = threading.Event()
    monkeypatch.setattr(server, "_SHUTDOWN_EVENT", shutdown)
    spawn = server.subprocess.Popen
    terminate = Mock()
    monkeypatch.setattr(server, "terminate_process_tree", terminate)
    write_message = Mock()
    monkeypatch.setattr(server, "write_mcp_message", write_message)

    def gated_spawn(cmd, **kwargs):
        active = server.read_heartbeat(server.get_heartbeat_path())["active"]["r1"]
        assert active["state"] == "running" and active["server_pid"] == os.getpid()
        assert active["heartbeat_epoch"] > 0
        proc = spawn(cmd, **kwargs)
        spawned.set()
        if outcome == "failed":
            raise RuntimeError("password=opaque")
        if outcome == "cancelled":
            proc.poll.return_value = None

        def wait_for_release(**_kwargs):
            assert release.wait(5)
            if outcome == "cancelled":
                raise subprocess.TimeoutExpired(cmd, 0.5)
            return 0

        proc.wait.side_effect = wait_for_release
        return proc

    monkeypatch.setattr(server.subprocess, "Popen", gated_spawn)
    data_dir = (tmp_path / "O'Brien's data").resolve()
    failed = True
    try:
        response = server.handle_rpc_request(_request("tools/call", name="codex_run_task",
            _meta={"progressToken": 0}, arguments={
                "cwd": str(tmp_path), "task": "Run", "background": True, "run_id": "r1",
            }))["result"]
        assert not response["isError"]
        result = json.loads(response["content"][0]["text"])
        assert result["background"] and result["state"] == "running" and result["run_id"] == "r1"
        assert result["data_dir"] == str(data_dir)
        assert result["wait_argv"] == [
            sys.executable, str(REPO_ROOT / "server" / "codex_mcp_server.py"), "wait", "r1", "--data-dir", str(data_dir),
        ]
        if os.name == "nt":
            assert result["wait_command"] == server._quote_powershell(result["wait_argv"])
            assert result["wait_command"].endswith("O''Brien''s data'")
        else:
            assert result["wait_command"] == shlex.join(result["wait_argv"])
        assert spawned.wait(5)
        if outcome != "failed":
            assert server.read_heartbeat(Path(result["heartbeat_path"]))["active"]["r1"]["state"] == "running"
        if outcome == "cancelled":
            shutdown.set()
        failed = False
    finally:
        if failed:
            shutdown.set()
        release.set()
        server._join_active_jobs()
    snapshot = server.read_heartbeat(Path(result["heartbeat_path"]))
    assert not snapshot["active"] and not server._ACTIVE_JOB_THREADS
    recent, = snapshot["recent"]
    assert recent["state"] == outcome and recent["ok"] == (outcome == "completed")
    assert recent["exit_code"] == {"completed": 0, "cancelled": 130, "failed": 1}[outcome]
    audit = json.loads(Path(recent["audit_log_path"]).read_text(encoding="utf-8"))
    assert audit["state"] == outcome
    if outcome == "failed":
        assert audit["error"] == "password=[REDACTED]"
    if outcome == "cancelled":
        terminate.assert_called_once_with(mock_codex[-1][2])
    write_message.assert_not_called()


@pytest.mark.parametrize("mode", ["eof", "sigterm"])
def test_main_joins_background_workers(tmp_path, monkeypatch, mode):
    if mode == "sigterm" and os.name == "nt":
        pytest.skip("POSIX SIGTERM")
    data_dir = tmp_path / "data"
    monkeypatch.setenv("CODEX_BRIDGE_DATA_DIR", str(data_dir))
    monkeypatch.setenv("PYTHONPATH", str(REPO_ROOT / "src"))
    script = """
import os, sys
from codex_bridge import server
child = sys.argv[1]
server.find_codex_command = lambda: ([sys.executable, "-c", child], os.environ.copy(), sys.executable)
sys.argv = ["codex-bridge"]
raise SystemExit(server.main())
"""
    child = "import time; time.sleep(60)" if mode == "sigterm" else "pass"
    request = json.dumps(_request("tools/call", name="codex_run_task", arguments={
        "cwd": str(tmp_path), "task": "Run", "background": True, "run_id": "r1",
    })) + "\n"
    with subprocess.Popen([sys.executable, "-B", "-c", script, child], stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as proc:
        try:
            if mode == "sigterm":
                proc.stdin.write(request)
                proc.stdin.flush()
                deadline = time.monotonic() + 5
                while not server.read_heartbeat(server.get_heartbeat_path()).get("active", {}).get("r1", {}).get("codex_pid"):
                    assert time.monotonic() < deadline
                    time.sleep(0.02)
                proc.send_signal(signal.SIGTERM)
            out, err = proc.communicate(request if mode == "eof" else None, timeout=10)
        finally:
            if proc.poll() is None:
                proc.kill()
    assert proc.returncode == 0 and not err
    assert not json.loads(out)["result"]["isError"], out
    recent, = server.read_heartbeat(server.get_heartbeat_path())["recent"]
    assert (recent["state"], recent["exit_code"]) == (("completed", 0) if mode == "eof" else ("cancelled", 130))
    assert Path(recent["audit_log_path"]).is_file()


def test_launcher_stdio_smoke(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_BRIDGE_DATA_DIR", str(tmp_path / "data"))
    requests = [
        _request("initialize", protocolVersion="2025-03-26"),
        _request("notifications/initialized", request_id=None),
        _request("tools/list", request_id=2),
    ]
    proc = subprocess.run(
        [sys.executable, "-B", str(REPO_ROOT / "server" / "codex_mcp_server.py")],
        input="".join(json.dumps(request) + "\n" for request in requests),
        text=True, encoding="utf-8", capture_output=True, cwd=tmp_path, timeout=10, check=True,
    )
    assert proc.stderr == ""
    init, listing = map(json.loads, proc.stdout.splitlines())
    assert init["id"] == 1
    assert init["result"]["serverInfo"] == {"name": "codex-bridge", "version": __version__}
    assert listing["id"] == 2
    tools = listing["result"]["tools"]
    assert len(tools) == len(TOOL_NAMES)
    assert {tool["name"] for tool in tools} == TOOL_NAMES
    for tool in tools:
        properties = tool["inputSchema"]["properties"]
        assert properties["background"]["type"] == "boolean" and properties["run_id"]["type"] == "string"
        assert properties["reasoning_effort"]["enum"] == [
            "low", "medium", "high", "xhigh", "max", "ultra", "persistent", "",
        ]
        assert {"background", "run_id"}.isdisjoint(tool["inputSchema"]["required"])
    assert not (tmp_path / "data").exists()
