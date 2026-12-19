import os
import signal
import socket
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

from codex_bridge import platform_utils as platform


@pytest.mark.parametrize(
    ("env", "relative"),
    [
        ({"CODEX_BRIDGE_DATA_DIR": "~/bridge", "PLUGIN_DATA": "~/plugin", "CLAUDE_PLUGIN_DATA": "~/claude"}, "bridge"),
        ({"CODEX_BRIDGE_DATA_DIR": "   ", "PLUGIN_DATA": "~/plugin", "CLAUDE_PLUGIN_DATA": "~/claude"}, "plugin"),
        ({"CODEX_BRIDGE_DATA_DIR": "${PLUGIN_DATA}", "PLUGIN_DATA": "${PLUGIN_ROOT}/data",
          "CLAUDE_PLUGIN_DATA": "~/claude"}, "claude"),
        ({"CODEX_BRIDGE_DATA_DIR": "", "PLUGIN_DATA": "${PLUGIN_DATA}", "CLAUDE_PLUGIN_DATA": " "}, ".codex-bridge"),
        ({"PLUGIN_ROOT": "~/plugins/antigravity-pulse", "PLUGIN_DATA": "~/plugin_data/antigravity-pulse"}, ".codex-bridge"),
        ({"PLUGIN_ROOT": "~/plugins/CODEX-BRIDGE", "PLUGIN_DATA": "~/plugin_data/codex-bridge"}, "plugin_data/codex-bridge"),
        ({"PLUGIN_ROOT": "~/plugins/antigravity-pulse", "PLUGIN_DATA": "~/plugin",
          "CLAUDE_PLUGIN_ROOT": "~/plugins/codex-bridge", "CLAUDE_PLUGIN_DATA": "~/claude"}, "claude"),
        ({"PLUGIN_DATA": "~/plugin_data/antigravity-pulse", "CLAUDE_PLUGIN_ROOT": "~/plugins/other",
          "CLAUDE_PLUGIN_DATA": "~/claude"}, ".codex-bridge"),
        ({"CLAUDE_PLUGIN_ROOT": "~/.claude/plugins/cache/codex-bridge/codex-bridge/1.2.0",
          "CLAUDE_PLUGIN_DATA": "~/.claude/plugins/data/codex-bridge-codex-bridge"},
         ".claude/plugins/data/codex-bridge-codex-bridge"),
        ({"CLAUDE_PLUGIN_ROOT": "~/.claude/plugins/cache/mkt/other-plugin/1.2.0",
          "CLAUDE_PLUGIN_DATA": "~/.claude/plugins/data/other-plugin-mkt"}, ".codex-bridge"),
        ({"CLAUDE_PLUGIN_DATA": "~/.claude/plugins/data/other-plugin"}, ".codex-bridge"),
        ({"PLUGIN_ROOT": "${PLUGIN_ROOT}", "PLUGIN_DATA": "~/plugin"}, "plugin"),
        ({"CODEX_BRIDGE_DATA_DIR": "~/plugin_data/explicit", "PLUGIN_ROOT": "~/plugins/antigravity-pulse",
          "PLUGIN_DATA": "~/plugin_data/antigravity-pulse"}, "plugin_data/explicit"),
    ],
)
def test_resolve_data_dir(env, relative):
    assert platform.resolve_data_dir(env) == Path.home() / relative


