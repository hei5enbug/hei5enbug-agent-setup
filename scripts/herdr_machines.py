"""The machines added to Herdr as hosts for heavy work: what they are, their memory, and a checked folder on them."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shlex
import subprocess
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit

import herdr_core

MIB = 1024 * 1024
LIST_SECONDS = 5.0
EXEC_SECONDS = 20
SEND_SECONDS = 600
PROBE_BYTES = 64 * 1024
LABEL = "remote-compute"
FOLDER = re.compile(r"/(?:[\w.+@%-]+/)*remote-compute\.[A-Za-z0-9]{6,}")
OPEN_FOLDER = 'cd "$(mktemp -d "${TMPDIR:-/tmp}/remote-compute.XXXXXX")" && pwd -P'
MACHINE_COMMANDS = {
    "darwin": "ioreg -rd1 -c IOPlatformExpertDevice | awk -F'\"' '/IOPlatformUUID/{print $4}'",
    "linux": "cat /etc/machine-id",
    "windows": "(Get-ItemProperty HKLM:\\SOFTWARE\\Microsoft\\Cryptography).MachineGuid",
}
UNIX_READING = f"""case "$(uname -s)" in
Darwin) echo "cpu=$(sysctl -n hw.logicalcpu)"; echo "machine=$({MACHINE_COMMANDS['darwin']})"
  echo "total=$(sysctl -n hw.memsize)"; echo "percent=$(memory_pressure -Q | awk '/free percentage/{{gsub("%", ""); print $NF}}')";;
Linux) echo "cpu=$(getconf _NPROCESSORS_ONLN)"; echo "machine=$({MACHINE_COMMANDS['linux']})"
  echo "kib=$(awk '/MemAvailable/{{print $2}}' /proc/meminfo)";;
