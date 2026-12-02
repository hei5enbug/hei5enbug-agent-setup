"""Public boundary hooks: every pushed blob version and variables expanded in a command."""

from __future__ import annotations

import json
import signal
import sys
from unittest.mock import patch

from test_public_boundary_hooks import (
    OWN_ORIGIN,
    REPO_ROOT,
    SECRET,
    ZERO_SHA,
    SandboxCase,
    boundary_agent,
)

sys.path.insert(0, str(REPO_ROOT / "scripts"))
import boundary_git  # noqa: E402
import hook_runtime  # noqa: E402


class RangeBlobTests(SandboxCase):
    def outgoing_range(self) -> tuple[str, str, str]:
        self.stage("a.txt", "clean\n")
        base = self.commit("first")
        self.stage("a.txt", f"key {SECRET}\n")
        leaking = self.commit("second")
        self.stage("a.txt", "clean again\n")
        return base, leaking, self.commit("third")

    def test_범위_안_커밋이_넣고_뒤_커밋이_지운_비밀_값도_pre_push가_막는다(self) -> None:
        """tip에서는 사라진 값도 중간 커밋에 있으면 막고, 걸린 경로와 짧은 커밋을 알려야 한다."""
        # given
        base, leaking, head = self.outgoing_range()
        line = f"refs/heads/main {head} refs/heads/main {base}\n"

        # when
        result = self.mode("pre-push", "origin", OWN_ORIGIN, stdin=line)

        # then
        self.assertEqual(1, result.returncode)
        self.assertIn(f"commit {leaking[:12]} a.txt:1: github-token", result.stderr)
        self.assertNotIn(SECRET, result.stderr)

    def test_범위_안_커밋이_넣고_뒤_커밋이_지운_비밀_값도_git_push_훅이_막는다(self) -> None:
        """에이전트 훅의 push 검사도 중간 커밋의 값을 막아야 한다."""
        # given
        self.outgoing_range()

        # when
        result = self.hook("git push origin main")

        # then
        self.assertEqual(2, result.returncode)
        self.assertIn("a.txt:1: github-token", result.stderr)

    def test_깨끗한_범위는_통과한다(self) -> None:
        """모든 커밋의 모든 버전이 깨끗하면 pre-push가 0으로 끝나야 한다."""
        # given
        self.stage("a.txt", "clean\n")
        self.commit("first")
        self.stage("a.txt", "clean again\n")
        head = self.commit("second")
        line = f"refs/heads/main {head} refs/heads/main {ZERO_SHA}\n"

        # when
        result = self.mode("pre-push", "origin", OWN_ORIGIN, stdin=line)

        # then
        self.assertEqual(0, result.returncode, result.stderr)


