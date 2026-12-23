"""The Codex host: an isolated CODEX_HOME that holds only the exported plugin, the `codex exec` command, and run records.

A run never reads or loads the user's own Codex configuration or installed plugins. It gets an empty CODEX_HOME
inside the run's result folder, a symlink to the credential file (never opened), and the plugin installed from the
exported revision through a marketplace entry that points at the export."""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
from pathlib import Path
from typing import Any, Mapping, Sequence

from . import caps, codex_calls, codex_trust, collect, environment, loop_metrics, scripted_user, transcript, usage
from .command import main_model
from .config import CODEX_EFFORT, HOST_CODEX, PLUGIN_NAME, USAGE_LIMIT_PATTERN, HarnessConfig
from .matrix import RunSpec, read_json, write_json

AUTH_HOME_VAR = "HARNESS_CODEX_AUTH_HOME"
AUTH_NAME = "auth.json"
CODEX_HOME_NAME = "codex-home"
ZDOTDIR_NAME = "zdotdir"
ZPROFILE_NAME = ".zprofile"
SETUP_RECORD = "codex-setup.json"
AGENTS_DIR_NAME = "agents"
ROLE_SOURCE_DIR = "standalone-agents"
ROLE_SOURCE_PREFIX = "codex-"
DEFAULT_MARKETPLACE = "hei5enbug"
SETUP_TIMEOUT_SECONDS = 180.0
SETUP_TAIL = 400
NONINTERACTIVE_APPROVAL = ("-c", 'approval_policy="never"')
APPROVAL_HANDLING = (
    "codex exec runs with approval_policy never and the danger-full-access sandbox, the same as the owner's Codex "
    "setting, so the plugin's Claude routes reach the network and the Claude config folder; no approver stands in, "
    "and the plugin's approval guard is off on both hosts in measurement runs"
)


class CodexSetupError(RuntimeError):
    pass


def auth_home(env: Mapping[str, str] | None = None) -> Path:
    source = os.environ if env is None else env
    return Path(source.get(AUTH_HOME_VAR) or environment.codex_home(source))


def marketplace_name(plugin_dir: str) -> str:
    data = read_json(Path(plugin_dir) / ".agents" / "plugins" / "marketplace.json", {})
    return str(data.get("name") or DEFAULT_MARKETPLACE) if isinstance(data, dict) else DEFAULT_MARKETPLACE


def build_codex_command(cfg: HarnessConfig, variant: dict[str, Any], prompt: str, repo: Path) -> list[str]:
    """The agent command. The prompt follows `--`, so a prompt that starts with a dash is not read as an option."""
    return [
        cfg.codex_bin, "exec", "--json", "-m", main_model(variant, HOST_CODEX), "-c", f'model_reasoning_effort="{CODEX_EFFORT}"',
        "--dangerously-bypass-hook-trust", *NONINTERACTIVE_APPROVAL, "-s", "danger-full-access", "-C", str(repo), "--", prompt,
    ]


def build_codex_resume(cfg: HarnessConfig, variant: dict[str, Any], session_id: str, reply: str) -> list[str]:
    """The command that resumes a Codex session with a scripted user's reply. `exec resume` takes no `-s` or `-C`: the sandbox
    is set with `-c` and the working folder is the process folder."""
    return [
        cfg.codex_bin, "exec", "resume", "--json", "-m", main_model(variant, HOST_CODEX), "-c",
        f'model_reasoning_effort="{CODEX_EFFORT}"', "-c", 'sandbox_mode="danger-full-access"',
        "--dangerously-bypass-hook-trust", *NONINTERACTIVE_APPROVAL, session_id, reply,
    ]


def setup_commands(cfg: HarnessConfig, plugin_dir: str | None, domain_plugin: Mapping[str, str] | None = None) -> list[list[str]]:
    """The two commands that install the exported plugin; none for a run that loads no plugin."""
    if plugin_dir is None:
        return []
    plugins = [(PLUGIN_NAME, plugin_dir, marketplace_name(plugin_dir))]
    if domain_plugin:
        name = domain_plugin["name"]
        plugins.append((name, domain_plugin["path"], name))
    return [command for name, path, marketplace in plugins for command in (
        [cfg.codex_bin, "plugin", "marketplace", "add", path],
        [cfg.codex_bin, "plugin", "add", f"{name}@{marketplace}"],
    )]


