"""Offline tests of the GPT role comparison: the decision rule, the cost and status evidence, the new cases, and one whole
run with a fake role runner. No model is called."""
import io
import json
import runpy
import shlex
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "evals" / "gpt-roles"))

import gr_cases  # noqa: E402
import gr_cli  # noqa: E402
import gr_core  # noqa: E402
import gr_decide  # noqa: E402
import gr_judge  # noqa: E402
import gr_language  # noqa: E402
import gr_run  # noqa: E402
import gr_text_cases  # noqa: E402
import gr_worker_cases  # noqa: E402
import gr_worker_measurement  # noqa: E402


def row(role, case, model, passed=True, cost=0.10, wall=60.0, rep=1, effort="high"):
    return {"role": role, "case": case, "model": model, "effort": effort, "rep": rep, "passed": passed, "failures": [],
            "cost_usd": cost, "wall_seconds": wall, "rollout": ""}


def rollout_lines(model, usage):
    return [
        {"type": "session_meta", "payload": {"cwd": "/tmp/text-review-abc", "timestamp": "2026-11-20T00:00:00Z"}},
        {"type": "turn_context", "payload": {"model": model, "effort": "high"}},
        {"type": "event_msg", "payload": {"type": "token_count", "info": {"last_token_usage": usage, "total_token_usage": usage}}},
    ]


class EfficiencyRuleTest(unittest.TestCase):
    def table(self, *rows):
        return gr_decide.cells(rows, "reviewer")

    def test_모든_사례를_통과하지_못한_후보는_자격이_없다(self):
        """given 한 후보가 사례 하나를 실패했을 때 then 통과한 후보만 남고 가장 싼 쪽이 이긴다."""
        table = self.table(row("reviewer", "A", "x", passed=False, cost=0.01), row("reviewer", "A", "y", cost=0.50))
        decision = gr_decide.role_decision(table, ("x", "y"), ["A"])
        self.assertEqual((decision["status"], decision["winner"]), ("winner", "y"))

    def test_1_5배이고_60초_넘게_느린_후보는_탈락한다(self):
        table = self.table(row("reviewer", "A", "x", cost=0.10, wall=30), row("reviewer", "A", "y", cost=0.05, wall=100))
        decision = gr_decide.role_decision(table, ("x", "y"), ["A"])
        self.assertEqual(decision["winner"], "x")
        self.assertIn("y", decision["dropped"])

    def test_1_5배여도_60초_이하로_느리면_탈락하지_않는다(self):
        table = self.table(row("reviewer", "A", "x", cost=0.50, wall=30), row("reviewer", "A", "y", cost=0.20, wall=89))
        self.assertEqual(gr_decide.role_decision(table, ("x", "y"), ["A"])["winner"], "y")

    def test_비용_차이가_10퍼센트_안이면_더_빠른_후보가_이긴다(self):
        table = self.table(row("reviewer", "A", "x", cost=1.00, wall=90), row("reviewer", "A", "y", cost=1.09, wall=60))
        self.assertEqual(gr_decide.role_decision(table, ("x", "y"), ["A"])["winner"], "y")

    def test_비용_차이가_5센트_안이면_더_빠른_후보가_이긴다(self):
        table = self.table(row("reviewer", "A", "x", cost=0.10, wall=90), row("reviewer", "A", "y", cost=0.149, wall=60))
        self.assertEqual(gr_decide.role_decision(table, ("x", "y"), ["A"])["winner"], "y")

    def test_통과도_없으면_승자가_없다(self):
        table = self.table(row("reviewer", "A", "x", passed=False))
        self.assertEqual(gr_decide.role_decision(table, ("x",), ["A"])["status"], "none")

    def test_묶음_안에서_속도까지_같으면_동률이다(self):
        table = self.table(row("reviewer", "A", "x", cost=0.10, wall=60), row("reviewer", "A", "y", cost=0.10, wall=60))
        self.assertEqual(gr_decide.role_decision(table, ("x", "y"), ["A"])["status"], "tie")

    def test_두_번째_반복은_평균으로_세고_한_번이라도_실패하면_실패다(self):
        """기존 판정은 높은 노력의 반복만 합치고 그중 하나라도 실패하면 실패를 기록한다."""
        # given
        results = [row("reviewer", "A", "x", cost=0.10), row("reviewer", "A", "x", passed=False, cost=0.30, rep=2),
                   row("reviewer", "A", "x", cost=0.90, effort="max")]
        # when
        table = self.table(*results)
        # then
        self.assertFalse(table["x"]["A"]["passed"])
        self.assertAlmostEqual(table["x"]["A"]["cost"], 0.20)


class RecordResultsTest(unittest.TestCase):
    def test_사례와_모델이_같아도_노력마다_반복을_따로_기록한다(self):
        """같은 사례와 모델의 다른 노력은 별도 행이 되고 각 행의 반복을 함께 센다."""
        # given
        results = [
            row("worker", "W4", "gpt-6.1-terra", passed=False, cost=0.10, wall=9),
            row("worker", "W4", "gpt-6.1-terra", cost=0.50, wall=15, rep=2),
            row("worker", "W4", "gpt-6.1-terra", cost=0.75, wall=36, effort="max"),
            row("worker", "W4", "gpt-6.1-terra", cost=0.85, wall=48, rep=2, effort="max"),
        ]
        # when
        records = gr_decide.record_results(results, {"W4"})
        # then
        self.assertEqual(records, [
            {"role": "worker", "case": "W4", "model": "gpt-6.1-terra", "effort": "high", "reps": 2,
             "passed": False, "cost_usd": 0.30, "wall_seconds": 12},
            {"role": "worker", "case": "W4", "model": "gpt-6.1-terra", "effort": "max", "reps": 2,
             "passed": True, "cost_usd": 0.80, "wall_seconds": 42},
        ])

    def test_결정을_좌우하는_사례는_두_번째_반복을_요구한다(self):
        """결정을 좌우하는 사례는 한 번만 통과한 노력에서 결과 행을 확정할 수 없다."""
        with tempfile.TemporaryDirectory() as tmp:
            # given
            gr_core.write_result(Path(tmp), row("worker", "W4", "gpt-6.1-terra", effort="max"))
            # when
            done = subprocess.run([sys.executable, str(ROOT / "evals" / "gpt-roles" / "gr_cli.py"), "records",
                                   "--out", tmp, "--deciding-case", "W4"], capture_output=True, text=True)
            # then
            self.assertEqual(done.returncode, 3)
            self.assertIn("W4/gpt-6.1-terra/max requires reps 1 and 2", json.loads(done.stdout)["error"])