class VariableExpansionTests(SandboxCase):
    def test_앞에서_대입한_변수로_넘긴_비밀_본문을_막는다(self) -> None:
        """대입 형태와 export 형태 모두 본문 변수를 풀어서 검사해야 한다."""
        # given
        commands = [
            f'BODY="{SECRET}"; gh issue create --title t --body "$BODY"',
            f'export BODY="{SECRET}"; gh issue create --title t --body "${{BODY}}"',
        ]

        # when
        results = [self.hook(command) for command in commands]

        # then
        self.assertEqual([2, 2], [result.returncode for result in results])
        self.assertTrue(all("github-token" in result.stderr for result in results))
        self.assertTrue(all(SECRET not in result.stderr for result in results))

    def test_환경변수가_가리키는_홈_경로_본문을_막는다(self) -> None:
        """셸이 풀어서 올릴 환경변수 값이 홈 경로면 본문에서도 막아야 한다."""
        # given
        env = {**self.env, "HOME": "/home/" + "jdoe"}

        # when
        result = self.hook('gh issue create --title t --body "dir $HOME/x"', env=env)

        # then
        self.assertEqual(2, result.returncode)
        self.assertIn("home-path", result.stderr)

    def test_알_수_없는_변수를_든_본문은_통과한다(self) -> None:
        """풀 수 없는 변수는 쓴 그대로 두고 검사하므로 값이 없으면 통과해야 한다."""
        # given
        command = 'gh issue create --title t --body "see $UNKNOWN_BODY_VAR"'

        # when
        result = self.hook(command)

        # then
        self.assertEqual(0, result.returncode, result.stderr)

    def test_홈_변수로_준_작업_폴더_인자는_막지_않는다(self) -> None:
        """git -C 인자의 $HOME이 홈 경로 모양으로 풀려도 디렉터리 인자는 보고하지 않아야 한다."""
        # given
        home = self.root / "home" / "jdoe"
        repo = self.make_repo(home / "repo", OWN_ORIGIN, with_hooks=True)
        self.stage("a.txt", "clean\n", repo=repo)
        env = {**self.env, "HOME": str(home)}
        script = repo / ".githooks" / "public_boundary.py"

        # when
        result = self.hook('git -C "$HOME/repo" commit -m ok', cwd=self.root, env=env, script=script)

        # then
        self.assertEqual(0, result.returncode, result.stderr)

    def test_변수로_준_작업_폴더의_저장소_명령도_검사한다(self) -> None:
        """git -C 인자가 변수여도 풀어서 이 저장소로 판단하고 메시지의 비밀 값을 막아야 한다."""
        # given
        self.stage("a.txt", "clean\n")
        command = f'D={self.repo}; git -C "$D" commit -m "fix: {SECRET}"'

        # when
        result = self.hook(command, cwd=self.root)

        # then
        self.assertEqual(2, result.returncode)
        self.assertIn("github-token", result.stderr)


