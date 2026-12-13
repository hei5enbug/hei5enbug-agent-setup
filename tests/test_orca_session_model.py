"""The Codex implementation worker row of the Orca session start model rule follows the codex_worker_model setting."""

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
import orca_session_model  # noqa: E402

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

    def row(self, **settings: str) -> str:
        with mock.patch.dict(os.environ, settings):
            return orca_session_model.codex_worker_text(REGISTRY)

    def test_auto와_Sonnet_경로는_난이도별_모델을_알리고_고정_모델은_그_모델만_알린다(self):
        """auto와 claude-sonnet-5-5는 각 작업 칸의 모델과 강도를 알리고, 고정 설정은 지정한 모델과 강도만 알린다."""
        # Given
        luna = "gpt-6-luna"
        sol = "gpt-6.2-sol"
        terra_model = "gpt-6.1-terra"

        # When
        default = self.row()
        auto = self.row(**{MODEL_VARIABLE: "auto"})
        sonnet = self.row(**{MODEL_VARIABLE: "claude-sonnet-5-5"})
        terra = self.row(**{MODEL_VARIABLE: terra_model, EFFORT_VARIABLE: "xhigh"})

        # Then
        self.assertEqual(default, auto)
        for text in (auto, sonnet):
            self.assertIn(f"closed: `{luna}` at `high`", text)
            self.assertIn(f"open: `{sol}` at `high`", text)
            self.assertIn(f"closed-hard: `{terra_model}` at `xhigh`", text)
            self.assertIn(f"open-hard: `{sol}` at `xhigh`", text)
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
