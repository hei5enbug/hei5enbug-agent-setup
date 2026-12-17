"""Records of a measured comparison, written to evals/e2e/records/<issue number>.json, and their validator.

A record holds measurements and run facts only: the cases, each variant's revision, and per run the host, the model
and effort of every role, pass or fail per check, wall seconds, cost, and the verdicts with their steps.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

from . import codex_host, collect, command, hook_facts, plugin_cache, plugin_export, summarize, transcript
from .caps import MODEL_CAP as ALLOWED_MODELS
from .caps import normalize
from .pricing import CLAUDE_PRICES, CODEX_PRICES
from .command import ConfigError
from .config import FINISHED_STATUSES, HOST_CODEX, REPO_ROOT, RUBRIC_EFFORT, RUBRIC_FALLBACK_EFFORT, VARIANTS_ROOT
from .matrix import campaign_dir, make_spec, parse_run_id, read_json
from .verdict import (
    ACCEPT, BASELINE, CONTINUE_TO_FIVE, FAIL, HOSTS, INVESTIGATE, MEASURES, NOT_APPLICABLE, NOT_MEASURED, PASS, REJECT,
    REPEAT, SECOND_PAIR, claim_verdict, compare, with_claims,
)

RECORDS_DIR = Path(__file__).resolve().parent.parent / "records"
EFFORTS = frozenset({"low", "medium", "high", "xhigh", "max"})
UNKNOWN_EFFORT = "not measured"
VERDICTS = frozenset({PASS, FAIL, REPEAT, NOT_MEASURED, NOT_APPLICABLE, INVESTIGATE, BASELINE, ACCEPT, REJECT,
                      CONTINUE_TO_FIVE, SECOND_PAIR})
VERDICT_SUBJECTS = frozenset({"quality", "wall_seconds", "cost_usd", "claim"})
TOP_FIELDS = ("issue", "cases", "variants", "runs", "verdicts")
MODEL_CHOICE_PRICES = {"codex-model-choice": frozenset(CODEX_PRICES),
                       "role-model-choice": frozenset(CODEX_PRICES) | frozenset(CLAUDE_PRICES)}
RUN_REQUIRED = ("case", "variant", "host", "models", "checks", "wall_seconds", "cost_usd")
RUN_OPTIONAL = ("rep", "reviews", "review_stand_in", "hooks", "passed", "loop", "main_peak_input_tokens", "revision", "grading_mode")
TOP_OPTIONAL = ("candidates", "comparison")
LOOP_COUNTS = ("reviewer_runs", "main_turns")
LOOP_TOKENS = ("main_tokens", "main_tokens_loop")
LOOP_FIELDS = LOOP_COUNTS + LOOP_TOKENS + ("check_stops",)
CANDIDATE_VERDICTS = frozenset({"adopt", "reject", "undecided"})
CANDIDATE_REQUIRED = ("candidate", "variant", "verdict", "step")
CANDIDATE_OPTIONAL = ("dropped",)
VERDICT_REQUIRED = ("case", "verdict", "step")
VERDICT_OPTIONAL = ("measure", "not_applicable_hosts")
LOCAL_PATH = re.compile(r"(?<![\w.:/-])(?:/[\w.@+-]+){2,}|(?<![\w.])~/|\b[A-Za-z]:[\\/]|(?<![\w.:/-])/(?:Users|home|tmp|var|private|etc)\b")


class RecordError(ValueError):
    pass


def record_path(issue: int, root: Path = RECORDS_DIR) -> Path:
    return root / f"{issue}.json"


def strings(value: Any):
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for key, item in value.items():
            yield from strings(key)
            yield from strings(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from strings(item)


def is_number(value: Any, allow_zero: bool = False) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and (value >= 0 if allow_zero else value > 0)


def run_problems(position: str, run: Any, cases: Sequence[str], variants: Mapping[str, Any],
                 allowed_models: frozenset[str] = ALLOWED_MODELS) -> list[str]:
    if not isinstance(run, Mapping):
        return [f"{position} is not an object"]
    problems = [f"{position} lacks {field}" for field in RUN_REQUIRED if field not in run]
    problems += [f"{position} has unknown field {field}" for field in run if field not in RUN_REQUIRED + RUN_OPTIONAL]
    if "case" in run and run["case"] not in cases:
        problems.append(f"{position} names a case that is not in cases")
    if "variant" in run and run["variant"] not in variants:
        problems.append(f"{position} names a variant that is not in variants")
    if "host" in run and run["host"] not in HOSTS:
        problems.append(f"{position} host is not one of {', '.join(HOSTS)}")
    if "rep" in run and not (isinstance(run["rep"], int) and not isinstance(run["rep"], bool) and run["rep"] >= 1):
        problems.append(f"{position} rep is not a positive integer")
    if "revision" in run and not (isinstance(run["revision"], str) and re.fullmatch(r"\S+", run["revision"])):
        problems.append(f"{position} has no revision")
    if "grading_mode" in run and run["grading_mode"] not in ("initial", "regrade"):
        problems.append(f"{position} has an unknown grading mode")
    if "models" in run:
        models = run["models"]
        if not isinstance(models, Mapping) or not models:
            problems.append(f"{position} models names no role")
        else:
            for role, entry in models.items():
                if not isinstance(entry, Mapping) or entry.get("model") not in allowed_models:
                    problems.append(f"{position} role {role} uses a model outside the allowed models")
                elif entry.get("effort") not in EFFORTS and entry.get("effort") != UNKNOWN_EFFORT:
                    problems.append(f"{position} role {role} has an unknown effort")
    if "review_stand_in" in run and run["review_stand_in"] not in ALLOWED_MODELS:
        problems.append(f"{position} review_stand_in is not an allowed model")
    if "hooks" in run and not isinstance(run["hooks"], Mapping):
        problems.append(f"{position} hooks is not an object")
    if "checks" in run:
        checks = run["checks"]
        if not isinstance(checks, Mapping) or not checks or not all(isinstance(v, bool) for v in checks.values()):
            problems.append(f"{position} checks must map each check to pass or fail")
    if "passed" in run and not isinstance(run["passed"], bool):
        problems.append(f"{position} passed is not true or false")
    if "loop" in run:
        problems += loop_problems(position, run["loop"])
    if "main_peak_input_tokens" in run and run["main_peak_input_tokens"] is not None and not count_ok(run["main_peak_input_tokens"]):
        problems.append(f"{position} main_peak_input_tokens is not a nonnegative integer or null")
    if "wall_seconds" in run and run["wall_seconds"] is not None and not is_number(run["wall_seconds"]):
        problems.append(f"{position} wall_seconds is not a positive number or null")
    if "cost_usd" in run and run["cost_usd"] is not None and not is_number(run["cost_usd"], allow_zero=True):
        problems.append(f"{position} cost_usd is not a number or null")
    return problems


def count_ok(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def loop_problems(position: str, loop: Any) -> list[str]:
    """The measures of one run of the text review loop: review runs and main-session turns as counts, tokens by kind."""
    if not isinstance(loop, Mapping):
        return [f"{position} loop is not an object"]
    problems = [f"{position} loop lacks {field}" for field in LOOP_COUNTS + ("main_tokens",) if field not in loop]
    problems += [f"{position} loop has unknown field {field}" for field in loop if field not in LOOP_FIELDS]
    problems += [f"{position} loop {field} is not a count" for field in (*LOOP_COUNTS, "check_stops") if field in loop and not count_ok(loop[field])]
    for field in LOOP_TOKENS:
        tokens = loop.get(field)
        if field in loop and not (isinstance(tokens, Mapping) and tokens and all(count_ok(value) for value in tokens.values())):
            problems.append(f"{position} loop {field} is not a count per token kind")
    return problems


def candidate_problems(position: str, item: Any, variants: Mapping[str, Any]) -> list[str]:
    if not isinstance(item, Mapping):
        return [f"{position} is not an object"]
    problems = [f"{position} lacks {field}" for field in CANDIDATE_REQUIRED if field not in item]
    problems += [f"{position} has unknown field {field}" for field in item if field not in CANDIDATE_REQUIRED + CANDIDATE_OPTIONAL]
    if "variant" in item and item["variant"] not in variants:
        problems.append(f"{position} names a variant that is not in variants")
    if "verdict" in item and item["verdict"] not in CANDIDATE_VERDICTS:
        problems.append(f"{position} verdict is not adopt, reject, or undecided")
    for field in ("candidate", "step"):
        if field in item and not (isinstance(item[field], str) and item[field].strip()):
            problems.append(f"{position} {field} is empty")
    if "dropped" in item and not (isinstance(item["dropped"], list) and all(isinstance(name, str) and name for name in item["dropped"])):
        problems.append(f"{position} dropped is not a list of candidate names")
    return problems


def verdict_problems(position: str, item: Any, cases: Sequence[str]) -> list[str]:
    if not isinstance(item, Mapping):
        return [f"{position} is not an object"]
    problems = [f"{position} lacks {field}" for field in VERDICT_REQUIRED if field not in item]
    problems += [f"{position} has unknown field {field}" for field in item if field not in VERDICT_REQUIRED + VERDICT_OPTIONAL]
    if "case" in item and item["case"] not in cases:
        problems.append(f"{position} names a case that is not in cases")
    if "verdict" in item and item["verdict"] not in VERDICTS:
        problems.append(f"{position} verdict is not a known verdict")
    if "step" in item and not (isinstance(item["step"], str) and item["step"].strip()):
        problems.append(f"{position} step is empty")
    if "measure" in item and item["measure"] not in VERDICT_SUBJECTS:
        problems.append(f"{position} measure is not a known subject")
    hosts = item.get("not_applicable_hosts")
    if "not_applicable_hosts" in item and ("measure" in item or not isinstance(hosts, list) or not hosts
                                           or any(host not in HOSTS for host in hosts)):
        problems.append(f"{position} not_applicable_hosts must list host names on a case verdict")
    return problems


def validate_record(record: Any) -> list[str]:
    """Every problem of a record; an empty list means the record is complete and holds no absolute local path."""
    if not isinstance(record, Mapping):
        return ["the record is not an object"]
    problems = [f"the record lacks {field}" for field in TOP_FIELDS if field not in record]
    problems += [f"the record has unknown field {field}" for field in record if field not in TOP_FIELDS + TOP_OPTIONAL]
    issue = record.get("issue")
    allowed_models = ALLOWED_MODELS
    if "comparison" in record:
        comparison = record["comparison"]
        models = comparison.get("models") if isinstance(comparison, Mapping) else None
        if isinstance(comparison, Mapping) and comparison.get("kind") == "codex-rule-study":
            groups = comparison.get("groups")
            if not isinstance(groups, list) or not groups:
                problems.append("a rule study must list its rule groups")
            else:
                for group in groups:
                    if (not isinstance(group, Mapping) or not isinstance(group.get("slug"), str)
                            or not count_ok(group.get("bytes")) or not isinstance(group.get("mapped_checks"), list)
                            or group.get("verdict") not in ("kept as needed", "kept as unmeasured", "not yet measured", "removed")):
                        problems.append("a rule study group lacks its identity, size, mapped checks, or verdict")
        elif (not isinstance(comparison, Mapping) or comparison.get("kind") not in MODEL_CHOICE_PRICES
                or not isinstance(models, list) or not models
                or any(not isinstance(model, str) or model not in MODEL_CHOICE_PRICES[comparison["kind"]]
                       for model in models)):
            problems.append("comparison must name a model choice with known list-price models")
        else:
            allowed_models = ALLOWED_MODELS | frozenset(models)
    if "issue" in record and not (isinstance(issue, int) and not isinstance(issue, bool) and issue > 0):
        problems.append("issue is not a positive integer")
    cases = record.get("cases")
    if "cases" in record and not (isinstance(cases, list) and cases and all(isinstance(c, str) and c for c in cases)):
        problems.append("cases is not a non-empty list of names")
        cases = []
    variants = record.get("variants")
    if "variants" in record:
        if not isinstance(variants, Mapping) or not variants:
            problems.append("variants is not a non-empty object")
            variants = {}
        else:
            for name, entry in variants.items():
                revision = entry.get("revision") if isinstance(entry, Mapping) else None
                if not (isinstance(revision, str) and revision.strip() and not re.search(r"\s", revision)):
                    problems.append(f"variant {name} has no revision")
                if isinstance(entry, Mapping) and "equivalent_revisions" in entry:
                    others = entry["equivalent_revisions"]
                    if not (isinstance(others, list) and others and all(
                            isinstance(other, str) and other and other != revision and not re.search(r"\s", other)
                            for other in others)):
                        problems.append(f"variant {name} has invalid equivalent revisions")
    for key, check in (("runs", run_problems), ("verdicts", verdict_problems)):
        if key not in record:
            continue
        items = record[key]
        if not isinstance(items, list) or not items:
            problems.append(f"{key} is not a non-empty list")
            continue
        for index, item in enumerate(items):
            extra = (variants or {}, allowed_models) if key == "runs" else ()
            problems += check(f"{key}[{index}]", item, cases or [], *extra)
    if "candidates" in record:
        items = record["candidates"]
        if not isinstance(items, list) or not items:
            problems.append("candidates is not a non-empty list")
        else:
            for index, item in enumerate(items):
                problems += candidate_problems(f"candidates[{index}]", item, variants if isinstance(variants, Mapping) else {})
    if any(LOCAL_PATH.search(text) for text in strings(record)):
        problems.append("the record contains an absolute local path")
    return problems


def check_record(record: Any) -> None:
    problems = validate_record(record)
    if problems:
        raise RecordError("; ".join(problems))


def build_record(issue: int, cases: Sequence[str], variants: Mapping[str, str | Mapping[str, Any]], runs: Sequence[Mapping[str, Any]],
                 verdicts: Sequence[Mapping[str, Any]], candidates: Sequence[Mapping[str, Any]] | None = None,
                 comparison: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """The record dict for one comparison; `variants` maps each variant name to its revision or revision entry."""
    record = {
        "issue": issue,
        "cases": list(cases),
        "variants": {name: {"revision": entry} if isinstance(entry, str) else dict(entry) for name, entry in variants.items()},
        "runs": [{field: run[field] for field in (*RUN_REQUIRED, *RUN_OPTIONAL) if field in run} for run in runs],
        "verdicts": [{field: item[field] for field in (*VERDICT_REQUIRED, *VERDICT_OPTIONAL) if field in item}
                     for item in verdicts],
        **({"candidates": [dict(item) for item in candidates]} if candidates else {}),
        **({"comparison": dict(comparison)} if comparison else {}),
    }
    check_record(record)
    return record


def write_record(record: Mapping[str, Any], root: Path = RECORDS_DIR) -> Path:
    check_record(record)
    path = record_path(int(record["issue"]), root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def validate_directory(root: Path = RECORDS_DIR) -> dict[str, list[str]]:
    """Problems per record file under a records folder; a file named other than <issue>.json is itself a problem."""
    found: dict[str, list[str]] = {}
    for path in sorted(root.glob("*.json")):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except ValueError as error:
            found[path.name] = [f"not valid JSON: {error}"]
            continue
        problems = validate_record(record)
        named = f"{record.get('issue')}.json" if isinstance(record, Mapping) else None
        if path.name != named:
            problems.append("the file name is not <issue number>.json")
        if problems:
            found[path.name] = problems
    return found


MAIN_ROLE = "main"
ROLE_RUNNER_PREFIX = "role_runner:"
SUBAGENT_PREFIX = "subagent:"
CODEX_CHILD_PREFIX = "codex_child:"
RUBRIC_ROLE = "rubric grader"
MODEL_NAME = re.compile(r"^(claude|gpt)-[\w.-]+$")


def known_model(value: Any) -> str | None:
    text = normalize(value) if value else ""
    return text if MODEL_NAME.match(text) else None


def known_effort(value: Any) -> str:
    return value if value in EFFORTS else UNKNOWN_EFFORT


def command_effort(result_dir: Path) -> str | None:
    argv = (read_json(result_dir / "command.json", {}) or {}).get("argv") or []
    return str(argv[argv.index("--effort") + 1]) if "--effort" in argv[:-1] else None


def main_role(result_dir: Path, host: str, metrics: Mapping[str, Any]) -> tuple[str | None, Any]:
    """The main session's model and effort from the host's own records: the Claude stream and command line, or the
    Codex session facts the harness read from the rollout."""
    if host == HOST_CODEX:
        env = read_json(result_dir / "env.json", {}) or {}
        session = metrics.get("session") or {}
        return env.get("codex_session_model") or session.get("model"), env.get("codex_session_effort") or session.get("effort")
    init = transcript.init_event(transcript.read_jsonl(result_dir / "stream.jsonl")) or {}
    return init.get("model"), command_effort(result_dir)


def rollout_part(rollout: Mapping[str, Any], kind: str) -> dict[str, Any]:
    """The payload of the first event of one type in a rollout."""
    for event in rollout.get("events", []):
        if event.get("type") == kind:
            return event.get("payload") if isinstance(event.get("payload"), dict) else {}
    return {}


def codex_children(result_dir: Path, runner_rollouts: set[str]) -> dict[str, dict[str, str]]:
    """Role, model, and effort of every Codex child session, read from its rollout: the role from `session_meta`, the model
    and effort from the first `turn_context`. A second session of one role is kept as its own invocation. A child that a role
    runner status line already names is left to that entry."""
    rollouts = sorted(collect.load_rollouts(result_dir / "codex", {}), key=codex_host.session_start)[1:]
    found: dict[str, dict[str, str]] = {}
    counts: dict[str, int] = {}
    for rollout in rollouts:
        context = rollout_part(rollout, "turn_context")
        if rollout["name"] in runner_rollouts or not known_model(context.get("model")):
            continue
        role = str(rollout_part(rollout, "session_meta").get("agent_role") or "unknown")
        counts[role] = counts.get(role, 0) + 1
        name = f"{CODEX_CHILD_PREFIX}{role}" + (f"#{counts[role]}" if counts[role] > 1 else "")
        found[name] = {"model": known_model(context["model"]), "effort": known_effort(context.get("effort"))}
    return found


def run_models(result_dir: Path, host: str, metrics: Mapping[str, Any]) -> dict[str, dict[str, str]]:
    """Model and effort of every role the run's records show; an effort no record states reads "not measured"."""
    roles: dict[str, dict[str, str]] = {}
    model, effort = main_role(result_dir, host, metrics)
    if known_model(model):
        roles[MAIN_ROLE] = {"model": known_model(model), "effort": known_effort(effort)}
    native = collect.load_subagents(result_dir / "transcripts" / "subagents")
    efforts = transcript.record_efforts(native)
    recorded_models = transcript.record_models(native)
    counts: dict[str, int] = {}
    for child in native:
        meta = child["meta"]
        call_id = str(meta.get("toolUseId") or "")
        models = recorded_models.get(call_id, [])
        agent = str(meta.get("agentType") or "unknown")
        if len(models) != 1 or not known_model(models[0]):
            continue
        counts[agent] = counts.get(agent, 0) + 1
        name = f"{SUBAGENT_PREFIX}{agent}" + (f"#{counts[agent]}" if counts[agent] > 1 else "")
        shown = efforts.get(call_id, [])
        roles[name] = {"model": known_model(models[0]), "effort": known_effort(shown[0] if len(shown) == 1 else None)}
    for agent, agent_model in sorted(((metrics.get("plugin") or {}).get("subagent_models") or {}).items()):
        if known_model(agent_model):
            roles.setdefault(f"{SUBAGENT_PREFIX}{agent}", {"model": known_model(agent_model), "effort": UNKNOWN_EFFORT})
    calls = (read_json(result_dir / "view.json", {}) or {}).get("tool_calls") or []
    for call in calls:
        status = transcript.role_runner_status(str(call.get("result_text", "")))
        if status and known_model(status.get("model")):
            roles.setdefault(f"{ROLE_RUNNER_PREFIX}{status.get('role') or 'unknown'}",
                             {"model": known_model(status["model"]), "effort": known_effort(status.get("effort"))})
    member_rollouts = set()
    members = (read_json(result_dir / "metrics.json", {}) or {}).get("orca_members") or {}
    for member in members.get("sessions", []):
        if member.get("rollout"):
            member_rollouts.add(member["rollout"])
        models, efforts = member.get("models") or [], member.get("efforts") or []
        if len(models) == 1 and known_model(models[0]) and member.get("repoId") in ("demo-a", "demo-b"):
            effort = efforts[0] if len(efforts) == 1 else (member.get("effort") if host != HOST_CODEX and not efforts else None)
            roles[f"orca-member:{member['repoId']}"] = {"model": known_model(models[0]), "effort": known_effort(effort)}
    if host == HOST_CODEX:
        roles.update(codex_children(result_dir, set(collect.rollout_roles(calls)) | member_rollouts))
    rubric = read_json(result_dir / "grade" / "rubric.json", {}) or {}
    if known_model(rubric.get("grader")):
        effort = RUBRIC_FALLBACK_EFFORT if rubric.get("fallback") else RUBRIC_EFFORT
        roles[RUBRIC_ROLE] = {"model": known_model(rubric["grader"]), "effort": effort}
    return roles


