from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import threading
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import codex_hook_trust  # noqa: E402
from plugin_toggles import automatic_gpt_workers, claude_worker_effort, model_problem, model_setting, option_value, saved_options, service_tier_setting, worker_setting  # noqa: E402
from role_runner_agents import agent_run, chosen_effort, default_host, runner_for  # noqa: E402
from role_runner_child import MODEL_UNAVAILABLE, child_environment, codex_mcp_off, guard_switch_off, host_run_error, kill_group, run_child  # noqa: E402
from role_runner_command import claude_command, claude_tools, codex_command, sandbox_for  # noqa: E402
from role_runner_config import (  # noqa: E402
    ADVISOR_AGENT, ADVISOR_FALLBACKS, AGENT_TARGET, CAPABILITIES, CODEX_HOOKS_MESSAGE, DEFAULT_REVIEW_MODEL, EXIT_EVIDENCE, EXIT_OK,
    EXIT_CAP, EXIT_RUN, EXIT_USAGE, GUARD_SWITCH_MESSAGE, GUARD_UNKNOWN_MESSAGE, HOST_NAMES, MCP_NETWORK_RULE, PREFLIGHT_PROMPT,
    REGISTRY, REVIEW_MODEL_ENV, REVIEW_MODELS, ROLE_DEFINITIONS, SIMPLE_DESIGN, VALIDATION_ROLES, WORKER_MODELS, WORKER_ROUTES,
    ROLE_ENTRY, ROLE_MODEL, ROLE_SENTENCES, ROLES, WRITING_CAPABILITIES, Run, RunnerError, UsageError,
    build_parser,
)
from role_runner_budget import Gate, LIMIT_MARKER  # noqa: E402
from role_runner_evidence import (  # noqa: E402
    claude_init, claude_result, codex_home, json_lines, require_heartbeat, thread_id_from, turns_before, verify_claude, verify_codex,
)
from role_runner_hooks import exchange_hooks, guard_ready, heal_hooks, hooks_for_cwd, is_guard_hook  # noqa: E402
from role_runner_prompt import capability_sentence, compose, compose_capability_prompt, compose_prompt  # noqa: E402
from role_runner_qa_mcp import codex_server_flags, load_qa_servers, review_environment, server_names  # noqa: E402
from role_runner_remote import load_plan, mailbox_environment, serving, worker_mailbox  # noqa: E402
from role_runner_scratch import scratch_folder, snapshot_sources  # noqa: E402
from role_runner_status import KIND_RUN, JobStatus, assignment_purpose  # noqa: E402
from role_runner_validate import premium, validate  # noqa: E402


def app_server_hooks(marker: str, mcp_off: list[str], cwd: str, timeout: int) -> object:
    """Ask a Codex app-server for the folder's hooks, keeping stdin open until it answers, and return the result."""
    command = ["codex", "app-server", *mcp_off]
    try:
        child = subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, encoding="utf-8", errors="replace", cwd=cwd, env=child_environment(marker), start_new_session=True,
        )
    except OSError as error:
        message = f"Cannot start {command[0]} app-server: {error}"
        raise RunnerError(EXIT_RUN, message, {"error": message, "start_failed": True}) from error
    expired = threading.Event()

    def expire() -> None:
        expired.set()
        kill_group(child.pid)

    timer = threading.Timer(timeout, expire)
    timer.start()
    method, reply = "initialize", None
    try:
        method, reply = exchange_hooks(child, cwd)
    except OSError:
        pass
    finally:
        timer.cancel()
        returncode = child.poll()
        kill_group(child.pid)
        child.stdout.close()
        try:
            child.stdin.close()
        except OSError:
            pass
        child.wait()
    if expired.is_set():
        raise RunnerError(EXIT_RUN, f"codex app-server exceeded the {timeout} second timeout")
    if reply is None:
        raise RunnerError(EXIT_RUN, f"codex app-server ended before answering {method} (exit {returncode})")
    if "error" in reply:
        raise RunnerError(EXIT_RUN, f"codex app-server rejected {method}: {str(reply['error'])[:500]}")
    return reply.get("result")


def guard_states(listed: list) -> list[dict]:
    """Return the state of each guard PreToolUse hook in a hooks/list result."""
    return [
        {
            "key": hook.get("key"), "enabled": hook.get("enabled"), "trust": hook.get("trustStatus"),
            "async": hook.get("async"), "matcher": hook.get("matcher"),
        }
        for hook in listed if is_guard_hook(hook)
    ]


