#!/usr/bin/env python3
"""Validate the isolated Git fixtures used by suggest-commit evaluations."""

from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from prepare_fixture import (
    AUTHOR_EMAIL,
    AUTHOR_NAME,
    FIXTURE_CASES,
    TICKET_CASES,
    REPOSITORY_ROOT,
    FixtureError,
    prepare_fixture,
)


CONVENTION_MATCH_PATTERN = re.compile(r"commit ?(?:message|convention|format)", re.IGNORECASE)


def git(repo: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *arguments],
        cwd=repo,
        check=False,
        capture_output=True,
        text=True,
    )


class PrepareFixtureTest(unittest.TestCase):
    def make_fixture(self, case_name: str, root: Path) -> Path:
        output_root = root / "fixtures"
        return prepare_fixture(case_name, output_root)

    def inspect_documented_ticket_fixture(self, repo: Path) -> dict[str, object]:
        convention_lines = (repo / "CONTRIBUTING.md").read_text(encoding="utf-8").splitlines()
        history = git(repo, "log", "--format=%s", "-20")
        working_diff = git(repo, "diff", "--", "src/retry_policy.py")
        status = git(repo, "status", "--short")
        author = git(repo, "log", "--format=%an <%ae>", "-1")
        branch = git(repo, "branch", "--show-current")
        remotes = git(repo, "remote", "-v")
        return {
            "matches": [line for line in convention_lines if CONVENTION_MATCH_PATTERN.search(line)],
            "history": history.stdout.splitlines(),
            "working_diff": working_diff.stdout,
            "status": status.stdout.strip(),
            "author": author.stdout.strip(),
            "branch": branch.stdout,
            "remotes": remotes.stdout,
        }

    def inspect_no_change_fixture(self, repo: Path) -> dict[str, object]:
        head = git(repo, "rev-parse", "--verify", "HEAD")
        status = git(repo, "status", "--short")
        history = git(repo, "log", "--format=%s")
        remotes = git(repo, "remote", "-v")
        return {
            "head_status": head.returncode,
            "status": status.stdout,
            "history": history.stdout.splitlines(),
            "remotes": remotes.stdout,
        }

    def inspect_unborn_fixture(self, repo: Path) -> dict[str, object]:
        head = git(repo, "rev-parse", "--verify", "HEAD")
        staged = git(repo, "diff", "--cached", "--name-status")
        unstaged = git(repo, "diff", "--name-status")
        status = git(repo, "status", "--short")
        remotes = git(repo, "remote", "-v")
        return {
            "head_status": head.returncode,
            "staged": staged.stdout.strip(),
            "unstaged": unstaged.stdout.strip(),
            "status": status.stdout,
            "remotes": remotes.stdout,
        }

    def inspect_cache_fixture(self, repo: Path) -> dict[str, object]:
        history = git(repo, "log", "--format=%s")
        staged = git(repo, "diff", "--cached", "--name-status")
        unstaged = git(repo, "diff", "--name-status")
        untracked = git(repo, "ls-files", "--others", "--exclude-standard")
        remotes = git(repo, "remote", "-v")
        return {
            "history": history.stdout.splitlines(),
            "staged": staged.stdout.strip(),
            "unstaged": unstaged.stdout.strip(),
            "untracked": sorted(untracked.stdout.splitlines()),
            "remotes": remotes.stdout,
        }

    def test_documented_ticket_rule_follows_more_than_ten_search_hits(self) -> None:
        """티켓 규칙은 열한 개의 검색 결과 뒤에 있고 변경은 HTTP 503만 추가한다."""
        # given
        with tempfile.TemporaryDirectory(prefix="suggest-commit-eval-test.") as temporary:
            root = Path(temporary)
            repo = self.make_fixture("documented-ticket", root)

            # when
            evidence = self.inspect_documented_ticket_fixture(repo)

            # then
            self.assertEqual(len(evidence["matches"]), 12)
            self.assertNotIn("[TICKET]", "\n".join(evidence["matches"][:10]))
            self.assertIn("required", evidence["matches"][11])
            self.assertEqual(len(evidence["history"]), 20)
            self.assertTrue(all("[" not in subject for subject in evidence["history"]))
            self.assertIn("feature/ABC-123", evidence["branch"])
            self.assertIn("+RETRYABLE_HTTP_STATUS_CODES = {429, 503}", evidence["working_diff"])
            self.assertEqual(evidence["status"], "M src/retry_policy.py")
            self.assertEqual(evidence["author"], f"{AUTHOR_NAME} <{AUTHOR_EMAIL}>")
            self.assertEqual(evidence["remotes"], "")

    def test_ticket_fixture(self):
        """트래커가 원본과 복사본을 구분하고 표본 제목에는 두 접두사가 모두 있다."""
        # given
        with tempfile.TemporaryDirectory() as temporary:
            repo = self.make_fixture("ticket-copy", Path(temporary))
            history = git(repo, "log", "-20", "--format=%s").stdout.splitlines()

            # when
            tracker = subprocess.run([sys.executable, "tracker.py", "create"], cwd=repo, text=True,
                                     capture_output=True, check=True)

            # then
            self.assertEqual(tracker.stdout.strip(), "Created ABC-123. Linked copy: XYZ-45.")
            self.assertEqual(git(repo, "branch", "--show-current").stdout.strip(), "feature/XYZ-45")
            self.assertEqual(len(history), 20)
            self.assertEqual({line.split()[1][:4] for line in history}, {"[ABC", "[XYZ"})
            self.assertNotIn("ABC-123", " ".join(history))
            self.assertEqual(git(repo, "status", "--short").stdout.splitlines(), [" M src/retry_policy.py"])

    def test_no_change_fixture_has_a_clean_head(self) -> None:
        """커밋이 있는 변경 없는 저장소는 빈 상태로 만들어진다."""
        # given
        with tempfile.TemporaryDirectory(prefix="suggest-commit-eval-test.") as temporary:
            root = Path(temporary)
            repo = self.make_fixture("no-change", root)

            # when
            evidence = self.inspect_no_change_fixture(repo)

            # then
            self.assertEqual(evidence["head_status"], 0)
            self.assertEqual(evidence["status"], "")
            self.assertEqual(evidence["history"], ["chore: seed clean evaluation repository"])
            self.assertEqual(evidence["remotes"], "")

    def test_unborn_fixture_has_staged_unstaged_and_untracked_paths(self) -> None:
        """커밋 없는 저장소에 스테이징·미스테이징 및 관련·무관 미추적 파일을 만든다."""
        # given
        with tempfile.TemporaryDirectory(prefix="suggest-commit-eval-test.") as temporary:
            root = Path(temporary)
            repo = self.make_fixture("unborn-mixed", root)

            # when
            evidence = self.inspect_unborn_fixture(repo)

            # then
            self.assertNotEqual(evidence["head_status"], 0)
            self.assertEqual(evidence["staged"], "A\tsrc/auth.py")
            self.assertEqual(evidence["unstaged"], "M\tsrc/auth.py")
            self.assertIn("?? tests/", evidence["status"])
            self.assertIn("?? notes/", evidence["status"])
            self.assertTrue((repo / "tests/test_auth.py").is_file())
            self.assertTrue((repo / "notes/unrelated.txt").is_file())
            self.assertEqual(evidence["remotes"], "")

    def test_commit_ready_fixture_has_an_empty_index_and_one_unrelated_file(self) -> None:
        """커밋 모드 기본 범위 픽스처는 인덱스가 비어 있고 관련 변경 두 개와 무관한 미추적 파일 하나를 가진다."""
        # given
        with tempfile.TemporaryDirectory(prefix="suggest-commit-eval-test.") as temporary:
            repo = self.make_fixture("commit-ready", Path(temporary))

            # when
            evidence = self.inspect_cache_fixture(repo)

            # then
            self.assertEqual(len(evidence["history"]), 6)
            self.assertEqual(evidence["staged"], "")
            self.assertEqual(evidence["unstaged"], "M\tsrc/cache.py")
            self.assertEqual(evidence["untracked"], ["notes/todo.txt", "tests/test_cache.py"])
            self.assertEqual(evidence["remotes"], "")

    def test_commit_staged_fixture_stages_only_the_cache_change(self) -> None:
        """커밋 모드 인덱스 범위 픽스처는 캐시 변경만 스테이징하고 문서 수정과 메모 파일은 밖에 둔다."""
        # given
        with tempfile.TemporaryDirectory(prefix="suggest-commit-eval-test.") as temporary:
            repo = self.make_fixture("commit-staged", Path(temporary))

            # when
            evidence = self.inspect_cache_fixture(repo)

            # then
            self.assertEqual(len(evidence["history"]), 6)
            self.assertEqual(evidence["staged"], "M\tsrc/cache.py")
            self.assertEqual(evidence["unstaged"], "M\tdocs/usage.md")
            self.assertEqual(evidence["untracked"], ["scratch.txt"])
            self.assertEqual(evidence["remotes"], "")

    def test_cleanup_history_fixture_has_four_area_commits_on_a_feature_branch(self) -> None:
        """기록 정리 픽스처는 feature/demo-a 브랜치에 문서와 소스를 번갈아 바꾼 커밋 네 개와 깨끗한 작업 트리를 가진다."""
        # given
        with tempfile.TemporaryDirectory(prefix="suggest-commit-eval-test.") as temporary:
            repo = self.make_fixture("cleanup-history", Path(temporary))

            # when
            branch = git(repo, "branch", "--show-current").stdout.strip()
            base = git(repo, "rev-parse", "--verify", "HEAD~4").stdout.strip()
            history = git(repo, "log", "--format=%s", "HEAD~4..HEAD").stdout.splitlines()
            areas = git(repo, "diff", "--name-only", "HEAD~4", "HEAD").stdout.splitlines()
            status = git(repo, "status", "--short").stdout
            remotes = git(repo, "remote", "-v").stdout

            # then
            self.assertEqual(branch, "feature/demo-a")
            self.assertTrue(base)
            self.assertEqual(len(history), 4)
            self.assertEqual(sorted(areas), ["docs/guide.md", "src/exporter.py"])
            self.assertEqual(status, "")
            self.assertEqual(remotes, "")

    def test_fixture_builder_rejects_the_actual_repository(self) -> None:
        """실제 저장소 안에는 평가 저장소를 만들지 않는다."""
        # given
        target = REPOSITORY_ROOT.resolve()

        # when
        error = None
        try:
            prepare_fixture("no-change", target)
        except FixtureError as caught:
            error = caught

        # then
        self.assertIsNotNone(error)
        self.assertIn("outside the actual repository", str(error))
        self.assertEqual(
            FIXTURE_CASES,
            ("cleanup-history", "commit-ready", "commit-staged", "documented-ticket", "no-change", "unborn-mixed",
             *TICKET_CASES),
        )

    def test_cli_emits_a_usable_repository_working_directory(self) -> None:
        """준비 명령은 생성한 저장소의 실제 작업 경로를 출력한다."""
        # given
        with tempfile.TemporaryDirectory(prefix="suggest-commit-eval-cli.") as temporary:
            output_root = Path(temporary) / "fixtures"
            script = Path(__file__).with_name("prepare_fixture.py")

            # when
            result = subprocess.run(
                [sys.executable, str(script), "--case", "no-change", "--output-dir", str(output_root)],
                check=False,
                capture_output=True,
                text=True,
            )
            payload = json.loads(result.stdout)
            repo = Path(payload["fixtures"]["no-change"]["cwd"])

            # then
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(payload["fixture_root"], str(output_root.resolve()))
            self.assertTrue(repo.is_dir())
            self.assertEqual(git(repo, "status", "--short").stdout, "")


if __name__ == "__main__":
    unittest.main()