def run_cost(row: Mapping[str, Any]) -> float | None:
    """List-price spend of the whole run, including archived attempts: Claude spend as the summary computes it plus the
    Codex list estimate. None when the records show none, or when the final attempt or an archived one has no cost figure."""
    if not row.get("spend_known"):
        return None
    total = float(row.get("spend_claude") or 0.0) + float(row.get("spend_codex") or 0.0)
    return total if total > 0 else None


def positive(value: Any) -> float | None:
    return float(value) if is_number(value) else None


def run_exports(result_dir: Path) -> list[tuple[dict[str, Any], Path, Any]]:
    """The stored export and run date for the final and archived attempts that recorded a revision."""
    attempts = result_dir.parent / "attempts" / result_dir.name
    exports = []
    for path in [result_dir / "run.json", *sorted(attempts.glob("*/run.json"))]:
        run = read_json(path, {}) or {}
        plugin = run.get("plugin")
        if not plugin_export.revision_of(plugin):
            continue
        exports.append((plugin, path, run.get("started_at") or run.get("ended_at")))
    return exports


def export_digest(run_root: Path, plugin: Mapping[str, Any], revision: str) -> str | None:
    digest = plugin.get("content_digest")
    if isinstance(digest, str) and digest.strip():
        return digest
    if plugin.get("seeded_glossary_entry") or not re.fullmatch(r"[0-9a-f]{7,64}(?:-[0-9a-f]{8})?", revision):
        return None
    folder = plugin_export.revision_export_dir(run_root, revision, bool(plugin.get("review_stand_in"))).parent
    stored = read_json(folder / plugin_export.EXPORT_RECORD, {}) or {}
    label = plugin_export.revision_of(stored)
    if not label:
        return None
    sha, _, removal = revision.partition("-")
    stored_sha, _, stored_removal = label.partition("-")
    if not stored_sha.startswith(sha) or stored_removal != removal:
        return None
    digest = stored.get("content_digest")
    return digest if isinstance(digest, str) and digest.strip() else None


