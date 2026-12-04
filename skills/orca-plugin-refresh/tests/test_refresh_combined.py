from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pytest

SKILL = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("orca_plugin_refresh_combined_under_test", SKILL / "scripts" / "orca_plugin_refresh.py")
refresh = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(refresh)

RUN_ID = "b" * 32
UPDATED = {"ok": True, "run_id": RUN_ID, "script": "/p/orca_plugin_refresh.py",
           "hosts": {"claude": {"before_version": "1.0.0", "after_version": "1.1.0", "plugins": []},
                     "codex": {"error": {"code": "plugin_not_installed", "message": "not installed"}}}}
ALL_FAILED = {"ok": False, "run_id": RUN_ID, "script": "/p/orca_plugin_refresh.py",
              "hosts": {"claude": {"error": {"code": "command_failed", "message": "x"}},
                        "codex": {"error": {"code": "update_deferred_active_session", "message": "y"}}}}
APPLIED = {"ok": True, "run_id": RUN_ID, "summary": {"done": 1}, "sessions": [{"terminal": "term_demo-a", "status": "done"}]}
SKIPPED = {"ok": False, "run_id": RUN_ID, "summary": {"skipped": 1}, "sessions": [{"terminal": "term_demo-a", "status": "skipped"}]}
ORPHANS = {"ok": True, "run_id": RUN_ID, "orphans": [], "recommended": []}


class Calls:
    """Patches the three steps of a refresh run and records which ran, with their arguments."""

    def __init__(self, update=UPDATED, applied=APPLIED, installed=None):
        self.log: list[tuple] = []
        self.update, self.applied, self.installed = update, applied, installed or update

    def step(self, name, result):
        def run(*args, **kwargs):
            self.log.append((name, args, kwargs))
            if isinstance(result, Exception):
                raise result
            if name in {"update", "apply-installed"}:
                refresh.save_json(refresh.run_path(RUN_ID), {"run_id": RUN_ID})
            return result
        return run

    def __enter__(self):
        self.temp = tempfile.TemporaryDirectory()
        self.patches = [
            patch.dict(os.environ, {"XDG_STATE_HOME": self.temp.name}),
            patch.object(refresh, "command_update", side_effect=self.step("update", self.update)),
            patch.object(refresh, "command_apply_installed", side_effect=self.step("apply-installed", self.installed)),
            patch.object(refresh, "command_apply", side_effect=self.step("apply", self.applied)),
            patch.object(refresh, "run_orphans", side_effect=self.step("orphans", ORPHANS)),
        ]
        for item in self.patches:
            item.start()
        return self

    def __exit__(self, *exc):
        for item in self.patches:
            item.stop()
        self.temp.cleanup()

    @property
    def names(self):
        return [entry[0] for entry in self.log]


