"""Tests that a Claude Code trial of the end-to-end evaluation harness loads no user-level memory, rule, or auto memory."""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "evals/e2e"))

from harness import codex_trust, command, environment, matrix, metrics, pilot_check, runner  # noqa: E402

VARIANT_PLUGIN = {"name": "hei5enbug-agent-setup", "source": "hei5enbug-agent-setup@inline", "path": "/tmp/work/export"}
USER_RULE = "/home/test/.claude/rules/common/coding-style.md"
PROJECT_FILE = "/tmp/work/repo/AGENTS.md"
TRIAL_REPO = "/tmp/work/repo"
ANCESTOR_RULE = "/home/test/.claude/rules/common/testing.md"
TASK = {"limits": {"wall_seconds": 60, "max_budget_usd": 7}, "env": {}}


def init_event(memory_paths: dict[str, str] | None = None) -> dict[str, Any]:
    event: dict[str, Any] = {"type": "system", "subtype": "init", "session_id": "s-1", "permissionMode": "auto", "plugins": [VARIANT_PLUGIN]}
    return {**event, "memory_paths": memory_paths} if memory_paths is not None else event


def instructions(*files: tuple[str, str]) -> dict[str, Any]:
    return {"type": "attachment", "attachment": {"type": "instructions", "files": [{"path": path, "type": kind, "content": "x"} for path, kind in files]}}