def run_hook_facts(spec: Any) -> dict[str, Any]:
    """The informational hook facts of one run; an object with a `skipped` reason when its plugin export, view, or repository is gone."""
    path = ((read_json(spec.result_dir / "run.json", {}) or {}).get("plugin") or {}).get("path")
    plugin_dir = Path(str(path or ""))
    if not (path and plugin_dir.is_dir() and (spec.result_dir / "view.json").is_file() and Path(spec.repo).is_dir()):
        return {"skipped": "the exported plugin, the view, or the repository folder is missing"}
    return hook_facts.run_facts(spec.result_dir, spec.host, plugin_dir, Path(spec.repo))


def loop_entry(figures: Mapping[str, Any]) -> dict[str, Any]:
    """The loop measures a record keeps from a run's `review_loop` figures: review runs, main-session turns, and tokens."""
    return {field: figures[field] for field in LOOP_FIELDS if field in figures}


def unmeasured(row: Mapping[str, Any], reason: str) -> dict[str, Any]:
    """A run that exists but cannot be judged; it stays in its case as "not measured" instead of being dropped."""
    summary = {"rep": int(row["rep"]), "measured": False, "reason": reason, "passed": None, "wall_seconds": None, "cost_usd": None}
    return {"case": row["task"], "variant": row["variant"], "host": row["host"], "summary": summary, "entry": None}


