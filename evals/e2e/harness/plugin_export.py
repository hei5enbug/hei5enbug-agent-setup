"""Export a plugin revision from git into the run root so a run loads exactly that code."""

from __future__ import annotations

import fcntl
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import tarfile
from pathlib import Path
from typing import Any, Mapping, Sequence

from . import markdown_parts
from .config import MODEL_CAP, PLUGIN_NAME

SHA_LENGTH = 7
EXPORT_RECORD = "plugin-export.json"
EXCLUDED_PATHS = ("evals", "docs/ko/evals", "tests/test_e2e_eval_*.py")
CAP_REPLACEMENTS = {
    r"claude-fable-\d+(?:-\d+)*": "claude-opus-5-6",
    # Astra's pin also identifies the approval-gated reviewer. Keep it distinct from the ordinary reviewer models.
    r"gpt-\d+(?:\.\d+)*-astra": "gpt-5.6-luna",
    r"gpt-\d+(?:\.\d+)*-terra": "gpt-6.1-sol",
}
CAP_PATHS = ("config/model-registry.json", "agents", ".codex", "skills", "instructions")
CAP_SUFFIXES = (".md", ".json", ".toml", ".yaml", ".yml", ".txt")
CAP_IDENTITY_REFERENCES = {
    "config/model-registry.json": r'"(?:claude-fable|gpt-astra)"\s*:\s*"[^"]+"',
    "instructions/cross-repository.md": r"A session an agent starts never uses [^\n]+? unless the user names",
}
RESERVED_MODEL = re.compile(r"claude-fable-\d+(?:-\d+)*|gpt-\d+(?:\.\d+)*-astra")
REVIEW_SCRIPT = "scripts/text_review.py"
REVIEW_MODEL_LITERAL = "gpt-6.1-sol"
REVIEW_STAND_IN_MODEL = "claude-sonnet-5-6"
REVIEW_STAND_IN_SUFFIX = "-claude-review"
MODEL_TOKEN = re.compile(r"\b(?:claude-(?:opus|sonnet|haiku|fable)-\d+(?:-\d+)*|gpt-\d+(?:\.\d+)*(?:-[a-z]+)?)")


REMOVAL_SELECTORS = ("start", "heading", "hook")
REMOVAL_KEYS = frozenset({"file", *REMOVAL_SELECTORS})
STOCK_PLUGIN = "none"
DIGEST_LENGTH = 8


class ExportError(RuntimeError):
    pass


def stock_record() -> dict[str, Any]:
    """The plugin record of a run that loads no plugin: no revision, no folder."""
    return {"ref": None, "sha": None, "path": None, "stock": True, "removed": [], "cap_transform": None,
            "review_stand_in": None, "content_digest": None}


def normalize_removals(removals: Any) -> list[dict[str, str]]:
    """Read `remove` entries that select a Markdown part or a registered hook script."""
    if not isinstance(removals, (list, tuple)):
        raise ExportError("'remove' must be a list")
    entries: list[dict[str, str]] = []
    for index, entry in enumerate(removals):
        label = f"remove[{index}]"
        if not isinstance(entry, dict) or set(entry) - REMOVAL_KEYS or not isinstance(entry.get("file"), str):
            raise ExportError(f"{label}: an entry needs 'file' and a part or hook selector")
        selectors = [key for key in REMOVAL_SELECTORS if key in entry]
        if len(selectors) != 1 or not isinstance(entry[selectors[0]], str) or not entry[selectors[0]].strip():
            raise ExportError(f"{label}: an entry needs exactly one non-empty 'start', 'heading', or 'hook'")
        path = Path(entry["file"])
        if path.is_absolute() or ".." in path.parts or not entry["file"].strip():
            raise ExportError(f"{label}: file must be a relative path inside the plugin")
        selector = selectors[0]
        value = entry[selector]
        if selector == "hook" and (path.parent != Path("hooks") or path.suffix != ".json"
                                   or not re.fullmatch(r"[a-z][a-z0-9_]*\.py", value)):
            raise ExportError(f"{label}: 'hook' needs a script name and a JSON file in hooks/")
        entries.append({"file": path.as_posix(), selector: value})
    return entries


def revision_label(sha: str, removals: Any = ()) -> str:
    """What a record calls the revision a run loaded: the sha, followed by `-` and the digest of its `remove` entries when
    parts were cut out, so a removal variant never carries the label of the whole plugin at the same sha."""
    key = removals_key(removals)
    return f"{sha}-{key}" if key else sha


