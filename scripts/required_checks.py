"""Record whole-suite test evidence for Git commits."""

from __future__ import annotations

import argparse
import os
import shlex
import sqlite3
import subprocess
import sys
import time
from collections.abc import Callable, Iterable, Sequence
from contextlib import closing
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from boundary_shell import Target

OUTPUT_TAIL_BYTES = 8192
SCHEMA = """
CREATE TABLE IF NOT EXISTS suite (
    repository TEXT NOT NULL,
    position INTEGER NOT NULL,
    command TEXT NOT NULL,
    PRIMARY KEY (repository, command)
);
CREATE TABLE IF NOT EXISTS run (
    id INTEGER PRIMARY KEY,
    repository TEXT NOT NULL,
    commit_id TEXT NOT NULL,
    command TEXT NOT NULL,
    clean INTEGER NOT NULL,
    exit_code INTEGER NOT NULL,
    output_tail TEXT NOT NULL,
    finished_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS run_by_commit ON run(repository, commit_id);
CREATE TABLE IF NOT EXISTS allowed_run (id INTEGER PRIMARY KEY REFERENCES run(id));
"""

TestRunner = Callable[[Sequence[str], Path], tuple[int, str]]


class EvidenceError(Exception):
    pass


class PushResolutionError(EvidenceError):
    pass


EXPLICIT_REFSPEC = "Cannot resolve the pushed refs locally. Use an explicit refspec such as HEAD:refs/heads/main."


def git(directory: Path, *args: str, config: tuple[str, ...] = (), missing_ok: bool = False) -> str:
    result = subprocess.run(
        [
            "git", *(word for item in config for word in ("-c", item)),
            "-c", "core.fsmonitor=false", "--no-optional-locks", "-C", str(directory), *args,
        ],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        errors="replace",
        timeout=2,
        env={**os.environ, "GIT_NO_LAZY_FETCH": "1", "GIT_ALLOW_PROTOCOL": "", "GIT_NO_REPLACE_OBJECTS": "1"},
        check=False,
    )
    if result.returncode and not (missing_ok and result.returncode == 1):
        raise EvidenceError(f"Git could not complete {args[0]}.")
    return result.stdout.removesuffix("\n")


@dataclass(frozen=True)
class Repository:
    common_dir: str
    directory: Path

    @classmethod
    def from_directory(cls, directory: Path) -> Repository:
        common_dir = git(directory, "rev-parse", "--path-format=absolute", "--git-common-dir")
        return cls(str(Path(common_dir).resolve()), directory)

    def commit(self, revision: str) -> str:
        return git(self.directory, "rev-parse", "--verify", "--end-of-options", f"{revision}^{{commit}}")

    def clean(self) -> bool:
        return not git(
            self.directory, "status", "--porcelain=v1", "--untracked-files=all", "--ignore-submodules=none",
        )


def push_command_denial(evidence: Evidence, command: str, cwd: Path) -> str | None:
    """Check a push whose source refs can be determined locally."""
    scanner = str(Path(__file__).resolve().parents[1] / ".githooks")
    if scanner not in sys.path:
        sys.path.insert(0, scanner)
    from boundary_agent import iter_segments
    from boundary_shell import classify

    prior_changes = False
    for segment in iter_segments(command):
        target = classify(segment.tokens)
        if target is None or target.tool != "git" or target.kind != "push":
            prior_changes = prior_changes or segment.tokens != ("git", "status")
            continue
        if target.has_option("--help", "-h"):
            continue
        if (
            target.git_dir is not None or target.work_tree is not None
            or os.path.basename(segment.tokens[0]) != "git"
            or any(item.startswith(("--namespace", "--config-env")) for item in segment.tokens)
        ):
            raise PushResolutionError("Run the push from its checkout with a literal git command.")
        if option_enabled(target, "-d", "--delete"):
            continue
        if prior_changes:
            raise PushResolutionError("Run the push separately so its repository and refs can be checked.")
        directory = cwd
        for folder in target.git_dirs:
            if "$" in folder or '`' in folder:
                raise PushResolutionError("Use a literal directory in git -C.")
            directory = directory / Path(folder).expanduser()
        repo = Repository.from_directory(directory)
        tips = push_tips(repo, target)
        reason = evidence.push_denial(repo, tips)
        if reason:
            return reason
        prior_changes = True
    return None


def option_enabled(target: Target, *names: str, default: bool = False) -> bool:
    disabling = tuple("--no-" + name[2:] for name in names if name.startswith("--"))
    return next((name in names for name, _value in reversed(target.options) if name in (*names, *disabling)), default)