def campaign_runs(run_root: Path, campaign: str, variants: Sequence[str], tasks: Sequence[str] | None,
                  with_hooks: bool = False, *, hosts: Sequence[str] = HOSTS) -> list[dict[str, Any]]:
    """Every run of the named variants on applicable hosts: a finished, graded run with its summary and record entry, and any
    other run, whether unfinished, without metrics, ungraded, or with a grading error, as a "not measured" summary."""
    found = []
    account_roots = plugin_cache.account_roots()
    for row in summarize.load_results(run_root, campaign):
        if row["variant"] not in variants or (tasks and row["task"] not in tasks) or row["host"] not in hosts:
            continue
        host = row["host"]
        spec = make_spec(run_root, campaign, row["task"], row["variant"], int(row["rep"]), host)
        result_dir = spec.result_dir
        run = read_json(result_dir / "run.json", {})
        violation = run.get("plugin_cache_access") or plugin_cache.audit(spec, run.get("account_plugin_roots") or account_roots)
        if violation:
            raise ConfigError(f"{spec.run_id}: {violation}; rerun this cell before recording")
        exports = run_exports(result_dir)

        def add(item: dict[str, Any]) -> None:
            found.append({**item, "exports": exports})

        if row.get("status") not in FINISHED_STATUSES:
            add(unmeasured(row, f"run status {row.get('status')}"))
            continue
        if not row.get("has_metrics") or row.get("grade_error"):
            add(unmeasured(row, "grading failed" if row.get("grade_error") else "no metrics"))
            continue
        grade = read_json(result_dir / "grade" / "grade.json", None)
        if not isinstance(grade, Mapping) or not grade.get("checks"):
            add(unmeasured(row, "no grade"))
            continue
        unexercised = [check["id"] for check in grade["checks"] if check["required"] and check["passed"] is None]
        if unexercised:
            add(unmeasured(row, f"required checks unexercised: {', '.join(unexercised)}"))
            continue
        summary = {"rep": int(row["rep"]), "passed": bool(row.get("success")), "wall_seconds": positive(row.get("wall_total")),
                   "cost_usd": run_cost(row)}
        checks = {str(check["id"]): check["passed"] for check in grade["checks"] if check["passed"] is not None}
        entry = {"case": row["task"], "variant": row["variant"], "host": host, "rep": int(row["rep"]),
                 "models": run_models(result_dir, host, row), "checks": checks,
                 "wall_seconds": summary["wall_seconds"], "cost_usd": summary["cost_usd"]}
        entry["passed"] = summary["passed"]
        revision = plugin_export.revision_of((read_json(result_dir / "run.json", {}) or {}).get("plugin"))
        if revision:
            entry["revision"] = revision
        if row.get("grading_mode"):
            entry["grading_mode"] = row["grading_mode"]
        member_metrics = (read_json(result_dir / "metrics.json", {}) or {}).get("orca_members")
        if isinstance(member_metrics, Mapping):
            entry["main_peak_input_tokens"] = member_metrics.get("main_peak_input_tokens")
        if isinstance(row.get("review_loop"), Mapping):
            entry["loop"] = loop_entry(row["review_loop"])
        reviews = next((check["data"]["reviews"] for check in grade["checks"]
                        if check.get("id") == "text-review-clean" and (check.get("data") or {}).get("reviews")), None)
        if reviews:
            entry["reviews"] = reviews
        stand_in = ((read_json(result_dir / "env.json", {}) or {}).get("review_stand_in") or {}).get("model")
        if stand_in:
            entry["review_stand_in"] = stand_in
        if with_hooks:
            entry["hooks"] = run_hook_facts(spec)
        add({"case": row["task"], "variant": row["variant"], "host": host, "summary": summary, "entry": entry})
    return found


