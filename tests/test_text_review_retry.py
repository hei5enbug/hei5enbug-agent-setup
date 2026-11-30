from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import subprocess
import sys
import tempfile
import textwrap
import threading
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = REPO_ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))
SPEC = importlib.util.spec_from_file_location("text_review_retry_under_test", SCRIPTS / "text_review.py")
text_review = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(text_review)
import text_review_retry as retry  # noqa: E402

CLEAN_DRAFT = "## Summary\n\nThe parser now rejects empty input.\n\n- Added a guard for empty input.\n"
TWO_SECTIONS = "## Summary\n\nThe parser now rejects empty input.\n\n## Checks\n\n- Ran the parser tests.\n"
LIMIT_TEXT = "role_runner: Parallel limit reached: 7 agent runs are running on this machine and the parallel limit is 3."
TIMEOUT_TEXT = "role_runner: codex exceeded the 1 second timeout"
FINDING = {"type": "removable", "quote": "x", "reason": "y"}

STUB_RUNNER = textwrap.dedent(
    """
    import json, os, sys
    argv = sys.argv[1:]
    out = os.environ["STUB_OUT"]
    pairs = [(argv[i + 1], argv[argv.index("--result", i) + 1]) for i, flag in enumerate(argv) if flag == "--assignment"]
    with open(os.path.join(out, "calls.jsonl"), "a") as handle:
        handle.write(json.dumps({"argv": argv, "assignments": [open(a).read() for a, _ in pairs]}) + "\\n")
    script = json.load(open(os.path.join(out, "script.json")))
    call = sum(1 for _ in open(os.path.join(out, "calls.jsonl"))) - 1
    steps = script[min(call, len(script) - 1)]
    code = 0
    for (_, result), step in zip(pairs, steps):
        if step == "limit":
            sys.stderr.write(%(limit)r + "\\n")
            code = max(code, 5)
        elif step == "timeout":
            sys.stderr.write(%(timeout)r + "\\n")
            code = max(code, 3)
        elif step == "usage":
            sys.stderr.write("role_runner: codex exited with 1: You have reached your usage limit\\n")
            code = max(code, 3)
        else:
            open(result, "w").write("```json\\n" + json.dumps(step) + "\\n```\\n")
        failed = step in ("limit", "timeout", "usage")
        print(json.dumps({"verified": not failed, "exit": {"limit": 5, "timeout": 3, "usage": 3}[step] if failed else 0}))
    sys.exit(code)
    """
) % {"limit": LIMIT_TEXT, "timeout": TIMEOUT_TEXT}


class FakeClock:
    def __init__(self):
        self.now = 0.0
        self.sleeps = 0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps += 1
        self.now += seconds


class StubRunnerCase(unittest.TestCase):
    """The real text_review.py flow with a stub runner that prints the runner's status lines and a fake clock."""

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.runner = self.root / "stub_runner.py"
        self.runner.write_text(STUB_RUNNER, encoding="utf-8")
        self.draft = self.root / "demo-a.md"
        self.draft.write_text(CLEAN_DRAFT, encoding="utf-8")
        self.clock = FakeClock()
        patch = mock.patch.object(retry, "time", self.clock)
        patch.start()
        self.addCleanup(patch.stop)

    def review(self, script, *extra, draft=None):
        if draft is not None:
            self.draft.write_text(draft, encoding="utf-8")
        (self.root / "script.json").write_text(json.dumps(script), encoding="utf-8")
        argv = ["review", "--kind", "pr-description", "--draft", str(self.draft), "--runner", str(self.runner), *extra]
        out = io.StringIO()
        with mock.patch.dict("os.environ", {"STUB_OUT": str(self.root)}), contextlib.redirect_stdout(out):
            code = text_review.main(argv)
        return code, json.loads(out.getvalue())

    def calls(self):
        path = self.root / "calls.jsonl"
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


