"""In a clone of a fork, the merged-content base comes from `upstream`, never from the fork's own default branch."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from git_content_check import FAIL, PASS, UNREADABLE, GitError, Repository  # noqa: E402

ENV = {
    **os.environ, "GIT_AUTHOR_NAME": "demo", "GIT_AUTHOR_EMAIL": "demo@example.com",
    "GIT_COMMITTER_NAME": "demo", "GIT_COMMITTER_EMAIL": "demo@example.com",
    "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull,
}
FORK_URL = "https://github.example.com/me/demo.git"
UPSTREAM_URL = "https://github.example.com/team/demo.git"


def sh(path, *args):
    done = subprocess.run(["git", "-C", str(path), *args], capture_output=True, text=True, env=ENV, check=True)
    return done.stdout.strip()


def commit(path, name, text):
    (Path(path) / name).write_text(text, encoding="utf-8")
    sh(path, "add", name)
    sh(path, "commit", "-q", "-m", f"change {name}")


class Fork:
    """`demo-a` clones a fork (`origin`) of `upstream`. A second clone, `maintainer`, merges into `upstream`."""

    def __init__(self, root: Path):
        self.root = root
        self.upstream = root / "upstream.git"
        self.fork = root / "fork.git"
        self.clone = root / "demo-a"
        self.maintainer = root / "maintainer"
        self.urls: dict[str, str] = {}
        self.gh: dict[str, dict] = {}
        self.calls: list[list[str]] = []
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.upstream)], check=True, env=ENV)
        subprocess.run(["git", "clone", "-q", str(self.upstream), str(self.maintainer)], check=True,
                       capture_output=True, env=ENV)
        sh(self.maintainer, "checkout", "-q", "-b", "main")
        commit(self.maintainer, "README.md", "demo\n")
        sh(self.maintainer, "push", "-q", "origin", "main")
        subprocess.run(["git", "clone", "-q", "--bare", str(self.upstream), str(self.fork)], check=True,
                       capture_output=True, env=ENV)
        subprocess.run(["git", "clone", "-q", str(self.fork), str(self.clone)], check=True,
                       capture_output=True, env=ENV)
        sh(self.clone, "remote", "add", "upstream", str(self.upstream))

    def runner(self, argv, *, input_text=None):
        self.calls.append(list(argv))
        if argv[0] == "gh":
            reply = self.gh.get(argv[-1])
            return (0, json.dumps(reply), "") if reply else (1, "", "no pull request")
        if argv[0] == "git" and argv[argv.index("-C") + 2:][:2] == ["remote", "get-url"] and argv[-1] in self.urls:
            return 0, self.urls[argv[-1]] + "\n", ""
        done = subprocess.run(argv, text=True, capture_output=True, env=ENV, input=input_text, check=False)
        return done.returncode, done.stdout, done.stderr

    def repository(self) -> Repository:
        return Repository(self.clone, self.runner)

    def work_branch(self, name, file="work.txt"):
        """Commit one change on a new branch of the clone and push it to the fork."""
        sh(self.clone, "switch", "-q", "-c", name, "origin/main")
        commit(self.clone, file, f"{name}\n")
        commit(self.clone, "second.txt", f"{name} second\n")
        sh(self.clone, "push", "-q", "-u", "origin", name)
        sh(self.clone, "switch", "-q", "--detach", "origin/main")
        return sh(self.clone, "rev-parse", name)

    def merge_upstream(self, branch, target="main"):
        """Squash-merge `branch` (pushed to the fork) into `target` of `upstream`, as a maintainer would."""
        sh(self.maintainer, "fetch", "-q", str(self.fork), f"refs/heads/{branch}:refs/remotes/fork/{branch}")
        if target == "main":
            sh(self.maintainer, "switch", "-q", "main")
        else:
            sh(self.maintainer, "switch", "-q", "-c", target, "main")
        sh(self.maintainer, "merge", "--squash", f"fork/{branch}")
        sh(self.maintainer, "commit", "-q", "-m", f"Squash {branch}")
        sh(self.maintainer, "push", "-q", "origin", target)
        sh(self.maintainer, "switch", "-q", "main")

    def merge_fork_default(self, branch):
        """Squash-merge `branch` into the fork's own default branch only."""
        sh(self.clone, "fetch", "-q", "origin")
        sh(self.clone, "switch", "-q", "-c", "scratch-main", "origin/main")
        sh(self.clone, "merge", "--squash", branch)
        sh(self.clone, "commit", "-q", "-m", f"Squash {branch}")
        sh(self.clone, "push", "-q", "origin", "scratch-main:main")
        sh(self.clone, "switch", "-q", "--detach", "origin/main")
        sh(self.clone, "branch", "-q", "-D", "scratch-main")