def mapped_ref(ref: str, source: str, destination: str) -> str | None:
    prefix, star, suffix = source.partition("*")
    if not star:
        return destination if ref == source else None
    if ref.startswith(prefix) and ref.endswith(suffix) and len(ref) >= len(prefix) + len(suffix):
        return destination.replace("*", ref[len(prefix):len(ref) - len(suffix)], 1)
    return None


def refspecs_for_push(query, target: Target) -> tuple[str, tuple[str, ...]]:
    def get(key: str) -> str:
        return query("config", "--get", key, missing_ok=True)

    remote_option = next((value for name, value in reversed(target.options) if name == "--repo"), "")
    remote = target.positionals[0] if target.positionals else remote_option or ""
    specs = target.positionals[1:]
    if any(char in remote for char in ("$", '`')):
        raise PushResolutionError(EXPLICIT_REFSPEC)
    branch = ""
    if not remote or not specs:
        branch = query("symbolic-ref", "--quiet", "HEAD", missing_ok=True).removeprefix("refs/heads/")
    if not remote:
        push_remote = get(f"branch.{branch}.pushRemote") if branch else ""
        branch_remote = get(f"branch.{branch}.remote") if branch else ""
        remote = push_remote or get("remote.pushDefault") or branch_remote
        if not remote:
            remotes = query("remote").splitlines()
            remote = remotes[0] if len(remotes) == 1 else "origin"

    mirror = query("config", "--type=bool", "--get", f"remote.{remote}.mirror", missing_ok=True) == "true"
    if option_enabled(target, "--mirror", default=mirror) or option_enabled(target, "--all", "--branches"):
        raise PushResolutionError(EXPLICIT_REFSPEC)
    if specs or option_enabled(target, "--tags"):
        return remote, specs
    specs = tuple(query("config", "--get-all", f"remote.{remote}.push", missing_ok=True).splitlines())
    if specs:
        return remote, specs
    mode = get("push.default") or "simple"
    if mode == "nothing":
        return remote, ()
    if branch and mode in ("simple", "current"):
        return remote, (f"HEAD:refs/heads/{branch}",)
    if branch and mode in ("upstream", "tracking") and get(f"branch.{branch}.remote") == remote:
        upstream = query("config", "--get-all", f"branch.{branch}.merge", missing_ok=True).splitlines()
        if len(upstream) == 1 and upstream[0].startswith("refs/heads/"):
            return remote, (f"HEAD:{upstream[0]}",)
    raise PushResolutionError(EXPLICIT_REFSPEC)


def pushed_refs(query, specs: tuple[str, ...]) -> Iterable[tuple[str, str]]:
    words = iter(specs)
    for spec in words:
        if spec == "tag":
            name = next(words, "")
            if not name:
                raise PushResolutionError(EXPLICIT_REFSPEC)
            spec = f"refs/tags/{name}"
        if spec in (":", "+:"):
            raise PushResolutionError(EXPLICIT_REFSPEC)
        source, colon, destination = spec.removeprefix("+").partition(":")
        if any(char in source + destination for char in ("$", '`')):
            raise PushResolutionError(EXPLICIT_REFSPEC)
        if not source:
            continue
        if "*" in source:
            if not colon or source.count("*") != 1 or destination.count("*") != 1:
                raise PushResolutionError(EXPLICIT_REFSPEC)
            refs = query("for-each-ref", "--format=%(refname)").splitlines()
            yield from ((ref, mapped) for ref in refs if (mapped := mapped_ref(ref, source, destination)))
        else:
            yield source, destination


def tracking_refs(query, remote: str) -> tuple[list[tuple[str, str]], list[str]]:
    fetch = query("config", "--get-all", f"remote.{remote}.fetch", missing_ok=True).splitlines()
    if not fetch:
        return [("refs/heads/*", f"refs/remotes/{remote}/*")], []
    mappings, exclusions = [], []
    for spec in fetch:
        if spec.startswith("^"):
            exclusions.append(spec[1:])
        else:
            source, _, destination = spec.removeprefix("+").partition(":")
            if destination.startswith("refs/"):
                mappings.append((source, destination))
    return mappings, exclusions


