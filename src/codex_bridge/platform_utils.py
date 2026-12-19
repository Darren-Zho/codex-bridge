"""Platform-specific paths, executable discovery, and process cleanup."""

import errno
import ntpath
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
from collections import defaultdict
from contextlib import contextmanager
from pathlib import Path, PureWindowsPath
from typing import Any, Dict, Iterable, Iterator, List, Mapping, Optional, Set, Tuple, Union


_WINDOWS_EXTENSIONS = (".exe", ".com", ".cmd", ".bat")
_POSIX_SYSTEM_DIRS = ("/System", "/usr", "/bin", "/sbin", "/etc", "/var", "/private/etc", "/private/var")
_WINDOWS_SYSTEM_DIRS = (r"C:\Windows", r"C:\Program Files", r"C:\Program Files (x86)", r"C:\ProgramData")
_WINDOWS_SYSTEM_VARS = ("SystemRoot", "WINDIR", "ProgramFiles", "ProgramFiles(x86)", "ProgramData")
_SEMVER = re.compile(r"v?(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?")
_NPM_JS_TARGET = re.compile(
    r'(?:^[ \t]*@?|&[ \t]*)'
    r'(?:"%_prog%"|"?node(?:\.exe)?"?|"%dp0%[\\/]node\.exe")'
    r'[ \t]+"(?:%dp0%[\\/])?([^"%\r\n]+\.js)"(?:[ \t]+%\*)?[ \t]*$',
    re.IGNORECASE,
)


@contextmanager
def file_lock(lock_path: Path, timeout: float = 5.0) -> Iterator[None]:
    """Lock a persistent sidecar file across processes."""
    with lock_path.open("a+b") as lock_file:
        fd = lock_file.fileno()
        if os.name == "nt":
            import msvcrt

            lock_file.seek(0)

            def acquire() -> None:
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)

            def release() -> None:
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            def acquire() -> None:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

            def release() -> None:
                fcntl.flock(fd, fcntl.LOCK_UN)

        deadline = time.monotonic() + timeout
        while True:
            try:
                acquire()
                break
            except OSError as exc:
                if exc.errno not in {errno.EACCES, errno.EAGAIN, errno.EDEADLK}:
                    raise
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(f"Timed out acquiring lock {lock_path}") from exc
                time.sleep(min(0.02, remaining))
        try:
            yield
        finally:
            release()


def resolve_path(path: Union[str, os.PathLike]) -> Path:
    """Resolve a path to an absolute Path, including relative non-existent paths on Python 3.9 Windows."""
    expanded = Path(path).expanduser()
    if os.name == "nt" and not expanded.is_absolute():
        expanded = Path(os.path.abspath(expanded))
    return expanded.resolve()


def resolve_data_dir(env: Optional[Mapping[str, str]] = None) -> Path:
    env = os.environ if env is None else env
    template = re.compile(r"\$\{[^{}]+\}")
    for key, root_key in (
        ("CODEX_BRIDGE_DATA_DIR", None),
        ("PLUGIN_DATA", "PLUGIN_ROOT"),
        ("CLAUDE_PLUGIN_DATA", "CLAUDE_PLUGIN_ROOT"),
    ):
        value = env.get(key, "").strip()
        if not value or template.search(value):
            continue
        if root_key is not None:
            root = env.get(root_key, "").strip()
            if root and not template.search(root):
                root_path = Path(root)
                if root_path.name.lower() != "codex-bridge" and not (
                    root_key == "CLAUDE_PLUGIN_ROOT" and root_path.parent.name.lower() == "codex-bridge"
                ):
                    continue
        data_dir = Path(value).expanduser()
        data_name = data_dir.name.lower()
        if (root_key is not None and data_dir.parent.name.lower() == "plugin_data"
                and data_name != "codex-bridge"):
            continue
        if (key == "CLAUDE_PLUGIN_DATA" and data_dir.parent.name.lower() == "data"
                and data_dir.parent.parent.name.lower() == "plugins"
                and data_name != "codex-bridge" and not data_name.startswith("codex-bridge-")):
            continue
        return data_dir
    return Path.home() / ".codex-bridge"


