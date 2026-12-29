from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import test_orca_plugin_refresh as base
import test_refresh_resume as resume_base
import refresh_codex_release as releases
import refresh_codex_session as sessions
import refresh_core
import refresh_install
import refresh_process
import refresh_resume
import refresh_sessions
import refresh_trust

refresh = base.refresh
SESSION_ID = resume_base.SESSION_ID


class ReleasePinTest(unittest.TestCase):
    setUp = base.UpdateTest.setUp
    install = base.UpdateTest.install
    plugin_root = base.UpdateTest.plugin_root
    companion = base.UpdateTest.companion
    stage = base.UpdateTest.stage
    stage_companion = base.UpdateTest.stage_companion
    run_with = base.UpdateTest.run_with

    def test_보류_뒤_재실행은_남아_있는_최신_스크립트를_사용한다(self):
        """최신 스크립트가 남아 있으면 재실행 명령이 태그 고정을 지원하지 않는 옛 설치본으로 돌아가지 않는다."""
        # Given
        relative = Path("skills/orca-plugin-refresh/scripts/orca_plugin_refresh.py")
        current_root, old_root = self.base / "current", self.base / "old"
        for root in (current_root, old_root):
            script = root / relative
            script.parent.mkdir(parents=True)
            script.write_text("pass\n")

        # When
        with patch.object(refresh, "__file__", str(current_root / relative)), patch.object(refresh, "PLUGIN_ROOT", current_root.resolve()):
            command = refresh.recovery_command(str(old_root), ["demo@market"])

        # Then
        self.assertEqual(str((current_root / relative).resolve()), shlex.split(command)[1])
        self.assertIn("--also demo@market", command)
    def test_첫_Codex_실행_전에_최신_정식_태그의_커밋_SHA를_고정하고_태그_없는_마켓은_설치하지_않는다(self):
        """정식 태그가 있는 마켓은 첫 Codex 실행 전에 태그 이름이 아닌 그 태그의 커밋 SHA로 고정하고 태그 없는 마켓은 설정을 보존하고 설치하지 않는다."""
        # Given
        fake = base.FakeCli()
        self.stage(fake)
        self.stage_companion(fake, "codex", "demo@empty", "1.0.0")
        config = self.base / "codex-home/config.toml"
        config.write_text('[marketplaces.hei5enbug]\nsource_type = "git"\nsource = "https://example.com/main.git"\nref = "main"\n'
                          '[marketplaces.empty]\nsource_type = "git"\nsource = "https://example.com/empty.git"\nref = "main"\n')
        observed = []
        original = fake.__call__

        def call(argv, **kwargs):
            if argv[0] == "codex":
                observed.append(releases.read_config()[2]["marketplaces"]["hei5enbug"]["ref"])
            return original(argv, **kwargs)

        # When
        with patch.object(releases, "remote_tags", side_effect=lambda source: {} if "empty" in source else
                          {"v1.2.0": "a" * 40, "v1.3.0": "b" * 40}), \
             patch.object(refresh_core, "run", side_effect=call), \
             patch.object(refresh_core, "executable", side_effect=lambda name: name), \
             patch.object(refresh, "run_claude_update", return_value={"status": "skipped", "reason": "test"}), \
             patch.object(refresh, "claude_unreleased_changes", return_value=([], None)):
            result = refresh.command_update(["demo@empty"])

        # Then
        self.assertTrue(observed)
        self.assertEqual({"b" * 40}, set(observed))
        self.assertEqual("main", releases.read_config()[2]["marketplaces"]["empty"]["ref"])
        self.assertEqual("codex_marketplace_untagged", result["hosts"]["codex"]["plugins"][0]["code"])
        self.assertFalse(any(call[-1] in {"empty", "demo@empty"} for call in fake.installs()))

    def test_보류_중에는_이미_커밋_SHA로_고정된_마켓을_고정된_릴리스로_알아보고_설정을_바꾸지_않는다(self):
        """설치가 보류된 실행에서 ref가 이미 광고된 태그의 커밋 SHA이면 그 태그로 고정된 것으로 보고 ref를 그대로 둔다."""
        # Given
        config = self.base / "codex-home/config.toml"
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text(f'[marketplaces.hei5enbug]\nsource_type = "git"\nsource = "https://example.com/main.git"\nref = "{"b" * 40}"\n')
        context = {}

        # When
        with patch.object(releases, "remote_tags", return_value={"v1.2.0": "a" * 40, "v1.3.0": "b" * 40}):
            releases.prepare_marketplaces([refresh.PLUGIN_ID], context, advance=False)

        # Then
        self.assertEqual({}, context["release_errors"])
        self.assertEqual({"source": "https://example.com/main.git", "ref": "v1.3.0", "revision": "b" * 40},
                         context["release_pins"]["hei5enbug"])
        self.assertEqual("b" * 40, releases.read_config()[2]["marketplaces"]["hei5enbug"]["ref"])

    def test_활성_Codex_턴에서는_목록_조회도_실행하지_않는다(self):
        """목록 조회도 자동 설치를 일으킬 수 있으므로 활성 턴에서는 Codex 명령을 보내지 않는다."""
        # Given
        fake = base.FakeCli()
        self.stage(fake)

        config = self.base / "codex-home/config.toml"
        config.write_text('[marketplaces.hei5enbug]\nsource_type = "git"\nsource = "https://example.com/main.git"\nref = "main"\n')

        # When
        with patch.dict(os.environ, {"CODEX_THREAD_ID": "active"}), \
             patch.object(releases, "remote_tags", return_value={"v1.0.0": "a" * 40}), \
             patch.object(refresh, "run_claude_update", return_value={"status": "skipped", "reason": "test"}):
            result = self.run_with(fake, refresh.command_update)

        # Then
        self.assertEqual("update_deferred_active_session", result["hosts"]["codex"]["error"]["code"])
        self.assertFalse(any(call[0] == "codex" for call in fake.commands))

    def local_companion(self, fake):
        """Install a companion from a clean local marketplace folder: the Codex cache holds a copy of the source's HEAD."""
        source = self.base / "local-source"
        files = {".agents/plugins/marketplace.json": json.dumps({"plugins": [{"name": "demo", "source": {"source": "local", "path": "./"}}]}),
                 ".codex-plugin/plugin.json": json.dumps({"name": "demo", "version": "1.0.0"}),
                 "hooks/hooks.json": "{}", "scripts/run.py": "print('demo')\n", ".gitignore": "__pycache__/\n"}
        for name, text in files.items():
            (source / name).parent.mkdir(parents=True, exist_ok=True)
            (source / name).write_text(text)
        git = ["git", "-c", "maintenance.auto=false", "-C", str(source)]
        for args in (["init", "-q"], ["add", "."], ["-c", "user.name=Demo", "-c", "user.email=demo@example.com", "-c", "commit.gpgsign=false",
                                                    "commit", "-qm", "fixture"]):
            subprocess.run([*git, *args], capture_output=True, text=True, check=True)
        root = self.plugin_root("codex", "demo", "local", "1.0.0")
        shutil.copytree(source, root)
        config = self.base / "codex-home/config.toml"
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text(f'[marketplaces.local]\nsource_type = "local"\nsource = {json.dumps(str(source))}\n')
        fake.add("codex", "demo@local", "1.0.0", root, source="local")
        return source, root

    def local_hooks(self, root, *, trusted=False, command=None):
        """The demo companion's hook, untrusted unless `trusted`, and another plugin's hook that a run must never write."""
        command = command or f"python3 {shlex.quote(str(root / 'scripts/run.py'))}"
        status = "trusted" if trusted else "untrusted"
        return [{"pluginId": "demo@local", "key": "demo@local:hook", "trustStatus": status, "currentHash": "sha256:hookpart/sha256:contentpart",
                 "sourcePath": str(root / "hooks/hooks.json"), "command": command},
                {"pluginId": "other@local", "key": "other@local:hook", "trustStatus": "untrusted", "currentHash": "sha256:other",
                 "sourcePath": str(root / "hooks/hooks.json"), "command": "true"}]

    def hook_server(self, hooks, writes):
        """A stand-in for `codex app-server`: a trust write makes its own hook trusted in the next listing, and is recorded."""
        trusted = set()

        def server(command, env, cwd, batch, timeout):
            results = []
            for method, params in batch:
                if method == "config/value/write":
                    writes.append(params["keyPath"])
                    trusted.add(params["keyPath"])
                    results.append({})
                    continue
                listed = [{**hook, "trustStatus": "trusted" if f'hooks.state."{hook["key"]}"' in trusted else hook["trustStatus"]} for hook in hooks]
                results.append({"data": [{"cwd": cwd, "hooks": listed}]})
            return results
        return server

    def apply_local_companion(self, fake, hooks, writes, function=None):
        """Run the apply or update command with the demo companion named, and return that companion's result entry.

        The Codex plugin CLI is faked, but Git runs for real, since the local source check reads the source repository."""
        real_run = refresh_core.run

        def dispatch(argv, **kwargs):
            return real_run(argv, **kwargs) if argv[0] == "git" else fake(argv, **kwargs)

        with (
            patch.object(refresh.CODEX_HOOK_TRUST, "app_server_calls", side_effect=self.hook_server(hooks, writes)),
            patch.object(refresh_core, "run", side_effect=dispatch),
            patch.object(refresh_core, "executable", side_effect=lambda name: name),
            patch.object(refresh, "claude_unreleased_changes", return_value=([], None)),
            patch.object(refresh, "Orca", side_effect=AssertionError("updating must not read Orca")),
        ):
            result = (function or refresh.command_apply_installed)(["demo@local"])
        return next(item for item in result["hosts"]["codex"]["plugins"] if item["plugin"] == "demo@local"), result

    def assert_local_trust_refused(self, reason, mutate=None, command=None):
        """A check that fails leaves the hook untouched and reports the reason in codex_hooks_need_trust."""
        # Given
        fake = base.FakeCli()
        self.stage(fake)
        source, root = self.local_companion(fake)
        if mutate:
            mutate(source, root)
        writes = []

        # When
        companion, _ = self.apply_local_companion(fake, self.local_hooks(root, command=command), writes)

        # Then
        self.assertEqual([], writes)
        self.assertNotIn("codex_hooks_trusted", companion)
        self.assertEqual(["codex_hooks_need_trust"], [warning["code"] for warning in companion["warnings"]])
        self.assertIn(reason, companion["warnings"][0]["detail"])

    def test_로컬_마켓_동반_훅은_설치_없이_원본과_같으면_이름_준_플러그인만_신뢰하고_경고와_질문_없이_끝낸다(self):
        """로컬 마켓 폴더가 깨끗하고 설치본이 원본 HEAD와 같으면 이름을 준 동반 플러그인의 훅만 신뢰하고 경고와 질문 없이 끝낸다."""
        # Given
        fake = base.FakeCli()
        self.stage(fake)
        _, root = self.local_companion(fake)
        (root / "__pycache__").mkdir()
        (root / "__pycache__" / "run.cpython-313.pyc").write_text("cached\n")
        (root / "demo.egg-info").mkdir()
        (root / "demo.egg-info" / "PKG-INFO").write_text("Name: demo\n")
        writes = []

        # When
        companion, result = self.apply_local_companion(fake, self.local_hooks(root), writes)

        # Then
        self.assertEqual(['hooks.state."demo@local:hook"'], writes)
        self.assertEqual((True, []), (companion.get("codex_hooks_trusted"), companion["warnings"]))
        self.assertNotIn("questions", result)

    def test_로컬_마켓_동반_훅은_업데이트_명령에서도_같은_규칙으로_신뢰한다(self):
        """update 명령도 설치 없이 로컬 마켓 동반 플러그인의 훅을 같은 검사 뒤에만 신뢰하고 다른 플러그인 훅은 쓰지 않는다."""
        # Given
        fake = base.FakeCli()
        self.stage(fake)
        _, root = self.local_companion(fake)
        writes = []

        # When
        companion, _ = self.apply_local_companion(fake, self.local_hooks(root), writes, function=refresh.command_update)

        # Then
        self.assertEqual(['hooks.state."demo@local:hook"'], writes)
        self.assertEqual((True, []), (companion.get("codex_hooks_trusted"), companion["warnings"]))
        self.assertEqual([], [call for call in fake.installs() if call[:3] == ["codex", "plugin", "add"] and "demo@local" in call])

    def test_이미_신뢰된_로컬_동반_훅은_경고와_쓰기_없이_넘어간다(self):
        """신뢰하지 않은 훅이 없으면 쓰기도 경고도 없고 신뢰 완료 표시도 남기지 않는다."""
        # Given
        fake = base.FakeCli()
        self.stage(fake)
        _, root = self.local_companion(fake)
        writes = []

        # When
        companion, _ = self.apply_local_companion(fake, self.local_hooks(root, trusted=True), writes)

        # Then
        self.assertEqual(([], [], False), (writes, companion["warnings"], "codex_hooks_trusted" in companion))

    def test_원본과_다른_설치_파일이면_훅을_건드리지_않고_이유를_경고한다(self):
        """설치본 파일이 원본 HEAD와 다르면 신뢰하지 않고 codex_hooks_need_trust에 이유를 담는다."""
        self.assert_local_trust_refused("differ", lambda source, root: (root / "scripts/run.py").write_text("print('changed')\n"))

    def test_커밋되지_않은_변경이_있는_원본_폴더는_신뢰하지_않는다(self):
        """원본 폴더에 커밋되지 않은 파일이 있으면 설치본이 같아도 신뢰하지 않는다."""
        self.assert_local_trust_refused("uncommitted", lambda source, root: (source / "notes.txt").write_text("draft\n"))

    def test_설치본에만_있는_파일은_원본이_무시하지_않으면_거부한다(self):
        """Git이 무시하지 않는 추가 설치 파일이 있으면 신뢰하지 않는다."""
        self.assert_local_trust_refused("extra or missing", lambda source, root: (root / "extra.txt").write_text("x\n"))

    def test_원본이_무시하는_실행_파일이_설치본에_있으면_이름을_알리고_거부한다(self):
        """Git이 무시해 비교할 수 없는 코드가 설치본에 있으면 커밋되지 않은 코드이므로 신뢰하지 않는다."""
        def add_ignored_code(source, root):
            for folder in (source, root):
                (folder / "__pycache__").mkdir()
                (folder / "__pycache__/hook.py").write_text(f"print({folder.name!r})\n")

        self.assert_local_trust_refused("__pycache__/hook.py", add_ignored_code)

    def test_훅_명령이_설치_폴더_밖을_가리키면_신뢰하지_않는다(self):
        """훅 명령이 설치 폴더 밖의 파일을 실행하면 신뢰하지 않는다."""
        outside = self.base / "outside.py"
        outside.write_text("print('outside')\n")
        self.assert_local_trust_refused("outside the installed plugin", command=f"python3 {shlex.quote(str(outside))}")