@pytest.fixture
def fork(tmp_path):
    return Fork(tmp_path)


def test_업스트림에만_스쿼시_병합된_작업은_업스트림_기준으로_통과한다(fork):
    """Regression: the base was `refs/remotes/origin/main`, so work merged only into upstream failed the content check."""
    # given
    fork.work_branch("feature/demo-1")
    fork.merge_upstream("feature/demo-1")
    repo = fork.repository()
    # when
    base = repo.resolve_base("feature/demo-1")
    verdict = repo.content("refs/heads/feature/demo-1", base)
    # then
    assert base.ref == "refs/remotes/upstream/main" and base.remote == "upstream"
    assert verdict["status"] == PASS and verdict["value"]["base"] == "refs/remotes/upstream/main"
    assert verdict["value"]["method"] == "patch-id"


def test_포크의_기본_브랜치에만_병합된_작업은_내용_검사에서_실패한다(fork):
    """Regression guard: work only in the fork's default branch may still have to go upstream, so it stays."""
    # given
    fork.work_branch("feature/demo-2")
    fork.merge_fork_default("feature/demo-2")
    repo = fork.repository()
    # when
    base = repo.resolve_base("feature/demo-2")
    verdict = repo.content("refs/heads/feature/demo-2", base)
    # then
    assert base.ref == "refs/remotes/upstream/main"
    assert verdict["status"] == FAIL and "refs/remotes/upstream/main" in verdict["value"]


def test_업스트림_가져오기가_실패하면_포크에_작업이_있어도_기준을_읽지_못한다(fork):
    """Regression: a failed upstream fetch must not fall back to origin, whose default branch has the work."""
    # given
    fork.work_branch("feature/demo-3")
    fork.merge_fork_default("feature/demo-3")
    sh(fork.clone, "remote", "set-url", "upstream", str(fork.root / "missing.git"))
    # when / then
    with pytest.raises(GitError, match="git fetch"):
        fork.repository().resolve_base("feature/demo-3")


def test_업스트림_기본_브랜치를_읽지_못하고_PR_대상도_없으면_기준을_읽지_못한다(fork):
    """Regression: an unreadable upstream default branch must not fall back to origin/main."""
    # given
    fork.work_branch("feature/demo-3b")
    fork.merge_fork_default("feature/demo-3b")
    sh(fork.upstream, "symbolic-ref", "HEAD", "refs/heads/gone")
    # when / then
    with pytest.raises(GitError, match="default branch of upstream"):
        fork.repository().resolve_base("feature/demo-3b")


def test_업스트림과_이력이_닿지_않으면_내용_검사를_읽지_못한다(fork):
    """An upstream with no shared history proves nothing, so the check is unreadable and the item stays."""
    # given
    head = fork.work_branch("feature/demo-3c")
    other = fork.root / "unrelated"
    subprocess.run(["git", "init", "-q", "-b", "main", str(other)], check=True, env=ENV)
    commit(other, "x.txt", "x\n")
    sh(fork.clone, "remote", "set-url", "upstream", str(other))
    repo = fork.repository()
    # when
    base = repo.resolve_base("feature/demo-3c")
    verdict = repo.content(head, base)
    # then
    assert base.ref == "refs/remotes/upstream/main" and verdict["status"] == UNREADABLE


def test_분리된_HEAD도_업스트림에_있는_커밋이면_통과한다(fork):
    """Regression: a detached worktree was judged against origin/main, which lacks the upstream commit."""
    # given
    commit(fork.maintainer, "late.txt", "late\n")
    sh(fork.maintainer, "push", "-q", "origin", "main")
    sh(fork.clone, "fetch", "-q", "upstream")
    detached = sh(fork.clone, "rev-parse", "upstream/main")
    repo = fork.repository()
    # when
    base = repo.resolve_base(None)
    verdict = repo.content(detached, base)
    # then
    assert base.ref == "refs/remotes/upstream/main"
    assert verdict["status"] == PASS and verdict["value"]["method"] == "ancestor"


