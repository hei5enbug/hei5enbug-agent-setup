from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "scripts"))
import plugin_toggles  # noqa: E402
import role_runner  # noqa: E402

PLUGIN_KEY = "hei5enbug-agent-setup@hei5enbug"
CODEX_DEFAULT = ("auto", "high")
CLAUDE_DEFAULT = "medium"


class WorkerSettingTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()
        self.config = self.base / "claude config"
        self.config.mkdir()
        patcher = mock.patch.dict(
            os.environ,
            {"CLAUDE_CONFIG_DIR": str(self.config), "CODEX_HOME": str(self.base / "codex"), "HOME": str(self.base)},
            clear=True,
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        plugin_toggles.host_catalog.cache_clear()
        self.addCleanup(plugin_toggles.host_catalog.cache_clear)
        catalog = {"models": [{"slug": model, "visibility": "list", "supported_reasoning_levels": [{"effort": "high"}, {"effort": "xhigh"}]}
                              for model in ("gpt-6-luna", "gpt-6.2-sol", "gpt-6.1-sol", "gpt-6.1-terra", "gpt-6.3-astra")]}
        process = mock.patch("subprocess.run", return_value=mock.Mock(returncode=0, stdout=json.dumps(catalog)))
        process.start()
        self.addCleanup(process.stop)

    def save(self, options, key=PLUGIN_KEY):
        (self.config / "settings.json").write_text(
            json.dumps({"pluginConfigs": {key: {"options": options}}}), encoding="utf-8"
        )

    def resolve(self):
        model, effort, notice = plugin_toggles.worker_setting("codex")
        return (model, effort), notice

    def test_호스트가_제공하는_새_GPT_모델과_강도를_받는다(self):
        """호스트 목록에 있는 새 모델과 강도를 고정 목록이 거부하지 않는다."""
        # Given
        self.save({"codex_worker_model": "gpt-demo-new", "codex_worker_effort": "xhigh"})
        catalog = {"models": [{"slug": "gpt-demo-new", "visibility": "list", "supported_reasoning_levels": [{"effort": "high"}, {"effort": "xhigh"}]}]}

        # When
        with mock.patch("subprocess.run", return_value=mock.Mock(returncode=0, stdout=json.dumps(catalog))):
            pair, notice = self.resolve()

        # Then
        self.assertEqual(("gpt-demo-new", "xhigh"), pair)
        self.assertIsNone(notice)

    def test_숨겨진_모델이나_읽을_수_없는_목록은_고정_모델을_유지하고_중단을_알린다(self):
        """숨겨진 모델이나 목록 조회 실패는 고른 모델을 자동 경로로 바꾸지 않는다."""
        # Given
        catalog = {"models": [{"slug": "gpt-demo-hidden", "visibility": "hide", "supported_reasoning_levels": []}]}
        outputs = [("gpt-demo-hidden", mock.Mock(returncode=0, stdout=json.dumps(catalog))),
                   ("gpt-demo-new", mock.Mock(returncode=1, stdout=""))]

        # When
        outcomes = []
        for model, result in outputs:
            self.save({"codex_worker_model": model})
            plugin_toggles.host_catalog.cache_clear()
            with mock.patch("subprocess.run", return_value=result):
                outcomes.append(self.resolve())

        # Then
        for (model, _), (pair, notice) in zip(outputs, outcomes):
            self.assertEqual((model, "high"), pair)
            self.assertIn(model, notice)
            self.assertIn("stop", notice.lower())

    def test_목록에_있는_GPT_접두사_없는_모델도_받는다(self):
        """호스트가 새 접두사의 모델을 추가해도 고정 접두사 때문에 거부하지 않는다."""
        # Given
        self.save({"codex_worker_model": "codex-demo-new", "codex_worker_effort": "xhigh"})
        catalog = {"models": [{"slug": "codex-demo-new", "visibility": "list", "supported_reasoning_levels": [{"effort": "xhigh"}]}]}

        # When
        with mock.patch("subprocess.run", return_value=mock.Mock(returncode=0, stdout=json.dumps(catalog))):
            pair, notice = self.resolve()

        # Then
        self.assertEqual(("codex-demo-new", "xhigh"), pair)
        self.assertIsNone(notice)

    def test_정식_Claude_모델_이름의_버전_접미사를_받는다(self):
        """호스트가 정식 Claude 모델 이름에 버전 접미사를 사용해도 선택한다."""
        # Given
        self.save({"codex_worker_model": "claude-demo-9@v1"})

        # When
        with mock.patch("subprocess.run") as process:
            pair, notice = self.resolve()

        # Then
        self.assertEqual(("claude-demo-9@v1", "high"), pair)
        self.assertIsNone(notice)
        process.assert_not_called()

    def test_Codex는_저장된_설정이_없으면_매니페스트_기본값을_알림_없이_쓴다(self):
        """settings.json이 없으면 기본값인 auto와 high를 알림 없이 돌려준다."""
        # Given
        settings = self.config / "settings.json"

        # When
        with mock.patch("subprocess.run") as process:
            pair, notice = self.resolve()

        # Then
        self.assertFalse(settings.exists())
        self.assertEqual(CODEX_DEFAULT, pair)
        self.assertIsNone(notice)
        process.assert_not_called()

    def test_Codex는_저장된_옵션의_모델과_effort를_쓴다(self):
        """pluginConfigs의 hei5enbug-agent-setup@ 항목에 저장된 gpt-6.2-sol과 high를 돌려준다."""
        # Given
        self.save({"codex_worker_model": "gpt-6.2-sol", "codex_worker_effort": "high", "agent_guard": True})

        # When
        pair, notice = self.resolve()

        # Then
        self.assertEqual(("gpt-6.2-sol", "high"), pair)
        self.assertIsNone(notice)

    def test_Codex는_terra와_xhigh_쌍을_알림_없이_돌려준다(self):
        """저장된 gpt-6.1-terra와 xhigh는 목록에 있으므로 그대로 돌려준다."""
        # Given
        self.save({"codex_worker_model": "gpt-6.1-terra", "codex_worker_effort": "xhigh"})

        # When
        pair, notice = self.resolve()

        # Then
        self.assertEqual(("gpt-6.1-terra", "xhigh"), pair)
        self.assertIsNone(notice)

    def test_Codex는_terra와_목록_밖_medium_쌍이면_고정_모델과_중단을_알린다(self):
        """terra에 허용되지 않은 effort를 지정해도 모델은 유지하고 중단을 알린다."""
        # Given
        self.save({"codex_worker_model": "gpt-6.1-terra", "codex_worker_effort": "medium"})

        # When
        pair, notice = self.resolve()

        # Then
        self.assertEqual(("gpt-6.1-terra", "high"), pair)
        self.assertIn("medium", notice)
        self.assertIn("stop", notice)

    def test_Codex는_마켓플레이스_이름이_달라도_플러그인_접두사가_같으면_저장값을_쓴다(self):
        """키가 hei5enbug-agent-setup@로 시작하면 마켓플레이스 이름과 무관하게 읽는다."""
        # Given
        self.save({"codex_worker_effort": "high"}, key="hei5enbug-agent-setup@other-market")

        # When
        pair, notice = self.resolve()

        # Then
        self.assertEqual(CODEX_DEFAULT, pair)
        self.assertIsNone(notice)

    def test_Codex는_고정_모델과_auto와_Sonnet_경로를_저장값으로_받는다(self):
        """저장된 gpt-6-luna와 gpt-6.2-sol은 고정 모델로, auto와 claude-sonnet-5-5는 그대로 돌려주고, 알림은 없다."""
        # Given
        saved = ("gpt-6-luna", "gpt-6.2-sol", "auto", "claude-sonnet-5-5")

        # When
        results = []
        for model in saved:
            self.save({"codex_worker_model": model, "codex_worker_effort": "xhigh"})
            results.append(self.resolve())

        # Then
        self.assertEqual([((model, "xhigh"), None) for model in saved], results)

    def test_gpt_6_1_terra는_high와_xhigh에서_받고_medium이면_고정_모델과_중단을_알린다(self):
        """Terra는 high와 xhigh를 받고 medium이면 모델을 유지하면서 중단을 알린다."""
        # Given / When
        accepted = []
        for effort in ("high", "xhigh"):
            self.save({"codex_worker_model": "gpt-6.1-terra", "codex_worker_effort": effort})
            accepted.append(self.resolve())
        self.save({"codex_worker_model": "gpt-6.1-terra", "codex_worker_effort": "medium"})
        refused, notice = self.resolve()

        # Then
        self.assertEqual([((("gpt-6.1-terra", effort)), None) for effort in ("high", "xhigh")], accepted)
        self.assertEqual(("gpt-6.1-terra", "high"), refused)
        self.assertIn("stop", notice)

    def test_Codex는_환경_변수가_저장된_값보다_우선한다(self):
        """HEI5ENBUG_CODEX_WORKER_MODEL이 있으면 저장된 모델을 덮고, 없는 키는 저장된 값을 쓴다."""
        # Given
        self.save({"codex_worker_model": "gpt-6.2-sol", "codex_worker_effort": "high"})

        # When
        with mock.patch.dict(os.environ, {"HEI5ENBUG_CODEX_WORKER_MODEL": " GPT-6-Luna "}):
            pair, notice = self.resolve()

        # Then
        self.assertEqual(("gpt-6-luna", "high"), pair)
        self.assertIsNone(notice)

    def test_Claude의_Codex_경로는_활성_옵션의_모델과_effort를_실행_명령에_넣는다(self):
        """Claude의 Codex 경로는 Terra와 xhigh를 자식 Codex 명령에 그대로 전달한다."""
        # Given
        self.save({"codex_worker_model": "gpt-6.2-sol", "codex_worker_effort": "high"})
        os.environ["CLAUDE_PLUGIN_OPTION_CODEX_WORKER_MODEL"] = " GPT-6.1-Terra "
        os.environ["CLAUDE_PLUGIN_OPTION_CODEX_WORKER_EFFORT"] = "xhigh"

        # When
        command = self.worker_command("worker", "--host", "claude")

        # Then
        self.assertEqual("gpt-6.1-terra", command[command.index("-m") + 1])
        self.assertIn('model_reasoning_effort="xhigh"', command)

    def test_Claude의_Codex_경로는_auto에서_난이도별_모델을_요구한다(self):
        """auto에서 난이도별 모델을 넘기지 않으면 실행 전에 사용법 오류를 돌려준다."""
        # Given
        route = ("worker", "--host", "claude")

        # When
        with self.assertRaises(role_runner.UsageError) as missing:
            self.worker_command(*route)

        # Then
        self.assertIn("auto requires --model gpt-6-luna or gpt-6.1-terra or gpt-6.3-astra", str(missing.exception))

    def test_Claude의_Codex_경로는_auto에서_고른_모델을_실행_명령에_넣는다(self):
        """auto에서 작업 난이도에 따라 고른 Luna, Terra, Astra는 high로 실행한다."""
        # Given
        choices = ("gpt-6-luna", "gpt-6.1-terra", "gpt-6.3-astra")

        # When
        commands = [self.worker_command("worker", "--host", "claude", "--model", model) for model in choices]

        # Then
        self.assertEqual(list(choices), [command[command.index("-m") + 1] for command in commands])
        for command in commands:
            self.assertIn('model_reasoning_effort="high"', command)

    def test_Claude의_Codex_경로는_잘못된_effort에서_자동_대체하지_않는다(self):
        """Terra에 medium을 지정하면 자동 모델을 실행하지 않고 중단한다."""
        # Given
        self.save({"codex_worker_model": "gpt-6.1-terra", "codex_worker_effort": "medium"})

        # When
        with mock.patch("sys.stderr"), self.assertRaises(role_runner.UsageError) as failure:
            self.worker_command("worker", "--host", "claude", "--model", "gpt-6.3-astra")

        # Then
        self.assertIn("medium", str(failure.exception))
        self.assertIn("stop", str(failure.exception))

    def test_구현_대체는_Codex_worker_옵션이_있어도_Astra와_high를_쓴다(self):
        """구현 대체는 Codex worker 설정이 Terra와 xhigh여도 Astra와 high로 실행한다."""
        # Given
        self.save({"codex_worker_model": "gpt-6.1-terra", "codex_worker_effort": "xhigh"})
        instructions = str(REPO_ROOT / "agents/worker.md")

        # When
        command = self.worker_command(
            "implementation", "--host", "claude", "--fallback", "--instructions", instructions, "--no-heavy-commands",
        )

        # Then
        self.assertEqual("gpt-6.3-astra", command[command.index("-m") + 1])
        self.assertIn('model_reasoning_effort="high"', command)

    def worker_command(self, *route):
        assignment = self.base / "assignment.txt"
        assignment.write_text("Update the demo limit.", encoding="utf-8")
        result = str(self.base / "result.txt")
        args = role_runner.build_parser().parse_args([*route, "--no-heavy-commands", "--assignment", str(assignment), "--result", result])
        run = role_runner.plan(args)
        return role_runner.codex_command(run, str(self.base), result, [])

    def test_Codex는_두_환경_변수가_있으면_설정_파일을_읽지_않는다(self):
        """두 키가 모두 환경 변수로 오면 깨진 settings.json이 있어도 알림 없이 그 값을 쓴다."""
        # Given
        (self.config / "settings.json").write_text("{broken", encoding="utf-8")
        env = {"HEI5ENBUG_CODEX_WORKER_MODEL": "gpt-6.2-sol", "HEI5ENBUG_CODEX_WORKER_EFFORT": "xhigh"}

        # When
        with mock.patch.dict(os.environ, env):
            pair, notice = self.resolve()

        # Then
        self.assertEqual(("gpt-6.2-sol", "xhigh"), pair)
        self.assertIsNone(notice)

    def test_Codex는_목록에_없는_저장_모델을_유지하고_중단을_알린다(self):
        """목록에 없는 저장 모델을 자동 모델로 바꾸지 않고 중단을 알린다."""
        # Given
        self.save({"codex_worker_model": "gpt-4.1-mini", "codex_worker_effort": "high"})

        # When
        pair, notice = self.resolve()

        # Then
        self.assertEqual(("gpt-4.1-mini", "high"), pair)
        self.assertIn("codex_worker_model", notice)
        self.assertIn("gpt-4.1-mini", notice)

    def test_Codex는_목록에_없는_effort와_문자열이_아닌_값도_기본값으로_되돌린다(self):
        """medium은 Codex 목록에 없고 숫자 값은 문자열이 아니므로 둘 다 기본값과 알림이 된다."""
        # Given
        cases = [{"codex_worker_effort": "medium"}, {"codex_worker_model": 5}]

        for options in cases:
            with self.subTest(options=options):
                self.save(options)

                # When
                pair, notice = self.resolve()

                # Then
                self.assertEqual(CODEX_DEFAULT, pair)
                self.assertIn(next(iter(options)), notice)

    def test_Codex는_깨진_설정_파일이면_기본값과_알림을_돌려준다(self):
        """settings.json이 JSON이 아니거나 pluginConfigs가 객체가 아니면 기본값과 알림을 돌려준다."""
        # Given
        contents = ["{broken", json.dumps({"pluginConfigs": ["x"]})]

        for text in contents:
            with self.subTest(text=text):
                (self.config / "settings.json").write_text(text, encoding="utf-8")

                # When
                pair, notice = self.resolve()

                # Then
                self.assertEqual(CODEX_DEFAULT, pair)
                self.assertIn("Ignored", notice)

    def test_Codex는_설정_파일_자리에_디렉터리가_있으면_기본값과_알림을_돌려준다(self):
        """settings.json을 읽을 수 없으면 기본값과 알림을 돌려준다."""
        # Given
        (self.config / "settings.json").mkdir()

        # When
        pair, notice = self.resolve()

        # Then
        self.assertEqual(CODEX_DEFAULT, pair)
        self.assertIn("unreadable", notice)

    def test_Codex는_환경_변수_하나만_있고_설정_파일이_깨져도_그_값을_유지하고_알림을_돌려준다(self):
        """모델만 환경 변수로 오고 settings.json이 깨졌으면 모델은 유지하고 effort만 기본값을 쓰며 무시 알림을 적는다."""
        # Given
        (self.config / "settings.json").write_text("{broken", encoding="utf-8")

        # When
        with mock.patch.dict(os.environ, {"HEI5ENBUG_CODEX_WORKER_MODEL": "gpt-6.2-sol"}):
            pair, notice = self.resolve()

        # Then
        self.assertEqual(("gpt-6.2-sol", "high"), pair)
        self.assertIn("Ignored the saved worker settings", notice)

    def test_Claude는_역할_고정이_꺼져_있으면_설정값_대신_기본값과_알림을_돌려준다(self):
        """role_pinning이 꺼지면 설정한 effort는 적용되지 않으므로 기본값과 역할 고정 알림을 돌려준다."""
        # Given
        env = {
            "CLAUDE_PLUGIN_OPTION_ROLE_PINNING": "false",
            "CLAUDE_PLUGIN_OPTION_WORKER_EFFORT": "xhigh",
        }

        # When
        with mock.patch.dict(os.environ, env):
            effort, notice = plugin_toggles.claude_worker_effort()

        # Then
        self.assertEqual(CLAUDE_DEFAULT, effort)
        self.assertIn("role pinning is off", notice)

    def test_Codex는_역할_고정_옵션과_무관하게_설정값을_쓴다(self):
        """Claude의 role_pinning이 꺼져 있어도 Codex 쌍은 그대로 적용된다."""
        # Given
        env = {
            "CLAUDE_PLUGIN_OPTION_ROLE_PINNING": "false",
            "HEI5ENBUG_ROLE_PINNING": "false",
            "HEI5ENBUG_CODEX_WORKER_MODEL": "gpt-6.2-sol",
            "HEI5ENBUG_CODEX_WORKER_EFFORT": "high",
        }

        # When
        with mock.patch.dict(os.environ, env):
            pair, notice = self.resolve()

        # Then
        self.assertEqual(("gpt-6.2-sol", "high"), pair)
        self.assertIsNone(notice)

    def test_설정_조회는_설정_파일을_쓰지_않는다(self):
        """저장된 값을 읽은 뒤에도 settings.json의 바이트가 그대로이고 새 파일이 생기지 않는다."""
        # Given
        self.save({"codex_worker_model": "gpt-6.2-sol"})
        path = self.config / "settings.json"
        before = path.read_bytes()

        # When
        self.resolve()

        # Then
        self.assertEqual(before, path.read_bytes())
        self.assertEqual([path], list(self.config.iterdir()))

    def test_Claude는_옵션_환경_변수의_effort를_쓰고_저장된_파일은_읽지_않는다(self):
        """CLAUDE_PLUGIN_OPTION_WORKER_EFFORT를 돌려주고 저장된 파일은 읽지 않으며, 더는 선언하지 않는 worker_model은 무시한다."""
        # Given
        self.save({"worker_effort": "low", "worker_model": "claude-opus-5-5"})
        env = {"CLAUDE_PLUGIN_OPTION_WORKER_MODEL": "claude-opus-5-5", "CLAUDE_PLUGIN_OPTION_WORKER_EFFORT": "max"}

        # When
        with mock.patch.dict(os.environ, env):
            effort, notice = plugin_toggles.claude_worker_effort()

        # Then
        self.assertEqual("max", effort)
        self.assertIsNone(notice)

    def test_Claude는_옵션이_없으면_기본값을_알림_없이_쓴다(self):
        """환경 변수가 없거나 비어 있으면 high를 돌려준다."""
        # Given
        env = {"CLAUDE_PLUGIN_OPTION_WORKER_EFFORT": " "}

        # When
        with mock.patch.dict(os.environ, env):
            effort, notice = plugin_toggles.claude_worker_effort()

        # Then
        self.assertEqual(CLAUDE_DEFAULT, effort)
        self.assertIsNone(notice)

    def test_Claude는_목록에_없는_effort이면_기본값과_알림을_돌려준다(self):
        """목록에 없는 effort는 기본값으로 되돌리고 무시한 값을 알림에 적는다."""
        # Given
        env = {"CLAUDE_PLUGIN_OPTION_WORKER_EFFORT": "ultra"}

        # When
        with mock.patch.dict(os.environ, env):
            effort, notice = plugin_toggles.claude_worker_effort()

        # Then
        self.assertEqual(CLAUDE_DEFAULT, effort)
        self.assertIn("worker_effort", notice)
        self.assertIn("ultra", notice)

    def test_effort_규칙이_허용하지_않는_쌍은_선택한_값과_중단을_알린다(self):
        """레지스트리가 막는 조합은 선택한 모델을 유지하고 중단을 알린다."""
        # Given
        rules = {"gpt-6.2-sol": ["high"]}
        registry = json.loads((REPO_ROOT / "config" / "model-registry.json").read_text(encoding="utf-8"))
        registry["effort_rules"] = {**registry["effort_rules"], **rules}
        env = {"HEI5ENBUG_CODEX_WORKER_MODEL": "gpt-6.2-sol", "HEI5ENBUG_CODEX_WORKER_EFFORT": "xhigh"}
        original = Path.read_text

        def read_text(path, *args, **kwargs):
            return json.dumps(registry) if path.name == "model-registry.json" else original(path, *args, **kwargs)

        # When
        with mock.patch.dict(os.environ, env), mock.patch.object(Path, "read_text", read_text):
            pair, notice = self.resolve()

        # Then
        self.assertEqual(("gpt-6.2-sol", "xhigh"), pair)
        self.assertIn("not allowed", notice)


class WorkerComparisonTest(unittest.TestCase):
    def test_Opus가_기준에_해당하는_사례를_더_많이_통과해야_어려운_일이다(self):
        """Opus가 두 건, Sonnet이 한 건을 통과한 기준만 고르고 동률, 패배, 사례가 없는 기준은 뺀다."""
        # Given
        criteria = {"A": ("security", "concurrency"), "B": ("security",), "C": ("security",), "D": ("hook-or-guard",)}
        outcomes = {"A": (True, True), "B": (False, True), "C": (False, False), "D": (True, False)}
        models = ("claude-sonnet-5-5", "claude-opus-5-5")
        record = {"results": [
            {"case": case, "model": model, "passed": passed}
            for case, passes in outcomes.items()
            for model, passed in zip(models, passes)
        ]}

        # When
        hard = plugin_toggles.qualifying_criteria(record, criteria)

        # Then
        self.assertEqual(["security"], hard)


if __name__ == "__main__":
    unittest.main()