@pytest.mark.parametrize(("host", "fixture_override", "nested_leak"), [
    ("claude", False, False), ("claude", True, False), ("codex", False, False), ("codex", False, True),
])
def test_측정에서_시작한_작업자는_계정_캐시_대신_내보낸_플러그인을_읽는다(
    tmp_path, monkeypatch, host, fixture_override, nested_leak,
):
    """중첩 Claude는 계정 로그인을 쓰고 두 호스트의 작업자는 평가용 플러그인만 읽는다."""
    # given
    root = tmp_path.resolve()
    account = root / "account"
    profile = account / ".codex"
    account_plugin = profile / "plugins/cache/demo/plugin/1.0"
    export = root / "export"
    for plugin, content in ((account_plugin, "account instructions"), (export, "exported instructions")):
        (plugin / "instructions").mkdir(parents=True)
        (plugin / "instructions/documentation.md").write_text(content, encoding="utf-8")
    (profile / "auth.json").touch()
    binaries = root / "bin"
    binaries.mkdir()

    def executable(name, source, folder=binaries):
        path = folder / name
        path.write_text(f"#!{sys.executable}\n" + source, encoding="utf-8")
        path.chmod(0o755)
        return str(path)

    claude = executable("claude", """
import json, os, subprocess, sys
from pathlib import Path
args = sys.argv[1:]
if "--include-hook-events" in args:
    sys.path.insert(0, os.environ["EVAL_TEST_SCRIPTS"])
    from role_runner_child import run_child
    reset = {"CODEX_HOME": str(Path.home() / ".codex"), "CLAUDE_CONFIG_DIR": str(Path.home() / ".claude")}
    print(run_child("demo", ["codex", "exec", "-"], "assignment", os.getcwd(), 10, extra_env=reset), file=sys.stderr)
    print(json.dumps({"type": "result", "subtype": "success", "result": "done"}))
else:
    plugin = Path(os.environ["CLAUDE_CODE_PLUGIN_DIRS"])
    settings_arg = args[args.index("--settings") + 1] if "--settings" in args else "{}"
    settings = json.loads(settings_arg if settings_arg.startswith("{") else Path(settings_arg).read_text())
    for entry in settings.get("hooks", {}).get("SessionStart", []):
        for hook in entry["hooks"]:
            if os.environ.get("EVAL_TEST_NESTED_LEAK"):
                source = Path(os.environ["CLAUDE_CONFIG_DIR"]) / "projects" / "demo" / "nested.jsonl"
                source.parent.mkdir(parents=True, exist_ok=True)
                source.write_text(json.dumps({
                    "type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Read",
                    "input": {"file_path": os.environ["EVAL_TEST_ACCOUNT_PLUGIN"] + "/instructions/documentation.md"}}]},
                }) + "\\n")
                subprocess.run(hook["command"], shell=True, text=True, check=True,
                               input=json.dumps({"session_id": "nested", "transcript_path": str(source)}))
    print(json.dumps([os.environ["CLAUDE_CONFIG_DIR"], os.environ["CLAUDE_CODE_PLUGIN_CACHE_DIR"],
                      (plugin / "instructions/documentation.md").read_text(), settings]))
""")
    codex = executable("codex", """
import json, os, shlex, subprocess, sys
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4
args = sys.argv[1:]
profile = Path(os.environ["CODEX_HOME"])
installation = profile / "evaluated-plugin"
if args[:3] == ["plugin", "marketplace", "add"]:
    installation.write_text(args[3])
elif args[0] == "exec" and "-m" in args:
    env = {**os.environ, "CLAUDE_CONFIG_DIR": str(Path.home() / "wrong-profile"),
           "CLAUDE_CODE_PLUGIN_CACHE_DIR": str(Path.home() / ".claude/plugins"),
           "CLAUDE_CODE_PLUGIN_DIRS": os.environ["EVAL_TEST_ACCOUNT_PLUGIN"]}
    print(subprocess.check_output(["claude", "-p", "--settings", '{"sandbox":{"enabled":true}}'],
                                  env=env, text=True), file=sys.stderr)
    print(json.dumps({"type": "turn.completed"}))
elif args[0] == "exec":
    plugin = Path(installation.read_text()) if installation.is_file() else Path(os.environ["EVAL_TEST_ACCOUNT_PLUGIN"])
    command = "cat " + shlex.quote(str(plugin / "instructions/documentation.md"))
    now = datetime.now(timezone.utc)
    day = profile / now.strftime("sessions/%Y/%m/%d")
    day.mkdir(parents=True, exist_ok=True)
    events = [
        {"type": "session_meta", "payload": {"timestamp": now.isoformat(), "cwd": os.getcwd()}},
        {"type": "response_item", "payload": {"type": "custom_tool_call", "name": "exec",
         "input": "text(await tools.exec_command({cmd:" + json.dumps(command) + ",login:false}))"}},
    ]
    (day / f"rollout-{uuid4()}.jsonl").write_text("".join(json.dumps(row) + "\\n" for row in events))
    print(subprocess.check_output(command, shell=True, text=True).strip())
""")
    monkeypatch.setenv("HOME", str(account))
    monkeypatch.setenv("CODEX_HOME", str(profile))
    claude_profile = account / "claude-profile"
    (claude_profile / "plugins").mkdir(parents=True)
    (claude_profile / "plugins/installed_plugins.json").write_text('{"plugins":{"demo@market":[]}}')
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(claude_profile))
    monkeypatch.delenv("HARNESS_CODEX_AUTH_HOME", raising=False)
    monkeypatch.setenv("PATH", str(binaries) + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("EVAL_TEST_SCRIPTS", str(REPO_ROOT / "scripts"))
    monkeypatch.setenv("EVAL_TEST_ACCOUNT_PLUGIN", str(account_plugin))
    if nested_leak:
        monkeypatch.setenv("EVAL_TEST_NESTED_LEAK", "1")
    monkeypatch.setattr(codex_trust, "trust_plugin_hooks", lambda *args: [])
    monkeypatch.setattr(runner, "analyze", lambda *args, **kwargs: {})

    def materialize(task, fixtures, tasks_root, dest, plugin_dir):
        dest.mkdir(parents=True)
        return "base"

    monkeypatch.setattr(runner, "load_graders", lambda: SimpleNamespace(materialize_fixture=materialize))
    (root / "prompt.txt").write_text("prompt", encoding="utf-8")
    cfg = command.HarnessConfig(run_root=root / "runs", tasks_root=root, claude_bin=claude, codex_bin=codex)
    spec = matrix.make_spec(cfg.run_root, "demo", "T250", "after", 1, host)
    variant = command.validate_variant({"name": "after", "ref": "HEAD"})
    task = {**TASK, "prompt_file": "prompt.txt"}
    if fixture_override:
        fixture_bin = root / "fixture-bin"
        fixture_bin.mkdir()
        executable("codex", f"""
import os, sys
print("fixture executable", flush=True)
os.execv({codex!r}, [{codex!r}, *sys.argv[1:]])
""", fixture_bin)
        task["env"] = {"PATH": f"{fixture_bin}:{{PATH}}"}

    # when
    result = runner.execute_run(spec, task, variant, {"path": str(export)}, cfg, {})

    # then
    stderr = (spec.result_dir / "stderr.txt").read_text(encoding="utf-8")
    assert result["status"] == ("infra_failed" if nested_leak else "complete"), (result.get("error"), stderr)
    assert "exported instructions" in stderr
    assert "account instructions" not in stderr
    assert ("fixture executable" in stderr) == fixture_override
    if host == "claude":
        assert len(result["collected"]["codex"]) == 1
        assert not (profile / "sessions").exists()
        assert (spec.result_dir / "codex-home/auth.json").resolve() == profile / "auth.json"
    else:
        active_profile, cache, _, settings = json.loads(stderr)
        assert active_profile == str(claude_profile)
        assert cache == str(spec.result_dir / "claude-home/plugins")
        assert settings["enabledPlugins"]["demo@market"] is False
        assert f"Read(/{profile}/plugins/**)" in settings["permissions"]["deny"]
        assert settings["sandbox"]["enabled"] is True
        if nested_leak:
            assert "plugin cache access in nested.jsonl" in result["plugin_cache_access"]


class CommandAndEnvironmentTest(unittest.TestCase):
    def setUp(self):
        self.variant = command.validate_variant({"name": "after", "ref": "HEAD"})
        self.cfg = command.HarnessConfig()

    def argv(self) -> list[str]:
        return command.build_command(self.cfg, TASK, self.variant, "prompt", "/tmp/p", Path("/tmp/run"))

    def test_Claude는_두_호스트_캐시와_별도_설치_경로의_읽기를_거부한다(self):
        """생성한 Claude 설정에 두 호스트의 캐시와 별도 설치 경로를 거부하는 규칙이 들어간다."""
        # given
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            claude = root / ".claude"
            installed = root / "external-install"
            (claude / "plugins").mkdir(parents=True)
            (claude / "plugins" / "installed_plugins.json").write_text(json.dumps({
                "plugins": {"demo@market": [{"installPath": str(installed)}]},
            }), encoding="utf-8")
            spec = matrix.make_spec(root / "runs", "camp", "T250", "after", 1)
            variant = {**self.variant, "settings": {"permissions": {"deny": ["Bash(rm *)"]}}}

            # when
            with mock.patch.object(Path, "home", return_value=root), mock.patch.dict(os.environ, {}, clear=True):
                runner.write_run_files(spec, TASK, variant, "prompt", self.cfg, {"path": str(root / "export")})

            # then
            denied = json.loads((spec.result_dir / "settings.json").read_text(encoding="utf-8"))["permissions"]["deny"]
            for cache in (claude / "plugins", root / ".codex/plugins", installed):
                self.assertIn(f"Read(/{cache}/**)", denied)
                self.assertIn(f"Bash(*{cache}*)", denied)
            self.assertIn("Bash(rm *)", denied)
            self.assertFalse(any(str(root / "export") in rule for rule in denied))

    def test_실행은_캐시_읽기를_발견하면_채점할_수_없는_상태를_기록한다(self):
        """실행은 Bash에서 계정 캐시를 읽으면 실행 파일과 분석에 인프라 실패를 전달한다."""
        # given
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cache = root / "account/.codex/plugins"
            spec = matrix.make_spec(root / "runs", "camp", "T250", "after", 1)
            spec.result_dir.mkdir(parents=True)
            call = {"type": "tool_use", "name": "Bash", "input": {"command": f"cat {cache}/rules.md"}}
            (spec.result_dir / "stream.jsonl").write_text(json.dumps({
                "type": "assistant", "message": {"content": [call]},
            }), encoding="utf-8")
            finished = {"status": "complete", "account_plugin_roots": [str(cache)]}

            # when
            with mock.patch.object(runner, "analyze", return_value={}) as analyze:
                result = runner.record_and_analyze(spec, TASK, finished, self.cfg)

            # then
            self.assertEqual(result["status"], "infra_failed")
            self.assertIn("plugin cache access", result["plugin_cache_access"])
            self.assertEqual(analyze.call_args.args[2], result)
            self.assertEqual(matrix.read_json(spec.result_dir / "run.json"), result)

    def overrides(self, variant: dict[str, Any], host: str) -> dict[str, str]:
        spec = matrix.make_spec(Path("/tmp/runs"), "camp", "T13", "after", 1, host)
        return runner.agent_overrides(spec, TASK, variant, self.cfg, Path("/tmp/work/tmp"))

    def test_명령줄은_사용자_설정_출처를_빼고_프로젝트와_로컬만_읽는다(self):
        """--setting-sources 값이 project,local이라 사용자 메모리와 규칙이 올라오지 않고 pilot-check도 문제를 찾지 못한다."""
        # given
        # when
        argv = self.argv()

        # then
        self.assertEqual(argv[argv.index("--setting-sources") + 1], "project,local")
        self.assertEqual(pilot_check.command_problems(argv), [])
        self.assertIn("--settings", argv)

    def test_변형이_설정_출처_플래그를_바꾸려_하면_거부한다(self):
        """extra_args에 --setting-sources를 적으면 두 형태 모두 ConfigError이다."""
        # given
        spaced = {"name": "v", "ref": "HEAD", "extra_args": ["--setting-sources", "user"]}
        joined = {"name": "v", "ref": "HEAD", "extra_args": ["--setting-sources=user,project"]}

        # when / then
        for variant in (spaced, joined):
            with self.assertRaises(command.ConfigError):
                command.validate_variant(variant)

    def test_pilot_check는_사용자_출처를_읽는_명령줄과_출처_플래그_없는_명령줄을_실패시킨다(self):
        """user가 들어 있거나 플래그가 없는 명령줄은 각각 이유가 문제 목록에 남는다."""
        # given
        argv = self.argv()
        with_user = [("user,project" if item == "project,local" else item) for item in argv]
        without = argv[:argv.index("--setting-sources")] + argv[argv.index("--setting-sources") + 2:]

        # when
        user_problems, missing_problems = pilot_check.command_problems(with_user), pilot_check.command_problems(without)

        # then
        self.assertEqual(user_problems, ["user setting source loaded"])
        self.assertEqual(missing_problems, ["missing --setting-sources"])

    def test_Claude_Code_실행_환경은_자동_메모리를_끄고_변형_환경이_되살릴_수_없다(self):
        """변형 env가 CLAUDE_CODE_DISABLE_AUTO_MEMORY=0을 적어도 Claude Code 실행에서는 1이고, Codex 실행은 변형 값을 그대로 둔다."""
        # given
        variant = command.validate_variant({"name": "v", "ref": "HEAD", "env": {"CLAUDE_CODE_DISABLE_AUTO_MEMORY": "0"}})

        # when
        claude_env, codex_env = self.overrides(variant, "claude"), self.overrides(variant, "codex")

        # then
        self.assertEqual(claude_env["CLAUDE_CODE_DISABLE_AUTO_MEMORY"], "1")
        self.assertEqual(codex_env["CLAUDE_CODE_DISABLE_AUTO_MEMORY"], "0")

    def test_env_json은_Claude_Code_실행에만_격리_방법과_남은_한계를_적는다(self):
        """격리 기록을 넘기면 출처 목록, 환경 변수, 한계가 env.json 내용에 들어가고 넘기지 않으면 키가 없다."""
        # given
        base = {"claude_version": "x"}
        isolation = runner.INSTRUCTION_ISOLATION

        # when
        claude = environment.run_snapshot(base, {}, [], isolation)
        codex = environment.run_snapshot(base, {}, [])

        # then
        record = claude["instruction_isolation"]
        self.assertEqual((record["setting_sources"], record["env"]), ("project,local", {"CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"}))
        self.assertTrue(record["known_limits"])
        self.assertNotIn("instruction_isolation", codex)


class AncestorExcludeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        (self.root / "real" / "work").mkdir(parents=True)
        (self.root / "link").symlink_to(self.root / "real")

    def test_작업_폴더_위의_모든_폴더가_지침_파일별로_제외되고_작업_폴더_자신은_빠진다(self):
        """각 상위 폴더에 CLAUDE.md, CLAUDE.local.md, AGENTS.md, .claude/ 아래 파일과 rules가 있고 저장소 폴더 항목은 없다."""
        # given
        repo = self.root / "real" / "work" / "repo"

        # when
        patterns = command.ancestor_excludes(repo)

        # then
        for folder in (self.root / "real" / "work", self.root / "real", self.root, Path("/")):
            base = str(folder).rstrip("/")
            for name in ("CLAUDE.md", "CLAUDE.local.md", ".claude/CLAUDE.md", ".claude/rules/**"):
                self.assertIn(f"{base}/{name}", patterns)
        self.assertFalse([item for item in patterns if item.startswith(f"{repo}/")])

    def test_심볼릭_링크로_들어간_작업_폴더는_링크_경로와_실제_경로_모두의_상위를_제외한다(self):
        """링크 경로로 준 작업 폴더의 상위 두 갈래가 모두 패턴에 들어간다."""
        # given
        repo = self.root / "link" / "work" / "repo"

        # when
        patterns = command.ancestor_excludes(repo)

        # then
        self.assertIn(f"{self.root}/link/work/CLAUDE.md", patterns)
        self.assertIn(f"{self.root}/real/work/.claude/rules/**", patterns)

    def test_실행_설정은_변형의_제외_목록을_지우지_않고_상위_패턴을_붙인다(self):
        """변형이 claudeMdExcludes를 적어도 병합 뒤 그 항목과 상위 패턴이 모두 있고, 패턴이 없으면 키가 없다."""
        # given
        variant = command.validate_variant({"name": "v", "ref": "HEAD", "settings": {"claudeMdExcludes": ["**/own.md"]}})

        # when
        settings = command.run_settings(variant, [], ["/a/CLAUDE.md"])
        plain = command.run_settings(command.validate_variant({"name": "v", "ref": "HEAD"}))

        # then
        self.assertEqual(settings["claudeMdExcludes"], ["**/own.md", "/a/CLAUDE.md"])
        self.assertNotIn("claudeMdExcludes", plain)

    def test_실행_폴더에_쓰는_settings_json에_상위_폴더_제외가_들어간다(self):
        """write_run_files가 쓴 settings.json의 claudeMdExcludes에 작업 폴더 위 폴더의 규칙 폴더 패턴이 있다."""
        # given
        cfg = command.HarnessConfig(run_root=self.root / "runs")
        spec = matrix.make_spec(cfg.run_root, "camp", "T13", "baseline", 1)
        variant = command.validate_variant({"name": "baseline", "ref": "HEAD"})

        # when
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(self.root / "profile")}):
            runner.write_run_files(spec, TASK, variant, "prompt", cfg, {"path": "/tmp/p"})

        # then
        written = json.loads((spec.result_dir / "settings.json").read_text(encoding="utf-8"))
        self.assertIn(f"{self.root}/runs/camp/.claude/rules/**", written["claudeMdExcludes"])
        self.assertIn(f"{self.root}/runs/camp/work/T13-baseline-r1/CLAUDE.local.md", written["claudeMdExcludes"])


