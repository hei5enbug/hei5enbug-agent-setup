from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "scripts"))
sys.path.insert(0, str(REPO_ROOT / "tests"))
import role_runner_child  # noqa: E402
import role_runner  # noqa: E402
import role_runner_budget  # noqa: E402
import role_runner_status  # noqa: E402
from test_role_runner import FAKE_EXECUTABLE, RUNNER, SESSION, THREAD  # noqa: E402

CLAUDE_SESSION = "demo-session-1"


class JobStatusTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.state = Path(self.temp.name)
        self.environ = {"XDG_STATE_HOME": str(self.state), "CLAUDE_CODE_SESSION_ID": CLAUDE_SESSION}
        self.folder = self.state / "hei5enbug-agent-setup" / "jobs" / CLAUDE_SESSION
        self.now = 1_800_000_000.0

    def job(self, **options):
        return role_runner_status.JobStatus(
            "codex_run", "worker", "gpt-6.2-sol", "high", options.pop("purpose", "docs-a: #137"),
            environ=options.pop("environ", self.environ), clock=lambda: self.now, **options,
        )

    def only_file(self) -> dict:
        files = list(self.folder.glob("*.json"))
        self.assertEqual(1, len(files))
        return json.loads(files[0].read_text(encoding="utf-8"))

    def test_시작_줄_종료_순서로_고정_형식의_파일을_쓰고_임시_파일을_남기지_않는다(self):
        """start는 running, line은 last_line, finish(0)은 done과 종료 시각을 같은 파일에 쓰고 임시 파일이 없다."""
        # given
        job = self.job()

        # when
        job.start()
        started = self.only_file()
        job.line("step one\n")
        lined = self.only_file()
        self.now += 5
        job.finish(0, None)
        ended = self.only_file()

        # then
        self.assertEqual(
            sorted(started),
            sorted(["version", "job_id", "kind", "role", "model", "effort", "purpose", "pid", "started_at", "updated_at",
                    "state", "last_line", "progress", "exit", "error", "ended_at"]),
        )
        self.assertEqual((started["state"], started["progress"], started["pid"]), ("running", None, os.getpid()))
        self.assertEqual(lined["last_line"], "step one")
        self.assertEqual((ended["state"], ended["exit"], ended["error"]), ("done", 0, None))
        self.assertEqual((ended["started_at"], ended["ended_at"]), ("2027-01-15T08:00:00.000Z", "2027-01-15T08:00:05.000Z"))
        self.assertEqual([], list(self.folder.glob(".*")))

    def test_세션_폴더와_상태_파일은_umask가_열려_있어도_사용자만_읽고_쓴다(self):
        """umask 022에서 세션 폴더는 0700, 상태 파일은 0600이고 이미 열려 있던 폴더도 0700으로 좁힌다."""
        # given
        self.folder.mkdir(parents=True, mode=0o755)
        job = self.job()
        previous = os.umask(0o022)
        self.addCleanup(os.umask, previous)

        # when
        job.start()
        job.line("step one")
        job.finish(0, None)

        # then
        self.assertEqual(0o700, self.folder.stat().st_mode & 0o777)
        self.assertEqual([0o600], [path.stat().st_mode & 0o777 for path in self.folder.glob("*.json")])

    def test_Bash가_시작한_작업의_상태_파일에는_호출_id가_남는다(self):
        """작업 상태 파일에 시작한 Bash 호출의 ID를 남긴다."""
        # given
        job = self.job(environ={**self.environ, "HEI5ENBUG_WORK_BOARD_CALL": "toolu_demo_owner"})

        # when
        job.start()

        # then
        self.assertEqual(self.only_file().get("caller_tool_use_id"), "toolu_demo_owner")

    def test_실패로_끝나면_failed와_종료_코드와_오류_글을_쓰고_두_번째_finish는_무시한다(self):
        """finish(3, 글)은 failed로 남고 이어진 finish(0)과 line은 파일을 바꾸지 않는다."""
        # given
        job = self.job()
        job.start()

        # when
        job.finish(3, "codex exited with 1")
        job.finish(0, None)
        job.line("late")

        # then
        record = self.only_file()
        self.assertEqual((record["state"], record["exit"], record["error"], record["last_line"]), ("failed", 3, "codex exited with 1", ""))

    def test_목적과_마지막_줄은_길이_한도로_자르고_진행률은_advance로_갱신한다(self):
        """목적은 120자, 마지막 줄은 200자까지이고, 진행률 작업은 done 수와 마지막 줄을 advance로 바꾼다."""
        # given
        job = self.job(purpose="p" * 300, total=6, done=1)
        job.start()

        # when
        job.advance(3, "x" * 300)

        # then
        record = self.only_file()
        self.assertEqual((len(record["purpose"]), len(record["last_line"])), (120, 200))
        self.assertEqual(record["progress"], {"done": 3, "total": 6})

    def test_세션_ID가_없으면_아무것도_쓰지_않고_부모_세션의_claude_접두사만_세션으로_쓴다(self):
        """환경에 세션이 없으면 파일이 없고, HEI5ENBUG_PARENT_SESSION이 claude:<id>이면 그 id를, codex:<id>이면 쓰지 않는다."""
        # given
        state = {"XDG_STATE_HOME": str(self.state)}

        # when
        self.job(environ=state).start()
        parent = role_runner_status.session_id({**state, "HEI5ENBUG_PARENT_SESSION": "claude:abc-1"})
        other = role_runner_status.session_id({**state, "HEI5ENBUG_PARENT_SESSION": "codex:abc-1"})
        unsafe = role_runner_status.session_id({"CLAUDE_CODE_SESSION_ID": "../escape"})

        # then
        self.assertFalse((self.state / "hei5enbug-agent-setup").exists())
        self.assertEqual((parent, other, unsafe), ("abc-1", None, None))

    def test_시작할_때_같은_세션의_7일_지난_작업_파일만_지운다(self):
        """7일보다 오래된 자기 세션 파일은 지우고, 최근 파일과 다른 세션의 오래된 파일은 남긴다."""
        # given
        other = self.state / "hei5enbug-agent-setup" / "jobs" / "other-session"
        self.folder.mkdir(parents=True)
        other.mkdir(parents=True)
        old, recent, foreign = self.folder / "old.json", self.folder / "recent.json", other / "old.json"
        for path in (old, recent, foreign):
            path.write_text("{}", encoding="utf-8")
        for path, age in ((old, 8 * 86400), (recent, 6 * 86400), (foreign, 30 * 86400)):
            os.utime(path, (self.now - age, self.now - age))

        # when
        self.job().start()

        # then
        self.assertEqual((old.exists(), recent.exists(), foreign.exists()), (False, True, True))