def _strip_windows_prefix(path: str) -> str:
    path = path.replace("/", "\\")
    if path[:8].lower() == "\\\\?\\unc\\":
        return "\\\\" + path[8:]
    if path.startswith("\\\\?\\"):
        return path[4:]
    return path


def _guard_windows_cwd(path: str) -> None:
    windows_path = PureWindowsPath(ntpath.normpath(_strip_windows_prefix(path)))
    if windows_path.anchor and windows_path == windows_path.parent:
        raise ValueError(f"cwd cannot be a filesystem root: {path}")
    system_dirs = (*_WINDOWS_SYSTEM_DIRS, *(os.environ.get(key, "") for key in _WINDOWS_SYSTEM_VARS))
    for value in filter(None, system_dirs):
        system_dir = _strip_windows_prefix(value)
        if windows_path in (PureWindowsPath(system_dir), PureWindowsPath(Path(system_dir).resolve())):
            raise ValueError(f"cwd cannot be a system directory: {path}")


def validate_cwd(cwd: Any, *, platform: Optional[str] = None) -> str:
    if not isinstance(cwd, str) or not cwd.strip():
        raise ValueError("cwd must be a non-empty path string")
    windows = (platform or sys.platform) == "win32"
    try:
        if windows:
            _guard_windows_cwd(cwd)
        path = resolve_path(cwd)
        if path == path.parent:
            raise ValueError(f"cwd cannot be a filesystem root: {path}")
        if windows:
            _guard_windows_cwd(str(path))
        elif any(path == Path(root).resolve() for root in _POSIX_SYSTEM_DIRS):
            raise ValueError(f"cwd cannot be a system directory: {path}")
        if not path.is_dir():
            raise ValueError(f"cwd must be an existing directory: {path}")
    except (OSError, RuntimeError) as exc:
        raise ValueError(f"cwd could not be resolved: {cwd}") from exc
    return str(path)


def _is_executable(path: Path, windows: bool) -> bool:
    if windows and path.suffix.lower() not in _WINDOWS_EXTENSIONS:
        return False
    try:
        return path.is_file() and (windows or os.access(path, os.X_OK))
    except OSError:
        return False


def find_executable_in_path(
    names: Iterable[str], env: Optional[Mapping[str, str]] = None, *, platform: Optional[str] = None
) -> Optional[Path]:
    """Search only absolute PATH entries for a bare executable name."""
    env = os.environ if env is None else env
    windows = (platform or sys.platform) == "win32"
    separator = ";" if windows else ":"
    filenames = []
    for name in names:
        if not name or name in (".", "..") or Path(name).name != name:
            continue
        if windows:
            if PureWindowsPath(name).name != name or ":" in name:
                continue
            if not PureWindowsPath(name).suffix:
                filenames.extend(name + extension for extension in _WINDOWS_EXTENSIONS)
                continue
        filenames.append(name)

    for entry in env.get("PATH", "").split(separator):
        if windows:
            entry = entry.strip('"')
        directory = Path(entry)
        if not directory.is_absolute():
            continue
        for filename in filenames:
            candidate = directory / filename
            if _is_executable(candidate, windows):
                return candidate
    return None