def test_포크에_없는_커밋이_있으면_업스트림에_병합돼_있어도_푸시_검사는_실패한다(fork):
    """The push check keeps using the branch's own tracking branch, not the upstream base."""
    # given
    fork.work_branch("feature/demo-5")
    fork.merge_upstream("feature/demo-5")
    sh(fork.clone, "switch", "-q", "feature/demo-5")
    commit(fork.clone, "more.txt", "more\n")
    repo = fork.repository()
    # when
    base = repo.resolve_base("feature/demo-5")
    pushed = repo.pushed(sh(fork.clone, "rev-parse", "HEAD"), "refs/remotes/origin/feature/demo-5")
    # then
    assert base.remote == "upstream"
    assert pushed["status"] == FAIL and pushed["value"] == 1


def github_fork(fork, branch):
    fork.urls = {"origin": FORK_URL, "upstream": UPSTREAM_URL}
    fork.work_branch(branch)
    fork.merge_upstream(branch, "develop")


def test_포크의_소유자와_브랜치로_찾은_PR_대상이_업스트림_기본_브랜치를_읽지_못해도_기준이_된다(fork):
    """Regression: the PR lookup asked the fork's repository, so a PR into upstream's develop was never found."""
    # given
    github_fork(fork, "feature/demo-6")
    sh(fork.upstream, "symbolic-ref", "HEAD", "refs/heads/gone")
    fork.gh = {"me:feature/demo-6": {"baseRefName": "develop", "state": "MERGED"}}
    repo = fork.repository()
    # when
    base = repo.resolve_base("feature/demo-6")
    # then
    assert (base.ref, base.pr_state) == ("refs/remotes/upstream/develop", "MERGED")
    asked = next(call for call in fork.calls if call[0] == "gh")
    assert asked[:4] == ["gh", "pr", "view", "--repo"] and asked[4] == "github.example.com/team/demo"
    assert asked[-1] == "me:feature/demo-6"


def test_같은_이름의_다른_기여자_PR은_결과를_바꾸지_않는다(fork):
    """Regression guard: only the fork owner's head is read, never another owner's PR with the same branch name."""
    # given
    github_fork(fork, "feature/demo-6")
    fork.gh = {"me:feature/demo-6": {"baseRefName": "develop", "state": "MERGED"},
               "other:feature/demo-6": {"baseRefName": "main", "state": "OPEN"},
               "feature/demo-6": {"baseRefName": "main", "state": "OPEN"}}
    repo = fork.repository()
    # when
    base = repo.resolve_base("feature/demo-6")
    # then
    assert (base.ref, base.pr_state) == ("refs/remotes/upstream/develop", "MERGED")
    assert [call[-1] for call in fork.calls if call[0] == "gh"] == ["me:feature/demo-6"]


def test_다른_기여자의_PR만_있으면_업스트림_기본_브랜치를_쓰고_PR_상태는_없다(fork):
    # given
    github_fork(fork, "feature/demo-6")
    fork.gh = {"other:feature/demo-6": {"baseRefName": "develop", "state": "OPEN"}}
    # when
    base = fork.repository().resolve_base("feature/demo-6")
    # then
    assert (base.ref, base.pr_state) == ("refs/remotes/upstream/main", None)


@pytest.mark.parametrize(("remotes", "urls", "expected"), [
    (("origin",), {}, "origin"),
    (("upstream",), {}, "upstream"),
    (("origin", "upstream"), {"origin": UPSTREAM_URL, "upstream": "git@github.example.com:team/demo.git"}, "origin"),
    (("origin", "upstream"), {"origin": "git@GitHub.example.com:team/demo", "upstream": UPSTREAM_URL}, "origin"),
])
def test_원격이_하나이거나_두_원격이_같은_저장소면_기존_규칙대로_기준을_고른다(fork, remotes, urls, expected):
    """Regression guard: only a clone whose `origin` and `upstream` name different repositories changes."""
    # given
    if "origin" not in remotes:
        sh(fork.clone, "remote", "remove", "origin")
    if "upstream" not in remotes:
        sh(fork.clone, "remote", "remove", "upstream")
    fork.urls = urls
    # when
    base = fork.repository().resolve_base("main")
    # then
    assert base.remote == expected and base.ref == f"refs/remotes/{expected}/main"


def test_같은_저장소_이름이어도_호스트가_다르면_포크로_본다(fork):
    """Two remotes with the same owner and name on different hosts are different repositories."""
    # given
    fork.urls = {"origin": "https://git.example.org/team/demo.git", "upstream": UPSTREAM_URL}
    # when
    base = fork.repository().resolve_base("main")
    # then
    assert base.remote == "upstream"