class LiveProgressTest(unittest.TestCase):
    def test_자식이_끝나기_전에_첫_줄이_상태_파일에_보이고_반환_출력은_전체_줄이다(self):
        """두 줄을 찍고 신호 파일을 기다리는 자식의 첫 줄이 자식이 끝나기 전에 파일에 있고, 반환 출력에는 두 줄이 모두 있다."""
        with tempfile.TemporaryDirectory() as temp:
            # given
            base = Path(temp)
            release = base / "release"
            script = (
                "import os, sys, time\n"
                "print('first', flush=True)\n"
                "print('second', flush=True)\n"
                f"while not os.path.exists({str(release)!r}):\n    time.sleep(0.02)\n"
            )
            environ = {"XDG_STATE_HOME": str(base / "state"), "CLAUDE_CODE_SESSION_ID": CLAUDE_SESSION}
            job = role_runner_status.JobStatus("codex_run", "scout", "gpt-6-luna", "high", "wait", environ=environ)
            job.start()
            result: list[str] = []
            worker = threading.Thread(
                target=lambda: result.append(
                    role_runner_child.run_child("scout", [sys.executable, "-c", script], "", temp, 30, on_line=job.line)
                ),
            )
            file = next((base / "state" / "hei5enbug-agent-setup" / "jobs" / CLAUDE_SESSION).glob("*.json"))

            # when
            worker.start()
            deadline = time.monotonic() + 20
            seen = ""
            while time.monotonic() < deadline and seen != "second":
                seen = json.loads(file.read_text(encoding="utf-8"))["last_line"]
                time.sleep(0.02)
            running = worker.is_alive()
            release.touch()
            worker.join(30)

            # then
            self.assertEqual(seen, "second")
            self.assertTrue(running)
            self.assertEqual(result, ["first\nsecond\n"])


class RunnerStatusTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()
        self.bin = self.base / "bin"
        self.bin.mkdir()
        body = FAKE_EXECUTABLE.format(python=sys.executable, thread=THREAD, session=SESSION)
        for name in ("codex", "claude"):
            (self.bin / name).write_text(body)
            (self.bin / name).chmod(0o755)
        (self.base / "workspace").mkdir()
        self.assignment = self.base / "assignment.md"
        self.assignment.write_text("\n  Find the answer.\nSECOND LINE\n")
        self.state = self.base / "state"

    def run_runner(self, config: dict, session: str | None, *flags: str) -> subprocess.CompletedProcess:
        env = {
            "PATH": str(self.bin), "HOME": str(self.base), "CODEX_HOME": str(self.base / "codex-home"),
            "CLAUDE_CONFIG_DIR": str(self.base / "claude-home"), "XDG_STATE_HOME": str(self.state),
            "FAKE_LOG": str(self.base / "log.json"), "FAKE_CONFIG": json.dumps(config),
        }
        if session:
            env["CLAUDE_CODE_SESSION_ID"] = session
        command = [sys.executable, str(RUNNER), "scout", "--assignment", str(self.assignment), "--result", str(self.base / "result.md")]
        return subprocess.run([*command, *flags], cwd=self.base / "workspace", env=env, capture_output=True, text=True, timeout=60)

    def jobs(self) -> list[dict]:
        folder = self.state / "hei5enbug-agent-setup" / "jobs" / CLAUDE_SESSION
        return [json.loads(path.read_text(encoding="utf-8")) for path in folder.glob("*.json")]

    def test_성공한_실행은_상태_파일을_done으로_끝내고_표준출력_JSON_줄은_세션_유무와_같다(self):
        """세션 id가 있으면 작업 파일이 running을 거쳐 done과 역할, 모델, 목적, 마지막 줄을 남기고 표준출력 줄은 세션이 없을 때와 같다."""
        # given
        without = self.run_runner({}, None)

        # when
        with_session = self.run_runner({}, CLAUDE_SESSION)

        # then
        self.assertEqual((without.returncode, with_session.returncode), (0, 0), with_session.stderr)
        self.assertEqual(without.stdout, with_session.stdout)
        jobs = self.jobs()
        self.assertEqual(len(jobs), 1)
        job = jobs[0]
        self.assertEqual((job["kind"], job["role"], job["purpose"], job["state"], job["exit"]), ("codex_run", "scout", "Find the answer.", "done", 0))
        self.assertEqual(job["model"], json.loads(with_session.stdout.splitlines()[-1])["model"])
        self.assertEqual((job["assignment"], job["retry_count"]), (str(self.assignment), 0))
        self.assertIn("turn.completed", job["last_line"])

    def test_Task로_시작하는_첫_줄의_첫_문장이_라벨보다_우선한다(self):
        """작업 지시의 첫 Task 줄은 머리말과 라벨보다 우선하며 목적에는 첫 문장까지만 기록한다."""
        # given
        self.assignment.write_text("Heading\nTask DEMO: Check the report. Keep this private.\nTask NEXT: Other work.\n")

        # when
        completed = self.run_runner({}, CLAUDE_SESSION, "--label", "fallback label")

        # then
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(self.jobs()[0]["purpose"], "Task DEMO: Check the report.")

    def test_Task_줄이_없으면_라벨이_첫_줄보다_우선한다(self):
        """Task 줄이 없으면 상태 파일에 첫 줄 대신 사용자가 넘긴 라벨을 목적에 기록한다."""
        # given
        self.assignment.write_text("\nRead the inputs.\n")

        # when
        completed = self.run_runner({}, CLAUDE_SESSION, "--label", "Check report inputs")

        # then
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(self.jobs()[0]["purpose"], "Check report inputs")

    def test_병렬_한도_거절은_대기로_기록하고_다시_호출하면_횟수를_늘린다(self):
        """병렬 한도로 종료 코드 5를 받은 작업은 대기로 남고 같은 지시를 다시 주면 재시도 횟수가 늘어난다."""
        # given
        parser = role_runner.build_parser()
        args = parser.parse_args(["scout", "--assignment", str(self.assignment), "--result", str(self.base / "result.md")])
        args.label = None
        run = role_runner.plan(args)
        reason = "Parallel limit reached: demo slot unavailable"
        gate = mock.Mock(spec=role_runner_budget.Gate)
        gate.acquire.return_value = reason
        environ = {"XDG_STATE_HOME": str(self.state), "CLAUDE_CODE_SESSION_ID": CLAUDE_SESSION}
        invoke = (gate, args, run, REPO_ROOT, str(self.base), 0, str(self.assignment), args.result[0])

        # when
        with mock.patch.dict(os.environ, environ, clear=True):
            first = role_runner.run_gated(*invoke)
            self.assignment.write_text("Revised purpose for the same assignment.\n")
            retry = role_runner.run_gated(*invoke)

        # then
        self.assertEqual((first[0], retry[0]), (5, 5))
        self.assertEqual(
            sorted((job["retry_count"], job["state"], job["exit"], job["purpose"]) for job in self.jobs()),
            [(0, "queued", 5, "Find the answer."), (1, "queued", 5, "Revised purpose for the same assignment.")],
        )

    def test_실제로_자리를_기다리는_동안_대기_파일을_쓰고_같은_파일을_완료로_갱신한다(self):
        """공유 자리가 열리기 전에는 대기로 보이고, 자리가 열린 뒤에는 같은 작업 파일에 완료를 기록한다."""
        # given
        parser = role_runner.build_parser()
        args = parser.parse_args(["scout", "--assignment", str(self.assignment), "--result", str(self.base / "result.md")])
        args.label = None
        run = role_runner.plan(args)
        gate = role_runner_budget.Gate(run, ("claude", CLAUDE_SESSION))
        states = []

        def admit(*_args, **_kwargs):
            states.append(self.jobs())
            return "Parallel limit reached: demo slot unavailable" if len(states) == 1 else None

        environ = {"XDG_STATE_HOME": str(self.state), "CLAUDE_CODE_SESSION_ID": CLAUDE_SESSION}

        # when
        with (
            mock.patch.dict(os.environ, environ, clear=True),
            mock.patch.object(role_runner_budget, "SLOT_CHECK_SECONDS", 0),
            mock.patch.object(role_runner_budget.request_budget, "admit", side_effect=admit),
            mock.patch.object(role_runner_budget.request_budget, "finish"),
            mock.patch.object(role_runner, "settle_pair", return_value=(0, "", None)),
        ):
            outcome = role_runner.run_gated(gate, args, run, REPO_ROOT, str(self.base), 0, str(self.assignment), args.result[0])

        # then
        self.assertEqual(states[0], [])
        queued, = states[1]
        completed, = self.jobs()
        self.assertEqual((queued["state"], queued["exit"], queued["ended_at"]), ("queued", None, None))
        self.assertEqual((outcome[0], completed["state"], completed["job_id"]), (0, "done", queued["job_id"]))

    def test_실패한_실행은_failed와_종료_코드와_오류_글을_남긴다(self):
        """자식이 1로 끝나 종료 코드 3이면 작업 파일은 failed, exit 3, 러너가 stderr에 낸 오류 글이다."""
        # given / when
        completed = self.run_runner({"exit": 1}, CLAUDE_SESSION)

        # then
        self.assertEqual(completed.returncode, 3)
        job = self.jobs()[0]
        self.assertEqual((job["state"], job["exit"]), ("failed", 3))
        self.assertIn(job["error"], completed.stderr)
        self.assertIn("exited with 1", job["error"])


if __name__ == "__main__":
    unittest.main()
