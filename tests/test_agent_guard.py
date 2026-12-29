from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


REPO_ROOT = Path(__file__).resolve().parents[1]
GUARD = REPO_ROOT / "scripts/agent_guard.py"
HOOKS = json.loads((REPO_ROOT / "hooks/codex-hooks.json").read_text(encoding="utf-8"))["hooks"]


class AgentGuardTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()
        self.claude_home = self.base / "claude"
        self.codex_home = self.base / "codex"
        self.project = self.base / "project"
        self.project.mkdir()
        self.state = self.base / "state"
        self.session_id = None
        self.bin = self.base / "bin"
        self.bin.mkdir()
        levels = [{"effort": "high"}, {"effort": "xhigh"}]
        catalog = {"models": [{"slug": model, "visibility": "list", "supported_reasoning_levels": levels}
                              for model in ("gpt-6-luna", "gpt-6.2-sol", "gpt-6.1-terra", "gpt-6.3-astra")] + [
            {"slug": "codex-demo-high", "visibility": "list", "supported_reasoning_levels": [{"effort": "high"}]}]}
        executable = self.bin / "codex"
        executable.write_text(f"#!{sys.executable}\nprint({json.dumps(json.dumps(catalog))})\n")
        executable.chmod(0o755)

    def decide(self, host: str, tool_input, event_name: str = "PreToolUse", **extra_env: str) -> str | None:
        output = self.output(host, tool_input, event_name, **extra_env)
        return None if output is None else output["permissionDecision"]

    def hook_env(self, host: str, **extra_env: str) -> dict[str, str]:
        env = {"PATH": f"{self.bin}{os.pathsep}{os.environ.get('PATH', '')}", "CLAUDE_CONFIG_DIR": str(self.claude_home),
               "CODEX_HOME": str(self.codex_home), "CLAUDE_PROJECT_DIR": str(self.project),
               "XDG_STATE_HOME": str(self.state), **extra_env}
        if host == "codex":
            env["PLUGIN_ROOT"] = str(REPO_ROOT)
        return env

    def output(self, host: str, tool_input, event_name: str = "PreToolUse", **extra_env: str) -> dict | None:
        event = {"hook_event_name": event_name, "tool_name": "Agent", "cwd": str(self.project), "tool_input": tool_input}
        if hasattr(self, "transcript"):
            event["transcript_path"] = str(self.transcript)
        if self.session_id:
            event["session_id"] = self.session_id
        result = subprocess.run([sys.executable, str(GUARD)], input=json.dumps(event), env=self.hook_env(host, **extra_env),
                                capture_output=True, text=True, check=True)
        if not result.stdout.strip():
            return None
        output = json.loads(result.stdout)["hookSpecificOutput"]
        self.assertEqual("PreToolUse", output["hookEventName"])
        return output

    def write(self, path: Path, text: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def test_Claude에서는_내장_에이전트와_종류를_비운_호출을_거부하고_나머지는_통과시킨다(self):
        """Mod 없이 이 훅만 있어도 general-purpose, Explore, Plan, claude(대소문자 무시)와 종류가 없는 새 호출은 거부하고 plugin scout 등은 통과한다."""
        # Given
        denied_names = ("general-purpose", "Explore", "plan", "CLAUDE")
        allowed_names = ("fork", "claude-code-guide", "hei5enbug-agent-setup:scout", "reviewer")

        # When
        denied = {name: self.output("claude", {"subagent_type": name, "prompt": "x"}) for name in denied_names}
        omitted = self.output("claude", {"prompt": "x"})
        empty = self.output("claude", {"subagent_type": "", "prompt": "x"})
        allowed = {name: self.decide("claude", {"subagent_type": name, "prompt": "x"}) for name in allowed_names}

        # Then
        for output in (*denied.values(), omitted, empty):
            self.assertEqual("deny", output["permissionDecision"])
            self.assertIn("built-in agent is disabled while hei5enbug-agent-setup is installed", output["permissionDecisionReason"])
        self.assertEqual({name: None for name in allowed_names}, allowed)

    def test_Claude에서_종류가_없어도_이어_가는_호출과_꺼진_agent_guard는_거부하지_않는다(self):
        """resume이 있는 호출은 이전 시작에서 이미 검사했으므로 통과하고, agent_guard가 꺼지면 내장 에이전트도 출력이 없다."""
        # When
        resumed = self.decide("claude", {"prompt": "x", "resume": "agent-old"})
        off = self.decide("claude", {"subagent_type": "general-purpose"}, CLAUDE_PLUGIN_OPTION_AGENT_GUARD="false")
        non_object = self.decide("claude", "general-purpose")

        # Then
        self.assertEqual((None, None, None), (resumed, off, non_object))

    def test_거부_이름_목록은_훅과_Mod와_사용자_설정_규칙이_같다(self):
        """훅이 읽는 목록, Mod의 HIDDEN_AGENTS 정규식, 사용자 설정에 쓰는 Agent 거부 규칙이 한 이름 집합에서 벗어나면 실패한다."""
        # Given
        mod = (REPO_ROOT / "hooks/mod/agents.js").read_text(encoding="utf-8")
        pattern = re.search(r"const HIDDEN_AGENTS = /\^\(([^)]*)\)\$/i;", mod)
        sys.path.insert(0, str(REPO_ROOT / "scripts"))
        import built_in_agents
        import host_settings

        # When
        mod_names = {name.casefold() for name in pattern.group(1).split("|")}
        hook_names = {name.casefold() for name in built_in_agents.NAMES}
        rule_names = {rule.removeprefix("Agent(").removesuffix(")").casefold() for rule in host_settings.BUILT_IN_AGENT_DENIES}

        # Then
        self.assertEqual(mod_names, hook_names)
        self.assertEqual(mod_names, rule_names)

    def test_Codex_내장_에이전트와_종류를_비운_호출은_거부한다(self):
        """default로 실행되는 빈 종류, default, explorer, 역할 파일이 없는 worker는 거부한다."""
        # Given
        self.write(self.codex_home / "agents" / "explorer.toml", 'name = "explorer"\n')

        # When
        decisions = [self.decide("codex", {"message": "x"})] + [
            self.decide("codex", {"agent_type": name, "message": "x"}) for name in ("default", "explorer", "worker", "scout")
        ]

        # Then
        self.assertEqual(["deny"] * 5, decisions)

    def test_Codex_설치_역할은_고정된_모델과_effort를_넘기면_허용하고_다른_쌍은_거부한다(self):
        """고정된 역할은 레지스트리의 모델과 effort를 넘기고, 정의만 있는 사용자 에이전트는 그대로 허용한다. 레지스트리와 다른 쌍을 넘긴 designer는 거부한다."""
        # Given
        self.write(self.codex_home / "agents" / "scout.toml", (REPO_ROOT / "standalone-agents/codex-scout.toml").read_text())
        self.write(self.codex_home / "agents" / "worker.toml", (REPO_ROOT / "standalone-agents/codex-worker.toml").read_text())
        self.write(self.codex_home / "agents" / "designer.toml", (REPO_ROOT / "standalone-agents/codex-designer.toml").read_text())
        self.write(
            self.codex_home / "agents" / "reviewer.toml",
            (REPO_ROOT / "standalone-agents/codex-reviewer.toml").read_text(),
        )
        self.write(self.project / ".codex" / "agents" / "pr-code-reviewer.toml", 'name = "pr_code_reviewer"\n')
        pinned = {
            "scout": ("gpt-6-luna", "high"),
            "worker": ("gpt-6-luna", "high"),
            "designer": ("gpt-6.1-sol", "xhigh"),
            "reviewer": ("gpt-6.1-terra", "high"),
        }

        # When
        decisions = [
            self.decide("codex", {"agent_type": name, "model": pinned[name][0], "reasoning_effort": pinned[name][1]})
            for name in pinned
        ] + [
            self.decide("codex", {"agent_type": "pr_code_reviewer"}),
            self.decide("codex", {"agent_type": "designer", "model": "gpt-6.1-sol", "reasoning_effort": "medium"}),
        ]

        # Then
        self.assertEqual([None] * 5 + ["deny"], decisions)

    def test_Codex_토글이_꺼짐_값이면_내장_에이전트도_출력하지_않는다(self):
        """HEI5ENBUG_AGENT_GUARD가 false, 0, off, no(대소문자 무시)이면 거부 대상 호출에도 출력이 없다."""
        # Given
        values = ("false", "0", "off", "no", "OFF", "False")

        # When
        decisions = {value: self.decide("codex", {"agent_type": "default"}, HEI5ENBUG_AGENT_GUARD=value) for value in values}

        # Then
        self.assertEqual({value: None for value in values}, decisions)

    def test_Luna는_사용자가_고정한_버전과_high_또는_xhigh만_명시할_수_있다(self):
        """정의된 역할이 다른 Luna 버전이나 medium을 지정하면 거부하고 고정 모델의 high와 xhigh만 허용한다."""
        # Given
        self.write(self.codex_home / "agents" / "custom.toml", 'name = "custom"\n')
        inputs = [
            {"agent_type": "custom", "model": "gpt-5.6-luna", "reasoning_effort": "xhigh"},
            {"agent_type": "custom", "model": "gpt-6-luna", "reasoning_effort": "medium"},
            {"agent_type": "custom", "model": "gpt-6-luna", "reasoning_effort": "high"},
            {"agent_type": "custom", "model": "gpt-6-luna", "reasoning_effort": "xhigh"},
        ]

        # When
        decisions = [self.decide("codex", value) for value in inputs]

        # Then
        self.assertEqual(["deny", "deny", None, None], decisions)

    def test_Codex_고정된_역할은_레지스트리의_모델과_effort_쌍만_허용하고_나머지는_거부한다(self):
        """scout은 기본 쌍 gpt-6-luna와 high만 허용하고, 레지스트리의 대체 쌍 claude-sonnet-5-6와 medium을 포함해 모델이나 effort를 빼거나 다른 쌍이면 거부하며, 거부 이유에 러너 대체 명령을 적는다."""
        # Given
        self.write(self.codex_home / "agents" / "scout.toml", 'name = "scout"\n')
        inputs = [
            {"agent_type": "scout"},
            {"agent_type": "scout", "model": "gpt-6-luna"},
            {"agent_type": "scout", "model": "gpt-6-luna", "reasoning_effort": "medium"},
            {"agent_type": "scout", "model": "gpt-6-luna", "reasoning_effort": "high"},
            {"agent_type": "scout", "model": "claude-sonnet-5-6", "reasoning_effort": "medium"},
            {"agent_type": "scout", "model": "gpt-6.1-sol", "reasoning_effort": "xhigh"},
        ]

        # When
        decisions = [self.decide("codex", value) for value in inputs]

        # Then
        self.assertEqual(["deny", "deny", "deny", None, "deny", "deny"], decisions)

    def test_Codex_scout_designer_reviewer는_high와_xhigh를_허용하고_그_밖의_effort는_거부한다(self):
        """scout과 reviewer는 high와 xhigh를 허용하고, designer는 xhigh만 허용한다."""
        # Given
        roles = {"scout": "gpt-6-luna", "designer": "gpt-6.1-sol", "reviewer": "gpt-6.1-terra"}
        for name in roles:
            self.write(self.codex_home / "agents" / f"{name}.toml", f'name = "{name}"\n')
        efforts = ["high", "xhigh", "medium", "max"]

        # When
        decisions = {
            name: [self.decide("codex", {"agent_type": name, "model": model, "reasoning_effort": effort}) for effort in efforts]
            for name, model in roles.items()
        }

        # Then
        self.assertEqual({"scout": [None, None, "deny", "deny"], "designer": ["deny", None, "deny", "deny"],
                          "reviewer": [None, None, "deny", "deny"]}, decisions)

    def test_Codex_worker는_설정한_effort부터_xhigh까지만_허용한다(self):
        """high 설정은 high와 xhigh를 허용하고, xhigh 설정은 xhigh만 허용하며, 그 밖의 effort는 거부한다."""
        # Given
        self.write(self.codex_home / "agents" / "worker.toml", 'name = "worker"\n')
        efforts = ["medium", "high", "xhigh", "max"]

        # When
        decisions = {}
        for configured in ("high", "xhigh"):
            self.save_worker_options({"codex_worker_model": "gpt-6-luna", "codex_worker_effort": configured})
            decisions[configured] = [
                self.decide("codex", {"agent_type": "worker", "model": "gpt-6-luna", "reasoning_effort": effort})
                for effort in efforts
            ]

        # Then
        self.assertEqual(["deny", None, None, "deny"], decisions["high"])
        self.assertEqual(["deny", "deny", None, "deny"], decisions["xhigh"])

    def test_새_Codex_모델은_목록에서_지원하는_effort만_허용한다(self):
        """고정 목록에 없는 high 전용 모델은 xhigh 작업자 시작을 거부한다."""
        # Given
        self.write(self.codex_home / "agents" / "worker.toml", 'name = "worker"\n')
        self.save_worker_options({"codex_worker_model": "codex-demo-high", "codex_worker_effort": "high"})

        # When
        decisions = [self.decide("codex", {"agent_type": "worker", "model": "codex-demo-high", "reasoning_effort": effort})
                     for effort in ("high", "xhigh")]

        # Then
        self.assertEqual([None, "deny"], decisions)

    def test_Codex_browser_reader는_고정_쌍만_허용한다(self):
        """브라우저 조회 역할은 Luna high로만 시작할 수 있다."""
        # Given
        cases = [
            ("browser-reader", "gpt-6-luna", "high", None),
            ("browser-reader", "gpt-6-luna", "xhigh", "deny"),
            ("browser-reader", "gpt-6.1-terra", "high", "deny"),
            ("advisor", "gpt-6.2-astra", "xhigh", "deny"),
            ("advisor", "gpt-6.2-astra", "high", "deny"),
            ("advisor", "gpt-6-luna", "xhigh", "deny"),
        ]
        for name in ("browser-reader",):
            self.write(self.codex_home / "agents" / f"{name}.toml", f'name = "{name}"\n')

        # When
        decisions = [
            self.decide("codex", {"agent_type": name, "model": model, "reasoning_effort": effort})
            for name, model, effort, _ in cases
        ]

        # Then
        self.assertEqual([expected for _, _, _, expected in cases], decisions)

    def test_Codex_선언된_역할_파일의_고정_쌍만_허용한다(self):
        """플러그인 캐시의 model-roles.json에 선언된 역할은 선언된 모델과 effort만 허용한다."""
        # Given
        self.write(self.codex_home / "agents" / "example_scout.toml", 'name = "example_scout"\n')
        self.write(
            self.codex_home / "plugins/cache/market/example-plugin/1.0.0/.codex-plugin/model-roles.json",
            json.dumps({"version": 1, "agents": {"example_scout": {"model": "gpt-6.1-sol", "effort": "xhigh"}}}),
        )

        # When
        allowed = self.decide("codex", {"agent_type": "example_scout", "model": "gpt-6.1-sol", "reasoning_effort": "xhigh"})
        denied = self.decide("codex", {"agent_type": "example_scout", "model": "gpt-6.1-sol", "reasoning_effort": "high"})

        # Then
        self.assertIsNone(allowed)
        self.assertEqual("deny", denied)

    def test_Codex_대체_쌍은_선언된_역할과_레지스트리_역할_모두_거부하고_러너_대체_명령을_알린다(self):
        """선언된 역할과 레지스트리 역할의 대체 쌍은 Codex에서 띄울 수 없으므로 거부하고, 거부 이유에 role_runner agent 대체 명령을 적는다."""
        # Given
        self.write(self.codex_home / "agents" / "example_scout.toml", 'name = "example_scout"\n')
        self.write(self.codex_home / "agents" / "scout.toml", (REPO_ROOT / "standalone-agents/codex-scout.toml").read_text())
        self.write(
            self.codex_home / "plugins/cache/market/example-plugin/1.0.0/.codex-plugin/model-roles.json",
            json.dumps({"version": 1, "agents": {"example_scout": {
                "model": "gpt-6.1-sol", "effort": "xhigh", "fallback": {"model": "claude-opus-5-6", "effort": "high"},
            }}}),
        )

        # When
        declared_primary = self.decide("codex", {"agent_type": "example_scout", "model": "gpt-6.1-sol", "reasoning_effort": "xhigh"})
        declared_fallback = self.output("codex", {"agent_type": "example_scout", "model": "claude-opus-5-6", "reasoning_effort": "high"})
        registry_fallback = self.output("codex", {"agent_type": "scout", "model": "claude-haiku-5-5", "reasoning_effort": "medium"})

        # Then
        self.assertIsNone(declared_primary)
        self.assertEqual("deny", declared_fallback["permissionDecision"])
        self.assertIn(f"{REPO_ROOT}/scripts/role_runner.py agent --name example_scout --fallback", declared_fallback["permissionDecisionReason"])
        self.assertEqual("deny", registry_fallback["permissionDecision"])
        self.assertIn(f"{REPO_ROOT}/scripts/role_runner.py agent --name scout --fallback", registry_fallback["permissionDecisionReason"])

    def test_Codex_유효하지_않은_선언_파일은_그_역할을_모두_거부한다(self):
        """모델이 고정값이 아닌 선언 파일은 파일이 이름 붙인 역할을 모두 거부하고, 다른 역할은 영향받지 않는다."""
        # Given
        self.write(self.codex_home / "agents" / "example_scout.toml", 'name = "example_scout"\n')
        self.write(self.codex_home / "agents" / "example_worker.toml", 'name = "example_worker"\n')
        self.write(
            self.codex_home / "plugins/cache/market/example-plugin/1.0.0/.codex-plugin/model-roles.json",
            json.dumps({
                "version": 1,
                "agents": {
                    "example_scout": {"model": "gpt-6.1-sol", "effort": "xhigh"},
                    "example_worker": {"model": "gpt-4.1-mini", "effort": "xhigh"},
                },
            }),
        )

        # When
        scout = self.decide("codex", {"agent_type": "example_scout", "model": "gpt-6.1-sol", "reasoning_effort": "xhigh"})
        worker = self.decide("codex", {"agent_type": "example_worker", "model": "gpt-4.1-mini", "reasoning_effort": "xhigh"})
        custom = self.decide("codex", {"agent_type": "example_scout", "model": "gpt-6.1-sol"})

        # Then
        self.assertEqual("deny", scout)
        self.assertEqual("deny", worker)
        self.assertEqual("deny", custom)

    def test_Codex_레지스트리에_등록된_역할은_선언_파일이_고정값을_바꾸지_못한다(self):
        """worker는 레지스트리의 gpt-6-luna와 high만 허용하고, 플러그인 선언이 다른 쌍을 주더라도 무시한다."""
        # Given
        self.write(self.codex_home / "agents" / "worker.toml", 'name = "worker"\n')
        self.write(
            self.codex_home / "plugins/cache/market/example-plugin/1.0.0/.codex-plugin/model-roles.json",
            json.dumps({"version": 1, "agents": {"worker": {"model": "gpt-6.1-sol", "effort": "high"}}}),
        )

        # When
        registry_pair = self.decide("codex", {"agent_type": "worker", "model": "gpt-6-luna", "reasoning_effort": "high"})
        declared_pair = self.decide("codex", {"agent_type": "worker", "model": "gpt-6.1-sol", "reasoning_effort": "high"})

        # Then
        self.assertIsNone(registry_pair)
        self.assertEqual("deny", declared_pair)

    def save_worker_options(self, options: dict) -> None:
        self.write(
            self.claude_home / "settings.json",
            json.dumps({"pluginConfigs": {"hei5enbug-agent-setup@hei5enbug": {"options": options}}}),
        )

    def test_Codex_worker는_사용자가_저장한_모델과_effort만_허용하고_이전_쌍은_거부한다(self):
        """Sol을 저장하면 Sol과 high로 worker를 띄울 수 있고 Luna는 거부한다."""
        # Given
        self.write(self.codex_home / "agents" / "worker.toml", (REPO_ROOT / "standalone-agents/codex-worker.toml").read_text())
        self.save_worker_options({"codex_worker_model": "gpt-6.2-sol", "codex_worker_effort": "high"})

        # When
        configured = self.decide("codex", {"agent_type": "worker", "model": "gpt-6.2-sol", "reasoning_effort": "high"})
        previous = self.decide("codex", {"agent_type": "worker", "model": "gpt-6-luna", "reasoning_effort": "high"})

        # Then
        self.assertIsNone(configured)
        self.assertEqual("deny", previous)

    def test_Codex_worker는_gpt_6_1_terra를_고정하면_그_모델의_high와_xhigh만_허용한다(self):
        """Terra를 저장하면 Terra의 high와 xhigh만 허용하고 Luna는 거부한다."""
        # Given
        self.write(self.codex_home / "agents" / "worker.toml", (REPO_ROOT / "standalone-agents/codex-worker.toml").read_text())
        self.save_worker_options({"codex_worker_model": "gpt-6.1-terra", "codex_worker_effort": "high"})

        # When
        decisions = [self.decide("codex", {"agent_type": "worker", "model": model, "reasoning_effort": effort})
                     for model, effort in (("gpt-6.1-terra", "high"), ("gpt-6.1-terra", "xhigh"), ("gpt-6-luna", "high"))]

        # Then
        self.assertEqual([None, None, "deny"], decisions)

    def start_codex_session(self, session_id: str, **extra_env: str) -> None:
        env = {"PATH": f"{self.bin}{os.pathsep}{os.environ.get('PATH', '')}", "CLAUDE_CONFIG_DIR": str(self.claude_home),
               "CODEX_HOME": str(self.codex_home), "XDG_STATE_HOME": str(self.state),
               "PLUGIN_ROOT": str(REPO_ROOT), **extra_env}
        event = {"hook_event_name": "SessionStart", "source": "startup", "cwd": str(self.project), "session_id": session_id}
        subprocess.run([sys.executable, str(REPO_ROOT / "scripts/session_context.py")], input=json.dumps(event),
                       env=env, capture_output=True, text=True, check=True)
        self.session_id = session_id

    def test_Codex_worker는_세션_시작_뒤_저장값이_바뀌어도_시작_때_알린_쌍만_허용한다(self):
        """luna와 high로 시작한 세션에서 저장값을 gpt-6.2-sol과 high로 바꿔도 그 세션은 luna와 high를 허용하고 sol과 high를 거부한다."""
        # Given
        self.write(self.codex_home / "agents" / "worker.toml", (REPO_ROOT / "standalone-agents/codex-worker.toml").read_text())
        self.save_worker_options({"codex_worker_model": "gpt-6-luna", "codex_worker_effort": "high"})
        self.start_codex_session("session-one")
        self.save_worker_options({"codex_worker_model": "gpt-6.2-sol", "codex_worker_effort": "high"})

        # When
        announced = self.decide("codex", {"agent_type": "worker", "model": "gpt-6-luna", "reasoning_effort": "high"})
        changed = self.decide("codex", {"agent_type": "worker", "model": "gpt-6.2-sol", "reasoning_effort": "high"})

        # Then
        self.assertIsNone(announced)
        self.assertEqual("deny", changed)

    def worker_decisions(self, models, efforts, **extra_env):
        return {
            (model, effort): self.decide(
                "codex", {"agent_type": "worker", "model": model, "reasoning_effort": effort}, **extra_env
            )
            for model in models
            for effort in efforts
        }

    def test_Codex_worker는_auto이면_luna와_sol과_terra만_각자_high와_xhigh로_허용하고_그_밖은_거부한다(self):
        """auto이면 Luna와 Terra는 high와 xhigh를, Astra는 high만 허용한다."""
        # Given
        self.write(self.codex_home / "agents" / "worker.toml", (REPO_ROOT / "standalone-agents/codex-worker.toml").read_text())
        models = ("gpt-6-luna", "gpt-6.3-astra", "gpt-6.2-sol", "gpt-6.1-terra", "gpt-6.1-sol", "gpt-6.2-astra", "claude-sonnet-5-6", "gpt-4.1-mini")
        efforts = ("medium", "high", "xhigh", "max")
        inputs = {(model, effort): {"agent_type": "worker", "model": model, "reasoning_effort": effort}
                  for model in models for effort in efforts}
        with mock.patch.object(sys, "path", [str(GUARD.parent), *sys.path]), mock.patch.object(sys, "dont_write_bytecode", True):
            import agent_guard

        # When
        allowed = {}
        for saved in (False, True):
            if saved:
                self.save_worker_options({"codex_worker_model": "auto", "codex_worker_effort": "high"})
            with mock.patch.dict(os.environ, self.hook_env("codex"), clear=True):
                allowed[saved] = {pair: agent_guard.denial({"cwd": str(self.project), "tool_input": tool_input}) is None
                                  for pair, tool_input in inputs.items()}
        denied_cli = self.output("codex", inputs["gpt-6.2-sol", "medium"])

        # Then
        expected = {
            (model, effort): (model in ("gpt-6-luna", "gpt-6.1-terra") and effort in ("high", "xhigh"))
            or (model == "gpt-6.3-astra" and effort == "high")
            for model, effort in inputs
        }
        self.assertEqual(allowed, {False: expected, True: expected})
        self.assertEqual(denied_cli["permissionDecision"], "deny")
        self.assertTrue(denied_cli["permissionDecisionReason"])

    def test_Codex_worker는_auto에서도_설정한_effort부터만_허용한다(self):
        """auto와 xhigh 설정이면 Luna와 Terra의 xhigh만 허용한다."""
        # Given
        self.write(self.codex_home / "agents" / "worker.toml", (REPO_ROOT / "standalone-agents/codex-worker.toml").read_text())
        self.save_worker_options({"codex_worker_model": "auto", "codex_worker_effort": "xhigh"})

        # When
        decisions = self.worker_decisions(("gpt-6-luna", "gpt-6.3-astra", "gpt-6.1-terra"), ("high", "xhigh"))

        # Then
        self.assertEqual(
            {("gpt-6-luna", "high"): "deny", ("gpt-6-luna", "xhigh"): None,
             ("gpt-6.3-astra", "high"): "deny", ("gpt-6.3-astra", "xhigh"): "deny",
             ("gpt-6.1-terra", "high"): "deny", ("gpt-6.1-terra", "xhigh"): None},
            decisions,
        )

    def test_Codex_worker는_고정_모델이면_그_모델만_허용한다(self):
        """gpt-6-luna 고정이면 gpt-6.2-sol을, gpt-6.2-sol 고정이면 gpt-6-luna를 거부한다."""
        # Given
        self.write(self.codex_home / "agents" / "worker.toml", (REPO_ROOT / "standalone-agents/codex-worker.toml").read_text())

        # When
        allowed = {}
        for fixed in ("gpt-6-luna", "gpt-6.2-sol"):
            self.save_worker_options({"codex_worker_model": fixed, "codex_worker_effort": "high"})
            decisions = self.worker_decisions(("gpt-6-luna", "gpt-6.2-sol"), ("high",))
            allowed[fixed] = sorted(model for (model, _), decision in decisions.items() if decision is None)

        # Then
        self.assertEqual({"gpt-6-luna": ["gpt-6-luna"], "gpt-6.2-sol": ["gpt-6.2-sol"]}, allowed)

    def test_Codex_worker는_Claude를_고정하면_다른_모델로_전환하지_않는다(self):
        """Claude 모델을 고정하면 실행기를 사용하고 Codex에서 GPT 작업자로 대체하지 않는다."""
        # Given
        self.write(self.codex_home / "agents" / "worker.toml", (REPO_ROOT / "standalone-agents/codex-worker.toml").read_text())
        self.save_worker_options({"codex_worker_model": "claude-sonnet-5-6", "codex_worker_effort": "high"})

        # When
        decisions = self.worker_decisions(("gpt-6-luna", "gpt-6.2-sol", "claude-sonnet-5-6"), ("high",))

        # Then
        self.assertEqual(
            {("gpt-6-luna", "high"): "deny", ("gpt-6.2-sol", "high"): "deny", ("claude-sonnet-5-6", "high"): "deny"},
            decisions,
        )

    def test_고정한_Fable도_사용자가_금지하면_시작하지_않는다(self):
        """사용자 금지는 지정한 Fable 작업자보다 우선하고 거부 사유가 금지로 읽은 문장을 보여 준다."""
        # Given
        self.transcript = self.base / "history.jsonl"
        self.write(self.transcript, json.dumps({"type": "user", "message": {"role": "user", "content": "Do not use Fable."}}))
        call = {"subagent_type": "hei5enbug-agent-setup:worker", "model": "claude-fable-5-2"}

        # When
        outputs = [self.output("claude", call),
                   self.output("claude", {"subagent_type": "hei5enbug-agent-setup:advisor"}),
                   self.output("claude", {"subagent_type": "hei5enbug-agent-setup:worker"},
                               CLAUDE_PLUGIN_OPTION_IMPLEMENTATION_WORKER="claude-fable-5-2")]

        # Then
        self.assertEqual(["deny"] * 3, [output["permissionDecision"] for output in outputs])
        self.assertIn('"Do not use Fable."', outputs[0]["permissionDecisionReason"])

    def test_Claude에서는_worker_설정_값과_무관하게_훅이_출력하지_않는다(self):
        """Codex worker 설정이 auto여도 Claude 호스트의 에이전트 호출에는 훅 출력이 없다."""
        # Given
        self.save_worker_options({"codex_worker_model": "auto", "codex_worker_effort": "high"})

        # When
        decision = self.decide("claude", {"subagent_type": "hei5enbug-agent-setup:worker", "model": "gpt-6.2-sol"})

        # Then
        self.assertIsNone(decision)

    def test_Codex_worker는_세션_기록이_없으면_현재_저장값을_따른다(self):
        """이 세션 id의 기록이 없으면 저장된 gpt-6.2-sol과 high를 허용하고 기본 쌍은 거부한다."""
        # Given
        self.write(self.codex_home / "agents" / "worker.toml", (REPO_ROOT / "standalone-agents/codex-worker.toml").read_text())
        self.start_codex_session("session-one")
        self.save_worker_options({"codex_worker_model": "gpt-6.2-sol", "codex_worker_effort": "high"})
        self.session_id = "session-two"

        # When
        live = self.decide("codex", {"agent_type": "worker", "model": "gpt-6.2-sol", "reasoning_effort": "high"})
        previous = self.decide("codex", {"agent_type": "worker", "model": "gpt-6-luna", "reasoning_effort": "high"})

        # Then
        self.assertIsNone(live)
        self.assertEqual("deny", previous)

    def test_Codex_worker는_세션_기록이_깨졌거나_허용되지_않는_쌍이면_현재_저장값을_따른다(self):
        """JSON이 깨진 기록과 목록에 없는 모델의 기록은 무시하고 저장된 gpt-6.2-sol과 high를 허용한다."""
        # Given
        self.write(self.codex_home / "agents" / "worker.toml", (REPO_ROOT / "standalone-agents/codex-worker.toml").read_text())
        self.save_worker_options({"codex_worker_model": "gpt-6.2-sol", "codex_worker_effort": "high"})
        records = self.state / "hei5enbug-agent-setup" / "worker-settings"
        self.write(records / "codex-corrupt.json", "{not json")
        self.write(records / "codex-unlisted.json", json.dumps({"model": "gpt-4.1-mini", "effort": "high"}))
        request = {"agent_type": "worker", "model": "gpt-6.2-sol", "reasoning_effort": "high"}

        # When
        decisions = []
        for session_id in ("corrupt", "unlisted"):
            self.session_id = session_id
            decisions.append(self.decide("codex", request))

        # Then
        self.assertEqual([None, None], decisions)

    def test_Codex_worker는_환경_변수가_저장된_값보다_우선한다(self):
        """HEI5ENBUG_CODEX_WORKER_EFFORT가 저장된 effort를 덮으면 그 쌍을 허용하고 저장된 쌍은 거부한다."""
        # Given
        self.write(self.codex_home / "agents" / "worker.toml", 'name = "worker"\n')
        self.save_worker_options({"codex_worker_model": "gpt-6.2-sol", "codex_worker_effort": "high"})
        env = {"HEI5ENBUG_CODEX_WORKER_EFFORT": "xhigh"}

        # When
        override = self.decide("codex", {"agent_type": "worker", "model": "gpt-6.2-sol", "reasoning_effort": "xhigh"}, **env)
        saved = self.decide("codex", {"agent_type": "worker", "model": "gpt-6.2-sol", "reasoning_effort": "high"}, **env)

        # Then
        self.assertIsNone(override)
        self.assertEqual("deny", saved)

    def test_Codex_worker는_저장값이_잘못되면_다른_모델로_바꾸지_않는다(self):
        """저장된 모델을 사용할 수 없으면 다른 모델로 전환하지 않고 설정을 고칠 때까지 위임을 막는다."""
        # Given
        self.write(self.codex_home / "agents" / "worker.toml", 'name = "worker"\n')
        self.save_worker_options({"codex_worker_model": "gpt-4.1-mini", "codex_worker_effort": "high"})

        # When
        decisions = self.worker_decisions(("gpt-6-luna", "gpt-6.2-sol", "gpt-6.1-terra", "gpt-4.1-mini"), ("high",))

        # Then
        self.assertEqual({("gpt-6-luna", "high"): "deny", ("gpt-6.2-sol", "high"): "deny",
                          ("gpt-6.1-terra", "high"): "deny", ("gpt-4.1-mini", "high"): "deny"}, decisions)

    def test_Codex_worker_역할_파일이_다른_쌍을_고정하면_저장된_쌍도_기존_메시지로_거부한다(self):
        """사용자가 고친 worker.toml이 다른 쌍을 고정하면 저장된 쌍으로 spawn해도 역할 파일 메시지로 거부한다."""
        # Given
        self.write(
            self.codex_home / "agents" / "worker.toml",
            'name = "worker"\nmodel = "gpt-6-luna"\nmodel_reasoning_effort = "xhigh"\n',
        )
        self.save_worker_options({"codex_worker_model": "gpt-6.2-sol", "codex_worker_effort": "high"})

        # When
        output = self.output("codex", {"agent_type": "worker", "model": "gpt-6.2-sol", "reasoning_effort": "high"})

        # Then
        self.assertEqual("deny", output["permissionDecision"])
        self.assertIn("pins `worker` to 'gpt-6-luna' with 'xhigh'", output["permissionDecisionReason"])

    def test_Codex_읽을_수_없거나_JSON이_깨진_역할_파일이_있으면_선언되지_않은_역할도_거부하고_그_파일을_이유에_적는다(self):
        """파일이 깨지면 어떤 역할이 고정되어야 하는지 알 수 없으므로, 정의만 있는 역할도 거부하고 깨진 파일 경로를 이유에 적는다."""
        # Given
        self.write(self.codex_home / "agents" / "custom.toml", 'name = "custom"\n')
        broken = self.codex_home / "plugins/cache/market/broken-plugin/1.0.0/.codex-plugin/model-roles.json"
        self.write(broken, "{not json")

        # When
        output = self.output("codex", {"agent_type": "custom"})

        # Then
        self.assertEqual("deny", output["permissionDecision"])
        self.assertIn(f"`{broken}` is not valid JSON", output["permissionDecisionReason"])

    def test_Codex_구조가_맞지_않거나_읽을_수_없는_역할_파일이_여럿이면_모두_이유에_적는다(self):
        """버전이 다른 파일과 파일 자리에 디렉터리가 있어 읽을 수 없는 파일을 모두 이유에 적고, 등록되지 않은 역할을 거부한다."""
        # Given
        self.write(self.codex_home / "agents" / "custom.toml", 'name = "custom"\n')
        wrong_version = self.codex_home / "plugins/cache/market/wrong-version/1.0.0/.codex-plugin/model-roles.json"
        self.write(wrong_version, json.dumps({"version": 2, "agents": {}}))
        unreadable = self.codex_home / "plugins/cache/market/unreadable/1.0.0/.codex-plugin/model-roles.json"
        unreadable.mkdir(parents=True)

        # When
        output = self.output("codex", {"agent_type": "custom"})

        # Then
        self.assertEqual("deny", output["permissionDecision"])
        self.assertIn(f"`{wrong_version}` has no version 1 agents object", output["permissionDecisionReason"])
        self.assertIn(f"`{unreadable}` cannot be read", output["permissionDecisionReason"])

    def test_Codex_깨진_역할_파일이_있어도_레지스트리_역할은_자신의_고정_쌍으로만_판단하고_다른_파일의_선언도_거부한다(self):
        """깨진 파일이 있으면 다른 파일이 선언한 역할은 고정 쌍이 맞아도 거부하고, scout은 레지스트리의 쌍과 자체 검사만 따른다."""
        # Given
        self.write(self.codex_home / "agents" / "example_scout.toml", 'name = "example_scout"\n')
        self.write(self.codex_home / "agents" / "scout.toml", 'name = "scout"\n')
        self.write(
            self.codex_home / "plugins/cache/market/example-plugin/1.0.0/.codex-plugin/model-roles.json",
            json.dumps({"version": 1, "agents": {"example_scout": {"model": "gpt-6.1-sol", "effort": "xhigh"}}}),
        )
        self.write(self.codex_home / "plugins/cache/market/broken-plugin/1.0.0/.codex-plugin/model-roles.json", "{not json")

        # When
        declared = self.output("codex", {"agent_type": "example_scout", "model": "gpt-6.1-sol", "reasoning_effort": "xhigh"})
        registry = self.decide("codex", {"agent_type": "scout", "model": "gpt-6-luna", "reasoning_effort": "high"})
        missing = self.output("codex", {"agent_type": "scout"})

        # Then
        self.assertEqual("deny", declared["permissionDecision"])
        self.assertIn("is not valid JSON", declared["permissionDecisionReason"])
        self.assertIsNone(registry)
        self.assertEqual("deny", missing["permissionDecision"])
        self.assertNotIn("unusable", missing["permissionDecisionReason"])

    def test_Codex_역할_파일이_모델이나_effort를_요청과_다르게_두면_그_파일을_이유에_적고_거부한다(self):
        """역할 파일이 model이나 model_reasoning_effort를 설정하면 설정된 값이 요청과 같아야 하고, 한쪽만 설정하면 그 값만 확인한다."""
        # Given
        role = self.codex_home / "agents" / "scout.toml"
        request = {"agent_type": "scout", "model": "gpt-6-luna", "reasoning_effort": "high"}
        cases = [
            ('name = "scout"\nmodel = "gpt-6.1-sol"\n', "deny"),
            ('name = "scout"\nmodel_reasoning_effort = "xhigh"\n', "deny"),
            ('name = "scout"\nmodel_reasoning_effort = "high"\n', None),
            ('name = "scout"\nmodel = "gpt-6-luna"\nmodel_reasoning_effort = "high"\n', None),
        ]
        for text, expected in cases:
            with self.subTest(text=text):
                # Given
                self.write(role, text)

                # When
                output = self.output("codex", request)

                # Then
                self.assertEqual(expected, None if output is None else output["permissionDecision"])
                if expected == "deny":
                    self.assertIn(str(role), output["permissionDecisionReason"])

    def test_Codex_캐시된_플러그인은_숫자로_가장_새_버전의_선언_파일만_읽는다(self):
        """같은 플러그인의 캐시 버전은 1.10.0이 1.9.0보다 새 버전이므로 1.9.0의 선언은 무시한다."""
        # Given
        self.write(self.codex_home / "agents" / "example_scout.toml", 'name = "example_scout"\n')
        self.write(
            self.codex_home / "plugins/cache/market/example-plugin/1.9.0/.codex-plugin/model-roles.json",
            json.dumps({"version": 1, "agents": {"example_scout": {"model": "gpt-6.1-sol", "effort": "xhigh"}}}),
        )
        self.write(
            self.codex_home / "plugins/cache/market/example-plugin/1.10.0/.codex-plugin/model-roles.json",
            json.dumps({"version": 1, "agents": {"example_linter": {"model": "gpt-6.1-sol", "effort": "high"}}}),
        )

        # When
        decision = self.decide("codex", {"agent_type": "example_scout", "model": "gpt-6-luna", "reasoning_effort": "high"})

        # Then
        self.assertIsNone(decision)

    def test_Codex_버전_이름이_숫자가_아니면_수정_시각이_가장_새_캐시만_읽는다(self):
        """버전 이름을 숫자로 읽을 수 없으면 수정 시각이 가장 새 캐시 디렉터리의 선언만 따른다."""
        # Given
        self.write(self.codex_home / "agents" / "example_scout.toml", 'name = "example_scout"\n')
        older = self.codex_home / "plugins/cache/market/example-plugin/nightly/.codex-plugin/model-roles.json"
        newer = self.codex_home / "plugins/cache/market/example-plugin/stable/.codex-plugin/model-roles.json"
        self.write(older, json.dumps({"version": 1, "agents": {"example_scout": {"model": "gpt-6.1-sol", "effort": "xhigh"}}}))
        self.write(newer, json.dumps({"version": 1, "agents": {"example_linter": {"model": "gpt-6.1-sol", "effort": "high"}}}))
        os.utime(older.parents[1], (1000, 1000))
        os.utime(newer.parents[1], (2000, 2000))

        # When
        decision = self.decide("codex", {"agent_type": "example_scout", "model": "gpt-6-luna", "reasoning_effort": "high"})

        # Then
        self.assertIsNone(decision)

    def test_Codex_토글이_비었거나_알_수_없는_값이면_계속_거부한다(self):
        """값이 없거나 빈 문자열이거나 인식할 수 없으면 기본값인 켜짐으로 읽는다."""
        # When
        decisions = [
            self.decide("codex", {"agent_type": "default"}),
            self.decide("codex", {"agent_type": "default"}, HEI5ENBUG_AGENT_GUARD=""),
            self.decide("codex", {"agent_type": "default"}, HEI5ENBUG_AGENT_GUARD="on"),
            self.decide("codex", {"agent_type": "default"}, HEI5ENBUG_AGENT_GUARD="maybe"),
        ]

        # Then
        self.assertEqual(["deny"] * 4, decisions)

    def test_Claude_옵션_환경_변수는_Codex_토글에_영향을_주지_않는다(self):
        """Codex 호스트는 CLAUDE_PLUGIN_OPTION_AGENT_GUARD를 읽지 않는다."""
        # When
        decision = self.decide("codex", {"agent_type": "default"}, CLAUDE_PLUGIN_OPTION_AGENT_GUARD="false")

        # Then
        self.assertEqual("deny", decision)

    def test_Agent_호출이_아니거나_입력을_해석할_수_없으면_막지_않는다(self):
        """다른 이벤트나 tool_input이 없는 입력은 판단하지 않고 그대로 통과시킨다."""
        # When
        other_event = self.decide("codex", {"agent_type": "default"}, event_name="PostToolUse")
        no_input = self.decide("codex", None)

        # Then
        self.assertIsNone(other_event)
        self.assertIsNone(no_input)

    def test_두_호스트_전용_훅_파일이_각자_Agent_호출_전에_가드를_실행한다(self):
        """Codex 전용 파일은 Agent|Task, Claude 전용 파일은 ^(Agent|Task)$ 매처로 같은 스크립트를 한 번씩 실행하고 공용 hooks.json에는 없다."""
        # When
        entries = [
            (group["matcher"], hook["command"])
            for group in HOOKS["PreToolUse"]
            for hook in group["hooks"]
            if "agent_guard.py" in hook["command"]
        ]

        claude_groups = json.loads((REPO_ROOT / "hooks/claude-hooks.json").read_text(encoding="utf-8"))["hooks"]["PreToolUse"]
        claude_entries = [(group["matcher"], hook["command"]) for group in claude_groups for hook in group["hooks"]]
        shared = (REPO_ROOT / "hooks/hooks.json").read_text(encoding="utf-8")

        # Then
        command = 'sh "${CLAUDE_PLUGIN_ROOT}/scripts/hook_python.sh" agent_guard.py'
        self.assertEqual([("Agent|Task", command)], entries)
        self.assertEqual([("^(Agent|Task)$", command)], claude_entries)
        self.assertNotIn("agent_guard.py", shared)


if __name__ == "__main__":
    unittest.main()
