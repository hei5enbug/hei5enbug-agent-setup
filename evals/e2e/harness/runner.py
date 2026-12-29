"""One run end to end: materialize, execute, collect, view, grade, metrics."""

from __future__ import annotations

import os
import shlex
import shutil
import sys
import threading
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any

from . import (
    caps, claude_launch, codex_calls, codex_host, codex_questions, collect, command, environment, loop_metrics, metrics, orca_members,
    plugin_cache, plugin_export, rubric, scripted_user, transcript, usage, user_turns,
)
from .config import (
    APPROVAL_GUARD_OFF_ENV, CLAUDE_INSTRUCTION_ENV, CODEX_EFFORT, FINISHED_STATUSES, HOST_CODEX, INSTRUCTION_ISOLATION, STATUS_COMPLETE,
    STATUS_INFRA_FAILED, STATUS_INTERRUPTED, STATUS_TIMED_OUT, STATUS_USAGE_LIMITED, HarnessConfig,
)
from .matrix import RunSpec, prior_attempts, read_json, write_json
from .process import GradingInterrupted, ProcessResult, run_agent
from .prune import drop_plugin_copy

AGENT_TMP_NAME = "tmp"
ABORTED_REASON_PREFIX = "aborted"


def load_graders() -> Any:
    from . import graders

    return graders


def decide_status(
    facts: dict[str, Any], limit_reason: str | None, timed_out: bool, interrupted: bool = False, ended_after_result: bool = False,
    domain_plugin: dict[str, Any] | None = None,
) -> str:
    if interrupted:
        return STATUS_INTERRUPTED
    if limit_reason:
        return STATUS_USAGE_LIMITED
    if contamination_error(facts, domain_plugin):
        return STATUS_INFRA_FAILED
    if timed_out:
        return STATUS_TIMED_OUT
    if not ended_after_result and str(facts.get("terminal_reason") or "").startswith(ABORTED_REASON_PREFIX):
        return STATUS_INTERRUPTED
    return STATUS_COMPLETE if facts["has_result"] else STATUS_INFRA_FAILED


RETRY_RECOVERY_SLACK_SECONDS = 5.0


def last_rollout_time(rollouts: list[dict[str, Any]]) -> float | None:
    """The time of the main rollout's last timestamped event, in seconds since the epoch."""
    for event in reversed(rollouts[0]["events"] if rollouts else []):
        try:
            return datetime.fromisoformat(str(event.get("timestamp")).replace("Z", "+00:00")).timestamp()
        except ValueError:
            continue
    return None


def codex_status(answered: bool, state: dict[str, Any], proc: ProcessResult, last_event_at: float | None = None) -> str:
    """A Codex run cut off by the deadline while the app-server waited to retry an overloaded or failed model request
    is an infrastructure failure, not a quality result, so the campaign runs it again. A rollout event written after
    the retry notice shows that the retry succeeded, and a later timeout stays a timeout."""
    retry_at = state.get("server_retry_at")
    recovered = isinstance(retry_at, (int, float)) and last_event_at is not None and last_event_at > retry_at + RETRY_RECOVERY_SLACK_SECONDS
    if proc.timed_out and not answered and not proc.interrupted and state.get("server_retry") and not recovered:
        return STATUS_INFRA_FAILED
    return decide_status({"has_result": answered}, state["usage_limit"], proc.timed_out, proc.interrupted)


def contamination_error(facts: dict[str, Any], domain_plugin: dict[str, Any] | None = None) -> str | None:
    if domain_plugin and not metrics.inline_plugin_loaded(facts, domain_plugin):
        return "the required domain glossary plugin was absent from the Claude run"
    names = metrics.extra_plugins(facts, domain_plugin)
    return f"contaminated run: plugins other than the variant were loaded: {', '.join(names)}" if names else None


def claude_settings(
    spec: RunSpec, variant: dict[str, Any], plugin: dict[str, Any], cache_roots: list[str] | None,
) -> dict[str, Any]:
    settings = command.run_settings(
        variant, environment.profile_plugin_ids(environment.claude_config_dir()), command.ancestor_excludes(spec.repo),
        plugin["path"])
    settings = plugin_cache.with_claude_denials(settings, plugin_cache.account_roots() if cache_roots is None else cache_roots)
    claude_launch.add_transcript_hook(settings, spec.result_dir)
    return settings