def expected_tasks(run_root: Path, campaign: str, requested: Sequence[str] | None, runs: Sequence[Mapping[str, Any]]) -> list[str]:
    """The cases a comparison must answer for: the requested tasks, else the tasks the campaign ran, else those of its runs."""
    if requested:
        return sorted(set(requested))
    stored = (read_json(campaign_dir(run_root, campaign) / "campaign.json", {}) or {}).get("tasks")
    named = [task for task in stored if isinstance(task, str)] if isinstance(stored, list) else []
    return sorted({*named, *(run["case"] for run in runs)})


def planned_runs(run_root: Path, campaign: str) -> set[tuple[str, str, str]]:
    """(task, variant, host) of every run any invocation of the campaign scheduled: its cumulative `scheduled` set in
    campaign.json, with the run ids of `order` for a file that stored none."""
    stored = read_json(campaign_dir(run_root, campaign) / "campaign.json", {}) or {}
    found: set[tuple[str, str, str]] = set()
    for item in stored.get("scheduled") if isinstance(stored.get("scheduled"), list) else []:
        if isinstance(item, dict) and all(isinstance(item.get(key), str) for key in ("task", "variant", "host")):
            found.add((item["task"], item["variant"], item["host"]))
    for run_id in stored.get("order") if isinstance(stored.get("order"), list) else []:
        try:
            task, variant, _, host = parse_run_id(str(run_id))
        except ValueError:
            continue
        found.add((task, variant, host))
    return found