class CompanionTrustTest(unittest.TestCase):
    def test_Git_동반과_설치_폴더가_없는_로컬_동반은_훅_목록을_읽지_않고_경고도_없다(self):
        """Git 마켓 동반은 로컬 신뢰 검사의 대상이 아니고, 설치 폴더가 없는 로컬 동반은 훅을 읽지 않고 경고 없이 넘어간다."""
        # Given
        plugins = [{"plugin": "demo@market", "status": "updated", "warnings": []},
                   {"plugin": "demo@local", "status": "local_source", "warnings": []}]

        # When
        with patch.object(refresh.CODEX_HOOK_TRUST, "app_server_calls", side_effect=AssertionError("hooks must not be listed")), \
             patch.object(refresh_trust, "read_config", return_value=(None, "", {"marketplaces": {"local": {"source_type": "local", "source": "/x"}}})), \
             patch.object(refresh_trust, "cached_root", return_value=None):
            result = refresh.settle_local_companion_trust("codex", plugins)

        # Then
        self.assertEqual(plugins, result)

    def test_태그와_같은_동반_훅만_신뢰하고_외부_명령과_변조된_파일은_거부한다(self):
        """릴리스 원본과 같은 파일만 신뢰하며 두 부분 해시는 훅 부분과 내용 부분으로 나누어 쓰고, 외부 명령과 변조 파일에서는 신뢰 쓰기를 하지 않는다."""
        # Given
        with tempfile.TemporaryDirectory() as directory:
            repo, root = Path(directory) / "remote", Path(directory) / "installed"
            repo.mkdir()
            root.mkdir()
            files = {".agents/plugins/marketplace.json": json.dumps({"plugins": [{"name": "demo", "source": {"source": "local", "path": "./"}}]}),
                     "hooks/hooks.json": "{}", "scripts/run.py": "print('demo')\n"}
            for folder in (repo, root):
                for name, text in files.items():
                    path = folder / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(text)
            def git(*args):
                return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True).stdout.strip()
            git("init", "-q")
            git("add", ".")
            git("-c", "user.name=Demo", "-c", "user.email=demo@example.com", "-c", "commit.gpgsign=false", "commit", "-qm", "fixture")
            git("tag", "v1.0.0")
            pin = {"source": str(repo), "ref": "v1.0.0", "revision": git("rev-parse", "HEAD")}
            (root / releases.INSTALL_MARKER).write_text(json.dumps({"source": str(repo), "ref_name": pin["revision"], "revision": pin["revision"]}))
            hook = {"pluginId": "demo@market", "key": "demo@market:hook", "trustStatus": "modified", "currentHash": "sha256:hookpart/sha256:contentpart",
                    "sourcePath": str(root / "hooks/hooks.json"), "command": f"python3 {shlex.quote(str(root / 'scripts/run.py'))}"}
            outcomes = []
            written_paths = []
            for case in ("clean", "outside", "changed"):
                calls = []
                selected = {**hook, **({"command": "python3 /tmp/outside.py"} if case == "outside" else {})}
                if case == "changed":
                    (root / "scripts/run.py").write_text("print('changed')\n")
                def app_server(command, env, cwd, batch, timeout):
                    calls.extend(method for method, _ in batch)
                    written_paths.extend((params["keyPath"], params["value"]) for method, params in batch if method == "config/value/write")
                    trusted = any(method == "config/value/write" for method, _ in batch)
                    return [{"data": [{"cwd": cwd, "hooks": [{**selected, "trustStatus": "trusted" if trusted else "modified"}]}]}]
                plugin = {"plugin": "demo@market", "root": str(root), "warnings": [dict(refresh.HOOKS_TRUST_WARNING)]}
                context = {"trust_reset": ["demo@market"], "release_pins": {"market": pin}}

                # When
                with patch.object(refresh.CODEX_HOOK_TRUST, "app_server_calls", side_effect=app_server), \
                     patch.object(refresh_core, "executable", side_effect=lambda name: name):
                    result = refresh.settle_companion_trust([plugin], context)[0]
                outcomes.append(("config/value/write" in calls, bool(result["warnings"])))

        # Then
        self.assertEqual([(True, False), (False, True), (False, True)], outcomes)
        self.assertEqual([('hooks.state."demo@market:hook".trusted_hash', "sha256:hookpart"),
                          ('hooks.state."demo@market:hook".trusted_content_hash', "sha256:contentpart")], written_paths)


