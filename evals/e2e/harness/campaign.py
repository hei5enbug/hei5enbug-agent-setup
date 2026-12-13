"""Campaign scheduling: matrix expansion, parallel execution, resume, and the usage-limit stop."""

from __future__ import annotations

import contextlib
import importlib.util
import secrets
import shlex
import signal
import threading
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from datetime import datetime, timezone
from typing import Any, Callable, Iterator, TextIO

from . import caps, codex_host, command, environment, inputs, plugin_export
from .config import (
    AGENT_EFFORT, CODEX_EFFORT, EXIT_INTERRUPTED, EXIT_USAGE_LIMIT, FINISHED_STATUSES, HOST_CLAUDE, HOST_CODEX, INLINE_PLUGIN_SOURCE,
    PLUGIN_NAME, REPO_ROOT, STATUS_RUNNING, STATUS_USAGE_LIMITED, HarnessConfig,
)
from .matrix import (
    CampaignState, RunSpec, campaign_dir, make_spec, move_aside, parse_run_id, plan_runs, read_json, run_id_for, runs_to_start,
    write_json,
)
from .runner import codex_question_argv, execute_run, regrade_run, scripted_questions

RunFunction = Callable[..., dict[str, Any]]
STATUS_SCRIPT = REPO_ROOT / "scripts" / "role_runner_status.py"
HOST_EFFORTS = {HOST_CLAUDE: AGENT_EFFORT, HOST_CODEX: CODEX_EFFORT}