class SlotWaitTest(StubRunnerCase):
    def test_한도_거부가_기다림이_끝날_때까지_이어지면_종료_코드_3과_limit_원인을_내고_300초_안에서만_다시_시도한다(self):
        # given
        script = [["limit"]]
        # when
        code, payload = self.review(script)
        # then
        self.assertEqual(3, code)
        self.assertEqual("limit", payload["cause"])
        self.assertIn("Parallel limit reached", payload["error"])
        self.assertLessEqual(self.clock.now, retry.LIMIT_WAIT_SECONDS)
        self.assertGreater(len(self.calls()), 10)

    def test_기다리는_동안_슬롯이_나면_그_뒤의_실행이_제한_시간_재시도_없이_결과를_낸다(self):
        # given
        script = [["limit"], ["limit"], [{"findings": []}]]
        # when
        code, payload = self.review(script)
        # then
        self.assertEqual(0, code)
        self.assertEqual([], payload["findings"])
        self.assertEqual(3, len(self.calls()))
        self.assertNotIn("cause", payload)


class TimeoutRetryTest(StubRunnerCase):
    def test_절이_하나인_초안이_시간_초과하면_통째로_한_번만_다시_돌리고_또_시간_초과하면_timeout_원인을_낸다(self):
        # given
        script = [["timeout"], ["timeout"], ["timeout"]]
        # when
        code, payload = self.review(script, "--timeout", "1")
        # then
        self.assertEqual(3, code)
        self.assertEqual("timeout", payload["cause"])
        self.assertIn("exceeded the 1 second timeout", payload["error"])
        calls = self.calls()
        self.assertEqual(2, len(calls))
        self.assertEqual(1, len(calls[1]["assignments"]))
        for call in calls:
            argv = call["argv"]
            self.assertEqual("1", argv[argv.index("--timeout") + 1])

    def test_시간_초과_뒤_다시_돌린_검토가_끝나면_그_결과를_원래_검토의_결과로_낸다(self):
        # given
        script = [["timeout"], [{"findings": [FINDING]}]]
        # when
        code, payload = self.review(script)
        # then
        self.assertEqual(1, code)
        self.assertEqual([FINDING], payload["findings"])

    def test_절이_둘_이상인_초안은_시간_초과_뒤_절마다_한_검토로_나누고_각_부분은_전체_초안과_자기_구간을_받는다(self):
        # given
        script = [["timeout"], [{"findings": []}, {"findings": []}]]
        message = self.root / "request.txt"
        message.write_text("Explain the error, the test, and how to roll back. Keep the old flag for a while.", encoding="utf-8")
        # when
        code, payload = self.review(script, "--user-message", str(message), draft=TWO_SECTIONS)
        # then
        retried = self.calls()[1]["assignments"]
        self.assertEqual(0, code)
        self.assertEqual(2, len(retried))
        for part, span in zip(retried, ("lines 1 to 4", "lines 5 to 7")):
            self.assertIn(span, part)
            self.assertIn(TWO_SECTIONS.rstrip("\n"), part)
            self.assertIn("Content elsewhere in the draft counts as present.", part)
            self.assertIn("## User messages\n", part)
            self.assertIn("Keep the old flag for a while.", part)
            self.assertIn("part starting at line 1 checks requirements against the whole draft", part)
        self.assertEqual([], payload["findings"])
        self.assertNotIn("Part of the draft to review", self.calls()[0]["assignments"][0])

    def test_나눈_부분_하나가_실패하면_종료_코드_3과_원인과_끝난_부분의_발견을_함께_낸다(self):
        # given
        draft = (
            "## 변경 내용\n\n"
            "CSV 내보내기에 있어서 필요한 설정은 두 가지입니다.\n"
            "발생되어지는 오류는 로그에 남습니다.\n"
            "필터 없이 조회하는 것이 가능합니다.\n"
            "내보내기 설정에 대한 질문은 운영팀에 보내 주세요.\n"
            "예전 파일은 검사가 끝나면 지웁니다.\n"
            "파일은 매일 만듭니다.\n"
            "이전 설정은 문서에서 확인할 수 있습니다.\n\n"
            "## 검증\n\n"
            "필터가 비어 있어도 오류 없이 내보냈습니다.\n"
        )
        message = self.root / "request.txt"
        message.write_text("필요한 설정 수와 검증 결과, 되돌리는 방법을 적어 주세요. 예전 플래그는 한동안 유지해 주세요.", encoding="utf-8")
        source = self.root / "agent-reply.txt"
        source.write_text("작성자 제안: 운영팀에 알림을 보내는 방법도 추가하겠습니다.", encoding="utf-8")
        findings = [
            {"type": "wording", "quote": "CSV 내보내기에 있어서 필요한 설정은 두 가지입니다.",
             "reason": "‘에 있어서’가 동작과 설정의 관계를 흐립니다.", "rewrite": "CSV를 내보내려면 두 가지를 설정해야 합니다."},
            {"type": "wording", "quote": "발생되어지는 오류", "reason": "피동 표현이 겹칩니다.", "rewrite": "발생하는 오류"},
            {"type": "wording", "quote": "필터 없이 조회하는 것이 가능합니다.",
             "reason": "가능하다는 말을 길게 풀었습니다.", "rewrite": "필터 없이 조회할 수 있습니다."},
            {"type": "missing", "quote": "되돌리는 방법을 적어 주세요.", "reason": "초안에 되돌리는 방법이 빠졌습니다."},
            {"type": "open-question", "quote": "예전 플래그는 한동안 유지해 주세요.",
             "reason": "다음 배포까지인지, 전환이 끝날 때까지인지 정해 주세요."},
            {"type": "open-question", "quote": "예전 파일은 검사가 끝나면 지웁니다.",
             "reason": "내보낸 파일을 검증한 뒤인지, 배포 전 검사가 끝난 뒤인지 불분명합니다."},
        ]
        script = [["timeout"], [{"findings": findings}, "timeout"]]
        # when
        code, payload = self.review(script, "--user-message", str(message), "--source", str(source), draft=draft)
        # then
        self.assertEqual(3, code)
        self.assertEqual("timeout", payload["cause"])
        self.assertEqual(findings, payload["findings"])
        self.assertEqual([{"error": payload["errors"][0]["error"], "cause": "timeout"}], payload["errors"])
        self.assertEqual(2, len(self.calls()))
        assignment = self.calls()[0]["assignments"][0]
        reference = REPO_ROOT / "skills/docs-rewrite/references/translationese.md"
        self.assertTrue(reference.is_file())
        self.assertIn(f"read `{reference}`", assignment)
        self.assertNotIn("Context-aware treatment", assignment)

    def test_같은_인용문의_서로_다른_질문은_모두_남기고_같은_질문은_한_번만_보고한다(self):
        """같은 문장에서 나온 질문도 묻는 내용이 다르면 각각 보고한다."""
        # given
        first = {"type": "open-question", "quote": "Keep the old flag for a while.", "reason": "Which flag is meant?"}
        second = {**first, "reason": "Does this mean until the next release or until the migration ends?"}
        script = [["timeout"], [{"findings": [first, second]}, {"findings": [first]}]]
        # when
        code, payload = self.review(script, draft=TWO_SECTIONS)
        # then
        self.assertEqual(1, code)
        self.assertEqual([first, second], payload["findings"])

    def test_바깥_제한_시간이_끝나도_원인은_timeout이고_한_번_다시_돌린다(self):
        # given
        argv = ["review", "--kind", "pr-description", "--draft", str(self.draft), "--runner", str(self.runner)]
        out = io.StringIO()
        runs = []

        def fake_run(command, **kwargs):
            if command[0] == "git":
                return subprocess.CompletedProcess(command, 0)
            runs.append(command)
            raise subprocess.TimeoutExpired(command, 1)

        # when
        with mock.patch.object(text_review.subprocess, "run", fake_run), contextlib.redirect_stdout(out):
            code = text_review.main(argv)
        # then
        payload = json.loads(out.getvalue())
        self.assertEqual(3, code)
        self.assertEqual("timeout", payload["cause"])
        self.assertEqual(2, len(runs))

    def test_나눈_부분_하나가_한도에_걸리고_다른_부분이_발견을_냈으면_종료_코드_4가_아니라_3과_원인과_발견을_낸다(self):
        # given
        script = [["timeout"], [{"findings": [FINDING]}, "usage"]]
        # when
        code, payload = self.review(script, draft=TWO_SECTIONS)
        # then
        self.assertEqual(3, code)
        self.assertEqual("no_verdict", payload["cause"])
        self.assertEqual([FINDING], payload["findings"])
        self.assertNotIn("reason", payload)

    def test_나눈_부분이_모두_실패하고_모두_한도이면_종료_코드_4이다(self):
        # given
        script = [["timeout"], ["usage", "usage"]]
        # when
        code, payload = self.review(script, draft=TWO_SECTIONS)
        # then
        self.assertEqual(4, code)
        self.assertEqual("usage_limit", payload["reason"])
        self.assertNotIn("findings", payload)

    def test_바깥_제한_시간이_끝나도_끝난_절의_결과는_남기고_끝나지_않은_절만_timeout으로_낸다(self):
        # given
        argv = ["review", "--kind", "pr-description", "--draft", str(self.draft), "--runner", str(self.runner)]
        self.draft.write_text(TWO_SECTIONS, encoding="utf-8")
        out = io.StringIO()
        runs = []

        def fake_run(command, **kwargs):
            if command[0] == "git":
                return subprocess.CompletedProcess(command, 0)
            runs.append(command)
            if len(runs) == 1:
                raise subprocess.TimeoutExpired(command, 1)
            Path(command[command.index("--result") + 1]).write_text("```json\n" + json.dumps({"findings": [FINDING]}) + "\n```\n", encoding="utf-8")
            raise subprocess.TimeoutExpired(command, 1, output=(json.dumps({"verified": True, "exit": 0}) + "\n").encode())

        # when
        with mock.patch.object(text_review.subprocess, "run", fake_run), contextlib.redirect_stdout(out):
            code = text_review.main(argv)
        # then
        payload = json.loads(out.getvalue())
        self.assertEqual(3, code)
        self.assertEqual([FINDING], payload["findings"])
        self.assertEqual(["timeout"], [item["cause"] for item in payload["errors"]])
        self.assertEqual(2, len(runs))