def hooks_message(found: list[dict]) -> str:
    """The untrusted-hooks message with the state of each guard hook the app-server listed."""
    states = "; ".join(
        f"trust={hook['trust']}, enabled={hook['enabled']}, async={hook['async']}, matcher={hook['matcher']}" for hook in found
    )
    return f"{CODEX_HOOKS_MESSAGE} (guard hooks listed: {states or 'none'})"


def explain_heartbeat(host: str, marker: str, listing: Callable[[], list] | None = None) -> Callable[[str], tuple[str, dict]]:
    """Return the function that names why a required heartbeat is missing, from what the runner sees: the approval guard
    switch in the environment the child got, then the guard hooks that listing returns, else an unknown cause."""

    def explain(heartbeat: str) -> tuple[str, dict]:
        name = HOST_NAMES[host]
        off = guard_switch_off(host, child_environment(marker))
        if off is not None:
            return GUARD_SWITCH_MESSAGE.format(host=name, variable=off[0], value=off[1]), {"cause": "switch", "switch": off[0]}
        extra: dict = {}
        if listing is not None:
            try:
                listed = listing()
            except RunnerError as error:
                extra = {"hooks_error": str(error)}
            else:
                if not guard_ready(listed):
                    found = guard_states(listed)
                    if any(hook["trust"] != "trusted" or hook["enabled"] is not True for hook in found):
                        return hooks_message(found), {"cause": "untrusted", "hooks": found}
                    extra = {"hooks": found}
        return GUARD_UNKNOWN_MESSAGE.format(host=name, heartbeat=heartbeat), {"cause": "unknown", **extra}

    return explain


def require_hooks_ready(marker: str, mcp_off: list[str], cwd: str, timeout: int) -> list:
    """Require a ready guard PreToolUse hook for the folder, so no assignment runs unguarded; return the hooks it listed."""
    listed = hooks_for_cwd(app_server_hooks(marker, mcp_off, cwd, timeout), cwd)
    if guard_ready(listed):
        return listed
    listed, reason = heal_hooks(marker, mcp_off, cwd, timeout, listed)
    if guard_ready(listed):
        return listed
    found = guard_states(listed)
    evidence = {"cause": "untrusted", "hooks": found, **({"auto_trust": reason} if reason else {})}
    raise RunnerError(EXIT_EVIDENCE, hooks_message(found), evidence)


def discard(path: Path) -> None:
    try:
        path.unlink()
    except FileNotFoundError:
        pass


def preflight_thread(run: Run, cwd: str, mcp_off: list[str], timeout: int) -> Run:
    """Preflight the guard hooks in a fresh thread unless resuming one, require its PreToolUse heartbeat, and return the run on it."""
    if run.resume is None:
        with tempfile.TemporaryDirectory(prefix="role-runner-") as scratch:
            output = str(Path(scratch) / "preflight.txt")
            stdout = run_child(run.target, codex_command(run, cwd, output, mcp_off), PREFLIGHT_PROMPT, cwd, timeout)
        thread_id = thread_id_from(stdout)
        if thread_id is None:
            raise RunnerError(EXIT_EVIDENCE, "No thread.started event with a thread_id in the Codex preflight output")
        run = replace(run, resume=thread_id)
    listing = lambda: hooks_for_cwd(app_server_hooks(run.target, mcp_off, cwd, timeout), cwd)  # noqa: E731
    require_heartbeat("codex", run.resume, explain_heartbeat("codex", run.target, listing))
    return run


def preflight_healing(run: Run, cwd: str, mcp_off: list[str], timeout: int) -> Run:
    """Preflight a fresh thread; when its guard hook did not run because a release left it untrusted, re-trust it from a
    verified official copy and preflight once more."""
    try:
        return preflight_thread(run, cwd, mcp_off, timeout)
    except RunnerError as error:
        if error.code != EXIT_EVIDENCE or run.resume is not None:
            raise
        try:
            listed = hooks_for_cwd(app_server_hooks(run.target, mcp_off, cwd, timeout), cwd)
        except RunnerError as listing_error:
            error.evidence = {**error.evidence, "hooks_error": str(listing_error)}
            raise error from listing_error
        if guard_ready(listed) or not guard_ready(heal_hooks(run.target, mcp_off, cwd, timeout, listed)[0]):
            raise
    return preflight_thread(run, cwd, mcp_off, timeout)