def is_ephemeral_env(path: Union[str, os.PathLike]) -> bool:
    """Recognize temporary paths and disposable uv environments, including symlinks."""
    candidate = Path(path).expanduser()
    system_temp = Path(tempfile.gettempdir())
    temp_dirs = (system_temp, system_temp.resolve(), "/tmp", "/var/tmp", "/private/tmp", "/private/var/tmp")
    uv_cache = os.environ.get("UV_CACHE_DIR", "")
    cache_dir = Path(uv_cache)
    if cache_dir.is_absolute():
        temp_dirs += (cache_dir, cache_dir.resolve())
    for location in (candidate, candidate.resolve()):
        windows_path = PureWindowsPath(str(location))
        parts = tuple(part.lower() for part in windows_path.parts)
        if any(
            part.startswith(("archive-v", "builds-v", "environments-v"))
            and (parts[index - 1:index] == ("uv",) or parts[index - 2:index] == ("uv", "cache"))
            for index, part in enumerate(parts)
        ):
            return True
        if location.is_absolute() and any(location.is_relative_to(root) for root in temp_dirs):
            return True
        if windows_path.is_absolute() and any(
            windows_path.is_relative_to(temp_dir)
            for temp_dir in (os.environ.get("TEMP"), os.environ.get("TMP"), uv_cache)
            if temp_dir and PureWindowsPath(temp_dir).is_absolute()
        ):
            return True
        if windows_path.drive and (
            ("appdata", "local", "temp") in zip(parts, parts[1:], parts[2:])
            or parts[1:3] == ("windows", "temp")
        ):
            return True
    return False


def unwrap_windows_cmd_shim(
    shim_path: Union[str, os.PathLike], env: Optional[Mapping[str, str]] = None
) -> List[str]:
    """Resolve a native Codex executable or a Node entry point from an npm shim."""
    shim = Path(shim_path).absolute()
    sibling = shim.with_name("codex.exe")
    if sibling.is_file():
        return [str(sibling)]

    try:
        with shim.open("rb") as stream:
            contents = stream.read(8192).decode("utf-8-sig", errors="replace")
    except OSError:
        contents = ""
    for line in contents.splitlines():
        if line.lstrip().lower().startswith(("rem ", "::", "@rem ")):
            continue
        match = _NPM_JS_TARGET.search(line)
        if match is None:
            continue
        target = PureWindowsPath(match[1])
        if target.anchor or ":" in match[1]:
            continue
        script = shim.parent.joinpath(*target.parts).resolve()
        if not script.is_file():
            continue
        node = shim.with_name("node.exe")
        if not node.is_file():
            node = shim.parent.parent / "node.exe"
        if not node.is_file():
            node = find_executable_in_path(("node.exe",), env, platform="win32")
        if node is not None:
            return [str(node), str(script)]
        break

    raise RuntimeError(
        f"Cannot safely run the Windows Codex wrapper {shim}. "
        "Install @openai/codex with npm and ensure node.exe is on an absolute PATH entry, "
        "or point CODEX_BIN to a native codex.exe."
    )


def _version_dirs(root: Path) -> List[Path]:
    try:
        directories = list(root.iterdir())
    except OSError:
        return []
    versions = []
    for directory in directories:
        match = _SEMVER.fullmatch(directory.name)
        if match is None or not directory.is_dir():
            continue
        major, minor, patch = (int(part) for part in match.groups()[:3])
        prerelease = match[4]
        identifiers = ()
        if prerelease:
            identifiers = tuple(
                (0, int(part)) if part.isascii() and part.isdecimal() else (1, part)
                for part in prerelease.split(".")
            )
        versions.append(((major, minor, patch, prerelease is None, identifiers), directory))
    versions.sort(key=lambda version: version[0], reverse=True)
    return [directory for _, directory in versions]


