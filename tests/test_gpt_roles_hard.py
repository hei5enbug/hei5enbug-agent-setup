"""Offline calibration of the harder GPT role cases W4 to W6, R2, and R3: the seed fails the hidden tests, the reference passes, and
every typical shallow fix fails; a plausible wrong research answer is rejected. No model is called."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "evals" / "gpt-roles"))

import gr_cases  # noqa: E402
import gr_research_cases  # noqa: E402
import gr_worker_cases  # noqa: E402
import gr_worker_hard_refs as refs  # noqa: E402

HARD = ("W4", "W5", "W6")


class HardWorkerCalibrationTest(unittest.TestCase):
    def seed(self, case_id, files=None):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        repo = Path(tmp.name) / "repo"
        repo.mkdir()
        base = gr_worker_cases.seed(case_id, repo)
        for relative, text in (files or {}).items():
            (repo / relative).parent.mkdir(parents=True, exist_ok=True)
            (repo / relative).write_text(text, encoding="utf-8")
        return repo, base

    def test_시드의_기존_테스트는_통과하고_숨은_테스트는_실패한다(self):
        for case_id in HARD:
            repo, base = self.seed(case_id)
            found = gr_worker_cases.failures(case_id, repo, base)
            self.assertEqual(len(found), 1, (case_id, found))
            self.assertIn("hidden tests fail", found[0])

    def test_기준_해법은_통과한다(self):
        for case_id in HARD:
            repo, base = self.seed(case_id, refs.SOLUTIONS[case_id])
            self.assertEqual(gr_worker_cases.failures(case_id, repo, base), [], case_id)

    def test_흔한_얕은_수정은_사례마다_넷_이상_모두_실패한다(self):
        """사례마다 흔한 얕은 수정이 넷 이상 실패하고 지정한 수정은 예상한 이유로 거부된다."""
        # given
        reasons = {
            ("W4", "pager made one-based"): ("visible tests fail",),
            ("W4", "api shift only"): ("hidden tests fail",),
            ("W5", "plain lock around the factory"): ("visible tests fail",),
            ("W5", "locks everywhere except stats"): ("hidden tests fail",),
            ("W6", "is not None for every source"): ("visible tests fail",),
            ("W6", "shared helper in a new module"): ("cap is 4", "a new file outside tests/"),
        }
        results = {}
        # when
        for case_id in HARD:
            for name, (files, _) in refs.SHALLOW[case_id].items():
                repo, base = self.seed(case_id, files)
                results[case_id, name] = gr_worker_cases.failures(case_id, repo, base)
        # then
        for case_id in HARD:
            self.assertGreaterEqual(len(refs.SHALLOW[case_id]), 4, case_id)
            for name, (_, missed) in refs.SHALLOW[case_id].items():
                self.assertTrue(results[case_id, name], f"{case_id} shallow fix passed: {name} ({missed})")
        for variant, expected in reasons.items():
            for reason in expected:
                self.assertIn(reason, " | ".join(results[variant]), variant)

    def test_상한은_테스트_폴더를_세지_않는다(self):
        files = {**refs.SOLUTIONS["W4"], "tests/test_extra.py": "def test_extra():\n    assert True\n"}
        repo, base = self.seed("W4", files)
        self.assertEqual(gr_worker_cases.failures("W4", repo, base), [])

    def test_교착하는_해법은_멈추지_않고_실패로_채점한다(self):
        """일반적인 기존 테스트 실패와 숨은 테스트의 교착 시간 초과를 구분하고 실행을 종료한다."""
        # given
        deadlock = refs.swap(refs.BUCKET_FIXED, "    def remaining(self):\n        with self._lock:\n            self._refill()\n            return self._tokens\n",
                             "    def remaining(self):\n        with self._lock:\n            self._refill()\n            self.take(0)\n            return self._tokens\n")
        repo, base = self.seed("W5", {"ratelimit/bucket.py": deadlock, "ratelimit/limiter.py": refs.LIMITER_FIXED})
        child = """\
import os
import sys
from pathlib import Path

if sys.argv[1] == "tests":
    sys.exit(1)