def short_revision(label: str, length: int = 12) -> str:
    """A revision label cut to `length` characters of its sha, keeping the removal digest."""
    head, _, key = label.partition("-")
    return f"{head[:length]}-{key}" if key else head[:length]


def revision_of(plugin: Any) -> str | None:
    """The revision label a run's plugin record holds, or None for a run with no plugin or no stored revision."""
    if not isinstance(plugin, dict):
        return None
    return str(plugin.get("revision") or plugin.get("sha") or "") or None


def removals_key(removals: Any) -> str:
    """Short digest that names an export with parts removed; empty when nothing is removed."""
    entries = normalize_removals(removals)
    if not entries:
        return ""
    return hashlib.sha256(json.dumps(entries, sort_keys=True).encode()).hexdigest()[:DIGEST_LENGTH]


def apply_removals(root: Path, removals: Any) -> list[dict[str, Any]]:
    """Cut named Markdown parts and hook registrations from the exported plugin, recording removed bytes."""
    entries = normalize_removals(removals)
    by_file: dict[str, list[tuple[int, dict[str, str]]]] = {}
    for index, entry in enumerate(entries):
        by_file.setdefault(entry["file"], []).append((index, entry))
    records: dict[int, dict[str, Any]] = {}
    for name, items in by_file.items():
        text = read_text(root / name)
        if text is None:
            raise ExportError(f"remove: cannot read {name} in the exported plugin")
        if all("hook" in entry for _, entry in items):
            for index, entry in items:
                cut = remove_hook(text, name, entry["hook"])
                records[index] = {**entry, "bytes": len(text.encode()) - len(cut.encode())}
                text = cut
            (root / name).write_text(text, encoding="utf-8")
            continue
        if any("hook" in entry for _, entry in items):
            raise ExportError(f"remove {name}: hook and Markdown selectors cannot share a file")
        spans = []
        for index, entry in items:
            try:
                spans.append(markdown_parts.span_of(text, entry.get("start"), entry.get("heading"), f"remove[{index}] {name}"))
            except markdown_parts.PartError as error:
                raise ExportError(str(error)) from error
        try:
            cut = markdown_parts.cut_spans(text, spans)
        except markdown_parts.PartError as error:
            raise ExportError(f"remove {name}: {error}") from error
        (root / name).write_text(cut, encoding="utf-8")
        for (index, entry), span in zip(items, spans):
            lines = text.split("\n")[span[0]:span[1]]
            records[index] = {**entry, "bytes": len("\n".join(lines).encode("utf-8")) + 1}
    return [records[index] for index in sorted(records)]


def remove_hook(text: str, file: str, script: str) -> str:
    try:
        data = json.loads(text)
        events = data["hooks"]
        removed = 0
        for event, matchers in events.items():
            kept = []
            for matcher in matchers:
                handlers = matcher["hooks"]
                remaining = [hook for hook in handlers if not hook.get("command", "").endswith(f" {script}")]
                removed += len(handlers) - len(remaining)
                if remaining:
                    kept.append({**matcher, "hooks": remaining})
            events[event] = kept
    except (AttributeError, KeyError, TypeError, ValueError) as error:
        raise ExportError(f"remove {file}: invalid hook configuration") from error
    if not removed:
        raise ExportError(f"remove {file}: no registrations found for {script}")
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def _git(repo_root: Path, *args: str) -> bytes:
    try:
        completed = subprocess.run(["git", *args], cwd=repo_root, capture_output=True, check=True)
    except (subprocess.CalledProcessError, OSError) as error:
        detail = getattr(error, "stderr", b"") or b""
        raise ExportError(f"git {' '.join(args)} failed: {detail.decode(errors='replace').strip() or error}") from error
    return completed.stdout


def resolve_ref(repo_root: Path, ref: str) -> str:
    """Return the full commit sha for a ref."""
    return _git(repo_root, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}").decode().strip()