esac"""
WINDOWS_READING = (
    '"cpu=$([Environment]::ProcessorCount)"; "kib=$((Get-CimInstance Win32_OperatingSystem).FreePhysicalMemory)"; '
    f'"machine=$({MACHINE_COMMANDS["windows"]})"'
)
CLEAN = """cd "$1" || exit 3
command -v lsof >/dev/null 2>&1 || { echo 'lsof is unavailable'; exit 4; }
users=$(cd / && exec lsof -t +w +D "$1" 2>&1); code=$?; cd /
[ "$code" -le 1 ] || { echo "lsof exited $code"; exit 4; }
[ "$users" = "$$" ] || { echo 'a process still uses it'; exit 4; }
rm -rf "$1" && [ ! -e "$1" ]"""


class MachineFailure(Exception):
    pass


def hc(*arguments: str, data: bytes | None = None, timeout: float = EXEC_SECONDS + 10) -> bytes:
    """What an `hc` command writes. The callers have seen a running core, so the command starts none."""
    try:
        done = subprocess.run(["hc", *arguments], input=data, stdin=subprocess.DEVNULL if data is None else None,
                              capture_output=True, timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise MachineFailure(f"hc {arguments[0]} failed: {error}") from error
    if done.returncode:
        detail = " ".join((done.stderr or done.stdout).decode(errors="replace").split())[-300:]
        raise MachineFailure(f"hc {arguments[0]} exited {done.returncode}: {detail}")
    return done.stdout


def on_machine(name: str, *argv: str, data: bytes | None = None, seconds: int = EXEC_SECONDS) -> bytes:
    """The exact output of a short program on the machine."""
    feed = ["-i"] if data is not None else []
    return hc("exec", "--on", name, "--timeout", str(seconds), *feed, "--", *argv, data=data, timeout=seconds + (10 if seconds >= EXEC_SECONDS else 0.5))


def reading(name: str, seconds: int = EXEC_SECONDS) -> dict:
    """The available memory, the CPU count, and the stable value of a machine, or why they cannot be read. A short limit
    leaves out the second try, which only a Windows machine needs."""
    try:
        try:
            output = on_machine(name, "sh", "-c", UNIX_READING, seconds=seconds)
        except MachineFailure:
            if seconds < EXEC_SECONDS:
                raise
            output = on_machine(name, "powershell", "-NoProfile", "-Command", WINDOWS_READING, seconds=seconds)
    except MachineFailure as error:
        return {"error": str(error)}
    values = dict(line.strip().split("=", 1) for line in output.decode(errors="replace").splitlines() if "=" in line)
    found = {"machine": values["machine"].strip()} if values.get("machine", "").strip() else {}
    if values.get("cpu", "").isdigit():
        found["cpu_count"] = int(values["cpu"])
    if values.get("kib", "").isdigit():
        found["available_mib"] = int(values["kib"]) // 1024
    elif values.get("total", "").isdigit() and values.get("percent", "").isdigit():
        found["available_mib"] = int(values["total"]) * int(values["percent"]) // 100 // MIB
    else:
        found["error"] = "the machine did not report its available memory"
    return found


def machines(timeout: float = LIST_SECONDS) -> list[dict] | None:
    """The rows of `hc machine ls`; empty when no core runs, None when a running core did not answer."""
    if not herdr_core.running():
        return []
    listing = herdr_core.read_json("machine", "ls", timeout=timeout)
    rows = listing.get("machines") if listing else None
    if not isinstance(rows, list):
        return None
    return [row for row in rows if isinstance(row, dict) and all(isinstance(row.get(key), str) and row[key] for key in ("id", "name", "state"))]


def readings(rows: list[dict], seconds: int = EXEC_SECONDS) -> dict[str, dict]:
    with ThreadPoolExecutor(max_workers=8) as pool:
        return dict(zip((row["name"] for row in rows), pool.map(lambda row: reading(row["name"], seconds), rows)))


def usable(rows: list[dict]) -> list[dict]:
    return [row for row in rows if row["state"] not in ("needs_login", "unreachable")]


def address(target: object) -> str | None:
    """The host name or address that ssh connects to for a target, with an alias of the ssh configuration resolved."""
    if not isinstance(target, str) or not re.fullmatch(r"[^\s-]\S*", target):
        return None
    try:
        done = subprocess.run(["ssh", "-G", re.sub(r":\d+$", "", target)], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              timeout=LIST_SECONDS, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return next((line.split(None, 1)[1].casefold() for line in done.stdout.splitlines() if line.startswith("hostname ")), None)


def orca_addresses(hosts: list[dict]) -> dict[str, list[str]]:
    """The addresses of Orca's hosts: the endpoints of a paired server, and the ssh host name of an SSH host."""
    found = {host["id"]: [value] for host in hosts if host["kind"] == "ssh" and (value := address(host["name"]))}
    if any(host["kind"] == "environment" for host in hosts):
        try:
            done = subprocess.run(["orca", "environment", "list", "--json"], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                  timeout=LIST_SECONDS, check=False)
            rows = json.loads(done.stdout)["result"]["environments"]
            for row in rows:
                hosts_of = [urlsplit(item["endpoint"]).hostname for item in row["endpoints"]]
                found[row["id"]] = [name for name in hosts_of if name]
        except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError):
            pass
    return found


def extend(discovery: dict) -> dict:
    """Orca's discovery result with the machines of a running Herdr core; the same object when no core runs."""
    rows = machines()
    if rows == []:
        return discovery
    if rows is None:
        return {**discovery, "herdr_error": "hc machine ls gave no list"}
    import session_app

    ready = usable(rows)
    found = readings(ready)
    unreachable = {row["name"]: {"error": f"Herdr reports {row['state']}"} for row in rows if row["state"] == "unreachable"}
    listed = [row for row in rows if row["state"] != "needs_login"]
    extra = [{"kind": "herdr", "id": f"herdr:{row['id']}", "name": row["name"], "selector": f"--on {row['name']}",
              "connected": row["state"] == "connected"} for row in listed]
    result = {
        **discovery, "hosts": [*discovery["hosts"], *extra],
        "herdr_memory": {host["id"]: {**found, **unreachable}[host["name"]] for host in extra},
        "needs_login": [{"name": row["name"], "command": f"hc machine login {shlex.quote(row['name'])}"} for row in rows if row["state"] == "needs_login"],
    }
    if discovery["hosts"] and extra:
        direct = {f"herdr:{row['id']}": [value] for row in listed if not row.get("via") and (value := address(row.get("target")))}
        result.update(addresses={**orca_addresses(discovery["hosts"]), **direct}, machine_commands=MACHINE_COMMANDS,
                      session_app=session_app.current() or "orca")
    return result