def push_tips(repo: Repository, target: Target) -> list[str]:
    def query(*args: str, missing_ok: bool = False) -> str:
        return git(repo.directory, *args, config=target.git_config, missing_ok=missing_ok)

    def enabled(key: str) -> bool:
        return query("config", "--type=bool", "--get", key, missing_ok=True) == "true"

    remote, specs = refspecs_for_push(query, target)
    recurse = query("config", "--get", "push.recurseSubmodules", missing_ok=True).lower()
    if (target.has_option("--recurse-submodules") or recurse in ("on-demand", "only")
            or not recurse and enabled("submodule.recurse")):
        raise PushResolutionError("Push each affected submodule separately so its test evidence can be checked.")
    local_refs = list(pushed_refs(query, specs))
    if option_enabled(target, "--tags"):
        local_refs.extend((ref, ref) for ref in query("for-each-ref", "--format=%(refname)", "refs/tags").splitlines())
    if not local_refs:
        return []

    mappings, exclusions = tracking_refs(query, remote)

    def commit_of(ref: str) -> str:
        return query("rev-parse", "--verify", "--quiet", "--end-of-options", f"{ref}^{{commit}}", missing_ok=True)

    tips, tag_tips, pushed_commits = [], [], []
    for source, destination in dict.fromkeys(local_refs):
        commit = commit_of(source)
        if not commit:
            raise PushResolutionError(EXPLICIT_REFSPEC)
        pushed_commits.append(commit)
        source_ref = source if source.startswith("refs/") else query(
            "rev-parse", "--symbolic-full-name", "--verify", "--quiet", "--end-of-options", source, missing_ok=True,
        )
        if not destination:
            destination = source_ref
        elif not destination.startswith("refs/"):
            destination = f"refs/heads/{destination}"
        if destination.startswith("refs/tags/"):
            tag_tips.append(commit)
        elif not any(fnmatchcase(destination, exclusion) for exclusion in exclusions) and any(
            commit_of(tracking) == commit
            for pattern, local in mappings if (tracking := mapped_ref(destination, pattern, local))
        ):
            continue
        else:
            tips.append(commit)

    if option_enabled(target, "--follow-tags", default=enabled("push.followTags")):
        merged = (f"--merged={commit}" for commit in dict.fromkeys(pushed_commits))
        for entry in query("for-each-ref", "--format=%(objecttype) %(refname)", *merged, "refs/tags").splitlines():
            kind, _, ref = entry.partition(" ")
            if kind == "tag" and (commit := commit_of(ref)):
                tag_tips.append(commit)

    for commit in dict.fromkeys(tag_tips):
        roots = [local.partition("*")[0].rstrip("/") for _, local in mappings]
        matches = query("for-each-ref", "--format=%(refname)", f"--contains={commit}", "--", *roots) if roots else ""
        if not any(
            (source := mapped_ref(local_ref, local, pattern)) is not None
            and not any(fnmatchcase(source, exclusion) for exclusion in exclusions)
            for local_ref in matches.splitlines() for pattern, local in mappings
        ):
            tips.append(commit)
    return tips


def state_path() -> Path:
    state = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")
    return state / "hei5enbug-agent-setup" / "required-checks.sqlite3"