def scratch_mailbox(run: Run, scratch: Path) -> Path | None:
    """A QA run's mailbox lies in its scratch folder, the one folder its sandbox lets it write."""
    return scratch / "remote" if run.remote_plan is not None else None


def writing_environment(run: Run, mailbox: Path | None) -> dict:
    from structure_write_guard import SCOPE_ENV

    environment = mailbox_environment(mailbox).get("extra_env", {})
    environment[SCOPE_ENV] = run.sql_additions
    return {"extra_env": environment}


def run_codex(
    args: argparse.Namespace, run: Run, prompt: str, cwd: str, mcp_off: list[str], mailbox: Path | None = None,
) -> dict:
    """Run a Codex child and verify it: a writing run in its workspace-write sandbox, a read-only run in a scratch folder
    that holds its only writable path and is removed on every exit."""
    if run.writing:
        with serving(run, mailbox, Path(cwd), None, args.timeout) as service:
            stdout = run_child(
                run.target, codex_command(run, cwd, args.result, mcp_off), prompt, cwd, args.timeout,
                on_line=getattr(args, "on_line", None), **writing_environment(run, mailbox),
            )
        return {**verify_codex(stdout, run.model, run.effort, sandbox_for(run)), **(service.evidence() if service else {})}
    with scratch_folder(cwd, run.add_dirs) as scratch:
        sources = snapshot_sources(cwd, scratch) if run.validation else None
        since_turn = turns_before(run.resume) if run.resume is not None else 0
        command = codex_command(run, cwd, args.result, mcp_off, scratch)
        mailbox = scratch_mailbox(run, scratch)
        with serving(run, mailbox, scratch / "repo", sources, args.timeout) as service:
            stdout = run_child(run.target, command, prompt, cwd, args.timeout, scratch, getattr(args, "on_line", None),
                               **review_environment(run.qa_servers, mailbox_environment(mailbox)))
        evidence = verify_codex(stdout, run.model, run.effort, sandbox_for(run), scratch, since_turn)
        return {**evidence, **(service.evidence() if service else {})}


def execute_codex(args: argparse.Namespace, run: Run, prompt: str, cwd: str, mailbox: Path | None = None) -> dict:
    """A writing run preflights a fresh thread and resumes it; a read-only run checks hooks/list, then runs once. An
    implementation run's mailbox joins its writable folders."""
    if mailbox is not None:
        run = replace(run, add_dirs=(*run.add_dirs, mailbox.as_posix()))
    mcp_off = [] if run.mcp else codex_mcp_off(run.target, cwd, args.timeout, tuple(server_names(run.qa_servers)))
    mcp_off += codex_server_flags(run.qa_servers)
    if run.writing:
        run = preflight_healing(run, cwd, mcp_off, args.timeout)
    else:
        ready = require_hooks_ready(run.target, mcp_off, cwd, args.timeout)
        if run.resume is not None:
            require_heartbeat("codex", run.resume, explain_heartbeat("codex", run.target, lambda: ready))
    evidence = run_codex(args, run, prompt, cwd, mcp_off, mailbox)
    if not run.writing and evidence["tool_calls"]:
        fresh = lambda: hooks_for_cwd(app_server_hooks(run.target, mcp_off, cwd, args.timeout), cwd)  # noqa: E731
        require_heartbeat("codex", evidence["session"], explain_heartbeat("codex", run.target, fresh))
    result_path = Path(args.result)
    if not result_path.is_file() or not result_path.read_text(encoding="utf-8").strip():
        raise RunnerError(EXIT_EVIDENCE, f"Codex wrote no answer at {result_path}")
    return evidence


def claude_outcome(
    run: Run, stdout: str, command: list[str] | None = None, init: dict | None = None, scratch: Path | None = None,
    session: str | None = None,
) -> tuple[dict, dict]:
    result = claude_result(stdout)
    if result.get("is_error"):
        detail = str(result.get("result"))[:2000]
        raise host_run_error(f"Claude reported an error: {detail}", detail)
    return result, verify_claude(result, run.model, run.effort, command, init, scratch, run.validation, session)


