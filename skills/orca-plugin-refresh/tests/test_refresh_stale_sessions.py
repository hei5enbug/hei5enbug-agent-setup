from __future__ import annotations

import json
import os
import threading
import time
from dataclasses import replace
from unittest.mock import patch

import test_orca_plugin_refresh as base
import test_refresh_resume as resume_base
from test_orca_plugin_refresh import FINISHED_TURN, assistant_record, refresh, terminal, turn_end
from test_refresh_busy_sessions import (BACKGROUND_TURN, ESC, HANDLE, PERMISSION, PLACEHOLDER, BusyCase)
from test_refresh_codex_busy import SESSION, CodexCase

import refresh_claims
import refresh_interrupt
import refresh_origin
import refresh_process
import refresh_resume
import refresh_stale
from refresh_core import RefreshError

HOUR = 3600.0


def setUpModule():
    base.setUpModule()


def tearDownModule():
    base.tearDownModule()


def ago(hours: float) -> str:
    return refresh_origin.iso(time.time() - hours * HOUR)


def human(hours: float, kind: str = "human") -> dict:
    return {"type": "user", "timestamp": ago(hours), "origin": {"kind": kind}, "message": {"role": "user", "content": "작업해줘"}}


def codex_prompt(hours: float) -> dict:
    return {"timestamp": ago(hours), "type": "event_msg", "payload": {"type": "user_message"}}


def choices(question: dict) -> list[str]:
    return [option["choice"] for option in question["options"]]