def _windows_codex_candidates(env: Mapping[str, str]) -> Iterable[Path]:
    app_data = Path(env["APPDATA"]) if env.get("APPDATA") else None
    local_data = Path(env["LOCALAPPDATA"]) if env.get("LOCALAPPDATA") else None
    home = Path(env["USERPROFILE"]) if env.get("USERPROFILE") else Path.home()
    directories = []
    if app_data is not None:
        directories.append((app_data / "npm", True))
    if local_data is not None:
        directories.extend(((local_data / "npm", True), (local_data / "pnpm", True)))
    directories.extend((home / folder / "bin", False) for folder in (".local", ".cargo", ".bun"))
    directories.append((home / "scoop" / "shims", True))
    if local_data is not None:
        directories.append((local_data / "Volta" / "bin", True))
    for base in (app_data, local_data):
        if base is not None and base.is_absolute():
            directories.extend(
                (version / "installation", True)
                for version in _version_dirs(base / "fnm" / "node-versions")
            )
    nvm_home = Path(env["NVM_HOME"]) if env.get("NVM_HOME") else None
    for base in (nvm_home, app_data / "nvm" if app_data is not None else None):
        if base is not None and base.is_absolute():
            directories.extend((version, True) for version in _version_dirs(base) if version.name.startswith("v"))

    for extension in (".exe", ".cmd"):
        for directory, has_shim in directories:
            if directory.is_absolute() and (extension == ".exe" or has_shim):
                yield directory / ("codex" + extension)


def _posix_codex_candidates(platform: str) -> Iterable[Path]:
    home = Path.home()
    fnm = home / ".local" / "share" / "fnm"
    yield fnm / "aliases" / "default" / "bin" / "codex"
    for version in _version_dirs(fnm / "node-versions"):
        yield version / "installation" / "bin" / "codex"
    for version in _version_dirs(home / ".nvm" / "versions" / "node"):
        yield version / "bin" / "codex"
    for folder in (".volta", ".local", ".cargo", ".bun"):
        yield home / folder / "bin" / "codex"
    yield Path("/opt/homebrew/bin/codex")
    yield Path("/usr/local/bin/codex")
    yield home / ".npm-global" / "bin" / "codex"
    if platform == "darwin":
        yield Path("/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex")


def _augment_path(
    env: Dict[str, str], candidate: Path, command: List[str], platform: str
) -> None:
    windows = platform == "win32"
    prefixes = [str(candidate.parent)]
    if windows and len(command) == 2:
        node = Path(command[0])
    else:
        node_name = "node.exe" if windows else "node"
        node = next(
            (directory / node_name for directory in (candidate.parent, candidate.resolve().parent)
             if _is_executable(directory / node_name, windows)),
            None,
        )
        if node is None:
            node = find_executable_in_path((node_name,), env, platform=platform)
    if node is not None:
        prefixes.append(str(node.parent if windows else node.resolve().parent))

    separator = ";" if windows else ":"
    entries = prefixes + (env["PATH"].split(separator) if "PATH" in env else [])
    unique: Dict[str, str] = {}
    for entry in entries:
        key = str(PureWindowsPath(entry)).casefold() if windows and entry else entry
        unique.setdefault(key, entry)
    env["PATH"] = separator.join(unique.values())


def find_codex_command(
    env: Optional[Mapping[str, str]] = None, *, platform: Optional[str] = None
) -> Tuple[List[str], Dict[str, str], str]:
    subprocess_env = dict(os.environ if env is None else env)
    platform = platform or sys.platform
    windows = platform == "win32"

    override = subprocess_env.get("CODEX_BIN", "").strip()
    if override:
        candidate = Path(override).expanduser().absolute()
        if not _is_executable(candidate, windows):
            raise RuntimeError(f"CODEX_BIN must point to an executable file: {candidate}")
    else:
        candidate = find_executable_in_path(("codex",), subprocess_env, platform=platform)
        if candidate is None:
            candidates = _windows_codex_candidates(subprocess_env) if windows else _posix_codex_candidates(platform)
            candidate = next((path for path in candidates if _is_executable(path, windows)), None)
        if candidate is None:
            target = "native codex.exe" if windows else "Codex executable"
            raise RuntimeError(f"Codex was not found. Run npm install -g @openai/codex or set CODEX_BIN to the {target}.")

    command = [str(candidate)]
    if windows and candidate.suffix.lower() in (".cmd", ".bat"):
        command = unwrap_windows_cmd_shim(candidate, subprocess_env)
    _augment_path(subprocess_env, candidate, command, platform)
    return command, subprocess_env, str(candidate)


