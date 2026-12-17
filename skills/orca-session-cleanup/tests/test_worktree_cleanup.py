from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from test_cleanup_checks import GIT_ENV, Rig, checks, commit, ok, sh


class CleanupRig(Rig):
    def __init__(self, root: Path):
        super().__init__(root)
        sh(self.path, "switch", "-q", "main")
        sh(self.path, "branch", "-D", "feature")
        self.checkout = self.path
        self.managed = None
        self.calls = []
        self.pr_target = None
        self.git_failure = None
        self.shell = None

    def branch(self, name):
        sh(self.checkout, "switch", "-q", "-c", name)
        commit(self.checkout, "a.txt", f"{name}\n")
        sh(self.checkout, "switch", "-q", "main")

    def worktree(self, name, branch=None):
        path = self.root / name
        sh(self.checkout, "worktree", "add", "-q", str(path), *([branch] if branch else ["--detach"]))
        return path.resolve()

    def listed(self):
        rows = [{"id": "repo-demo::main", "path": str(self.checkout), "isMainWorktree": True, "hostId": "local"}]
        if self.managed:
            rows.append({"id": self.worktree_id, "path": str(self.managed), "isMainWorktree": False, "hostId": "local"})
        return rows

    def __call__(self, argv, *, input_text=None):
        self.calls.append(list(argv))
        if argv[0] == "git":
            if self.git_failure and self.git_failure in argv:
                return 128, "", "Git could not read the object"
            if self.pr_target and argv[argv.index("-C") + 2:][:2] == ["remote", "get-url"]:
                return 0, "https://github.example.com/demo/repo.git\n", ""
            done = subprocess.run(argv, text=True, capture_output=True, env=GIT_ENV, input=input_text, check=False)
            return done.returncode, done.stdout, done.stderr
        if argv[0] == "gh":
            if self.pr_target:
                return 0, json.dumps({"baseRefName": self.pr_target, "state": "MERGED"}), ""
            return 1, "", "no pull request"
        if argv[0] == "lsof":
            cwd = self.managed if self.shell else self.checkout
            return 0, f"p500\nn{cwd}\n", ""
        if argv[0] == "ps":
            return 0, "500 1 tty-demo zsh -zsh\n", ""
        verb = tuple(argv[1:3])
        if verb == ("repo", "list"):
            return ok({"repos": [{"id": "repo-demo", "path": str(self.checkout), "kind": "git"}]})
        if verb == ("worktree", "list"):
            return ok({"worktrees": self.listed()})
        if verb == ("worktree", "ps"):
            rows = []
            if self.managed:
                rows.append({"worktreeId": self.worktree_id, "path": str(self.managed), "repoId": "repo-demo",
                             "repo": "demo", "branch": "refs/heads/feature/demo-h", "hostId": "local",
                             "isMainWorktree": False, "agents": [], "liveTerminalCount": int(self.shell is not None)})
            return ok({"worktrees": rows})
        if verb == ("worktree", "rm"):
            sh(self.checkout, "worktree", "remove", str(self.managed))
            sh(self.checkout, "branch", "-D", "feature/demo-h")
            self.managed = None
            return ok({})
        if verb == ("terminal", "list"):
            return ok({"terminals": [self.shell] if self.shell else []})
        if self.shell:
            if verb == ("diagnostics", "memory"):
                return ok({"host": {}, "worktrees": [{"sessions": [{"sessionId": self.shell["ptyId"], "pid": 500}]}]})
            if verb == ("terminal", "show"):
                return ok({"terminal": self.shell})
            if verb == ("terminal", "read"):
                return ok({"terminal": {"handle": self.shell["handle"], "source": "screen", "status": "running",
                                        "tail": ["demo % "], "truncated": False, "limited": False}})
            if verb == ("terminal", "close"):
                self.shell = None
                return ok({})
        return super().__call__(argv)

    def overview(self, capsys, *args):
        code = checks.overview.main(args, runner=self, now_ms=0, env={})
        output = capsys.readouterr()
        assert code == 0, output.err
        return json.loads(output.out)


@pytest.fixture
def rig(tmp_path):
    return CleanupRig(tmp_path)


