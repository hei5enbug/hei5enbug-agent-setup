from __future__ import annotations

from subprocess import CompletedProcess
from unittest.mock import patch

import pytest

from test_orca_plugin_refresh import refresh
from test_refresh_codex_busy import InstallCase, SESSION, setUpModule, tearDownModule

from refresh_codex_update import UpdateSystem, run_codex_update
import refresh_install


@pytest.mark.parametrize(("before", "after", "exit_status", "status"), [
    ("0.10.0", "0.11.0", 0, "updated"),
    ("0.11.0", "0.11.0", 0, "current"),
    ("0.10.0", "0.10.0", 1, "failed"),
])
def test_codex_update_reports_release_change_and_failure(before, after, exit_status, status):
    """Codex 업데이트를 한 번 실행하고 실행 전후 버전과 결과를 보고한다."""
    # Given
    versions = iter([before, after])
    commands = []

    def run(argv, **kwargs):
        commands.append(argv[1])
        if argv[1] == "--version":
            return CompletedProcess(argv, 0, f"codex-cli {next(versions)}", "")
        return CompletedProcess(argv, exit_status, "", "update failed" if exit_status else "")

    # When
    step = run_codex_update(UpdateSystem(executable=lambda name: name, run=run))

    # Then
    expected = {"status": status, "before": before, "after": after}
    if exit_status:
        expected.update(exit_status=exit_status, detail="update failed")
    assert step == expected
    assert commands == ["--version", "update", "--version"]


def test_missing_codex_skips_cli_update():
    """Codex 실행 파일이 없으면 업데이트 명령을 실행하지 않고 건너뛴 이유를 보고한다."""
    # Given
    def missing(name):
        raise refresh.RefreshError("command_missing", name)

    # When
    step = run_codex_update(UpdateSystem(executable=missing, run=lambda *args, **kw: pytest.fail("CLI ran")))

    # Then
    assert step == {"status": "skipped", "before": None, "after": None, "reason": "codex_missing"}


class CodexUpdateReportTest(InstallCase):
    def test_failed_cli_update_does_not_block_plugin_install(self):
        """Codex CLI 업데이트가 실패해도 경고를 남긴 뒤 플러그인 설치를 마친다."""
        # Given
        self.cli.failing.add(("codex", "update"))

        # When
        result = self.update()

        # Then
        host = result["hosts"]["codex"]
        self.assertTrue(result["ok"])
        self.assertEqual("failed", host["codex_cli"]["status"])
        self.assertIn("codex_update_failed", [warning["code"] for warning in host["warnings"]])
        self.assertIn(["codex", "plugin", "add", refresh.PLUGIN_ID], self.cli.commands)

    def test_install_retry_reuses_completed_cli_update(self):
        """CLI 업데이트 뒤 턴이 시작되면 도우미가 플러그인 설치를 이어가고 CLI 업데이트는 반복하지 않는다."""
        # Given
        self.add_session(SESSION)
        gate = refresh_install.install_gate
        marketplace = ["codex", "plugin", "marketplace", "upgrade", refresh.MARKETPLACE]
        turn_started = False

        def start_turn_after_update(host, **kwargs):
            nonlocal turn_started
            if host == "codex" and not turn_started and marketplace in self.cli.commands:
                self.append(SESSION, "task_started")
                turn_started = True
            return gate(host, **kwargs)

        with patch.object(refresh_install, "install_gate", side_effect=start_turn_after_update):
            deferred = self.update()
        self.decide(f"{self.question(deferred, SESSION)['id']}=wait")
        self.append(SESSION, "task_complete")

        # When
        result = self.helper()

        # Then
        self.assertEqual("current", deferred["hosts"]["codex"]["codex_cli"]["status"])
        self.assertEqual("done", result["codex_install"]["status"])
        self.assertEqual(1, self.cli.commands.count(["codex", "update"]))
