import json
import os
import subprocess
import sys
from io import BytesIO, TextIOWrapper
from pathlib import Path
from types import SimpleNamespace

import pytest

from codex_bridge import REPO_GIT_URL, cli, installers, platform_utils, server


def write_file(path, contents="legacy"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(contents, encoding="utf-8")
    return path


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture
def stable_python(monkeypatch):
    path = Path(os.path.abspath(os.sep)) / "opt" / "codex-test" / "python"
    monkeypatch.setattr(installers.sys, "executable", str(path))
    return str(path)


@pytest.mark.parametrize("platform", ["linux", "win32"])
@pytest.mark.parametrize("scope", ["user", "project"])
@pytest.mark.parametrize("agent,user_config,project_config,user_skill,project_skill", [
    ("antigravity", ".gemini/config/plugins/codex-bridge/mcp_config.json", ".agents/plugins/codex-bridge/mcp_config.json",
     ".gemini/config/plugins/codex-bridge/skills", ".agents/plugins/codex-bridge/skills"),
    ("claude-code", ".claude.json", ".mcp.json", ".claude/skills", ".claude/skills"),
    ("cursor", ".cursor/mcp.json", ".cursor/mcp.json", ".cursor/skills", ".cursor/skills"),
    ("windsurf", ".codeium/windsurf/mcp_config.json", None, ".codeium/windsurf/skills", ".agents/skills"),
    ("generic", None, None, ".agents/skills", ".agents/skills"),
])
def test_install_merge_and_uninstall(
    tmp_path, monkeypatch, stable_python, platform, scope, agent, user_config, project_config, user_skill, project_skill,
):
    home = tmp_path / ("Users/Test User" if platform == "win32" else "home/test-user")
    project = tmp_path / "project with spaces"
    home.mkdir(parents=True)
    project.mkdir()
    if platform == "win32":
        monkeypatch.setenv("USERPROFILE", str(home))
    base, config_name, skill_root = ((home, user_config, user_skill) if scope == "user"
                                    else (project, project_config, project_skill))
    skill = base / skill_root / "dual-agent-dev"
    config = base / config_name if config_name is not None else None
    backup = config.with_name(config.name + ".bak") if config is not None else None
    initial = {"theme": "dark", "mcpServers": {"another": {"command": "keep"}}}
    original = json.dumps(initial)
    preserved = {}
    other_base, other_config = (project, project_config) if scope == "user" else (home, user_config)
    if other_config is not None:
        preserved[write_file(other_base / other_config, original)] = original

    if config is not None:
        write_file(config, original)
    if agent == "antigravity":
        root = config.parent
        # Invalid JSON also catches any attempt to parse the global config.
        preserved[write_file(home / ".gemini/config/config.json", "untouched global config")] = "untouched global config"
        preserved[write_file(root / "logs/audit.json", "audit history")] = "audit history"
        preserved[write_file(root / "assets/custom.svg", "custom asset")] = "custom asset"
        legacy = [write_file(root / name) for name in ("server/old.py", "schemas/old.json", "README.md")]

    options = dict(scope=scope, project_dir=project, home=None if platform == "win32" else home, platform=platform)
    setup = dict(launcher="python", review_model="review", impl_model="impl", language="zh")
    planned, snippets = installers.install_agent(agent, dry_run=True, **options, **setup)
    assert skill / "SKILL.md" in planned
    assert not skill.exists()
    if config is not None:
        assert config.read_text(encoding="utf-8") == original
        assert not backup.exists()

    written, real_snippets = installers.install_agent(agent, **options, **setup)
    assert written == planned
    assert real_snippets == snippets
    assert (skill / "SKILL.md").is_file()
    assert (skill / "references/orchestrator-adapters.md").is_file()
    expected_env = {"PYTHONUNBUFFERED": "1", "CODEX_REVIEW_MODEL": "review", "CODEX_IMPL_MODEL": "impl", "CODEX_LANGUAGE": "zh"}
    if agent == "antigravity":
        assert (root / "plugin.json").is_file() and (root / "assets/logo.svg").is_file()
        expected_env["CODEX_BRIDGE_DATA_DIR"] = "${PLUGIN_DATA}"
    expected = {"command": stable_python, "args": ["-m", "codex_bridge", "mcp"], "env": expected_env}
    if config is not None:
        assert snippets == {}
        installed = {**initial, "mcpServers": {**initial["mcpServers"], "codex-bridge": expected}}
        assert read_json(config) == installed
        assert backup.read_text(encoding="utf-8") == original
    else:
        assert snippets["Standard MCP JSON"] == {"mcpServers": {"codex-bridge": expected}}
        if agent == "generic":
            assert snippets["OpenCode (opencode.json)"] == {"mcp": {"codex-bridge": {
                "type": "local", "command": [stable_python, *expected["args"]], "environment": expected_env,
            }}}
    assert installers.install_agent(agent, **options, **setup) == ([], snippets)
    if backup is not None:
        assert backup.read_text(encoding="utf-8") == original
    for path, contents in preserved.items():
        assert path.read_text(encoding="utf-8") == contents

    planned_removal = installers.uninstall_agent(agent, dry_run=True, **options)
    assert skill in planned_removal and skill.is_dir()
    if config is not None:
        assert read_json(config) == installed and backup.read_text(encoding="utf-8") == original
    assert installers.uninstall_agent(agent, **options) == planned_removal
    assert installers.uninstall_agent(agent, **options) == []
    assert not skill.exists()
    if agent == "antigravity":
        assert not any(path.exists() for path in (config, root / "plugin.json", root / "assets/logo.svg", *legacy))
        assert not (root / "server").exists() and not (root / "schemas").exists()
    elif config is not None:
        assert read_json(config) == initial
        assert read_json(backup) == installed
    for path, contents in preserved.items():
        assert path.read_text(encoding="utf-8") == contents


@pytest.mark.parametrize("fallback", ["uvx", "uv", None])
def test_ephemeral_launchers(tmp_path, monkeypatch, fallback):
    platform = "win32" if os.name == "nt" else "linux"
    suffix = ".exe" if platform == "win32" else ""
    cache_bin = tmp_path / "uv/archive-v1/id/bin"
    python = write_file(cache_bin / ("python" + suffix))
    binary = write_file(cache_bin / ("codex-bridge-mcp" + suffix))
    binary.chmod(0o755)
    monkeypatch.setattr(installers.sys, "executable", str(python))
    stable_bin = Path(os.path.abspath(os.sep)) / "opt" / "stable tools"
    original_lookup = platform_utils.find_executable_in_path
    stable_name = fallback + suffix if fallback else None

    def lookup(names, env, **kwargs):
        if env["PATH"] == str(stable_bin):
            return stable_bin / stable_name if stable_name in names else None
        return original_lookup(names, env, **kwargs)

    monkeypatch.setattr(platform_utils, "find_executable_in_path", lookup)
    options = {"home": tmp_path, "platform": platform, "env": {"PATH": os.pathsep.join(map(str, (cache_bin, stable_bin)))}}
    assert original_lookup((binary.name,), options["env"], platform=platform) == binary
    for mode in ("binary", "python"):
        with pytest.raises(RuntimeError, match=r"uv tool install.*--launcher uvx"):
            installers.resolve_launcher(mode, **options)
    if fallback is None:
        with pytest.raises(RuntimeError, match="temporary environment"):
            installers.resolve_launcher(**options)
    else:
        expected = (str(stable_bin / stable_name), (["tool", "run"] if fallback == "uv" else []) +
                    ["--from", REPO_GIT_URL, "codex-bridge-mcp"])
        assert installers.resolve_launcher(**options) == expected


@pytest.mark.parametrize("platform", ["win32"] if os.name == "nt" else ["linux", "win32"])
def test_launcher_uses_absolute_paths(tmp_path, monkeypatch, platform, stable_python):
    suffix, separator = (".exe", ";") if platform == "win32" else ("", ":")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(platform_utils, "is_ephemeral_env", lambda path: False)
    home = tmp_path / "Test User"
    cwd_binary = write_file(tmp_path / f"codex-bridge-mcp{suffix}")
    cwd_binary.chmod(0o755)
    uvx = write_file(home / ".local/bin" / f"uvx{suffix}")
    uvx.chmod(0o755)
    options = dict(home=home if platform == "linux" else None, platform=platform,
                   env={"PATH": separator.join(("", ".", "relative")), "USERPROFILE": str(home)})
    assert installers.resolve_launcher(**options) == (str(uvx), ["--from", REPO_GIT_URL, "codex-bridge-mcp"])
    with pytest.raises(RuntimeError, match="No stable codex-bridge-mcp"):
        installers.resolve_launcher("binary", **options)
    monkeypatch.setattr(installers.sys, "executable", str(tmp_path / "python"))
    assert installers.resolve_launcher(**options) == (str(cwd_binary), [])  # Trusted Python sibling.
    cwd_binary.unlink()
    uvx.unlink()
    assert installers.resolve_launcher(**options) == (str(tmp_path / "python"), ["-m", "codex_bridge", "mcp"])


def test_doctor(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    (tmp_path / ".cursor").mkdir()
    monkeypatch.setenv("CODEX_BRIDGE_DATA_DIR", str(tmp_path / "data"))
    find_codex = platform_utils.find_codex_command
    monkeypatch.setattr(platform_utils, "find_codex_command", lambda: (["/bin/codex"], {}, "/bin/codex"))

    def version(command, *, timeout, **kwargs):
        assert timeout == 5
        assert command == ["/bin/codex", "--version"]
        return subprocess.CompletedProcess(command, 0, stdout="codex-cli 1.2.3\n", stderr="")

    monkeypatch.setattr(cli, "subprocess", SimpleNamespace(run=version, TimeoutExpired=subprocess.TimeoutExpired))
    assert cli.main(["doctor"]) == 0
    out = capsys.readouterr().out
    for fragment in ("OS:", "Python:", "/bin/codex", "codex-cli 1.2.3", "data (writable)", "Detected agents: cursor"):
        assert fragment in out
    monkeypatch.setattr(platform_utils, "find_codex_command", find_codex)
    monkeypatch.setenv("CODEX_BIN", str(tmp_path / "missing-codex"))
    assert cli.main(["doctor"]) == 1
    assert "CODEX_BIN" in capsys.readouterr().out


def test_status(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("CODEX_BRIDGE_DATA_DIR", str(tmp_path))
    assert cli.main(["status"]) == 0
    assert "No telemetry yet" in capsys.readouterr().out
    entry = {"run_id": "first", "state": "running", "label": "中文任务"}
    assert server.update_heartbeat("first", entry)
    assert server.update_heartbeat("second", {"run_id": "second", "state": "completed"}, finished=True)
    assert cli.main(["status"]) == 0
    out = capsys.readouterr().out
    assert "Active runs (1)" in out and "Recent runs (1)" in out
    assert '"label": "中文任务"' in out and '"state": "completed"' in out

    with TextIOWrapper(BytesIO(), encoding="cp1252") as stdout, monkeypatch.context() as patch:
        patch.setattr(sys, "stdout", stdout)
        assert cli.main(["status"]) == 0
        stdout.flush()
        assert b'"label": "????"' in stdout.buffer.getvalue()


@pytest.mark.parametrize(("state", "code", "terminal_code"), [
    ("completed", 0, 0), ("failed", 1, 7), ("cancelled", 1, 130), ("timed_out", 1, 124),
])
@pytest.mark.parametrize("already_finished", [True, False])
def test_wait_terminal(tmp_path, monkeypatch, capsys, state, code, terminal_code, already_finished):
    monkeypatch.setenv("CODEX_BRIDGE_DATA_DIR", str(tmp_path))
    entry = {"run_id": "task", "tool": "codex_run_task", "label": "实现任务", "state": "running",
             "cwd": str(tmp_path), "heartbeat_epoch": server.time.time(), "server_pid": os.getpid(),
             "session_id": "child", "parent_session_id": "parent", "elapsed_seconds": 1.23}
    audit = tmp_path / "审计.json"

    def finish():
        write_file(audit, "{}")
        assert server.update_heartbeat("task", {
            **entry, "state": state, "ok": code == 0, "exit_code": terminal_code,
            "finished_at": server._utc_now_iso(), "audit_log_path": str(audit),
        }, finished=True)

    if already_finished:
        finish()
    else:
        assert server.update_heartbeat("task", entry)

        def during_poll(seconds):
            assert 0 < seconds <= 1
            assert capsys.readouterr() == ("", "")
            finish()

        monkeypatch.setattr(cli.time, "sleep", during_poll)
    assert cli.main(["wait", "task", "--data-dir", str(tmp_path)]) == code
    stdout, stderr = capsys.readouterr()
    assert not stderr
    assert json.loads(stdout) == {
        "run_id": "task", "tool": "codex_run_task", "label": "实现任务", "state": state, "ok": code == 0,
        "exit_code": terminal_code, "elapsed_seconds": 1.23, "session_id": "child",
        "parent_session_id": "parent", "audit_log_path": str(audit), "heartbeat_path": str(server.get_heartbeat_path()),
    }


@pytest.mark.parametrize(("scenario", "state", "code"), [
    ("stale", "orphaned", 1), ("process_missing", "orphaned", 1),
    ("permission_denied", "still_running", 2), ("permission_denied_stale", "orphaned", 1),
    ("live", "still_running", 2), ("lost", "lost", 1), ("missing", "missing", 2),
    ("completion_race", "completed", 0),
])
def test_wait_liveness(tmp_path, monkeypatch, capsys, scenario, state, code):
    monkeypatch.setenv("CODEX_BRIDGE_DATA_DIR", str(tmp_path))
    old = scenario in {"stale", "completion_race", "permission_denied_stale"}
    pid = 12345
    entry = {"run_id": "run", "state": "running", "heartbeat_epoch": server.time.time() - (120 if old else 0),
             "server_pid": pid}
    if scenario != "missing":
        assert server.update_heartbeat("run", entry)
    if os.name != "nt":
        def kill(target, sig):
            assert (target, sig) == (pid, 0)
            if scenario == "process_missing":
                raise ProcessLookupError
            if scenario.startswith("permission_denied"):
                raise PermissionError

        monkeypatch.setattr(cli.os, "kill", kill)
    elif scenario == "process_missing":
        # Windows relies on the heartbeat timestamp even if the recorded PID is gone.
        state, code = "still_running", 2

    if scenario == "completion_race":
        read = server.read_heartbeat

        def read_with_completion(path, *, retry_missing=False):
            if retry_missing:
                assert server.update_heartbeat("run", {**entry, "state": "completed", "ok": True, "exit_code": 0},
                                               finished=True)
            return read(path, retry_missing=retry_missing)

        monkeypatch.setattr(server, "read_heartbeat", read_with_completion)
    if scenario == "lost":
        monkeypatch.setattr(cli.time, "sleep", lambda _: write_file(server.get_heartbeat_path(), "{}"))
    max_wait = ".01" if scenario == "lost" else "0"
    assert cli.main(["wait", "run", "--max-wait", max_wait]) == code
    stdout, stderr = capsys.readouterr()
    assert not stderr and json.loads(stdout)["state"] == state


@pytest.mark.parametrize("fresh", [True, False])
def test_wait_cwd_ambiguity(tmp_path, monkeypatch, capsys, fresh):
    monkeypatch.setenv("CODEX_BRIDGE_DATA_DIR", str(tmp_path))
    cwd = str(tmp_path.resolve())
    assert server.update_heartbeat("first", {"state": "running", "cwd": cwd, "label": "First",
                                            "heartbeat_epoch": server.time.time(), "server_pid": os.getpid()})
    assert server.update_heartbeat("second", {"state": "completed", "cwd": cwd, "label": "Second",
                                              "finished_at": server._utc_now_iso() if fresh else "2000-01-01T00:00:00Z"},
                                   finished=True)
    assert cli.main(["wait", "--cwd", str(tmp_path / ".." / tmp_path.name), "--max-wait", "0"]) == 2
    out = json.loads(capsys.readouterr().out)
    assert out["state"] == ("ambiguous" if fresh else "still_running")
    if fresh:
        assert out["candidates"] == [
            {"run_id": "first", "state": "running", "label": "First"},
            {"run_id": "second", "state": "completed", "label": "Second"},
        ]
    else:
        assert out["run_id"] == "first"


def test_wait_ascii_and_shim(tmp_path, monkeypatch):
    data_dir = tmp_path / "运行数据"
    audit = write_file(data_dir / "logs" / "审计.json", "{}")
    monkeypatch.setenv("CODEX_BRIDGE_DATA_DIR", str(data_dir))
    assert server.update_heartbeat("task", {"label": "中文任务", "state": "completed",
                                            "ok": True, "exit_code": 0, "audit_log_path": str(audit)},
                                   finished=True)
    argv = ["wait", "task", "--data-dir", str(data_dir)]
    with TextIOWrapper(BytesIO(), encoding="cp1252") as stdout, monkeypatch.context() as patch:
        patch.setattr(sys, "stdout", stdout)
        assert cli.main(argv) == 0
        stdout.flush()
        raw = stdout.buffer.getvalue()
    assert raw.isascii() and json.loads(raw)["audit_log_path"] == str(audit)
    shim = Path(__file__).resolve().parents[1] / "server" / "codex_mcp_server.py"
    proc = subprocess.run([sys.executable, "-B", str(shim), *argv], cwd=tmp_path,
                          env={**os.environ, "CODEX_BRIDGE_DATA_DIR": str(tmp_path), "PYTHONIOENCODING": "cp1252"},
                          capture_output=True, timeout=10, check=True)
    assert proc.stderr == b"" and json.loads(proc.stdout) == json.loads(raw)


def test_cli_setup_dry_run(tmp_path, capsys, stable_python):
    project = tmp_path / "preview only"
    assert cli.main(["setup", "--agent", "generic,windsurf", "--agent", "cursor", "--scope", "project",
                     "--project-dir", str(project), "--launcher", "python", "--dry-run", "--language", "en"]) == 0
    out = capsys.readouterr().out
    for fragment in ("Would update", "mcpServers", "opencode.json", "Windsurf's user settings", str(project / ".cursor/mcp.json")):
        assert fragment in out
    assert not project.exists()