def test_overview_lists_git_only_worktree(rig, capsys):
    """Orca에 없는 Git 워크트리도 브랜치와 함께 목록에 나온다."""
    # given
    rig.branch("feature/demo-a")
    path = rig.worktree("demo-a", "feature/demo-a")
    # when
    report = rig.overview(capsys)
    # then
    assert [(row["path"], row["branch"]) for row in report["git_worktrees"]] == [(str(path), "feature/demo-a")]
    assert sum("worktree" in call and "--porcelain" in call for call in rig.calls) == 1
    assert sum("for-each-ref" in call for call in rig.calls) == 1


def test_missing_worktree_record_is_removed(rig, capsys):
    """폴더가 사라진 잠금 없는 워크트리 기록은 질문 없이 제거된다."""
    # given
    path = rig.worktree("demo-b")
    shutil.rmtree(path)
    # when
    report = rig.overview(capsys, "--cleanup-safe")
    # then
    assert [row["path"] for row in report["prunable_worktrees"]] == [str(path)]
    assert [(row["path"], row["decision"]) for row in report["cleanup"]] == [(str(path), "removed")]
    assert str(path) not in sh(rig.checkout, "worktree", "list", "--porcelain")


def test_squash_survives_later_edits_and_upstream_deletion(rig, capsys):
    """스쿼시 병합 뒤 같은 줄이 바뀌고 원격 브랜치가 없어져도 로컬 브랜치는 질문 없이 삭제된다."""
    # given
    branch = "feature/demo-c"
    rig.branch(branch)
    sh(rig.checkout, "switch", "-q", branch)
    commit(rig.checkout, "a.txt", "second feature edit\n")
    sh(rig.checkout, "push", "-q", "-u", "origin", branch)
    sh(rig.checkout, "switch", "-q", "main")
    sh(rig.checkout, "merge", "-q", "--squash", branch)
    sh(rig.checkout, "commit", "-q", "-m", "squash the feature")
    commit(rig.checkout, "a.txt", "main edits the same line again\n")
    sh(rig.checkout, "push", "-q", "origin", "main")
    sh(rig.origin, "update-ref", "-d", f"refs/heads/{branch}")
    sh(rig.checkout, "switch", "-q", branch)
    legacy_merged = checks.merged_into_ref(rig, str(rig.checkout), "origin/main")
    legacy_squash = checks.squash_possible(rig, str(rig.checkout), "origin/main", legacy_merged)
    assert (legacy_merged["status"], legacy_squash["status"]) == ("fail", "fail")
    sh(rig.checkout, "switch", "-q", "main")
    # when
    report = rig.overview(capsys, "--cleanup-safe")
    # then
    row, = report["cleanup"]
    assert (row["branch"], row["decision"]) == (branch, "removed")
    assert row["checks"]["content"]["status"] == "pass"
    assert row["checks"]["content"]["value"]["method"] == "patch-id"
    assert row["checks"]["pushed"]["status"] == "not_applicable"
    assert branch not in sh(rig.checkout, "branch", "--list")
    assert "main edits the same line again" in (rig.checkout / "a.txt").read_text()


@pytest.mark.parametrize("pushed, name, decision", [(False, "demo-d", "keep"), (True, "demo-e", "ask")])
def test_unmerged_local_branch(rig, capsys, pushed, name, decision):
    """기준에 없는 변경은 원격에 모두 푸시된 브랜치만 질문에 올린다."""
    # given
    branch = f"feature/{name}"
    rig.branch(branch)
    if pushed:
        sh(rig.checkout, "push", "-q", "-u", "origin", branch)
    # when
    report = rig.overview(capsys, "--cleanup-safe")
    # then
    row, = report["cleanup"]
    assert (row["branch"], row["decision"]) == (branch, decision)
    assert row["checks"]["content"]["status"] == "fail"
    assert branch in sh(rig.checkout, "branch", "--list")


def test_dirty_git_worktree_is_kept(rig, capsys):
    """로컬 변경이 남은 Git 워크트리는 질문에 올리지 않고 그대로 둔다."""
    # given
    path = rig.worktree("demo-f")
    (path / "a.txt").write_text("uncommitted\n")
    # when
    report = rig.overview(capsys, "--cleanup-safe")
    # then
    row, = report["cleanup"]
    assert (row["path"], row["decision"]) == (str(path), "keep")
    assert row["checks"]["status_clean"]["status"] == "fail"
    assert (path / "a.txt").read_text() == "uncommitted\n"


