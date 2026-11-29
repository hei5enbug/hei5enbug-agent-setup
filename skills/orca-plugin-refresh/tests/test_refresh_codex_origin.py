from __future__ import annotations

import json
import os
import time
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import test_orca_plugin_refresh as base
from test_orca_plugin_refresh import refresh, rollout_event, write_rollout
from test_refresh_codex_busy import ESC, InstallCase

import refresh_interrupt
import refresh_origin
import refresh_process
import refresh_questions
from refresh_answers import checked_answers
from refresh_codex_session import refreshable_now
from refresh_core import RefreshError

A, B, C = "term_demo-a", "term_demo-b", "term_demo-c"
HOUR = 3600.0


def setUpModule():
    base.setUpModule()


def tearDownModule():
    base.tearDownModule()


def ago(hours: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def codex_prompt(hours: float) -> dict:
    return {"timestamp": ago(hours), "type": "event_msg", "payload": {"type": "item_completed", "item": {"type": "UserMessage", "content": []}}}


def claude_prompt(hours: float, kind: str = "human") -> dict:
    return {"type": "user", "timestamp": ago(hours), "origin": {"kind": kind}, "message": {"role": "user", "content": "작업해줘"}}


def tool_result(hours: float) -> dict:
    return {"type": "user", "timestamp": ago(hours), "message": {"role": "user", "content": [{"type": "tool_result", "content": "ok"}]}}


def notification(hours: float) -> dict:
    return {"type": "user", "timestamp": ago(hours), "origin": {"kind": "task-notification"},
            "message": {"role": "user", "content": "<task-notification>done</task-notification>"}}


class OriginCase(InstallCase):
    """Orca Codex sessions and non-interactive runs with a fake process table that knows start times, parents, open files, and signals."""

    def setUp(self):
        super().setUp()
        self.family: dict[int, dict] = {}
        self.signals: list[int] = []
        self.hang_exit = False
        self.hang_signal = False
        self.system = replace(self.system, started_at=lambda pid: self.family.get(pid, {}).get("started", 100.0),
                              open_files=lambda pid: list(self.family.get(pid, {}).get("files", [])),
                              parent_pid=lambda pid: self.family.get(pid, {}).get("ppid"), terminate=self.signal)
        patcher = patch.object(refresh_process, "ProcessOs", lambda: self.system)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.threads = 0

    def signal(self, pid):
        self.signals.append(pid)
        if not self.hang_signal:
            self.processes.table.pop(pid, None)

    def on_send(self, fake, handle, text):
        if text == "/exit" and self.hang_exit:
            self.events.append(("send", text, handle))
            return
        super().on_send(fake, handle, text)

    def update(self, spawn=None):
        with self.commands():
            result = refresh.command_update([], spawn=spawn or (lambda run: self.spawned.append(run) or 4242))
        self.run_id = result["run_id"]
        return result

    def orca_session(self, handle, prompt_hours=1.0):
        self.add_session(handle, tail=None)
        with self.rollouts[handle].open("a") as stream:
            stream.write(json.dumps(codex_prompt(prompt_hours)) + "\n")
        self.family[self.pids[handle]] = {"ppid": 1, "started": time.time() - 100 * HOUR, "files": [str(self.rollouts[handle])]}

    def origin_session(self, handle, records, started_hours=1.0, host="claude"):
        """An interactive session in an Orca terminal that other runs started from, with its transcript and marker."""
        transcript = self.base / f"{handle}.jsonl"
        transcript.write_text("".join(json.dumps(record) + "\n" for record in records))
        directory = refresh.SESSION_CONTEXT.marker_directory()
        directory.mkdir(parents=True, exist_ok=True)
        (directory / f"{handle}.json").write_text(json.dumps({"schema": 1, "host": host, "transcript_path": str(transcript), "written_at": refresh.now()}))
        pid = self.processes.add(handle, [host], "/tmp/" + host, None, comm=host)
        self.family[pid] = {"ppid": 1, "started": time.time() - started_hours * HOUR, "files": []}
        self.fake.list.append(base.terminal(handle, host))
        return pid

    def exec_run(self, name, parent=None, started_hours=0.2, age=0.0, source="exec", holders=1, tail="agent_message", parent_thread=None):
        """A non-interactive run: a rollout with the given source and `holders` live Codex processes that hold it open."""
        self.threads += 1
        identity = f"{self.threads:08d}-aaaa-bbbb-cccc-dddddddddddd"
        origin_source = {"subagent": {"thread_spawn": {"parent_thread_id": parent_thread}}} if parent_thread else source
        meta = {"id": identity, "cwd": "/tmp/work/demo-exec", "originator": "codex_exec", "source": origin_source, "timestamp": ago(started_hours)}
        path = write_rollout(self.base / "codex-home", f"{name}-{identity}", [{"type": "session_meta", "payload": meta}, rollout_event("task_started"),
                                                                              *([rollout_event(tail)] if tail else [])], age=age)
        pids = []
        for _ in range(holders):
            pid = self.processes.add("term_demo-z", ["codex", "exec", "x"], "/tmp/codex", None, comm="codex")
            self.family[pid] = {"ppid": parent or 1, "started": time.time() - started_hours * HOUR, "files": [str(path)]}
            pids.append(pid)
        self.rollouts[name] = path
        self.pids[name] = pids[0] if pids else None
        self.identities = {**getattr(self, "identities", {}), name: identity}
        return path

    def finish(self, name):
        with self.rollouts[name].open("a") as stream:
            stream.write(json.dumps(rollout_event("task_complete")) + "\n")

    def options(self, question):
        return [item["choice"] for item in question["options"]]

    def helper(self):
        with self.commands():
            return super(InstallCase, self).helper()


class NonInteractiveRunTest(OriginCase):
    def test_표식_없는_exec_실행은_질문_없이_auto_wait로_출처와_함께_알리고_도우미가_차례_종료_뒤_설치한다(self):
        """term_demo-a 아래에서 10분 전에 시작한 exec 롤아웃은 질문 없이 auto_wait와 출처로 보고되고, 롤아웃이 차례 종료를 기록한 직후 도우미가 Codex를 설치한다."""
        # Given
        parent = self.origin_session(A, [claude_prompt(1)])
        self.exec_run("review", parent=parent, started_hours=1 / 6)
        installed_while_busy = []

        def end_turn():
            installed_while_busy.append(len(self.installed_codex()))
            self.finish("review")

        # When
        update = self.update()
        self.after(0.2, end_turn)
        status = self.helper()

        # Then
        self.assertNotIn("questions", update)
        waited = update["codex_install"]["auto_wait"]
        self.assertEqual([("auto_wait", f"…{A[-6:]}", "process_chain")], [(item["note"], item["origin"]["terminal"], item["origin"]["via"]) for item in waited])
        self.assertEqual([self.run_id], self.spawned)
        self.assertEqual([0], installed_while_busy)
        self.assertEqual("done", status["codex_install"]["status"])
        self.assertIn(["codex", "plugin", "add", refresh.PLUGIN_ID], self.cli.codex_installs())

    def test_exec_실행과_Orca_세션이_함께_막으면_Orca_세션만_세_선택지로_묻고_skip이면_exec가_끝나도_설치하지_않는다(self):
        """term_demo-b는 wait, interrupt, skip으로 묻고 exec 실행은 묻지 않으며, skip을 답하면 exec 실행의 차례가 끝나도 Codex 설치 명령이 나가지 않는다."""
        # Given
        parent = self.origin_session(A, [claude_prompt(1)])
        self.exec_run("review", parent=parent, started_hours=1 / 6)
        self.orca_session(B, prompt_hours=1)
        update = self.update()
        question = update["questions"][0]

        # When
        decided = self.decide(f"{question['id']}=skip")
        self.finish("review")
        status = self.helper()

        # Then
        self.assertEqual(([f"…{B[-6:]}"], ["wait", "interrupt", "skip"]), ([item["terminal"] for item in update["questions"]], self.options(question)))
        self.assertEqual(1, len(update["codex_install"]["auto_wait"]))
        self.assertEqual("skipped_by_user", decided["codex_install"]["status"])
        self.assertEqual([], self.installed_codex())
        self.assertEqual("skipped_by_user", status["codex_install"]["status"])

    def test_wait를_답하면_exec_실행과_Orca_세션의_차례가_모두_끝난_뒤에만_설치한다(self):
        """term_demo-b가 wait를 답하면 exec 실행과 term_demo-b의 차례가 둘 다 끝난 뒤에만 Codex 설치 명령이 나간다."""
        # Given
        parent = self.origin_session(A, [claude_prompt(1)])
        self.exec_run("review", parent=parent, started_hours=1 / 6)
        self.orca_session(B, prompt_hours=1)
        update = self.update()
        seen = []

        def end_review():
            seen.append(len(self.installed_codex()))
            self.finish("review")

        def end_session():
            seen.append(len(self.installed_codex()))
            self.append(B, "task_complete")

        # When
        self.decide(f"{update['questions'][0]['id']}=wait")
        self.after(0.1, end_review)
        self.after(0.3, end_session)
        status = self.helper()

        # Then
        self.assertEqual([0, 0], seen)
        self.assertEqual("done", status["codex_install"]["status"])

    def test_하위_에이전트_롤아웃은_자기_질문_없이_루트_세션의_질문과_기다림에_포함된다(self):
        """parent_thread_id가 term_demo-b의 롤아웃을 가리키는 진행 중 하위 에이전트 롤아웃은 질문을 따로 내지 않고, wait는 루트 차례가 끝나도 하위 에이전트 차례가 끝날 때까지 설치를 미룬다."""
        # Given
        self.orca_session(B, prompt_hours=1)
        root_identity = refresh_origin.rollout_meta(self.rollouts[B])["id"]
        self.exec_run("child", parent_thread=root_identity, parent=self.pids[B], started_hours=1 / 6)
        update = self.update()
        seen = []

        def end_root():
            self.append(B, "task_complete")

        def end_child():
            seen.append(len(self.installed_codex()))
            self.finish("child")

        # When
        self.decide(f"{update['questions'][0]['id']}=wait")
        self.after(0.1, end_root)
        self.after(0.4, end_child)
        status = self.helper()

        # Then
        self.assertEqual([f"…{B[-6:]}"], [item["terminal"] for item in update["questions"]])
        self.assertEqual(2, len(refresh.load_run(self.run_id)["questions"]["q1"]["rollouts"]))
        self.assertEqual([0], seen)
        self.assertEqual("done", status["codex_install"]["status"])


class StaleRunTest(OriginCase):
    def test_출처의_마지막_프롬프트가_25시간_전이면_wait_end_skip을_묻고_end는_그_실행의_프로세스만_종료하고_설치한다(self):
        """term_demo-a가 25시간 전 사람 프롬프트 뒤 2시간 전 도구 결과만 받았다면 exec 질문은 출처, 프롬프트 시각, 25시간과 wait, end, skip을 보이고, end는 그 프로세스에만 종료 신호를 보내 term_demo-a에는 키를 보내지 않고 설치한다."""
        # Given
        parent = self.origin_session(A, [claude_prompt(25), notification(3), tool_result(2)])
        self.exec_run("review", parent=parent, started_hours=1 / 6)
        update = self.update()
        question = update["questions"][0]

        # When
        decided = self.decide(f"{question['id']}=end")

        # Then
        self.assertEqual(["wait", "end", "skip"], self.options(question))
        self.assertEqual((f"…{A[-6:]}", "last_prompt", True), (question["origin"]["terminal"], question["last_prompt"]["basis"], question["stale"]))
        self.assertEqual(25.0, round(question["last_prompt"]["age_hours"]))
        self.assertEqual([self.pids["review"]], self.signals)
        self.assertEqual([], [item for item in self.fake.keystrokes if item[0] == A])
        self.assertEqual([], [item for item in self.fake.sent if item[0] == A])
        self.assertEqual("done", decided["codex_install"]["status"])
        self.assertEqual([("skipped", "ended_by_user")], [(item["status"], item["detail"]) for item in decided["sessions"]])
        self.assertTrue(decided["ok"])

    def test_출처를_못_찾은_30시간_전_exec_실행은_origin_unknown으로_wait_end_skip을_묻는다(self):
        """출처가 없고 30시간 전에 시작한 exec 롤아웃은 origin_unknown과 실행 시작 시각을 근거로 wait, end, skip을 묻는다."""
        # Given
        self.exec_run("old", started_hours=30)

        # When
        update = self.update()

        # Then
        question = update["questions"][0]
        self.assertEqual((True, ["wait", "end", "skip"], "run_start"), (question["origin_unknown"], self.options(question), question["last_prompt"]["basis"]))

    def test_출처를_못_찾은_2시간_전_exec_실행은_묻지_않고_auto_wait로_origin_unknown을_알린다(self):
        """출처가 없고 2시간 전에 시작한 exec 롤아웃은 질문 없이 auto_wait이며 결과에 origin_unknown으로 나온다."""
        # Given
        self.exec_run("recent", started_hours=2)

        # When
        update = self.update()

        # Then
        self.assertNotIn("questions", update)
        self.assertEqual([("auto_wait", True)], [(item["note"], item["origin_unknown"]) for item in update["codex_install"]["auto_wait"]])

    def test_출처가_다른_세션이_1시간_전에_입력한_프롬프트를_받았다면_사람의_프롬프트가_3일_전이어도_오래된_실행이_아니다(self):
        """term_demo-a가 3일 전 사람 프롬프트 뒤 다른 세션이 1시간 전에 보낸 프롬프트를 받았다면 exec 실행은 질문 없이 auto_wait다."""
        # Given
        parent = self.origin_session(A, [claude_prompt(72), {**claude_prompt(1, "peer"), "isMeta": True}])
        self.exec_run("review", parent=parent, started_hours=40)

        # When
        update = self.update()

        # Then
        self.assertNotIn("questions", update)
        self.assertEqual("auto_wait", update["codex_install"]["auto_wait"][0]["note"])

    def test_읽을_수_있는_프롬프트가_없는_출처는_프로세스가_이틀_전에_시작했으면_오래된_것으로_본다(self):
        """term_demo-a의 기록에 프롬프트가 없고 그 프로세스가 2일 전에 시작했다면 exec 질문은 origin_process_start를 근거로 한 오래된 실행으로 묻는다."""
        # Given
        parent = self.origin_session(A, [tool_result(1)], started_hours=48)
        self.exec_run("review", parent=parent, started_hours=1 / 6)

        # When
        update = self.update()

        # Then
        question = update["questions"][0]
        self.assertEqual(("origin_process_start", True), (question["last_prompt"]["basis"], question["stale"]))

    def test_30분_수정_창_밖의_조용한_롤아웃도_살아_있는_프로세스가_열고_있으면_게이트가_찾아_묻는다(self):
        """30시간 동안 수정되지 않았지만 살아 있는 Codex 프로세스가 열고 있는 진행 중 exec 롤아웃은 설치 게이트가 찾고, 질문으로 보고된다."""
        # Given
        self.exec_run("silent", started_hours=30, age=30 * HOUR)

        # When
        update = self.update()

        # Then
        self.assertEqual("codex_turn_in_progress", update["hosts"]["codex"]["error"]["code"])
        self.assertEqual(["wait", "end", "skip"], self.options(update["questions"][0]))

    def test_살아_있는_프로세스가_없는_30분_넘은_롤아웃은_게이트가_막지_않는다(self):
        """진행 중 기록으로 끝났지만 30분 넘게 수정되지 않았고 열고 있는 프로세스도 없는 롤아웃은 게이트를 막지 않는다."""
        # Given
        self.exec_run("dead", started_hours=30, age=2 * HOUR, holders=0)

        # When
        gate = refresh.install_gate("codex")

        # Then
        self.assertIsNone(gate)


class InteractiveSessionTest(OriginCase):
    def test_표식_없는_대화형_롤아웃은_마지막_프롬프트가_1시간_전이면_wait와_skip만_묻는다(self):
        """source가 cli이고 표식이 없는 진행 중 롤아웃은 마지막 프롬프트가 1시간 전이면 wait와 skip만 묻는다."""
        # Given
        path = write_rollout(self.base / "codex-home", "tui", [{"type": "session_meta", "payload": {"cwd": "/tmp/work", "source": "cli", "timestamp": ago(80)}},
                                                              rollout_event("task_started"), codex_prompt(1)])

        # When
        update = self.update()

        # Then
        question = update["questions"][0]
        self.assertEqual((["wait", "skip"], False, True), (self.options(question), question.get("stale", False), question["origin_unknown"]))
        self.assertTrue(path.exists())

    def test_표식_없는_대화형_롤아웃은_마지막_프롬프트가_30시간_전이면_end를_함께_묻는다(self):
        """마지막 프롬프트가 30시간 전이고 열고 있는 프로세스가 하나인 표식 없는 대화형 롤아웃은 wait, end, skip으로 묻는다."""
        # Given
        path = write_rollout(self.base / "codex-home", "tui", [{"type": "session_meta", "payload": {"cwd": "/tmp/work", "source": "cli", "timestamp": ago(80)}},
                                                              rollout_event("task_started"), codex_prompt(30)])
        pid = self.processes.add("term_demo-z", ["codex"], "/tmp/codex", None, comm="codex")
        self.family[pid] = {"ppid": 1, "started": time.time() - 80 * HOUR, "files": [str(path)]}

        # When
        update = self.update()

        # Then
        self.assertEqual(["wait", "end", "skip"], self.options(update["questions"][0]))

    def test_이_세션이_Codex_차례_안에서_30시간_전_프롬프트로_바쁘면_wait와_skip만_묻는다(self):
        """이 명령을 실행하는 세션은 마지막 프롬프트가 30시간 전이어도 wait와 skip만 묻는다."""
        # Given
        own = write_rollout(self.base / "codex-home", "2026-thread-demo", [{"type": "session_meta", "payload": {"cwd": "/tmp/work", "id": "thread-demo"}},
                                                                          rollout_event("task_started"), codex_prompt(30)])
        (refresh.SESSION_CONTEXT.marker_directory() / f"{A}.json").write_text(json.dumps({"schema": 1, "host": "codex", "transcript_path": str(own)}))

        # When
        with patch.dict(os.environ, {"CODEX_THREAD_ID": "thread-demo", "ORCA_TERMINAL_HANDLE": A}):
            update = self.update()

        # Then
        question = update["questions"][0]
        self.assertEqual((["wait", "skip"], True), (self.options(question), question["own_session"]))

    def test_오래된_Orca_세션은_end를_답하면_Esc_차례_중단_exit_뒤_설치하고_재개나_이어서_작업하라는_문장은_보내지_않는다(self):
        """term_demo-c의 마지막 프롬프트가 26시간 전이면 wait, interrupt, end, skip을 묻고, end는 Esc 한 번, 기록된 차례 중단, /exit, 설치 순서로 진행하며 재개 줄과 이어서 작업하라는 문장은 보내지 않고 skipped, ended_by_user로 보고한다."""
        # Given
        self.orca_session(C, prompt_hours=26)
        update = self.update()
        question = update["questions"][0]

        # When
        decided = self.decide(f"{question['id']}=end")

        # Then
        self.assertEqual(["wait", "interrupt", "end", "skip"], self.options(question))
        names = [event[1] if event[0] != "install" else "install" for event in self.events]
        self.assertEqual([ESC, "/exit", "install", "install"], names)
        self.assertEqual("done", decided["codex_install"]["status"])
        status = refresh.command_status(self.run_id)
        ended = self.view(status, C)
        self.assertEqual(("skipped", "ended_by_user"), (ended["status"], ended["detail"]))
        self.assertTrue(decided["ok"])

    def test_종료한_세션은_뒤따르는_apply가_다시_건드리지_않고_종료로_보고한다(self):
        """end로 종료한 term_demo-c는 같은 run의 apply가 재개나 입력을 하지 않고 skipped, ended_by_user로 보고한다."""
        # Given
        self.orca_session(C, prompt_hours=26)
        update = self.update()
        self.decide(f"{update['questions'][0]['id']}=end")
        before = list(self.events)

        # When
        applied = self.apply()

        # Then
        self.assertEqual(before, self.events)
        view = self.view(applied, C)
        self.assertEqual(("skipped", "ended_by_user"), (view["status"], view["detail"]))
        self.assertTrue(applied["ok"])

    def test_차례_중단이_15초_안에_기록되지_않으면_Esc만_보내고_failed_interrupt_unconfirmed로_보고하며_wait처럼_기다린다(self):
        """term_demo-c에 end를 답했는데 차례 중단이 기록되지 않으면 Esc 한 번만 나가고 /exit는 없으며, 세션은 failed, interrupt_unconfirmed이고 설치는 wait처럼 미룬다."""
        # Given
        self.aborts = False
        self.orca_session(C, prompt_hours=26)
        update = self.update()

        # When
        decided = self.decide(f"{update['questions'][0]['id']}=end")

        # Then
        self.assertEqual([("keys", ESC, C)], self.events)
        self.assertEqual([("failed", "interrupt_unconfirmed")], [(item["status"], item["detail"]) for item in decided["sessions"]])
        self.assertEqual("pending", decided["codex_install"]["status"])
        self.assertFalse(decided["ok"])

    def test_exit_뒤_프로세스가_끝나지_않으면_failed_exit_timeout으로_보고한다(self):
        """term_demo-c가 /exit 뒤에도 프로세스가 남으면 failed, exit_timeout으로 보고하고 이어서 작업하라는 문장은 보내지 않는다."""
        # Given
        self.hang_exit = True
        self.orca_session(C, prompt_hours=26)
        update = self.update()

        # When
        decided = self.decide(f"{update['questions'][0]['id']}=end")

        # Then
        self.assertEqual([("failed", "exit_timeout")], [(item["status"], item["detail"]) for item in decided["sessions"]])
        self.assertNotIn(refresh_interrupt.CONTINUE_PROMPT, self.sent())


class ProcessMatchTest(OriginCase):
    def test_한_터미널에서_시작한_두_exec_프로세스는_각자_자기_롤아웃에_맞춰져_end가_자기_프로세스만_종료한다(self):
        """같은 term_demo-a 아래의 두 오래된 exec 프로세스가 서로 다른 롤아웃을 열고 있으면 질문마다 자기 프로세스가 맞춰지고, 한 질문의 end는 그 프로세스에만 신호를 보낸다."""
        # Given
        parent = self.origin_session(A, [claude_prompt(25)])
        self.exec_run("one", parent=parent, started_hours=1 / 6)
        self.exec_run("two", parent=parent, started_hours=1 / 6)
        update = self.update()
        saved = refresh.load_run(self.run_id)["questions"]
        by_rollout = {Path(item["rollout"]).name.split("-")[1]: item for item in saved.values()}

        # When
        self.decide(f"{by_rollout['one']['id']}=end", f"{by_rollout['two']['id']}=wait")
        self.after(0.1, lambda: self.finish("two"))
        self.helper()

        # Then
        self.assertEqual(2, len(update["questions"]))
        self.assertEqual((self.pids["one"], self.pids["two"]), (by_rollout["one"]["process"]["pid"], by_rollout["two"]["process"]["pid"]))
        self.assertEqual([self.pids["one"]], self.signals)

    def test_한_롤아웃을_여러_프로세스가_열고_있으면_end를_묻지_않는다(self):
        """한 롤아웃을 프로세스 둘이 열고 있으면 프로세스가 하나로 정해지지 않으므로 오래된 실행이라도 wait와 skip만 묻는다."""
        # Given
        self.exec_run("shared", started_hours=30, holders=2)

        # When
        update = self.update()

        # Then
        self.assertEqual(["wait", "skip"], self.options(update["questions"][0]))
        self.assertIsNone(refresh.load_run(self.run_id)["questions"]["q1"]["process"])

    def test_답과_신호_사이에_프로세스가_바뀌면_신호를_보내지_않고_failed_process_changed로_기다린다(self):
        """end를 답한 뒤 신호 직전에 같은 롤아웃을 다른 프로세스가 열고 있으면 어떤 신호도 보내지 않고 failed, process_changed로 보고하며 설치를 미룬다."""
        # Given
        self.exec_run("stale", started_hours=30)
        update = self.update()
        old = self.pids["stale"]
        self.processes.table.pop(old)
        replacement = self.processes.add("term_demo-z", ["codex", "exec", "x"], "/tmp/codex", None, comm="codex")
        self.family[replacement] = {"ppid": 1, "started": time.time() - 0.1 * HOUR, "files": [str(self.rollouts["stale"])]}

        # When
        decided = self.decide(f"{update['questions'][0]['id']}=end")

        # Then
        self.assertEqual([], self.signals)
        self.assertEqual([("failed", "process_changed")], [(item["status"], item["detail"]) for item in decided["sessions"]])
        self.assertEqual([], self.installed_codex())

    def test_신호를_보내도_프로세스가_끝나지_않으면_failed_exit_timeout으로_기다린다(self):
        """종료 신호를 보냈는데 프로세스가 끝나지 않으면 failed, exit_timeout으로 보고하고 설치하지 않는다."""
        # Given
        self.hang_signal = True
        self.exec_run("stale", started_hours=30)
        update = self.update()

        # When
        decided = self.decide(f"{update['questions'][0]['id']}=end")

        # Then
        self.assertEqual([("failed", "exit_timeout")], [(item["status"], item["detail"]) for item in decided["sessions"]])
        self.assertEqual([], self.installed_codex())

    def test_end는_모든_wait_세션의_차례가_끝난_뒤에만_실행한다(self):
        """term_demo-b가 wait이고 오래된 exec 실행이 end이면 종료 신호는 term_demo-b의 차례가 끝난 뒤에 나간다."""
        # Given
        self.exec_run("stale", started_hours=30)
        self.orca_session(B, prompt_hours=1)
        update = self.update()
        ids = {item["terminal"]: item["id"] for item in update["questions"]}
        stale_id = next(item["id"] for item in update["questions"] if item["terminal"] is None)
        seen = []

        def end_session():
            seen.append(list(self.signals))
            self.append(B, "task_complete")

        # When
        self.decide(f"{ids[f'…{B[-6:]}']}=wait", f"{stale_id}=end")
        self.after(0.2, end_session)
        status = self.helper()

        # Then
        self.assertEqual([[]], seen)
        self.assertEqual([self.pids["stale"]], self.signals)
        self.assertEqual("done", status["codex_install"]["status"])


class GateAndAnswerTest(OriginCase):
    def test_종료를_확인한_롤아웃은_열고_있는_프로세스가_없는_동안만_게이트가_바쁘다고_보지_않는다(self):
        """끝났다고 기록한 롤아웃은 살아 있는 프로세스가 열고 있지 않으면 설치를 막지 않고, 열고 있으면 다시 막으며, 기록하지 않은 롤아웃은 그대로 막는다."""
        # Given
        path = self.exec_run("run", started_hours=1 / 6, holders=0)
        other = self.exec_run("other", started_hours=1 / 6, holders=0)

        # When
        before = refresh.install_gate("codex")
        ended = refresh.install_gate("codex", ended=[str(path), str(other)])
        partly = refresh.install_gate("codex", ended=[str(path)])
        pid = self.processes.add("term_demo-z", ["codex", "exec", "x"], "/tmp/codex", None, comm="codex")
        self.family[pid] = {"ppid": 1, "started": time.time(), "files": [str(path)]}
        revived = refresh.install_gate("codex", ended=[str(path), str(other)])

        # Then
        self.assertEqual({str(path), str(other)}, set(before.details["rollouts"]))
        self.assertIsNone(ended)
        self.assertEqual([str(other)], partly.details["rollouts"])
        self.assertEqual([str(path)], revived.details["rollouts"])

    def test_오래되지_않은_세션의_질문에_end를_답하면_거절하고_아무것도_보내지_않는다(self):
        """오래되지 않은 세션의 질문에 end를 답하면 answer_invalid로 거절하고 아무것도 보내지 않는다."""
        # Given
        self.orca_session(B, prompt_hours=1)
        update = self.update()

        # When
        with self.assertRaises(RefreshError) as raised:
            self.decide(f"{update['questions'][0]['id']}=end")

        # Then
        self.assertEqual("answer_invalid", raised.exception.code)
        self.assertEqual([], self.events)

    def test_이미_답한_세션은_apply와_도우미와_설치_작업이_다시_묻지_않는다(self):
        """term_demo-b가 wait로 답한 뒤 apply를 해도 새 질문은 없고, 도우미와 설치 작업이 끝날 때까지 이 run의 질문은 하나뿐이다."""
        # Given
        self.orca_session(B, prompt_hours=1)
        update = self.update()
        self.decide(f"{update['questions'][0]['id']}=wait")

        # When
        applied = self.apply()
        self.append(B, "task_complete")
        status = self.helper()

        # Then
        self.assertEqual([], applied["questions"])
        self.assertEqual(1, len(status["questions"]))
        self.assertEqual(0, status["unanswered"])

    def test_세션에_이미_질문이_있으면_다시_묻지_않고_열린_질문에_이유를_더하거나_저장된_답을_쓴다(self):
        """질문이 열려 있는 세션은 같은 질문에 이유가 더해지고, skip으로 답한 세션은 skipped_by_user가 되며, 다른 답을 한 세션은 유휴를 기다린다."""
        # Given
        state = {"questions": {
            "q1": {"handle": A, "reason": "codex_install", "answer": None},
            "q2": {"handle": B, "reason": "dialog_open", "answer": "skip"},
            "q3": {"handle": C, "reason": "dialog_open", "answer": "interrupt"}}}
        entries = [{"handle": handle, "status": "awaiting_answer", "ask": "dialog_open", "actions": ["reload"]} for handle in (A, B, C)]

        # When
        refresh_questions.reuse_answers(state, entries)
        refresh_questions.merge_reasons(state, entries)

        # Then
        self.assertEqual((True, "skipped", "skipped_by_user"), (entries[0]["handled"], entries[1]["status"], entries[1]["detail"]))
        self.assertEqual(("deferred", "waiting_for_idle"), (entries[2]["status"], entries[2]["detail"]))
        self.assertEqual(["codex_install", "dialog_open"], state["questions"]["q1"]["reasons"])
        self.assertTrue(refresh_questions.serves_install(state["questions"]["q1"]))

    def test_게이트가_붙들지_않은_세션은_지금_갱신할_수_있고_붙들거나_알_수_없는_상태_이유가_있으면_그렇지_않다(self):
        """게이트가 세션의 롤아웃을 붙들지 않고 다른 이유도 없으면 지금 갱신할 수 있고, 붙들거나 알 수 없는 상태 이유가 있으면 그렇지 않다."""
        # Given
        gate = RefreshError("codex_turn_in_progress", "busy", {"rollouts": ["/tmp/work/a"]})
        unknown = RefreshError("update_deferred_unknown_session_state", "unreadable")

        # When
        results = [refreshable_now(["/tmp/work/b"], gate), refreshable_now(["/tmp/work/a"], gate), refreshable_now(["/tmp/work/b"], unknown),
                   refreshable_now(["/tmp/work/b"], None)]

        # Then
        self.assertEqual([True, False, False, True], results)

    def test_질문이_저장한_옵션_밖의_답은_어느_질문에서도_거절한다(self):
        """end를 제공하지 않은 질문에 end를 답하면 answer_invalid로 거절한다."""
        # Given
        known = {"q1": {"options": [{"choice": "wait"}, {"choice": "interrupt"}, {"choice": "skip"}]}}

        # When
        with self.assertRaises(RefreshError) as raised:
            checked_answers(known, [("q1", "end")])

        # Then
        self.assertEqual("answer_invalid", raised.exception.code)