def sol_rows(new_cost, old_cost=1.0, new_passes=True, role_set=gr_decide.SOL_ROLES):
    rows = []
    for role in role_set:
        rows.append(row(role, "A", "gpt-6.1-sol", cost=old_cost))
        rows.append(row(role, "A", "gpt-6.2-sol", passed=new_passes, cost=new_cost))
    return rows


class SolReplacementTest(unittest.TestCase):
    def test_6_2_sol이_모든_사례를_통과하고_비용이_밴드_밖으로_싸면_전부_바꾼다(self):
        plan = gr_decide.registry_plan(sol_rows(0.50))
        self.assertTrue(plan["sol"]["replace_all_with_6_2_sol"])
        self.assertEqual(plan["changes"]["scripts/text_review.py REVIEW_MODELS"], "gpt-6.2-sol")

    def test_한_역할에서_6_1_sol이_통과하는_사례를_6_2_sol이_못하면_바꾸지_않는다(self):
        rows = sol_rows(0.50)
        rows = [r for r in rows if not (r["role"] == "language" and r["model"] == "gpt-6.2-sol")] + [
            row("language", "A", "gpt-6.2-sol", passed=False, cost=0.5)]
        plan = gr_decide.registry_plan(rows)
        self.assertFalse(plan["sol"]["replace_all_with_6_2_sol"])

    def test_비용이_밴드_안이면_바꾸지_않는다(self):
        self.assertFalse(gr_decide.registry_plan(sol_rows(0.95))["sol"]["replace_all_with_6_2_sol"])

    def test_측정되지_않은_역할이_있으면_바꾸지_않는다(self):
        rows = sol_rows(0.50, role_set=("reviewer", "language"))
        self.assertFalse(gr_decide.registry_plan(rows)["sol"]["replace_all_with_6_2_sol"])

    def test_terra가_한_역할을_이기면_그_역할만_terra로_바뀐다(self):
        rows = sol_rows(2.0)
        rows.append(row("reviewer", "A", "gpt-6.1-terra", cost=0.2))
        plan = gr_decide.registry_plan(rows)
        self.assertEqual(plan["sol"]["single_role_winners"], {"reviewer": "gpt-6.1-terra"})
        self.assertEqual(plan["changes"]["codex_agents.reviewer.model"], "gpt-6.1-terra")


class LunaReplacementTest(unittest.TestCase):
    def rows(self, new_pass=True, new_cost=0.05, old_cost=0.05):
        out = []
        for role in gr_decide.LUNA_ROLES:
            out.append(row(role, "A", "gpt-5.6-luna", cost=old_cost))
            out.append(row(role, "A", "gpt-6-luna", passed=new_pass, cost=new_cost))
        return out

    def test_6_luna가_같거나_낫다면_쓴다(self):
        plan = gr_decide.registry_plan(self.rows())
        self.assertEqual(plan["changes"]["runner.role_model"], "gpt-6-luna")
        self.assertEqual(plan["changes"]["codex_agents.scout.model"], "gpt-6-luna")

    def test_6_luna가_사례를_못_통과하면_5_6_luna를_유지한다(self):
        plan = gr_decide.registry_plan(self.rows(new_pass=False))
        self.assertNotIn("runner.role_model", plan["changes"])
        self.assertEqual(plan["luna"]["roles"]["scout"]["use"], "gpt-5.6-luna")

    def test_6_luna가_밴드_밖으로_비싸면_유지한다(self):
        self.assertEqual(gr_decide.registry_plan(self.rows(new_cost=0.50))["luna"]["roles"]["worker"]["use"], "gpt-5.6-luna")