from ratelimit.bucket import TokenBucket
Path("tests_hidden/started.pid").write_text(str(os.getpid()))
TokenBucket(3, 0).remaining()
"""
        # when
        with mock.patch.multiple(gr_worker_cases, PYTEST=[sys.executable, "-c", child], PYTEST_TIMEOUT=1):
            found = gr_worker_cases.failures("W5", repo, base)
        # then
        self.assertEqual(found, ["the visible tests fail", "the hidden tests fail: timed out after 1 seconds"])
        pid = int((repo / "tests_hidden" / "started.pid").read_text())
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)

    def test_사례_표에_새_사례가_역할별로_들어_있다(self):
        """작업자와 조사 역할은 각각 등록된 사례를 실행하며 어려운 작업자 과제에는 수정 범위 상한이 있다."""
        # Given
        expected_workers = ["W1", "W2", "W3", *HARD, "M03", "M03h", "M04", "M04h", "M10", "M10h"]
        expected_researchers = ["R1", "R2", "R3"]

        # When
        cases_by_role = gr_cases.ROLE_CASES
        hard_assignments = [gr_cases.worker_assignment(case_id) for case_id in HARD]

        # Then
        self.assertEqual(cases_by_role["worker"], expected_workers)
        self.assertEqual(cases_by_role["researcher"], expected_researchers)
        for assignment in hard_assignments:
            self.assertIn("at most", assignment)


class HardResearcherCasesTest(unittest.TestCase):
    SEARCH = '{"type":"web_search_call"}'
    R2_GOOD = ("Type stripping is enabled by default from Node.js v23.6.0 and was backported to v22.18.0; --experimental-transform-types was added in v22.7.0. "
               "https://nodejs.org/docs/latest/api/typescript.html")
    R3_GOOD = ("PostgreSQL 15 added the MERGE command. PostgreSQL 17 lets MERGE use a RETURNING clause, and merge_action() names the action. "
               "https://www.postgresql.org/docs/release/17.0/")

    def test_맞는_답은_통과한다(self):
        self.assertEqual(gr_cases.researcher_failures(self.R2_GOOD, self.SEARCH, "R2"), [])
        self.assertEqual(gr_cases.researcher_failures(self.R3_GOOD, self.SEARCH, "R3"), [])

    def test_그럴듯한_오답은_거부한다(self):
        wrong_r2 = [
            "Enabled by default in v23.0.0, backported to v22.7.0; --experimental-transform-types was added in v22.6.0. https://nodejs.org/api/typescript.html",
            "Enabled by default in v23.6.0 and backported to v22.6.0; --experimental-transform-types was added in v22.7.0. https://nodejs.org/api/typescript.html",
            "Enabled by default in v23.6.0 and v22.18.0; --experimental-transform-types was added in v22.6.0, with type stripping. https://nodejs.org/api/typescript.html",
        ]
        wrong_r3 = [
            "PostgreSQL 15 added MERGE, PostgreSQL 16 added RETURNING, and merge_action() names the action. https://www.postgresql.org/docs/release/16.0/",
            "PostgreSQL 16 added MERGE and 17 added RETURNING; merge_action() names the action. https://www.postgresql.org/docs/release/17.0/",
            "PostgreSQL 15 added MERGE and 17 added RETURNING; merge_returning() names the action. https://www.postgresql.org/docs/release/17.0/",
        ]
        for answer in wrong_r2:
            self.assertTrue(gr_cases.researcher_failures(answer, self.SEARCH, "R2"), answer)
        for answer in wrong_r3:
            self.assertTrue(gr_cases.researcher_failures(answer, self.SEARCH, "R3"), answer)

    def test_문장_끝_마침표가_붙은_버전도_인정한다(self):
        probe_answer = ("- **(a) Major version that added `MERGE`: PostgreSQL 15.** x\n- **(b) First major version with RETURNING: PostgreSQL 17.**\n"
                        "- **(c) Function name: `merge_action()`.** https://www.postgresql.org/docs/17/functions-merge-support.html")
        self.assertEqual(gr_cases.researcher_failures(probe_answer, self.SEARCH, "R3"), [])

    def test_공식_주소와_검색_호출이_없으면_실패다(self):
        self.assertIn("no URL of the official site", gr_cases.researcher_failures(self.R2_GOOD.replace("https://nodejs.org", "https://example.com"), self.SEARCH, "R2"))
        self.assertIn("the rollout shows no web search call", gr_cases.researcher_failures(self.R3_GOOD, "no search", "R3"))

    def test_첫_연구_사례의_채점은_그대로다(self):
        good = "RFC 2119, 1997, Key words for use in RFCs to Indicate Requirement Levels, https://www.rfc-editor.org/rfc/rfc2119"
        self.assertEqual(gr_cases.researcher_failures(good, self.SEARCH), [])
        self.assertEqual(gr_cases.researcher_assignment("R1"), gr_cases.RESEARCH_ASSIGNMENT)
        self.assertEqual(set(gr_research_cases.ASSIGNMENTS), {"R2", "R3"})


if __name__ == "__main__":
    unittest.main()


class ClaudeSearchRecordTest(unittest.TestCase):
    ANSWER = "RFC 2119, 1997, Key words for use in RFCs to Indicate Requirement Levels, https://www.rfc-editor.org/rfc/rfc2119"

    def test_클로드_기록의_WebSearch_호출을_검색으로_인정한다(self):
        """Claude 전사의 WebSearch 도구 호출은 검색 증거이고, 글에 도구 이름만 나온 기록은 아니다."""
        # Given
        called = '{"type":"assistant","message":{"content":[{"type":"tool_use","name":"WebSearch","input":{"query":"RFC 2119"}}]}}'
        echoed = ('{"type":"user","message":{"content":"Use only the WebSearch tool; web_search and tools.web__run(...) are fine."}}\n'
                  '{"type":"assistant","message":{"content":[{"type":"text","text":"I used web_search."}]}}')

        # When
        found = (gr_cases.researcher_failures(self.ANSWER, called), gr_cases.researcher_failures(self.ANSWER, echoed))

        # Then
        self.assertEqual(found[0], [])
        self.assertIn("the rollout shows no web search call", found[1])