class PushScanBudgetTests(SandboxCase):
    def published_history_with_new_batch(self) -> None:
        for index in range(4):
            self.stage("history.txt", f"published {index}\n" * (400 + index * 100))
            published = self.commit(f"published {index}")
        self.git(self.repo, "branch", "-M", "main")
        self.git(self.repo, "update-ref", "refs/remotes/origin/main", published)
        self.stage("b.txt", "alpha\n" * 500)
        self.commit("first of the batch")
        self.stage("c.txt", "beta\n" * 400)
        self.commit("second of the batch")

    def published_history_with_unpublished_branch(self) -> str:
        self.stage("published.txt", f"key {SECRET}\n")
        published = self.commit("published")
        self.git(self.repo, "branch", "-M", "main")
        self.git(self.repo, "update-ref", "refs/remotes/origin/main", published)
        self.git(self.repo, "switch", "-c", "demo-unpublished")
        self.stage("unpublished.txt", f"key {SECRET}\n")
        self.commit("unpublished")
        self.git(self.repo, "switch", "main")
        return published

    def push_past_budget(self, ref: str, stall: str) -> hook_runtime.CheckResult:
        command = f"git push origin {ref}"
        payload = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(self.repo)}
        start, budget = 1000.0, 15.0

        def expire(*args, **kwargs):
            clock.time.return_value = start + budget + 1
            signal.raise_signal(signal.SIGALRM)

        main = lambda: boundary_agent.run(sys.stdin.read(), str(self.repo))
        saved_handler = signal.getsignal(signal.SIGALRM)
        self.addCleanup(signal.signal, signal.SIGALRM, saved_handler)
        with patch.object(hook_runtime, "time") as clock, patch.object(signal, "setitimer"), patch.object(
            boundary_git, stall, expire
        ):
            clock.time.return_value = start
            return hook_runtime.run_budgeted(
                "public_boundary_hook.py", main, json.dumps(payload).encode(), "PreToolUse", budget, start
            )

    def test_없는_태그로_검사_범위가_넓어져_시간을_넘기면_태그를_먼저_만들라고_안내한다(self) -> None:
        """아직 없는 태그를 푸시할 때 전체 로컬 브랜치 검사에 시간이 초과되면 태그 이름과 다시 시도하는 방법을 알려 줍니다."""
        # given
        self.published_history_with_unpublished_branch()

        # when
        result = self.push_past_budget("refs/tags/v9.9.9", "read_blobs")

        # then
        self.assertEqual(2, result.code)
        self.assertIn("'refs/tags/v9.9.9' does not resolve to a commit yet", result.stderr)
        self.assertIn("the scan covers HEAD and every local branch (1 commit,", result.stderr)
        self.assertIn("Create the ref in its own command, then retry the push.", result.stderr)
        self.assertNotIn("batches", result.stderr)

    def test_공개된_커밋에_태그를_만들고_다시_푸시하면_통과한다(self) -> None:
        """이미 공개된 커밋을 가리키는 태그를 먼저 만들면 다른 로컬 브랜치의 커밋을 검사하지 않습니다."""
        # given
        published = self.published_history_with_unpublished_branch()
        self.git(self.repo, "tag", "v9.9.9", published)

        # when
        result = self.hook("git push origin refs/tags/v9.9.9")

        # then
        self.assertEqual(0, result.returncode, result.stderr)

    def test_시간_초과_안내는_푸시_ref_이름에_든_비밀_값을_숨긴다(self) -> None:
        """시간이 부족해 검사 결과를 버려도 거부 사유에 ref 이름의 비밀 값이 드러나지 않습니다."""
        # given
        self.published_history_with_unpublished_branch()

        # when
        result = self.push_past_budget(f"refs/tags/{SECRET}", "read_blobs")

        # then
        self.assertEqual(2, result.code)
        self.assertIn("'<redacted>' does not resolve to a commit yet", result.stderr)
        self.assertNotIn(SECRET, result.stderr)

    def test_푸시_검사가_예산을_넘기면_보낼_범위의_커밋_수와_변경_크기를_담은_너무_크다는_이유로_막는다(self) -> None:
        """이미 올라간 긴 기록은 세지 않고 새 커밋 두 개와 그 blob 크기만 알려야 하며 바쁨은 말하지 않는다."""
        # given
        self.published_history_with_new_batch()

        # when
        result = self.push_past_budget("main", "read_blobs")

        # then
        self.assertEqual(2, result.code)
        self.assertIn("2 commits", result.stderr)
        self.assertIn("about 5 KB of file contents", result.stderr)
        self.assertIn("smaller first-parent batches", result.stderr)
        self.assertNotIn("busy", result.stderr)

    def test_수정한_파일은_변경분이_아니라_파일_내용_전체_크기로_알리고_변경_크기라_부르지_않는다(self) -> None:
        """한 줄만 고친 큰 파일의 diff는 작지만 검사할 blob은 파일 전체이므로 메시지가 그 크기를 파일 내용으로 말해야 한다."""
        # given
        lines = [f"row {index:04d}\n" for index in range(2000)]
        self.stage("big.txt", "".join(lines))
        published = self.commit("published")
        self.git(self.repo, "update-ref", "refs/remotes/origin/main", published)
        self.stage("big.txt", "".join(["changed 0000\n", *lines[1:]]))
        self.commit("edit one line")

        # when
        result = self.push_past_budget("HEAD", "read_blobs")

        # then
        self.assertEqual(2, result.code)
        self.assertIn("1 commit ", result.stderr)
        self.assertIn("about 18 KB of file contents to scan", result.stderr)
        self.assertNotIn("of changes", result.stderr)

    def test_푸시_검사_앞의_git_단계가_예산을_넘기면_바쁨_이유로_막는다(self) -> None:
        """범위를 세기 전에 시간이 다 되면 커밋 수와 크기를 알 수 없으므로 기존 바쁨 이유를 내야 한다."""
        # given
        self.published_history_with_new_batch()

        # when
        result = self.push_past_budget("main", "range_scope")

        # then
        self.assertEqual(2, result.code)
        self.assertIn("machine is busy", result.stderr)
        self.assertNotIn("too large", result.stderr)