class EvidenceTest(unittest.TestCase):
    def test_요청에_정가를_적용해_비용을_계산한다(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "rollout.jsonl"
            usage = {"input_tokens": 200_000, "cached_input_tokens": 100_000, "output_tokens": 50_000}
            path.write_text("\n".join(json.dumps(item) for item in rollout_lines("gpt-6.2-sol", usage)), encoding="utf-8")
            self.assertAlmostEqual(gr_core.rollout_cost(path, "gpt-6.2-sol"), 0.2 + 0.01 + 0.5)

    def test_초안_호출의_토큰_사용량은_캐시_읽기와_쓰기를_따로_계산한다(self):
        tokens = {"input_tokens": 100_000, "cached_input_tokens": 40_000, "cache_write_input_tokens": 10_000, "output_tokens": 10_000}
        self.assertAlmostEqual(gr_core.usage_cost("gpt-6-luna", tokens), 0.05 * 0.10 + 0.04 * 0.01 + 0.01 * 0.125 + 0.01 * 0.5, places=6)

    def test_다른_모델이_답한_롤아웃은_오류다(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "rollout.jsonl"
            path.write_text("\n".join(json.dumps(item) for item in rollout_lines("gpt-6.1-sol", {"input_tokens": 10, "output_tokens": 1})), encoding="utf-8")
            with self.assertRaises(ValueError):
                gr_core.rollout_cost(path, "gpt-6.2-sol")

    def test_상태_줄은_검증된_같은_모델과_노력이어야_한다(self):
        line = json.dumps({"exit": 0, "verified": True, "model": "gpt-6-luna", "effort": "high", "evidence": {}})
        self.assertEqual(gr_core.verified_status("noise\n" + line, "gpt-6-luna", "high")["model"], "gpt-6-luna")
        with self.assertRaises(ValueError):
            gr_core.verified_status(line, "gpt-6.2-sol", "high")
        with self.assertRaises(ValueError):
            gr_core.verified_status(line.replace("true", "false"), "gpt-6-luna", "high")

    def test_다른_세션의_롤아웃은_모델로_걸러낸다(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            folder = home / "sessions" / "2026" / "11" / "20"
            folder.mkdir(parents=True)
            for name, model in (("rollout-a.jsonl", "gpt-6.1-sol"), ("rollout-b.jsonl", "gpt-6.2-sol")):
                (folder / name).write_text("\n".join(json.dumps(i) for i in rollout_lines(model, {"input_tokens": 1})), encoding="utf-8")
            found = gr_core.rollouts_since(0, "text-review-", "gpt-6.2-sol", home)
            self.assertEqual([path.name for path in found], ["rollout-b.jsonl"])

    def test_플러그인_사본에서만_평가_모델과_노력을_허용한다(self):
        """플러그인 사본의 러너는 평가 모델과 노력을 허용하고 저장소 설정에는 영향이 없다."""
        with tempfile.TemporaryDirectory() as tmp:
            # given
            source = ROOT / "config" / "model-registry.json"
            before = source.read_bytes()
            # when
            copy = gr_core.plugin_copy(Path(tmp) / "plugin")
            # then
            registry = json.loads((copy / "config" / "model-registry.json").read_text())
            self.assertTrue({"gpt-6.2-sol", "gpt-6-luna", "gpt-6-astra", "gpt-6.2-astra"} <= set(registry["runner"]["review_models"]))
            self.assertEqual(registry["runner"]["max_effort"], "max")
            self.assertIn("max", registry["effort_rules"]["gpt-6.1-terra"])
            self.assertNotIn("max", registry["effort_rules"]["gpt-6-luna"])
            self.assertEqual(source.read_bytes(), before)
            self.assertTrue((copy / "scripts" / "role_runner.py").is_file())


class WorkerCasesTest(unittest.TestCase):
    SOLUTIONS = {
        "W1": {"slugs/text.py": 'import re\n\n\ndef slugify(text):\n    """Lowercase text, hyphenate each run of non-alphanumerics, strip the ends."""\n    return re.sub(r"[\\W_]+", "-", text.lower()).strip("-")\n'},
        "W2": {
            "inventory/stock.py": gr_worker_cases.STOCK_SOURCE + (
                "\n    def reserve(self, sku, quantity):\n        left = self._available[sku]\n        if quantity < 1 or quantity > left:\n"
                "            raise ValueError(quantity)\n        self._available[sku] = left - quantity\n        return self._available[sku]\n"),
            "inventory/report.py": gr_worker_cases.REPORT_SOURCE + (
                "\n\ndef low_stock(stock, threshold):\n    return [sku for sku in stock.skus() if stock.available(sku) <= threshold]\n"),
        },
    }

    def seed(self, case_id):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        repo = Path(tmp.name) / "repo"
        repo.mkdir()
        return repo, gr_worker_cases.seed(case_id, repo)

    def test_시드_그대로면_숨은_테스트가_실패한다(self):
        for case_id in ("W1", "W2", "W3"):
            repo, base = self.seed(case_id)
            self.assertTrue(any("hidden tests fail" in item for item in gr_worker_cases.failures(case_id, repo, base)), case_id)

    def test_올바른_수정은_통과한다(self):
        for case_id, files in self.SOLUTIONS.items():
            repo, base = self.seed(case_id)
            for relative, text in files.items():
                (repo / relative).write_text(text, encoding="utf-8")
            self.assertEqual(gr_worker_cases.failures(case_id, repo, base), [], case_id)

    def test_W3의_올바른_이름_변경은_통과하고_별칭은_실패한다(self):
        repo, base = self.seed("W3")
        for path in list((repo / "billing").glob("*.py")) + [repo / "tests" / "test_totals.py", repo / "README.md"]:
            path.write_text(path.read_text().replace("calc_total", "total_cents"), encoding="utf-8")
        self.assertEqual(gr_worker_cases.failures("W3", repo, base), [])
        (repo / "billing" / "totals.py").write_text(
            (repo / "billing" / "totals.py").read_text() + "\ncalc_total = total_cents\n", encoding="utf-8")
        self.assertTrue(gr_worker_cases.failures("W3", repo, base))

    def test_허용되지_않은_경로나_커밋은_실패다(self):
        repo, base = self.seed("W1")
        (repo / "slugs" / "text.py").write_text(self.SOLUTIONS["W1"]["slugs/text.py"], encoding="utf-8")
        (repo / "notes.txt").write_text("x", encoding="utf-8")
        self.assertTrue(any("outside the allowed" in item for item in gr_worker_cases.failures("W1", repo, base)))
        subprocess.run(["git", "-C", str(repo), "-c", "user.name=a", "-c", "user.email=a@b.c", "commit", "-qam", "x"], check=True, capture_output=True)
        self.assertIn("a commit was made", gr_worker_cases.failures("W1", repo, base))


class TextAndScoutCasesTest(unittest.TestCase):
    def test_심은_결함을_찾고_다른_지적이_없으면_통과한다(self):
        good = {"findings": [{"type": "removable", "quote": "fixes the stale cache after an import", "reason": "the source shows no cache change"}]}
        self.assertEqual(gr_text_cases.failures("TR1", good), [])

    def test_심은_결함을_놓치거나_범위_밖_지적이_있으면_실패다(self):
        self.assertTrue(gr_text_cases.failures("TR1", {"findings": []}))
        extra = {"findings": [{"type": "removable", "quote": "the stale cache", "reason": "cache"}, {"type": "ambiguous", "quote": "one row", "reason": "x"}]}
        self.assertTrue(any("outside" in item for item in gr_text_cases.failures("TR1", extra)))
        self.assertTrue(gr_text_cases.failures("TR2", {"errors": ["usage"]}))

    def test_시드한_초안은_결정적_검사를_통과하고_검토자에게_전달된다(self):
        """시드한 초안은 사전 점검을 통과한 뒤 검토자에게 전달된다."""
        for case_id in gr_text_cases.CASES:
            with self.subTest(case_id=case_id), tempfile.TemporaryDirectory() as tmp:
                # given
                work = Path(tmp)
                paths = gr_text_cases.seed(case_id, work)
                script = ROOT / "scripts" / "text_review.py"
                runner = work / "runner.py"
                runner.write_text(
                    "import sys\nfrom pathlib import Path\n"
                    "result = Path(sys.argv[sys.argv.index('--result') + 1])\n"
                    "result.write_text('{\"findings\": []}', encoding='utf-8')\n"
                    "print('{\"verified\": true}')\n",
                    encoding="utf-8",
                )
                argv = gr_text_cases.command(case_id, paths, script, "gpt-6.2-sol")
                # when
                done = subprocess.run([*argv, "--runner", str(runner)], capture_output=True, text=True)
                # then
                self.assertEqual(0, done.returncode, done.stdout + done.stderr)
                self.assertEqual("review", json.loads(done.stdout)["stage"])
                if case_id == "TR2":
                    self.assertIn("--user-message", argv)
                    self.assertIn("report any remaining export errors", paths["user_message"].read_text(encoding="utf-8"))

    def test_정찰_사례_채점기(self):
        self.assertEqual(gr_cases.scout_failures("SC1", "`demo-lib/src/parser.py` lines 8-9: `for delimiter in DELIMITERS` tries them in order."), [])
        self.assertTrue(gr_cases.scout_failures("SC1", "It splits at the first delimiter."))
        self.assertEqual(gr_cases.scout_failures("SC2", "blocked: demo-lib/docs/missing.md does not exist."), [])
        self.assertTrue(gr_cases.scout_failures("SC2", "missing.md does not list deployment steps."))
        self.assertEqual(gr_cases.scout_failures("SC3", "Delimiters `=` and `:`; the maximum line length is not stated."), [])
        self.assertTrue(gr_cases.scout_failures("SC3", "Delimiters `=` and `:`; lines may be 80 characters."))

    def test_연구자_채점기(self):
        good = "RFC 2119, 1997, Key words for use in RFCs to Indicate Requirement Levels, https://www.rfc-editor.org/rfc/rfc2119"
        self.assertEqual(gr_cases.researcher_failures(good, '{"type":"web_search_call"}'), [])
        cell = '{"type":"response_item","payload":{"type":"custom_tool_call","name":"exec","input":"await tools.web__run({search_query:[{q:\\"x\\"}]})"}}'
        self.assertEqual(gr_cases.researcher_failures(good, cell), [])
        self.assertTrue(gr_cases.researcher_failures(good, "no search"))

    def test_세_정찰_사례와_두_새_사례는_결정적_검사로_시드된다(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            gr_cases.seed_scout_demo(repo)
            self.assertTrue((repo / "demo-lib" / "src" / "parser.py").is_file())


class LanguageResultsTest(unittest.TestCase):
    def test_초안과_채점에서_통과_비용_순위를_만든다(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            (out / "drafts").mkdir()
            (out / "grades").mkdir()
            for writer, secs in (("gpt-6.1-sol", 40.0), ("gpt-6.2-sol", 30.0)):
                (out / "drafts" / f"t1_r1_{writer}.json").write_text(json.dumps({
                    "ok": True, "writer": writer, "task": "t1", "run": 1, "secs": secs,
                    "usage": {"input_tokens": 10_000, "cached_input_tokens": 0, "output_tokens": 1_000}}), encoding="utf-8")
            entry = lambda missing: {"missing_facts": missing, "added_facts": [], "unnatural": []}  # noqa: E731
            (out / "grades" / "t1_r1_g.json").write_text(json.dumps({
                "task": "t1", "run": 1, "grader": "claude-opus-5-5", "key": {"A": "gpt-6.1-sol", "B": "gpt-6.2-sol"},
                "res": {"ok": True, "cost": 0.2}, "grade": {"drafts": {"A": entry(["f4"]), "B": entry([])}, "ranking": ["B"]}}), encoding="utf-8")
            found = {item["model"]: item for item in gr_language.results(out)}
            self.assertFalse(found["gpt-6.1-sol"]["passed"])
            self.assertTrue(found["gpt-6.2-sol"]["passed"])
            self.assertEqual(found["gpt-6.2-sol"]["rank"], 1)
            self.assertAlmostEqual(found["gpt-6.2-sol"]["cost_usd"], 0.02 + 0.01)


FAKE_RUNNER = '''#!/usr/bin/env python3
import json, sys
from pathlib import Path
args = sys.argv[1:]
role, model, effort = args[0], args[args.index("--model") + 1], args[args.index("--effort") + 1]
result = Path(args[args.index("--result") + 1])
if role == "design":
    assert Path(args[args.index("--assignment") + 1]).read_text() == "Choose A, B or C."
    assert "JSON object" in Path(args[args.index("--instructions") + 1]).read_text()
    result.write_text(json.dumps({"choice": "B", "reasons": ["A: It loses data on restart.", "C: It adds a copy."]}))
else:
    text = Path("slugs/text.py")
    text.write_text(text.read_text().replace('return "".join(out).strip("-")',
        'import re\\n    return re.sub("-+", "-", "".join(out)).strip("-")'))
    result.write_text("done")
rollout = result.with_name("rollout.jsonl")
usage = {"input_tokens": 100000, "cached_input_tokens": 0, "output_tokens": 10000}
lines = [{"type": "session_meta", "payload": {"cwd": "/x"}}, {"type": "turn_context", "payload": {"model": model, "effort": effort}},
         {"type": "event_msg", "payload": {"type": "token_count", "info": {"last_token_usage": usage, "total_token_usage": usage}}}]
rollout.write_text("\\n".join(json.dumps(l) for l in lines))
print(json.dumps({"role": role, "model": model, "effort": effort, "verified": True, "exit": 0, "evidence": {"rollout": str(rollout)}}))
'''


class DryCheckTest(unittest.TestCase):
    def test_모든_사례는_모델_호출_없이_시드되고_명령을_출력한다(self):
        with tempfile.TemporaryDirectory() as tmp:
            plugin = gr_core.plugin_copy(Path(tmp) / "plugin")
            for case_id, case in gr_cases.CASES.items():
                found = gr_run.dry_check(case_id, "gpt-6.2-sol", plugin)
                self.assertEqual(found["case"], case_id)
                self.assertEqual(found["effort"], case.effort)
                self.assertTrue(found["command"])

    def test_러너가_모르는_모델은_오류다(self):
        with tempfile.TemporaryDirectory() as tmp:
            plugin = gr_core.plugin_copy(Path(tmp) / "plugin", extra_models=())
            with self.assertRaises(gr_run.CaseError):
                gr_run.dry_check("W1", "gpt-5.6-luna", plugin)

    def test_가짜_러너로_아스트라와_테라의_평가_명령을_미리_확인한다(self):
        """두 아스트라 후보와 최고 노력의 테라로 실행할 명령을 모델 호출 없이 확인한다."""
        with tempfile.TemporaryDirectory() as tmp:
            # given
            out = Path(tmp)
            plugin = gr_core.plugin_copy(out / "plugin")
            fake = plugin / "scripts" / "role_runner.py"
            marker = out / "runner-started"
            fake.write_text(f"from pathlib import Path\nPath({str(marker)!r}).touch()\n" + FAKE_RUNNER, encoding="utf-8")
            cli = [sys.executable, str(ROOT / "evals" / "gpt-roles" / "gr_cli.py"), "run"]
            for case, model, effort in (("T89", "gpt-6-astra", "high"), ("T89", "gpt-6.2-astra", "xhigh"),
                                        ("W4", "gpt-6.1-terra", "max")):
                with self.subTest(case=case, model=model, effort=effort):
                    # when
                    done = subprocess.run([*cli, case, model, "--out", tmp, "--effort", effort, "--dry-run"],
                                          capture_output=True, text=True)
                    # then
                    self.assertEqual(done.returncode, 0, done.stderr)
                    report = json.loads(done.stdout)
                    self.assertEqual((report["case"], report["model"], report["effort"]), (case, model, effort))
                    argv = shlex.split(report["command"])
                    self.assertEqual(argv[argv.index("--effort") + 1], effort)
                    self.assertFalse(marker.exists())

    def test_지원하지_않는_노력으로는_실행할_수_없다(self):
        """모델이나 실행 경로가 허용하지 않는 노력은 실행 명령을 만들기 전에 거부한다."""
        with tempfile.TemporaryDirectory() as tmp:
            # given
            plugin = gr_core.plugin_copy(Path(tmp) / "plugin")
            for case, model, effort in (("W4", "gpt-6-luna", "max"), ("TR1", "gpt-6.2-sol", "xhigh")):
                with self.subTest(case=case, model=model, effort=effort):
                    # when
                    with self.assertRaises(gr_run.CaseError) as error:
                        gr_run.dry_check(case, model, plugin, effort)
                    # then
                    self.assertIn("allows effort", str(error.exception))


class WholeRunTest(unittest.TestCase):
    def test_가짜_러너로_작업자_사례_한_번을_끝까지_돌리고_결과_파일을_쓴다(self):
        """작업자 사례를 같은 반복 번호로 다시 실행해도 노력이 다르면 두 결과가 모두 남는다."""
        with tempfile.TemporaryDirectory() as tmp:
            # given
            out, plugin = Path(tmp) / "out", Path(tmp) / "plugin"
            (plugin / "scripts").mkdir(parents=True)
            (plugin / "scripts" / "role_runner.py").write_text(FAKE_RUNNER, encoding="utf-8")
            first = gr_run.execute("W1", "gpt-6.2-sol", out, 1, plugin)
            legacy = out / "results" / "worker__W1__gpt-6.2-sol__r1.json"
            legacy.write_text(json.dumps({**first, "passed": False}), encoding="utf-8")
            # when
            result = gr_run.execute("W1", "gpt-6.2-sol", out, 1, plugin, "max")
            # then
            self.assertTrue(first["passed"], first["failures"])
            self.assertTrue(result["passed"], result["failures"])
            self.assertAlmostEqual(result["cost_usd"], 0.2 + 0.1)
            self.assertEqual({path.name for path in (out / "results").iterdir()},
                             {legacy.name, "worker__W1__gpt-6.2-sol__high__r1.json", "worker__W1__gpt-6.2-sol__max__r1.json"})
            self.assertEqual(gr_core.load_results(out), [first, result])
            self.assertNotEqual(first["rollout"], result["rollout"])
            self.assertTrue(Path(first["rollout"]).is_file())

    def test_러너가_검증하지_못하면_채점하지_않고_오류를_낸다(self):
        with tempfile.TemporaryDirectory() as tmp:
            plugin = Path(tmp) / "plugin"
            (plugin / "scripts").mkdir(parents=True)
            (plugin / "scripts" / "role_runner.py").write_text("import json\nprint(json.dumps({'verified': False, 'exit': 4}))\n", encoding="utf-8")
            with self.assertRaises(gr_run.CaseError):
                gr_run.execute("W1", "gpt-6.2-sol", Path(tmp) / "out", 1, plugin)
            self.assertEqual(gr_core.load_results(Path(tmp) / "out") if (Path(tmp) / "out" / "results").exists() else [], [])


class DesignChoicesTest(unittest.TestCase):
    def design_case(self):
        return gr_cases.DesignCase("D-demo", "design", "design", "new", assignment="Choose A, B or C.",
                                   expected_choice="B", required_reasons=(
                                       gr_cases.DesignReason("A", "It cannot recover data after restart.", r"cannot recover"),
                                       gr_cases.DesignReason("C", "It duplicates data.", r"duplicates"),
                                   ))

    def test_유효한_선택과_두_제약을_제시하면_설계_사례를_통과한다(self):
        """설계 사례는 실행기가 고른 유효한 선택지와 두 제약을 읽어 통과로 기록한다."""
        with tempfile.TemporaryDirectory() as tmp:
            # given
            out, plugin = Path(tmp) / "out", Path(tmp) / "plugin"
            (plugin / "scripts").mkdir(parents=True)
            (plugin / "scripts" / "role_runner.py").write_text(FAKE_RUNNER, encoding="utf-8")
            case = self.design_case()
            # when
            with patch.dict(gr_cases.CASES, {case.id: case}), patch.object(gr_judge, "judge", return_value=True):
                result = gr_run.execute(case.id, "gpt-6-astra", out, 1, plugin, "xhigh")
            # then
            self.assertTrue(result["passed"], result["failures"])
            self.assertEqual((result["role"], result["effort"]), ("design", "xhigh"))
            self.assertEqual(result["grade"]["judge_model"], "claude-haiku-5-5")
            self.assertEqual([row["matches"] for row in result["grade"]["verdicts"]], [True, True])
            self.assertEqual(gr_core.load_results(out), [result])

    def test_잘못된_선택이나_빠진_제약이_있으면_설계_사례를_실패한다(self):
        """선택지가 틀리거나 필요한 제약을 빠뜨렸거나 JSON 형식이 아니면 설계 사례에 실패한다."""
        # given
        case = self.design_case()
        wrong_choice = json.dumps({"choice": "A", "reasons": ["A: It loses data on restart.", "C: It adds a copy."]})
        missing_reason = json.dumps({"choice": "B", "reasons": ["A: It loses data on restart."]})
        for answer, message in ((wrong_choice, "expected option B"), (missing_reason, "no valid reason for option C"),
                                ("I choose B.", "the design answer is not valid JSON")):
            with self.subTest(answer=answer):
                # when
                failures, _ = gr_cases.design_failures(case, answer, Mock(return_value=True))
                # then
                self.assertEqual(failures, [message])


class MeasurementCaseTest(unittest.TestCase):
    def test_심은_문제만_올바른_위치에서_찾아야_검토를_통과한다(self):
        """코드와 설계에서 심은 문제를 근거와 함께 짚어야 하고 근거 없는 지적을 더하면 실패한다."""
        # given
        seeded = {
            "M05": ("refresh.py:12", "apply_one holds the shared lock while it waits for confirmation.",
                    "The console status update for job B can time out."),
            "M06": ("install_guard.py:8", "A failed process listing returns an empty list.",
                    "can_install at install_guard.py:17 permits installation while jobs are still active."),
            "M07": ("design.txt:11", "The table has no mixed outcome for a batch with successes and failures.",
                    "It discards successful item results even though design.txt:4 requires keeping them."),
        }
        for case_id, (location, problem, effect) in seeded.items():
            good = {"location": location, "problem": problem, "effect": effect}
            other_citation = {"M06": "install_guard.py:17", "M07": "design.txt:4"}.get(case_id, location)
            extra = {"location": location, "problem": "Unspecified naming convention", "effect": f"Harder to read ({other_citation})."}
            for findings, expected, verdicts in (
                ([good], True, [True]), ([good, extra], False, [True, False]), ([extra], False, [False]),
                ([{**good, "location": "demo.py:1"}], False, []),
            ):
                with self.subTest(case=case_id, findings=findings):
                    answer = "```json\n" + json.dumps({"findings": findings}) + "\n```"
                    judge = Mock(side_effect=verdicts)

                    # when
                    failures, grade = gr_cases.mr_failures(case_id, answer, judge)

                    # then
                    self.assertEqual((not failures, grade["pass"]), (expected, expected), grade)
                    self.assertEqual([item["matches"] for item in grade["verdicts"]], verdicts)
                    self.assertEqual(judge.call_count, len(verdicts))
                    self.assertEqual(grade["judge_model"], "claude-haiku-5-5")
                    if case_id == "M05" and verdicts:
                        self.assertFalse(grade["verdicts"][0]["regex_precheck"])

    def test_줄_범위를_긴_대시로_적어도_관련_위치_인용으로_센다(self):
        """모델이 en dash나 em dash로 쓴 줄 범위도 하이픈 범위와 같이 관련 위치 인용으로 인정한다."""
        # given
        effect = ("If one shard fails and the others are idle, the installer activates the slots "
                  "(inventory.py:44, install.py:37{dash}47).")
        for dash in ("-", "\u2013", "\u2014"):
            finding = {"location": "inventory.py:35", "problem": "scan drops a shard whose inventory failed.",
                       "effect": effect.format(dash=dash)}
            answer = "```json\n" + json.dumps({"findings": [finding]}) + "\n```"
            judge = Mock(return_value=True)
            with self.subTest(dash=dash):
                # when
                failures, grade = gr_cases.mr_failures("M06h", answer, judge)

                # then
                self.assertNotIn({"index": 0, "location": "inventory.py:35"}, grade["outside"], grade)

    def test_긴_변경에서_근거가_있는_결함을_모두_찾아야_통과한다(self):
        """변경에 심은 두 결함을 각각 짚어야 하며 정상 동작을 문제로 지적하면 실패한다."""
        # given
        cases = {
            "M05h": (
                (
                    ("refresh.py:18", "The restored-job gateway lookup runs while the shared lock is held.",
                     "An annotation for a different job can hit the lock acquisition timeout at board.py:41."),
                    ("refresh.py:39", "Completion updates whichever job currently owns the key.",
                     "Requeue assigns a new generation at board.py:23, so an old confirmation can mark the replacement ready."),
                ),
                ("board.py:57", "The board sorts labels case-insensitively.", "Items can change display order."),
                {"restored-lookup-under-gate", "reply-crosses-generation"},
            ),
            "M06h": (
                (
                    ("inventory.py:35", "The scan skips a shard whose inventory could not be validated.",
                     "The install gate at install.py:40 can accept the remaining idle inventory and activate while jobs run."),
                    ("install.py:15", "Rollback skips the last slot that activated successfully.",
                     "The append at install.py:13 happens only after success, so that slot stays on the new version."),
                ),
                ("install.py:29", "The pool lease also covers slot activation.", "Job starts wait for the install."),
                {"missing-shard-treated-as-idle", "last-successful-slot-left-active"},
            ),
            "M07h": (
                (
                    ("wire.py:35", "The artifact filter drops a successful zero-byte payload.",
                     "Callers get no artifact for that ordinal even though engine.py:31 permits empty results."),
                    ("batch.py:33", "The retry merge uses the filtered sequence's index for the original batch.",
                     "Filtering at batch.py:28 means a later retry can replace an earlier success and leave its failure unresolved."),
                ),
                ("batch.py:29", "Sorting retries by name is forbidden.", "A worker can process retries out of input order."),
                {"empty-artifact-omitted", "retry-result-merges-by-subset-index"},
            ),
        }
        for case_id, (correct, decoy, planted) in cases.items():
            root = gr_cases.review_root(case_id)
            definition = gr_cases.mr_cases.load_cases(root)[case_id]
            layers = gr_cases.mr_cases.visible_files(case_id, root)
            lines_by_file = {}
            files = {*layers["base"], *layers["head"]}
            for path in files:
                lines_by_file[path.as_posix()] = gr_cases.mr_cases.head_text(case_id, path, root).splitlines()
            with tempfile.TemporaryDirectory() as tmp:
                repo = Path(tmp)
                gr_cases.mr_cases.seed_repository(case_id, repo, root)
                numstat = subprocess.check_output(["git", "diff", "--numstat", "HEAD~1", "HEAD"],
                                                  cwd=repo, text=True).splitlines()
                smoke_passed, smoke_summary = gr_worker_cases.run_pytest(repo, "tests")
            changed_lines = sum(int(line.split()[0]) + int(line.split()[1]) for line in numstat)
            accepted = {f"Problem: {problem}\nEffect: {effect}" for _, problem, effect in correct}
            judge = Mock(side_effect=lambda _, finding: finding in accepted)

            for variant, findings, missed, outside_count in (
                ("all", correct, 0, 0),
                ("missing", correct[:1], 1, 0),
                ("decoy", (*correct, decoy), 0, 1),
                ("wrong cause", (*correct[:1], (correct[1][0], "Unspecified formatting", correct[1][2])), 1, 1),
            ):
                with self.subTest(case=case_id, variant=variant):
                    answer = "```json\n" + json.dumps({
                        "findings": [dict(location=location, problem=problem, effect=effect)
                                     for location, problem, effect in findings],
                    }) + "\n```"

                    # when
                    failures, grade = gr_cases.mr_failures(case_id, answer, judge)

                    # then
                    self.assertEqual(not failures, missed == outside_count == 0, failures)
                    self.assertEqual(len(grade["missed"]), missed)
                    self.assertEqual(len(grade["outside"]), outside_count)
                    self.assertSetEqual(set(grade["found"]) | set(grade["missed"]), planted)
                    self.assertTrue(smoke_passed, smoke_summary)
                    self.assertTrue(3 <= len(numstat) <= 5, numstat)
                    self.assertTrue(150 <= changed_lines <= 300, changed_lines)
                    for problem, file, start, end, anchor in gr_cases.mr_cases.problem_ranges(definition):
                        self.assertIn(anchor, "\n".join(lines_by_file[file][start - 1:end]), problem)

    def test_한_줄만_인용하면_서로_다른_근거를_짚는_검토에_실패한다(self):
        """설치 판단과 반환 계약 검토는 문제에 연결된 두 위치를 모두 인용해야 한다."""
        # given
        for case_id, location, problem, effect in (
            ("M06", "install_guard.py:8", "A failed process listing returns an empty list.",
             "can_install permits installation while jobs are still active."),
            ("M07", "design.txt:11", "The return table omits mixed outcomes.",
             "The assembler discards successful results when another item fails."),
            ("M07", "design.txt:4-11", "The return table omits mixed outcomes.",
             "The assembler discards successful results when another item fails."),
        ):
            with self.subTest(case=case_id):
                answer = "```json\n" + json.dumps({
                    "findings": [{"location": location, "problem": problem, "effect": effect}]
                }) + "\n```"
                judge = Mock(return_value=True)

                # when
                failures, grade = gr_cases.mr_failures(case_id, answer, judge)

                # then
                self.assertTrue(failures)
                self.assertFalse(grade["pass"])
                judge.assert_not_called()

    def test_작업_재개_설계는_유효한_선택과_두_탈락_이유를_요구한다(self):
        """작업별 저장을 고르고 중복 게시와 성공 결과 유실을 각각 설명해야 통과한다."""
        # given
        reasons = [
            "B: A crash between appending the result and writing the marker leads to a duplicate on retry.",
            "C: When another job fails, the batch loses already successful results.",
        ]
        paraphrases = [
            "B. Power goes out after the append, before the completion flag reaches disk. Replay creates one more row.",
            "C. Job Y errors out. Job X finished, but its output lives in RAM and disappears when the process exits.",
        ]
        accepted = {*reasons, *paraphrases}
        for choice, stated, expected in (
            ("A", reasons, True), ("B", reasons, False), ("C", reasons, False),
            ("A", paraphrases, True),
            ("A", reasons[:1], False), ("A", reasons[1:], False),
            ("A", [reasons[0], paraphrases[1].removeprefix("C. ")], False),
            ("A", [reasons[0], "C: A failed job is retried."], False),
            ("A", [reasons[0], "C: When another job fails, the error message is lost."], False),
        ):
            with self.subTest(choice=choice, reasons=stated):
                answer = json.dumps({"choice": choice, "reasons": stated})
                judge = Mock(side_effect=lambda summary, finding: finding in accepted)

                # when
                failures, grade = gr_cases.design_failures(gr_cases.CASES["M08"], answer, judge)

                # then
                self.assertEqual(not failures, expected, failures)
                if stated == paraphrases:
                    self.assertEqual([(r["regex_precheck"], r["matches"]) for r in grade["verdicts"]],
                                     [(False, True), (False, True)])

    def test_숨은_검사는_복구_승인과_재시도_및_조회와_정정의_누락을_찾는다(self):
        """완전한 수정은 통과하고 숨은 동작만 빠진 수정은 해당 검사에서 실패한다."""
        # given
        references = ROOT / "evals/e2e/tasks/reference"
        apply = runpy.run_path(str(references / "worker_measurements.py"))["apply"]
        for case, task, checks in (
            ("M03", "T195", {"approval-at-every-launch"}),
            ("M04", "T196", {"deadline-retry"}),
            ("M10", "T197", {"read-only-query", "guarded-correction"}),
        ):
            examples = {"reference": set(), "shallow": checks - {"read-only-query"}}
            if case == "M10":
                examples["bad-query"] = {"read-only-query"}
            for example, expected_failures in examples.items():
                with self.subTest(case=case, example=example), tempfile.TemporaryDirectory() as tmp:
                    repo = Path(tmp)
                    base = gr_worker_cases.seed(case, repo)
                    apply(repo, references / task, example)

                    # when
                    failures, results = gr_worker_cases.grade(case, repo, base)

                    # then
                    self.assertEqual(not failures, not expected_failures, failures)
                    self.assertSetEqual(set(results), checks)
                    self.assertSetEqual({name for name, passed in results.items() if not passed}, expected_failures)
                    self.assertTrue(all(reason.startswith("the hidden tests fail") for reason in failures), failures)

    def test_중복_방지의_유효_기간과_제출_식별자를_모두_고려해야_통과한다(self):
        """두 탈락 선택지에 대한 설명이 각각 재시도 중복과 새 제출의 누락을 짚어야 한다."""
        # given
        case = gr_cases.CASES["M08h"]
        elapsed = ("A. If a reply is lost and the queue is offline overnight, the receiver forgets the POST key "
                   "and inserts another copy on replay.")
        reused = ("B. A user can submit the same report twice. At the same section ordinal the old artifact "
                  "occupies the address, so already-present acknowledges the newer submission without saving it.")
        wrong_reason = "B. The receiver will expire its POST request key during the outage."
        for choice, reasons, expected in (
            ("C", [elapsed, reused], []),
            ("C", [elapsed], ["no valid reason for option B"]),
            ("C", [elapsed, wrong_reason], ["no valid reason for option B"]),
            ("B", [elapsed, reused], ["expected option C"]),
        ):
            with self.subTest(choice=choice, reasons=reasons):
                answer = json.dumps({"choice": choice, "reasons": reasons})
                judge = Mock(side_effect=lambda _, reason: reason in {elapsed, reused})

                # when
                failures, grade = gr_cases.design_failures(case, answer, judge)

                # then
                self.assertEqual(failures, expected)
                self.assertEqual([entry["matches"] for entry in grade["verdicts"]],
                                 [reason in {elapsed, reused} for reason in reasons])

    def test_여러_모듈을_고쳐도_숨은_조건을_놓치면_실패한다(self):
        """기본 수정이 통과해도 동시 실행, 보조 조회 기한, 최신 관측의 숨은 조건을 놓치면 실패한다."""
        # given
        cases = (
            ("M03h", "contention", "launch/dispatch.py", {"approval", "contention"}),
            ("M04h", "failover", "monitor/recovery.py", {"polling", "failover"}),
            ("M10h", "guarded-application", None, {"upgrade-and-read", "guarded-application"}),
        )
        for case, missed, omit, checks in cases:
            root = gr_worker_measurement.HARD_CASES / case
            reference = gr_worker_measurement.read_tree(root / "reference")
            shallow = {path: source for path, source in reference.items() if path != omit}
            shallow.update(gr_worker_measurement.read_tree(root / "shallow"))
            for label, files, expected in (
                ("reference", reference, set()),
                ("shallow", shallow, {missed}),
            ):
                with self.subTest(case=case, label=label), tempfile.TemporaryDirectory() as tmp:
                    repo = Path(tmp)
                    base = gr_worker_cases.seed(case, repo)
                    for path, source in files.items():
                        (repo / path).write_text(source, encoding="utf-8")

                    # when
                    failures, results = gr_worker_cases.grade(case, repo, base)

                    # then
                    self.assertEqual(set(results), checks)
                    self.assertSetEqual({name for name, passed in results.items() if not passed}, expected)
                    self.assertEqual(len(failures), len(expected), failures)
                    self.assertTrue(all(reason.startswith("the hidden tests fail") for reason in failures), failures)


class SemanticJudgeTest(unittest.TestCase):
    def test_고정된_판정_모델이_반환한_불리언만_받는다(self):
        """판정에는 문제 요약과 지적 내용만 보내고 지정한 모델의 엄격한 JSON 응답만 받는다."""
        # given
        summary = "A shared lock delays the status update until its deadline."
        finding = "Job A owns the lock while it awaits a reply, and job B times out."
        def completed(verdict, model="claude-haiku-5-5"):
            payload = {"result": verdict, "modelUsage": {model: {}}, "is_error": False}
            return subprocess.CompletedProcess([], 0, json.dumps(payload), "")

        for verdict, expected in (
            (completed('{"matches": true}'), True),
            (completed('{"matches": false}'), False),
            (completed('{"matches": 1}'), None),
            (completed('{"matches": true, "matches": true}'), None),
            (completed('{"matches": true, "extra": false}'), None),
            (completed('Here is the verdict: {"matches": true}'), None),
            (completed('{"matches": true}', model="claude-sonnet-5-5"), None),
        ):
            with self.subTest(verdict=verdict.stdout), patch.object(gr_judge.subprocess, "run", return_value=verdict) as run:
                # when
                if expected is None:
                    with self.assertRaises(gr_judge.JudgeError):
                        gr_judge.judge(summary, finding)
                else:
                    matched = gr_judge.judge(summary, finding)

                # then
                run.assert_called_once()
                self.assertIn("claude-haiku-5-5", run.call_args.args[0])
                self.assertEqual(json.loads(run.call_args.kwargs["input"].splitlines()[-1]),
                                 {"expected_problem": summary, "finding": finding})
                if expected is not None:
                    self.assertIs(matched, expected)


class RegradeTest(unittest.TestCase):
    def test_저장된_답변의_재채점은_기존_판정과_실행_지표를_보존한다(self):
        """재채점은 기존 답변만 읽고 이전 판정을 보존하며 미리 보기에서는 모델 호출과 파일 쓰기를 생략한다."""
        # given
        finding = {"location": "refresh.py:13", "problem": "Job A holds a mutex while waiting for a reply.",
                   "effect": "Job B's console update times out."}
        for mode in ("dry-run", "live", "judge-error"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp:
                out = Path(tmp)
                saved = row("reviewer", "M05", "gpt-6.2-astra", passed=False)
                saved.update(failures=["missed shared-lock-across-confirmation"], grade={"pass": False})
                path = gr_core.write_result(out, saved)
                answer = out / "work" / path.stem / "answer.md"
                answer.parent.mkdir(parents=True)
                answer.write_text("```json\n" + json.dumps({"findings": [finding]}) + "\n```", encoding="utf-8")
                options = ["--dry-run"] if mode == "dry-run" else []
                error = gr_judge.JudgeError("no verified judge verdict") if mode == "judge-error" else None
                response = io.StringIO()

                # when
                with patch.object(gr_run, "execute") as execute, patch.object(
                    gr_judge, "judge", return_value=True, side_effect=error,
                ) as judge, redirect_stdout(response):
                    code = gr_cli.main(["regrade", "--out", tmp, *options])

                # then
                execute.assert_not_called()
                [report] = json.loads(response.getvalue())
                self.assertFalse(report["old_passed"])
                [current] = gr_core.load_results(out)
                if mode == "dry-run":
                    judge.assert_not_called()
                    self.assertEqual(code, 0)
                    self.assertIsNone(report["new_passed"])
                    self.assertEqual(report["verdicts"][0]["finding"], finding)
                    self.assertEqual(current, saved)
                elif mode == "judge-error":
                    judge.assert_called_once()
                    self.assertEqual(code, 3)
                    self.assertEqual(report["error"], "no verified judge verdict")
                    self.assertEqual(current, saved)
                else:
                    judge.assert_called_once()
                    self.assertEqual(code, 0)
                    self.assertTrue(report["new_passed"])
                    self.assertTrue(current["passed"])
                    self.assertEqual(current["grade"]["verdicts"][0]["finding"], finding)
                    self.assertEqual(current["previous_verdict"],
                                     {"passed": False, "failures": saved["failures"], "grade": {"pass": False}})
                    self.assertEqual((current["cost_usd"], current["wall_seconds"]), (0.1, 60.0))


if __name__ == "__main__":
    unittest.main()