def build_cases(
    runs: Sequence[Mapping[str, Any]], before: str, after: str, tasks: Sequence[str] | None = None,
    planned: set[tuple[str, str, str]] | None = None, *, hosts: Sequence[str] = HOSTS,
    schedule_defines_hosts: bool = False,
) -> list[dict[str, Any]]:
    """One case per expected task with the run summaries of each side by host in repetition order, each with its `rep`;
    a task with no run on a side stays in its case with an empty list. A host with no before run whose before run the
    campaign never scheduled goes in `baseline_hosts`: the campaign shows it cannot run there, so its after run decides
    quality only. A cumulative schedule restricts each case to its scheduled hosts; older campaigns keep the declared
    variant scope. A scheduled missing run, such as one a stopped campaign never reached, is not measured."""
    cases = []
    for task in sorted(set(tasks) if tasks else {run["case"] for run in runs}):
        case_hosts = hosts
        if schedule_defines_hosts:
            scheduled_hosts = {host for name, variant, host in planned or () if name == task and variant in (before, after)}
            case_hosts = [host for host in hosts if host in scheduled_hosts] or hosts
        case: dict[str, Any] = {"id": task, "before": {}, "after": {}, "hosts": case_hosts}
        for side, variant in (("before", before), ("after", after)):
            for host in case_hosts:
                chosen = sorted((run for run in runs if (run["case"], run["variant"], run["host"]) == (task, variant, host)),
                                key=lambda run: run["summary"]["rep"])
                case[side][host] = [run["summary"] for run in chosen]
        case["baseline_hosts"] = [host for host in case_hosts if not case["before"][host] and (task, before, host) not in (planned or set())]
        cases.append(case)
    return cases