def write_run_files(
    spec: RunSpec, task: dict[str, Any], variant: dict[str, Any], prompt: str, cfg: HarnessConfig, plugin: dict[str, Any],
    cache_roots: list[str] | None = None,
) -> list[str]:
    spec.result_dir.mkdir(parents=True, exist_ok=True)
    (spec.result_dir / "prompt.txt").write_text(prompt, encoding="utf-8")
    settings = claude_settings(spec, variant, plugin, cache_roots)
    if scripted_questions(task, cfg):
        write_json(spec.result_dir / "nested-settings.json", settings)
        hooks = settings.setdefault("hooks", {})
        hooks.setdefault("PostToolUse", []).extend(question_hook(
            scripted_user.QUESTION_TOOL, command.APPROVER_SCRIPT, "question-output", spec)["PostToolUse"])
    write_json(spec.result_dir / "settings.json", settings)
    domain_path = (plugin.get("domain_plugin") or {}).get("path")
    roots = tuple(path for path in (plugin["path"], domain_path) if path)
    write_json(spec.result_dir / "mcp.json", command.mcp_config(
        spec.result_dir / "approvals.jsonl", spec.work_dir, spec.repo, roots,
        command.user_env(task, cfg.tasks_root, spec.result_dir)))
    argv = command.build_command(cfg, task, variant, prompt, plugin["path"], spec.result_dir, domain_path)
    write_json(spec.result_dir / "command.json", {
        "argv": argv, "cwd": str(spec.repo), "env": codex_host.host_env(spec.result_dir),
    })
    return argv


def write_codex_run_files(
    spec: RunSpec, variant: dict[str, Any], prompt: str, cfg: HarnessConfig, plugin: dict[str, Any],
    task: dict[str, Any] | None = None, cache_roots: list[str] | None = None,
) -> list[str]:
    spec.result_dir.mkdir(parents=True, exist_ok=True)
    (spec.result_dir / "prompt.txt").write_text(prompt, encoding="utf-8")
    write_json(spec.result_dir / "settings.json", claude_settings(spec, variant, plugin, cache_roots))
    sheet = scripted_questions(task or {}, cfg)
    if sheet:
        argv = codex_question_argv(cfg, spec, variant, prompt, sheet)
        hooks_file = spec.result_dir / codex_host.CODEX_HOME_NAME / "hooks.json"
        hooks_file.parent.mkdir(parents=True, exist_ok=True)
        write_json(hooks_file, {"hooks": question_hook(codex_questions.QUESTION_TOOL, codex_questions.__file__, "hook", spec)})
    else:
        argv = codex_host.build_codex_command(cfg, variant, prompt, spec.repo)
    write_json(spec.result_dir / "command.json", {
        "argv": argv, "cwd": str(spec.repo), "env": codex_host.host_env(spec.result_dir),
        "setup": codex_host.setup_commands(cfg, plugin["path"], plugin.get("domain_plugin")),
        "approval_handling": "native question requests answered by the harness" if sheet else codex_host.APPROVAL_HANDLING,
    })
    return argv


def scripted_questions(task: dict[str, Any], cfg: HarnessConfig) -> str | None:
    sheet = (task.get("user") or {}).get("sheet")
    return sheet if sheet and scripted_user.load_sheet(cfg.tasks_root / sheet).question_replies else None


def codex_question_argv(cfg: HarnessConfig, spec: RunSpec, variant: dict[str, Any], prompt: str, sheet: str) -> list[str]:
    return [sys.executable, codex_questions.__file__, cfg.codex_bin, command.main_model(variant, HOST_CODEX), CODEX_EFFORT,
            str(cfg.tasks_root / sheet), str(spec.result_dir / scripted_user.LOG_NAME), prompt]