def host_env(result_dir: Path) -> dict[str, str]:
    result_dir = result_dir.absolute()
    return {
        "CODEX_HOME": str(result_dir / CODEX_HOME_NAME),
        "CLAUDE_CONFIG_DIR": str(environment.claude_config_dir().absolute()),
        "CLAUDE_CODE_PLUGIN_CACHE_DIR": str(result_dir / environment.CLAUDE_HOME_NAME / "plugins"),
        "ZDOTDIR": str(result_dir / ZDOTDIR_NAME),
    }


def link_auth(result_dir: Path, source_home: Path) -> Path:
    """Symlink the credential file into the run's CODEX_HOME. The file is neither read nor copied nor printed."""
    target = source_home / AUTH_NAME
    if not os.path.lexists(target):
        raise CodexSetupError(f"no Codex credential file at {target}; set {AUTH_HOME_VAR} to the folder that holds {AUTH_NAME}")
    link = result_dir / CODEX_HOME_NAME / AUTH_NAME
    link.parent.mkdir(parents=True, exist_ok=True)
    if os.path.lexists(link):
        link.unlink()
    os.symlink(target, link)
    return link


def write_zprofile(zdotdir: Path, path: str | None) -> None:
    """Make a zsh login shell that starts with this ZDOTDIR end with the run's PATH, after `path_helper` reorders it."""
    zdotdir.mkdir(parents=True, exist_ok=True)
    if path:
        (zdotdir / ZPROFILE_NAME).write_text(f"export PATH={shlex.quote(path)}\n", encoding="utf-8")


def install_role_files(result_dir: Path, plugin_dir: str) -> list[str]:
    """Write the plugin's bundled Codex role files into the run's CODEX_HOME before the main session starts.

    The plugin's session hook writes the same files, but only for the next session, so the first session of a run would
    list no `agent_type` in its `spawn_agent` tool. A file that exists stays. Returns the installed role names."""
    agents = result_dir / CODEX_HOME_NAME / AGENTS_DIR_NAME
    plugin = Path(plugin_dir)
    sources = {source.name.removeprefix(ROLE_SOURCE_PREFIX): source
               for source in (plugin / ROLE_SOURCE_DIR).glob(f"{ROLE_SOURCE_PREFIX}*.toml")}
    reader = plugin / ".codex" / "agents" / "browser-reader.toml"
    if reader.is_file():
        sources.setdefault(reader.name, reader)
    installed = []
    for filename, source in sorted(sources.items()):
        target = agents / filename
        if target.exists():
            continue
        agents.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        installed.append(target.stem)
    return installed


def tail(text: str | None) -> str:
    return (text or "")[-SETUP_TAIL:]


def prepare_home(
    cfg: HarnessConfig, result_dir: Path, plugin_dir: str | None, env: Mapping[str, str], source_home: Path | None = None,
    repo: Path | None = None, domain_plugin: Mapping[str, str] | None = None, *, require_auth: bool = True,
) -> dict[str, Any]:
    """Create CODEX_HOME and the ZDOTDIR, link the credentials, install the exported plugin, and trust its hooks there.
    A run with no plugin directory installs nothing and trusts no hook.

    `repo` is the folder the hooks are listed for; it defaults to the result folder. Returns the record."""
    if domain_plugin and not Path(domain_plugin["path"]).is_dir():
        raise CodexSetupError("the required domain glossary plugin directory is missing")
    write_zprofile(result_dir / ZDOTDIR_NAME, env.get("PATH"))
    source_home = source_home or auth_home(os.environ)
    (result_dir / CODEX_HOME_NAME).mkdir(exist_ok=True)
    auth = None
    if require_auth or os.path.lexists(source_home / AUTH_NAME):
        link_auth(result_dir, source_home.absolute())
        auth = "symlink"
    question_hook = result_dir / CODEX_HOME_NAME / "hooks.json"
    if question_hook.is_file():
        try:
            codex_trust.trust_question_hook(cfg.codex_bin, env, str(repo or result_dir), question_hook)
        except codex_trust.HookTrustError as error:
            raise CodexSetupError(f"trusting the scripted question hook failed: {error}") from error
    if plugin_dir is None:
        record = {"steps": [], "plugin": "none", "codex_home": CODEX_HOME_NAME, "auth": auth}
        write_json(result_dir / SETUP_RECORD, record)
        return record
    steps: list[dict[str, Any]] = []
    for argv in setup_commands(cfg, plugin_dir, domain_plugin):
        try:
            done = subprocess.run(argv, env=dict(env), cwd=result_dir, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                  timeout=SETUP_TIMEOUT_SECONDS, check=False)
        except (OSError, subprocess.TimeoutExpired) as error:
            raise CodexSetupError(f"{' '.join(argv[1:4])} did not run: {error}") from error
        steps.append({"argv": argv, "returncode": done.returncode, "stdout_tail": tail(done.stdout), "stderr_tail": tail(done.stderr)})
        if done.returncode != 0:
            write_json(result_dir / SETUP_RECORD, {"steps": steps})
            raise CodexSetupError(f"{' '.join(argv[1:4])} exited {done.returncode}: {tail(done.stderr).strip()}")
    roles = install_role_files(result_dir, plugin_dir)
    try:
        trusted = codex_trust.trust_plugin_hooks(cfg.codex_bin, env, str(repo or result_dir))
    except codex_trust.HookTrustError as error:
        write_json(result_dir / SETUP_RECORD, {"steps": steps, "hook_trust_error": str(error)})
        raise CodexSetupError(f"trusting the plugin's hooks failed: {error}") from error
    record = {"steps": steps, "hook_trust": {"trusted": trusted}, "roles": roles, "codex_home": CODEX_HOME_NAME, "auth": auth,
              "marketplace": marketplace_name(plugin_dir)}
    write_json(result_dir / SETUP_RECORD, record)
    return record