def popen_platform_kwargs(platform: Optional[str] = None) -> Dict[str, Union[bool, int]]:
    if (platform or sys.platform) == "win32":
        # Python exposes these constants only on Windows.
        return {"creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200) | _no_window()}
    return {"start_new_session": True}


def _no_window() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)


def _descendants(pid: int) -> Dict[int, int]:
    children: Dict[int, List[Tuple[int, int]]] = defaultdict(list)
    try:
        snapshot = subprocess.run(
            ["ps", "-eo", "pid=,ppid=,pgid="], capture_output=True, text=True,
            timeout=1.0, check=True, env={"PATH": os.defpath},
        )
    except (OSError, subprocess.SubprocessError):
        return {}
    for line in snapshot.stdout.splitlines():
        fields = line.split()
        if len(fields) == 3 and all(field.isdecimal() for field in fields):
            child, parent, group = map(int, fields)
            children[parent].append((child, group))
    descendants: Dict[int, int] = {}
    pending = [pid]
    while pending:
        for child, group in children.pop(pending.pop(), ()):
            descendants[child] = group
            pending.append(child)
    return descendants


def _signal_tree(pid: int, descendants: Mapping[int, int], sig: int, root_alive: bool) -> None:
    # A group may contain children that appeared after the snapshot.
    groups = {pid, *descendants.values()} - {0, os.getpgrp()}
    reached = set()
    for group in groups:
        try:
            os.killpg(group, sig)
        except OSError:
            continue
        reached.add(group)
    processes = dict(descendants)
    if root_alive:
        processes[pid] = pid
    for child in processes:
        try:
            if os.getpgid(child) not in reached:
                os.kill(child, sig)
        except OSError:
            pass


def _live_pids(pids: Set[int], timeout: float) -> Set[int]:
    if not pids:
        return set()
    try:
        status = subprocess.run(
            ["ps", "-p", ",".join(map(str, pids)), "-o", "pid=,stat="],
            capture_output=True, text=True, timeout=min(0.5, timeout), env={"PATH": os.defpath},
        )
        if status.returncode in (0, 1) and not status.stderr:
            # An orphan can remain a zombie until its new parent reaps it.
            return {
                int(pid) for pid, state in (line.split(None, 1) for line in status.stdout.splitlines())
                if not state.startswith("Z")
            }
    except (OSError, subprocess.SubprocessError):
        pass
    live = set()
    for pid in pids:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            continue
        except PermissionError:
            pass
        live.add(pid)
    return live


def _wait_for_tree(proc: subprocess.Popen, pids: Set[int], timeout: float) -> Set[int]:
    deadline = time.monotonic() + timeout
    while True:
        root_exited = proc.poll() is not None
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return pids
        pids = _live_pids(pids, remaining)
        if root_exited and not pids:
            return pids
        time.sleep(min(0.05, remaining))


def terminate_process_tree(proc: subprocess.Popen, *, platform: Optional[str] = None) -> None:
    if proc.poll() is not None:
        return
    if (platform or sys.platform) == "win32":
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                timeout=5.0, creationflags=_no_window(),
            )
        except (OSError, subprocess.SubprocessError):
            pass
        if proc.poll() is None:
            try:
                proc.kill()
            except OSError:
                pass
        try:
            proc.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            pass
        return

    descendants = _descendants(proc.pid)
    _signal_tree(proc.pid, descendants, signal.SIGTERM, root_alive=True)
    remaining = _wait_for_tree(proc, set(descendants), 3.0)
    root_alive = proc.poll() is None
    if root_alive or remaining:
        _signal_tree(proc.pid, {pid: descendants[pid] for pid in remaining}, signal.SIGKILL, root_alive)
        _wait_for_tree(proc, remaining, 2.0)