def run_test(command: Sequence[str], directory: Path) -> tuple[int, str]:
    try:
        process = subprocess.Popen(command, cwd=directory, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    except OSError as error:
        message = error.strerror or "Could not start the test command."
        print(message, file=sys.stderr)
        return 127, message
    tail = b""
    with process, process.stdout as output:
        while chunk := output.read1(OUTPUT_TAIL_BYTES):
            sys.stdout.buffer.write(chunk)
            sys.stdout.buffer.flush()
            tail = (tail + chunk)[-OUTPUT_TAIL_BYTES:]
    return process.returncode, tail.decode("utf-8", "replace")


@dataclass(frozen=True)
class Evidence:
    path: Path

    def writer(self) -> sqlite3.Connection:
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.close(os.open(self.path, os.O_CREAT | os.O_WRONLY, 0o600))
        connection = sqlite3.connect(self.path, timeout=1)
        try:
            connection.executescript(SCHEMA)
        except sqlite3.Error:
            connection.close()
            raise
        return connection

    def save_suite(self, repository: Repository, commands: Iterable[Sequence[str]]) -> None:
        names = tuple(dict.fromkeys(shlex.join(command) for command in commands))
        if not names or "" in names:
            raise EvidenceError("Give at least one nonempty test command.")
        with closing(self.writer()) as connection, connection:
            connection.execute("DELETE FROM suite WHERE repository = ?", (repository.common_dir,))
            connection.executemany(
                "INSERT INTO suite VALUES (?, ?, ?)",
                ((repository.common_dir, index, command) for index, command in enumerate(names)),
            )

    def record_run(
        self, repository: Repository, command: Sequence[str], *,
        runner: TestRunner = run_test, clock: Callable[[], int] = time.time_ns,
    ) -> int:
        if not command:
            raise EvidenceError("Give a test command after --.")
        commit = repository.commit("HEAD")
        clean = repository.clean()
        directory = Path(git(repository.directory, "rev-parse", "--show-toplevel"))
        exit_code, output_tail = runner(command, directory)
        finished_at = clock()
        clean = clean and repository.commit("HEAD") == commit and repository.clean()
        with closing(self.writer()) as connection, connection:
            connection.execute(
                """INSERT INTO run (repository, commit_id, command, clean, exit_code, output_tail, finished_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (repository.common_dir, commit, shlex.join(command), clean, exit_code, output_tail, finished_at),
            )
        if not clean:
            print("This run cannot count as push evidence because the checkout was dirty or HEAD changed.",
                  file=sys.stderr)
        return exit_code

    def allow(self, repository: Repository, revision: str) -> str:
        commit = repository.commit(revision)
        with closing(self.writer()) as connection, connection:
            failures = connection.execute(
                """INSERT OR IGNORE INTO allowed_run
                   SELECT MAX(run.id) FROM run JOIN suite USING (repository, command)
                   WHERE run.repository = ? AND commit_id = ? AND clean = 1 AND exit_code <> 0
                   GROUP BY command""",
                (repository.common_dir, commit),
            )
            if failures.rowcount == 0 and not connection.execute(
                """SELECT 1 FROM allowed_run JOIN run USING (id) JOIN suite USING (repository, command)
                   WHERE repository = ? AND commit_id = ? LIMIT 1""",
                (repository.common_dir, commit),
            ).fetchone():
                raise EvidenceError("No failed clean-tree runs for the saved suite were recorded for this commit.")
        return commit

    def push_denial(self, repository: Repository, tips: Iterable[str]) -> str | None:
        commits = tuple(dict.fromkeys(tips))
        if not commits:
            return None
        if not self.path.exists():
            return unknown_suite()
        uri = f"{self.path.resolve().as_uri()}?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=1)) as connection:
            connection.execute("BEGIN")
            suite = [
                command for (command,) in connection.execute(
                    "SELECT command FROM suite WHERE repository = ? ORDER BY position", (repository.common_dir,),
                )
            ]
            if not suite:
                return unknown_suite()
            missing = []
            for commit in commits:
                accepted = {
                    command for (command,) in connection.execute(
                        """SELECT command FROM run LEFT JOIN allowed_run USING (id)
                           WHERE repository = ? AND commit_id = ? AND clean = 1
                           AND (exit_code = 0 OR allowed_run.id IS NOT NULL)""",
                        (repository.common_dir, commit),
                    )
                }
                missing.extend(f"{commit}  {command}" for command in suite if command not in accepted)
        if missing:
            return (
                "Push denied. From a clean checkout of each listed commit, run its missing whole-suite commands "
                "through required_checks.py run -- <command>.\n" + "\n".join(missing)
            )
        return None


def unknown_suite() -> str:
    return (
        "Push denied. No whole-suite commands are saved for this repository. Find every test command in the "
        "repository instructions, README, or CI, or ask the user which commands to use. Save them with "
        "required_checks.py suite '<command>' ... before recording runs."
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    suite = commands.add_parser("suite", help="save the full suite, one quoted command per argument")
    suite.add_argument("commands", nargs="+")
    run = commands.add_parser("run", help="run a test command after -- and record its evidence")
    run.add_argument("command", nargs=argparse.REMAINDER)
    allow = commands.add_parser("allow", help="record the user's approval for failed runs at one commit")
    allow.add_argument("--commit", required=True)
    args = parser.parse_args()
    try:
        repository = Repository.from_directory(Path.cwd())
        evidence = Evidence(state_path())
        if args.action == "suite":
            evidence.save_suite(repository, (shlex.split(command) for command in args.commands))
            print("Saved the whole-suite commands.")
        elif args.action == "run":
            return evidence.record_run(repository, args.command[1:] if args.command[:1] == ["--"] else args.command)
        else:
            print(f"Recorded approval for failed runs at {evidence.allow(repository, args.commit)}.")
    except (EvidenceError, OSError, ValueError, sqlite3.Error, subprocess.SubprocessError) as error:
        print(f"required_checks.py: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