@pytest.mark.parametrize("cwd", [None, "", "  ", "missing", "file"])
def test_validate_cwd_rejects_invalid_input(cwd, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    Path("file").touch()
    with pytest.raises(ValueError, match="cwd"):
        platform.validate_cwd(cwd)


def test_validate_cwd_normalizes_workspace(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert platform.validate_cwd(".") == str(tmp_path.resolve())


@pytest.mark.skipif(os.name == "nt", reason="POSIX system directories")
@pytest.mark.parametrize("cwd", ["/", "/etc", "/var"])
def test_validate_cwd_blocks_posix_roots(cwd):
    with pytest.raises(ValueError, match="root|system directory"):
        platform.validate_cwd(cwd)


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink paths")
def test_validate_cwd_resolves_forbidden_posix_roots(tmp_path, monkeypatch):
    private_var = tmp_path / "private" / "var"
    private_var.mkdir(parents=True)
    alias = tmp_path / "var"
    alias.symlink_to(private_var, target_is_directory=True)
    original_resolve = Path.resolve

    def resolve(path, *args, **kwargs):
        return original_resolve(alias if path == Path("/var") else path, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", resolve)
    with pytest.raises(ValueError, match="system directory"):
        platform.validate_cwd(str(private_var))


@pytest.mark.parametrize(
    "cwd",
    [
        "D:\\",
        r"\\host\share",
        r"\\?\UNC\host\share",
        r"\\?\C:\wINdows",
        r"C:\other\..\Windows",
        r"C:\Program Files (x86)",
        r"E:\Windows",
    ],
)
def test_validate_cwd_blocks_windows_roots(cwd, monkeypatch):
    monkeypatch.setenv("SystemRoot", r"E:\Windows")
    with pytest.raises(ValueError, match="root|system directory"):
        platform.validate_cwd(cwd, platform="win32")


@pytest.mark.parametrize("quote", ["", '"'])
def test_windows_path_lookup_skips_cwd_and_relative_entries(tmp_path, monkeypatch, quote):
    monkeypatch.chdir(tmp_path)
    Path("codex.exe").touch()
    Path("bin").mkdir()
    Path("bin/codex.exe").touch()
    trusted = tmp_path / "trusted tools"
    trusted.mkdir()
    (trusted / "codex.ps1").touch()
    entries = ("", ".", "bin", trusted)
    env = {"PATH": ";".join(f"{quote}{entry}{quote}" for entry in entries), "PATHEXT": ".PS1"}
    assert platform.find_executable_in_path(("codex",), env, platform="win32") is None
    executable = trusted / "codex.exe"
    executable.touch()
    assert platform.find_executable_in_path(("codex",), env, platform="win32") == executable


@pytest.mark.parametrize(
    ("node_location", "expected_kind"),
    [
        ("sibling", "js"),
        ("parent", "js"),
        ("path", "js"),
        ("cwd", "error"),
        ("sibling", "custom"),
        ("sibling", "oversize"),
        ("sibling", "exe"),
    ],
)
def test_windows_codex_shim(tmp_path, monkeypatch, node_location, expected_kind):
    shim_dir = tmp_path / "npm directory"
    shim_dir.mkdir()
    shim = shim_dir / "codex.cmd"
    js = shim_dir / "node_modules" / "@openai" / "codex" / "bin" / "codex.js"
    js.parent.mkdir(parents=True)
    js.touch()
    path_dir = tmp_path / "trusted"
    path_dir.mkdir()
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    node_dir = {"sibling": shim_dir, "parent": tmp_path, "path": path_dir, "cwd": cwd}[node_location]
    node = node_dir / "node.exe"
    node.touch()
    npm_line = (
        r'endLocal & goto #_undefined_# 2>NUL || title %COMSPEC% & set PATHEXT=%PATHEXT:;.JS;=;% & '
        r'"%_prog%" "%dp0%\node_modules\@openai\codex\bin\codex.js" %*'
    )
    if expected_kind == "oversize":
        npm_line = "@" * 8192 + "\n" + npm_line
    if expected_kind in {"custom", "exe"}:
        npm_line = "REM " + npm_line + "\n@echo Custom wrapper"
    shim.write_text("@ECHO off\n" + npm_line + "\n", encoding="utf-8")
    env = {"PATH": f";.;{shim_dir};{path_dir};{path_dir}"}

    if expected_kind in {"custom", "error", "oversize"}:
        with pytest.raises(RuntimeError, match=r"CODEX_BIN.*codex\.exe"):
            platform.find_codex_command(env, platform="win32")
    elif expected_kind == "exe":
        native = shim.with_name("codex.exe")
        native.touch()
        env["CODEX_BIN"] = str(shim)
        assert platform.find_codex_command(env, platform="win32")[0] == [str(native)]
    else:
        command, child_env, display = platform.find_codex_command(env, platform="win32")
        assert command == [str(node), str(js.resolve())]
        assert display == str(shim)
        entries = child_env["PATH"].split(";")
        assert entries[: len({shim_dir, node_dir})] == list(dict.fromkeys([str(shim_dir), str(node_dir)]))
        assert entries.count(str(path_dir)) == 1


@pytest.mark.parametrize("manager", ["fnm", "nvm"])
def test_windows_install_paths_prioritize_exe_and_semver(tmp_path, manager):
    app_data = tmp_path / "AppData"
    npm = app_data / "npm"
    npm.mkdir(parents=True)
    (npm / "codex.cmd").touch()
    root = app_data / ("fnm/node-versions" if manager == "fnm" else "nvm")
    for version in ("v9.99.0", "v10.1.0", "v10.1.0-rc.10"):
        directory = root / version
        if manager == "fnm":
            directory /= "installation"
        directory.mkdir(parents=True)
        (directory / "codex.exe").touch()
        if version == "v10.1.0":
            preferred = directory / "codex.exe"

    env = {"APPDATA": str(app_data), "USERPROFILE": str(tmp_path)}
    assert platform.find_codex_command(env, platform="win32")[0] == [str(preferred)]


@pytest.mark.skipif(os.name == "nt", reason="POSIX executable mode and bin symlink")
def test_posix_codex_discovery_and_node_path_augmentation(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    codex_bin = tmp_path / ".local" / "bin"
    node_bin = tmp_path / "node-version" / "bin"
    codex_bin.mkdir(parents=True)
    node_bin.mkdir(parents=True)
    for name in ("codex", "node"):
        executable = node_bin / name
        executable.touch(mode=0o755)
    codex = codex_bin / "codex"
    codex.symlink_to(node_bin / "codex")
    (codex_bin / "node").symlink_to(node_bin / "node")

    command, child_env, display = platform.find_codex_command({}, platform="linux")
    assert (command, display) == ([str(codex)], str(codex))
    assert child_env["PATH"].split(":") == [str(codex_bin), str(node_bin.resolve())]


def test_invalid_codex_override_fails_without_path_fallback(tmp_path):
    (tmp_path / "codex.exe").touch()
    env = {"CODEX_BIN": str(tmp_path / "missing.exe"), "PATH": str(tmp_path)}
    with pytest.raises(RuntimeError, match="CODEX_BIN"):
        platform.find_codex_command(env, platform="win32")


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("/home/user/.cache/uv/archive-v0/hash/bin/python", True),
        ("/home/user/.cache/uv/environments-v2/hash/bin/python", True),
        (r"C:\cache\uv\builds-v1\hash\Scripts\python.exe", True),
        (r"C:\Users\person\AppData\Local\uv\cache\archive-v0\hash\Scripts\codex-bridge-mcp.exe", True),
        (r"C:\Users\person\AppData\Local\uv\cache\builds-v0\hash\Scripts\python.exe", True),
        (r"C:\Users\person\AppData\Local\uv\cache\environments-v2\hash\Scripts\python.exe", True),
        (r"C:\Users\person\AppData\Local\Temp\python.exe", True),
        ("/opt/uv/tools/codex-bridge/bin/python", False),
    ],
)
def test_is_ephemeral_env(path, expected, tmp_path, monkeypatch):
    monkeypatch.delenv("UV_CACHE_DIR", raising=False)
    assert platform.is_ephemeral_env(path) is expected
    if not expected:
        assert platform.is_ephemeral_env(tmp_path / "python")


@pytest.mark.parametrize("cache", [str(Path(Path.home().anchor) / "codex-test-cache"), r"R:\custom\uv-cache"])
def test_is_ephemeral_env_custom_uv_cache(cache, monkeypatch):
    monkeypatch.setenv("UV_CACHE_DIR", cache)
    assert platform.is_ephemeral_env(f"{cache}/hash/bin/python")
    assert not platform.is_ephemeral_env(f"{cache}-other/hash/bin/python")


def test_is_ephemeral_env_resolves_custom_uv_cache(monkeypatch):
    root = Path(Path.home().anchor)
    cache = root / "codex-test-cache"
    target = root / "codex-test-cache-target"
    resolve = Path.resolve
    monkeypatch.setattr(Path, "resolve", lambda path: target if path == cache else resolve(path))
    monkeypatch.setenv("UV_CACHE_DIR", str(cache))
    assert platform.is_ephemeral_env(target / "hash/bin/python")


@pytest.mark.skipif(os.name == "nt", reason="POSIX setsid and signals")
def test_terminate_process_tree_kills_detached_child():
    detached = (
        "import os, signal, sys, time;"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN);"
        "os.write(int(sys.argv[1]), str(os.getpid()).encode() + b'\\n');"
        "time.sleep(60)"
    )
    parent = (
        "import subprocess, sys, time;"
        "fd = sys.argv[1];"
        "subprocess.Popen([sys.executable, '-c', sys.argv[2], fd],"
        " start_new_session=True, pass_fds=(int(fd),));"
        "time.sleep(60)"
    )
    reader, writer = socket.socketpair()
    with reader, writer:
        reader.settimeout(10)
        proc = subprocess.Popen(
            [sys.executable, "-c", parent, str(writer.fileno()), detached],
            pass_fds=(writer.fileno(),),
            **platform.popen_platform_kwargs(),
        )
        writer.close()
        pid = None
        try:
            with reader.makefile("rb") as stream:
                pid = int(stream.readline())
                assert os.getpgid(pid) == pid and pid != proc.pid
                platform.terminate_process_tree(proc)
                assert proc.poll() is not None
                reader.settimeout(1)
                assert stream.read(1) == b""
                pid = None
        finally:
            if pid is not None:
                try:
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=2)


@pytest.mark.parametrize("taskkill_fails", [False, True])
def test_windows_terminate_process_tree_dispatch(monkeypatch, taskkill_fails):
    proc = Mock(pid=1234)
    proc.poll.side_effect = [None, None if taskkill_fails else 0]
    run = Mock(side_effect=FileNotFoundError() if taskkill_fails else None)
    monkeypatch.setattr(platform.subprocess, "run", run)

    platform.terminate_process_tree(proc, platform="win32")

    args, kwargs = run.call_args
    assert args == (["taskkill", "/F", "/T", "/PID", "1234"],)
    assert kwargs["timeout"] == 5.0
    assert kwargs["creationflags"] == getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    assert proc.kill.call_count == int(taskkill_fails)
    proc.wait.assert_called_once_with(timeout=2.0)