def run_claude(args: argparse.Namespace, run: Run, prompt: str, cwd: str, mailbox: Path | None = None) -> tuple[dict, dict]:
    """Run a Claude child and return its result and verified evidence. A read-only run starts in a scratch folder under a
    sandbox that confines its writes to that folder, and the folder is removed on every exit."""
    if run.writing:
        command = claude_command(run, mailbox=mailbox)
        with serving(run, mailbox, Path(cwd), None, args.timeout) as service:
            stdout = run_child(run.target, command, prompt, cwd, args.timeout, on_line=getattr(args, "on_line", None),
                               **writing_environment(run, mailbox))
        result, evidence = claude_outcome(run, stdout)
        return result, {**evidence, **(service.evidence() if service else {})}
    session = run.resume or str(uuid.uuid4())
    with scratch_folder(cwd, run.add_dirs, session) as scratch:
        sources = snapshot_sources(cwd, scratch) if run.validation else None
        command = claude_command(run, scratch, session)
        mailbox = scratch_mailbox(run, scratch)
        with serving(run, mailbox, scratch / "repo", sources, args.timeout) as service:
            stdout = run_child(run.target, command, prompt, scratch.as_posix(), args.timeout, scratch,
                               getattr(args, "on_line", None), **review_environment(run.qa_servers, mailbox_environment(mailbox)))
        result, evidence = claude_outcome(run, stdout, command, claude_init(stdout), scratch, session)
        return result, {**evidence, **(service.evidence() if service else {})}


def execute_claude(args: argparse.Namespace, run: Run, prompt: str, cwd: str, mailbox: Path | None = None) -> dict:
    result, evidence = run_claude(args, run, prompt, cwd, mailbox)
    require_heartbeat("claude", evidence["session"], explain_heartbeat("claude", run.target))
    text = result.get("result")
    if not isinstance(text, str) or not text.strip():
        raise RunnerError(EXIT_EVIDENCE, "Claude returned no answer")
    Path(args.result).write_text(text, encoding="utf-8")
    return evidence


def execute(args: argparse.Namespace, run: Run, root: Path, cwd: str) -> dict:
    """Run the target, verify its evidence, and return the verified evidence."""
    result_path = Path(args.result)
    try:
        assignment = Path(args.assignment).read_text(encoding="utf-8")
        prompt = compose(run, args, root, cwd, assignment_text=assignment)
    except (OSError, ValueError) as error:
        raise RunnerError(EXIT_RUN, f"Cannot compose the prompt: {error}") from error
    if run.writing and run.remote_eligible:
        from structure_write_guard import assignment_scope

        run = replace(run, sql_additions=assignment_scope(assignment))
    discard(result_path)
    with worker_mailbox(run, cwd) as mailbox:
        if run.runner == "claude":
            return execute_claude(args, run, prompt, cwd, mailbox)
        try:
            return execute_codex(args, run, prompt, cwd, mailbox)
        except RunnerError:
            discard(result_path)
            raise


def status(run: Run | None, verified: bool, evidence: dict, code: int) -> str:
    return json.dumps(
        {
            "role": run.role if run else None,
            "capability": run.capability if run else None,
            "agent": run.agent if run else None,
            "fallback": run.fallback if run else False,
            "runner": run.runner if run else None,
            "model": run.model if run else None,
            "effort": run.effort if run else None,
            "verified": verified, "evidence": evidence, "exit": code,
            **({"user_requested": True} if run and run.user_requested else {}),
            **({"validation": True} if run and run.validation else {}),
            **({"service_tier": run.service_tier} if run and run.service_tier else {}),
            **({"qa_mcp": server_names(run.qa_servers)} if run and run.qa_servers else {}),
        },
        ensure_ascii=False,
    )


def capability_model(target: str, host: str) -> str:
    """Return the configured review model for a review primary, or its entry model."""
    entry = CAPABILITIES[target][host]["primary"]
    if target == "review":
        model, notice = model_setting("review_model", option_value("review_model") or os.environ.get(REVIEW_MODEL_ENV))
        if notice:
            print(f"role_runner: {notice}", file=sys.stderr)
        return model
    return entry["model"]


def capability_fallback(target: str, host: str, primary: str) -> dict:
    """Use the GPT fallback when the configured Claude Code review model is a Claude model."""
    if target == "review" and host == "claude" and runner_for(primary) == "claude":
        return REGISTRY["runner"]["review_cross_family_fallback"]
    return CAPABILITIES[target][host]["fallback"]


def default_reviewer_model() -> str:
    model = option_value("review_model") or os.environ.get(REVIEW_MODEL_ENV)
    model, notice = model_setting("review_model", model)
    if notice:
        print(f"role_runner: {notice}", file=sys.stderr)
    return model