class ErrorAggregateTest(StubRunnerCase):
    """Two reviews at once, each with its own scripted outcome, chosen by the thread that runs it."""

    def review_pair(self, outcomes):
        roles, lock, barrier, local = list(outcomes), threading.Lock(), threading.Barrier(2, timeout=10), threading.local()

        def attempt(args, assignments, model):
            if not hasattr(local, "role"):
                with lock:
                    local.role = roles.pop(0)
                barrier.wait()
            return [local.role() for _ in assignments]

        argv = ["review", "--kind", "pr-description", "--draft", str(self.draft), "--reviews", "2"]
        out = io.StringIO()
        with mock.patch.object(text_review, "run_attempt", attempt), contextlib.redirect_stdout(out):
            code = text_review.main(argv)
        return code, json.loads(out.getvalue())

    @staticmethod
    def failure(text):
        return lambda: text_review.failed_outcome(text)

    def test_두_검토가_서로_다른_원인으로_실패하면_상위_원인은_mixed이고_항목마다_자기_원인을_가진다(self):
        # given
        outcomes = (self.failure(LIMIT_TEXT), self.failure(TIMEOUT_TEXT))
        # when
        code, payload = self.review_pair(outcomes)
        # then
        self.assertEqual(3, code)
        self.assertEqual("mixed", payload["cause"])
        self.assertEqual({"limit", "timeout"}, {item["cause"] for item in payload["errors"]})

    def test_두_검토가_같은_원인으로_실패하면_상위_원인이_그_원인이다(self):
        # given
        outcomes = (self.failure("the runner wrote no result file"), self.failure("the runner wrote no result file"))
        # when
        code, payload = self.review_pair(outcomes)
        # then
        self.assertEqual(3, code)
        self.assertEqual("no_verdict", payload["cause"])

    def test_발견이_있는_검토와_실패한_검토가_섞이면_종료_코드_1을_내고_오류_항목은_원인을_가진다(self):
        # given
        outcomes = (lambda: {"findings": [FINDING], "runner": {"exit": 0, "verified": True}}, self.failure(TIMEOUT_TEXT))
        # when
        code, payload = self.review_pair(outcomes)
        # then
        self.assertEqual(1, code)
        self.assertEqual([FINDING], payload["findings"])
        self.assertEqual("timeout", payload["errors"][0]["cause"])
        self.assertNotIn("cause", payload)

    def test_통째로_끝난_검토가_발견을_냈으면_다른_검토의_부분_실패가_있어도_종료_코드_1이고_부분_실패는_errors에_남는다(self):
        # given
        self.draft.write_text(TWO_SECTIONS, encoding="utf-8")
        steps = iter([text_review.failed_outcome(TIMEOUT_TEXT), {"findings": [], "runner": {"exit": 0, "verified": True}},
                      text_review.failed_outcome(TIMEOUT_TEXT)])
        outcomes = (lambda: {"findings": [FINDING], "runner": {"exit": 0, "verified": True}}, lambda: next(steps))
        # when
        code, payload = self.review_pair(outcomes)
        # then
        self.assertEqual(1, code)
        self.assertEqual([FINDING], payload["findings"])
        self.assertEqual(["timeout"], [item["cause"] for item in payload["errors"]])


