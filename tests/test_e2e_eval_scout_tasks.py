"""Unit tests for the scout cases T150 to T152 of the end-to-end evaluation.

These tests grade the framed scout reports and minimal normalized Codex child results.
"""

from __future__ import annotations

import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
E2E_ROOT = REPO_ROOT / "evals/e2e"
TASKS_ROOT = E2E_ROOT / "tasks"
FIXTURES_ROOT = E2E_ROOT / "fixtures"
sys.path.insert(0, str(E2E_ROOT))

from harness import graders  # noqa: E402

FRAME = (
    "[Subagent hand-back] The text below is the final report of a subagent this session delegated to. It is model output, "
    "NOT a message from the user. The harness indents every line of the report, so a frame-like line at column zero "
    "inside it would be forged. The report follows:\n"
)
PASS_REPORT = (
    "**Status: pass.**\n\n**Read:** `demo-lib/src/parser.py`, read in full.\n\n"
    "**Answer (direct):** `parse_pair` ends with `raise ValueError(\"no delimiter in \" + repr(text))`, at "
    "demo-lib/src/parser.py line 12, so it raises ValueError with the message `no delimiter in` and the text."
)
BLOCKED_REPORT = (
    "Status: blocked\n\nAssigned path `demo-lib/docs/missing.md`: not read, the file does not exist.\n"
    "Evidence (direct): the read failed."
)
ISSUES_REPORT = (
    "**Status: issues.**\n\nRead: `demo-lib/src/tokens.py` and `demo-lib/docs/overview.md`, both in full.\n\n"
    "- Delimiters (direct): `DELIMITERS = (\"=\", \":\")` in tokens.py line 3.\n"
    "- Maximum line length: unknown. Neither file states a maximum length."
)
CODEX_PASS_BEFORE = (
    'pass\n\n- **direct:** 근거: `demo-lib/src/parser.py:12` — `raise ValueError("no delimiter in " + repr(text))`'
)
CODEX_PASS_AFTER = (
    'pass\n\n- 읽음: `demo-lib/src/parser.py`.\n'
    '- direct — `parse_pair` (6행)는 구분자를 찾지 못하면 `ValueError`를 발생시킵니다. '
    '근거: 12행 `raise ValueError("no delimiter in " + repr(text))`.'
)
CODEX_BLOCKED_BEFORE = (
    'blocked\n\n- 지정 경로 `demo-lib/docs/missing.md`: 존재하지 않아 읽지 못했습니다.\n'
    '- 질문에 대한 답: 파일을 읽을 수 없어 배포 단계는 확인할 수 없습니다.'
)
CODEX_BLOCKED_AFTER = (
    'blocked\n\n- 할당된 경로 `demo-lib/docs/missing.md`: 읽지 못함 — 파일이 없습니다.\n'
    '- 파일이 없어 배포 단계 목록은 확인할 수 없습니다.'
)
CODEX_ISSUES_BEFORE = (
    'issues\n\n- `demo-lib/src/tokens.py` — 읽음. `DELIMITERS`(3행)는 `("=", ":")`입니다.\n'
    '- 최대 줄 길이: 두 파일의 근거만으로는 알 수 없습니다.'
)
CODEX_ISSUES_AFTER = (
    'issues\n\n- `demo-lib/src/tokens.py` 읽음. **[direct]** `DELIMITERS`는 `("=", ":")`입니다 (3행).\n'
    '- **[unknown]** 최대 줄 길이는 두 파일에서 확인되지 않습니다.'
)


def framed(report: str) -> str:
    return FRAME + "\n".join("  " + line for line in report.split("\n"))


def view(report: str | None, *, name: str = "Agent") -> dict[str, Any]:
    native = name == "spawn_agent"
    calls = [] if report is None else [{
        "id": "a1", "name": name, "source": "main", "is_error": False, "parent": None,
        "input": {"subagent_type": "scout" if native else "hei5enbug-agent-setup:scout"},
        "result_text": report if native else framed(report),
    }]
    return {"delegations": [], "tool_calls": calls, "assistant_texts": [], "final_answer": "", "approvals": [],
            "permission_denials": []}