@lru_cache(maxsize=1)
def status_module() -> Any:
    """The role runner's status file script, loaded from its file so no folder joins `sys.path`."""
    spec = importlib.util.spec_from_file_location("role_runner_status", STATUS_SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def campaign_job(campaign: str, variants: dict[str, dict], hosts: list[str], done: int, total: int) -> Any:
    """The status file of one campaign: the models and efforts its hosts start, and its finished and total runs."""
    models = sorted({command.main_model(variant, host) for variant in variants.values() for host in hosts})
    efforts = sorted({HOST_EFFORTS[host] for host in hosts})
    module = status_module()
    return module.JobStatus(module.KIND_CAMPAIGN, "e2e", ", ".join(models), ", ".join(efforts), campaign, total=total, done=done)


def discover_tasks(cfg: HarnessConfig) -> list[str]:
    return sorted(path.stem for path in cfg.tasks_root.glob("T*.json"))


def load_plan(cfg: HarnessConfig, task_ids: list[str], variant_names: list[str]) -> tuple[dict[str, dict], dict[str, dict]]:
    """Load tasks and variants; a campaign whose roles could start a model outside the cap is rejected here, also by a dry run."""
    tasks = {task_id: command.load_task(cfg.tasks_root, task_id) for task_id in task_ids}
    variants = {name: command.load_variant(cfg.variants_root, name) for name in variant_names}
    caps.check_campaign(cfg, variants.values())
    return tasks, variants


def build_specs(
    cfg: HarnessConfig, campaign: str, task_ids: list[str], variant_names: list[str], reps: int, hosts: list[str] | None = None,
) -> list[RunSpec]:
    return [make_spec(cfg.run_root, campaign, task, variant, rep, host)
            for rep, task, variant, host in plan_runs(task_ids, variant_names, hosts or [HOST_CLAUDE], reps)]


def print_plan(out: TextIO, cfg: HarnessConfig, specs: list[RunSpec], tasks: dict[str, dict], variants: dict[str, dict]) -> None:
    plugin_paths = {name: plugin_export.planned_path(cfg.repo_root, cfg.run_root, variant, cfg.review_stand_in)
                    for name, variant in variants.items()}
    out.write(f"planned runs: {len(specs)}\n")
    for index, spec in enumerate(specs, start=1):
        task, variant = tasks[spec.task], variants[spec.variant]
        prompt = command.read_prompt(cfg.tasks_root, task)
        header = f"\n[{index}] {spec.run_id} host={spec.host} wall={task['limits']['wall_seconds']}s cwd={spec.repo}\n"
        plugin_path = plugin_export.task_plugin_path(task, plugin_paths[spec.variant], spec.result_dir)
        domain = plugin_export.task_domain_plugin(task, spec.result_dir)
        if spec.host == HOST_CLAUDE:
            argv = command.build_command(cfg, task, variant, prompt, plugin_path, spec.result_dir, domain.get("path"))
            options = command.plugin_option_values(variant["env"])
            settings = command.with_plugin_options(variant["settings"], PLUGIN_NAME, options)
            route = settings["pluginConfigs"][INLINE_PLUGIN_SOURCE]["options"].get("implementation_worker")
            if plugin_path is not None and route in ("sonnet", "opus"):
                header += f"implementation_worker={route}\n"
        else:
            sheet = scripted_questions(task, cfg)
            argv = (codex_question_argv(cfg, spec, variant, prompt, sheet) if sheet
                    else codex_host.build_codex_command(cfg, variant, prompt, spec.repo))
        env = " ".join(f"{name}={shlex.quote(value)}" for name, value in codex_host.host_env(spec.result_dir).items())
        setup = "".join(f"setup: {env} {shlex.join(step)}\n"
                        for step in codex_host.setup_commands(cfg, plugin_path, domain))
        stdin = " < /dev/null" if spec.host == HOST_CODEX else ""
        out.write(f"{header}{setup}{env} {shlex.join(argv)}{stdin}\n")


@contextlib.contextmanager
def interrupt_on_sigint(interrupt: threading.Event, out: TextIO) -> Iterator[None]:
    """In the main thread, let SIGINT set `interrupt` and report it once instead of raising; restore the old handler."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return

    def handler(signum: int, frame: Any) -> None:
        if not interrupt.is_set():
            interrupt.set()
            out.write("interrupt received; starting no new run and stopping the running agents\n")

    previous = signal.signal(signal.SIGINT, handler)
    try:
        yield
    finally:
        signal.signal(signal.SIGINT, previous)


def run_campaign(
    cfg: HarnessConfig, campaign: str, task_ids: list[str], variant_names: list[str], reps: int, parallel: int,
    only_rerun: frozenset[str], out: TextIO, run_function: RunFunction = execute_run, allow_changed_inputs: bool = False,
    hosts: list[str] | None = None,
) -> int:
    """Execute the matrix; returns 130 after an interrupt, 75 when a usage limit stopped it, else 0.

    Changed inputs refuse a resume."""
    tasks, variants = load_plan(cfg, task_ids, variant_names)
    hosts = hosts or [HOST_CLAUDE]
    specs = build_specs(cfg, campaign, task_ids, variant_names, reps, hosts)
    base = campaign_dir(cfg.run_root, campaign)
    plugins = {name: plugin_export.export_for_variant(cfg.repo_root, cfg.run_root, variant, cfg.review_stand_in)
               for name, variant in variants.items()}
    current = inputs.compute_inputs(cfg, task_ids, variant_names, plugins)
    changes = inputs.check_inputs(read_json(base / "campaign.json", {}).get("inputs"), current, allow_changed_inputs)
    write_campaign_file(cfg, base, campaign, task_ids, variant_names, reps, current, changes, hosts)
    state = CampaignState(base / "state.json")
    todo, skipped = runs_to_start(specs, state.snapshot(), only_rerun)
    out.write(f"{len(todo)} to run, {len(skipped)} already complete\n")
    snapshot = environment.capture_base(cfg.claude_bin, cfg.repo_root)
    stop = threading.Event()
    interrupt = threading.Event()
    finished = [len(skipped)]
    counting = threading.Lock()
    status = campaign_job(campaign, variants, hosts, finished[0], len(todo) + len(skipped))
    status.start()

    def job(spec: RunSpec) -> None:
        if stop.is_set() or interrupt.is_set():
            return
        move_aside(spec)
        state.set(spec.run_id, STATUS_RUNNING)
        try:
            run = run_function(
                spec, tasks[spec.task], variants[spec.variant], plugins[spec.variant], cfg, snapshot, interrupt=interrupt,
            )
        except Exception as error:  # noqa: BLE001 - a crashed job must not take the rest of the matrix down
            out.write(f"{spec.run_id}: infra_failed ({error})\n")
            state.set(spec.run_id, "infra_failed")
            status.line(f"{spec.run_id}: infra_failed")
            return
        state.set(spec.run_id, run["status"])
        out.write(f"{spec.run_id}: {run['status']}\n")
        with counting:
            finished[0] += run["status"] in FINISHED_STATUSES
            status.advance(finished[0], f"{spec.run_id}: {run['status']}")
        if run["status"] == STATUS_USAGE_LIMITED:
            stop.set()

    try:
        with interrupt_on_sigint(interrupt, out), ThreadPoolExecutor(max_workers=max(parallel, 1)) as pool:
            list(pool.map(job, todo))
    except BaseException as error:
        status.finish(1, f"{type(error).__name__}: {error}"[:200])
        raise
    if interrupt.is_set():
        out.write(f"interrupted; resume with the same command: run --campaign {campaign}\n")
        status.finish(EXIT_INTERRUPTED, "interrupted")
        return EXIT_INTERRUPTED
    if stop.is_set():
        out.write(f"usage limit reached; resume with the same command: run --campaign {campaign}\n")
        status.finish(EXIT_USAGE_LIMIT, "usage limit reached")
        return EXIT_USAGE_LIMIT
    status.finish(0, None)
    return 0


def scheduled_entries(existing: dict[str, Any], current: list[tuple[str, str, str]]) -> list[dict[str, str]]:
    """Every (task, variant, host) any invocation of the campaign scheduled: the stored set, or for a file that predates it
    the stored `order`, plus this invocation's runs."""
    stored: list[tuple[str, str, str]] = []
    if isinstance(existing.get("scheduled"), list):
        stored = [(str(item.get("task")), str(item.get("variant")), str(item.get("host")))
                  for item in existing["scheduled"] if isinstance(item, dict)]
    else:
        for run_id in existing.get("order") if isinstance(existing.get("order"), list) else []:
            try:
                task, variant, _, host = parse_run_id(str(run_id))
            except ValueError:
                continue
            stored.append((task, variant, host))
    merged = sorted({*stored, *current})
    return [{"task": task, "variant": variant, "host": host} for task, variant, host in merged]


def write_campaign_file(
    cfg: HarnessConfig, base: Any, campaign: str, tasks: list[str], variants: list[str], reps: int,
    current_inputs: dict[str, Any], changes: list[str], hosts: list[str] | None = None,
) -> None:
    """Write campaign.json, keeping what an earlier run stored (creation time, rubric salt, input history)."""
    path = base / "campaign.json"
    existing = read_json(path, {})
    created = existing.get("created") or datetime.now(timezone.utc).isoformat()
    head = environment.run_command(["git", "rev-parse", "HEAD"], cfg.repo_root)
    history = list(existing.get("input_changes", []))
    if changes:
        history.append({"at": datetime.now(timezone.utc).isoformat(), "changed": changes,
                        "previous_fingerprint": (existing.get("inputs") or {}).get("fingerprint"),
                        "fingerprint": current_inputs["fingerprint"]})
    stored = existing.get("inputs") or {}
    merged_inputs = {
        "variant_shas": {**stored.get("variant_shas", {}), **current_inputs["variant_shas"]},
        "parts": {**stored.get("parts", {}), **current_inputs["parts"]},
        "fingerprint": current_inputs["fingerprint"],
    } if stored else current_inputs
    planned = plan_runs(tasks, variants, hosts or [HOST_CLAUDE], reps)
    write_json(path, {
        **existing,
        "campaign": campaign, "tasks": tasks, "variants": variants, "reps": reps, "created": created,
        "hosts": hosts or [HOST_CLAUDE],
        "order": [run_id_for(task, variant, rep, host) for rep, task, variant, host in planned],
        "scheduled": scheduled_entries(existing, [(task, variant, host) for _, task, variant, host in planned]),
        "harness_git_sha": head, "inputs": merged_inputs, "input_changes": history,
        "rubric_salt": existing.get("rubric_salt") or secrets.token_hex(16),
    })


def regrade_campaign(
    cfg: HarnessConfig, campaign: str, run_ids: frozenset[str], out: TextIO, graders: Any = None, recollect: bool = False,
) -> int:
    """Re-grade finished runs of a campaign from their saved work repos, copying the host records again on request."""
    base = campaign_dir(cfg.run_root, campaign)
    state = CampaignState(base / "state.json").snapshot()
    done = 0
    for run_id in sorted(state):
        task_id, variant, rep, host = parse_run_id(run_id)
        if run_ids and run_id not in run_ids:
            continue
        spec = make_spec(cfg.run_root, campaign, task_id, variant, rep, host)
        task = command.load_task(cfg.tasks_root, task_id)
        result = regrade_run(spec, task, cfg, graders, recollect)
        out.write(f"{run_id}: {'regraded' if result else 'skipped'}\n")
        done += 1 if result else 0
    return 0 if done else 1