def question_hook(tool: str, script: str | Path, mode: str, spec: RunSpec) -> dict[str, Any]:
    return {"PostToolUse": [{"matcher": f"^{tool}$", "hooks": [{
        "type": "command",
        "command": shlex.join([sys.executable, str(script), mode, str(spec.result_dir / scripted_user.LOG_NAME)]),
        "timeout": 5,
    }]}]}


def grade_run(
    spec: RunSpec, task: dict[str, Any], run: dict[str, Any], cfg: HarnessConfig, graders: Any, view: dict[str, Any],
    interrupt: threading.Event | None = None,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Grade a run; a set `interrupt` ends the grading processes and raises GradingInterrupted."""
    if interrupt is not None and interrupt.is_set():
        raise GradingInterrupted("harness interrupted before grading")
    grade_dir = spec.result_dir / "grade"
    grade_dir.mkdir(parents=True, exist_ok=True)
    extra = {} if interrupt is None else {"interrupt": interrupt}
    review_model = ((run.get("plugin") or {}).get("review_stand_in") or {}).get("model")
    if review_model:
        extra["review_model"] = review_model
    grade = graders.grade_run(task, spec.repo, run["base_commit"], view, cfg.tasks_root, grade_dir / "work", **extra)
    write_json(grade_dir / "grade.json", grade)
    if not task.get("rubric"):
        return grade, None
    prompt = (spec.result_dir / "prompt.txt").read_text(encoding="utf-8")
    artifact = rubric.artifact_text(task["rubric"], spec.repo, view["final_answer"])
    work = rubric.opaque_dir(spec.base_dir, spec.run_id)
    result = {**rubric.grade(task, artifact, prompt, work, repo_root=cfg.repo_root, interrupt=interrupt), "rubric_dir": str(work)}
    write_json(grade_dir / "rubric.json", result)
    return grade, result


def claude_records(spec: RunSpec, run: dict[str, Any]) -> dict[str, Any]:
    """Everything `analyze` needs from a Claude Code run's saved records."""
    directory = spec.result_dir
    events = transcript.read_jsonl(directory / "stream.jsonl")
    facts = metrics.stream_facts(events)
    subagents = collect.load_subagents(directory / "transcripts" / "subagents")
    main_events = transcript.read_jsonl(directory / "transcripts" / "main.jsonl")
    approvals = transcript.read_jsonl(directory / "approvals.jsonl")
    base_view = transcript.build_view(events, subagents, approvals, collect.load_assignments(directory / "assignments"))
    if main_events:
        base_view["first_reply_time"] = transcript.first_reply_time(main_events, transcript.assistant_texts)
    rollouts = collect.load_rollouts(directory / "codex", collect.rollout_roles(base_view["tool_calls"]))
    view = {**base_view, "tool_calls": [*base_view["tool_calls"], *codex_calls.codex_tool_calls(rollouts)]}
    runners = collect.load_runner_transcripts(directory / "transcripts" / "runner")
    by_source, usage_source = usage.claude_requests_by_source(main_events, subagents, events, runners)
    return {
        "view": view, "facts": facts, "claude_report": usage.claude_token_report(by_source),
        "codex_report": usage.codex_token_report(rollouts), "usage_source": usage_source,
        "review_loop": loop_metrics.review_loop(view["tool_calls"], main_events or events, "claude"),
        "checks": metrics.plugin_checks(facts, run["plugin"]["path"], main_events, subagents, run["plugin"].get("domain_plugin")),
        "violations": caps.scan_run(stream_events=events, by_source=by_source, tool_calls=view["tool_calls"], rollouts=rollouts),
        "extra": {}, "stream_events": events,
    }


def question_stop_feedback(host: str, events: list[dict[str, Any]]) -> int:
    marker = "Your last reply contains a question or a decision request in text."
    if host == HOST_CODEX:
        return sum(
            event.get("type") == "response_item" and payload.get("role") == "user"
            and any(isinstance(part, dict) and part.get("type") == "input_text"
                    and '<hook_prompt hook_run_id="stop:' in part.get("text", "")
                    and marker in part["text"] for part in payload.get("content", []))
            for event in events if isinstance(payload := event.get("payload"), dict)
        )
    return sum(event.get("subtype") == "hook_response" and event.get("hook_event") == "Stop"
               and marker in (event.get("output") or "") for event in events)


def question_reply_evidence(
    host: str, events: list[dict[str, Any]], exchanges: list[dict[str, Any]], final: str,
    tool_calls: list[dict[str, Any]],
) -> dict:
    evidence = {"question_stop_feedback": question_stop_feedback(host, events)}
    call_id = next((entry.get("tool_use_id") for entry in reversed(exchanges)
                    if entry.get("outcome") in ("answered", "error")), None)
    if not call_id:
        return evidence
    if host == HOST_CODEX:
        wrapped = isinstance(call_id, str) and call_id.startswith("exec-") and any(
            call["id"] == f"codex:{call_id}" and call["name"] == codex_calls.QUESTION_TOOL and not call["is_error"]
            for call in tool_calls if call["source"] == "main"
        )
        for index, event in enumerate(events):
            payload = codex_host.payload_of(event)
            if payload.get("call_id") == call_id and (
                payload.get("type") == "function_call_output"
                or (wrapped and event.get("type") == "retained_context" and payload.get("type") == "verified_answer")
            ):
                evidence["question_text_before_result"] = codex_host.assistant_messages(events[:index])
                break
        return evidence

    for index, event in enumerate(events):
        if event.get("type") == "user" and event.get("parent_tool_use_id") is None and any(
            block.get("type") == "tool_result" and block.get("tool_use_id") == call_id
            for block in transcript.content_blocks(event)
        ):
            evidence["question_text_before_result"] = transcript.assistant_texts(events[:index])
            later = events[index + 1:]
            for stop_index, stop in enumerate(later):
                if (stop.get("subtype") == "hook_response" and stop.get("hook_event") == "Stop"
                        and "Your last reply was not written in Korean. Rewrite the whole reply in Korean now."
                        in (stop.get("output") or "")):
                    draft = transcript.assistant_texts(later[:stop_index])
                    if draft and transcript.assistant_texts(later[stop_index + 1:]) == [final]:
                        evidence["question_language_rewrite"] = draft[-1]
            break
    return evidence


def analyze(
    spec: RunSpec, task: dict[str, Any], run: dict[str, Any], cfg: HarnessConfig, graders: Any = None,
    interrupt: threading.Event | None = None, *, regraded: bool = False,
) -> dict[str, Any]:
    """Build view, grade, and metrics for a run from the files in its result dir."""
    directory = spec.result_dir
    if spec.host == HOST_CODEX:
        records = codex_host.load_records(spec, run, str(run.get("expected_model") or ""))
        records = {**records, "extra": codex_host.host_metrics(records)}
    else:
        records = claude_records(spec, run)
    view = dict(records["view"])
    if spec.host != HOST_CODEX:
        view["user_exchanges"] = scripted_user.load_log(directory / scripted_user.LOG_NAME)
    if any("outcome" in exchange for exchange in view["user_exchanges"]):
        question_events = (next((record["events"] for record in records["rollouts"] if record["role"] == "main"), [])
                           if spec.host == HOST_CODEX else records["stream_events"])
        view.update(question_reply_evidence(
            spec.host, question_events, view["user_exchanges"], view["final_answer"], view["tool_calls"],
        ))
    if task.get("orca_member_case"):
        members = orca_members.evidence(spec, run, records.get("rollouts"))
        view["orca_members"] = members
        records["extra"]["orca_members"] = {
            "main_peak_input_tokens": members["main_peak_input_tokens"],
            "usage_complete": all(worker.get("requests") for worker in members["workers"]),
            "sessions": [{key: worker.get(key) for key in
                          ("repoId", "session_id", "models", "efforts", "effort", "rollout", "wall_seconds", "returncode")}
                         for worker in members["workers"]],
        }
        if spec.host != HOST_CODEX:
            records["claude_report"] = orca_members.add_claude_usage(records["claude_report"], members)
    write_json(directory / "view.json", view)
    grade, rubric_result, failure = None, None, None
    if run["status"] in FINISHED_STATUSES:
        try:
            grade, rubric_result = grade_run(spec, task, run, cfg, graders or load_graders(), view, interrupt)
        except Exception as error:  # noqa: BLE001 - usage and cost are still written; the error is raised after metrics.json
            failure = error
    result = metrics.build_metrics(
        run=run, task=task, view=view, facts=records["facts"], claude_report=records["claude_report"],
        codex_report=records["codex_report"], grade=grade, rubric=rubric_result, checks=records["checks"],
        usage_source=records["usage_source"], review_loop=records.get("review_loop"),
    )
    result = {
        **result, "host": spec.host, **records["extra"],
        "grading_mode": "regrade" if regraded else "initial",
        "plugin_revision": plugin_export.revision_of(run.get("plugin")),
    }
    if records["violations"]:
        result = {**result, "success": False, "cap_violation": records["violations"]}
    if failure is not None:
        result = {**result, "grade_error": f"{type(failure).__name__}: {failure}"}
    write_json(directory / "metrics.json", result)
    if spec.host == HOST_CODEX:
        codex_host.write_env(spec, records)
    if failure is not None:
        raise failure
    return result


def collect_records(spec: RunSpec, session_id: str | None) -> dict[str, Any]:
    claude = collect.collect_claude(environment.run_claude_home(spec.result_dir), session_id or "", spec.result_dir / "transcripts")
    codex = codex_host.copy_rollouts(spec.result_dir)
    return {"claude": claude, "codex": codex}


def finish_run(
    spec: RunSpec, task: dict[str, Any], run: dict[str, Any], proc: ProcessResult, cfg: HarnessConfig,
    interrupt: threading.Event | None = None,
) -> dict[str, Any]:
    events = transcript.read_jsonl(spec.result_dir / "stream.jsonl")
    facts = metrics.stream_facts(events)
    records = collect_records(spec, facts["session_id"])
    subagents = collect.load_subagents(spec.result_dir / "transcripts" / "subagents")
    calls = transcript.build_tool_calls([*transcript.read_jsonl(spec.result_dir / "transcripts" / "main.jsonl"), *events], subagents)
    calls += codex_calls.codex_tool_calls(collect.load_rollouts(spec.result_dir / "codex", {}))
    collect.collect_assignments(calls, spec.result_dir / "assignments", spec.repo)
    records = {**records, "runner": collect.collect_runner_transcripts(calls, spec.result_dir / "transcripts" / "runner")}
    limit = transcript.usage_limit_reason(events)
    domain = run["plugin"].get("domain_plugin")
    finished = {
        **run, "status": decide_status(facts, limit, proc.timed_out, proc.interrupted, proc.ended_after_result, domain),
        "returncode": proc.returncode, "timed_out": proc.timed_out, "interrupted": proc.interrupted,
        "ended_after_result": proc.ended_after_result, "wall_seconds": proc.wall_seconds,
        "started_at": proc.started_at.isoformat(), "ended_at": proc.ended_at.isoformat(), "session_id": facts["session_id"], "usage_limit": limit,
        "error": proc.error or contamination_error(facts, domain), "collected": records, "orphans_killed": proc.orphans_killed,
        "leftover_killed": proc.leftover_killed,
    }
    return record_and_analyze(spec, task, finished, cfg, interrupt)


def record_and_analyze(
    spec: RunSpec, task: dict[str, Any], finished: dict[str, Any], cfg: HarnessConfig, interrupt: threading.Event | None = None,
) -> dict[str, Any]:
    """Write run.json, analyze the run, and add what analysis found (a cap violation, a grading error) to run.json.

    A harness interrupt that stopped or prevented grading records the run as interrupted, so a resume runs it again."""
    if (roots := finished.get("account_plugin_roots")) and (violation := plugin_cache.audit(spec, roots)):
        finished = {**finished, "status": STATUS_INFRA_FAILED, "error": violation, "plugin_cache_access": violation}
    write_json(spec.result_dir / "run.json", finished)
    try:
        result = analyze(spec, task, finished, cfg, interrupt=interrupt)
    except GradingInterrupted:
        finished = {**finished, "status": STATUS_INTERRUPTED, "interrupted": True}
        write_json(spec.result_dir / "run.json", finished)
        return finished
    except Exception as error:  # noqa: BLE001 - keep the agent outcome; `regrade` repairs a grading failure later
        finished = {**finished, "grade_error": f"{type(error).__name__}: {error}"}
        write_json(spec.result_dir / "run.json", finished)
        return finished
    if result.get("cap_violation"):
        finished = {**finished, "cap_violation": result["cap_violation"]}
        write_json(spec.result_dir / "run.json", finished)
    drop_plugin_copy(spec.result_dir, finished)
    return finished


def finish_codex_run(
    spec: RunSpec, task: dict[str, Any], run: dict[str, Any], proc: ProcessResult, cfg: HarnessConfig,
    interrupt: threading.Event | None = None,
) -> dict[str, Any]:
    """Copy the rollouts the run's CODEX_HOME holds, set the status from the stream and rollouts, then analyze."""
    copied = codex_host.copy_rollouts(spec.result_dir)
    rollouts, calls = codex_host.label_rollouts(collect.load_rollouts(spec.result_dir / "codex", {}))
    main_calls = [call for call in calls if call["source"] == "main"]
    collect.collect_assignments(main_calls, spec.result_dir / "assignments", spec.repo)
    runner_names = collect.collect_runner_transcripts(calls, spec.result_dir / "transcripts" / "runner")
    state = codex_host.stream_state(transcript.read_jsonl(spec.result_dir / "stream.jsonl"))
    answered = state["completed"] or any(
        codex_host.payload_of(event).get("type") == "task_complete" for event in (rollouts[0]["events"] if rollouts else []))
    finished = {
        **run, "status": codex_status(answered, state, proc, last_rollout_time(rollouts)), "server_retry": state["server_retry"],
        "returncode": proc.returncode, "timed_out": proc.timed_out, "interrupted": proc.interrupted,
        "wall_seconds": proc.wall_seconds,
        "started_at": proc.started_at.isoformat(), "ended_at": proc.ended_at.isoformat(), "session_id": None,
        "usage_limit": state["usage_limit"], "error": proc.error, "collected": {"codex": copied, "runner": runner_names},
        "orphans_killed": proc.orphans_killed, "leftover_killed": proc.leftover_killed,
    }
    return record_and_analyze(spec, task, finished, cfg, interrupt)


def agent_overrides(spec: RunSpec, task: dict[str, Any], variant: dict[str, Any], cfg: HarnessConfig, agent_tmp: Path) -> dict[str, str]:
    """The variables the harness sets on the agent; a Claude Code run gets the instruction controls last, so no variant turns them off."""
    codex = spec.host == HOST_CODEX
    orca = {"E2E_ORCA_COMMAND": str(spec.result_dir / "command.json"), "E2E_ORCA_HOST": spec.host}
    return {
        "TMPDIR": str(agent_tmp), **command.task_environment(task, spec.repo, spec.work_dir),
        **cfg.extra_env, **APPROVAL_GUARD_OFF_ENV, **variant["env"],
        **codex_host.host_env(spec.result_dir), **({} if codex else CLAUDE_INSTRUCTION_ENV),
        **(orca if task.get("orca_member_case") else {}),
        "XDG_STATE_HOME": str(spec.work_dir / "state"),
    }


def execute_run(
    spec: RunSpec, task: dict[str, Any], variant: dict[str, Any], plugin: dict[str, Any], cfg: HarnessConfig,
    base_snapshot: dict[str, Any], interrupt: threading.Event | None = None,
) -> dict[str, Any]:
    """Run one agent session and return the final run record (also written as run.json)."""
    shutil.rmtree(spec.work_dir, ignore_errors=True)
    prompt = command.read_prompt(cfg.tasks_root, task)
    codex = spec.host == HOST_CODEX
    try:
        plugin = plugin_export.prepare_task_plugin(task, plugin, spec.result_dir)
    except (OSError, plugin_export.ExportError) as error:
        failed = {"run_id": spec.run_id, "task": spec.task, "variant": spec.variant, "rep": spec.rep,
                  "plugin": plugin, "host": spec.host, "attempts": prior_attempts(spec) + 1,
                  "status": STATUS_INFRA_FAILED, "error": f"plugin setup failed: {error}"}
        write_json(spec.result_dir / "run.json", failed)
        return failed
    cache_roots = plugin_cache.account_roots()
    argv = (write_codex_run_files(spec, variant, prompt, cfg, plugin, task, cache_roots) if codex
            else write_run_files(spec, task, variant, prompt, cfg, plugin, cache_roots))
    agent_tmp = spec.work_dir / AGENT_TMP_NAME
    agent_tmp.mkdir(parents=True, exist_ok=True)
    overrides = agent_overrides(spec, task, variant, cfg, agent_tmp)
    env, removed = environment.child_environment(os.environ, overrides)
    write_json(spec.result_dir / "env.json", environment.run_snapshot(base_snapshot, plugin, removed, None if codex else INSTRUCTION_ISOLATION))
    run: dict[str, Any] = {
        "run_id": spec.run_id, "task": spec.task, "variant": spec.variant, "rep": spec.rep, "plugin": plugin,
        "attempts": prior_attempts(spec) + 1, "base_commit": None, "host": spec.host,
        "expected_model": command.main_model(variant, spec.host), "account_plugin_roots": cache_roots,
    }
    try:
        run["base_commit"] = load_graders().materialize_fixture(task, cfg.fixtures_root, cfg.tasks_root, spec.repo, plugin["path"])
    except Exception as error:  # noqa: BLE001 - any failure to build the work repo is an infrastructure failure
        failed = {**run, "status": STATUS_INFRA_FAILED, "error": f"materialize failed: {error}"}
        write_json(spec.result_dir / "run.json", failed)
        return failed
    try:
        setup = prepare_launches(spec, cfg, plugin, env)
    except (OSError, codex_host.CodexSetupError) as error:
        failed = {**run, "status": STATUS_INFRA_FAILED, "error": f"isolated host setup failed: {error}"}
        write_json(spec.result_dir / "run.json", failed)
        return failed
    if setup is not None:
        run["setup"] = setup
    sheet = (task.get("user") or {}).get("sheet")
    if sheet and not scripted_questions(task, cfg):
        resume = (lambda session, reply: codex_host.build_codex_resume(cfg, variant, session, reply)) if codex \
            else user_turns.claude_resume(argv)
        proc = user_turns.run_conversation(
            first_argv=argv, resume_argv=resume, host=spec.host, cwd=spec.repo, env=env, stream_path=spec.result_dir / "stream.jsonl",
            stderr_path=spec.result_dir / "stderr.txt", wall_seconds=float(task["limits"]["wall_seconds"]),
            sigint_grace=cfg.sigint_grace, sigterm_grace=cfg.sigterm_grace,
            sheet=scripted_user.load_sheet(cfg.tasks_root / sheet), log_path=spec.result_dir / scripted_user.LOG_NAME,
            interrupt=interrupt,
        )
    else:
        proc = run_agent(
            argv, spec.repo, env, spec.result_dir / "stream.jsonl", spec.result_dir / "stderr.txt",
            float(task["limits"]["wall_seconds"]), cfg.sigint_grace, cfg.sigterm_grace, interrupt=interrupt,
            result_idle_seconds=None if codex else cfg.result_idle_seconds,
        )
    claude_launch.collect_transcripts(spec.result_dir, Path(env["CLAUDE_CONFIG_DIR"]))
    if codex:
        return finish_codex_run(spec, task, run, proc, cfg, interrupt)
    return finish_run(spec, task, run, proc, cfg, interrupt)


def prepare_launches(
    spec: RunSpec, cfg: HarnessConfig, plugin: dict[str, Any], env: dict[str, str],
) -> dict[str, Any] | None:
    binaries = {"claude": shutil.which(cfg.claude_bin), "codex": shutil.which(cfg.codex_bin)}
    launch_binaries = dict(binaries)
    task_path = env.get("PATH", os.defpath)
    if task_path != os.environ.get("PATH", os.defpath):
        for host in binaries:
            if (fixture_bin := shutil.which(host, path=task_path)) and fixture_bin != shutil.which(host):
                launch_binaries[host] = fixture_bin
    domain = plugin.get("domain_plugin")
    paths = tuple(path for path in (plugin["path"], (domain or {}).get("path")) if path)
    launchers = environment.write_launchers(spec.result_dir, codex_host.host_env(spec.result_dir), launch_binaries, paths,
                                            real_binaries=binaries)
    env["PATH"] = os.pathsep.join((str(launchers), task_path))
    if binaries["codex"] or spec.host == HOST_CODEX:
        codex_cfg = replace(cfg, codex_bin=binaries["codex"] or cfg.codex_bin)
        return codex_host.prepare_home(codex_cfg, spec.result_dir, plugin["path"], env, repo=spec.repo,
                                       domain_plugin=domain, require_auth=spec.host == HOST_CODEX)
    codex_host.write_zprofile(spec.result_dir / codex_host.ZDOTDIR_NAME, env["PATH"])
    return None


def parse_moment(value: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value))
    except ValueError:
        return None


