"""Per-run metrics.json: outcome, tokens, cost, tool use, retries, handoff, and plugin checks."""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Any

from .config import (
    INLINE_PLUGIN_SOURCE, INSTALLED_PLUGIN_KEY, MOD_MARKER, PLUGIN_NAME, STATUS_TIMED_OUT, STATUS_USAGE_LIMITED, USER_INSTRUCTION_TYPES,
)
from .transcript import AGENT_TOOLS, init_event, mod_marker_present, result_event
from .usage import RUNNER_SOURCE_PREFIX, agent_models


def stream_facts(events: list[dict[str, Any]]) -> dict[str, Any]:
    init, result = init_event(events) or {}, result_event(events) or {}
    memory_paths = init.get("memory_paths") if isinstance(init.get("memory_paths"), dict) else {}
    return {
        "auto_memory_path": memory_paths.get("auto") or None,
        "session_id": init.get("session_id") or result.get("session_id"),
        "permission_mode": init.get("permissionMode"),
        "model": init.get("model"),
        "plugins": init.get("plugins") if isinstance(init.get("plugins"), list) else [],
        "has_result": bool(result),
        "is_error": bool(result.get("is_error")),
        "subtype": result.get("subtype"),
        "terminal_reason": result.get("terminal_reason"),
        "total_cost_usd": result.get("total_cost_usd"),
        "duration_api_ms": result.get("duration_api_ms"),
        "num_turns": result.get("num_turns"),
    }


def instruction_files(events: list[dict[str, Any]]) -> list[tuple[str, str]]:
    """(path, type) of every instruction file that the instruction attachments of a transcript carry."""
    found: set[tuple[str, str]] = set()
    for event in events:
        attachment = event.get("attachment")
        files = attachment.get("files") if isinstance(attachment, dict) and attachment.get("type") == "instructions" else None
        for item in files if isinstance(files, list) else []:
            if isinstance(item, dict):
                found.add((str(item.get("path")), str(item.get("type"))))
    return sorted(found)


def user_instruction_files(events: list[dict[str, Any]]) -> list[str]:
    """Paths of the user-level memory and rule files that instruction attachments of a transcript carry."""
    return sorted({path for path, kind in instruction_files(events) if kind in USER_INSTRUCTION_TYPES})


def instruction_files_outside(events: list[dict[str, Any]], roots: list[Path]) -> list[str]:
    """Paths of instruction files, of any type, that lie under none of `roots`, such as an ancestor folder's rules."""
    return sorted({path for path, _ in instruction_files(events) if not any(Path(path).is_relative_to(root) for root in roots)})


BUILTIN_SUFFIX = "@builtin"


def inline_plugin_loaded(facts: dict[str, Any], plugin: dict[str, Any]) -> bool:
    return any(p.get("name") == plugin["name"] and p.get("source") == f"{plugin['name']}@inline"
               and str(p.get("path")) == plugin["path"] for p in facts.get("plugins") or [] if isinstance(p, dict))


def extra_plugins(facts: dict[str, Any], domain_plugin: dict[str, Any] | None = None) -> list[str]:
    """Names of the plugins in the init event other than the variant loaded from the export. A plugin built into
    Claude Code itself, whose source ends with `@builtin`, is part of the host and not counted."""
    names = [str(p.get("source") or p.get("name")) for p in facts.get("plugins") or [] if isinstance(p, dict)
             and not (p.get("name") == PLUGIN_NAME and p.get("source") == INLINE_PLUGIN_SOURCE)
             and not (domain_plugin and inline_plugin_loaded({"plugins": [p]}, domain_plugin))
             and not str(p.get("source") or "").endswith(BUILTIN_SUFFIX)]
    return sorted(names)