class PilotCheckInstructionTest(unittest.TestCase):
    def seed(self, root: Path, main: list[dict[str, Any]], init: dict[str, Any], isolated: bool = True) -> Path:
        spec = matrix.make_spec(root, "camp", "T13", "baseline", 1)
        folder = spec.result_dir
        matrix.write_json(folder / "run.json", {"run_id": spec.run_id, "status": "complete", "plugin": {"path": VARIANT_PLUGIN["path"]}})
        stream = [init, {"type": "result", "is_error": False}]
        (folder / "stream.jsonl").write_text("\n".join(json.dumps(event) for event in stream) + "\n", encoding="utf-8")
        (folder / "transcripts").mkdir()
        (folder / "transcripts" / "main.jsonl").write_text("\n".join(json.dumps(event) for event in main) + "\n", encoding="utf-8")
        argv = command.build_command(command.HarnessConfig(), TASK, command.validate_variant({"name": "b", "ref": "HEAD"}), "p", "/tmp/p", folder)
        matrix.write_json(folder / "command.json", {"argv": argv, "cwd": TRIAL_REPO})
        matrix.write_json(folder / "env.json", {"instruction_isolation": runner.INSTRUCTION_ISOLATION} if isolated else {})
        return folder

    def check(self, main: list[dict[str, Any]], init: dict[str, Any], isolated: bool = True) -> str:
        with tempfile.TemporaryDirectory() as tmp:
            self.seed(Path(tmp), main, init, isolated)
            out = io.StringIO()
            pilot_check.pilot_check(Path(tmp), "camp", frozenset(), out)
            return out.getvalue()

    def test_사용자_규칙_파일을_읽은_기록은_실패하고_파일_경로를_밝힌다(self):
        """사용자 규칙 파일이 지침 첨부에 있으면 FAIL 줄에 그 경로가 나오고 프로젝트 파일만 있으면 PASS이다."""
        # given
        dirty = [instructions((USER_RULE, "User"), (PROJECT_FILE, "Project"))]
        clean = [instructions((PROJECT_FILE, "Project"))]

        # when
        dirty_out, clean_out = self.check(dirty, init_event()), self.check(clean, init_event())

        # then
        self.assertIn(f"FAIL no user-level memory or rule file loaded: {USER_RULE}", dirty_out)
        self.assertNotIn(PROJECT_FILE, dirty_out)
        self.assertIn("PASS no user-level memory or rule file loaded", clean_out)

    def test_저장소_밖_상위_폴더의_Project_유형_규칙_파일도_실패하고_경로를_밝힌다(self):
        """User가 아닌 Project 유형이라도 저장소와 플러그인 밖 경로면 FAIL 줄에 나오고, 저장소와 플러그인 안 파일은 PASS이다."""
        # given
        dirty = [instructions((ANCESTOR_RULE, "Project"), (PROJECT_FILE, "Project"))]
        clean = [instructions((PROJECT_FILE, "Project"), ("/tmp/work/export/rules/a.md", "Project"))]

        # when
        dirty_out, clean_out = self.check(dirty, init_event()), self.check(clean, init_event())

        # then
        self.assertIn(f"FAIL no instruction file outside the trial repo and the exported plugin: {ANCESTOR_RULE}", dirty_out)
        self.assertNotIn(PROJECT_FILE, dirty_out)
        self.assertIn("PASS no instruction file outside the trial repo and the exported plugin", clean_out)

    def test_init_이벤트에_자동_메모리_경로가_있으면_실패한다(self):
        """memory_paths.auto가 있는 실행은 FAIL 줄에 그 경로가 나오고 없는 실행은 PASS이다."""
        # given
        memory = {"auto": "/home/test/.claude/projects/demo/memory/"}

        # when
        dirty_out, clean_out = self.check([], init_event(memory)), self.check([], init_event())

        # then
        self.assertIn(f"FAIL no auto memory path in the init event: {memory['auto']}", dirty_out)
        self.assertIn("PASS no auto memory path in the init event", clean_out)

    def test_env_json에_자동_메모리_끔이_없으면_실패한다(self):
        """격리 기록이 없는 env.json은 자동 메모리 끔 항목이 FAIL이고 있으면 PASS이다."""
        # given
        # when
        without, with_record = self.check([], init_event(), isolated=False), self.check([], init_event())

        # then
        self.assertIn("FAIL auto memory switched off for the run", without)
        self.assertIn("PASS auto memory switched off for the run", with_record)

    def test_지침_첨부가_아닌_이벤트는_무시하고_사용자_파일만_모은다(self):
        """다른 형태의 이벤트가 섞여 있어도 오류 없이 사용자 파일 경로만 반환한다."""
        # given
        events = [instructions((USER_RULE, "User")), {"type": "user"}, {"attachment": "text"}]

        # when
        found = metrics.user_instruction_files(events)

        # then
        self.assertEqual(found, [USER_RULE])


if __name__ == "__main__":
    unittest.main()