def test_locked_missing_worktree_is_offered(rig, capsys):
    """폴더는 없지만 잠긴 워크트리 기록은 질문에 올리고 남겨 둔다."""
    # given
    path = rig.worktree("demo-g")
    sh(rig.checkout, "worktree", "lock", str(path))
    shutil.rmtree(path)
    # when
    report = rig.overview(capsys, "--cleanup-safe")
    # then
    row, = report["cleanup"]
    assert (row["path"], row["decision"]) == (str(path), "ask")
    assert row["checks"]["unlocked"]["status"] == "fail"
    assert str(path) in sh(rig.checkout, "worktree", "list", "--porcelain")


def test_idle_orca_workspace_is_removed(rig, capsys):
    """에이전트가 없고 모든 검사를 통과한 Orca 워크스페이스는 질문 없이 정리된다."""
    # given
    branch = "feature/demo-h"
    rig.branch(branch)
    sh(rig.checkout, "merge", "-q", branch)
    sh(rig.checkout, "push", "-q", "origin", "main")
    sh(rig.checkout, "push", "-q", "-u", "origin", branch)
    rig.managed = path = rig.worktree("demo-h", branch)
    rig.shell = {"handle": "term_demo_h", "tabId": "tab-demo", "leafId": "leaf-demo",
                 "ptyId": "pty-demo", "incarnationId": "start-demo",
                 "worktreeId": rig.worktree_id, "executionHostId": "local", "connected": True, "writable": True}
    # when
    report = rig.overview(capsys, "--cleanup-safe")
    # then
    row, = report["cleanup"]
    assert (row["path"], row["decision"]) == (str(path), "removed")
    assert not path.exists()
    writes = [call[1:3] for call in rig.calls if call[0] == "orca" and call[2] in ("close", "rm", "send")]
    assert writes == [["terminal", "close"], ["worktree", "rm"]]
    assert sh(rig.origin, "rev-parse", f"refs/heads/{branch}").strip()


def test_approved_cleanup_only_removes_selected_item(rig, capsys):
    """푸시한 미병합 브랜치의 정리를 승인하면 고른 브랜치만 삭제한다."""
    # given
    accepted, other = "feature/demo-a", "feature/demo-z"
    rig.branch(accepted)
    sh(rig.checkout, "push", "-q", "-u", "origin", accepted)
    sh(rig.checkout, "branch", other, "main")
    head = sh(rig.checkout, "rev-parse", accepted).strip()
    # when
    report = rig.overview(capsys, "--cleanup-approved", "local_branches", str(rig.checkout), accepted, head)
    # then
    assert [(row["branch"], row["decision"]) for row in report["cleanup"]] == [(accepted, "removed")]
    assert accepted not in sh(rig.checkout, "branch", "--list")
    assert other in sh(rig.checkout, "branch", "--list")
    assert sh(rig.origin, "rev-parse", f"refs/heads/{accepted}").strip() == head


def test_pull_request_target_takes_precedence(rig, capsys):
    """PR 대상인 develop에만 병합된 브랜치는 develop을 기준으로 확인해 삭제한다."""
    # given
    branch = "feature/demo-pr"
    rig.branch(branch)
    sh(rig.checkout, "push", "-q", "origin", f"{branch}:refs/heads/develop")
    rig.pr_target = "develop"
    # when
    report = rig.overview(capsys, "--cleanup-safe")
    # then
    row, = report["cleanup"]
    assert (row["branch"], row["decision"]) == (branch, "removed")
    assert row["checks"]["content"]["value"]["base"] == "refs/remotes/origin/develop"
    assert sum("fetch" in call for call in rig.calls) == 1


def test_cherry_picked_changes_are_merged(rig, capsys):
    """커밋 해시가 달라도 기준 브랜치에 모든 변경이 들어 있으면 삭제한다."""
    # given
    branch = "feature/demo-pick"
    rig.branch(branch)
    sh(rig.checkout, "cherry-pick", "-x", branch)
    sh(rig.checkout, "push", "-q", "origin", "main")
    # when
    report = rig.overview(capsys, "--cleanup-safe")
    # then
    row, = report["cleanup"]
    assert (row["branch"], row["decision"]) == (branch, "removed")
    assert row["checks"]["content"]["value"]["method"] == "cherry"