def run_date(path: Path, date: Any) -> tuple[bool, float]:
    try:
        when = datetime.fromisoformat(str(date))
        return True, (when if when.tzinfo else when.replace(tzinfo=timezone.utc)).timestamp()
    except ValueError:
        try:
            return False, path.stat().st_mtime
        except OSError:
            return False, 0


def variant_revision(run_root: Path, campaign: str, variant: str,
                     runs: Sequence[Mapping[str, Any]] = ()) -> dict[str, Any]:
    """The newest measured revision and any other revisions that exported the same content."""
    exports = [(revision, plugin, path, date) for run in runs if run["variant"] == variant
               for plugin, path, date in run.get("exports", ()) if (revision := plugin_export.revision_of(plugin))]
    stored = sorted({revision for revision, _, _, _ in exports})
    if len(stored) > 1:
        digests = {export_digest(run_root, plugin, revision) for revision, plugin, _, _ in exports}
        if len(digests) != 1 or None in digests:
            labels = ", ".join(plugin_export.short_revision(item) for item in stored)
            raise ConfigError(f"variant {variant} has runs at different revisions ({labels}); "
                              "the exported content differs or its digest is missing")
        ordered = sorted(exports, key=lambda item: (run_date(item[2], item[3]), item[0]), reverse=True)
        shas = list(dict.fromkeys(revision.partition("-")[0] for revision, _, _, _ in ordered))
        newest_sha = plugin_export.newest_local_commit(REPO_ROOT, shas)
        newest = next((revision for revision, _, _, _ in ordered if newest_sha
                       and newest_sha.startswith(revision.partition("-")[0])), ordered[0][0])
        labels = {item: plugin_export.short_revision(item) for item in stored}
        if len(set(labels.values())) != len(labels):
            labels = {item: item for item in stored}
        return {"revision": labels[newest], "equivalent_revisions": [labels[item] for item in stored if item != newest]}
    if stored:
        return {"revision": plugin_export.short_revision(stored[0])}
    shas = ((read_json(campaign_dir(run_root, campaign) / "campaign.json", {}) or {}).get("inputs") or {}).get("variant_shas") or {}
    revision = plugin_export.short_revision(str(shas.get(variant) or ""))
    if not revision:
        raise ConfigError(f"campaign {campaign} stores no revision for variant {variant}")
    return {"revision": revision}


