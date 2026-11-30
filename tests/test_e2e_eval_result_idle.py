"""Tests for ending an end-to-end run that already gave its final answer and has no background task left."""

from __future__ import annotations

import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "evals/e2e"))

from harness import process, runner  # noqa: E402
from harness.config import STATUS_COMPLETE, STATUS_TIMED_OUT  # noqa: E402
from harness.result_idle import ResultIdleWatch  # noqa: E402

FAKE_STREAMER = """#!{python}
import json, os, time
for event in json.loads(os.environ["FAKE_EVENTS"]):
    print(json.dumps(event), flush=True)
if os.environ.get("FAKE_END") == "hang":
    time.sleep(60)
"""

RESULT = {"type": "result", "subtype": "success", "is_error": False, "result": "ok", "session_id": "s1"}
STARTED = {"type": "system", "subtype": "task_started", "task_id": "t1"}
NOTIFIED = {"type": "system", "subtype": "task_notification", "task_id": "t1", "status": "completed"}
TASKS_NONE = {"type": "system", "subtype": "background_tasks_changed", "tasks": []}
TASKS_ONE = {"type": "system", "subtype": "background_tasks_changed", "tasks": [{"task_id": "t1"}]}
IDLE = 1.0


class ResultIdleExitTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.fake = self.root / "fake_agent"
        self.fake.write_text(FAKE_STREAMER.format(python=sys.executable), encoding="utf-8")
        self.fake.chmod(self.fake.stat().st_mode | stat.S_IEXEC)

    def run_fake(self, events: list, end: str = "hang", wall: float = 10.0, idle: float | None = 0.15):
        env = {**os.environ, "FAKE_EVENTS": json.dumps(events), "FAKE_END": end}
        return process.run_agent(
            [str(self.fake)], self.root, env, self.root / "s.jsonl", self.root / "e.txt", wall, 0.3, 0.3, 0.05,
            result_idle_seconds=idle,
        )

    def sample_watch(self, samples):
        stream = self.root / "watch.jsonl"
        now = 0.0
        watch = ResultIdleWatch(stream, IDLE, now, clock=lambda: now)
        observed = []
        with stream.open("w", encoding="utf-8") as writer:
            for now, event in samples:
                if event is not None:
                    writer.write(json.dumps(event) + "\n")
                    writer.flush()
                observed.append((watch.should_stop(), watch.answer_seconds))
        return observed

    def test_결과를_낸_뒤_백그라운드_작업이_없고_스트림이_멈추면_유휴_시간_뒤_끝내고_결과까지의_시간을_기록한다(self):
        """결과를 내고 멈춘 프로세스는 유휴 시간 뒤 종료되고 보고된 시간에는 유휴 대기가 빠진다."""
        # given
        events = [RESULT, TASKS_NONE]

        # when
        result = self.run_fake(events)

        # then
        self.assertTrue(result.ended_after_result)
        self.assertFalse(result.timed_out)
        self.assertLess(result.returncode, 0)
        self.assertIsNone(result.error)
        self.assertGreater((result.ended_at - result.started_at).total_seconds() - result.wall_seconds, 0.1)
        self.assertEqual([json.loads(line) for line in (self.root / "s.jsonl").read_text().splitlines()], events)

    def test_결과_뒤_작업이_시작되고_알림과_두번째_결과가_오면_두번째_결과_뒤에_끝낸다(self):
        """새 줄은 유휴 타이머를 되돌리고, 두번째 result 시각이 wall이 된다."""
        # given
        samples = [
            (0.25, RESULT), (0.75, STARTED), (2.0, None), (2.25, NOTIFIED),
            (2.75, RESULT), (3.5, None), (3.75, None),
        ]

        # when
        observed = self.sample_watch(samples)

        # then
        self.assertEqual(observed, [
            (False, 0.25), (False, 0.25), (False, 0.25), (False, 0.25),
            (False, 2.75), (False, 2.75), (True, 2.75),
        ])

    def test_백그라운드_작업이_남아_있으면_일찍_끝내지_않고_제한_시간만_끝낸다(self):
        """작업 목록이 비어 있지 않으면 유휴 시간이 지나도 종료 조건이 충족되지 않는다."""
        # given
        samples = [(0.25, RESULT), (0.5, TASKS_ONE), (3.0, None)]

        # when
        observed = self.sample_watch(samples)

        # then
        self.assertEqual(observed, [(False, 0.25)] * 3)

    def test_알림이_없는_작업_시작은_백그라운드_작업이_남은_것으로_본다(self):
        """task_started만 있고 task_notification이 없으면 끝내지 않는다."""
        # given
        samples = [(0.25, RESULT), (0.5, STARTED), (3.0, None)]

        # when
        observed = self.sample_watch(samples)

        # then
        self.assertEqual(observed, [(False, 0.25)] * 3)

    def test_정상_종료하는_실행은_그대로이다(self):
        """result를 내고 스스로 끝난 실행은 ended_after_result도 timed_out도 아니다."""
        # given
        steps = [RESULT]

        # when
        result = self.run_fake(steps, end="exit")

        # then
        self.assertEqual((result.ended_after_result, result.timed_out, result.returncode), (False, False, 0))

    def test_유휴_시간이_없으면_기존처럼_제한_시간까지_기다린다(self):
        """result_idle_seconds가 None이면 Codex 실행처럼 동작이 바뀌지 않는다."""
        # given
        steps = [RESULT]

        # when
        result = self.run_fake(steps, wall=1.0, idle=None)

        # then
        self.assertEqual((result.ended_after_result, result.timed_out), (False, True))
        self.assertLess(result.returncode, 0)
        self.assertEqual(json.loads((self.root / "s.jsonl").read_text()), RESULT)

    def test_결과_뒤_새_턴이_시작되면_다음_결과까지_끝내지_않는다(self):
        """새 답변이 시작되면 유휴 시간이 지나도 다음 결과가 오기 전에는 종료하지 않는다."""
        # given
        assistant = {"type": "assistant", "message": {"content": []}}
        samples = [(0.25, RESULT), (0.5, assistant), (3.0, None), (3.5, RESULT), (4.5, None)]

        # when
        observed = self.sample_watch(samples)

        # then
        self.assertEqual(observed, [(False, 0.25), (False, 0.5), (False, 3.0), (False, 3.5), (True, 3.5)])


class ResultIdleStatusTest(unittest.TestCase):
    def test_결과_뒤_유휴로_끝난_실행은_aborted_결과가_뒤따라도_완료이다(self):
        """종료 신호로 생긴 aborted result가 마지막이어도 ended_after_result이면 complete이다."""
        # given
        facts = {"has_result": True, "terminal_reason": "aborted_streaming", "plugins": []}

        # when
        status = runner.decide_status(facts, None, False, ended_after_result=True)

        # then
        self.assertEqual(status, STATUS_COMPLETE)

    def test_결과_없이_제한_시간을_넘기면_timed_out이다(self):
        """ended_after_result가 아니면 기존 판정이 유지된다."""
        # given
        facts = {"has_result": True, "plugins": []}

        # when
        status = runner.decide_status(facts, None, True)

        # then
        self.assertEqual(status, STATUS_TIMED_OUT)


if __name__ == "__main__":
    unittest.main()