def advisor_run(args: argparse.Namespace, host: str, fallback: bool) -> Run:
    primary = REGISTRY["claude_agents"][ADVISOR_AGENT]
    alternatives = tuple(entry for entry in ADVISOR_FALLBACKS[host] if not (
        args.main_is_opus and host == "claude" and entry["model"] == REGISTRY["pins"]["claude-opus"]
    ))
    if args.main_is_opus and host != "claude":
        raise UsageError("--main-is-opus is for a Claude Code main session")
    if args.resume or args.model not in (None, primary["model"]) or args.effort not in (None, primary["effort"]):
        alternatives = ()
    if fallback:
        if not alternatives or args.model or args.effort:
            raise UsageError("advisor fallback uses its pinned settings and starts a fresh session")
        entry, *alternatives = alternatives
    else:
        entry = primary
    model = args.model or entry["model"]
    return Run(
        target="advisor", role="advisor", capability=None, fallback=fallback, runner=runner_for(model),
        model=model, effort=chosen_effort(args.effort, entry, model, args.user_requested), writing=False,
        add_dirs=(), resume=args.resume, instructions=None, alternatives=tuple(alternatives),
    )


def validation_run(args: argparse.Namespace) -> Run:
    key = "gpt_author" if args.author_family == "gpt" else "hard" if args.hard else "default"
    entry = VALIDATION_ROLES[args.role][key]
    model = args.model or entry["model"]
    return Run(
        target=args.role, role=args.role, capability=None, fallback=False, runner=runner_for(model),
        model=model, effort=chosen_effort(args.effort, entry, model, args.user_requested), writing=False,
        add_dirs=(), resume=args.resume, instructions=None,
    )


def _implementation_worker() -> str:
    value = os.environ.get("CLAUDE_PLUGIN_OPTION_IMPLEMENTATION_WORKER")
    if value is None:
        saved, _ = saved_options(("implementation_worker",))
        value = saved.get("implementation_worker")
    return value.strip().lower() if isinstance(value, str) and value.strip() else "auto"


def worker_cell_entry(args: argparse.Namespace, host: str) -> dict:
    route = WORKER_ROUTES[args.worker_cell]
    setting = _implementation_worker() if host == "claude" else "auto"
    codex_model, codex_effort, notice = worker_setting(host) if host == "codex" or setting == "codex" else ("auto", "high", None)
    if notice and notice.startswith("Cannot use"):
        raise UsageError(notice)
    if args.fallback or args.last_fallback:
        fixed = setting if setting != "auto" else codex_model
        if fixed != "auto":
            raise UsageError(f"The worker route {fixed} is fixed; stop and report the failure, or request a new model explicitly; no fallback ran")
        if args.last_fallback and "last_fallback" not in route:
            raise UsageError(f"The worker cell {args.worker_cell} has no last fallback; continue in the main session")
        return route["last_fallback" if args.last_fallback else "fallback"]
    if host == "codex" and codex_model != "auto":
        return {"model": codex_model, "effort": codex_effort, "max_effort": REGISTRY["runner"]["max_effort"]}
    if setting == "codex":
        if codex_model != "auto":
            if runner_for(codex_model) != "codex":
                raise UsageError(f"implementation_worker=codex conflicts with configured model {codex_model}; stop and choose a Codex model")
            return {"model": codex_model, "effort": codex_effort, "max_effort": REGISTRY["runner"]["max_effort"]}
    if setting in ("claude", "codex"):
        return next(entry for entry in route.values() if runner_for(entry["model"]) == setting)
    if setting != "auto":
        model = REGISTRY["pins"].get(f"claude-{setting}", REGISTRY["pins"]["gpt-sol"] if setting == "sol" else setting)
        problem = model_problem(model)
        if problem:
            raise UsageError(f"Cannot use implementation_worker {setting}: {problem}; stop and correct the option")
        if runner_for(model) == "claude":
            effort, _ = claude_worker_effort()
            return {"model": model, "effort": effort, "max_effort": effort}
        gpt = next(entry for entry in route.values() if runner_for(entry["model"]) == "codex")
        return {**gpt, "model": model}
    return route["primary"]