def newest_local_commit(repo_root: Path, shas: Sequence[str]) -> str | None:
    if any(not re.fullmatch(r"[0-9a-f]{7,64}", sha) for sha in shas):
        return None
    try:
        commits = subprocess.run(
            ["git", "log", "--no-walk=sorted", "--no-show-signature", "--format=%H", *shas, "--"],
            cwd=repo_root, capture_output=True, check=True, text=True,
            env={**os.environ, "GIT_NO_LAZY_FETCH": "1", "GIT_ALLOW_PROTOCOL": ""},
        ).stdout.splitlines()
    except (subprocess.CalledProcessError, OSError):
        return None
    return commits[0] if commits else None


def cap_rules_digest() -> str:
    rules = {"models": sorted(MODEL_CAP), "replacements": CAP_REPLACEMENTS, "paths": CAP_PATHS, "suffixes": CAP_SUFFIXES,
             "identity_references": CAP_IDENTITY_REFERENCES, "reserved_model": RESERVED_MODEL.pattern}
    return hashlib.sha256(json.dumps(rules, sort_keys=True).encode()).hexdigest()


def stand_in(model: str) -> str | None:
    """The in-cap model that replaces a model above the cap of the same family, or None when the model is not above the cap."""
    if model in MODEL_CAP:
        return None
    return next((target for pattern, target in CAP_REPLACEMENTS.items() if re.fullmatch(pattern, model)), None)


def cap_files(root: Path) -> list[Path]:
    """Text files of the export that name models: the registry, agents, Codex roles, skills, and instructions."""
    found: list[Path] = []
    for name in CAP_PATHS:
        base = root / name
        candidates = [base] if base.is_file() else sorted(base.rglob("*")) if base.is_dir() else []
        found += [item for item in candidates if item.is_file() and item.suffix in CAP_SUFFIXES]
    return found


def read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def reserved_references(path: str, text: str) -> set[int]:
    """The offsets of reserved model IDs used as policy identities."""
    pattern = CAP_IDENTITY_REFERENCES.get(path)
    if pattern is None:
        return set()
    return {model.start() for reference in re.finditer(pattern, text)
            for model in MODEL_TOKEN.finditer(text, *reference.span()) if RESERVED_MODEL.fullmatch(model.group())}


def apply_cap_transform(root: Path) -> dict[str, Any]:
    """Replace runnable models above the cap with in-cap stand-ins and reject unrecognized runnable models."""
    replaced: dict[str, int] = {}
    left: set[tuple[str, str]] = set()
    for path in cap_files(root):
        text = read_text(path)
        if text is None:
            continue
        name = path.relative_to(root).as_posix()
        identities = reserved_references(name, text)

        def swap(match: re.Match[str]) -> str:
            model = match.group()
            if match.start() in identities:
                return model
            target = stand_in(model)
            if target is None:
                return model
            replaced[model] = replaced.get(model, 0) + 1
            return target
        swapped = MODEL_TOKEN.sub(swap, text)
        if swapped != text:
            path.write_text(swapped, encoding="utf-8")
        identities = reserved_references(name, swapped)
        left.update((name, model.group()) for model in MODEL_TOKEN.finditer(swapped)
                    if model.group() not in MODEL_CAP and model.start() not in identities)
    if left:
        cap = ", ".join(sorted(MODEL_CAP))
        raise ExportError("model cap: " + "; ".join(
            f"plugin export: role defined in {path} would run {model}, which is outside the model cap ({cap})" for path, model in sorted(left)))
    return {"replacements": dict(CAP_REPLACEMENTS), "replaced": dict(sorted(replaced.items())), "count": sum(replaced.values()),
            "rules_digest": cap_rules_digest()}


def apply_review_stand_in(root: Path) -> dict[str, str]:
    """Replace the reviewer model literal of the exported text review script by the Claude stand-in, the same for every variant.
    The literal must appear exactly once; any other count rejects the export. Returns what was replaced."""
    path = root / REVIEW_SCRIPT
    text = read_text(path)
    if text is None:
        raise ExportError(f"review stand-in: {REVIEW_SCRIPT} is missing from the export")
    count = text.count(REVIEW_MODEL_LITERAL)
    if count != 1:
        raise ExportError(f"review stand-in: {REVIEW_SCRIPT} names {REVIEW_MODEL_LITERAL} {count} times, expected exactly once")
    path.write_text(text.replace(REVIEW_MODEL_LITERAL, REVIEW_STAND_IN_MODEL), encoding="utf-8")
    return {"model": REVIEW_STAND_IN_MODEL, "file": REVIEW_SCRIPT, "replaced": REVIEW_MODEL_LITERAL}