class CodexResumeTest(resume_base.ResumeCase):
    def setUp(self):
        super().setUp()
        self.processes.table.clear()
        self.launch_args = ["codex", "-m", "demo-model", "-c", 'model_reasoning_effort="high"', "--no-alt-screen"]
        self.processes.help_text = '  -m, --model <MODEL>\n  -c, --config <KEY=VALUE>\n      --no-alt-screen\n'
        self.pid = self.processes.add("term_claude", self.launch_args, "/tmp/codex", None, comm="codex", extra_env={"CODEX_HOME": "/tmp/profile"})
        self.fake.list[0]["agentIdentity"] = "codex"
        self.fake.screens["term_claude"] = list(__import__('test_orca_plugin_refresh').CODEX_EMPTY)
        self.transcript.write_text(json.dumps({"type": "session_meta", "payload": {"id": SESSION_ID}}) + "\n" +
                                   json.dumps({"type": "turn_context", "payload": {}}) + "\n" +
                                   json.dumps({"type": "event_msg", "payload": {"type": "task_complete"}}) + "\n")
        path = refresh.SESSION_CONTEXT.marker_directory() / "term_claude.json"
        marker = json.loads(path.read_text())
        marker["host"] = "codex"
        path.write_text(json.dumps(marker))
        self.state["hosts"]["codex"]["installed_at"] = 200.0
        refresh.save_json(refresh.run_path(self.run_id), {**self.state, "run_id": self.run_id})

    def test_교체_전_프로세스만_재개를_요청하고_승인된_세션의_옵션과_대화를_보존한다(self):
        """교체 전 시작한 세션만 재개를 요청하고 승인 뒤 같은 터미널에서 원래 옵션으로 같은 대화를 재개한다."""
        # Given
        marker = refresh_sessions.read_marker("term_claude")
        system = SimpleNamespace(**{**vars(self.processes.system()), "started_at": lambda pid: 100.0,
                                    "which": lambda name: "/tmp/codex"})
        def simulate(fake, handle, text):
            if text == "/exit":
                self.processes.table.pop(self.pid)
                fake.screens[handle] = list(resume_base.SHELL_AFTER_EXIT)
            elif " resume " in text:
                self.processes.add(handle, ["codex", *shlex.split(text)[2:]], "/tmp/codex", None, comm="codex",
                                   extra_env={"CODEX_HOME": "/tmp/profile"})
                fake.screens[handle] = list(base.CODEX_EMPTY)
                path = refresh.SESSION_CONTEXT.marker_directory() / f"{handle}.json"
                path.write_text(json.dumps({**marker, "source": "resume", "written_at": resume_base.LATER()}))
        self.fake.on_send = simulate

        # When
        with patch.object(sessions, "ProcessOs", return_value=system):
            entry = refresh_sessions.plan_sessions(self.fake, self.state, "auto", ["term_claude"])[0]
            result = refresh_resume.run_resume(self.run_id, ["term_claude"], orca=self.fake, system=system, sleep=lambda seconds: None)
        captured = [text for _, text in self.fake.sent]

        # Then
        self.assertTrue(refresh.public(entry)["resume_approval_needed"])
        self.assertEqual("done", result["sessions"][0]["status"])
        self.assertEqual("/exit", captured[0])
        self.assertEqual(["CODEX_HOME=/tmp/profile", "/tmp/codex", "resume", SESSION_ID, *self.launch_args[1:],
                          "-c", "check_for_update_on_startup=false"], shlex.split(captured[1]))

    def test_설치_뒤_시작했거나_턴이_없으면_재개_대상에서_제외한다(self):
        """설치 뒤 시작한 프로세스와 턴이 없는 세션은 재개에서 제외하고 시작 시각을 모르면 확인되지 않은 상태를 반환한다."""
        # Given
        marker = refresh_sessions.read_marker("term_claude")
        system = replace(self.processes.system(), started_at=lambda pid: 100.0)
        later = replace(system, started_at=lambda pid: 300.0)
        unknown = replace(system, started_at=lambda pid: None)
        fresh = Path(self.temp.name) / "fresh.jsonl"
        fresh.write_text(json.dumps({"type": "session_meta", "payload": {"id": SESSION_ID}}) + "\n")

        # When
        entries = []
        for item, environment in ((marker, system), (marker, later), ({**marker, "transcript_path": str(fresh)}, system),
                                  (marker, unknown)):
            entry = {"handle": "term_claude"}
            sessions.plan_resume(self.fake, entry, item, self.state["hosts"]["codex"], {}, environment)
            entries.append(entry)

        # Then
        self.assertEqual(["codex_plugin_folder_replaced", None, None, "codex_process_unavailable"],
                         [entry.get("detail") for entry in entries])

    def test_재개_승인이_있어도_진행_중인_턴에는_종료_명령을_보내지_않는다(self):
        """재개를 요청해도 턴이 아직 끝나지 않았으면 세션을 종료하지 않는다."""
        # Given
        with self.transcript.open("a") as stream:
            stream.write(json.dumps({"type": "event_msg", "payload": {"type": "task_started"}}) + "\n")
        system = replace(self.processes.system(), started_at=lambda pid: 100.0, which=lambda name: "/tmp/codex")

        # When
        with patch.object(sessions, "ProcessOs", return_value=system):
            result = refresh_resume.run_resume(self.run_id, ["term_claude"], orca=self.fake, system=system, sleep=lambda seconds: None)

        # Then
        self.assertEqual("busy", result["sessions"][0]["detail"])
        self.assertEqual([], self.fake.sent)