def test_git_failure_is_offered_without_removal(rig, capsys):
    """Git이 커밋을 읽지 못하면 브랜치를 지우지 않고 읽기 실패를 질문에 올린다."""
    # given
    branch = "feature/demo-unreadable"
    sh(rig.checkout, "branch", branch, "main")
    rig.git_failure = "merge-base"
    # when
    report = rig.overview(capsys, "--cleanup-safe")
    # then
    row, = report["cleanup"]
    assert (row["branch"], row["decision"]) == (branch, "ask")
    assert row["checks"]["content"]["status"] == "unreadable"
    assert branch in sh(rig.checkout, "branch", "--list")


def fork_rig(rig):
    """Make `origin` a fork of a second repository, added as `upstream`."""
    upstream = rig.root / "upstream.git"
    shutil.copytree(rig.origin, upstream)
    sh(rig.checkout, "remote", "add", "upstream", str(upstream))
    sh(rig.checkout, "fetch", "-q", "upstream")


def squash_into_upstream(rig, branch):
    sh(rig.checkout, "switch", "-q", "-c", "maintainer-main", "upstream/main")
    sh(rig.checkout, "merge", "--squash", branch)
    sh(rig.checkout, "commit", "-q", "-m", f"Squash {branch}")
    sh(rig.checkout, "push", "-q", "upstream", "maintainer-main:main")
    sh(rig.checkout, "switch", "-q", "main")
    sh(rig.checkout, "branch", "-q", "-D", "maintainer-main")


def test_fork_clone_branch_merged_only_into_upstream_is_removed(rig, capsys):
    """포크 클론에서 업스트림에만 병합된 브랜치는 업스트림 기준으로 확인해 삭제한다. 예전에는 origin/main 기준이라 남았다."""
    # given
    branch = "feature/demo-fork"
    rig.branch(branch)
    sh(rig.checkout, "push", "-q", "-u", "origin", branch)
    fork_rig(rig)
    squash_into_upstream(rig, branch)
    # when
    report = rig.overview(capsys, "--cleanup-safe")
    # then
    row, = report["cleanup"]
    assert (row["branch"], row["decision"]) == (branch, "removed")
    assert row["checks"]["content"]["value"]["base"] == "refs/remotes/upstream/main"
    assert branch not in sh(rig.checkout, "branch", "--list")


def test_fork_clone_branch_merged_only_into_fork_default_branch_stays(rig, capsys):
    """포크의 기본 브랜치에만 병합된 브랜치는 업스트림에 아직 가야 할 수 있어 내용 검사에서 실패하고 남는다."""
    # given
    branch = "feature/demo-fork-only"
    rig.branch(branch)
    sh(rig.checkout, "push", "-q", "-u", "origin", branch)
    fork_rig(rig)
    sh(rig.checkout, "merge", "-q", "--squash", branch)
    sh(rig.checkout, "commit", "-q", "-m", "Squash into the fork")
    sh(rig.checkout, "push", "-q", "origin", "main")
    # when
    report = rig.overview(capsys, "--cleanup-safe")
    # then
    row, = report["cleanup"]
    assert (row["branch"], row["decision"]) == (branch, "ask")
    assert row["checks"]["content"]["status"] == "fail"
    assert branch in sh(rig.checkout, "branch", "--list")


def test_fork_clone_with_failed_upstream_fetch_keeps_branch(rig, capsys):
    """업스트림 가져오기가 실패하면 origin으로 넘어가지 않고 읽지 못함으로 남긴다."""
    # given
    branch = "feature/demo-fork-fetch"
    rig.branch(branch)
    sh(rig.checkout, "push", "-q", "-u", "origin", branch)
    fork_rig(rig)
    sh(rig.checkout, "merge", "-q", "--squash", branch)
    sh(rig.checkout, "commit", "-q", "-m", "Squash into the fork")
    sh(rig.checkout, "push", "-q", "origin", "main")
    sh(rig.checkout, "remote", "set-url", "upstream", str(rig.root / "missing.git"))
    # when
    report = rig.overview(capsys, "--cleanup-safe")
    # then
    row, = report["cleanup"]
    assert (row["branch"], row["decision"]) == (branch, "ask")
    assert row["checks"]["content"]["status"] == "unreadable"
    assert branch in sh(rig.checkout, "branch", "--list")