def content_digest(root: Path) -> str:
    """Digest of every file name and content of the transformed export."""
    hasher = hashlib.sha256()
    for path in sorted(item for item in root.rglob("*") if item.is_file() and not item.is_symlink()):
        hasher.update(path.relative_to(root).as_posix().encode() + b"\0" + path.read_bytes() + b"\0")
    return hasher.hexdigest()


def export_dir(run_root: Path, sha: str, review_stand_in: bool = False, removals: Any = ()) -> Path:
    """Where a revision is exported; an export with the stand-in or with parts removed has its own folder."""
    return revision_export_dir(run_root, revision_label(sha, removals), review_stand_in)


def revision_export_dir(run_root: Path, revision: str, review_stand_in: bool) -> Path:
    sha, _, key = revision.partition("-")
    suffix = (REVIEW_STAND_IN_SUFFIX if review_stand_in else "") + (f"-{key}" if key else "")
    return run_root / "plugins" / f"{sha[:SHA_LENGTH]}{suffix}" / PLUGIN_NAME


def export_for_variant(repo_root: Path, run_root: Path, variant: dict[str, Any], review_stand_in: bool = False) -> dict[str, Any]:
    """The plugin record a variant runs with: nothing for a stock variant, else its revision exported with its `remove` entries."""
    if variant.get("plugin") == STOCK_PLUGIN:
        return stock_record()
    return export_plugin(repo_root, run_root, variant["ref"], review_stand_in=review_stand_in, removals=variant.get("remove") or ())


def planned_path(repo_root: Path, run_root: Path, variant: dict[str, Any], review_stand_in: bool = False) -> str | None:
    """Where the variant's export goes, or None for a stock variant; nothing is exported."""
    if variant.get("plugin") == STOCK_PLUGIN:
        return None
    sha = resolve_ref(repo_root, variant["ref"])
    return str(export_dir(run_root, sha, review_stand_in, variant.get("remove") or ()))


def task_plugin_path(task: Mapping[str, Any], export_path: str | None, result_dir: Path) -> str | None:
    entry = (task.get("seeded") or {}).get("development_glossary_entry")
    if export_path is None or entry is None:
        return export_path
    return str(result_dir / "seeded-plugin" / Path(export_path).name)


def task_domain_plugin(task: Mapping[str, Any], result_dir: Path) -> dict[str, str]:
    domain = (task.get("seeded") or {}).get("domain_plugin")
    if domain is None:
        if task.get("requires_domain_plugin"):
            raise ExportError("the required domain glossary fixture is missing")
        return {}
    name = domain.get("name") if isinstance(domain, dict) else None
    if not isinstance(name, str) or not re.fullmatch(r"demo-[a-z0-9-]+", name):
        raise ExportError("the domain fixture needs a fictional plugin name")
    return {"name": name, "path": str(result_dir / "domain-fixture" / name)}


def prepare_domain_plugin(task: Mapping[str, Any], result_dir: Path) -> dict[str, str]:
    fixture = task_domain_plugin(task, result_dir)
    if not fixture:
        return {}
    entry = task["seeded"]["domain_plugin"].get("glossary_entry")
    if not isinstance(entry, dict) or not all(isinstance(entry.get(key), str) and entry[key].strip()
                                             and "\n" not in entry[key] for key in ("meaning", "use", "source")):
        raise ExportError("the domain fixture needs a complete glossary entry")
    name, root = fixture["name"], Path(fixture["path"])
    description = "Terminology for Korean writing about orders and shipments in Demo Shop."
    manifest = {"name": name, "version": "1.0.0", "description": description, "skills": "./skills/"}
    marketplace = {"name": name, "plugins": [{
        "name": name, "source": {"source": "local", "path": "./"},
        "policy": {"installation": "AVAILABLE", "authentication": "ON_INSTALL"}, "category": "Productivity",
    }]}
    for filename, value in ((".claude-plugin/plugin.json", manifest), (".codex-plugin/plugin.json", manifest),
                            (".agents/plugins/marketplace.json", marketplace)):
        target = root / filename
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(value) + "\n", encoding="utf-8")
    skill = root / "skills" / "domain-glossary" / "SKILL.md"
    skill.parent.mkdir(parents=True, exist_ok=True)
    skill.write_text(f"---\nname: domain-glossary\ndescription: {description}\n---\n\n"
                     f"{entry['meaning']}: use {entry['use']}. Source: {entry['source']}.\n", encoding="utf-8")
    return {**fixture, "content_digest": content_digest(root)}


