"""Check memory and place a batch of heavy commands."""

from __future__ import annotations

import argparse
import json
import os
import stat
import subprocess
import sys
import tarfile
from contextlib import ExitStack, contextmanager
from pathlib import Path

import herdr_machines
import machine_load
import parallel_limit
from guard_paths import _protected_path

HEAVY_KINDS = {"build", "test", "data", "agent"}
WORK_STATES = {"pending", "running", "killed"}
ORCA_DISCOVERY_TIMEOUT_SECONDS = 15
MIB = 1024 * 1024


def local_resources() -> dict:
    counters = machine_load.override_counters()
    fraction = counters.memory_available_fraction if counters else machine_load.read_memory_fraction()
    return {
        "available_mib": parallel_limit.read_available_mb(fraction),
        "cpu_count": counters.cpu_count if counters else machine_load.read_cpu_count(),
        "pressure": parallel_limit.memory_pressure_level(),
    }


def orca_result(*command: str) -> dict:
    label = "orca " + " ".join(command[:2])
    try:
        completed = subprocess.run(
            ["orca", *command, "--json"], capture_output=True, encoding="utf-8", errors="replace",
            timeout=ORCA_DISCOVERY_TIMEOUT_SECONDS, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ValueError(f"{label} failed ({error})") from error
    try:
        reply = json.loads(completed.stdout)
    except ValueError:
        reply = None
    envelope = reply if isinstance(reply, dict) else {}
    if completed.returncode or envelope.get("ok") is False:
        error = envelope.get("error")
        detail = error.get("message") if isinstance(error, dict) else error
        detail = " ".join(str(detail or completed.stderr).split())[-500:]
        if not detail and completed.returncode:
            detail = f"exit status {completed.returncode}"
        raise ValueError(f"{label} failed" + (f" ({detail})" if detail else ""))
    if not isinstance(reply, dict):
        raise ValueError(f"{label} returned invalid JSON")
    result = envelope.get("result")
    if not isinstance(result, dict):
        raise ValueError(f"{label} returned no result")
    return result


def paired_memory(host_id: str) -> dict:
    try:
        host = orca_result("diagnostics", "memory", "--environment", host_id).get("host")
        available = host.get("availableMemory") if isinstance(host, dict) else None
        if type(available) is not int or available < 0:
            raise ValueError("orca diagnostics memory returned invalid result.host.availableMemory")
    except ValueError as error:
        return {"error": str(error)}
    return {"available_mib": available // MIB}


def discover_hosts() -> dict:
    """Orca's hosts, and the machines of a Herdr core that already runs. A failure of one app does not hide the other."""
    return herdr_machines.extend(orca_hosts())


def orca_hosts() -> dict:
    try:
        rows = orca_result("host", "list").get("hosts")
        if not isinstance(rows, list) or any(
            not isinstance(row, dict) or not row.get("kind") for row in rows
        ):
            raise ValueError("orca host list returned invalid result.hosts")
        hosts = [row for row in rows if row["kind"] != "local"]
        if any(not isinstance(host.get(key), str) or not host[key] for host in hosts for key in ("kind", "id", "name")):
            raise ValueError("orca host list returned an invalid remote host row")
    except ValueError as error:
        return {"hosts": [], "paired_memory": {}, "ssh_needing_readings": [], "error": str(error)}
    return {
        "hosts": hosts,
        "paired_memory": {host["id"]: paired_memory(host["id"]) for host in hosts if host["kind"] == "environment"},
        "ssh_needing_readings": [host["id"] for host in hosts if host["kind"] == "ssh"],
    }


def check(request: dict, local: dict) -> dict:
    runs = []
    names = set()
    for work in request["work"]:
        name = work["name"]
        if not name or name in names or work["kind"] not in HEAVY_KINDS:
            raise ValueError("heavy work needs unique names and a kind of build, test, data, or agent")
        state = work.get("state", "pending")
        if state not in WORK_STATES:
            raise ValueError("work state must be pending, running, or killed")
        names.add(name)
        placement = work.get("placement", request.get("placement"))
        if state == "killed" and placement == "local":
            placement = None
        runs.append({
            **work, "state": state, "placement": placement,
            "estimated_mib": parallel_limit.run_memory_mib(work["cwd"]),
        })
    peak = sum(run["estimated_mib"] for run in runs
               if run["state"] == "pending" and run["placement"] in (None, "local"))
    available = local["available_mib"]
    shortfall = None if available is None else max(0, peak - available)
    auto = [run for run in runs if run["kind"] != "agent" and not run["placement"]]
    if not runs:
        reason = "no heavy work"
    elif not auto:
        reason = ("the user named placements for the submitted work" if all(run["placement"] for run in runs)
                  else "coding agent sessions use the local launch guard")
    elif any(run["state"] == "killed" for run in auto) or shortfall or pressured(local):
        reason = None
    elif available is None:
        reason = "local available memory could not be read"
    else:
        reason = "normal memory pressure and no shortfall"
    return {
        "local": {**local, "estimated_peak_mib": peak, "shortfall_mib": shortfall},
        "work": runs,
        "asked": request.get("asked", False),
        "running_jobs": list(dict.fromkeys([
            *request.get("running_jobs", []), *(run["name"] for run in runs if run["state"] == "running"),
        ])),
        "probe_hosts": reason is None,
        **({"reason": reason} if reason is not None else {"discovery": discover_hosts()}),
    }


def pressured(local: dict) -> bool:
    return (local["pressure"] or 0) >= parallel_limit.PRESSURE_WARNING


def host_selector(host: dict) -> tuple[str, str]:
    flag, _, value = host["selector"].partition(" ")
    value = value.strip()
    if host["kind"] == "environment" and flag == "--environment" and value:
        return flag, value
    if host["kind"] == "ssh" and flag == "--host" and value.startswith("ssh:") and len(value) > 4:
        return flag, value
    if host["kind"] == "herdr" and flag == "--on" and value:
        return flag, value
    raise ValueError("expected a remote selector from Orca host list")


def route(host: dict, command: list[str]) -> list[str]:
    """Add the selected host's routing arguments to a JSON Orca command."""
    if any(arg.partition("=")[0] in {"--environment", "--host", "--pairing-code", "--json"} for arg in command):
        raise ValueError("pass Orca command arguments without routing or output flags")
    flag, value = host_selector(host)
    if host["kind"] == "herdr":
        raise ValueError("a Herdr host takes `hc` commands with `--on`, not Orca commands")
    if flag == "--environment":
        return ["orca", *command, flag, value, "--json"]
    operation = command[:2]
    if operation in (["project", "setups"], ["worktree", "create"]):
        return ["orca", *command, flag, value, "--environment", "local", "--json"]
    if operation == ["worktree", "ps"]:
        return ["orca", *command, "--environment", "local", "--json"]
    target = "--terminal" if operation in (
        ["terminal", "read"], ["terminal", "send"], ["terminal", "wait"], ["terminal", "close"],
    ) else "--worktree"
    if target not in command or command.index(target) == len(command) - 1:
        raise ValueError(f"SSH routing requires {target} and its exact value")
    if command[command.index(target) + 1] in {"", "active", "current"}:
        raise ValueError("SSH routing requires an exact remote workspace selector or terminal handle")
    return ["orca", *command, "--environment", "local", "--json"]


def blocked_reason(work: dict, evidence: dict, kind: str) -> str | None:
    if evidence.get("blocker"):
        return evidence["blocker"]
    files = work.get("extra_files", [])
    if not evidence.get("file_channel"):
        if files:
            return f"no confirmed file channel for {', '.join(files)}"
        if not work["repository"] or work["state"] == "running":
            return "no confirmed file channel for the inputs and saved results"
    if not evidence:
        return "requirements on this host are unconfirmed"
    if work["repository"] and evidence.get("commit") not in {"fetchable", "push"}:
        return "the required commit has no confirmed route to this host"
    if evidence.get("protected_values_ready") is not True:
        return "required protected values on this host are unconfirmed"
    if not evidence.get("workspace") and kind != "herdr":
        return "no confirmed execution workspace"
    return None


def discovered_state(host: dict, available: int | None, error: str | None) -> str:
    if host["kind"] in ("environment", "herdr"):
        if available is not None:
            return f"reachable with {available} MiB available"
        return f"reachability unconfirmed: {error or 'available memory could not be confirmed'}"
    connected = host.get("connected")
    if type(connected) is bool:
        state = f"Orca reports connected: {json.dumps(connected)}"
    else:
        state = "Orca did not report connected"
    memory = f"{available} MiB available" if available is not None else "available memory could not be confirmed"
    return f"{memory}; {state}"


def same_machine(first: dict, second: dict, addresses: dict) -> bool:
    """Whether two rows are one machine: by the stable value read on both, else by a shared address."""
    if first["machine"] and second["machine"]:
        return first["machine"] == second["machine"]
    return bool(set(addresses.get(first["host"]["id"], ())) & set(addresses.get(second["host"]["id"], ())))


def merged(options: list[dict], addresses: dict, app: str | None) -> list[dict]:
    """One option per machine. A machine that both apps list keeps the row whose app has evidence for the work, else the
    row of the app the session runs in, and its memory is reserved once for both rows."""
    herdr = [option for option in options if option["host"]["kind"] == "herdr"]
    result = [option for option in options if option["host"]["kind"] != "herdr"]
    for option in herdr:
        other = next((row for row in result if row["host"]["kind"] != "herdr" and same_machine(row, option, addresses)), None)
        if other is None:
            result.append(option)
            continue
        first, second = (option, other) if app == "herdr" else (other, option)
        if not first["reading"].get("work") and second["reading"].get("work"):
            first, second = second, first
        available = first["available_mib"] if first["available_mib"] is not None else second["available_mib"]
        reserved = sum(row["available_mib"] - row["remaining"] for row in (first, second) if row["available_mib"] is not None)
        result[result.index(other)] = {
            **first, "available_mib": available, "remaining": None if available is None else available - reserved,
            "names": first["names"] | second["names"], "state": f"{first['state']}; the same machine as {second['host']['name']}",
        }
    return result


def remote_hosts(discovery: dict, readings: dict, reserved: dict) -> list[dict]:
    options = []
    for host in discovery.get("hosts", []):
        try:
            host_selector(host)
            routable = True
        except (AttributeError, KeyError, ValueError):
            routable = False
        reading = readings.get(host["id"], {})
        probe = discovery["paired_memory"].get(host["id"]) or discovery.get("herdr_memory", {}).get(host["id"], {})
        available = reading.get("available_mib") if host["kind"] == "ssh" else probe.get("available_mib")
        if type(available) is not int:
            available = None
        options.append({
            "host": host, "reading": reading, "available_mib": available,
            "remaining": None if available is None else available - reserved.get(host["id"], 0),
            "state": discovered_state(host, available, probe.get("error")), "routable": routable,
            "machine": reading.get("machine") or probe.get("machine"), "names": {host["id"], host["name"]},
        })
    options = merged(options, discovery.get("addresses", {}), discovery.get("session_app"))
    return sorted(options, key=lambda option: option["host"]["name"])


def local_blocker(work: dict, local: dict, remaining: int | None) -> str | None:
    if work["state"] == "killed":
        return "the command was killed externally and cannot restart locally"
    if pressured(local):
        return "local memory pressure is at warning or above"
    if work["state"] == "running":
        shortfall = local["shortfall_mib"]
        return f"the local batch needs {shortfall} MiB more memory" if shortfall else None
    if remaining is None:
        return "local available memory could not be confirmed"
    if remaining < work["estimated_mib"]:
        return f"{remaining} MiB remains, below the {work['estimated_mib']} MiB estimate"
    return None


def remote_candidates(work: dict, hosts: list[dict]) -> tuple[list, list, list]:
    ready, approvals, statuses = [], [], []
    for option in hosts:
        host = option["host"]
        evidence = option["reading"].get("work", {}).get(work["name"], {})
        remaining = option["remaining"]
        details = [option["state"]]
        approval = evidence.get("approval")
        if not approval and evidence.get("commit") == "push":
            approval = "push the required commit"
        if not option["routable"]:
            details.append("no confirmed Orca route for this host")
        elif remaining is not None:
            if remaining < work["estimated_mib"]:
                details.append(f"{remaining} MiB remains, below the {work['estimated_mib']} MiB estimate")
            elif reason := blocked_reason(work, evidence, host["kind"]):
                details.append(reason)
            elif approval:
                approvals.append((option, approval))
                details.append(f"approval required to {approval}")
            else:
                ready.append((option, evidence))
        if (blocker := evidence.get("blocker")) and blocker not in details:
            details.append(blocker)
        statuses.append({"host": host["name"], "reason": "; ".join(details)})
    return ready, approvals, statuses


def placement_line(work: dict, local: dict, option: dict, reason: str) -> str:
    local_mib = local["available_mib"]
    available = f"{local_mib} MiB" if local_mib is not None else "unknown"
    host = option["host"]["name"]
    remote_mib = option["available_mib"]
    action = "continues" if work["state"] == "running" else "runs"
    return f"{work['name']} {action} on {host} ({reason}, local {available} available, {host} {remote_mib} MiB available)"


def offer(plan: dict, readings: dict, parallel: dict | None = None, *, reserved: dict | None = None) -> dict:
    local = plan["local"]
    local_remaining = local["available_mib"]
    discovery = plan.get("discovery", {"error": "host discovery result is missing"})
    remote = remote_hosts(discovery, readings, reserved or {}) if plan["probe_hosts"] else []
    for work in plan["work"]:
        if local_remaining is not None and work["state"] == "pending" and (
            work["placement"] == "local" or work["kind"] == "agent" and not work["placement"]
        ):
            local_remaining -= work["estimated_mib"]
        for option in remote:
            if work["placement"] in option["names"] and type(option["remaining"]) is int:
                option["remaining"] -= work["estimated_mib"]
    selected, blocked_work, decisions = [], [], []
    for work in plan["work"]:
        name, memory = work["name"], work["estimated_mib"]
        running = work["state"] == "running"
        if work["placement"] or work["kind"] == "agent":
            placement = work["placement"] or "local"
            selection = {"name": name, "placement": placement,
                         "reason": "user placement" if work["placement"] else "local launch guard"}
            if placement == "local" and running:
                selection["action"] = "keep_running"
            selected.append(selection)
            continue
        reason = local_blocker(work, local, local_remaining)
        ready, approvals, statuses = remote_candidates(work, remote)
        best, evidence = max(ready, key=lambda candidate: candidate[0]["remaining"], default=(None, None))
        if reason is None and (running or best is None or local_remaining >= best["remaining"]):
            selected.append({"name": name, "placement": "local", "reason": "local memory has room",
                             "action": "keep_running" if running else "run"})
            if not running:
                local_remaining -= memory
            continue
        causes = [{"host": "local", "reason": reason}, *statuses]
        if best is not None:
            if running and work.get("finished_results_saved") is not True:
                decisions.append({
                    "name": name, "kind": "stop_running", "host": best["host"]["name"],
                    "reason": "the running process may hold unsaved results",
                    "blocked": causes,
                    "options": [{"action": "stop_and_move"}, {"action": "keep_running"}],
                })
                continue
            best["remaining"] -= memory
            selected.append({
                "name": name, "placement": best["host"]["name"], "host": best["host"],
                "workspace": evidence.get("workspace"), "file_channel": evidence.get("file_channel"),
                "preparation": evidence.get("preparation", []),
                "action": "move_unfinished" if running else "run",
                "line": placement_line(work, local, best, reason or "more memory remains on this host"),
            })
            continue
        if not remote and plan["probe_hosts"]:
            errors = [discovery[key] for key in ("error", "herdr_error") if discovery.get(key)]
            causes.append({"host": "remote", "reason": "; ".join(errors) or "no remote host is listed"})
        details = "; ".join(f"{cause['host']}: {cause['reason']}" for cause in causes)
        killed = work["state"] == "killed"
        if killed:
            line = f"{name} did not finish ({details})"
        elif running:
            line = f"{name} is still running locally ({details})"
        else:
            line = f"{name}: {details}"
        blocked_work.append({"name": name, "reasons": causes, "line": line})
        if approvals:
            option, approval = max(approvals, key=lambda candidate: candidate[0]["remaining"])
            decisions.append({
                "name": name, "kind": "approval", "host": option["host"]["name"], "reason": approval,
                "options": [{"action": "approve"}, {"action": "decline"}], "blocked": causes,
            })
        elif work["state"] == "pending":
            waiting = [{"action": "wait", "job": job} for job in plan["running_jobs"]]
            decisions.append({
                "name": name, "kind": "placement", "blocked": causes,
                "options": [{"action": "run_locally"}, *(waiting or [{"action": "skip"}])],
            })
    return {
        "placements": selected, "blocked": blocked_work, "question": decisions or None,
        "parallel_question": None if plan["asked"] else parallel,
    }


@contextmanager
def open_source(root: Path, relative: Path):
    directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    with ExitStack() as stack:
        directory = os.open(root, directory_flags)
        stack.callback(os.close, directory)
        for part in relative.parts[:-1]:
            directory = os.open(part, directory_flags, dir_fd=directory)
            stack.callback(os.close, directory)
        file_flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        with os.fdopen(os.open(relative.name, file_flags, dir_fd=directory), "rb") as content:
            metadata = os.fstat(content.fileno())
            if not stat.S_ISREG(metadata.st_mode):
                raise ValueError(f"archive input must be a regular file: {relative}")
            yield content, metadata


def add_archive_member(archive: tarfile.TarFile, root: Path, relative: Path,
                       skipped_hard_links: list[str] | None) -> None:
    with open_source(root, relative) as (content, metadata):
        if skipped_hard_links is not None and metadata.st_nlink > 1:
            skipped_hard_links.append(relative.as_posix())
            return
        member = tarfile.TarInfo(relative.as_posix())
        member.size = metadata.st_size
        member.mode = stat.S_IMODE(metadata.st_mode) & 0o777
        archive.addfile(member, content)


def archive_inputs(root: Path, files: list[str], output: Path, skipped_hard_links: list[str] | None = None) -> dict:
    root = root.resolve(strict=True)
    if not files:
        raise ValueError("list each required input or saved result once")
    sources = []
    for name in files:
        relative = Path(name)
        source = root / relative
        if (relative.is_absolute() or ".." in relative.parts or ".git" in relative.parts
                or source.resolve(strict=True) != source or _protected_path(source, root)):
            raise ValueError(f"unsafe archive input: {name}")
        if not source.is_file():
            raise ValueError(f"archive input must be a regular file: {name}")
        sources.append(relative)
    if len(set(sources)) != len(sources):
        raise ValueError("list each required input or saved result once")
    fd = os.open(output, os.O_EXCL | os.O_CREAT | os.O_WRONLY, 0o600)
    try:
        with os.fdopen(fd, "wb") as stream, tarfile.open(fileobj=stream, mode="w:gz") as archive:
            for relative in sources:
                add_archive_member(archive, root, relative, skipped_hard_links)
    except BaseException:
        output.unlink(missing_ok=True)
        raise
    return {"archive": str(output)}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("check", "offer", "route", "probe", "clean", "archive"))
    args = parser.parse_args()
    try:
        data = json.load(sys.stdin)
        if args.action == "check":
            result = check(data, local_resources())
        elif args.action == "offer":
            result = offer(data["check"], data.get("readings", {}), data.get("parallel"))
        elif args.action == "route":
            result = route(data["host"], data["command"])
        elif args.action == "probe":
            result = herdr_machines.open_folder(data["machine"])
        elif args.action == "clean":
            result = herdr_machines.clean(data["machine"], data["workspace"])
        else:
            result = archive_inputs(Path(data["cwd"]), data["files"], Path(data["archive"]))
    except (KeyError, OSError, TypeError, ValueError) as error:
        parser.error(f"invalid input: {error}")
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
