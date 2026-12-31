from __future__ import annotations

import os
import shutil
import time
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from test_orca_plugin_refresh import refresh
from test_refresh_codex_busy import INSTALL_MARKER, NEW_VERSION, OLD_VERSION, SESSION, InstallCase, LoggedCli, setUpModule, tearDownModule  # noqa: F401

import refresh_follow
import refresh_install

DEMO = "demo@example"
WARNING = "codex_install_unlisted"
REAL_INSTALL_CURRENT = refresh_follow.install_current


class ReplacingCli(LoggedCli):
    """A fake Codex CLI whose `plugin add` replaces the version folder on disk, and whose commands can fail afterwards."""

    def __init__(self, events):
        super().__init__(events)
        self.pending: dict[str, tuple[Path, Path, Path]] = {}
        self.add_times_out: set[str] = set()
        self.lists_time_out: set[str] = set()
        self.disabled_after: set[str] = set()
        self.keeps_folder = False
        self.added: set[str] = set()

    def stage_folder(self, plugin_id: str, old: Path, new: Path) -> None:
        """Keep the new version outside the cache until `plugin add` puts it in place of the old one."""
        waiting = new.parents[4] / "waiting" / plugin_id
        waiting.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(new, waiting)
        self.pending[plugin_id] = (old, waiting, new)

    def __call__(self, argv, **kwargs):
        argv = list(argv)
        timeout = refresh.RefreshError("command_timeout", f"codex {' '.join(argv[1:3])} did not finish in 180 seconds.")
        if argv[:3] == ["codex", "plugin", "list"]:
            plugin_id = next((name for name in self.added if name.endswith(f"@{argv[-1]}")), None)
            if plugin_id in self.lists_time_out:
                raise timeout
        result = super().__call__(argv, **kwargs)
        if argv[:3] == ["codex", "plugin", "add"]:
            plugin_id = argv[3]
            self.added.add(plugin_id)
            if plugin_id in self.pending and not self.keeps_folder:
                old, waiting, new = self.pending.pop(plugin_id)
                shutil.rmtree(old)
                shutil.move(waiting, new)
                (new / INSTALL_MARKER).write_text("{}")
            if plugin_id in self.disabled_after:
                self.plugins["codex"][plugin_id]["enabled"] = False
            if plugin_id in self.add_times_out:
                raise timeout
        return result


class SettleCase(InstallCase):
    def setUp(self):
        super().setUp()
        self.cli = ReplacingCli(self.events)
        self.stage(self.cli)
        self.new_root = self.root(NEW_VERSION)
        (self.new_root / INSTALL_MARKER).unlink(missing_ok=True)
        self.cli.stage_folder(refresh.PLUGIN_ID, self.root(OLD_VERSION), self.new_root)
        self.system = replace(self.system, started_at=lambda pid: self.started.get(pid, 100.0))
        self.started: dict[int, float] = {}
        self.also: list[str] = []

    def root(self, version):
        return self.plugin_root("codex", refresh.PLUGIN, refresh.MARKETPLACE, version)

    def update(self):
        with self.commands():
            result = refresh.command_update(self.also)
        self.run_id = result["run_id"]
        return result

    def on_send(self, fake, handle, text):
        super().on_send(fake, handle, text)
        if " resume " in text:
            self.started[self.pids[handle]] = time.time() + 60

    def job_result(self):
        """The run after a job answered `wait` whose session ends its turn before the helper starts."""
        self.add_session(SESSION, tail=None)
        update = self.update()
        with patch.object(refresh, "FOLLOW_UP_SECONDS", 5.0), patch.object(refresh, "SELF_WAIT_SECONDS", 5.0):
            self.decide(f"{update['questions'][0]['id']}=wait")
            self.append(SESSION, "task_complete")
            return self.helper()

    def warnings(self, entry):
        return [item["code"] for item in entry["warnings"]]


class FailedStepAfterInstallTest(SettleCase):
    def test_설치_뒤_목록이_시간을_넘겨도_디스크의_새_폴더를_확인해_세션을_재개한다(self):
        # given
        self.cli.lists_time_out = {refresh.PLUGIN_ID}
        # when
        result = self.job_result()
        # then
        codex = result["hosts"]["codex"]
        self.assertEqual("done", result["codex_install"]["status"])
        self.assertNotIn("error", codex)
        self.assertEqual((OLD_VERSION, NEW_VERSION), (codex["before_version"], codex["after_version"]))
        self.assertIn(WARNING, self.warnings(codex))
        self.assertIn("codex plugin list", next(item["message"] for item in codex["warnings"] if item["code"] == WARNING))
        self.assertEqual(["/exit", "resume"], self.sent(SESSION))

    def test_설치_명령이_폴더를_바꾼_뒤_시간을_넘겨도_세션을_재개한다(self):
        # given
        self.cli.add_times_out = {refresh.PLUGIN_ID}
        # when
        result = self.job_result()
        # then
        self.assertEqual("done", result["codex_install"]["status"])
        self.assertIn(WARNING, self.warnings(result["hosts"]["codex"]))
        self.assertEqual(["/exit", "resume"], self.sent(SESSION))

    def test_동반_플러그인의_목록이_시간을_넘겨도_설치_시각을_남겨_세션을_재개한다(self):
        # given
        self.cli.pending.pop(refresh.PLUGIN_ID)
        self.cli.upgrades.pop(("codex", refresh.PLUGIN_ID))
        old, new = (self.companion("codex", "demo", "example", version) for version in (OLD_VERSION, NEW_VERSION))
        self.cli.add("codex", DEMO, OLD_VERSION, old)
        self.cli.upgrade("codex", DEMO, NEW_VERSION, new)
        self.cli.stage_folder(DEMO, old, new)
        self.cli.lists_time_out = {DEMO}
        self.also = [DEMO]
        # when
        result = self.job_result()
        # then
        demo = result["hosts"]["codex"]["plugins"][0]
        self.assertEqual(("updated", OLD_VERSION, NEW_VERSION), (demo["status"], demo["before_version"], demo["after_version"]))
        self.assertIn(WARNING, self.warnings(demo))
        self.assertEqual("done", result["codex_install"]["status"])
        self.assertEqual(["/exit", "resume"], self.sent(SESSION))

    def test_목록이_계속_실패해도_바쁜_세션은_차례가_끝난_뒤_재개한다(self):
        # given
        self.cli.lists_time_out = {refresh.PLUGIN_ID}
        apply_sessions = refresh.apply_codex_sessions

        def start_turn_then_apply(*args, **kwargs):
            self.append(SESSION, "task_started")
            self.after(0.3, lambda: self.append(SESSION, "task_complete"))
            return apply_sessions(*args, **kwargs)

        # when
        with patch.object(refresh, "apply_codex_sessions", side_effect=start_turn_then_apply), patch.object(
                refresh, "DEFAULT_APPLY_SECONDS", 0.05), patch.object(refresh_follow, "install_current", REAL_INSTALL_CURRENT), patch.object(
                refresh, "spawn_self_apply", return_value=4242):
            result = self.job_result()
        # then
        self.assertEqual("done", self.view(result)["status"])
        self.assertEqual(["/exit", "resume"], self.sent(SESSION))