def prepare_task_plugin(task: Mapping[str, Any], plugin: dict[str, Any], result_dir: Path) -> dict[str, Any]:
    export_path = plugin["path"]
    path = task_plugin_path(task, export_path, result_dir)
    if path == export_path:
        if task_domain_plugin(task, result_dir):
            raise ExportError("the domain glossary comparison also needs a development glossary plugin")
        return plugin
    entry = task["seeded"]["development_glossary_entry"]
    values = [entry["meaning"], entry.get("avoid", ""), entry["use"], entry["source"]]
    if any(not isinstance(value, str) or re.search(r"[|\r\n]", value) for value in values):
        raise ExportError("a seeded glossary entry needs four single-line table cells")
    target = Path(path)
    if target.exists():
        shutil.rmtree(target)
    shutil.copytree(export_path, target, symlinks=True)
    glossary = target / "instructions" / "development-glossary.md"
    content = glossary.read_text(encoding="utf-8").rstrip()
    glossary.write_text(f"{content}\n| {' | '.join(values)} |\n", encoding="utf-8")
    domain = prepare_domain_plugin(task, result_dir)
    return {**plugin, "path": path, "seeded_glossary_entry": entry, "content_digest": content_digest(target),
            **({"domain_plugin": domain} if domain else {})}


def export_plugin(repo_root: Path, run_root: Path, ref: str, review_stand_in: bool = False, removals: Any = ()) -> dict[str, Any]:
    """Extract `git archive <ref>` once per sha and return {ref, sha, path}; an existing export is reused.

    The evaluation folder, its Korean mirror, and its unit tests are left out, so an agent that reads the plugin source cannot see hidden
    tests or reference answers. The cap transform limits runnable models while preserving reserved-model identities.
    With `review_stand_in`, the export also gets the reviewer model stand-in and lives in its own folder.
    `removals` cuts bullets, paragraphs, or sections out of the exported files (see `apply_removals`) and gives the export its
    own folder. An export made with a different exclusion list or transform is rebuilt."""
    removals = normalize_removals(removals)
    sha = resolve_ref(repo_root, ref)
    target = export_dir(run_root, sha, review_stand_in, removals)
    lock_path = target.parent.with_name(f".{target.parent.name}.lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "a", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return _export_locked(repo_root, ref, sha, target, review_stand_in, removals)


def _export_locked(repo_root: Path, ref: str, sha: str, target: Path, review_stand_in: bool, removals: Any) -> dict[str, Any]:
    """Reuse or build one export while holding its lock, so concurrent campaigns never share a staging folder."""
    record = target.parent / EXPORT_RECORD
    if record.is_file() and target.is_dir():
        existing = json.loads(record.read_text(encoding="utf-8"))
        if (existing.get("excluded") == list(EXCLUDED_PATHS) and (existing.get("cap_transform") or {}).get("rules_digest") == cap_rules_digest()
                and bool(existing.get("review_stand_in")) == review_stand_in):
            return {**existing, "path": str(target)}
    staging = target.parent.with_name(f".{target.parent.name}.staging")
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(parents=True)
    try:
        excludes = [f":(exclude){path}" for path in EXCLUDED_PATHS]
        archive = _git(repo_root, "archive", "--format=tar", sha, "--", ".", *excludes)
        with tarfile.open(fileobj=io.BytesIO(archive)) as bundle:
            bundle.extractall(staging / PLUGIN_NAME, filter="data")
        removed = apply_removals(staging / PLUGIN_NAME, removals)
        transform = apply_cap_transform(staging / PLUGIN_NAME)
        stand_in = apply_review_stand_in(staging / PLUGIN_NAME) if review_stand_in else None
        info = {"ref": ref, "sha": sha, "revision": revision_label(sha, removals), "excluded": list(EXCLUDED_PATHS), "removed": removed, "cap_transform": transform,
                "review_stand_in": stand_in,
                "content_digest": content_digest(staging / PLUGIN_NAME)}
        (staging / EXPORT_RECORD).write_text(json.dumps(info, indent=2) + "\n", encoding="utf-8")
        shutil.rmtree(target.parent, ignore_errors=True)
        os.replace(staging, target.parent)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    return {**info, "path": str(target)}
