"""Check a heavy-work peak and assemble one placement and parallelism decision."""

from __future__ import annotations

import argparse
import json
import sys

import machine_load
import parallel_limit

HEAVY_KINDS = {"build", "test", "data", "agent"}


def local_resources() -> dict:
    counters = machine_load.override_counters()
    fraction = counters.memory_available_fraction if counters else machine_load.read_memory_fraction()
    return {
        "available_mib": parallel_limit.read_available_mb(fraction),
        "cpu_count": counters.cpu_count if counters else machine_load.read_cpu_count(),
        "pressure": parallel_limit.memory_pressure_level(),
    }


def check(request: dict, local: dict) -> dict:
    runs = []
    names = set()
    for work in request["work"]:
        name = work["name"]
        if not name or name in names or work["kind"] not in HEAVY_KINDS:
            raise ValueError("heavy work needs unique names and a kind of build, test, data, or agent")
        names.add(name)
        runs.append({**work, "estimated_mib": parallel_limit.run_memory_mib(work["cwd"])})
    peak = sum(run["estimated_mib"] for run in runs)
    available = local["available_mib"]
    shortfall = None if available is None else max(0, peak - available)
    pressured = (local["pressure"] or 0) >= parallel_limit.PRESSURE_WARNING
    asked = request.get("asked", False)
    return {
        "local": {**local, "estimated_peak_mib": peak, "shortfall_mib": shortfall},
        "work": runs,
        "asked": asked,
        "probe_hosts": bool(
            runs and not (asked or request.get("placement") or request.get("heavy_started"))
            and (shortfall or pressured)
        ),
    }


def host_selector(host: dict) -> tuple[str, str]:
    flag, _, value = host["selector"].partition(" ")
    value = value.strip()
    if host["kind"] == "environment" and flag == "--environment" and value:
        return flag, value
    if host["kind"] == "ssh" and flag == "--host" and value.startswith("ssh:") and len(value) > 4:
        return flag, value
    raise ValueError("expected a remote selector from Orca host list")


def route(host: dict, command: list[str]) -> list[str]:
    """Add the selected host's routing arguments to a JSON Orca command."""
    if any(arg.partition("=")[0] in {"--environment", "--host", "--pairing-code", "--json"} for arg in command):
        raise ValueError("pass Orca command arguments without routing or output flags")
    flag, value = host_selector(host)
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


def blocked_reason(work: dict, evidence: dict, available_mib: int) -> str | None:
    if not evidence:
        return "requirements on this host are unconfirmed"
    if evidence.get("blocker"):
        return evidence["blocker"]
    files = work.get("extra_files", [])
    if not evidence.get("file_channel"):
        if files:
            return f"no confirmed file channel for {', '.join(files)}"
        if not work["repository"]:
            return f"no confirmed file channel for {work['cwd']}"
    if work["repository"] and evidence.get("commit") not in {"fetchable", "push"}:
        return "the required commit has no confirmed route to this host"
    if available_mib < work["estimated_mib"]:
        return f"available memory is below the {work['estimated_mib']} MiB estimate"
    return None


def host_options(plan: dict, hosts: list[dict], readings: dict) -> list[dict]:
    local_mib = plan["local"]["available_mib"]
    if not plan["probe_hosts"] or local_mib is None:
        return []
    options = []
    for host in hosts:
        if host.get("kind") not in {"environment", "ssh"}:
            continue
        reading = readings.get(host["id"], {})
        available = reading.get("available_mib")
        if type(available) is not int or available <= local_mib:
            continue
        try:
            host_selector(host)
        except (KeyError, ValueError):
            continue
        movable = []
        blocked = []
        for work in plan["work"]:
            name = work["name"]
            evidence = reading.get("work", {}).get(name, {})
            reason = blocked_reason(work, evidence, available)
            if reason:
                blocked.append({"name": name, "reason": reason})
            else:
                movable.append({
                    "name": name,
                    "kind": work["kind"],
                    "estimated_mib": work["estimated_mib"],
                    "preparation": evidence.get("preparation", []),
                    "file_channel": evidence.get("file_channel"),
                    "push_requires_approval": work["repository"] and evidence.get("commit") == "push",
                })
        options.append({
            "host": host,
            "available_mib": available,
            "cpu_count": reading.get("cpu_count"),
            "commands": [work for work in movable if work["kind"] != "agent"],
            "agent_sessions": [work for work in movable if work["kind"] == "agent"],
            "blocked": blocked,
        })
    return sorted(options, key=lambda option: (-option["available_mib"], option["host"]["name"]))


def offer(plan: dict, hosts: list[dict], readings: dict, parallel: dict | None = None) -> dict:
    options = host_options(plan, hosts, readings)
    remote = []
    stay_local = []
    for option in options:
        if option["commands"] or option["agent_sessions"]:
            remote.append(option)
        else:
            stay_local.extend({"host": option["host"]["name"], **work} for work in option["blocked"])
    question = None
    if not plan["asked"] and (remote or parallel):
        question = {"local": plan["local"], "remote": remote, "keep_local": bool(remote), "parallel": parallel}
    return {"question": question, "blocked": stay_local}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("check", "offer", "route"))
    args = parser.parse_args()
    try:
        data = json.load(sys.stdin)
        if args.action == "check":
            result = check(data, local_resources())
        elif args.action == "offer":
            result = offer(
                data["check"], data.get("host_list", {}).get("result", {}).get("hosts", []),
                data.get("readings", {}), data.get("parallel"),
            )
        else:
            result = route(data["host"], data["command"])
    except (KeyError, TypeError, ValueError) as error:
        parser.error(f"invalid input: {error}")
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
