from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import test_orca_plugin_refresh as base
from test_orca_plugin_refresh import FakeCli, refresh

import refresh_core
import refresh_install


def setUpModule():
    base.setUpModule()


def tearDownModule():
    base.tearDownModule()


SCOPE_COMMAND = ["claude", "plugin", "update", refresh.PLUGIN_ID]


class StaleProjectCli(FakeCli):
    """A Claude Code CLI whose project-scope update succeeds without changing the project record."""

    def __call__(self, argv, **kwargs):
        if list(argv)[-2:] == ["--scope", "project"]:
            self.commands.append(list(argv))
            return refresh.subprocess.CompletedProcess(argv, 0, "", "")
        return super().__call__(argv, **kwargs)


class ScopeDriftTest(unittest.TestCase):
    setUp = base.UpdateTest.setUp
    install = base.UpdateTest.install
    plugin_root = base.UpdateTest.plugin_root
    companion = base.UpdateTest.companion
    stage = base.UpdateTest.stage
    stage_companion = base.UpdateTest.stage_companion
    run_with = base.UpdateTest.run_with

    def drift(self, fake, plugin_id, *, ahead):
        """Leave one scope at the new version and the other at the old one, as after a scope update that failed."""
        user = fake.plugins["claude"][plugin_id]
        project = fake.duplicates[plugin_id]
        new = fake.upgrades[("claude", plugin_id)]
        target = user if ahead == "user" else project
        if ahead == "user":
            target.update(version=new["version"], root=new["root"])
        else:
            target.update(version=new["version"], installPath=new["root"])

    def scope_commands(self, fake, plugin_id=refresh.PLUGIN_ID):
        return [command for command in fake.installs() if command[:4] == ["claude", "plugin", "update", plugin_id]]

    def test_버전이_이미_어긋난_사용자와_홈_폴더_프로젝트_기록도_두_범위를_모두_갱신해_맞춘다(self):
        """한 범위만 새 버전인 상태에서 다시 갱신하면 두 범위를 모두 실행해 같은 버전과 설치 경로로 맞춘다."""
        for ahead in ("user", "project"):
            with self.subTest(ahead=ahead):
                # Given
                fake = FakeCli()
                self.stage(fake)
                fake.duplicate(refresh.PLUGIN_ID)
                self.drift(fake, refresh.PLUGIN_ID, ahead=ahead)

                # When
                result = self.run_with(fake, refresh.command_update, [])

                # Then
                claude = result["hosts"]["claude"]
                records = fake.listing("claude")
                self.assertIsNone(claude.get("error"))
                self.assertTrue(result["ok"])
                self.assertEqual([("user", "1.1.0"), ("project", "1.1.0")], [(entry["scope"], entry["version"]) for entry in records])
                self.assertEqual(records[0]["installPath"], records[1]["installPath"])
                self.assertEqual("1.1.0", claude["after_version"])
                self.assertEqual(["claude_home_project_record"], [warning["code"] for warning in claude["warnings"]])
                self.assertEqual([[*SCOPE_COMMAND, "--scope", scope] for scope in ("user", "project")], self.scope_commands(fake))

    def test_버전이_어긋난_동반_플러그인도_not_installed로_건너뛰지_않고_두_범위를_갱신한다(self):
        """사용자와 홈 폴더 프로젝트 기록의 버전이 다른 동반 플러그인도 두 범위를 갱신해 같은 버전으로 맞춘다."""
        # Given
        fake = FakeCli()
        self.stage(fake)
        self.stage_companion(fake, "claude", "dup@mk", "1.0.0", "1.1.0")
        fake.duplicate("dup@mk")
        self.drift(fake, "dup@mk", ahead="user")

        # When
        result = self.run_with(fake, refresh.command_update, ["dup@mk"])

        # Then
        item = result["hosts"]["claude"]["plugins"][0]
        self.assertEqual(("dup@mk", "current", "1.1.0", "1.1.0"), (item["plugin"], item["status"], item["before_version"], item["after_version"]))
        self.assertEqual(["claude_home_project_record"], [warning["code"] for warning in item["warnings"]])
        self.assertEqual({"1.1.0"}, {entry["version"] for entry in fake.listing("claude") if entry["id"] == "dup@mk"})
        self.assertEqual([["claude", "plugin", "update", "dup@mk", "--scope", scope] for scope in ("user", "project")],
                         self.scope_commands(fake, "dup@mk"))

    def test_다른_폴더나_비활성이거나_설치_위치가_다른_기록은_어긋난_쌍으로_보지_않고_명령을_실행하지_않는다(self):
        """실제로 서로 다른 설치인 기록은 버전이 달라도 claude_plugin_missing으로 남고, 범위 업데이트 명령을 실행하지 않는다."""
        cases = {
            "other_folder": {"projectPath": "/home/test/other-project"},
            "disabled": {"enabled": False},
            "install_path": {"installPath": "/home/test/other-install/0.9.0"},
        }
        for name, override in cases.items():
            with self.subTest(case=name):
                # Given
                fake = FakeCli()
                self.stage(fake)
                self.stage_companion(fake, "claude", "dup@mk", "1.0.0", "1.1.0")
                fake.duplicate(refresh.PLUGIN_ID, version="0.9.0", **override)
                fake.duplicate("dup@mk", version="0.9.0", **override)

                # When
                result = self.run_with(fake, refresh.command_update, ["dup@mk"])

                # Then
                claude = result["hosts"]["claude"]
                self.assertEqual("claude_plugin_missing", claude["error"]["code"])
                self.assertEqual([], [command for command in fake.installs() if "--scope" in command])

    def test_두_범위를_갱신한_뒤에도_버전이_다르면_claude_plugin_missing으로_보고한다(self):
        """프로젝트 범위 명령이 성공했는데 기록이 그대로면 두 기록이 맞지 않는 채로 성공 처리하지 않는다."""
        # Given
        fake = StaleProjectCli()
        self.stage(fake)
        fake.duplicate(refresh.PLUGIN_ID)
        self.drift(fake, refresh.PLUGIN_ID, ahead="user")

        # When
        result = self.run_with(fake, refresh.command_update, [])

        # Then
        self.assertFalse(result["ok"])
        self.assertEqual("claude_plugin_missing", result["hosts"]["claude"]["error"]["code"])
        self.assertEqual(2, len(self.scope_commands(fake)))

    def test_설치본_적용은_버전이_어긋난_기록을_합치지_않는다(self):
        """갱신 없이 설치본만 적용할 때는 버전이 다른 기록을 한 설치로 보지 않는다."""
        # Given
        fake = FakeCli()
        self.stage(fake)
        fake.duplicate(refresh.PLUGIN_ID)
        self.drift(fake, refresh.PLUGIN_ID, ahead="user")

        # When
        result = self.run_with(fake, refresh.command_apply_installed, [])

        # Then
        self.assertEqual("claude_plugin_missing", result["hosts"]["claude"]["error"]["code"])


class RelativePathExecutableTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()
        self.home = self.base / "home"
        self.home.mkdir()
        self.log = self.base / "calls.log"
        tool_dir = self.base / "work" / "bin"
        tool_dir.mkdir(parents=True)
        for name in ("qa-tool", "claude"):
            script = tool_dir / name
            script.write_text('#!/bin/sh\nprintf "%s|%s\\n" "$PWD" "$*" >> "$QA_LOG"\n', encoding="utf-8")
            script.chmod(0o755)
        previous = Path.cwd()
        os.chdir(self.base / "work")
        self.addCleanup(os.chdir, previous)
        env = patch.dict(os.environ, {"PATH": "bin", "QA_LOG": str(self.log)})
        env.start()
        self.addCleanup(env.stop)

    def test_상대_PATH로_찾은_실행_파일은_절대_경로로_돌려준다(self):
        """PATH 항목이 상대 경로여도 호출한 폴더 기준 절대 경로를 돌려줘 작업 폴더를 바꿔도 실행된다."""
        # When
        path = refresh_core.executable("qa-tool")
        refresh_core.run([path, "ping"], cwd=self.home)

        # Then
        self.assertTrue(Path(path).is_absolute())
        self.assertEqual([f"{self.home}|ping"], self.log.read_text(encoding="utf-8").splitlines())

    def test_상대_PATH의_Claude도_홈_폴더에서_두_범위를_모두_갱신한다(self):
        """홈 폴더를 작업 폴더로 바꿔 실행하는 사용자와 프로젝트 범위 갱신이 상대 PATH의 CLI로도 시작된다."""
        # Given
        context: dict = {}

        # When
        with patch.object(Path, "home", return_value=self.home):
            refresh_install.install_commands("claude", refresh.PLUGIN_ID, context, home_project_record=True)

        # Then
        lines = self.log.read_text(encoding="utf-8").splitlines()
        self.assertEqual([f"{self.home}|plugin update {refresh.PLUGIN_ID} --scope {scope}" for scope in ("user", "project")], lines[-2:])


if __name__ == "__main__":
    unittest.main()