def resolve(args: argparse.Namespace) -> Run:
    target = args.role
    host = args.host or default_host()
    if args.user_requested and args.model and args.effort is None:
        levels = REGISTRY["effort_rules"].get(args.model, ())
        if len(levels) == 1:
            args = argparse.Namespace(**vars(args))
            args.effort = levels[0]
    if target == "advisor" or target == AGENT_TARGET and host == "claude" and args.name == ADVISOR_AGENT:
        return advisor_run(args, host, args.fallback)
    if target in VALIDATION_ROLES:
        return validation_run(args)
    if target == AGENT_TARGET:
        if host == "claude" and args.name == "hei5enbug-agent-setup:worker":
            setting = _implementation_worker()
            if setting != "auto" and not (args.user_requested and args.model):
                raise UsageError(f"The worker route {setting} is fixed; stop and report the failure; no fallback ran")
        if host == "codex" and args.name == "worker":
            configured, _, notice = worker_setting("codex")
            if not (args.user_requested and args.model) and (configured != "auto" or notice and notice.startswith("Cannot use")):
                raise UsageError(f"The worker model {configured} is fixed; stop and report the failure; no fallback ran")
        return agent_run(args, host)
    if target in ROLES:
        model = args.model or (default_reviewer_model() if target == "reviewer" else ROLE_MODEL)
        entry = ROLE_ENTRY
        if target == "worker" and (host == "codex" or args.host == "claude"
                                   or (args.host is None and default_host() == "claude" and _implementation_worker() == "codex")):
            setting, effort, notice = worker_setting(host)
            override = bool(args.user_requested and args.model)
            route = _implementation_worker() if host == "claude" else "auto"
            if route not in ("auto", "codex") and not override:
                chosen = REGISTRY["pins"].get(f"claude-{route}", REGISTRY["pins"]["gpt-sol"] if route == "sol" else route)
                if route == "claude" or runner_for(chosen) != "codex":
                    raise UsageError(f"The worker route {route} is fixed; stop and use the selected Claude model")
                problem = model_problem(chosen)
                if problem:
                    raise UsageError(f"Cannot use implementation_worker {route}: {problem}; stop and correct the option")
                setting, effort, notice = chosen, REGISTRY["runner"]["effort"], None
            if notice and not (override and notice.startswith("Cannot use")):
                print(f"role_runner: {notice}", file=sys.stderr)
                if notice.startswith("Cannot use"):
                    raise UsageError(notice)
            if setting == "auto":
                choices = automatic_gpt_workers(REGISTRY)
                if host == "claude" and args.model not in choices and not (args.user_requested and args.model):
                    raise UsageError(f"codex_worker_model=auto requires --model {' or '.join(choices)} for this assignment")
            elif not args.user_requested or args.model is None:
                if args.model not in (None, setting):
                    raise UsageError(f"codex_worker_model={setting} fixes the worker model; omit --model or pass {setting}")
                if host == "claude" and runner_for(setting) != "codex":
                    raise UsageError(f"The Codex worker route conflicts with configured model {setting}; stop and choose a Codex model")
                model = setting
            entry = {**entry, "effort": effort}
        return Run(
            target=target, role=target, capability=None, fallback=False, runner=runner_for(model), model=model,
            effort=chosen_effort(args.effort, entry, model, args.user_requested), writing=target == "worker", add_dirs=tuple(args.add_dirs),
            resume=args.resume, instructions=None,
        )
    if args.worker_cell:
        entry = worker_cell_entry(args, host)
        return Run(
            target=target, role=None, capability=target, fallback=args.fallback or args.last_fallback,
            runner=runner_for(entry["model"]),
            model=entry["model"], effort=chosen_effort(args.effort, entry, entry["model"], args.user_requested),
            writing=True, add_dirs=tuple(args.add_dirs), resume=args.resume, instructions=Path(args.instructions), mcp=args.mcp,
        )
    if target == "implementation" and host == "claude" and args.fallback:
        setting = _implementation_worker()
        if setting != "auto" and not (args.user_requested and args.model):
            raise UsageError(f"The worker route {setting} is fixed; stop and report the failure; no fallback ran")
    if target == "implementation" and host == "codex" and args.fallback and not (args.user_requested and args.model):
        setting, _, notice = worker_setting("codex")
        if setting != "auto" or notice and notice.startswith("Cannot use"):
            raise UsageError(f"The worker model {setting} is fixed; stop and report the failure; no fallback ran")
    primary = capability_model(target, host)
    entry = capability_fallback(target, host, primary) if args.fallback else CAPABILITIES[target][host]["primary"]
    if target == "design" and not args.fallback and args.model in SIMPLE_DESIGN:
        entry = {**SIMPLE_DESIGN[args.model], "via": "runner"}
    if entry["via"] != "runner" and args.model is None and not args.user_requested:
        raise UsageError(
            f"The {host} {'fallback' if args.fallback else 'primary'} entry of {target} has via {entry['via']!r}; "
            "the runner runs only via 'runner'. Use the agent route or the main session."
        )
    model = args.model or (entry["model"] if args.fallback else primary)
    if args.fallback and args.model is None and runner_for(model) == runner_for(primary):
        raise UsageError(f"The fallback {model} of {target} must be the other model family from its primary {primary}")
    return Run(
        target=target, role=None, capability=target, fallback=args.fallback, runner=runner_for(model), model=model,
        effort=chosen_effort(args.effort, entry, model, args.user_requested), writing=target in WRITING_CAPABILITIES,
        add_dirs=tuple(args.add_dirs), resume=args.resume, instructions=Path(args.instructions), mcp=args.mcp,
    )


