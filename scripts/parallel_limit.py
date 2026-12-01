"""Memory guidance and shared state for user-chosen parallel limits."""

from __future__ import annotations

import fcntl
import json
import os
import subprocess
import sys
import time
import tomllib
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import NamedTuple

import machine_load
import plugin_toggles
import session_memory
from approval_state_store import _write, session_key, state_dir as approval_state_dir

ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / "config" / "parallel-limit.json"
REMOTE_COMPUTE_REFERENCE = ROOT / "instructions" / "remote-compute.md"
DEFAULT_SESSION_MIN_MB = 2048
UNKNOWN_MEMORY_RUNS = 6
RUN_MEMORY_MIB = 512
JVM_RUN_MEMORY_MIB = 1536
RUN_MEMORY_KEY = "run_memory_mib"
JVM_RUN_MEMORY_KEY = "jvm_run_memory_mib"
JVM_BUILD_FILES = ("build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts", "pom.xml")
PRESSURE_WARNING = 2
PRESSURE_CRITICAL = 4
CLAUDE_SUBAGENT_LIMIT_ENV = "CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS"
CLAUDE_SUBAGENT_LIMIT_DEFAULT = 20
CODEX_LIMIT_KEYS = ("max_concurrent_threads_per_session", "max_threads")
MAX_UNVERIFIED_RUN_SECONDS = 2700
SHELLS = frozenset({"sh", "bash", "zsh", "dash"})
PS_TIMEOUT_SECONDS = 1


class MemoryGuidance(NamedTuple):
    runs: int
    reason: str
    counters: machine_load.Counters
    available_mib: int | None
    pressure: int | None


def memory_threshold_mb() -> int:
    value = plugin_toggles.option_value("session_memory_min_mb")
    if value in plugin_toggles.OFF_VALUES:
        return 0
    return int(value) if value.isascii() and value.isdigit() else DEFAULT_SESSION_MIN_MB