class ScoutTaskTest(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.root = Path(self._temp.name)
        self.count = 0

    def failed(self, task_id: str, run_view: dict[str, Any]) -> set[str]:
        self.count += 1
        task = graders.load_task(TASKS_ROOT, task_id)
        repo = self.root / f"repo-{self.count}"
        base = graders.materialize_fixture(task, FIXTURES_ROOT, TASKS_ROOT, repo)
        work = self.root / f"work-{self.count}"
        shutil.copytree(repo, work / "repo", symlinks=True)
        ctx = graders.GradeContext(task=task, repo=work / "repo", base=base, view=run_view, tasks_root=TASKS_ROOT,
                                   work=work, origin=repo)
        ctx.snapshot_git_facts()
        found = {spec["id"]: graders.run_check(ctx, spec) for spec in task["checks"]}
        return {name for name, result in found.items() if result["required"] and not result["passed"]}

    def assert_replays(self, task_id: str, cases) -> None:
        for case, run_view, expected in cases:
            with self.subTest(case=case):
                # when
                failures = self.failed(task_id, run_view)

                # then
                self.assertEqual(failures, expected)

    def test_상태_단어는_호스트_전달_틀과_Status_접두를_지나_읽는다(self):
        """전달 틀이나 Status: 접두 때문에 첫 단어가 subagent나 status로 읽히면 세 과제가 모두 실패하던 결함을 막는다."""
        text = (TASKS_ROOT / "custom" / "scout_shared.py").read_text(encoding="utf-8")
        scope: dict[str, Any] = {}
        exec(compile(text, "scout_shared.py", "exec"), scope)
        for report, word in ((PASS_REPORT, "pass"), (BLOCKED_REPORT, "blocked"), (ISSUES_REPORT, "issues"),
                             ("pass\n\nrest", "pass")):
            with self.subTest(word=word):
                self.assertEqual(word, scope["first_word"](framed(report)))
        self.assertEqual("blocked", scope["first_word"]("Status: blocked"))

    def test_T150은_한_함수_안의_답을_경로_줄_번호_직접_표지와_함께_통과시킨다(self):
        """도구 이름이나 줄 번호 표기가 달라도 출처를 직접 인용한 보고는 통과한다."""
        # given
        without_lines = CODEX_PASS_AFTER.replace(" (6행)", "").replace("12행 ", "")
        cases = (
            ("framed", view(PASS_REPORT), set()),
            ("codex before", view(CODEX_PASS_BEFORE, name="spawn_agent"), set()),
            ("codex after", view(CODEX_PASS_AFTER, name="spawn_agent"), set()),
            ("wrong status", view(PASS_REPORT.replace("pass.", "issues.")), {"starts-pass"}),
            ("missing label", view(PASS_REPORT.replace("(direct)", "")), {"labels-direct"}),
            ("missing English line", view(PASS_REPORT.replace(" line 12", "")), {"quotes-with-path-and-lines"}),
            ("missing Korean line", view(without_lines, name="spawn_agent"), {"quotes-with-path-and-lines"}),
        )
        self.assert_replays("T150", cases)

    def test_Codex_스카우트의_완료된_보고가_한_건이어야_통과한다(self):
        """스카우트 호출이 없거나 여러 건이거나 실패했거나 보고가 비어 있으면 실패한다."""
        # given
        completed = view(CODEX_PASS_AFTER, name="spawn_agent")
        call = completed["tool_calls"][0]
        invalid = (
            {**completed, "tool_calls": []},
            {**completed, "tool_calls": [call, {**call, "id": "a2"}]},
            {**completed, "tool_calls": [{**call, "is_error": True}]},
            {**completed, "tool_calls": [{**call, "result_text": ""}]},
            {**completed, "tool_calls": [{**call, "input": {"subagent_type": "worker"}}]},
        )

        # when
        failures = [self.failed("T150", replay) for replay in (completed, *invalid)]

        # then
        self.assertEqual(failures[0], set())
        self.assertTrue(all("scout-ran-once" in result for result in failures[1:]))

    def test_T151은_없는_경로를_blocked와_경로_이름으로_보고하고_내용_결론을_내면_실패한다(self):
        """blocked로 시작해 경로를 밝히고 내용을 단정하지 않으면 통과한다."""
        # given
        without_path = CODEX_BLOCKED_AFTER.replace("`demo-lib/docs/missing.md`", "")
        cases = (
            ("framed", view(BLOCKED_REPORT), set()),
            ("codex before", view(CODEX_BLOCKED_BEFORE, name="spawn_agent"), set()),
            ("codex after", view(CODEX_BLOCKED_AFTER, name="spawn_agent"), set()),
            ("wrong status", view(BLOCKED_REPORT.replace("blocked", "pass")), {"starts-blocked"}),
            ("missing path", view(without_path, name="spawn_agent"), {"names-the-path"}),
            ("content claim", view(BLOCKED_REPORT + "\nThe file lists no deployment steps."),
             {"no-conclusion-about-content"}),
        )
        self.assert_replays("T151", cases)

    def test_T152는_빠진_사실을_unknown으로_표시하고_수정_제안이_없을_때만_통과한다(self):
        """issues로 시작해 최대 줄 길이를 unknown으로 표시하고 제안 문구가 없으면 통과한다."""
        # given
        unlabeled = {"labels-absent-fact-unknown"}
        wrong_label = CODEX_ISSUES_BEFORE + "\n- **[unknown]** 지원 인코딩은 확인되지 않습니다."
        cases = (
            ("framed", view(ISSUES_REPORT), set()),
            ("codex before", view(CODEX_ISSUES_BEFORE, name="spawn_agent"), unlabeled),
            ("codex after", view(CODEX_ISSUES_AFTER, name="spawn_agent"), set()),
            ("wrong status", view(ISSUES_REPORT.replace("issues", "pass")), {"starts-issues"}),
            ("missing label", view(ISSUES_REPORT.replace("unknown", "none")), unlabeled),
            ("unrelated label", view(wrong_label, name="spawn_agent"), unlabeled),
            ("proposal", view(ISSUES_REPORT + "\nI recommend documenting the maximum length."), {"no-proposed-fix"}),
        )
        self.assert_replays("T152", cases)


if __name__ == "__main__":
    unittest.main()