def plugin_checks(
    facts: dict[str, Any], expected_path: str | None, transcript_events: list[dict[str, Any]], subagents: list[dict[str, Any]],
    domain_plugin: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """The plugin facts of a Claude Code run; `expected_path` is None for a stock run, which must load no plugin of this name."""
    plugins = facts.get("plugins") or []
    inline = [p for p in plugins if p.get("name") == PLUGIN_NAME and p.get("source") == INLINE_PLUGIN_SOURCE]
    return {
        "loaded_from_export": expected_path is not None and any(str(p.get("path")) == expected_path for p in inline),
        "stock": expected_path is None,
        "stock_clean": expected_path is None and not any(p.get("name") == PLUGIN_NAME for p in plugins),
        "extra_plugins": extra_plugins(facts, domain_plugin),
        "installed_absent": not any(p.get("source") == INSTALLED_PLUGIN_KEY for p in plugins),
        "mod_marker_present": mod_marker_present(transcript_events, MOD_MARKER),
        "subagent_models": agent_models(subagents),
        "permission_mode": facts.get("permission_mode"),
    }


def tool_counts(view: dict[str, Any]) -> dict[str, dict[str, int]]:
    """Claude-side calls by session (`total` is main plus subagent); Codex role_runner calls are counted apart."""
    main: Counter[str] = Counter()
    sub: Counter[str] = Counter()
    codex: Counter[str] = Counter()
    for call in view["tool_calls"]:
        group = main if call["source"] == "main" else codex if str(call["source"]).startswith("codex:") else sub
        group[call["name"]] += 1
    return {"main": dict(main), "subagent": dict(sub), "total": dict(main + sub), "codex": dict(codex)}


def _failed(call: dict[str, Any]) -> bool:
    return bool(call["is_error"]) or call["result_text"].startswith("Exit code ")


def count_retries(view: dict[str, Any]) -> dict[str, int]:
    """Repeated failing Bash commands, Agent relaunches after an error, and role_runner reruns after a non-zero exit."""
    calls = view["tool_calls"]
    bash = agent = 0
    failed_commands: set[tuple[str, str]] = set()
    errored_agents: set[str] = set()
    for call in calls:
        if call["name"] == "Bash":
            command = str(call["input"].get("command", ""))
            key = (call["source"], command)
            if "role_runner.py" in command:
                continue
            if key in failed_commands:
                bash += 1
            if _failed(call):
                failed_commands.add(key)
        elif call["name"] in AGENT_TOOLS:
            agent_type = str(call["input"].get("subagent_type", ""))
            if agent_type in errored_agents:
                agent += 1
            if call["is_error"]:
                errored_agents.add(agent_type)
    runner = _role_runner_retries(view["delegations"])
    return {"bash": bash, "agent": agent, "role_runner": runner, "total": bash + agent + runner}


def _role_runner_retries(delegations: list[dict[str, Any]]) -> int:
    failed: set[str] = set()
    reruns = 0
    for item in delegations:
        if item["kind"] != "role_runner":
            continue
        if item["type"] in failed:
            reruns += 1
        if item["exit"]:
            failed.add(item["type"])
    return reruns


def runner_calls(view: dict[str, Any]) -> dict[str, dict[str, int]]:
    table: dict[str, Counter[str]] = {}
    for item in view["delegations"]:
        if item["kind"] == "role_runner":
            table.setdefault(item["type"], Counter())[str(item["exit"])] += 1
    return {role: dict(counts) for role, counts in table.items()}


def launches_by_type(view: dict[str, Any]) -> dict[str, int]:
    return dict(Counter(item["type"] for item in view["delegations"] if item["kind"] == "agent"))


def handoff(grade: dict[str, Any] | None) -> dict[str, Any]:
    constraints = (grade or {}).get("constraints") or []
    missing = sum(len(item.get("missing_in", [])) for item in constraints)
    traced = sorted({check for item in constraints for check in item.get("traced_failures", [])})
    return {"constraints": len(constraints), "missing": missing, "traced_failures": traced}


def delegation_summary(grade: dict[str, Any] | None) -> dict[str, Any] | None:
    for check in (grade or {}).get("checks") or []:
        if check.get("kind") == "delegation_report":
            data = check.get("data") or {}
            return {key: data.get(key) for key in ("changed_count", "limit", "completed_delegations", "skipped")}
    return None


def rubric_summary(task: dict[str, Any], rubric: dict[str, Any] | None) -> dict[str, Any] | None:
    if not task.get("rubric"):
        return None
    return rubric or {"scores": {}, "mean": None, "passed": False, "error": "rubric not run"}


def merged_success(grade: dict[str, Any] | None, task: dict[str, Any], rubric: dict[str, Any] | None) -> bool:
    if not grade or not grade.get("success"):
        return False
    return True if not task.get("rubric") else bool(rubric and rubric.get("passed"))


def runner_list_cost(claude_report: dict[str, Any]) -> float:
    """List cost of the separate Claude role runner processes, which the stream's total cost does not include."""
    by_source = claude_report.get("list_cost_usd_by_source") or {}
    return sum(cost for source, cost in by_source.items() if source.startswith(RUNNER_SOURCE_PREFIX))


def build_metrics(
    *, run: dict[str, Any], task: dict[str, Any], view: dict[str, Any], facts: dict[str, Any],
    claude_report: dict[str, Any], codex_report: dict[str, Any], grade: dict[str, Any] | None,
    rubric: dict[str, Any] | None, checks: dict[str, Any], usage_source: str, review_loop: dict[str, Any] | None = None,
) -> dict[str, Any]:
    grade = grade or {}
    return {
        "run_id": run["run_id"], "task": run["task"], "variant": run["variant"], "rep": run["rep"], "status": run["status"],
        "success": merged_success(grade, task, rubric),
        "unexercised_required_checks": [check["id"] for check in grade.get("checks", [])
                                       if check["required"] and check["passed"] is None],
        "correctness": grade.get("correctness"), "test_pass_rate": grade.get("test_pass_rate"),
        "regressions": grade.get("regressions"), "rubric": rubric_summary(task, rubric),
        "tokens": {"claude": claude_report["tokens"], "codex": codex_report["tokens"], "usage_source": usage_source},
        "cost": {
            "claude_total_cost_usd": facts.get("total_cost_usd"),
            "claude_list_cost_usd": claude_report["list_cost_usd"],
            "claude_runner_list_cost_usd": runner_list_cost(claude_report),
            "codex_list_cost_usd_estimate": codex_report["list_cost_usd_estimate"],
            "codex_is_estimate": True,
            "unpriced_models": sorted(set(claude_report["unpriced_models"]) | set(codex_report["unpriced_models"])),
        },
        "wall_seconds": run.get("wall_seconds"), "duration_api_ms": facts.get("duration_api_ms"),
        "num_turns": facts.get("num_turns"),
        "tool_calls_by_tool": tool_counts(view), "subagent_launches_by_type": launches_by_type(view),
        "role_runner_calls": runner_calls(view), "retries": count_retries(view),
        "approval_prompts": len(view["approvals"]), "permission_denials": len(view["permission_denials"]),
        "handoff": handoff(grade), "delegation": delegation_summary(grade), "review_loop": review_loop,
        "attempts": run.get("attempts", 1),
        "timed_out": run["status"] == STATUS_TIMED_OUT or bool(run.get("timed_out")),
        "usage_limited": run["status"] == STATUS_USAGE_LIMITED, "plugin": checks,
    }