def is_uuid(value: str) -> bool:
    try:
        return str(uuid.UUID(value)) == value.lower()
    except ValueError:
        return False


def chosen_service_tier(args: argparse.Namespace, run: Run) -> str | None:
    """The service tier of a Codex run: the option when given, else the `codex_service_tier` setting; a Claude run has none."""
    if run.runner != "codex":
        return None
    if args.service_tier:
        return args.service_tier
    try:
        return service_tier_setting()
    except ValueError as error:
        raise UsageError(str(error)) from error


def _model_refusals() -> dict[str, str]:
    from approval_state_store import session_key
    from reserved_cli_model import refusals
    from role_runner_child import parent_session
    from role_runner_evidence import claude_home, find_rollout

    host, _, session = (parent_session(os.environ) or "").partition(":")
    if not session_key(session):
        return {}
    if host == "codex":
        path = find_rollout(session)
    elif host == "claude":
        path = next((claude_home() / "projects").glob(f"*/{session}.jsonl"), None)
    else:
        path = None
    return refusals({"transcript_path": str(path)}) if path else {}


def plan(args: argparse.Namespace) -> Run:
    validate(args)
    run = replace(resolve(args), user_requested=args.user_requested,
                  images=tuple(Path(image).resolve().as_posix() for image in args.images),
                  qa_servers=load_qa_servers(args.qa_mcp) if args.qa_mcp is not None else ())
    alias = REGISTRY["pins"].get(f"claude-{run.model}")
    if alias:
        run = replace(run, model=alias)
    if premium(run.model) or any(premium(entry["model"]) for entry in run.alternatives):
        refused = _model_refusals()
        if sentence := next((refused[family] for family in refused if family in run.model), None):
            raise UsageError(f'The user prohibited {run.model} with "{sentence}". Stop until the user permits it again.')
        if refused:
            run = replace(run, alternatives=tuple(entry for entry in run.alternatives
                                                 if not any(family in entry["model"] for family in refused)))
    if premium(run.model) and args.model and not args.user_requested:
        hard_pin = VALIDATION_ROLES.get(run.role, {}).get("hard", {})
        registry_worker = run.target == "worker" and run.model in WORKER_MODELS
        if run.model != hard_pin.get("model") and not registry_worker:
            raise UsageError(f"{run.model} requires --user-requested with the user's approval for this run")
    run = replace(run, service_tier=chosen_service_tier(args, run))
    if run.runner == "claude" and not run.writing and run.resume is not None and not is_uuid(run.resume):
        raise UsageError("--resume for a read-only Claude run must name the session id (a UUID) that a previous run reported")
    if run.writing and run.runner == "claude" and not run.add_dirs and run.agent is None:
        label = f"capability {run.capability}" if run.capability else f"role {run.role}"
        raise UsageError(f"The Claude path of the writing {label} needs --add-dir for each directory it may edit")
    if run.writing and len(args.assignment) > 1:
        raise UsageError("Several assignment and result pairs are allowed only for a read-only target")
    return replace(run, remote_plan=load_plan(args, run))


def run_pair(
    args: argparse.Namespace, run: Run, root: Path, cwd: str, assignment: str, result: str, job: JobStatus,
) -> tuple[int, str, str | None]:
    """Run one assignment and result pair as a single run would, keeping its status file; return its exit code, status
    line, and error text."""
    job.admit()
    pair = argparse.Namespace(**{**vars(args), "assignment": assignment, "result": result, "on_line": job.line})
    outcome = (EXIT_RUN, "", "the runner stopped before the run ended")
    try:
        outcome = settle_pair(pair, run, root, cwd)
        return outcome
    finally:
        job.finish(outcome[0], outcome[2])