class OutputUnchangedTest(StubRunnerCase):
    def test_검토가_유효한_결과를_내면_종료_코드_0과_이전과_같은_출력을_낸다(self):
        # given
        script = [[{"findings": [], "over_budget_facts": []}]]
        # when
        code, payload = self.review(script)
        # then
        runner = {"exit": 0, "verified": True}
        self.assertEqual(0, code)
        self.assertEqual({"stage": "review", "kind": "pr-description", "model": "gpt-6.1-sol", "findings": [],
                          "over_budget_facts": [], "runner": runner, "runners": [runner]}, payload)

    def test_검토자_명령은_낮은_effort를_넘기지_않는다(self):
        # given
        script = [[{"findings": []}]]
        # when
        self.review(script)
        # then
        argv = self.calls()[0]["argv"]
        self.assertNotIn("--effort", argv)


class SectionsTest(unittest.TestCase):
    def split(self, text):
        return retry.sections(text_review.prose_lines(text), len(text.splitlines()))

    def test_가장_얕은_제목_수준의_절로_나누고_첫_제목_앞의_글은_첫_절에_넣는다(self):
        # given
        text = "intro\n## A\na\n### A1\nb\n## B\nc\n"
        # when
        spans = self.split(text)
        # then
        self.assertEqual([(1, 5), (6, 7)], spans)

    def test_코드_블록_안의_제목과_절이_하나뿐인_초안은_절로_세지_않는다(self):
        # given
        fenced = "## A\n```\n## not a heading\n```\ntext\n"
        single = "## A\nbody\n### deeper\nmore\n"
        # when
        # then
        self.assertEqual([], self.split(fenced))
        self.assertEqual([], self.split(single))
        self.assertEqual([], self.split("no headings\n"))


if __name__ == "__main__":
    unittest.main()
