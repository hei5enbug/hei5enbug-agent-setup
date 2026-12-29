"""The Codex implementation worker row of the Orca session start model rule follows the codex_worker_model setting."""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "scripts"))
import orca_session_model  # noqa: E402
import plugin_toggles  # noqa: E402
import reserved_cli_model  # noqa: E402

REGISTRY = json.loads((REPO_ROOT / "config" / "model-registry.json").read_text(encoding="utf-8"))
MODEL_VARIABLE = "HEI5ENBUG_CODEX_WORKER_MODEL"
EFFORT_VARIABLE = "HEI5ENBUG_CODEX_WORKER_EFFORT"


class CodexWorkerRowTest(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        environment = {key: value for key, value in os.environ.items() if not key.startswith("HEI5ENBUG_CODEX_")}
        environment["CLAUDE_CONFIG_DIR"] = directory.name
        patcher = mock.patch.dict(os.environ, environment, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        catalog = {model: {"supported_reasoning_levels": [{"effort": "high"}, {"effort": "xhigh"}]}
                   for model in ("gpt-6-luna", "gpt-6.2-sol", "gpt-6.1-terra")}
        patcher = mock.patch.object(plugin_toggles, "host_catalog", return_value=(catalog, None))
        patcher.start()
        self.addCleanup(patcher.stop)

    def row(self, **settings: str) -> str:
        with mock.patch.dict(os.environ, settings):
            return orca_session_model.codex_worker_text(REGISTRY)

    def test_이전_사용자_요청은_이후_알림이_와도_Astra_시작을_허용한다(self):
        """나중의 알림이 이전 사용자의 모델 요청을 지우지 않는다."""
        # Given
        path = Path(os.environ["CLAUDE_CONFIG_DIR"]) / "transcript.jsonl"
        prompts = ["Use Astra for workers", *["You have 1 orchestration message."] * 3]
        path.write_text("\n".join(json.dumps({"type": "user", "message": {"content": text}}) for text in prompts))

        # When
        denial = orca_session_model.denial(["gpt-6.3-astra"], {"transcript_path": str(path)})

        # Then
        self.assertIsNone(denial)

    def test_전역_옵션만으로는_Astra_세션을_허용하지_않는다(self):
        """일반 세션은 전역 옵션에 모델이 있어도 사용자 승인이 필요하다."""
        # Given
        environment = {MODEL_VARIABLE: "gpt-6.3-astra"}

        # When
        with mock.patch.dict(os.environ, environment):
            denial = orca_session_model.denial(["gpt-6.3-astra"], {"transcript_path": None})

        # Then
        self.assertIn("gpt-6.3-astra", denial)

    def test_인용이나_부정은_이전_요청으로_인정하지_않는다(self):
        """인용, 주입 메시지, 부정문에는 예약 모델의 승인을 주지 않는다."""
        # Given
        path = Path(os.environ["CLAUDE_CONFIG_DIR"]) / "transcript.jsonl"
        prompts = ['Do not use Astra', '> Use Astra', '<environment_context>Use Astra</environment_context>']
        path.write_text("\n".join(json.dumps({"type": "user", "message": {"content": text}}) for text in prompts))

        # When
        denial = orca_session_model.denial(["gpt-6.3-astra"], {"transcript_path": str(path)})

        # Then
        self.assertIn("gpt-6.3-astra", denial)

    def test_나중의_명시적_취소는_이전_Astra_요청을_철회한다(self):
        """이전 사용 요청 이후의 명시적 취소는 예약 모델을 다시 차단한다."""
        # Given
        path = Path(os.environ["CLAUDE_CONFIG_DIR"]) / "transcript.jsonl"
        prompts = ["Use Astra for workers", "Do not use Astra anymore"]
        path.write_text("\n".join(json.dumps({"type": "user", "message": {"content": text}}) for text in prompts))

        # When
        denial = orca_session_model.denial(["gpt-6.3-astra"], {"transcript_path": str(path)})

        # Then
        self.assertIn("gpt-6.3-astra", denial)

    def test_명시적인_요청과_철회를_모델별로_구분한다(self):
        """질문과 단순 언급은 승인하지 않고 혼합 요청과 철회 및 재승인을 모델별로 처리한다."""
        # Given
        cases = [
            (["Fable"], set(), set()),
            (["What is Fable?"], set(), set()),
            (["Use Sonnet, Fable is also available"], set(), set()),
            (["Fable 쓰지 마"], set(), {"fable"}),
            (["Do not use Astra or Fable"], set(), {"astra", "fable"}),
            (["Fable 써도 돼?"], set(), set()),
            (["Fable을 사용해 주세요"], {"fable"}, set()),
            (["Astra 말고 Fable 써줘"], {"fable"}, {"astra"}),
            (["Use Astra instead of Fable"], {"astra"}, {"fable"}),
            (["Use Fable rather than Astra"], {"fable"}, {"astra"}),
            (["Astra 대신 Fable 써줘"], {"fable"}, {"astra"}),
            (["Use Fable, but do not use Astra"], {"fable"}, {"astra"}),
            (["Fable 승인 취소, Astra 써줘"], {"astra"}, {"fable"}),
            (["Could you use Fable for this?"], {"fable"}, set()),
            (["Please explain how to use Fable"], set(), set()),
            (["Use Fable and explain the result"], {"fable"}, set()),
            (["Fable 써줘 그리고 결과 알려줘"], {"fable"}, set()),
            (["Use Fable", "Fable approval is revoked"], set(), {"fable"}),
            (["Use Fable", "Fable is unapproved"], set(), {"fable"}),
            (["Use Fable", "Fable is disallowed"], set(), {"fable"}),
            (["Fable 빼고 Astra 써줘"], {"astra"}, {"fable"}),
            (["Use Fable", "Fable 승인 취소"], set(), {"fable"}),
            (["Use Fable", "Fable 승인 취소", "Use Fable again"], {"fable"}, set()),
            (['"Use Fable" is an example'], set(), set()),
            (["Astra 검증도 받고 초안 다시 정리해줘"], set(), set()),
            (["Astra로 실행해서 제안 정리해줘"], {"astra"}, set()),
            (["Astra 검증도 받고 숫자는 빼고 정리해줘"], set(), set()),
            (["Use Astra to review the draft without the extra numbers"], {"astra"}, set()),
            (["Use Astra", "Astra는 빼고 진행해줘"], set(), {"astra"}),
            (["Astra 쓰면안돼"], set(), {"astra"}),
            (["Astra 사용안 함"], set(), {"astra"}),
            (["Astra 안 써도 돼"], set(), {"astra"}),
            (["Astra 사용하고 싶지 않아"], set(), {"astra"}),
            (["Review the draft without Astra"], set(), {"astra"}),
            (["Use of Astra to review is forbidden"], set(), {"astra"}),
            (["Astra 쓰고 그거는 하지 마"], set(), {"astra"}),
            (["Use Astra and never again"], set(), {"astra"}),
            (["Use Astra on no account"], set(), {"astra"}),
            (["Use Astra", "Astra로는안 돼"], set(), {"astra"}),
            (["Astra 검증 받고 이번에는 쓰지 마"], set(), {"astra"}),
            (["Astra로 도는 동안 보안 문서 정리해줘"], set(), set()),
        ]
        path = Path(os.environ["CLAUDE_CONFIG_DIR"]) / "transcript.jsonl"
        for prompts, expected, revoked in cases:
            with self.subTest(prompts=prompts):
                entries = [{"type": "user", "message": {"content": text}} for text in prompts]
                path.write_text("\n".join(map(json.dumps, entries)), encoding="utf-8")
                # When
                result, seen = reserved_cli_model.approvals_of(entries)
                withdrawn = reserved_cli_model.revoked_families({"transcript_path": str(path)})
                # Then
                self.assertTrue(seen)
                self.assertEqual(result, expected)
                self.assertEqual(withdrawn, revoked)

    def test_전역_옵션은_명시적으로_철회한_승인을_복원하지_않는다(self):
        """취소 이후 전역 옵션이 같아도 일반 세션을 차단하고 명시적 재승인만 허용한다."""
        # Given
        path = Path(os.environ["CLAUDE_CONFIG_DIR"]) / "transcript.jsonl"
        path.write_text("\n".join(json.dumps({"type": "user", "message": {"content": text}})
                                  for text in ["Use Astra", "Astra 승인 취소"]))
        # When
        with mock.patch.dict(os.environ, {MODEL_VARIABLE: "gpt-6.3-astra"}):
            denial = orca_session_model.denial(["gpt-6.3-astra"], {"transcript_path": str(path)})
        # Then
        self.assertIn("gpt-6.3-astra", denial)

    def test_직접_CLI도_전역_옵션만으로_예약_모델을_허용하지_않는다(self):
        """다른 역할의 전역 모델 설정은 직접 CLI 실행의 승인이 아니다."""
        # Given
        event = {"tool_input": {"command": "claude -p --model claude-fable-5-2 test"}}
        output = io.StringIO()
        # When
        with mock.patch.object(sys, "stdin", io.StringIO(json.dumps(event))), \
             mock.patch.object(sys, "stdout", output), \
             mock.patch.dict(os.environ, {"CLAUDE_PLUGIN_OPTION_IMPLEMENTATION_WORKER": "claude-fable-5-2"}):
            reserved_cli_model.main()
        # Then
        self.assertIn("Direct", output.getvalue())

    def test_사용_정책을_정하는_답은_모델_자체의_승인이나_금지가_아니다(self):
        """모델 사용 정책을 묻는 질문에 답해도 모델별 실행 권한은 달라지지 않는다."""
        # Given
        question = "Astra와 Fable 사용 조건을 어떻게 정할까요?\n허가 없이 실행 / 먼저 확인"
        entries = [
            {"type": "user", "message": {"content": "Use Astra"}},
            {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "q",
                "name": "AskUserQuestion", "input": {"questions": [{"question": question}]}}]}},
            {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "q"}]},
             "toolUseResult": {"answers": {question: "먼저 확인"}}},
        ]

        # When
        approved, _, refused = reserved_cli_model.consent_of(iter(entries))

        # Then
        self.assertEqual(approved, {"astra"})
        self.assertEqual(refused, set())

    def test_확인된_질문_거절과_이후_재승인을_철회_탐지기에_반영한다(self):
        """확인된 질문에 거절하면 이전 승인을 철회하고 이후 사용 요청은 다시 승인한다."""
        # Given
        question = "Use Astra once?"
        entries = [
            {"type": "user", "message": {"content": "Use Astra"}},
            {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "q1",
                "name": "AskUserQuestion", "input": {"questions": [{"question": question}]}}]}},
            {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "q1"}]},
             "toolUseResult": {"answers": {question: "No"}}},
        ]
        path = Path(os.environ["CLAUDE_CONFIG_DIR"]) / "transcript.jsonl"
        path.write_text("\n".join(map(json.dumps, entries)), encoding="utf-8")
        # When
        declined = reserved_cli_model.revoked_families({"transcript_path": str(path)})
        entries.append({"type": "user", "message": {"content": "Use Astra again"}})
        path.write_text("\n".join(map(json.dumps, entries)), encoding="utf-8")
        reapproved = reserved_cli_model.revoked_families({"transcript_path": str(path)})
        # Then
        self.assertEqual(declined, {"astra"})
        self.assertEqual(reapproved, set())
        self.assertEqual(reserved_cli_model.approvals_of(entries)[0], {"astra"})

    def answered(self, question: str, answer: str, options: tuple[str, ...] = ()) -> tuple[set[str], set[str]]:
        entries = [
            {"type": "user", "message": {"content": "Astra 승인 취소"}},
            {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "q", "name": "AskUserQuestion",
                "input": {"questions": [{"question": question, "options": [{"label": label} for label in options]}]}}]}},
            {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "q"}]},
             "toolUseResult": {"answers": {question: answer}}},
        ]
        approved, _, refused = reserved_cli_model.consent_of(iter(entries))
        return approved, refused

    def test_승인_질문에_승인으로_답하면_이전_거절을_풀고_다시_묻지_않는다(self):
        """질문의 다른 낱말이나 답의 표현과 관계없이 승인한 모델은 허용 상태가 된다."""
        # Given
        asked = "gpt-6.3-astra 실행을 승인하시나요?"
        cases = [
            ("gpt-6.3-astra로 초안 검토를 실행할까요?", "승인"),
            (f"{asked} 앞 문장을 astra 거절로 잘못 읽어 실행이 막혔습니다.", "승인"),
            (asked, "승인 (Recommended)"),
            (asked, "네, 승인합니다"),
            (asked, "내가 승인했잖아"),
            (asked, "내가 승인했잖아? 왜 또 물어봐"),
            (asked, "이미 승인했어"),
            (asked, "아니 이미 승인했잖아"),
            (asked, "이미 승인했다니까. 묻지 말고 실행해"),
            (asked, "네, 진행해 주세요."),
            ("Run gpt-6.3-astra once?", "Yes, go ahead"),
            ("Run gpt-6.3-astra once?", "Yes, please."),
            ("Run gpt-6.3-astra once?", "I already approved it"),
        ]
        for question, answer in cases:
            with self.subTest(question=question, answer=answer):
                # When
                result = self.answered(question, answer, ("승인", "승인 (Recommended)", "거절"))
                # Then
                self.assertEqual(result, ({"astra"}, set()))

    def test_승인이_아닌_답은_이전_거절을_풀지_않는다(self):
        """거절, 조건, 되물음, 다른 모델을 고른 답은 모델 실행을 허용하지 않는다."""
        # Given
        asked = "gpt-6.3-astra 실행을 승인하시나요?"
        cases = [
            (asked, "거절"),
            (asked, "승인 안 함"),
            (asked, "승인한 적 없어"),
            (asked, "승인했지만 취소할게"),
            (asked, "승인. 다만 비용을 먼저 알려줘"),
            (asked, "네?"),
            (asked, "승인했다고?"),
            (asked, "OK. Use Sonnet instead"),
            (asked, "Yes. Provided the tests pass"),
            (asked, "Yes. Hold off for now."),
            (asked, "승인. 아직 실행하지는 마"),
            (f"{asked}\n아니면 Fable로 실행할까요?", "승인"),
            (asked, "Yes, but only after the tests pass"),
            ("gpt-6.3-astra 사용을 금지할까요?", "네"),
            ("Astra와 Fable 중 하나를 실행할까요?", "승인"),
            ("gpt-6.3-astra로 실행할까요? 아니면 다른 모델을 사용할까요?", "승인"),
        ]
        for question, answer in cases:
            with self.subTest(question=question, answer=answer):
                # When
                approved, refused = self.answered(question, answer)
                # Then
                self.assertEqual((approved, refused), (set(), {"astra"}))

    def test_auto만_난이도별_모델을_알리고_고정_모델은_그_모델만_알린다(self):
        """자동 설정만 작업별 후보를 안내하고 고정한 Claude 모델 대신 GPT를 제안하지 않는다."""
        # Given
        luna = "gpt-6-luna"
        sol = "gpt-6.3-astra"
        terra_model = "gpt-6.1-terra"

        # When
        default = self.row()
        auto = self.row(**{MODEL_VARIABLE: "auto"})
        sonnet = self.row(**{MODEL_VARIABLE: "claude-sonnet-5-5"})
        terra = self.row(**{MODEL_VARIABLE: terra_model, EFFORT_VARIABLE: "xhigh"})

        # Then
        self.assertEqual(default, auto)
        self.assertIn("`claude-sonnet-5-5`", sonnet)
        self.assertNotIn(luna, sonnet)
        self.assertNotIn(sol, sonnet)
        self.assertIn(f"closed: `{luna}` at `high`", auto)
        self.assertIn(f"open: `{sol}` at `high`", auto)
        self.assertIn(f"closed-hard: `{terra_model}` at `xhigh`", auto)
        self.assertIn(f"open-hard: `{sol}` at `high`", auto)
        self.assertIn(f"`{terra_model}` at `xhigh`", terra)
        self.assertNotIn(luna, terra)
        self.assertNotIn(sol, terra)

    def test_자동_경로는_서로_다른_GPT_모델이_세_개여도_각_칸을_안내한다(self):
        """세 모델의 순서가 달라도 각 작업 칸의 GPT 모델과 사고 강도를 표시한다."""
        # Given
        registry = {**REGISTRY, "runner": {"worker_routes": {
            "open": {"fallback": {"model": "gpt-6.2-sol", "effort": "high"}},
            "closed-hard": {"primary": {"model": "gpt-6.1-terra", "effort": "xhigh"}},
            "closed": {"primary": {"model": "gpt-6-luna", "effort": "high"}},
        }}}

        # When
        text = orca_session_model.codex_worker_text(registry)

        # Then
        self.assertIn("closed-hard: `gpt-6.1-terra` at `xhigh`", text)
        self.assertIn("open: `gpt-6.2-sol` at `high`", text)
        self.assertIn("closed: `gpt-6-luna` at `high`", text)

    def test_시작_차단_사유는_Codex_고용_worker_행과_다른_세션_행의_gpt_sol_핀을_함께_적는다(self):
        """사유는 pin을 참조해 다른 세션 행에 gpt-sol 핀을 적고, 작업자 행에는 설정이 정한 모델을 적는다."""
        # Given
        pin = REGISTRY["pins"]["gpt-sol"]

        # When
        reason = orca_session_model.denial([None], {"transcript_path": None})

        # Then
        self.assertIn("names no model", reason)
        self.assertIn(f"`{pin}` at `high` in Codex", reason)
        self.assertIn("closed: `gpt-6-luna`", reason)


if __name__ == "__main__":
    unittest.main()