def settle_pair(pair: argparse.Namespace, run: Run, root: Path, cwd: str) -> tuple[int, str, str | None]:
    alternatives = iter(run.alternatives)
    while True:
        try:
            evidence = execute(pair, run, root, cwd)
        except RunnerError as error:
            if run.target in ("review", "reviewer") and not run.user_requested and run.runner == "claude":
                configured, _ = model_setting("review_model", option_value("review_model") or os.environ.get(REVIEW_MODEL_ENV))
                configured = REGISTRY["pins"].get(f"claude-{configured}", configured)
                if (configured == run.model and run.model in str(error) and MODEL_UNAVAILABLE.search(str(error))
                        and run.model != DEFAULT_REVIEW_MODEL):
                    print(f"role_runner: Ignored review_model {run.model}: {error}; trying {DEFAULT_REVIEW_MODEL}", file=sys.stderr)
                    run = replace(run, runner=runner_for(DEFAULT_REVIEW_MODEL), model=DEFAULT_REVIEW_MODEL)
                    continue
            if error.evidence.get("model_unavailable") or error.evidence.get("start_failed"):
                entry = next(alternatives, None)
                if entry is not None:
                    print(f"role_runner: {run.model} unavailable; trying {entry['model']}", file=sys.stderr)
                    run = replace(run, fallback=True, runner=runner_for(entry["model"]), model=entry["model"],
                                  effort=entry["effort"], service_tier=None)
                    try:
                        run = replace(run, service_tier=chosen_service_tier(pair, run))
                    except UsageError as tier_error:
                        return EXIT_USAGE, status(run, False, {"error": str(tier_error)}, EXIT_USAGE), str(tier_error)
                    continue
            return error.code, status(run, False, error.evidence, error.code), str(error)
        except OSError as error:
            message = f"Cannot handle the result file: {error}"
            return EXIT_RUN, status(run, False, {"error": message}, EXIT_RUN), message
        return EXIT_OK, status(run, True, evidence, EXIT_OK), None


def run_gated(gate: Gate, args: argparse.Namespace, run: Run, root: Path, cwd: str, index: int, assignment: str, result: str):
    """Run one pair once the request budget admits it; a denied pair ends with the cap exit code and the denial."""
    run_id = f"runner-{os.getpid()}-{index}"
    job = JobStatus(KIND_RUN, run.agent or run.role or run.capability or run.target, run.model, run.effort,
                    assignment_purpose(assignment, run.target, getattr(args, "label", None)), assignment=assignment)
    reason = gate.acquire(run_id, lambda: job.start(queued=True))
    if reason is not None:
        queued = reason.startswith(LIMIT_MARKER)
        if queued and not job.started:
            job.start(queued=True)
        job.finish(EXIT_CAP, reason, queued=queued)
        return EXIT_CAP, status(run, False, {"error": reason, "cap": True}, EXIT_CAP), reason
    outcome = (EXIT_RUN, "", None)
    try:
        outcome = run_pair(args, run, root, cwd, assignment, result, job)
        return outcome
    finally:
        gate.release(run_id, outcome[0] == EXIT_OK)


def main(argv: list[str] | None = None) -> int:
    root = Path(__file__).resolve().parents[1]
    try:
        parser = build_parser()
        parser.add_argument("--label", help="Work board purpose when the assignment has no Task line")
        args = parser.parse_args(argv)
        run = plan(args)
    except UsageError as error:
        print(f"role_runner: {error}", file=sys.stderr)
        print(status(None, False, {"error": str(error)}, EXIT_USAGE))
        return EXIT_USAGE
    cwd = os.getcwd()
    pairs = list(zip(args.assignment, args.result))
    gate = Gate(run)
    if len(pairs) == 1:
        outcomes = [run_gated(gate, args, run, root, cwd, 0, *pairs[0])]
    else:
        with ThreadPoolExecutor(max_workers=len(pairs)) as pool:
            outcomes = list(pool.map(lambda item: run_gated(gate, args, run, root, cwd, item[0], *item[1]), enumerate(pairs)))
    for _, line, error in outcomes:
        if error is not None:
            print(f"role_runner: {error}", file=sys.stderr)
        print(line)
    return max(code for code, _, _ in outcomes)


if __name__ == "__main__":
    sys.exit(main())
