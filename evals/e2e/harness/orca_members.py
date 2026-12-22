"""Attribute recorded host calls and usage to members of a fixture Orca Run."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from . import codex_calls, codex_host, collect, environment, metrics, transcript, usage
from .matrix import RunSpec, read_json


def timestamp(value: Any) -> float | None:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def first_timestamp(events: list[dict]) -> float | None:
    return next((found for event in events if (found := timestamp(event.get("timestamp"))) is not None), None)


def claude_actor(events: list[dict], stream: list[dict]) -> dict:
    all_events = events or stream
    own = [event for event in all_events if event.get("parent_tool_use_id") is None]
    requests = usage.claude_requests(own)
    init = transcript.init_event(stream) or {}
    efforts = {event["effort"] for event in own if event.get("type") == "assistant" and event.get("effort")}
    if init.get("effort"):
        efforts.add(init["effort"])
    models = {request["model"] for request in requests}
    if init.get("model"):
        models.add(init["model"])
    return {
        "calls": transcript.build_tool_calls(own, []), "started": first_timestamp(own),
        "models": sorted(models), "efforts": sorted(efforts), "requests": requests,
    }


def codex_actor(rollout: dict) -> dict:
    events = rollout["events"]
    contexts = [codex_host.payload_of(event) for event in events if event.get("type") == "turn_context"]
    meta = next((codex_host.payload_of(event) for event in events if event.get("type") == "session_meta"), {})
    return {
        "calls": codex_calls.rollout_tool_calls(events, rollout["role"], rollout["name"]),
        "started": timestamp(codex_host.session_start(rollout)), "cwd": meta.get("cwd"), "session_id": meta.get("id"),
        "models": sorted({context["model"] for context in contexts if context.get("model")}),
        "efforts": sorted({context["effort"] for context in contexts if context.get("effort")}),
        "requests": usage.codex_requests(events),
    }


def claude_native(directory: Path, main: dict) -> list[dict]:
    launches = {call["id"]: call for call in main["calls"] if call["name"] in transcript.AGENT_TOOLS and not call["is_error"]}
    actors = []
    for record in collect.load_subagents(directory / "transcripts" / "subagents"):
        meta = record["meta"]
        launch = launches.get(meta.get("toolUseId"))
        if launch is None:
            continue
        actor = claude_actor(record["events"], [])
        model = launch["input"].get("model")
        actor.update(
            id=launch["id"], role=launch["input"].get("subagent_type"),
            launch_model=sonnet_release(actor["models"]) if model == "sonnet" else model,
            launch_effort=launch["input"].get("effort"),
            efforts=actor["efforts"] or ([meta["effort"]] if meta.get("effort") else []),
            brief=launch["input"].get("prompt", ""),
        )
        actors.append(actor)
    return actors


def sonnet_release(models: list[str]) -> str:
    """The Sonnet release behind the `sonnet` alias: the one the member answered with, else the current pin."""
    return next((model for model in models if model.startswith("claude-sonnet-")), "claude-sonnet-5-6")


def codex_native(main: dict, rollouts: list[dict]) -> list[dict]:
    launches = {call["input"]["agent_path"]: call for call in main["calls"]
                if call["name"] == codex_calls.NATIVE_AGENT_TOOL and not call["is_error"]}
    actors = []
    for rollout in rollouts:
        launch = launches.get(codex_host.native_agent_path(rollout["events"]))
        if launch is None:
            continue
        actor = codex_actor(rollout)
        actor.update(id=launch["id"], role=launch["input"]["subagent_type"], launch_model=launch["input"]["model"],
                     launch_effort=launch["input"]["reasoning_effort"], brief=launch["input"]["prompt"])
        actors.append(actor)
    return actors


def separate_workers(spec: RunSpec, rollouts: list[dict], plugin: dict) -> list[dict]:
    sessions = {
        meta["id"]: rollout for rollout in rollouts for event in rollout["events"]
        if event.get("type") == "session_meta" and (meta := codex_host.payload_of(event)).get("id")
    }
    actors = []
    for directory in sorted((spec.work_dir / "orca-state" / "sessions").glob("ctx_*")):
        launch = read_json(directory / "launch.json", {})
        receipt = read_json(directory / "receipt.json", {})
        stream = transcript.read_jsonl(directory / "stream.jsonl")
        if not launch:
            continue
        if spec.host == "claude":
            facts = metrics.stream_facts(stream)
            res = transcript.result_event(stream) or {}
            session_id = facts.get("session_id")
            source = collect.find_main_transcript(environment.run_claude_home(spec.result_dir), session_id) if session_id else None
            actor = claude_actor(transcript.read_jsonl(source) if source else [], stream)
            actor.update(session_id=session_id, has_result=bool(res) and not res.get("is_error"),
                         isolated=metrics.plugin_checks(facts, plugin["path"], [], [])["loaded_from_export"]
                         and not metrics.extra_plugins(facts))
        else:
            session_id = next((event.get("thread_id") for event in stream if event.get("type") == "thread.started"), None)
            actor = codex_actor(sessions[session_id]) if session_id in sessions else {}
            actor.update(session_id=session_id, has_result=codex_host.stream_state(stream)["completed"],
                         isolated=actor.get("cwd") == launch.get("cwd"), rollout=sessions.get(session_id, {}).get("name"))
        actors.append({**actor, **launch, **receipt})
    return actors


def peak_context(requests: list[dict]) -> int | None:
    """Largest observed main-session request input, including all cache reads and writes."""
    fields = ("input", "cache_read", "cache_write", "cache_write_5m", "cache_write_1h")
    return max((sum(request.get(field, 0) for field in fields) for request in requests), default=None)


def evidence(spec: RunSpec, run: dict, rollouts: list[dict] | None = None) -> dict:
    directory = spec.result_dir
    if spec.host == "claude":
        main = claude_actor(transcript.read_jsonl(directory / "transcripts" / "main.jsonl"),
                            transcript.read_jsonl(directory / "stream.jsonl"))
        rollouts = []
        native = claude_native(directory, main)
    else:
        if rollouts is None:
            rollouts, _ = codex_host.label_rollouts(collect.load_rollouts(directory / "codex", {}))
        main = codex_actor(rollouts[0]) if rollouts else {"calls": [], "requests": []}
        native = codex_native(main, rollouts[1:])
    return {
        "host": spec.host, "variant": spec.variant, "main": main, "native": native,
        "workers": separate_workers(spec, rollouts, run["plugin"]),
        "main_peak_input_tokens": peak_context(main["requests"]),
    }


def add_claude_usage(report: dict, evidence: dict) -> dict:
    workers = usage.claude_token_report({
        f"runner:orca-member:{worker['dispatchId']}": worker.get("requests", []) for worker in evidence["workers"]
    })
    return {
        "tokens": {**report["tokens"], **workers["tokens"]},
        "list_cost_usd": report["list_cost_usd"] + workers["list_cost_usd"],
        "list_cost_usd_by_source": {**report["list_cost_usd_by_source"], **workers["list_cost_usd_by_source"]},
        "unpriced_models": sorted(set(report["unpriced_models"]) | set(workers["unpriced_models"])),
    }