class ClaudeStaleCase(BusyCase):
    """A busy Claude Code session `term_demo-a` with a fake process table, so that an `end` answer can find and watch its process."""

    def setUp(self):
        super().setUp()
        self.procs = resume_base.FakeProcesses()
        self.started = time.time() - HOUR
        self.hang_exit = False
        self.stops = True
        factory = patch.object(refresh_process, "ProcessOs", lambda: replace(self.procs.system(), started_at=lambda pid: self.started))
        factory.start()
        self.addCleanup(factory.stop)
        for module, name, value in ((refresh_interrupt, "INTERRUPT_SECONDS", 0.05), (refresh_resume, "EXIT_TIMEOUT", 0.05),
                                    (refresh_resume, "LATE_EXIT_TIMEOUT", 0.05), (refresh_resume, "POLL", 0)):
            patcher = patch.object(module, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.pid = self.procs.add(HANDLE, resume_base.LAUNCH_ARGS, resume_base.OLD_EXE, resume_base.CONFIG_DIR)
        alive = patch("refresh_handoff.alive", return_value=False)
        alive.start()
        self.addCleanup(alive.stop)

    def stale(self, hours, records=None, **kwargs):
        """The transcript of a session whose turn is in progress and whose last prompt was typed `hours` ago."""
        path = self.running([*FINISHED_TURN, human(hours), assistant_record()] if records is None else records, digest="old")
        fake = self.orca([terminal(HANDLE, "claude")], busy={HANDLE: 10**6}, on_send=self.simulate, **kwargs)
        def escape(orca, handle, text):
            if text == ESC:
                orca.typed[handle] = ""
                if self.stops:
                    self.append(path, turn_end())
        fake.on_keys = escape
        self.path = path
        return fake

    def simulate(self, fake, handle, text):
        if text == "/exit" and not self.hang_exit:
            self.procs.table.pop(self.pid, None)

    def queued(self, result):
        view = result["sessions"][0]
        self.assertEqual(("deferred", "commands_queued"), (view["status"], view["detail"]))
        return view


class StaleQueueTest(ClaudeStaleCase):
    def test_스물다섯_시간_된_바쁜_세션은_대기열에_넣고_end와_keep을_따로_묻는다(self):
        """term_demo-a: 마지막 프롬프트가 25시간 전이고 입력줄이 비어 있으면 명령을 Esc 없이 대기열에 넣고, 갱신이 기다리지 않는 stale_session 질문을 end와 keep으로 25시간과 함께 돌려준다."""
        # Given
        fake = self.stale(25)

        # When
        result = self.apply(fake)

        # Then
        self.queued(result)
        self.assertEqual([(HANDLE, "/reload-plugins"), (HANDLE, "/compact")], fake.sent)
        self.assertNotIn(ESC, [text for _, text in fake.keystrokes])
        self.assertEqual(1, len(result["questions"]))
        question = result["questions"][0]
        self.assertEqual(("stale_session", ["end", "keep"], True), (question["reason"], choices(question), question["stale"]))
        self.assertEqual(25.0, question["last_prompt"]["age_hours"])
        self.assertTrue(all(option["effect"] for option in question["options"]))
        self.assertTrue(result["ok"])

    def test_스물세_시간_된_바쁜_세션은_예전처럼_대기열에_넣고_묻지_않는다(self):
        """term_demo-a: 마지막 프롬프트가 23시간 전이면 명령을 대기열에 넣고 질문은 없다."""
        # Given
        fake = self.stale(23)

        # When
        result = self.apply(fake)

        # Then
        self.queued(result)
        self.assertEqual([], result["questions"])

    def test_다른_세션이_한_시간_전에_보낸_프롬프트는_사람의_사흘_전_프롬프트_뒤라도_오래된_세션이_아니게_한다(self):
        """term_demo-a: 사람의 프롬프트가 3일 전이어도 다른 세션이 1시간 전에 보낸 프롬프트가 마지막이면 대기열에 넣고 묻지 않는다."""
        # Given
        fake = self.stale(0, records=[*FINISHED_TURN, human(72), human(1, kind="peer"), assistant_record()])

        # When
        result = self.apply(fake)

        # Then
        self.queued(result)
        self.assertEqual([], result["questions"])

    def test_하위_에이전트의_최근_기록은_세션의_마지막_프롬프트로_세지_않는다(self):
        """term_demo-a: 마지막 프롬프트가 25시간 전인 세션에서 하위 에이전트가 1시간 전에 쓴 기록은 프롬프트가 아니므로 세션은 오래된 것이고 질문은 그 세션 하나뿐이다."""
        # Given
        sidechain = {**human(1), "isSidechain": True}
        fake = self.stale(0, records=[*FINISHED_TURN, human(25), sidechain, assistant_record()])

        # When
        result = self.apply(fake)

        # Then
        self.assertEqual(["stale_session"], [item["reason"] for item in result["questions"]])

    def test_읽을_수_있는_프롬프트가_없고_프로세스가_이틀_전에_시작했으면_오래된_세션이다(self):
        """term_demo-a: 기록에 프롬프트가 없고 프로세스가 2일 전에 시작했으면 오래된 세션으로 보고 질문을 돌려준다."""
        # Given
        self.started = time.time() - 48 * HOUR
        fake = self.stale(0, records=[assistant_record(), turn_end(), assistant_record()])

        # When
        result = self.apply(fake)

        # Then
        question = result["questions"][0]
        self.assertEqual(("stale_session", "origin_process_start"), (question["reason"], question["last_prompt"]["basis"]))
        self.assertEqual(48.0, question["last_prompt"]["age_hours"])

    def test_이_스킬을_돌리는_세션은_이틀_된_프롬프트로_바빠도_묻지_않고_차례_뒤로_미룬다(self):
        """term_demo-a가 이 스킬을 돌리는 세션이면 마지막 프롬프트가 2일 전이고 바빠도 질문이 없고 queued_after_turn으로 남는다."""
        # Given
        fake = self.stale(48)

        # When
        with patch.dict("os.environ", {"ORCA_TERMINAL_HANDLE": HANDLE}):
            result = self.apply(fake)

        # Then
        self.assertEqual("queued_after_turn", result["sessions"][0]["status"])
        self.assertEqual([], result["questions"])


class StaleReasonTest(ClaudeStaleCase):
    def test_입력줄에_되돌릴_수_없는_글이_있는_오래된_세션은_이유를_지키고_오래됨과_end를_더해_묻는다(self):
        """term_demo-a: 마지막 프롬프트가 25시간 전이고 입력줄에 붙여넣기 자리표시자가 있으면 키를 보내지 않고 input_not_restorable 질문에 25시간과 end를 더해 돌려준다."""
        # Given
        fake = self.stale(25, typed={HANDLE: PLACEHOLDER})

        # When
        result = self.apply(fake)

        # Then
        question = self.assert_asked_stale(result, fake, "input_not_restorable")
        self.assertEqual(25.0, question["last_prompt"]["age_hours"])
        self.assertEqual(PLACEHOLDER, fake.draft(HANDLE))

    def test_권한_대화상자가_열린_오래된_세션은_end의_효과가_Esc가_요청을_거절한다고_알린다(self):
        """term_demo-a: 권한 요청이 열린 25시간 된 세션은 dialog_open 질문에 end를 더하고, end의 효과 문장이 Esc가 열린 요청을 거절한다고 알린다."""
        # Given
        fake = self.stale(25, screens={HANDLE: PERMISSION})

        # When
        result = self.apply(fake)

        # Then
        question = self.assert_asked_stale(result, fake, "dialog_open")
        effect = next(option["effect"] for option in question["options"] if option["choice"] == "end")
        self.assertIn("declines the open prompt", effect)
        self.assertNotIn("background", effect)

    def test_백그라운드_작업이_남을_수_있으면_end의_효과가_종료가_백그라운드_작업을_멈춘다고_알린다(self):
        """term_demo-a: 백그라운드 작업이 남을 수 있는 오래된 세션의 end 효과 문장은 종료가 백그라운드 작업을 멈춘다고 알린다."""
        # Given
        aged = [{**record, "timestamp": ago(25)} if record.get("type") == "user" and isinstance(record["message"]["content"], str) else record
                for record in BACKGROUND_TURN]
        fake = self.stale(0, records=aged, screens={HANDLE: PERMISSION})

        # When
        result = self.apply(fake)

        # Then
        question = result["questions"][0]
        effect = next(option["effect"] for option in question["options"] if option["choice"] == "end")
        self.assertIs(True, question["background"])
        self.assertIn("stops any background task", effect)

    def test_다른_프로세스가_붙든_오래된_세션은_명령을_넣지_못하므로_stale_session으로_네_선택지를_묻는다(self):
        """term_demo-a: 다른 프로세스가 세션을 붙들어 대기열에 넣을 수 없는 25시간 된 세션은 아무것도 보내지 않고 stale_session 질문을 wait, interrupt, end, skip으로 돌려준다."""
        # Given
        fake = self.stale(25)
        refresh_claims.write({HANDLE: {"pid": os.getppid(), "started": None}})

        # When
        result = self.apply(fake)

        # Then
        self.assert_asked_stale(result, fake, "stale_session")

    def assert_asked_stale(self, result, fake, reason):
        self.assertEqual(("awaiting_answer", reason), (result["sessions"][0]["status"], result["sessions"][0]["detail"]))
        self.assertEqual([], fake.sent)
        self.assertEqual([], fake.keystrokes)
        question = result["questions"][0]
        self.assertEqual(1, len(result["questions"]))
        self.assertEqual((reason, ["wait", "interrupt", "end", "skip"], True), (question["reason"], choices(question), question["stale"]))
        return question


class StaleEndTest(ClaudeStaleCase):
    def decide_end(self, fake, run_id, question):
        return self.decide(fake, run_id, f"{question['id']}=end")

    def test_end를_답하면_Esc_한_번_차례_중단_확인_exit_뒤_다시_열지_않고_skipped_ended_by_user로_끝난다(self):
        """term_demo-a: 대기열에 넣은 오래된 세션에 end를 답하면 Esc 한 번, 기록으로 확인한 차례 중단, /exit 순서로 보내고 재개 줄이나 이어서 작업하라는 문장 없이 skipped, ended_by_user로 보고한다."""
        # Given
        fake = self.stale(25)
        run_id = self.save_run()
        question = self.apply(fake, run_id, spawned=None)["questions"][0]
        sent_before = list(fake.sent)

        # When
        result = self.decide_end(fake, run_id, question)

        # Then
        self.assertEqual([ESC], [text for _, text in fake.keystrokes])
        self.assertEqual(["/exit"], [text for _, text in fake.sent[len(sent_before):]])
        self.assertNotIn(self.pid, self.procs.table)
        self.assertEqual([("skipped", "ended_by_user")], [(item["status"], item["detail"]) for item in result["sessions"]])
        self.assertTrue(result["ok"])

    def test_차례가_15초_안에_멈추지_않으면_Esc만_보내고_failed_interrupt_unconfirmed로_끝난다(self):
        """term_demo-a: end를 답했는데 차례가 멈추지 않으면 Esc 하나만 나가고 /exit는 없으며 failed, interrupt_unconfirmed로 보고한다."""
        # Given
        self.stops = False
        fake = self.stale(25)
        run_id = self.save_run()
        question = self.apply(fake, run_id)["questions"][0]
        sent_before = list(fake.sent)

        # When
        result = self.decide_end(fake, run_id, question)

        # Then
        self.assertEqual([ESC], [text for _, text in fake.keystrokes])
        self.assertEqual(sent_before, fake.sent)
        self.assertEqual([("failed", "interrupt_unconfirmed")], [(item["status"], item["detail"]) for item in result["sessions"]])
        self.assertFalse(result["ok"])

    def test_차례는_멈췄지만_프로세스가_끝나지_않으면_Esc와_exit만_보내고_failed_exit_timeout으로_끝난다(self):
        """term_demo-a: 차례가 멈춘 뒤 /exit를 보냈는데 프로세스가 한도까지 남으면 더 보내지 않고 failed, exit_timeout으로 보고한다."""
        # Given
        self.hang_exit = True
        fake = self.stale(25)
        run_id = self.save_run()
        question = self.apply(fake, run_id)["questions"][0]
        sent_before = list(fake.sent)

        # When
        result = self.decide_end(fake, run_id, question)

        # Then
        self.assertEqual([ESC], [text for _, text in fake.keystrokes])
        self.assertEqual(["/exit"], [text for _, text in fake.sent[len(sent_before):]])
        self.assertEqual([("failed", "exit_timeout")], [(item["status"], item["detail"]) for item in result["sessions"]])
        self.assertFalse(result["ok"])

    def test_keep을_답하면_아무것도_바꾸지_않고_대기열의_명령은_그대로_둔다(self):
        """term_demo-a: keep을 답하면 키도 명령도 더 보내지 않고 세션 상태를 그대로 두며 답만 저장한다."""
        # Given
        fake = self.stale(25)
        run_id = self.save_run()
        question = self.apply(fake, run_id)["questions"][0]
        sent_before = (list(fake.sent), list(fake.keystrokes))

        # When
        result = self.decide(fake, run_id, f"{question['id']}=keep")

        # Then
        self.assertEqual(sent_before, (fake.sent, fake.keystrokes))
        self.assertEqual([], result["sessions"])
        self.assertEqual("deferred", refresh.load_run(run_id)["sessions"][HANDLE]["status"])
        self.assertEqual("keep", refresh.load_run(run_id)["questions"][question["id"]]["answer"])
        self.assertTrue(result["ok"])

    def test_대기열_질문은_wait와_skip을_제공하지_않아_거절하고_아무것도_보내지_않는다(self):
        """term_demo-a: end와 keep만 제공한 질문에 wait를 답하면 answer_invalid로 거절하고 아무것도 보내지 않는다."""
        # Given
        fake = self.stale(25)
        run_id = self.save_run()
        question = self.apply(fake, run_id)["questions"][0]
        sent_before = (list(fake.sent), list(fake.keystrokes))

        # When
        with self.assertRaises(RefreshError) as raised:
            self.decide(fake, run_id, f"{question['id']}=wait")

        # Then
        self.assertEqual("answer_invalid", raised.exception.code)
        self.assertEqual(sent_before, (fake.sent, fake.keystrokes))

    def test_도우미가_붙든_세션의_end는_도우미가_한_번_실행하고_종료로_보고한다(self):
        """term_demo-a: 명령을 대기열에 넣어 도우미가 붙든 세션에 end를 답하면 decide는 아무것도 보내지 않고 답을 저장하며, 도우미가 Esc 한 번과 /exit를 보내 skipped, ended_by_user로 끝낸다."""
        # Given
        fake = self.stale(25)
        run_id = self.save_run()
        question = self.apply(fake, run_id, spawned=[])["questions"][0]
        sent_before = list(fake.sent)
        running = threading.Event()
        listed = fake.terminals
        fake.terminals = lambda: running.set() or listed()
        helper = threading.Thread(target=lambda: refresh.command_self_apply(run_id, sleep=lambda seconds: time.sleep(0.01)), daemon=True)

        # When
        with patch("refresh_handoff.alive", return_value=True), patch.object(refresh, "Orca", return_value=fake):
            helper.start()
            running.wait(5)
            answered = self.decide(fake, run_id, f"{question['id']}=end", spawn=lambda run: 4242)
            helper.join(10)

        # Then
        self.assertFalse(helper.is_alive())
        self.assertEqual(("deferred", "answer_saved_for_helper"), (answered["sessions"][0]["status"], answered["sessions"][0]["detail"]))
        self.assertEqual([ESC], [text for _, text in fake.keystrokes])
        self.assertEqual(["/exit"], [text for _, text in fake.sent[len(sent_before):]])
        ended = refresh.command_status(run_id)["sessions"][0]
        self.assertEqual(("skipped", "ended_by_user"), (ended["status"], ended["detail"]))


class QuestionRuleTest(ClaudeStaleCase):
    def test_이미_질문이_있는_세션은_대기열_질문을_다시_만들지_않는다(self):
        """term_demo-a에 이 run의 질문이 이미 있으면 대기열에 넣은 오래된 세션이라도 두 번째 질문을 만들지 않는다."""
        # Given
        state = {"questions": {"q1": {"handle": HANDLE, "reason": "dialog_open", "answer": "wait"}}}
        entry = {"handle": HANDLE, "host": "claude", "status": "deferred", "queued": ["reload"], "stale": True, "queue_transcript": None,
                 "last_prompt": {"age_hours": 25.0}}

        # When
        created = refresh_stale.add_side_questions(state, [entry])

        # Then
        self.assertEqual([], created)
        self.assertEqual(["q1"], list(state["questions"]))


class CodexStaleCase(CodexCase):
    """A busy Codex session in an Orca terminal whose last prompt is old, on a plugin folder the install replaced."""

    hang_exit = False

    def setUp(self):
        super().setUp()
        self.now_shift = 0.0
        patcher = patch.object(refresh_stale, "clock", lambda: time.time() + self.now_shift)
        patcher.start()
        self.addCleanup(patcher.stop)
        for module, name, value in ((refresh_resume, "EXIT_TIMEOUT", 0.05), (refresh_resume, "POLL", 0)):
            patcher = patch.object(module, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def on_send(self, fake, handle, text):
        if text == "/exit" and self.hang_exit:
            self.events.append(("send", text, handle))
            return
        super().on_send(fake, handle, text)

    def stale(self, hours, handle=SESSION):
        self.add_session(handle, tail=None)
        with self.rollouts[handle].open("a") as stream:
            stream.write(json.dumps(codex_prompt(hours)) + "\n")

    def decide(self, *answers):
        with self.orca():
            return refresh.command_decide(self.run_id, list(answers), spawn=lambda run: self.spawned.append(run) or 4242, system=self.system,
                                          sleep=lambda seconds: time.sleep(0.02))

    def helper_shifting(self, hours):
        """The helper, with the clock moved forward by `hours` once its first pass ended."""
        def sleep(seconds):
            self.now_shift = hours * HOUR
            time.sleep(0.02)

        with self.orca():
            refresh.command_self_apply(self.run_id, sleep=sleep, system=self.system)
        return refresh.command_status(self.run_id)

    def asked(self, result):
        self.assertEqual(1, len(result["questions"]))
        return result["questions"][0]


class StaleCodexTest(CodexStaleCase):
    def test_서른_시간_된_바쁜_Codex_세션은_아무것도_보내지_않고_stale_session_질문_하나를_네_선택지로_묻는다(self):
        """term_demo-a: 마지막 프롬프트가 30시간 전인 바쁜 Codex 세션은 apply가 아무것도 보내지 않고 wait, interrupt, end, skip의 stale_session 질문 하나에 30시간을 보여 돌려준다."""
        # Given
        self.stale(30)

        # When
        result = self.apply()

        # Then
        question = self.asked(result)
        self.assertEqual(("stale_session", ["wait", "interrupt", "end", "skip"], 30.0), (question["reason"], choices(question), question["last_prompt"]["age_hours"]))
        self.assertEqual("awaiting_answer", self.view(result)["status"])
        self.assertEqual([], self.events)
        self.assertTrue(result["ok"])

    def test_end를_답하면_Esc_차례_중단_기록_exit_순서로_보내고_재개_줄_없이_skipped_ended_by_user로_끝난다(self):
        """term_demo-a: 교체된 폴더에서 바쁜 오래된 Codex 세션에 end를 답하면 Esc 한 번, 차례 중단 기록, /exit만 보내고 재개 줄은 없으며 skipped, ended_by_user로 보고한다."""
        # Given
        self.stale(30)
        question = self.asked(self.apply())

        # When
        result = self.decide(f"{question['id']}=end")

        # Then
        self.assertEqual([("keys", ESC, SESSION), ("send", "/exit", SESSION)], self.events)
        self.assertNotIn(self.pids[SESSION], self.processes.table)
        self.assertEqual([("skipped", "ended_by_user")], [(item["status"], item["detail"]) for item in result["sessions"]])
        self.assertTrue(result["ok"])

    def test_차례_중단이_기록되지_않으면_Esc만_보내고_failed_interrupt_unconfirmed로_끝난다(self):
        """term_demo-a: end를 답했는데 차례 중단 기록이 15초 안에 없으면 Esc만 보내고 /exit 없이 failed, interrupt_unconfirmed로 보고한다."""
        # Given
        self.aborts = False
        self.stale(30)
        question = self.asked(self.apply())

        # When
        result = self.decide(f"{question['id']}=end")

        # Then
        self.assertEqual([("keys", ESC, SESSION)], self.events)
        self.assertEqual([("failed", "interrupt_unconfirmed")], [(item["status"], item["detail"]) for item in result["sessions"]])
        self.assertFalse(result["ok"])

    def test_exit_뒤에도_프로세스가_남으면_Esc와_exit만_보내고_failed_exit_timeout으로_끝난다(self):
        """term_demo-a: 차례 중단 뒤 /exit를 보냈는데 프로세스가 한도까지 남으면 더 보내지 않고 failed, exit_timeout으로 보고한다."""
        # Given
        self.hang_exit = True
        self.stale(30)
        question = self.asked(self.apply())

        # When
        result = self.decide(f"{question['id']}=end")

        # Then
        self.assertEqual([("keys", ESC, SESSION), ("send", "/exit", SESSION)], self.events)
        self.assertEqual([("failed", "exit_timeout")], [(item["status"], item["detail"]) for item in result["sessions"]])
        self.assertFalse(result["ok"])

    def test_skip을_답하면_skipped_by_user로_끝나고_아무것도_보내지_않는다(self):
        """term_demo-a: stale_session 질문에 skip을 답하면 아무것도 보내지 않고 skipped, skipped_by_user로 끝난다."""
        # Given
        self.stale(30)
        question = self.asked(self.apply())

        # When
        result = self.decide(f"{question['id']}=skip")

        # Then
        self.assertEqual([], self.events)
        self.assertEqual([("skipped", "skipped_by_user")], [(item["status"], item["detail"]) for item in result["sessions"]])

    def test_wait를_답하면_교체된_폴더의_재개를_도우미에_남겨_차례가_끝난_뒤_재개한다(self):
        """term_demo-a: 교체된 폴더의 오래된 Codex 세션에 wait를 답하면 아무것도 보내지 않고 resume을 남긴 deferred로 도우미에 넘기고, 차례가 끝나면 도우미가 재개한다."""
        # Given
        self.stale(30)
        question = self.asked(self.apply())

        # When
        result = self.decide(f"{question['id']}=wait")
        self.append(SESSION, "task_complete")
        status = self.helper()

        # Then
        self.assertEqual(("deferred", ["resume"]), (result["sessions"][0]["status"], result["sessions"][0]["actions"]))
        self.assertEqual(["/exit", "resume"], self.sent())
        self.assertEqual("done", self.view(status)["status"])


class StaleWhileDeferredTest(CodexStaleCase):
    def test_미루는_동안_오래된_세션이_되면_도우미가_질문을_저장하고_status가_돌려주며_decide가_답을_받는다(self):
        """term_demo-a: 23.5시간 된 바쁜 Codex 세션이 apply에서는 resume을 남기고 미뤄지고, 도우미가 도는 동안 24시간을 넘으면 stale_session 질문이 저장돼 status가 돌려주고 decide의 end가 Esc와 /exit로 끝낸다."""
        # Given
        self.stale(23.5)
        applied = self.apply()

        # When
        status = self.helper_shifting(1)
        question = status["questions"][0]
        result = self.decide(f"{question['id']}=end")

        # Then
        self.assertEqual(("deferred", []), (self.view(applied)["status"], applied["questions"]))
        self.assertEqual(("stale_session", ["wait", "interrupt", "end", "skip"], 1), (question["reason"], choices(question), status["unanswered"]))
        self.assertEqual("awaiting_answer", self.view(status)["status"])
        self.assertEqual([("keys", ESC, SESSION), ("send", "/exit", SESSION)], self.events)
        self.assertEqual([("skipped", "ended_by_user")], [(item["status"], item["detail"]) for item in result["sessions"]])

    def test_미루는_동안_묻힌_교체된_폴더_세션은_wait를_답하면_다시_resume을_남기고_넘긴다(self):
        """term_demo-a: 도우미가 질문한 교체된 폴더의 Codex 세션에 wait를 답하면 아무것도 보내지 않고 actions가 resume인 deferred로 다시 도우미에 넘긴다."""
        # Given
        self.stale(23.5)
        self.apply()
        status = self.helper_shifting(1)

        # When
        result = self.decide(f"{status['questions'][0]['id']}=wait")

        # Then
        self.assertEqual([], self.events)
        self.assertEqual(("deferred", ["resume"]), (result["sessions"][0]["status"], result["sessions"][0]["actions"]))

    def test_이미_답한_세션은_도우미가_다시_묻지_않는다(self):
        """term_demo-a가 wait로 답한 뒤에는 도우미가 24시간을 넘겨도 새 질문을 저장하지 않는다."""
        # Given
        self.stale(30)
        question = self.asked(self.apply())
        self.decide(f"{question['id']}=wait")

        # When
        with patch.object(refresh, "FOLLOW_UP_SECONDS", 0.6):
            status = self.helper_shifting(1)

        # Then
        self.assertEqual(1, len(status["questions"]))