def run_main(*argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = refresh.main(list(argv))
    return code, json.loads(out.getvalue())


class RefreshCommandTest(unittest.TestCase):
    def test_업데이트가_성공하면_같은_run_id로_apply와_orphans를_돌리고_세_결과를_한_객체에_담는다(self):
        """term_demo-a: 한 호스트라도 오류가 없으면 refresh는 반환된 run id로 apply와 orphans를 이어 돌려 update, apply, orphans를 모두 내고 종료 코드 0이다."""
        # Given
        with Calls() as calls:
            # When
            code, output = run_main("refresh", "--also", "demo@market", "--compact", "never", "--json")

        # Then
        self.assertEqual(["update", "apply", "orphans"], calls.names)
        self.assertEqual((["demo@market"],), calls.log[0][1])
        self.assertEqual((RUN_ID, "never", [], 20), calls.log[1][1])
        self.assertEqual((RUN_ID,), calls.log[2][1])
        self.assertEqual({"ok", "update", "apply", "orphans", "questions"}, set(output))
        self.assertEqual((0, True), (code, output["ok"]))

    def test_모든_호스트가_오류면_apply와_orphans를_돌리지_않고_update_결과만_내며_종료_코드_2다(self):
        """모든 호스트에 이 플러그인 오류가 있으면 refresh는 apply도 orphans도 돌리지 않고 update 결과만 낸다."""
        # Given
        with Calls(update=ALL_FAILED) as calls:
            # When
            code, output = run_main("refresh", "--json")

        # Then
        self.assertEqual(["update"], calls.names)
        self.assertEqual({"ok", "update"}, set(output))
        self.assertEqual(2, code)

    def test_apply가_세션을_건너뛰어도_orphans는_돌리고_종료_코드_2다(self):
        """term_demo-a: apply가 세션을 skipped로 남겨도 orphans는 돌고 전체 ok는 false이며 종료 코드는 2다."""
        # Given
        with Calls(applied=SKIPPED) as calls:
            # When
            code, output = run_main("refresh", "--json")

        # Then
        self.assertEqual(["update", "apply", "orphans"], calls.names)
        self.assertEqual(SKIPPED, output["apply"])
        self.assertEqual((2, False), (code, output["ok"]))

    def test_apply가_오류를_내도_그_오류를_apply_칸에_담고_orphans를_돌린다(self):
        """다른 실행이 보내는 중이라 apply가 already_running 오류를 내도 refresh는 오류를 apply 칸에 담고 orphans를 돌린다."""
        # Given
        failure = refresh.RefreshError("already_running", "another run is sending")
        with Calls(applied=failure) as calls:
            # When
            code, output = run_main("refresh", "--json")

        # Then
        self.assertEqual(["update", "apply", "orphans"], calls.names)
        self.assertEqual({"ok": False, "error": {"code": "already_running", "message": "another run is sending"}}, output["apply"])
        self.assertEqual(2, code)

    def test_installed는_apply_installed를_돌리고_마켓과_설치_명령을_부르지_않는다(self):
        """--installed는 command_apply_installed만 시작점으로 쓰고 command_update(마켓플레이스와 설치 명령)는 부르지 않는다."""
        # Given
        with Calls() as calls:
            # When
            code, output = run_main("refresh", "--installed", "--json")

        # Then
        self.assertEqual(["apply-installed", "apply", "orphans"], calls.names)
        self.assertEqual((0, RUN_ID), (code, output["update"]["run_id"]))


class SkillStepsTest(unittest.TestCase):
    def test_SKILL은_첫_단계에서_refresh를_부르고_보통_실행에서_apply와_orphans를_손으로_돌리라고_하지_않는다(self):
        """SKILL.md 1단계는 refresh를 이름으로 부르고, 어떤 단계도 모델에게 apply나 orphans 명령을 따로 돌리라고 하지 않는다."""
        # Given
        text = (SKILL / "SKILL.md").read_text(encoding="utf-8")
        steps = dict(re.findall(r"^(\d)\. \*\*.*?\*\*(.*?)(?=^\d\. \*\*|^`--compact`)", text, re.S | re.M))

        # When
        by_hand = [number for number, body in steps.items() if re.search(r"run `python3 <script> (apply|orphans) ", body)]

        # Then
        self.assertIn("refresh", steps["1"].split("python3 <script>")[1][:30])
        self.assertEqual([], by_hand)

    def test_update_보고에는_스크립트_버전과_경고를_담는다(self):
        """스킬은 새 스크립트를 선택할 때 두 버전을 알리고 스크립트 경고가 있으면 이유를 알리도록 안내한다."""
        # Given
        text = (SKILL / "SKILL.md").read_text(encoding="utf-8")

        # When
        report_step = text.split("2. **Handle the update result.**", 1)[1].split("3. **Apply to the sessions.**", 1)[0]

        # Then
        self.assertIn("`script_switch`", report_step)
        self.assertIn("`running_version`", report_step)
        self.assertIn("`installed_version`", report_step)
        self.assertIn("`script_warning`", report_step)


DEMO_SCRIPT = '''
import json
import os
import sys
from pathlib import Path

class RefreshError(Exception):
    pass

def command_apply(run_id, mode, only, seconds):
    with Path(os.environ["XDG_STATE_HOME"], "actions").open("a") as actions:
        actions.write(VERSION + "\\n")
    if ACTION_EXIT:
        raise SystemExit(ACTION_EXIT)
    if RESUME:
        sys.path.insert(0, TESTS)
        from test_refresh_combined import fixture_resume
        return fixture_resume(True)
    return {"ok": True, "run_id": run_id, "version": VERSION}

def run_orphans(run_id):
    return {"ok": True, "run_id": run_id, "version": VERSION}

def spawn_self_apply(run_id):
    return 4242

def hand_codex_job(run_id, spawn):
    pid = spawn(run_id)
    state = next(Path(os.environ["XDG_STATE_HOME"]).glob("*/orca-plugin-refresh/runs/" + run_id + ".json"))
    saved = json.loads(state.read_text())
    saved["helper"] = {"pid": pid, "script": __file__}
    state.write_text(json.dumps(saved))

if __name__ == "__main__":
    print(json.dumps({"version": VERSION, "run_id": sys.argv[3]}))
'''


def fixture_resume(reads_screen):
    from test_refresh_resume import HANDLE, OutdatedResumeTest, refresh as resume_script

    case = OutdatedResumeTest()
    case.setUp()
    draft = case.fake.draft

    def screen_draft(handle):
        if case.pid not in case.processes.table or handle != HANDLE:
            return draft(handle)
        if not reads_screen:
            return None
        with patch.dict(os.environ, {"ORCA_CLI_COMMAND": "orca"}):
            orca = refresh.Orca()
        with patch.object(orca, "call", return_value={"terminal": {"source": "screen", "tail": case.fake.screens[HANDLE]}}):
            return orca.draft(handle)

    case.fake.screens[HANDLE] = ["\u2500" * 35, "\u276f ", "\u2500" * 35]
    case.fake.draft = screen_draft
    try:
        with patch.object(resume_script, "Orca", return_value=case.fake):
            return resume_script.command_apply(case.run_id, "never", [], 0, spawn=lambda _: 1, sleep=lambda _: None)
    finally:
        case.doCleanups()


@pytest.fixture
def seeded_refresh(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    for name in ("CLAUDECODE", "CODEX_THREAD_ID", "CODEX_SESSION_ID", "ORCA_TERMINAL_HANDLE"):
        monkeypatch.delenv(name, raising=False)

    def seed(host="claude", running="2.0.0", claude="2.0.1", codex="2.0.2", failure=None, removed=False, deferred=False,
             resume=False, invalid=False):
        if host == "claude":
            monkeypatch.setenv("CLAUDECODE", "1")
        elif host == "codex":
            monkeypatch.setenv("CODEX_THREAD_ID", "demo-thread")

        def stage(kind, version):
            root = tmp_path / kind / version
            script = root / "skills/orca-plugin-refresh/scripts/orca_plugin_refresh.py"
            script.parent.mkdir(parents=True)
            for manifest_host in ("claude", "codex"):
                manifest = root / f".{manifest_host}-plugin/plugin.json"
                manifest.parent.mkdir()
                manifest.write_text(json.dumps({"name": refresh.PLUGIN, "version": version}))
            source = (f"VERSION = {version!r}\nACTION_EXIT = {9 if failure == 'action' else 0}\n"
                      f"RESUME = {resume!r}\nTESTS = {str(Path(__file__).parent)!r}\n" + DEMO_SCRIPT)
            if kind == host and failure in {"startup", "missing"}:
                if failure == "missing":
                    return root, script
                source = "raise ImportError('fixture startup error')\n"
            script.write_text(source)
            return root, script

        root, current = stage("loaded", running)
        monkeypatch.setattr(refresh, "__file__", str(current))
        monkeypatch.setattr(refresh, "PLUGIN_ROOT", root)
        installations, paths = {}, {}
        for kind, version in (("claude", claude), ("codex", codex)):
            if version is not None:
                installed, paths[kind] = stage(kind, version)
                installations[kind] = {"version": version, "root": str(installed)}

        def installed(kind):
            if kind not in installations:
                raise refresh.RefreshError(f"{kind}_root_missing", f"The installed {kind} plugin directory is unavailable.")
            return installations[kind]

        def host_update(kind, ids):
            if removed:
                current.unlink(missing_ok=True)
            try:
                install = installed(kind)
            except refresh.RefreshError as error:
                return {**refresh.host_failure(error), "plugins": []}, None
            if kind == host and invalid:
                error = refresh.RefreshError("plugin_manifest_mismatch", "The installed demo manifest did not validate.")
                return {**refresh.host_failure(error), "plugins": []}, None
            if kind == "codex" and deferred:
                error = refresh.RefreshError("codex_turn_in_progress", "A demo turn is in progress.", {"root": install["root"]})
                return {**refresh.host_failure(error), "plugins": []}, error
            return {"root": install["root"], "previous_root": install["root"], "before_version": install["version"],
                    "after_version": install["version"], "plugins": []}, None

        def apply(run_id, *args):
            if resume:
                return fixture_resume(False)
            with (tmp_path / "actions").open("a") as actions:
                actions.write(running + "\n")
            return {"ok": True, "run_id": run_id, "version": running}

        monkeypatch.setattr(refresh, "update_host_entry", host_update)
        monkeypatch.setattr(refresh.installs, "installed", installed)
        monkeypatch.setattr(refresh.installs, "validate_install", lambda *args: {"digest": "demo"})
        monkeypatch.setattr(refresh, "validate_install", lambda *args: {"digest": "demo"})
        monkeypatch.setattr(refresh, "run_claude_update", lambda: {"status": "skipped"})
        monkeypatch.setattr(refresh, "companion_ids", lambda _: ([], {}))
        monkeypatch.setattr(refresh, "command_apply", apply)
        monkeypatch.setattr(refresh, "run_orphans", lambda run_id: {"ok": True, "run_id": run_id, "version": running})
        monkeypatch.setattr(refresh, "hand_codex_job", lambda *_: None)
        if deferred:
            monkeypatch.setattr(refresh, "codex_questions", lambda _: ([], [{"rollouts": [], "note": "auto_wait"}]))
        return current, paths, tmp_path / "actions"

    return seed


@pytest.mark.parametrize("flags", [(), ("--installed",)], ids=["plain", "installed"])
def test_refresh_uses_newer_caller_script(seeded_refresh, flags):
    """설치 모드와 관계없이 새 스크립트가 적용과 고아 확인을 실행하고 같은 실행의 상태를 읽는다."""
    # Given
    _, paths, actions = seeded_refresh()

    # When
    code, result = run_main("refresh", *flags, "--compact", "never", "--json")
    run_id = result["update"]["run_id"]
    status_args = shlex.split(refresh.status_command(run_id, result["update"]["script"]))
    status = subprocess.run([sys.executable, *status_args[2:]], capture_output=True, text=True, check=True)

    # Then
    assert code == 0
    assert result["update"]["script"] == str(paths["claude"])
    assert refresh.load_run(run_id)["script"] == str(paths["claude"])
    assert result["update"]["script_switch"] == {"running_version": "2.0.0", "installed_version": "2.0.1"}
    assert result["apply"]["version"] == result["orphans"]["version"] == "2.0.1"
    assert json.loads(status.stdout) == {"version": "2.0.1", "run_id": run_id}
    assert actions.read_text() == "2.0.1\n"


@pytest.mark.parametrize("running", ["2.0.1", "2.0.3"])
def test_refresh_keeps_equal_or_newer_running_script(seeded_refresh, running):
    """실행 중인 버전이 같거나 높으면 기존 스크립트를 그대로 쓴다."""
    # Given
    current, _, _ = seeded_refresh(running=running)

    # When
    code, result = run_main("refresh", "--installed", "--json")

    # Then
    assert code == 0
    assert result["update"]["script"] == str(current)
    assert "script_switch" not in result["update"] and "script_warning" not in result["update"]
    assert result["apply"]["version"] == running


@pytest.mark.parametrize("host,version", [("claude", "3.0.1"), ("codex", "3.0.2")])
def test_refresh_selects_the_callers_host(seeded_refresh, host, version):
    """두 호스트의 설치 버전이 달라도 호출한 호스트의 스크립트를 쓴다."""
    # Given
    _, paths, _ = seeded_refresh(host=host, claude="3.0.1", codex="3.0.2")

    # When
    _, result = run_main("refresh", "--json")

    # Then
    assert result["update"]["script"] == str(paths[host])
    assert result["apply"]["version"] == version


@pytest.mark.parametrize("host,claude,invalid,reason", [(None, "2.0.1", False, "caller_host_unknown"),
                                                         ("claude", None, False, "claude_root_missing"),
                                                         ("claude", "2.0.1", True, "plugin_manifest_mismatch")])
def test_refresh_reports_why_it_keeps_the_script(seeded_refresh, host, claude, invalid, reason):
    """호스트나 그 설치본을 찾을 수 없으면 기존 스크립트를 쓰고 이유를 보고한다."""
    # Given
    current, _, _ = seeded_refresh(host=host, claude=claude, invalid=invalid)

    # When
    _, result = run_main("refresh", "--json")

    # Then
    assert result["update"]["script"] == str(current)
    assert result["update"]["script_warning"]["code"] == reason
    assert result["apply"]["version"] == "2.0.0"


def test_refresh_resumes_a_claude_session_with_an_omitted_draft(seeded_refresh):
    """새 스크립트가 화면에서 빈 입력창을 확인하고 구버전 Claude Code 세션을 다시 연다."""
    # Given
    seeded_refresh(resume=True)

    # When
    code, result = run_main("refresh", "--compact", "never", "--json")

    # Then
    view = result["apply"]["sessions"][0]
    assert (view["status"], view.get("completed"), code) == ("done", ["resumed"], 0)


@pytest.mark.parametrize("failure", ["startup", "missing"])
@pytest.mark.parametrize("removed", [False, True], ids=["fallback", "stop"])
def test_refresh_handles_startup_failure(seeded_refresh, failure, removed):
    """설치 스크립트가 시작하지 못하면 이유를 보고하고 기존 파일이 남아 있을 때만 세션을 처리한다."""
    # Given
    current, paths, actions = seeded_refresh(running="4.0.0", claude="4.0.1", failure=failure, removed=removed)

    # When
    code, result = run_main("refresh", "--json")

    # Then
    assert result["update"]["script"] == str(paths["claude"] if removed else current)
    warning = result["update"]["script_warning"]
    assert warning["code"] == "installed_script_start_failed"
    assert warning["script"] == str(paths["claude"])
    assert warning["reason"] == ("ImportError" if failure == "startup" else "file_missing")
    assert code == (2 if removed else 0)
    assert ("apply" in result) is not removed
    assert actions.exists() is not removed


def test_refresh_does_not_retry_after_a_session_action(seeded_refresh):
    """새 스크립트가 세션 작업을 시작한 뒤 종료하면 같은 작업을 재실행하지 않고 종료 코드를 돌려준다."""
    # Given
    _, paths, actions = seeded_refresh(failure="action")

    # When
    code, result = run_main("refresh", "--json")

    # Then
    assert code == 9
    assert result["update"]["script"] == str(paths["claude"])
    assert result["error"]["code"] == "installed_script_failed"
    assert actions.read_text() == "2.0.1\n"


def test_refresh_uses_selected_script_for_deferred_codex_install(seeded_refresh):
    """Codex 설치가 보류되면 분리 작업과 완료 안내가 선택한 스크립트 경로를 사용한다."""
    from test_orca_plugin_refresh import FakeOrca, terminal

    # Given
    _, paths, _ = seeded_refresh(host="codex", deferred=True)
    fake = FakeOrca([terminal("term_demo", "claude")])

    # When
    _, result = run_main("refresh", "--json")
    saved = refresh.load_run(result["update"]["run_id"])
    notice = refresh.notify(fake, {"handle": "term_demo", "host": "claude"}, saved["run_id"], sleep=lambda _: None)

    # Then
    assert saved["helper"]["script"] == str(paths["codex"])
    assert notice == "sent"
    assert shlex.split(fake.sent[0][1].split("`")[1])[2] == str(paths["codex"])


if __name__ == "__main__":
    unittest.main()
