from __future__ import annotations

import json
import shlex
from dataclasses import replace
from unittest.mock import patch

from test_refresh_codex_busy import CodexCase, OTHER, SESSION, setUpModule, tearDownModule
from test_orca_plugin_refresh import refresh

import refresh_resume


class CodexResumeTest(CodexCase):
    def setUp(self):
        super().setUp()
        self.add_session(SESSION)

    def test_codex_resume_before_marker_is_written(self):
        """재개한 Codex가 입력줄을 표시하면 새 표식이 없어도 재개 성공으로 보고한다."""
        # Given
        marker = refresh.read_marker(SESSION)
        with patch.object(self, "write_codex_marker"):
            # When
            result = refresh_resume.run_resume(self.run_id, [SESSION], self.fake, self.system, lambda seconds: None)

        # Then
        self.assertEqual(("done", "resumed"), (result["sessions"][0]["status"], result["sessions"][0]["detail"]))
        self.assertEqual("instructions_load_on_next_turn", result["sessions"][0]["note"])
        self.assertEqual(marker, refresh.read_marker(SESSION))

    def test_codex_resume_launch_disables_startup_update_check(self):
        """Codex 재개 명령은 시작할 때 업데이트 확인을 끈다."""
        # Given
        # When
        self.apply()

        # Then
        sent = shlex.split(self.fake.sent[-1][1])
        self.assertIn("-c", sent)
        self.assertEqual("check_for_update_on_startup=false", sent[sent.index("-c") + 1])

    def test_codex_resume_leaves_update_prompt_untouched(self):
        """재개 뒤 업데이트 선택지가 나오면 실패 이유를 보고하고 키를 보내지 않는다."""
        # Given
        def update_prompt(fake, handle, line):
            self.on_send(fake, handle, line)
            if " resume " in line:
                fake.screens[handle] = ["Update available", "1. Update now", "2. Skip", "3. Skip until next version"]

        self.fake.on_send = update_prompt

        # When
        result = refresh_resume.run_resume(self.run_id, [SESSION], self.fake, self.system, lambda seconds: None)

        # Then
        view = result["sessions"][0]
        self.assertEqual(("failed", "codex_update_prompt"), (view["status"], view["detail"]))
        self.assertEqual(["/exit", "resume"], self.sent())
        self.assertFalse([event for event in self.events if event[0] == "keys"])

    def test_codex_resume_rejects_missing_process_wrong_thread_and_wrong_home(self):
        """재개한 프로세스가 없거나 대화 ID 또는 CODEX_HOME이 다르면 각각의 실패 이유를 보고한다."""
        for problem, detail in (("process", "resumed_process_missing"), ("thread", "resume_session_mismatch"),
                                ("home", "config_dir_mismatch"), ("input", "resume_input_unconfirmed")):
            with self.subTest(problem=problem):
                # Given
                handle = f"term_demo-{problem}"
                self.add_session(handle)

                def wrong_resume(fake, handle, line):
                    self.on_send(fake, handle, line)
                    if " resume " not in line:
                        return
                    pid = self.pids[handle]
                    if problem == "process":
                        self.processes.table.pop(pid)
                    elif problem == "thread":
                        self.processes.table[pid]["argv"][2] = "00000000-2222-3333-4444-555555555555"
                    elif problem == "home":
                        self.processes.table[pid]["env"]["CODEX_HOME"] = "/tmp/another-profile"
                    else:
                        fake.screens[handle] = ["Waiting for startup"]

                self.fake.on_send = wrong_resume

                # When
                result = refresh_resume.run_resume(self.run_id, [handle], self.fake, self.system, lambda seconds: None)

                # Then
                view = result["sessions"][0]
                self.assertEqual(("failed", detail), (view["status"], view["detail"]))

    def test_codex_resume_keeps_other_config_and_replaces_existing_startup_update_override(self):
        """기존 업데이트 설정을 한 번만 끄고 다른 설정은 재개 명령에 유지한다."""
        # Given
        self.processes.help_text += "  -c, --config <key=value>\n"
        self.processes.table[self.pids[SESSION]]["argv"].extend(
            ["--config=check_for_update_on_startup=true", "-c", 'model_reasoning_effort="high"']
        )

        # When
        self.apply()

        # Then
        sent = shlex.split(self.fake.sent[-1][1])
        self.assertEqual(["check_for_update_on_startup=false"], [arg for arg in sent if "check_for_update_on_startup" in arg])
        self.assertIn('model_reasoning_effort="high"', sent)

    def test_outdated_codex_cli_resumes_idle_session_and_defers_busy_session(self):
        """플러그인 폴더가 그대로여도 오래된 CLI를 쓰는 유휴 세션은 재개하고 진행 중인 세션에는 입력을 보내지 않는다."""
        # Given
        self.add_session(OTHER, tail=None)
        self.system = replace(self.system, version_text=lambda path: "codex-cli 0.200.0")
        self.processes.table[self.pids[OTHER]]["exe"] = "/tmp/codex/0.199.0/codex"
        records = self.rollouts[SESSION].read_text().splitlines()
        metadata = json.loads(records[0])
        metadata["payload"]["cli_version"] = "0.199.0"
        self.rollouts[SESSION].write_text("\n".join([json.dumps(metadata), *records[1:]]) + "\n")
        state = refresh.load_run(self.run_id)
        state["hosts"]["codex"]["installed_at"] = 50.0
        refresh.save_json(refresh.run_path(self.run_id), state)

        # When
        result = self.apply()

        # Then
        resumed = self.view(result, SESSION)
        deferred = self.view(result, OTHER)
        self.assertEqual(("done", "resumed"), (resumed["status"], resumed["detail"]))
        self.assertEqual(("deferred", ["resume"]), (deferred["status"], deferred["actions"]))
        self.assertEqual(["/exit", "resume"], self.sent(SESSION))
        self.assertEqual([], self.sent(OTHER))

    def test_first_turn_marker_does_not_reopen_confirmed_resume(self):
        """재개가 확인된 뒤 첫 턴에 새 표식이 기록되어도 다시 재개하지 않는다."""
        # Given
        with patch.object(self, "write_codex_marker"):
            self.apply()
        self.write_codex_marker(SESSION, "resume")

        # When
        result = self.apply()

        # Then
        self.assertEqual("done", self.view(result)["status"])
        self.assertEqual("resume", refresh.read_marker(SESSION)["source"])
        self.assertEqual(["/exit", "resume"], self.sent())