def recollect(spec: RunSpec, run: dict[str, Any]) -> dict[str, Any]:
    """Copy the host records again (Claude, subagents, runner sessions, Codex rollouts); return the updated run record."""
    directory, previous = spec.result_dir, run.get("collected") or {}
    if spec.host == HOST_CODEX:
        copied = codex_host.copy_rollouts(directory)
        _, calls = codex_host.label_rollouts(collect.load_rollouts(directory / "codex", {}))
        main_calls = [call for call in calls if call["source"] == "main"]
        collect.collect_assignments(main_calls, directory / "assignments", spec.repo)
        names = collect.collect_runner_transcripts(calls, directory / "transcripts" / "runner")
        updated = {**run, "collected": {"codex": copied or previous.get("codex", []), "runner": names or previous.get("runner", [])}}
        write_json(directory / "run.json", updated)
        return updated
    claude = collect.collect_claude(environment.run_claude_home(directory), str(run.get("session_id") or ""), directory / "transcripts")
    events = transcript.read_jsonl(directory / "stream.jsonl")
    if "CLAUDE_CONFIG_DIR" in environment.recorded_homes(directory):
        codex = codex_host.copy_rollouts(directory)
    else:
        start, end = parse_moment(run.get("started_at")), parse_moment(run.get("ended_at"))
        codex = collect.collect_codex(environment.codex_home(), spec.work_dir, start, end, directory / "codex") if start and end else []
    calls = transcript.build_tool_calls([*transcript.read_jsonl(directory / "transcripts" / "main.jsonl"), *events],
                                       collect.load_subagents(directory / "transcripts" / "subagents"))
    calls += codex_calls.codex_tool_calls(collect.load_rollouts(directory / "codex", {}))
    collect.collect_assignments(calls, directory / "assignments", spec.repo)
    runner_names = collect.collect_runner_transcripts(calls, directory / "transcripts" / "runner")
    collected = {
        "claude": claude if claude["main"] else previous.get("claude", claude),
        "codex": codex or previous.get("codex", []),
        "runner": runner_names or previous.get("runner", []),
    }
    updated = {**run, "collected": collected}
    write_json(directory / "run.json", updated)
    return updated


def regrade_run(
    spec: RunSpec, task: dict[str, Any], cfg: HarnessConfig, graders: Any = None, recollect_records: bool = False,
) -> dict[str, Any] | None:
    """Re-run grading and metrics for a finished run from its saved results and work repo."""
    run = read_json(spec.result_dir / "run.json")
    if not isinstance(run, dict) or run.get("status") not in FINISHED_STATUSES or not spec.repo.is_dir():
        return None
    if recollect_records:
        run = recollect(spec, run)
    result = analyze(spec, task, run, cfg, graders, regraded=True)
    updated = {key: value for key, value in run.items() if key not in ("grade_error", "cap_violation")}
    if result.get("cap_violation"):
        updated["cap_violation"] = result["cap_violation"]
    if updated != run:
        write_json(spec.result_dir / "run.json", updated)
    return updated