def verdict_entries(compared: Mapping[str, Any], claims: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Every verdict of a comparison with the step that decided it: per case, quality, each measure, and the case as a whole."""
    entries: list[dict[str, Any]] = []
    for item in compared["cases"]:
        case = item["case"]
        entries.append({"case": case, "measure": "quality", "verdict": item["quality"]["verdict"], "step": item["quality"]["reason"]})
        entries += [{"case": case, "measure": m["measure"], "verdict": m["verdict"], "step": m["step"]} for m in item["measures"]]
        entries.append({"case": case, "verdict": item["verdict"],
                        "step": "quality, every measure, and the claim of the case" if claims else "quality and every measure of the case",
                        **({"not_applicable_hosts": item["not_applicable_hosts"]} if "not_applicable_hosts" in item else {})})
    for claim in claims:
        steps = ", ".join(f"{host}: {data['step']}" for host, data in claim["hosts"].items())
        entries.append({"case": claim["case"], "measure": "claim", "verdict": claim["verdict"],
                        "step": f"{','.join(claim['claimed'])}; {steps}"})
    return entries


def comparison_hosts(variants_root: Path, before: str, after: str) -> tuple[str, ...]:
    scopes = []
    for name in (before, after):
        if not (variants_root / f"{name}.json").is_file():
            return HOSTS
        hosts = command.load_variant(variants_root, name).get("hosts")
        if hosts is None:
            return HOSTS
        scopes.append(hosts)
    applicable = tuple(host for host in HOSTS if any(host in scope for scope in scopes))
    if not applicable:
        raise ConfigError("the compared variants name no applicable hosts")
    return applicable


def record_campaign(
    run_root: Path, campaign: str, issue: int, before: str, after: str, claimed: Sequence[str] = (),
    tasks: Sequence[str] | None = None, with_hooks: bool = False, claim_cases: Sequence[str] | None = None, *,
    variants_root: Path = VARIANTS_ROOT,
) -> dict[str, Any]:
    """Judge a before and an after variant on applicable hosts and build its record. Returns the record, the `compare` result with
    every claimed case and the overall verdict decided together with its claim, and the claim verdicts. A missing run or
    value reads "not measured", never a pass."""
    unknown = [measure for measure in claimed if measure not in MEASURES]
    if unknown or before == after:
        raise ConfigError("--claim takes " + ", ".join(MEASURES) + "; --before and --after name two different variants")
    if claim_cases and not claimed:
        raise ConfigError("--claim-cases applies only with --claim")
    hosts = comparison_hosts(variants_root, before, after)
    runs = campaign_runs(run_root, campaign, (before, after), tasks, with_hooks, hosts=hosts)
    stored = read_json(campaign_dir(run_root, campaign) / "campaign.json", {}) or {}
    cases = build_cases(runs, before, after, expected_tasks(run_root, campaign, tasks, runs), planned_runs(run_root, campaign),
                        hosts=hosts, schedule_defines_hosts=isinstance(stored.get("scheduled"), list))
    if not cases or not any(run["entry"] for run in runs):
        raise ConfigError(f"campaign {campaign} holds no finished graded run of {before} or {after}")
    unclaimed = [name for name in claim_cases or () if name not in {case["id"] for case in cases}]
    if unclaimed:
        raise ConfigError(f"--claim-cases names cases the record does not hold: {', '.join(unclaimed)}")
    claims = [claim_verdict(case, claimed) for case in cases if not claim_cases or case["id"] in claim_cases] if claimed else []
    compared = with_claims(compare(cases), claims)
    revisions = {name: variant_revision(run_root, campaign, name, runs) for name in (before, after)}
    record = build_record(issue, [case["id"] for case in cases], revisions, [run["entry"] for run in runs if run["entry"]],
                          verdict_entries(compared, claims))
    return {"record": record, "compared": compared, "claims": claims}


def repeat_lines(compared: Mapping[str, Any], claims: Sequence[Mapping[str, Any]]) -> list[str]:
    """Which cases need more runs: a measure whose gap grew, or a claim that has not reached its decision."""
    lines = [f"repeat: {item['case']} {m['measure']}: {m['step']}" for item in compared["cases"]
             for m in item["measures"] if m["verdict"] == REPEAT]
    lines += [f"repeat: {claim['case']} claim: {claim['verdict']}" for claim in claims if claim["verdict"] in (CONTINUE_TO_FIVE, SECOND_PAIR)]
    return lines


def report_lines(result: Mapping[str, Any]) -> list[str]:
    """One verdict line per case, then the investigate lines, the repeat lines, and the overall verdict."""
    compared, claims = result["compared"], result["claims"]
    lines = []
    claim_state = {claim["case"]: claim["verdict"] for claim in claims}
    for item in compared["cases"]:
        parts = [f"quality {item['quality']['verdict']}"] + [f"{m['measure']} {m['verdict']}" for m in item["measures"]]
        if item["case"] in claim_state:
            parts.append(f"claim {claim_state[item['case']]}")
        parts.extend(f"{host} not applicable" for host in item.get("not_applicable_hosts", ()))
        lines.append(f"{item['case']}: {item['verdict']} ({'; '.join(parts)})")
    lines += compared["lines"] + repeat_lines(compared, claims)
    lines += [f"claim {claim['case']}: {claim['verdict']}" for claim in claims]
    return lines + [f"overall: {compared['verdict']}"]