def with_room(threshold: int, seconds: int) -> list[tuple[str, int]]:
    """The connected machines with at least this much available memory in MiB, most first."""
    rows = [row for row in machines(timeout=seconds / 2) or [] if row["state"] == "connected"]
    found = [(name, item["available_mib"]) for name, item in readings(rows, seconds).items() if item.get("available_mib", -1) >= threshold]
    return sorted(found, key=lambda item: (-item[1], item[0]))


def open_folder(name: str) -> dict:
    """A new temporary folder on the machine, kept only when a probe file comes back from it unchanged."""
    if not herdr_core.running():
        return {"blocker": "no Herdr core runs"}
    folder = None
    try:
        folder = on_machine(name, "sh", "-c", OPEN_FOLDER).decode().strip()
        if not FOLDER.fullmatch(folder):
            raise MachineFailure("the machine gave no temporary folder")
        content = os.urandom(PROBE_BYTES)
        hc("file", "write", "--on", name, f"{folder}/probe", data=content)
        if hashlib.sha256(on_machine(name, "cat", f"{folder}/probe")).digest() != hashlib.sha256(content).digest():
            raise MachineFailure("the probe file came back with another checksum")
        on_machine(name, "rm", f"{folder}/probe")
    except MachineFailure as error:
        left = clean(name, folder) if folder and FOLDER.fullmatch(folder) else {}
        return {"blocker": str(error), **({"cleanup": left} if left else {})}
    machine = shlex.quote(name)
    return {"workspace": folder, "run": f"hc run --bg --on {machine} --cwd {folder} --label {run_label(folder)}", "file_channel": {
        "to_host": f"hc file write --on {machine} {folder}/<name> < <local file>",
        "from_host": f"hc exec --on {machine} cat {folder}/<name> > <local file>",
    }}


def inside(path: object, folder: str) -> bool:
    return isinstance(path, str) and (path == folder or path.startswith(folder + "/"))


def run_label(folder: str) -> str:
    """The label that marks a terminal as one this run started in the folder."""
    return f"{LABEL}={os.path.basename(folder)}"


def labeled(address: str, folder: str) -> bool:
    shown = herdr_core.read_json("get", address, timeout=LIST_SECONDS)
    labels = shown.get("labels") if shown else None
    return isinstance(labels, dict) and labels.get(LABEL) == os.path.basename(folder)


def clean(name: str, folder: str) -> dict:
    """Remove the finished terminals that this run started in a folder of `open_folder`, which its label proves, then the
    folder. A running terminal or another process there keeps both; nothing else on the machine is touched."""
    if not FOLDER.fullmatch(folder):
        raise ValueError("only a folder that `probe` opened can be cleaned")
    if not herdr_core.running():
        return {"kept": folder, "reason": "no Herdr core runs"}
    listing = herdr_core.read_json("ls", "--all", timeout=LIST_SECONDS)
    if listing is None or not isinstance(listing.get("terminals"), list):
        return {"kept": folder, "reason": "Herdr did not list its terminals"}
    there = [item for item in listing["terminals"] if str(item.get("address", "")).startswith(f"{name}/") and inside(item.get("cwd"), folder)]
    if live := [item["address"] for item in there if item.get("state") != "finished"]:
        return {"kept": folder, "reason": f"still running: {', '.join(live)}"}
    own = [item for item in there if labeled(item["address"], folder)]
    try:
        for item in own:
            hc("rm", item["address"])
        done = json.loads(hc("exec", "--on", name, "--json", "--", "sh", "-c", CLEAN, "sh", folder))
    except (MachineFailure, ValueError) as error:
        return {"kept": folder, "reason": str(error)}
    said = base64.b64decode(done.get("stdout") or "").decode(errors="replace").strip()
    if done.get("code"):
        return {"kept": folder, "reason": said or f"the removal exited {done['code']}", "terminals": [item["address"] for item in own]}
    return {"removed": folder, "terminals": [item["address"] for item in own]}
