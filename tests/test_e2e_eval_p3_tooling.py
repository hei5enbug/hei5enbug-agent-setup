"""Offline tests for the p3 measurement tooling: list prices of the comparison candidates and the absolute codex path."""
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "evals" / "e2e"))

from harness import cli, pricing  # noqa: E402

REQUEST = {"input": 100_000, "cache_read": 100_000, "cache_write": 0, "output": 50_000}


class CodexPricesTest(unittest.TestCase):
    def test_gpt_6_3_astra_prices_cache_buckets_and_context_boundary(self):
        """Astra 6.3은 캐시 읽기·쓰기와 272K 경계에 맞는 정가로 계산한다."""
        # given
        requests = (
            ({"input": 100_000, "cache_read": 100_000, "cache_write": 10_000, "output": 50_000}, 2.94),
            ({"input": 100_000, "cache_read": 160_000, "cache_write": 12_000, "output": 50_000}, 2.984),
            ({"input": 100_001, "cache_read": 160_000, "cache_write": 12_000, "output": 50_000}, 4.968016),
        )
        for request, expected in requests:
            with self.subTest(request=request):
                # when
                actual = pricing.codex_cost("gpt-6.3-astra", request)

                # then
                self.assertIsNotNone(actual)
                self.assertAlmostEqual(actual, expected)

    def test_gpt_6_2_sol과_gpt_6_luna는_공식_정가로_계산한다(self):
        """2026-11-20 정가표(1M 토큰당 입력/캐시/출력): 6.2-sol 2.00/0.10/10.00, 6-luna 0.10/0.01/0.50."""
        self.assertAlmostEqual(pricing.codex_cost("gpt-6.2-sol", REQUEST), 0.71)
        self.assertAlmostEqual(pricing.codex_cost("gpt-6-luna", REQUEST), 0.036)

    def test_272K를_넘는_요청은_장문맥_정가로_계산한다(self):
        """입력 합이 272K를 넘으면 6.2-sol은 4.00/0.20/15.00, 6-luna는 0.20/0.02/0.75이다."""
        big = {"input": 300_000, "cache_read": 0, "cache_write": 0, "output": 1_000_000}
        self.assertAlmostEqual(pricing.codex_cost("gpt-6.2-sol", big), 16.2)
        self.assertAlmostEqual(pricing.codex_cost("gpt-6-luna", big), 0.81)


class ModelCapTest(unittest.TestCase):
    def test_상한은_GPT_worker와_Luna_고정_모델을_포함한다(self):
        """평가에서는 기존 Sol과 Luna에 더해 기본 검토 모델인 Terra도 허용한다."""
        # Given
        from harness import caps
        models = ("gpt-6.2-sol", "gpt-6-luna", "gpt-6.1-sol", "gpt-6.1-terra")

        # When
        denied = [model for model in models if not caps.within_cap(model)]

        # Then
        self.assertEqual([], denied)


class CodexBinTest(unittest.TestCase):
    def test_가짜_codex가_PATH_앞에_있어도_하네스는_진짜_codex_경로를_쓴다(self):
        """작업 env가 PATH 앞에 가짜 codex를 두기 전에 하네스가 codex를 절대 경로로 확정한다."""
        with tempfile.TemporaryDirectory() as tmp:
            real = Path(tmp) / "real" / "codex"
            real.parent.mkdir()
            real.write_text("#!/bin/sh\n")
            real.chmod(real.stat().st_mode | stat.S_IXUSR)
            args = cli.build_parser().parse_args(["run", "--campaign", "x", "--variants", "v", "--run-root", tmp])
            old = os.environ["PATH"]
            os.environ["PATH"] = f"{real.parent}:{old}"
            try:
                cfg = cli.config_from(args)
            finally:
                os.environ["PATH"] = old
            self.assertEqual(cfg.codex_bin, str(real))

    def test_codex가_없으면_이름을_그대로_둔다(self):
        args = cli.build_parser().parse_args(["run", "--campaign", "x", "--variants", "v"])
        old = os.environ["PATH"]
        os.environ["PATH"] = "/nonexistent"
        try:
            cfg = cli.config_from(args)
        finally:
            os.environ["PATH"] = old
        self.assertEqual(cfg.codex_bin, "codex")


if __name__ == "__main__":
    unittest.main()