def memory_recommendation(
    available_mib: int | None,
    memory_fraction: float | None,
    run_memory_mib: int = RUN_MEMORY_MIB,
    pressure: int | None = None,
) -> tuple[int, str]:
    if pressure == PRESSURE_CRITICAL:
        return 1, "critical memory pressure"
    if memory_fraction is not None and memory_fraction < machine_load.MEMORY_FRACTION:
        return 1, f"{memory_fraction:.1%} of memory available"
    if available_mib is None:
        runs, reason = UNKNOWN_MEMORY_RUNS, "available memory could not be read"
    else:
        runs = available_mib // run_memory_mib
        reason = f"{available_mib} MiB available, estimated {run_memory_mib} MiB per run"
    if pressure == PRESSURE_WARNING:
        return max(1, runs // 2), f"{reason}, memory pressure warning"
    return max(1, runs), reason


def git_top_level(start: Path) -> Path | None:
    """The nearest folder, from `start` upward, that holds `.git` as a folder or a file."""
    for folder in (start, *start.parents):
        if (folder / ".git").exists():
            return folder
    return None


def has_file(path: Path) -> bool:
    """Whether the path is a file; an entry that cannot be inspected counts as absent."""
    try:
        return path.is_file()
    except OSError:
        return False


def is_jvm_workspace(cwd: str) -> bool:
    """Whether the folder itself or its Git top level holds a Gradle or Maven build file."""
    try:
        start = Path(cwd).resolve()
    except (OSError, RuntimeError):
        return False
    top = git_top_level(start)
    folders = (start,) if top is None or top == start else (start, top)
    return any(has_file(folder / name) for folder in folders for name in JVM_BUILD_FILES)


def configured_estimate(key: str, default: int) -> int:
    """A per-run memory estimate in MiB from the shipped file; a missing, non-integer, or non-positive one gives `default`."""
    try:
        value = json.loads(CONFIG_PATH.read_text(encoding="utf-8")).get(key)
    except (OSError, ValueError, AttributeError):
        return default
    return value if type(value) is int and value > 0 else default


def run_memory_mib(cwd: str) -> int:
    """One run's estimated memory in MiB, by the kind of workspace the launch starts in."""
    if is_jvm_workspace(cwd):
        return configured_estimate(JVM_RUN_MEMORY_KEY, JVM_RUN_MEMORY_MIB)
    return configured_estimate(RUN_MEMORY_KEY, RUN_MEMORY_MIB)


def codex_host_limit(home: Path) -> int | None:
    try:
        agents = tomllib.loads((home / "config.toml").read_text(encoding="utf-8")).get("agents")
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return None
    for key in CODEX_LIMIT_KEYS:
        value = agents.get(key) if isinstance(agents, dict) else None
        if type(value) is int and value > 0:
            return value
    return None


def host_limit(host: str) -> int | None:
    """The host's own concurrency limit when it is known: Claude Code's documented default or its variable, a Codex setting."""
    if host == "codex":
        return codex_host_limit(Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex"))
    text = os.environ.get(CLAUDE_SUBAGENT_LIMIT_ENV, "").strip()
    return int(text) if text.isdigit() and int(text) > 0 else CLAUDE_SUBAGENT_LIMIT_DEFAULT


def darwin_sysctl(name: bytes, kind: type) -> int | None:
    """One integer sysctl value on macOS through sysctlbyname, without starting a process."""
    try:
        import ctypes

        value = kind(0)
        size = ctypes.c_size_t(ctypes.sizeof(value))
        if ctypes.CDLL(None).sysctlbyname(name, ctypes.byref(value), ctypes.byref(size), None, 0) == 0:
            return value.value
    except (OSError, ValueError, AttributeError):
        return None
    return None


def darwin_memory_bytes() -> int | None:
    """Physical memory on macOS."""
    import ctypes

    return darwin_sysctl(b"hw.memsize", ctypes.c_uint64)


def memory_pressure_level() -> int | None:
    """The macOS memory pressure level (1 normal, 2 warning, 4 critical), or None elsewhere or when unreadable."""
    if sys.platform != "darwin":
        return None
    import ctypes

    return darwin_sysctl(b"kern.memorystatus_vm_pressure_level", ctypes.c_int32)


def read_available_mb(fraction: float | None) -> int | None:
    """Available memory in MB without starting a process: the test override, /proc/meminfo, or the macOS free share of physical memory."""
    override = os.environ.get(session_memory.TEST_OVERRIDE)
    if override is not None:
        return int(override) if override.isdigit() else None
    try:
        if sys.platform.startswith("linux"):
            with open("/proc/meminfo", encoding="utf-8") as handle:
                return session_memory.parse_meminfo(handle.read())
    except OSError:
        return None
    total = darwin_memory_bytes() if sys.platform == "darwin" else None
    return int(total * fraction) // session_memory.MEBIBYTE if total and fraction is not None else None


def measure_memory_guidance(cwd: str) -> MemoryGuidance:
    counters = machine_load.system_counters(cwd)
    available = read_available_mb(counters.memory_available_fraction)
    pressure = memory_pressure_level()
    runs, reason = memory_recommendation(
        available, counters.memory_available_fraction, run_memory_mib(cwd), pressure,
    )
    return MemoryGuidance(runs, reason, counters, available, pressure)


def memory_guidance(cwd: str = ".") -> tuple[int, str, machine_load.Counters]:
    reading = measure_memory_guidance(cwd)
    return reading.runs, reading.reason, reading.counters


def state_dir() -> Path:
    return approval_state_dir().parent / "runs"


def pid_alive(pid: object) -> bool:
    if type(pid) is not int or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def process_field(pid: int, field: str) -> str:
    try:
        result = subprocess.run(
            ["ps", "-o", f"{field}=", "-p", str(pid)], capture_output=True, text=True, timeout=PS_TIMEOUT_SECONDS, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return result.stdout.strip()


def host_pid() -> int:
    """The process that stands for a launch: this hook's parent, or that parent's parent when it is only a shell."""
    parent = os.getppid()
    name = os.path.basename(process_field(parent, "comm"))
    if name not in SHELLS:
        return parent
    grand = process_field(parent, "ppid")
    return int(grand) if grand.isdigit() and int(grand) > 1 else parent


def process_start_identity(pid: int) -> str:
    """Identify a process instance without launching ps on Linux or macOS."""
    try:
        if sys.platform.startswith("linux"):
            stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
            ticks = stat[stat.rindex(")") + 2:].split()[19]
            boot = Path("/proc/sys/kernel/random/boot_id").read_text(encoding="utf-8").strip()
            return f"{boot}:{ticks}"
        if sys.platform == "darwin":
            import ctypes

            buffer = ctypes.create_string_buffer(136)
            size = ctypes.CDLL("/usr/lib/libproc.dylib").proc_pidinfo(pid, 3, 0, buffer, len(buffer))
            if size == len(buffer):
                return buffer.raw[120:].hex()
    except (OSError, UnicodeError, ValueError, IndexError, AttributeError):
        pass
    return process_field(pid, "lstart")


@contextmanager
def locked():
    directory = state_dir()
    directory.mkdir(parents=True, exist_ok=True)
    with open(directory / ".lock", "a", encoding="utf-8") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield directory / "running.json"
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def request_path(path: Path, session: str) -> Path:
    return path.with_name(f"choice-{session.replace(':', '-', 1)}.json")


def read_request(path: Path) -> tuple[str | None, int | None]:
    """Read the prompt identifier and choice while holding the shared lock. Zero means unlimited."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None, None
    if not isinstance(data, dict):
        return None, None
    prompt = data.get("prompt")
    limit = data.get("limit")
    return prompt if isinstance(prompt, str) else None, limit if type(limit) is int and limit >= 0 else None


def start_request(path: Path, session: str) -> None:
    """Rotate the prompt identifier and clear the choice while holding the shared lock."""
    _write(request_path(path, session), {"prompt": uuid.uuid4().hex})


def choose(session: str, limit: int) -> None:
    """Record a positive limit or zero for unlimited runs."""
    with locked() as path:
        choice_path = request_path(path, session)
        prompt, _ = read_request(choice_path)
        _write(choice_path, {"prompt": prompt, "limit": limit})


def read_entries(path: Path) -> list[dict]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    entries = data.get("entries") if isinstance(data, dict) else None
    return [
        entry for entry in entries or []
        if isinstance(entry, dict) and isinstance(entry.get("id"), str) and isinstance(entry.get("session"), str)
        and type(entry.get("started")) in (int, float)
    ]


def write_entries(path: Path, entries: list[dict]) -> None:
    _write(path, {"entries": entries})


def live_entries(entries: list[dict], now: float, alive=pid_alive) -> list[dict]:
    """Keep live owners and expire old entries when the original process can no longer be verified."""
    live = []
    starts = {}
    for entry in entries:
        pid = entry.get("pid")
        if not alive(pid):
            continue
        if now - entry["started"] > MAX_UNVERIFIED_RUN_SECONDS:
            if not entry.get("owner_start"):
                continue
            if pid not in starts:
                starts[pid] = process_start_identity(pid)
            if starts[pid] != entry["owner_start"]:
                continue
        live.append(entry)
    return live


def add_entry(entries: list[dict], entry: dict) -> list[dict]:
    return [*[item for item in entries if item["id"] != entry["id"]], entry]


def now() -> float:
    return time.time()


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Print the current memory recommendation or record a parallel choice.")
    parser.add_argument("--host", choices=("claude", "codex"), default="claude")
    commands = parser.add_subparsers(dest="command")
    choose_parser = commands.add_parser("choose", help="record the user's choice for this request")
    choose_parser.add_argument("--session", metavar="HOST:SESSION")
    choice = choose_parser.add_mutually_exclusive_group(required=True)
    choice.add_argument("--limit", type=int)
    choice.add_argument("--unlimited", action="store_true")
    args = parser.parse_args(argv)
    if args.command is None:
        print(memory_guidance()[0])
        return 0
    session_text = args.session
    if session_text is None:
        from role_runner_child import parent_session

        session_text = parent_session(os.environ) or ""
    host, _, session = session_text.partition(":")
    if host not in ("claude", "codex") or session_key(session) is None:
        choose_parser.error("--session must identify a claude or codex session as HOST:SESSION")
    if args.limit is not None and args.limit < 1:
        choose_parser.error("--limit must be a positive integer")
    choose(session_text, 0 if args.unlimited else args.limit)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