def copy_rollouts(result_dir: Path) -> list[str]:
    """Copy every rollout the run's CODEX_HOME holds (the main session and any child) into `codex/`."""
    copied: list[str] = []
    for rollout in sorted((result_dir / CODEX_HOME_NAME / "sessions").rglob("rollout-*.jsonl")):
        (result_dir / "codex").mkdir(parents=True, exist_ok=True)
        shutil.copy2(rollout, result_dir / "codex" / rollout.name)
        copied.append(rollout.name)
    return copied


def session_start(rollout: dict[str, Any]) -> str:
    for event in rollout.get("events", []):
        if event.get("type") == "session_meta":
            payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
            return str(payload.get("timestamp") or event.get("timestamp") or "")
    return ""


def label_rollouts(
    rollouts: list[dict[str, Any]], question_exchanges: Sequence[dict[str, Any]] = (),
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Name the main rollout (the earliest session) `main`; a child gets the role its status line in the main calls names.

    Returns the labelled rollouts and the tool calls, where the main session's calls have source `main`."""
    ordered = sorted(rollouts, key=session_start)
    if not ordered:
        return [], []
    main = {**ordered[0], "role": "main"}
    _, report_index = answer_record(main["events"])
    main_calls = [{**call, "source": "main"} for call in codex_calls.rollout_tool_calls(
        main["events"], "main", main["name"], report_index=report_index, question_exchanges=question_exchanges)]
    roles = collect.rollout_roles(main_calls)
    native = {call["input"]["agent_path"]: call for call in main_calls
              if call["name"] == codex_calls.NATIVE_AGENT_TOOL and not call["is_error"]}
    labelled, calls = [main], list(main_calls)
    for rollout in ordered[1:]:
        launch = native.get(native_agent_path(rollout["events"]))
        role = launch["input"]["subagent_type"] if launch else roles.get(rollout["name"], "unknown")
        child = {**rollout, "role": role}
        labelled.append(child)
        child_calls = codex_calls.rollout_tool_calls(child["events"], child["role"], child["name"])
        calls += [{**call, "parent": launch["id"]} for call in child_calls] if launch else child_calls
    return labelled, calls


def payload_of(event: dict[str, Any]) -> dict[str, Any]:
    return event.get("payload") if isinstance(event.get("payload"), dict) else {}


def native_agent_path(events: list[dict[str, Any]]) -> str | None:
    meta = next((payload_of(event) for event in events if event.get("type") == "session_meta"), {})
    source = meta.get("source")
    spawn = source.get("subagent", {}).get("thread_spawn", {}) if isinstance(source, dict) else {}
    return spawn.get("agent_path")


def received_assignment(events: list[dict[str, Any]]) -> str:
    path = native_agent_path(events)
    for event in events:
        payload = payload_of(event)
        if assistant_messages([event]):
            break
        if event.get("type") == "response_item" and (
            (payload.get("type") == "agent_message" and payload.get("author") == "/root"
             and payload.get("recipient") == path)
            or (payload.get("type") == "message" and payload.get("role") == "user")
        ):
            parts = payload.get("content") or []
            text = "".join(str(part.get("text", "")) for part in parts if isinstance(part, dict)).strip()
            if text:
                return text
    return ""


def session_facts(events: list[dict[str, Any]]) -> dict[str, Any]:
    """CLI version from `session_meta`; model, effort, approval policy, and sandbox from the first `turn_context`."""
    facts: dict[str, Any] = {"cli_version": None, "model": None, "effort": None, "approval_policy": None, "sandbox": None}
    for event in events:
        payload = payload_of(event)
        if event.get("type") == "session_meta" and not facts["cli_version"]:
            facts["cli_version"] = payload.get("cli_version")
        if event.get("type") == "turn_context" and not facts["model"]:
            sandbox = payload.get("sandbox_policy")
            facts.update(model=payload.get("model"), effort=payload.get("effort"), approval_policy=payload.get("approval_policy"),
                         sandbox=sandbox.get("type") if isinstance(sandbox, dict) else sandbox)
    return facts


def assistant_text(event: dict[str, Any]) -> str:
    payload = payload_of(event)
    if event.get("type") == "response_item" and payload.get("type") == "message" and payload.get("role") == "assistant":
        return "".join(str(part.get("text", "")) for part in payload.get("content") or [] if isinstance(part, dict)).strip()
    return ""


def assistant_messages(events: list[dict[str, Any]]) -> list[str]:
    return [text for event in events if (text := assistant_text(event))]


def answer_record(events: list[dict[str, Any]]) -> tuple[str, int | None]:
    """The final turn's answer and the index of its spoken message."""
    completion = ""
    completed = False
    answer, unphased = None, None
    for index in range(len(events) - 1, -1, -1):
        event = events[index]
        payload = payload_of(event)
        if event.get("type") == "event_msg":
            if payload.get("type") == "task_started":
                break
            if payload.get("type") == "task_complete":
                if completed or answer or unphased:
                    break
                completed = True
                completion = str(payload.get("last_agent_message") or "").strip()
        text = assistant_text(event)
        if not text:
            continue
        phase = payload.get("phase")
        if phase == "final_answer" and answer is None:
            answer = text, index
        elif phase is None and unphased is None:
            unphased = text, index
    text, index = answer or unphased or ("", None)
    return completion or text, index


def final_answer(events: list[dict[str, Any]]) -> str:
    return answer_record(events)[0]


def before_answer(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The events before the final answer began, or all events when no answer message was recorded."""
    _, cut = answer_record(events)
    return events if cut is None else events[:cut]


def final_answer_order(events: list[dict[str, Any]], question_exchanges: Sequence[dict[str, Any]] = ()) -> int:
    """How many tool calls had started when the final answer began; later calls came after the answer.

    Calls are counted as `rollout_tool_calls` normalizes them, one per command and one per native delegation, so the count
    matches the `order` of a delegation."""
    return len(codex_calls.rollout_tool_calls(before_answer(events), "main", "main", question_exchanges=question_exchanges))


def native_completion(delegations: list[dict[str, Any]], calls: list[dict[str, Any]], answered: set[str]) -> list[dict[str, Any]]:
    """Mark each native delegation with whether its child answered before the report; others stay as they are."""
    native = {call["id"] for call in calls if call["name"] == codex_calls.NATIVE_AGENT_TOOL}
    return [{**item, "completed_before_report": item["tool_use_id"] in answered} if item["tool_use_id"] in native else item
            for item in delegations]


def answered_before_report(events: list[dict[str, Any]]) -> set[str]:
    """Ids of native delegations whose child's final result arrived before the final answer began."""
    return {call["id"] for call in codex_calls.rollout_tool_calls(before_answer(events), "main", "main")
            if call["name"] == codex_calls.NATIVE_AGENT_TOOL and call["result_text"].strip() and not call["is_error"]}


def error_text(event: dict[str, Any]) -> str:
    detail = event.get("error")
    message = detail.get("message") if isinstance(detail, dict) else event.get("message")
    return str(message or "")


def stream_state(events: list[dict[str, Any]]) -> dict[str, Any]:
    """What the `codex exec --json` stream says: whether a turn completed, and why a failure stopped it."""
    completed = any(event.get("type") == "turn.completed" for event in events)
    errors = [error_text(event) for event in events if event.get("type") in ("turn.failed", "error")]
    limit = next((text[:200] for text in errors if USAGE_LIMIT_PATTERN.search(text)), None)
    retries = [event for event in events if event.get("type") == "server.error" and event.get("will_retry")]
    retry = f"{retries[-1].get('error_kind') or 'server error'}: {retries[-1].get('message', '')}"[:200] if retries else None
    return {"completed": completed, "errors": errors, "usage_limit": limit, "server_retry": retry,
            "server_retry_at": retries[-1].get("at") if retries else None}


def load_records(spec: RunSpec, run: dict[str, Any], expected_model: str) -> dict[str, Any]:
    """The Codex counterpart of the Claude record loader: view, facts, token reports, checks, and cap violations."""
    directory = spec.result_dir
    stream = transcript.read_jsonl(directory / "stream.jsonl")
    exchanges = scripted_user.load_log(directory / scripted_user.LOG_NAME)
    rollouts, calls = label_rollouts(collect.load_rollouts(directory / "codex", {}), exchanges)
    main = rollouts[0] if rollouts else {"events": []}
    session = session_facts(main["events"])
    main_calls = [call for call in calls if call["source"] == "main"]
    runners = collect.load_runner_transcripts(directory / "transcripts" / "runner")
    assignments = collect.load_assignments(directory / "assignments")
    view = {
        "final_answer": final_answer(main["events"]), "assistant_texts": assistant_messages(main["events"]),
        "first_reply_time": transcript.first_reply_time(main["events"], assistant_messages),
        "tool_calls": calls, "delegations": native_completion(transcript.build_delegations(main_calls, assignments),
                                                              main_calls, answered_before_report(main["events"])),
        "final_answer_order": final_answer_order(main["events"], exchanges), "approvals": [], "permission_denials": [],
        "host": "codex", "user_exchanges": exchanges,
    }
    by_source, _ = usage.claude_requests_by_source(None, [], [], runners)
    state = stream_state(stream)
    finished = any(payload_of(event).get("type") == "task_complete" for event in main["events"]) or state["completed"]
    facts = {"session_id": None, "permission_mode": session["approval_policy"], "model": session["model"], "plugins": [],
             "has_result": finished, "total_cost_usd": None, "duration_api_ms": None,
             "num_turns": len(usage.codex_requests(main["events"])) or None, "usage_limit": state["usage_limit"]}
    checks = {
        "loaded_from_export": bool((read_json(directory / SETUP_RECORD, {}) or {}).get("steps")), "installed_absent": True,
        "stock": bool((run.get("plugin") or {}).get("stock")),
        "mod_marker_present": None, "subagent_models": {}, "permission_mode": session["approval_policy"],
        "sandbox": session["sandbox"], "model_as_requested": session["model"] == expected_model,
    }
    violations = caps.scan_run(stream_events=[], by_source=by_source, tool_calls=calls, rollouts=rollouts)
    return {"view": view, "facts": facts, "claude_report": usage.claude_token_report(by_source),
            "codex_report": usage.codex_token_report(rollouts), "checks": checks, "usage_source": "rollouts",
            "review_loop": loop_metrics.review_loop(calls, main["events"], HOST_CODEX),
            "violations": violations, "session": session, "rollouts": rollouts}


def host_metrics(records: dict[str, Any]) -> dict[str, Any]:
    session = records["session"]
    return {
        "host": HOST_CODEX, "approval_handling": APPROVAL_HANDLING,
        "session": {"model": session["model"], "effort": session["effort"], "approval_policy": session["approval_policy"],
                    "sandbox": session["sandbox"]},
    }


def write_env(spec: RunSpec, records: dict[str, Any], base: Mapping[str, Any] | None = None) -> None:
    """Add the Codex CLI version and the session model and effort, read from the rollout, to the run's env.json."""
    path = spec.result_dir / "env.json"
    current = read_json(path, {}) or {}
    session = records["session"]
    version = session["cli_version"] or str((base or current).get("codex_version") or "").replace("codex-cli", "").strip() or None
    write_json(path, {**current, "host": HOST_CODEX, "codex_cli_version": version, "codex_session_model": session["model"],
                      "codex_session_effort": session["effort"], "codex_home": CODEX_HOME_NAME, "codex_home_isolated": True,
                      "codex_config_sha256": None})
