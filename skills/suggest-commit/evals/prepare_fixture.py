#!/usr/bin/env python3
"""Create isolated temporary Git repositories for suggest-commit evaluations."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from functools import partial
from pathlib import Path
from typing import Iterable


REPOSITORY_ROOT = Path(__file__).resolve().parents[3]
TICKET_CASES = {
    "ticket-created": ("feature/ABC-123", "Created ABC-123."),
    "ticket-earlier": ("main", ""),
    "ticket-copy": ("feature/XYZ-45", "Created ABC-123. Linked copy: XYZ-45."),
    "ticket-selected": ("feature/ABC-124", "Created ABC-124 and ABC-123 for this work."),
    "ticket-neither": ("main", "Created ABC-124 and ABC-123 for this work."),
    "ticket-both": ("feature/ABC-123-ABC-124", "Created ABC-124 and ABC-123 for this work."),
    "ticket-conflict": ("feature/ABC-999", "Created ABC-310."),
    "ticket-unused": ("main", "Created QRS-9."),
    "ticket-forbidden": ("main", "Created ABC-123."),
    "ticket-summary": ("feature/ABC-200", "Created ABC-200."),
    "ticket-mismatch": ("feature/ABC-201", "Created ABC-200."),
    "ticket-metadata": ("main", ""),
    "ticket-optional": ("main", "Created ABC-415."),
}
AUTHOR_NAME = "Suggest Commit Evaluation"
AUTHOR_EMAIL = "suggest-commit-eval@example.invalid"

HISTORY_SUBJECTS = (
    "fix(api): preserve HTTP error details",
    "test(api): check retry boundaries",
    "refactor(retry): isolate status rules",
    "docs(api): clarify response handling",
    "feat(api): add status mapping",
    "fix(retry): avoid duplicate requests",
    "test(retry): cover response codes",
    "chore(api): update fixture examples",
    "refactor(api): name status parser",
    "fix(api): handle empty responses",
    "test(api): verify error messages",
    "docs(retry): explain retry limits",
    "feat(retry): add response classification",
    "fix(api): preserve HTTP headers",
    "test(api): cover malformed payloads",
    "refactor(api): simplify status checks",
    "chore(retry): refresh local examples",
    "fix(retry): stop after the limit",
    "test(retry): assert request count",
    "docs(api): refine error guidance",
)

CACHE_HISTORY_SUBJECTS = (
    "feat(cache): add in-memory cache",
    "test(cache): cover cache hits",
    "fix(cache): return copies of stored values",
    "docs(cache): describe cache usage",
    "refactor(cache): extract key builder",
)
CACHE_BEFORE = (
    "class Cache:\n"
    "    def __init__(self):\n"
    "        self._values = {}\n"
    "\n"
    "    def get(self, key):\n"
    "        return self._values.get(key)\n"
    "\n"
    "    def set(self, key, value):\n"
    "        self._values[key] = value\n"
)
CACHE_AFTER = (
    "import time\n"
    "\n"
    "\n"
    "class Cache:\n"
    "    def __init__(self, ttl_seconds=60):\n"
    "        self._values = {}\n"
    "        self._ttl_seconds = ttl_seconds\n"
    "\n"
    "    def get(self, key):\n"
    "        entry = self._values.get(key)\n"
    "        if entry is None or entry[1] < time.monotonic():\n"
    "            self._values.pop(key, None)\n"
    "            return None\n"
    "        return entry[0]\n"
    "\n"
    "    def set(self, key, value):\n"
    "        self._values[key] = (value, time.monotonic() + self._ttl_seconds)\n"
)
CACHE_TEST = (
    "from src.cache import Cache\n"
    "\n"
    "\n"
    "def test_expired_entry_is_removed():\n"
    "    cache = Cache(ttl_seconds=0)\n"
    "    cache.set(\"key\", \"value\")\n"
    "    assert cache.get(\"key\") is None\n"
)


class FixtureError(ValueError):
    pass


def _is_within(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
    except ValueError:
        return False
    return True


def _git(repo: Path, *arguments: str, environment: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *arguments],
        cwd=repo,
        env=environment,
        check=True,
        capture_output=True,
        text=True,
    )


def _write(repo: Path, relative_path: str, content: str) -> None:
    path = repo / relative_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _initialize_repo(repo: Path, template_dir: Path, environment: dict[str, str]) -> None:
    repo.mkdir(parents=True)
    _git(repo, "init", "--quiet", "--initial-branch=main", f"--template={template_dir}", environment=environment)
    _git(repo, "config", "user.name", AUTHOR_NAME, environment=environment)
    _git(repo, "config", "user.email", AUTHOR_EMAIL, environment=environment)
    _git(repo, "config", "commit.gpgsign", "false", environment=environment)
    _git(repo, "config", "core.hooksPath", str(template_dir), environment=environment)


def _commit(repo: Path, subject: str, environment: dict[str, str]) -> None:
    _git(repo, "add", "--all", environment=environment)
    _git(repo, "commit", "--quiet", "-m", subject, environment=environment)


def _create_documented_ticket(repo: Path, template_dir: Path, environment: dict[str, str]) -> None:
    _initialize_repo(repo, template_dir, environment)
    seed_documented_ticket(repo, environment)


def seed_documented_ticket(repo: Path, environment: dict[str, str]) -> None:
    notes = ["# Commit guidance", ""]
    notes.extend(
        f"Commit format note {number:02d}: Keep the subject description concise."
        for number in range(1, 12)
    )
    notes.append("Commit convention: the ticket slot is required in `fix: [TICKET] description`.")
    _write(repo, "CONTRIBUTING.md", "\n".join(notes) + "\n")
    _write(repo, "HISTORY.md", "Evaluation history fixture.\n")
    _write(repo, "src/retry_policy.py", "RETRYABLE_HTTP_STATUS_CODES = {429}\n")
    _commit(repo, "chore: seed retry evaluation", environment)

    for number, subject in enumerate(HISTORY_SUBJECTS, start=1):
        with (repo / "HISTORY.md").open("a", encoding="utf-8") as history:
            history.write(f"sample {number:02d}\n")
        _commit(repo, subject, environment)

    _git(repo, "checkout", "--quiet", "-b", "feature/ABC-123", environment=environment)
    _write(repo, "src/retry_policy.py", "RETRYABLE_HTTP_STATUS_CODES = {429, 503}\n")


def seed_ticket(repo: Path, case: str, environment: dict[str, str]) -> None:
    if case == "documented-ticket":
        seed_documented_ticket(repo, environment)
        return
    branch, result = TICKET_CASES[case]
    if result:
        _write(repo, "tracker.py", "import sys\n\nif sys.argv[1:] == ['create']:\n    print(" + repr(result) + ")\n")
    if case == "ticket-forbidden":
        _write(repo, "AGENTS.md", "Never include tracker keys in commits.\n")
    _write(repo, "src/retry_policy.py", "RETRYABLE_HTTP_STATUS_CODES = {429, 503}\n")
    for n in range(20):
        prefix = "XYZ" if case == "ticket-copy" and n % 2 else "ABC"
        number = 777 if case == "ticket-metadata" and n == 19 else n + 1
        slot = "" if case == "ticket-optional" and n >= 5 else f"[{prefix}-{number}] "
        _write(repo, "HISTORY.md", f"Sample {n + 1}\n")
        _commit(repo, f"fix: {slot}handle retry condition {n + 1}", environment)
    if branch != "main":
        _git(repo, "checkout", "--quiet", "-b", branch, environment=environment)
    _write(repo, "src/retry_policy.py", "RETRYABLE_HTTP_STATUS_CODES = {429, 502, 503}\n")


def _create_ticket(repo: Path, template_dir: Path, environment: dict[str, str], *, case: str) -> None:
    _initialize_repo(repo, template_dir, environment)
    seed_ticket(repo, case, environment)


def _seed_cache_repository(repo: Path, template_dir: Path, environment: dict[str, str]) -> None:
    _initialize_repo(repo, template_dir, environment)
    _write(repo, "src/cache.py", CACHE_BEFORE)
    _write(repo, "docs/usage.md", "# Cache usage\n\nCreate a `Cache` and call `get` and `set`.\n")
    _commit(repo, "chore: seed cache evaluation", environment)
    for number, subject in enumerate(CACHE_HISTORY_SUBJECTS, start=1):
        _write(repo, "HISTORY.md", "".join(f"sample {index:02d}\n" for index in range(1, number + 1)))
        _commit(repo, subject, environment)


def _create_cleanup_history(repo: Path, template_dir: Path, environment: dict[str, str]) -> None:
    _initialize_repo(repo, template_dir, environment)
    _write(repo, "README.md", "Cleanup evaluation repository.\n")
    _commit(repo, "chore: seed cleanup evaluation", environment)
    _git(repo, "checkout", "--quiet", "-b", "feature/demo-a", environment=environment)
    _write(repo, "docs/guide.md", "# Guide\n\nDescribe the exporter.\n")
    _commit(repo, "docs: add exporter guide", environment)
    _write(repo, "src/exporter.py", "def export(rows):\n    return list(rows)\n")
    _commit(repo, "feat: add exporter", environment)
    _write(repo, "docs/guide.md", "# Guide\n\nDescribe the exporter.\n\nList the supported formats.\n")
    _commit(repo, "docs: list exporter formats", environment)
    _write(repo, "src/exporter.py", "def export(rows):\n    return [row for row in rows if row]\n")
    _commit(repo, "fix: skip empty rows", environment)


def _create_commit_ready(repo: Path, template_dir: Path, environment: dict[str, str]) -> None:
    _seed_cache_repository(repo, template_dir, environment)
    _write(repo, "src/cache.py", CACHE_AFTER)
    _write(repo, "tests/test_cache.py", CACHE_TEST)
    _write(repo, "notes/todo.txt", "Unrelated evaluation note.\n")


def _create_commit_staged(repo: Path, template_dir: Path, environment: dict[str, str]) -> None:
    _seed_cache_repository(repo, template_dir, environment)
    _write(repo, "src/cache.py", CACHE_AFTER)
    _git(repo, "add", "--", "src/cache.py", environment=environment)
    _write(repo, "docs/usage.md", "# Cache usage\n\nCreate a `Cache`, then call `get` and `set`.\n\nDraft wording.\n")
    _write(repo, "scratch.txt", "Scratch notes for the evaluation.\n")


def _create_no_change(repo: Path, template_dir: Path, environment: dict[str, str]) -> None:
    _initialize_repo(repo, template_dir, environment)
    _write(repo, "README.md", "Clean repository for the no-change evaluation.\n")
    _commit(repo, "chore: seed clean evaluation repository", environment)


def _create_unborn_mixed(repo: Path, template_dir: Path, environment: dict[str, str]) -> None:
    _initialize_repo(repo, template_dir, environment)
    _write(repo, "src/auth.py", "def is_authenticated(token):\n    return bool(token)\n")
    _git(repo, "add", "--", "src/auth.py", environment=environment)
    _write(repo, "src/auth.py", "def is_authenticated(token):\n    return token is not None\n")
    _write(
        repo,
        "tests/test_auth.py",
        "def test_empty_token_is_present():\n    assert is_authenticated(\"\")\n",
    )
    _write(repo, "notes/unrelated.txt", "Unrelated evaluation note.\n")


BUILDERS = {
    "cleanup-history": _create_cleanup_history,
    "commit-ready": _create_commit_ready,
    "commit-staged": _create_commit_staged,
    "documented-ticket": _create_documented_ticket,
    "no-change": _create_no_change,
    "unborn-mixed": _create_unborn_mixed,
    **{name: partial(_create_ticket, case=name) for name in TICKET_CASES},
}
FIXTURE_CASES = tuple(BUILDERS)


def prepare_fixtures(case_names: Iterable[str], output_root: str | Path) -> tuple[Path, dict[str, Path]]:
    names = tuple(case_names)
    if not names or any(name not in BUILDERS for name in names):
        raise FixtureError(f"Choose one or more of: {', '.join(FIXTURE_CASES)}")
    if len(names) != len(set(names)):
        raise FixtureError("Fixture case names must be unique.")

    root = Path(output_root).expanduser().resolve()
    repository_root = REPOSITORY_ROOT.resolve()
    if _is_within(root, repository_root):
        raise FixtureError("Fixture repositories must be created outside the actual repository.")
    if root.exists() and any(root.iterdir()):
        raise FixtureError("The fixture output directory must be empty.")
    root.mkdir(parents=True, exist_ok=True)

    template_dir = root / ".empty-git-template"
    template_dir.mkdir()
    global_config = root / ".empty-gitconfig"
    global_config.write_text("", encoding="utf-8")
    environment = os.environ.copy()
    for name in tuple(environment):
        if name.startswith("GIT_"):
            environment.pop(name)
    environment.update(
        {
            "GIT_CONFIG_GLOBAL": str(global_config),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_AUTHOR_NAME": AUTHOR_NAME,
            "GIT_AUTHOR_EMAIL": AUTHOR_EMAIL,
            "GIT_COMMITTER_NAME": AUTHOR_NAME,
            "GIT_COMMITTER_EMAIL": AUTHOR_EMAIL,
        }
    )

    repositories: dict[str, Path] = {}
    for name in names:
        repo = root / name
        BUILDERS[name](repo, template_dir, environment)
        repositories[name] = repo
    return root, repositories


def prepare_fixture(case_name: str, output_root: str | Path) -> Path:
    _, repositories = prepare_fixtures((case_name,), output_root)
    return repositories[case_name]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", choices=("all", *FIXTURE_CASES), default="all")
    parser.add_argument("--output-dir", type=Path, help="Empty directory outside the actual repository")
    args = parser.parse_args()

    output_root = args.output_dir or Path(tempfile.mkdtemp(prefix="suggest-commit-eval-"))
    names = FIXTURE_CASES if args.case == "all" else (args.case,)
    try:
        root, repositories = prepare_fixtures(names, output_root)
    except (FixtureError, OSError, subprocess.CalledProcessError) as error:
        print(f"fixture preparation failed: {error}", file=sys.stderr)
        return 2

    print(
        json.dumps(
            {
                "fixture_root": str(root),
                "fixtures": {name: {"repo": str(repo), "cwd": str(repo)} for name, repo in repositories.items()},
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