class FailureStaysTest(SettleCase):
    def assert_failed(self, result, code):
        self.assertEqual("failed", result["codex_install"]["status"])
        self.assertEqual(code, result["hosts"]["codex"]["error"]["code"])
        self.assertEqual([], self.sent())

    def test_폴더가_그대로면_실패로_남기고_세션에_아무것도_보내지_않는다(self):
        # given
        self.cli.keeps_folder = True
        self.cli.lists_time_out = {refresh.PLUGIN_ID}
        # when
        result = self.job_result()
        # then
        self.assert_failed(result, "command_timeout")

    def test_새_폴더에_필수_훅_파일이_없으면_실패로_남긴다(self):
        # given
        waiting = self.cli.pending[refresh.PLUGIN_ID][1]
        (waiting / refresh.REQUIRED_HOOK_TARGETS["codex"][0]).unlink()
        self.cli.lists_time_out = {refresh.PLUGIN_ID}
        # when
        result = self.job_result()
        # then
        self.assert_failed(result, "plugin_hook_target_missing")

    def test_목록이_꺼진_플러그인이라고_답하면_실패로_남긴다(self):
        # given
        self.cli.disabled_after = {refresh.PLUGIN_ID}
        # when
        result = self.job_result()
        # then
        self.assert_failed(result, "codex_plugin_missing")


class ClosedSessionTest(InstallCase):
    """A session answered `wait` whose rollout never records the end of its turn."""

    def waited(self, last_write_seconds, held):
        self.add_session(SESSION, tail=None)
        update = self.update()
        path = self.rollouts[SESSION]
        stamp = time.time() - last_write_seconds
        os.utime(path, (stamp, stamp))
        holders = held if held is None else {os.path.realpath(path): [101]} if held else {}
        with patch.object(refresh, "FOLLOW_UP_SECONDS", 0.5), patch.object(refresh_install, "held_rollouts", return_value=holders):
            self.decide(f"{update['questions'][0]['id']}=wait")
            return self.helper()

    def test_프로세스가_없고_31분_전에_멈춘_세션은_그만_기다리고_설치한다(self):
        # when
        result = self.waited(31 * 60, held=False)
        # then
        self.assertEqual("done", result["codex_install"]["status"])
        self.assertIn(["codex", "plugin", "add", refresh.PLUGIN_ID], self.cli.codex_installs())

    def test_방금까지_기록했거나_프로세스가_파일을_열고_있거나_알_수_없으면_계속_기다린다(self):
        for name, seconds, held in (("recent", 60, False), ("held", 31 * 60, True), ("unknown", 31 * 60, None)):
            with self.subTest(name):
                # given
                self.fake.list, self.rollouts = [], {}
                # when
                result = self.waited(seconds, held)
                # then
                self.assertEqual("not_idle_before_deadline", result["codex_install"]["status"])
                self.assertEqual([], self.cli.codex_installs())

    def test_실행_중인_Codex의_열린_파일을_읽지_못하면_어떤_파일이_열렸는지_모른다고_본다(self):
        # given
        self.add_session(SESSION)
        system = replace(self.system, open_files=lambda pid: [])
        # when
        with patch.object(refresh_install.processes, "ProcessOs", lambda: system):
            unread = refresh_install.held_rollouts(all_profiles=True, strict=True)
            lenient = refresh_install.held_rollouts(all_profiles=True)
        # then
        self.assertIsNone(unread)
        self.assertEqual({}, lenient)

    def test_실행_중인_Codex_프로세스의_인자를_읽지_못해도_모른다고_본다(self):
        # given
        self.add_session(SESSION)
        system = replace(self.system, read_args=lambda pid: None)
        # when
        with patch.object(refresh_install.processes, "ProcessOs", lambda: system):
            unread = refresh_install.held_rollouts(all_profiles=True, strict=True)
            lenient = refresh_install.held_rollouts(all_profiles=True)
        # then
        self.assertIsNone(unread)
        self.assertEqual({}, lenient)
