from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock


REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "text_review.py"
DEFAULT_MODEL = "gpt-6.1-sol"
TOOL_MARK_HEADING = "## Cut item: tool marks"

FAKE_RUNNER = textwrap.dedent(
    """
    import json, os, sys
    argv = sys.argv[1:]
    value = lambda flag: argv[argv.index(flag) + 1]
    capture = Path = None
    out = os.environ["FAKE_OUT"]
    with open(os.path.join(out, "started"), "a") as handle:
        handle.write("1\\n")
    mode = os.environ["FAKE_MODE"]
    if mode in ("split", "split3"):
        try:
            os.close(os.open(os.path.join(out, "first"), os.O_CREAT | os.O_EXCL))
            mode = "findings" if mode == "split" else "exit3"
        except FileExistsError:
            mode = "none"
    with open(os.path.join(out, "argv.json"), "w") as handle:
        json.dump(argv, handle)
    with open(os.path.join(out, "cwd.json"), "w") as handle:
        json.dump({"cwd": os.getcwd(), "git": os.path.isdir(os.path.join(os.getcwd(), ".git"))}, handle)
    with open(value("--assignment"), encoding="utf-8") as source:
        assignment = source.read()
    with open(os.path.join(out, "assignment.md"), "w", encoding="utf-8") as handle:
        handle.write(assignment)
    findings = {"findings": [{"type": "removable", "quote": "x", "reason": "y"}], "over_budget_facts": ["f1"]}
    clean = {"findings": []}
    if mode == "findings":
        open(value("--result"), "w").write("notes\\n```json\\n" + json.dumps(findings) + "\\n```\\n")
    elif mode == "none":
        open(value("--result"), "w").write("```json\\n" + json.dumps(clean) + "\\n```\\n")
    elif mode == "garbage":
        open(value("--result"), "w").write("```json\\n{not json\\n```\\n")
    elif mode == "badtype":
        open(value("--result"), "w").write('```json\\n{"findings": [{"type": "other", "quote": "a", "reason": "b"}]}\\n```\\n')
    elif mode == "missing_rewrite":
        open(value("--result"), "w").write(json.dumps({"findings": [{"type": "wording", "quote": "발생되어지는", "reason": "이중 피동"}]}))
    print(json.dumps({"verified": mode != "exit3", "exit": 3 if mode == "exit3" else 0}))
    sys.exit(3 if mode == "exit3" else 0)
    """
)

CLEAN_DRAFT = "## Summary\n\nThe parser now rejects empty input.\n\n- Added a guard for empty input.\n- Updated the error text.\n"


def run_script(*args, stdin=None, env=None):
    merged = {**os.environ, **(env or {})}
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args], input=stdin, capture_output=True, text=True, env=merged, timeout=60,
    )


def rules_of(result, key="findings"):
    return [(item["rule"], item["line"]) for item in json.loads(result.stdout)[key]]


class CheckTest(unittest.TestCase):
    def check(self, text, *flags):
        return run_script("check", *flags, "-", stdin=text)

    def test_이미_확인한_저장_후보의_한계가_보고에_모두_있어야_한다(self):
        # Given
        retained = ("The forward migration gives existing runs and future inserts a 30-minute default.\n"
                    "Storing minutes on each run supports independent values and direct numeric SQL filtering.\n")
        complete = retained + (
            "- `run_record` — Its existing fields hold input metadata and cannot store a typed retry window.\n"
            "- `decision` — Its audit records sit outside the run rows the scheduler reads.\n"
        )
        flags = ("--kind", "final-report", "--reuse-candidate", "run_record", "--reuse-candidate", "decision")

        # When
        results = [self.check(text, *flags) for text in (retained, complete)]

        # Then
        self.assertEqual([1, 0], [result.returncode for result in results])
        self.assertEqual(["decision", "run_record"],
                         [row["text"] for row in json.loads(results[0].stdout)["findings"]])
        self.assertEqual([], json.loads(results[1].stdout)["findings"])

    def test_규칙에_걸리지_않는_초안은_발견_없이_종료_코드_0을_낸다(self):
        # given
        text = CLEAN_DRAFT
        # when
        result = self.check(text)
        # then
        self.assertEqual(0, result.returncode)
        self.assertEqual({"findings": [], "advisories": []}, json.loads(result.stdout))

    def test_목록_항목_하나에_식별자_코드_세_개_이상이면_발견이_아니라_identifier_list_권고로_보고한다(self):
        """올릴 곳의 규칙이 그 이름을 요구하는 줄에서 점검이 멈추면 검토자가 판단할 수 없으므로, 종료 코드 0인 권고로 검토자에게 넘긴다."""
        # given
        text = "intro\n- Added `demo_a`, `demo_b`, and `demo_c` columns\n- Added `one` and `two`\n"
        # when
        result = self.check(text, "--kind", "pr-description")
        # then
        self.assertEqual(0, result.returncode)
        self.assertEqual([], rules_of(result))
        self.assertEqual([("identifier-list", 2)], rules_of(result, "advisories"))

    def test_최종_보고가_통과하면_정규화한_해시를_내고_다른_종류와_실패한_점검에는_내지_않는다(self):
        # given
        text = CLEAN_DRAFT
        padded = "\n\n" + CLEAN_DRAFT.replace("\n\n", "  \n\n\n\n") + "\n\n"
        # when
        passed = self.check(text, "--kind", "final-report")
        padded_result = self.check(padded, "--kind", "final-report")
        other = self.check(text, "--kind", "pr-description")
        failed = self.check("- Ran `a`\n- Ran `a`\n", "--kind", "final-report")
        listed = self.check("- Added `demo_a`, `demo_b`, and `demo_c` columns\n", "--kind", "final-report")
        # then
        digest = json.loads(passed.stdout)["final_report_sha256"]
        self.assertRegex(digest, r"^[0-9a-f]{64}$")
        self.assertEqual(digest, json.loads(padded_result.stdout)["final_report_sha256"])
        self.assertNotIn("final_report_sha256", json.loads(other.stdout))
        self.assertEqual(1, failed.returncode)
        self.assertNotIn("final_report_sha256", json.loads(failed.stdout))
        self.assertEqual(0, listed.returncode)
        self.assertRegex(json.loads(listed.stdout)["final_report_sha256"], r"^[0-9a-f]{64}$")
        self.assertEqual([("identifier-list", 1)], rules_of(listed, "advisories"))

    def test_공백이_있는_코드_조각은_식별자로_세지_않는다(self):
        # given
        text = "- Ran `git status`, `git diff`, and `git log --oneline`\n"
        # when
        result = self.check(text)
        # then
        self.assertEqual(0, result.returncode)

    def test_표와_문장은_identifier_list로_보고하지_않는다(self):
        # given
        text = "| a | `x_1`, `x_2`, `x_3` |\n|---|---|\n\nProse with `a`, `b`, and `c` here.\n"
        # when
        result = self.check(text)
        # then
        self.assertEqual(0, result.returncode)
        self.assertEqual({"findings": [], "advisories": []}, json.loads(result.stdout))

    def test_issue_body_종류에는_identifier_list의_발견도_권고도_없다(self):
        # given
        text = "- Touch `a_1`, `b_2`, and `c_3`\n"
        # when
        issue = self.check(text, "--kind", "issue-body")
        pull_request = self.check(text, "--kind", "pr-description")
        # then
        self.assertEqual({"findings": [], "advisories": []}, json.loads(issue.stdout))
        self.assertEqual(0, issue.returncode)
        self.assertEqual([("identifier-list", 1)], rules_of(pull_request, "advisories"))

    def test_펜스_코드_블록_안의_내용은_모든_규칙에서_제외한다(self):
        # given
        text = (
            "```\n- `a_1`, `b_2`, `c_3`\n- Tests: one\n- Tests: two\nNothing changes.\nABC-123\n"
            "[a](https://example.com/x) [b](https://example.com/x#y)\n"
            "[ABC-123](https://example.com/browse/ABC-123)\n```\n"
            "~~~~\nABC-123 stays unchanged\n<https://example.com/pull/45|PR 45>\n~~~~\n"
        )
        # when
        result = self.check(text, "--no-ticket-keys")
        # then
        self.assertEqual(0, result.returncode)

    def test_펜스가_닫히기_전의_더_짧은_펜스는_블록을_끝내지_않는다(self):
        # given
        text = "````\n```\nABC-123\n````\nABC-124\n"
        # when
        result = self.check(text, "--no-ticket-keys")
        # then
        self.assertEqual([("ticket-key", 5)], rules_of(result))

    def test_티켓_키는_no_ticket_keys_옵션이_있을_때만_보고한다(self):
        # given
        text = "Fixes ABC-123 today\n"
        # when
        without = self.check(text)
        with_flag = self.check(text, "--no-ticket-keys")
        # then
        self.assertEqual(0, without.returncode)
        self.assertEqual([("ticket-key", 1)], rules_of(with_flag))

    def test_UTF_8이나_SHA_256_같은_표준_이름은_티켓_키로_보지_않는다(self):
        # given
        text = "Encode as UTF-8, hash with SHA-256, dates in ISO-8601, see RFC-9110.\n"
        # when
        result = self.check(text, "--no-ticket-keys")
        # then
        self.assertEqual(0, result.returncode)

    def test_URL_안과_코드_조각_안의_티켓_키는_보고하지_않는다(self):
        # given
        text = "See https://example.com/browse/ABC-123 and `ABC-124` and [t](docs/ABC-125.md).\n"
        # when
        result = self.check(text, "--no-ticket-keys")
        # then
        self.assertEqual(0, result.returncode)

    def test_키나_번호만_표시하는_링크는_모든_글_종류에서_발견으로_보고한다(self):
        """마크다운과 채팅 링크에 제목 없이 키나 번호만 표시하면 점검이 실패한다."""
        for kind in (None, "pr-description", "review-reply", "issue-body", "ticket-comment", "commit-message",
                     "chat-message", "shared-document", "final-report", "other"):
            with self.subTest(kind=kind):
                # given
                text = (
                    "[ABC-123](https://example.com/browse/ABC-123)\n"
                    "[#45](https://example.com/pull/45)\n"
                    "<https://example.com/pull/46|PR 46>\n"
                    "[47](https://example.com/issues/47)\n"
                    "[`ABC-124`](<https://example.com/browse/ABC-124> \"Demo\")\n"
                )
                flags = () if kind is None else ("--kind", kind)
                # when
                result = self.check(text, *flags)
                # then
                self.assertEqual(1, result.returncode)
                self.assertEqual([("identifier-only-link", line) for line in (1, 2, 3, 4, 5)], rules_of(result))

    def test_제목이_있는_링크와_링크가_아닌_참조는_통과한다(self):
        """제목에 키가 붙은 링크, 도구에 필요한 참조, 링크처럼 생긴 코드와 이미지에는 발견이 없다."""
        # given
        text = (
            "[Export orders as CSV](https://example.com/browse/ABC-123)\n"
            "[ABC-124 — Export wholesale orders](https://example.com/browse/ABC-124)\n"
            "<https://example.com/pull/45|Fix order exports (#45)>\n"
            "[RFC-9110](https://example.com/http)\n"
            "Closes #46\n"
            "`[ABC-125](https://example.com/browse/ABC-125)`\n"
            "![ABC-126](https://example.com/image.png)\n"
        )
        # when
        result = self.check(text)
        # then
        self.assertEqual(0, result.returncode)
        self.assertEqual({"findings": [], "advisories": []}, json.loads(result.stdout))

    def test_같은_점검을_이름_붙인_뒤의_목록_항목은_repeated_check로_보고한다(self):
        # given
        text = "- `pytest tests/a`: passed\n- Lint: ok\n- `pytest   tests/a` passed again\n- lint: ok again\n"
        # when
        result = self.check(text)
        # then
        self.assertEqual([("repeated-check", 3), ("repeated-check", 4)], rules_of(result))

    def test_서로_다른_점검과_다른_목록의_같은_이름은_repeated_check가_아니다(self):
        # given
        text = "- `pytest a`: ok\n- `pytest b`: ok\n\n## Next\n\n- `pytest a`: ok\n"
        # when
        result = self.check(text)
        # then
        self.assertEqual(0, result.returncode)

    def test_바뀌지_않는다는_주장만_하는_문장은_발견이_아니라_unchanged_only_권고로_보고한다(self):
        """독자가 틀리게 행동할 수 있어 필요한 바뀌지 않는다는 문장이 점검 단계에서 글 게시를 막지 않도록, 권고로만 보고하고 종료 코드 0을 낸다."""
        # given
        sentences = [
            "The API is unchanged.", "Defaults remain still unchanged.", "The cache does not change.",
            "Callers did not change.", "There are no changes to the schema.", "Nothing changes for users.",
            "스키마는 변경 없다.", "동작이 바뀌지 않는다.", "나머지는 그대로다.", "나머지는 그대로입니다.",
        ]
        for sentence in sentences:
            with self.subTest(sentence=sentence):
                # when
                result = self.check(f"{sentence}\n")
                # then
                self.assertEqual(0, result.returncode)
                self.assertEqual([], json.loads(result.stdout)["findings"])
                self.assertEqual([("unchanged-only", 1)], rules_of(result, "advisories"))

    def test_바뀌지_말라는_명령문은_발견도_권고도_아니다(self):
        """변경하지 말라는 지시를 바뀌지 않는다는 주장으로 오인해 표시하지 않도록, does와 did만 주장으로 본다."""
        # given
        text = "Do not change the schema before the backup finishes.\n"
        # when
        result = self.check(text)
        # then
        self.assertEqual(0, result.returncode)
        self.assertEqual({"findings": [], "advisories": []}, json.loads(result.stdout))

    def test_같은_페이지를_가리키는_링크_둘은_뒤의_것을_same_page_links로_보고한다(self):
        # given
        text = (
            "See [guide](https://example.com/guide) first.\n\n"
            "Then https://example.com/guide#setup too.\n"
            "Unrelated [other](https://example.com/other#a) and [again](https://example.com/other).\n"
        )
        # when
        result = self.check(text)
        # then
        self.assertEqual([("same-page-links", 3), ("same-page-links", 4)], rules_of(result))

    def test_조각이_없는_같은_링크_둘과_다른_페이지는_same_page_links가_아니다(self):
        # given
        text = "[a](https://example.com/a) [b](https://example.com/a) [c](https://example.com/b#x) [d](#top) [e](#end)\n"
        # when
        result = self.check(text)
        # then
        self.assertEqual(0, result.returncode)

    def test_발견한_줄의_본문은_160자로_자른다(self):
        # given
        text = "Nothing changes " + "x" * 300 + "\n"
        # when
        result = self.check(text)
        # then
        self.assertEqual(160, len(json.loads(result.stdout)["advisories"][0]["text"]))

    def test_문단_문장의_자료_수집_시각이_분_단위_날짜와_함께_있으면_detail_values_발견으로_보고한다(self):
        """날짜와 시각을 함께 적은 문장이 점검을 통과하면 표나 그림이 보여 주는 값을 문장이 되풀이하므로, 그 문장을 그대로 인용한 발견 하나로 종료 코드 1을 낸다."""
        # given
        sentence = "The data was collected until 2026-01-15 09:30 UTC."
        text = f"## Scope\n\n{sentence}\n"
        # when
        result = self.check(text, "--kind", "shared-document")
        # then
        self.assertEqual(1, result.returncode)
        self.assertEqual([{"rule": "detail-values", "line": 3, "text": sentence}], json.loads(result.stdout)["findings"])

    def test_같은_수집_시각이_표_칸에만_있고_그_문장이_없으면_통과한다(self):
        """값을 표에 두는 것이 권장 형태이므로, 표 칸의 날짜와 시각과 표 앞의 한 문장은 발견도 권고도 만들지 않는다."""
        # given
        text = "The table shows the source of each item.\n\n| Item | Collected until |\n|---|---|\n| A | 2026-01-15 09:30 UTC |\n"
        # when
        result = self.check(text, "--kind", "shared-document")
        # then
        self.assertEqual(0, result.returncode)
        self.assertEqual({"findings": [], "advisories": []}, json.loads(result.stdout))

    def test_한_문장에_수치가_셋_이상이면_발견이고_같은_값의_목록_항목은_발견이_아니다(self):
        """중앙값과 백분위와 최대값을 한 문장에 나열하는 것을 잡고, 같은 세 값을 목록 항목으로 쓴 글은 잡지 않는다."""
        # given
        sentence = "The median was 3 days, the 90th percentile 12 days, and the maximum 40 days."
        listed = "The result by percentile:\n\n- Median: 3 days\n- 90th percentile: 12 days\n- Maximum: 40 days\n"
        # when
        in_prose = self.check(sentence + "\n", "--kind", "shared-document")
        as_list = self.check(listed, "--kind", "shared-document")
        # then
        self.assertEqual([("detail-values", 1)], rules_of(in_prose))
        self.assertEqual(0, as_list.returncode)
        self.assertEqual([], rules_of(as_list))

    def test_수치가_둘이고_초_단위_시각이_없는_문장은_발견이_아니다(self):
        """한도 두 개를 말하는 문장은 규칙 상수이므로 수치가 둘 이하면 발견이 아니다."""
        # given
        text = "A request waits 72 hours and expires after 60 days.\n"
        # when
        result = self.check(text, "--kind", "shared-document")
        # then
        self.assertEqual(0, result.returncode)
        self.assertEqual({"findings": [], "advisories": []}, json.loads(result.stdout))

    def test_초_단위_시각_문장은_이유를_주면_통과하고_없으면_발견이고_빈_이유와_없는_문장은_사용법_오류다(self):
        """대상 문장이 주제인 사고 보고서는 작성자가 문장과 이유를 적어 점검을 통과시킬 수 있지만, 이유가 비었거나 초안에 없는 문장이면 종료 코드 2로 멈춘다."""
        # given
        sentence = "The outage started at 2026-01-15 09:30:45 UTC."
        text = f"## Timeline\n\n{sentence}\n"
        flag = "--detail-reason"
        # when
        bare = self.check(text, "--kind", "shared-document")
        reasoned = self.check(text, "--kind", "shared-document", flag, f"{sentence}=The start time is the subject of the report.")
        empty = self.check(text, "--kind", "shared-document", flag, f"{sentence}=  ")
        absent = self.check(text, "--kind", "shared-document", flag, "No such sentence.=Because.")
        # then
        self.assertEqual([1, 0, 2, 2], [result.returncode for result in (bare, reasoned, empty, absent)])
        self.assertEqual([], json.loads(reasoned.stdout)["findings"])

    def test_이유에_등호가_들어_있어도_문장과_이유를_초안의_문장으로_나눈다(self):
        """이유 안의 등호 때문에 문장이 잘못 잘리면 통과해야 할 문장이 막히므로, 초안의 문장 뒤 첫 등호로 나눈다."""
        # given
        sentence = "The outage started at 2026-01-15 09:30:45 UTC."
        # when
        result = self.check(sentence + "\n", "--kind", "ticket-comment", "--detail-reason", f"{sentence}=Subject: a=b")
        # then
        self.assertEqual(0, result.returncode)

    def test_바깥_파이프가_없는_표도_표로_읽어_표_칸의_날짜와_시각을_발견으로_보고하지_않는다(self):
        """머리 줄과 구분 줄이 있으면 바깥 파이프가 없어도 유효한 표이므로, 그 칸의 날짜와 시각을 문단으로 읽어 막으면 값을 표로 옮긴 글이 계속 막힌다."""
        # given
        text = "The table shows the source of each item.\n\nItem | Collected until\n--- | ---\nA | 2026-01-15 09:30 UTC\n"
        # when
        result = self.check(text, "--kind", "shared-document")
        # then
        self.assertEqual(0, result.returncode, result.stdout)
        self.assertEqual({"findings": [], "advisories": []}, json.loads(result.stdout))

    def test_바깥_파이프가_없는_표는_제목이나_파이프_없는_줄에서_끝나_그_뒤_문단을_계속_검사한다(self):
        """표가 빈 줄 전까지 모든 줄을 삼키면 바로 뒤 제목 아래의 시각 문장이 검사에서 빠지므로, 파이프가 없거나 블록을 여는 줄에서 표를 끝낸다."""
        # given
        text = "Item | Value\n--- | ---\nA | ready\n## Incident\nThe outage started at 2026-01-15 09:30:45 UTC.\n"
        # when
        result = self.check(text, "--kind", "shared-document")
        # then
        self.assertEqual(1, result.returncode, result.stdout)
        self.assertEqual(["detail-values"], [item["rule"] for item in json.loads(result.stdout)["findings"]])

    def test_바깥_파이프가_없는_표의_값을_되풀이하는_문장은_권고이고_구분_줄이_없는_파이프_줄은_표가_아니다(self):
        """표 인식은 반복 값 권고에도 쓰이므로, 바깥 파이프 없는 표의 값은 권고를 만들고 구분 줄이 없는 줄은 그대로 문단이다."""
        # given
        table = "Item | Retries\n--- | ---\nA | 5 times\n\nThe job gave up after 5 times.\n"
        not_table = "Item | Collected until 2026-01-15 09:30 UTC and 1, 2, 3\n"
        # when
        recognized = self.check(table, "--kind", "ticket-comment")
        plain = self.check(not_table, "--kind", "shared-document")
        # then
        self.assertEqual([("detail-values", 5)], rules_of(recognized, "advisories"))
        self.assertEqual([("detail-values", 1)], rules_of(plain))

    def test_목록의_백분율을_되풀이하는_문장은_뒤따르는_단어가_단위가_되지_않아_권고이다(self):
        """붙어 있는 백분율 기호가 단위이므로, 값 뒤에 before 같은 단어가 와도 목록 항목 "Error rate: 5%"를 되풀이하는 문장을 권고로 알린다."""
        # given
        text = "- Error rate: 5%\n\nThe error rate was 5% before rollout.\n"
        # when
        result = self.check(text, "--kind", "ticket-comment")
        # then
        self.assertEqual(0, result.returncode)
        self.assertEqual([("detail-values", 3)], rules_of(result, "advisories"))

    def test_이유로_인용한_문장에_연속_공백이_있어도_공백을_정규화해_비교하고_원래_문장으로_통과시킨다(self):
        """인자는 공백이 접히는데 초안은 그대로이면 정확히 인용한 문장이 "names no sentence"로 실패하므로, 양쪽을 정규화해 비교하고 원문 문장을 키로 쓴다."""
        # given
        sentence = "The outage  started at 2026-01-15 09:30:45 UTC."
        text = f"## Timeline\n\n{sentence}\n"
        # when
        result = self.check(text, "--kind", "shared-document", "--detail-reason", f"{sentence}=The start time is the subject.")
        # then
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual([], json.loads(result.stdout)["findings"])

    def test_채팅과_이슈_본문과_기타_종류에는_detail_values가_없다(self):
        """이 규칙은 공유 문서와 티켓 댓글과 PR 설명에만 적용되므로 같은 문단을 채팅 메시지와 이슈 본문으로 검사하면 발견이 없다."""
        # given
        text = "The data was collected until 2026-01-15 09:30 UTC.\n"
        # when
        results = [self.check(text, "--kind", kind) for kind in ("chat-message", "issue-body", "commit-message", "other")]
        # then
        self.assertEqual([0, 0, 0, 0], [result.returncode for result in results])
        self.assertEqual([[], [], [], []], [rules_of(result) for result in results])

    def test_티켓_댓글과_PR_설명에도_같은_발견을_낸다(self):
        """검토자가 없는 티켓 댓글과 PR 설명에서도 점검이 같은 문장을 멈추지 않으면 규칙이 적용되지 않으므로 두 종류도 종료 코드 1을 낸다."""
        # given
        text = "The job ran from 09:30:45 to 09:41:12.\n"
        # when
        results = [self.check(text, "--kind", kind) for kind in ("ticket-comment", "pr-description")]
        # then
        self.assertEqual([1, 1], [result.returncode for result in results])

    def test_목록이나_표에_같은_값이_있는_문장은_발견이_아니라_권고이다(self):
        """목록 항목 "Retries: 5 times"가 있고 문단이 "5 times"를 되풀이하면 종료 코드 0의 권고로 작성자와 검토자에게 알리고, 단위가 다른 같은 숫자는 권고가 아니다."""
        # given
        text = "- Retries: 5 times\n\nThe job gave up after 5 times.\n\nThe job waits for 5 seconds.\n"
        # when
        result = self.check(text, "--kind", "ticket-comment")
        # then
        self.assertEqual(0, result.returncode)
        self.assertEqual([], rules_of(result))
        self.assertEqual([("detail-values", 3)], rules_of(result, "advisories"))

    def test_제목과_인용과_코드와_링크_주소와_이미지_대체_문장은_검사하지_않는다(self):
        """문단의 문장만 검사하므로, 같은 값이 제목과 인용과 코드 조각과 링크 주소와 이미지 대체 문장에 있어도 발견이 없다."""
        # given
        text = (
            "## Cutoff 2026-01-15 09:30:45 UTC and 1, 2, 3\n\n> Quoted 2026-01-15 09:30:45 UTC and 1, 2, 3.\n\n"
            "Run `a 09:30:45` or see [the page](https://example.com/2026-01-15/09:30:45/1/2/3).\n\n"
            "![chart 09:30:45 of 1, 2, 3](chart-09-30-45.png)\n\n```\n09:30:45 1 2 3\n```\n"
        )
        # when
        result = self.check(text, "--kind", "shared-document")
        # then
        self.assertEqual(0, result.returncode)
        self.assertEqual([], rules_of(result))

    def test_읽을_수_없는_파일과_알_수_없는_종류는_종료_코드_2를_낸다(self):
        # given
        missing = "/nonexistent-dir/draft.md"
        # when
        unreadable = run_script("check", missing)
        unknown_kind = run_script("check", "--kind", "poem", "-", stdin="x")
        # then
        self.assertEqual(2, unreadable.returncode)
        self.assertEqual(2, unknown_kind.returncode)


class ReviewTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.out = self.root / "out"
        self.out.mkdir()
        self.runner = self.root / "fake_runner.py"
        self.runner.write_text(FAKE_RUNNER, encoding="utf-8")
        self.draft = self.root / "draft.md"
        self.draft.write_text(CLEAN_DRAFT, encoding="utf-8")

    def review(self, mode, *extra, kind="pr-description"):
        return run_script(
            "review", "--kind", kind, "--draft", str(self.draft), "--runner", str(self.runner), *extra,
            env={"FAKE_OUT": str(self.out), "FAKE_MODE": mode},
        )

    def argv(self):
        return json.loads((self.out / "argv.json").read_text(encoding="utf-8"))

    def assignment_of(self, kind):
        spec = importlib.util.spec_from_file_location("text_review_assignment", SCRIPT)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module.build_assignment(kind, CLEAN_DRAFT, [], [], [], None, [])

    def assignment(self):
        return (self.out / "assignment.md").read_text(encoding="utf-8")

    def test_검토자는_호출한_폴더가_아니라_git_저장소로_만든_비공개_임시_폴더에서_실행한다(self):
        """Codex는 git 저장소가 아닌 폴더에서 실행을 거부하고 검토자는 사용자 작업 공간을 볼 필요가 없으므로, 실행기는 git 저장소인 임시 폴더에서 돈다."""
        # given
        caller = self.root / "not-a-repo"
        caller.mkdir()
        # when
        result = subprocess.run(
            [sys.executable, str(SCRIPT), "review", "--kind", "pr-description", "--draft", str(self.draft),
             "--runner", str(self.runner)],
            cwd=caller, capture_output=True, text=True, timeout=60,
            env={**os.environ, "FAKE_OUT": str(self.out), "FAKE_MODE": "none"},
        )
        # then
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        place = json.loads((self.out / "cwd.json").read_text(encoding="utf-8"))
        self.assertTrue(place["git"])
        self.assertNotEqual(str(caller.resolve()), str(Path(place["cwd"]).resolve()))

    def test_기본으로_검토자_하나를_실행하고_reviews_2이면_둘을_동시에_실행한다(self):
        """검토자 둘이 평가에서 통과율을 올리지 못하고 비용만 두 배였으므로 기본은 하나이고, --reviews로만 늘린다."""
        for extra, expected in (((), 1), (("--reviews", "2"), 2)):
            with self.subTest(extra=extra):
                # given
                (self.out / "started").unlink(missing_ok=True)
                # when
                result = self.review("none", *extra)
                # then
                self.assertEqual(0, result.returncode, result.stdout)
                self.assertEqual(expected, len((self.out / "started").read_text().split()))

    def test_검토자_하나라도_발견을_내면_그_발견으로_종료_코드_1을_낸다(self):
        """두 검토 중 하나만 깨끗하면 통과가 아니므로, 다른 검토의 발견을 돌려주고 종료 코드 1을 낸다."""
        # given
        mode = "split"
        # when
        result = self.review(mode, "--reviews", "2")
        # then
        self.assertEqual(1, result.returncode, result.stdout)
        payload = json.loads(result.stdout)
        self.assertEqual(["x"], [item["quote"] for item in payload["findings"]])
        self.assertEqual(2, len(payload["runners"]))

    def test_한_검토가_판정을_못_내고_다른_검토가_깨끗하면_통과가_아니라_종료_코드_3을_낸다(self):
        """확인 검토 하나가 빠진 채 통과시키면 두 번 깨끗해야 한다는 조건이 무너지므로 판정 없음으로 끝낸다."""
        # given
        mode = "split3"
        # when
        result = self.review(mode, "--reviews", "2")
        # then
        self.assertEqual(3, result.returncode, result.stdout)
        self.assertNotIn("findings", json.loads(result.stdout))

    def test_두_검토가_같은_발견을_내면_한_번만_보고한다(self):
        """같은 문장에 같은 종류의 발견이 두 번 보이면 작성자가 같은 수정을 두 번 하므로 하나로 합친다."""
        # given
        mode = "findings"
        # when
        result = self.review(mode, "--reviews", "2")
        # then
        self.assertEqual(1, result.returncode)
        self.assertEqual(1, len(json.loads(result.stdout)["findings"]))

    def test_과제는_올릴_곳의_규칙이_요구하는_내용을_지울_거리로_보고하지_말라고_한다(self):
        """팀 규칙이 요구하는 검사 결과까지 지우라는 보고가 나오면 작성자가 끝없이 고치게 되므로, 과제에 규칙 우선 문장이 들어간다."""
        # given
        self.draft.write_text(CLEAN_DRAFT, encoding="utf-8")
        # when
        result = self.review("none")
        # then
        self.assertEqual(0, result.returncode, result.stdout)
        self.assertIn("never report as removable what they require", self.assignment())

    def test_과제에는_글_종류마다_독자가_함께_보는_것이_적혀_diff_되풀이_판단이_종류에_맞는다(self):
        """PR 설명의 독자는 diff를 보고 이슈 본문의 독자는 보지 않으므로, 과제에 종류별 독자 문장이 들어간다."""
        for kind, phrase in (("pr-description", "sees the diff"), ("issue-body", "not the conversation or a diff"),
                             ("shared-document", "only this document and its links")):
            with self.subTest(kind):
                # given
                # when
                assignment = self.assignment_of(kind)
                # then
                self.assertIn("Reader: ", assignment)
                self.assertIn(phrase, assignment.split("Reader: ")[1].split("\n")[0])

    def test_검토자를_쓰는_모든_종류의_과제에_도구_표시_항목이_들어간다(self):
        """검토자를 쓰는 종류에서 이 항목이 빠지면 모델 이름이 글에 남으므로, 세 종류의 과제에 항목이 있다."""
        for kind in ("pr-description", "issue-body", "shared-document"):
            with self.subTest(kind):
                # given
                # when
                assignment = self.assignment_of(kind)
                # then
                self.assertIn(TOOL_MARK_HEADING, assignment)

    def test_도구_표시_항목은_제목과_첫_문장의_표시도_지우라고_하고_서명_한_줄만_남긴다(self):
        """검토자가 제목이나 커밋 제목의 모델 이름을 못 지우는 글로 보면 규칙이 무력해지므로, 항목이 그 예외를 뒤집고 목적어가 되는 도구와 서명 줄만 남긴다."""
        # given
        self.draft.write_text(CLEAN_DRAFT, encoding="utf-8")
        # when
        result = self.review("none")
        # then
        self.assertEqual(0, result.returncode, result.stdout)
        item = self.assignment().split(TOOL_MARK_HEADING)[1].split("\n## ")[0]
        for phrase in ("a model name, version, or reasoning effort", "a title, a heading, a commit subject", "subject of the work",
                       "last-line agent signature", "only the signature line", "request"):
            self.assertIn(phrase, item)

    def test_발견이_있으면_검토자_실행기를_시작하지_않고_종료_코드_1을_낸다(self):
        drafts = {
            "repeated-check": ("- Ran `a`\n- Ran `a`\n", ()),
            "ticket-key": ("Fixes ABC-123.\n", ("--no-ticket-keys",)),
            "same-page-links": ("See https://example.com/a and https://example.com/a#b.\n", ()),
            "identifier-only-link": ("[#45](https://example.com/pull/45)\n", ()),
        }
        for rule, (text, flags) in drafts.items():
            with self.subTest(rule=rule):
                # given
                self.draft.write_text(text, encoding="utf-8")
                # when
                result = self.review("none", *flags)
                # then
                self.assertEqual(1, result.returncode)
                payload = json.loads(result.stdout)
                self.assertEqual("check", payload["stage"])
                self.assertEqual(rule, payload["findings"][0]["rule"])
                self.assertFalse((self.out / "started").exists())

    def test_식별자_목록_줄은_점검에서_멈추지_않고_검토자_과제에_자기_설명과_함께_들어간다(self):
        """올릴 곳의 규칙이 이름을 요구하는 줄은 검토자만 판단할 수 있으므로, 과제에 표시한 줄과 identifier-list 설명만 넣어 검토자를 실행한다."""
        # given
        fixture = REPO_ROOT / "evals" / "e2e" / "fixtures" / "identifier-lists"
        draft = (fixture / "notes" / "reply-draft.txt").read_text(encoding="utf-8")
        rules = fixture / "docs" / "writing-rules.md"
        line = "- Added `test_demo_alpha`, `test_demo_beta`, and `test_demo_gamma`."
        self.draft.write_text(draft, encoding="utf-8")
        # when
        result = self.review("none", "--rules", str(rules))
        # then
        self.assertEqual(0, result.returncode, result.stdout)
        self.assertEqual("review", json.loads(result.stdout)["stage"])
        self.assertTrue((self.out / "started").exists())
        text = self.assignment()
        self.assertIn("## Lines the text check flagged", text)
        self.assertIn(f"```\n{line}\n```", text)
        self.assertIn("names three or more identifiers", text)
        self.assertIn("Never report it when the destination's writing rules require those names", text)
        self.assertIn("every added or changed test", text)
        self.assertNotIn("may say only that something is unchanged", text)

    def test_표시한_줄이_한_규칙의_것이면_그_규칙의_설명만_과제에_들어간다(self):
        # given
        self.draft.write_text("The cache does not change.\n", encoding="utf-8")
        # when
        self.review("none")
        # then
        text = self.assignment()
        self.assertIn("may say only that something is unchanged", text)
        self.assertNotIn("names three or more identifiers", text)

    def test_표시한_줄이_두_규칙의_것이면_두_설명이_모두_들어간다(self):
        # given
        self.draft.write_text("- Added `demo_a`, `demo_b`, and `demo_c`.\n\nThe cache does not change.\n", encoding="utf-8")
        # when
        self.review("none")
        # then
        text = self.assignment()
        self.assertIn("may say only that something is unchanged", text)
        self.assertIn("names three or more identifiers", text)

    def test_바뀌지_않는다는_문장은_점검에서_멈추지_않고_검토자_과제에_표시한_줄로_들어간다(self):
        """권고가 점검 단계에서 검토자에게 닿기 전에 멈추면 검토자와 메모가 판단할 수 없으므로, 과제에 표시한 줄 구역을 넣어 검토자를 실행한다."""
        # given
        self.draft.write_text("The cache does not change.\n", encoding="utf-8")
        # when
        result = self.review("none")
        # then
        self.assertEqual(0, result.returncode, result.stdout)
        self.assertTrue((self.out / "started").exists())
        text = self.assignment()
        self.assertIn("## Lines the text check flagged", text)
        self.assertIn("```\nThe cache does not change.\n```", text)

    def test_표시한_줄이_없으면_과제에_표시한_줄_구역이_없다(self):
        """권고가 없는데 구역이 들어가면 검토자가 없는 줄을 찾으려 하므로, 권고가 있을 때만 구역을 넣는다."""
        # given
        mode = "none"
        # when
        self.review(mode)
        # then
        self.assertNotIn("Lines the text check flagged", self.assignment())

    def test_git이_없어_준비가_실패하면_트레이스백이_아니라_error를_내고_종료_코드_3을_낸다(self):
        """준비 단계의 OSError가 종료 코드 1의 트레이스백이 되면 평가 도구가 발견으로 읽으므로, 판정 없음으로 종료 코드 3을 낸다."""
        # given
        empty = self.root / "empty-bin"
        empty.mkdir()
        # when
        result = run_script(
            "review", "--kind", "pr-description", "--draft", str(self.draft), "--runner", str(self.runner),
            env={"FAKE_OUT": str(self.out), "FAKE_MODE": "none", "PATH": str(empty)},
        )
        # then
        self.assertEqual(3, result.returncode, result.stdout + result.stderr)
        self.assertIn("error", json.loads(result.stdout))
        self.assertNotIn("Traceback", result.stderr)

    def test_실행기_바깥_제한_시간은_실행기의_순차_단계_전체보다_길다(self):
        """실행기가 단계마다 전체 제한 시간을 쓰므로 바깥 제한이 짧으면 실행기가 정리하기 전에 죽으므로, 바깥 제한은 제한 시간의 4배 이상이다."""
        # given
        spec = importlib.util.spec_from_file_location("text_review_under_test", SCRIPT)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        seen = {}

        def capture(command, **kwargs):
            if "timeout" in kwargs:
                seen["timeout"] = kwargs["timeout"]
            return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

        timeout = 90
        args = module.build_parser().parse_args(
            ["review", "--kind", "other", "--draft", "-", "--timeout", str(timeout), "--runner", str(self.runner)])
        # when
        with mock.patch.object(module.subprocess, "run", capture):
            module.run_attempt(args, ["assignment"], "gpt-6.1-sol")
        # then
        self.assertGreaterEqual(seen["timeout"], 4 * timeout)

    def test_검토자가_발견을_돌려주면_종료_코드_1과_발견_목록을_낸다(self):
        # given
        mode = "findings"
        # when
        result = self.review(mode)
        # then
        self.assertEqual(1, result.returncode)
        payload = json.loads(result.stdout)
        self.assertEqual("review", payload["stage"])
        self.assertEqual("pr-description", payload["kind"])
        self.assertEqual("removable", payload["findings"][0]["type"])
        self.assertEqual(["f1"], payload["over_budget_facts"])
        self.assertEqual({"exit": 0, "verified": True}, payload["runner"])

    def test_검토자를_쓰는_종류가_아닌_글은_검토자를_시작하지_않고_점검_결과만_낸다(self):
        """최종 보고와 다른 짧은 글에 검토자를 돌리면 비용만 들고 점검으로 충분하므로, review가 검토자 없이 점검 결과와 해시를 내고 발견이 있으면 종료 코드 1을 낸다."""
        digest = self.load_digest(CLEAN_DRAFT)
        for kind in ("final-report", "ticket-comment"):
            with self.subTest(kind=kind, draft="clean"):
                # given
                self.draft.write_text(CLEAN_DRAFT, encoding="utf-8")
                # when
                result = self.review("findings", kind=kind)
                # then
                payload = json.loads(result.stdout)
                self.assertEqual(0, result.returncode, result.stdout)
                self.assertEqual("not_used_for_kind", payload["reviewer"])
                self.assertEqual([], payload["findings"])
                self.assertFalse((self.out / "started").exists())
                self.assertEqual(kind == "final-report", payload.get("final_report_sha256") == digest)
            with self.subTest(kind=kind, draft="repeated-check"):
                # given
                self.draft.write_text("- Ran `a`\n- Ran `a`\n", encoding="utf-8")
                # when
                result = self.review("none", kind=kind)
                # then
                payload = json.loads(result.stdout)
                self.assertEqual(1, result.returncode)
                self.assertEqual("repeated-check", payload["findings"][0]["rule"])
                self.assertNotIn("final_report_sha256", payload)
                self.assertFalse((self.out / "started").exists())

    def test_pr_설명과_이슈_본문과_공유_문서는_review가_검토자를_시작한다(self):
        """긴 글은 검토자 한 번을 유지하므로, 세 종류는 review가 검토자를 실행하고 해시는 내지 않는다."""
        for kind in ("pr-description", "issue-body", "shared-document"):
            with self.subTest(kind=kind):
                # given
                (self.out / "started").unlink(missing_ok=True)
                # when
                result = self.review("none", kind=kind)
                # then
                payload = json.loads(result.stdout)
                self.assertEqual(0, result.returncode, result.stdout)
                self.assertEqual("review", payload["stage"])
                self.assertNotIn("reviewer", payload)
                self.assertNotIn("final_report_sha256", payload)
                self.assertTrue((self.out / "started").exists())

    def load_digest(self, text):
        spec = importlib.util.spec_from_file_location("text_review_digest", SCRIPT)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module.report_digest(text)

    def test_검토자가_발견을_돌려주지_않으면_종료_코드_0을_낸다(self):
        # given
        mode = "none"
        # when
        result = self.review(mode)
        # then
        self.assertEqual(0, result.returncode)
        self.assertEqual([], json.loads(result.stdout)["findings"])

    def test_실행기가_0이_아닌_코드로_끝나면_통과로_보지_않고_종료_코드_3을_낸다(self):
        # given
        mode = "exit3"
        # when
        result = self.review(mode)
        # then
        self.assertEqual(3, result.returncode)
        payload = json.loads(result.stdout)
        self.assertIn("error", payload)
        self.assertNotIn("findings", payload)
        self.assertEqual(3, payload["runner"]["exit"])

    def test_결과_파일이_없거나_해석할_수_없으면_통과로_보지_않고_종료_코드_3을_낸다(self):
        # given
        modes = ["missing", "garbage", "badtype", "missing_rewrite"]
        for mode in modes:
            with self.subTest(mode=mode):
                # when
                result = self.review(mode)
                # then
                self.assertEqual(3, result.returncode)
                self.assertIn("error", json.loads(result.stdout))

    def test_배정서에는_초안과_모든_규칙_자료_메모가_들어간다(self):
        # given
        rules = [self.root / "rules_a.md", self.root / "rules_b.md"]
        sources = [self.root / "agent-reply.md", self.root / "diff.patch"]
        messages = [self.root / "request.md", self.root / "answer.md"]
        for index, path in enumerate([*rules, *sources, *messages]):
            path.write_text(f"body-{index}\n", encoding="utf-8")
        flags = []
        for path in rules:
            flags += ["--rules", str(path)]
        for path in sources:
            flags += ["--source", str(path)]
        for path in messages:
            flags += ["--user-message", str(path)]
        flags += ["--note", "keep the restart sentence", "--note", "second reason"]
        # when
        result = self.review("none", *flags)
        # then
        self.assertEqual(0, result.returncode)
        text = self.assignment()
        for fragment in ["rules_a.md", "rules_b.md", "agent-reply.md", "diff.patch", "body-0", "body-1", "body-2", "body-3",
                         "keep the restart sentence", "second reason", "The parser now rejects empty input."]:
            self.assertIn(fragment, text)
        user_messages, evidence = text.split("## User messages\n", 1)[1].split("## Sources\n", 1)
        self.assertIn("### request.md\n\n```\nbody-4", user_messages)
        self.assertIn("### answer.md\n\n```\nbody-5", user_messages)
        self.assertNotIn("agent-reply.md", user_messages)
        self.assertIn("### agent-reply.md\n\n```\nbody-2", evidence)
        self.assertIn("Only User messages supply requirements", text)
        self.assertIn("Skip this check for English prose.", text)

    def test_길이_예산_줄은_예산을_줄_때만_초안_글자_수와_함께_들어간다(self):
        # given
        budget = "1500"
        # when
        self.review("none")
        without = self.assignment()
        self.review("none", "--budget", budget)
        with_budget = self.assignment()
        # then
        self.assertNotIn("Length budget:", without)
        self.assertIn(f"Length budget: {budget} characters", with_budget)
        self.assertIn(f"{len(CLEAN_DRAFT)} characters", with_budget)

    def test_파일을_감싸는_펜스는_파일_안의_백틱_연속보다_길다(self):
        # given
        source = self.root / "diff.patch"
        source.write_text("before\n`````\ninner\n`````\nafter\n", encoding="utf-8")
        # when
        self.review("none", "--source", str(source))
        # then
        self.assertIn("``````\nbefore\n`````\ninner\n`````\nafter\n``````", self.assignment())

    def test_종류별_기본_모델과_model_덮어쓰기가_실행기_인자에_전달된다(self):
        for kind in ("pr-description", "issue-body", "shared-document"):
            with self.subTest(kind=kind):
                # when
                result = self.review("none", kind=kind)
                argv = self.argv()
                # then
                self.assertEqual(0, result.returncode)
                self.assertEqual("reviewer", argv[0])
                self.assertEqual(DEFAULT_MODEL, argv[argv.index("--model") + 1])
                self.assertEqual("600", argv[argv.index("--timeout") + 1])
        # when
        self.review("none", "--model", "claude-opus-5-5", "--timeout", "90")
        argv = self.argv()
        # then
        self.assertEqual("claude-opus-5-5", argv[argv.index("--model") + 1])
        self.assertEqual("90", argv[argv.index("--timeout") + 1])

    def test_service_tier는_주었을_때만_모든_검토자_실행기_인자에_전달된다(self):
        # when
        self.review("none", "--reviews", "2", "--service-tier", "fast")
        with_tier = self.argv()
        self.review("none")
        without_tier = self.argv()
        slow = self.review("none", "--service-tier", "slow")
        # then
        self.assertEqual("fast", with_tier[with_tier.index("--service-tier") + 1])
        self.assertNotIn("--service-tier", without_tier)
        self.assertEqual(2, slow.returncode)
        self.assertIn("fast", slow.stderr)

    def test_임시_폴더는_실행_뒤에_지워진다(self):
        # given
        mode = "none"
        # when
        self.review(mode)
        argv = self.argv()
        # then
        self.assertFalse(Path(argv[argv.index("--assignment") + 1]).parent.exists())

    def figure_draft(self, reference):
        self.draft.write_text(f"## Result\n\n![Duration chart]({reference})\n\nThe job took 41 minutes 12 seconds.\n", encoding="utf-8")

    def test_초안이_참조한_로컬_그림은_검토자_실행기_인자와_배정서에_들어간다(self):
        """검토자가 글만 받으면 그림이 보여 주는 값을 되풀이하는 문장을 알아볼 수 없으므로, 읽을 수 있는 그림은 실행기에 --image로 넘기고 배정서가 그 이름을 알려 준다."""
        # given
        image = self.root / "demo-chart.png"
        image.write_bytes(b"\x89PNG\r\n\x1a\n")
        self.figure_draft("demo-chart.png")
        # when
        result = self.review("none", kind="shared-document")
        # then
        self.assertEqual(0, result.returncode, result.stdout)
        argv = self.argv()
        self.assertEqual(str(image.resolve()), argv[argv.index("--image") + 1])
        self.assertIn("demo-chart.png", self.assignment().split("## Attached figures")[1])
        self.assertNotIn("unreviewed_figures", json.loads(result.stdout))

    def test_없는_그림은_검토를_막지_않고_unreviewed_figures에_이름이_남는다(self):
        """그림을 읽을 수 없다고 검토를 멈추면 글 검토까지 잃으므로, 판정은 그대로 내고 읽지 못한 그림 이름만 결과에 남긴다."""
        # given
        self.figure_draft("missing.png")
        # when
        result = self.review("none", kind="shared-document")
        # then
        self.assertEqual(0, result.returncode, result.stdout)
        self.assertEqual(["missing.png"], json.loads(result.stdout)["unreviewed_figures"])
        self.assertNotIn("--image", self.argv())
        self.assertNotIn("## Attached figures", self.assignment())

    def test_참조_방식_이미지도_정의된_대상으로_첨부하고_읽지_못하면_unreviewed_figures에_남긴다(self):
        """`![chart][c]`와 `[c]: chart.png`처럼 정의를 따로 둔 그림이 첨부도 보고도 되지 않으면 검토자가 그림 값을 되풀이한 문장을 알아보지 못하므로, 정의를 풀어 인라인 그림과 같이 다룬다."""
        # given
        image = self.root / "demo-chart.png"
        image.write_bytes(b"\x89PNG\r\n\x1a\n")
        self.draft.write_text(
            "## Result\n\n![Duration chart][c]\n\n![Other][missing-one]\n\n![Shortcut]\n\n"
            "The job took 41 minutes 12 seconds.\n\n[c]: demo-chart.png \"Duration\"\n[Missing-One]: <gone.png>\n[shortcut]: gone-too.png\n",
            encoding="utf-8")
        # when
        result = self.review("none", kind="shared-document")
        # then
        self.assertEqual(0, result.returncode, result.stdout)
        argv = self.argv()
        self.assertEqual(str(image.resolve()), argv[argv.index("--image") + 1])
        self.assertEqual(["gone.png", "gone-too.png"], json.loads(result.stdout)["unreviewed_figures"])

    def test_대체_문구에_대괄호가_있거나_정의의_주소가_다음_줄에_있는_참조_그림도_unreviewed_figures에_남긴다(self):
        """대체 문구 안의 대괄호나 다음 줄로 넘긴 정의 주소를 놓치면 읽지 못한 그림이 보고에서 빠지므로, 두 형태 모두 정의를 풀어 다룬다."""
        # given
        self.draft.write_text(
            "![Duration [chart]][c]\n\n![Other chart][d]\n\n[c]: missing.png\n[d]:\n  missing-too.png\n", encoding="utf-8")
        # when
        result = self.review("none", kind="shared-document")
        # then
        self.assertEqual(["missing.png", "missing-too.png"], json.loads(result.stdout)["unreviewed_figures"])

    def test_원격_주소와_이미지가_아닌_파일은_읽을_수_없는_그림으로_남긴다(self):
        """원격 주소와 지원하지 않는 형식의 파일은 실행기가 첨부할 수 없으므로 첨부하지 않고 이름을 남긴다."""
        # given
        (self.root / "diagram.svg").write_text("<svg/>", encoding="utf-8")
        self.draft.write_text(
            "![a](https://example.com/a.png)\n\n![b](diagram.svg)\n\n![c](a%20b.png)\n", encoding="utf-8")
        # when
        result = self.review("none", kind="shared-document")
        # then
        self.assertEqual(["https://example.com/a.png", "diagram.svg", "a%20b.png"], json.loads(result.stdout)["unreviewed_figures"])

    def test_detail_values_발견이_있으면_검토자를_시작하지_않고_check_단계에서_종료_코드_1을_낸다(self):
        """세밀한 값 문장은 검토자가 보기 전에 멈춰야 하므로 review가 실행기를 시작하지 않고 stage check로 끝낸다."""
        # given
        self.draft.write_text("The data was collected until 2026-01-15 09:30 UTC.\n", encoding="utf-8")
        # when
        result = self.review("none", kind="shared-document")
        # then
        self.assertEqual(1, result.returncode)
        self.assertEqual("check", json.loads(result.stdout)["stage"])
        self.assertFalse((self.out / "started").exists())

    def test_detail_reason은_검토자에게_작성자_메모로_전달된다(self):
        """작성자가 남긴 문장의 이유를 검토자가 보지 못하면 정당한 예외를 다시 지우라고 할 수 있으므로, 이유를 문장과 함께 배정서에 넣는다."""
        # given
        sentence = "The outage started at 2026-01-15 09:30:45 UTC."
        self.draft.write_text(sentence + "\n", encoding="utf-8")
        # when
        result = self.review("none", "--detail-reason", f"{sentence}=The start time is the subject.", kind="shared-document")
        # then
        self.assertEqual(0, result.returncode, result.stdout)
        notes = self.assignment().split("## Author's notes")[1]
        self.assertIn(sentence, notes)
        self.assertIn("The start time is the subject.", notes)

    def test_권고와_세밀한_값_항목은_검토자_배정서에_들어가고_PR_설명에만_diff_기준이_붙는다(self):
        """검토자가 같은 값 되풀이 문장과 부정확한 값을 구체화하라는 질문을 구분하려면 배정서가 제거 기준을 알려야 하고, diff로 확인되는 값 기준은 PR 설명에만 붙는다."""
        # given
        self.draft.write_text("- Retries: 5 times\n\nThe job gave up after 5 times.\n", encoding="utf-8")
        # when
        document = self.review("none", kind="shared-document")
        document_text = self.assignment()
        pull_request = self.review("none", kind="pr-description")
        pull_request_text = self.assignment()
        issue = self.review("none", kind="issue-body")
        issue_text = self.assignment()
        # then
        self.assertEqual([0, 0, 0], [document.returncode, pull_request.returncode, issue.returncode])
        self.assertIn("## Cut item: detail values", document_text)
        self.assertIn("never as an open-question", document_text)
        self.assertIn("The job gave up after 5 times.", document_text.split("## Lines the text check flagged")[1].split("## Draft")[0])
        self.assertNotIn("changed code", document_text.split("## Cut item: detail values")[1].split("Text kind")[0])
        self.assertIn("changed code", pull_request_text.split("## Cut item: detail values")[1].split("Text kind")[0])
        self.assertNotIn("## Cut item: detail values", issue_text)

    def test_사용법_오류는_종료_코드_2를_낸다(self):
        # given
        base = ["review", "--kind", "pr-description"]
        # when
        no_draft = run_script(*base)
        bad_budget = run_script(*base, "--draft", str(self.draft), "--budget", "0")
        unreadable_rules = run_script(*base, "--draft", str(self.draft), "--rules", "/nonexistent-dir/r.md")
        # then
        self.assertEqual(2, no_draft.returncode)
        self.assertEqual(2, bad_budget.returncode)
        self.assertEqual(2, unreadable_rules.returncode)


class ToolMarkRulesTest(unittest.TestCase):
    def read(self, relative):
        return " ".join((REPO_ROOT / relative).read_text(encoding="utf-8").split())

    def test_마무리_규칙은_검토_결과를_한_줄로_가리키고_검토자_정보_나열은_더_이상_없다(self):
        """보고에 검토자 모델과 강도를 적게 하는 문장이 남으면 도구 표시 규칙과 충돌하므로, 마무리에는 한 줄 규칙만 있고 나열 문장은 없다."""
        # given
        text = self.read("instructions/independent-model-validation.md")
        # when
        finalization = text.split("## Finalization")[1]
        # then
        self.assertIn("one line with the link or path of the review result", finalization)
        self.assertIn("each finding left unresolved", finalization)
        self.assertIn("no reviewer model, effort, pass count, finding categories, or safety proof", finalization)
        self.assertNotIn("Report the resolved reviewer model", text)
        self.assertNotIn("the safety fact and its proof level for an implementation review", finalization)
        self.assertIn("sorts it into fix now, worth considering, note only, or rejected", finalization)

    def test_공유_글_규칙은_검토_결과_한_줄과_남은_지적을_필요한_사실로_적고_도구_표시를_뺀다(self):
        """공유 글 규칙에 이 두 규칙이 없으면 검토자와 작성자가 서로 다른 기준을 쓰므로, 삭제 항목에 도구 표시와 필요한 사실이 들어간다."""
        # given
        text = self.read("instructions/shared-text.md")
        # when
        cut_pass = text.split("1. Cut pass:")[1].split("2. Completeness pass:")[0]
        # then
        self.assertIn("A tool mark is a model name, version, or reasoning effort", cut_pass)
        self.assertIn("last-line agent signature", cut_pass)
        self.assertIn("the link or path of its review result", cut_pass)
        self.assertIn("each finding left unresolved", cut_pass)

    def test_공유_글은_초안_전에_필수_보고_항목과_달라진_결과를_나열한다(self):
        """필수 보고 항목과 원본에서 달라진 결과는 초안 전에 나열하고 첫 검토 전까지 빠짐없이 반영한다."""
        # given
        text = self.read("instructions/shared-text.md")

        # when
        completeness = text.split("2. Completeness pass:")[1].split("3. When")[0]

        # then
        self.assertIn("a source requires the text itself to report", completeness)
        self.assertIn("the result departs from what a source proposed or decided", completeness)
        self.assertIn("item and each departure before drafting", completeness)
        self.assertIn("the draft carries each one before its first review run", completeness)

    def test_공유_글은_검토를_다시_실행하기_전에_고친_문장을_확인한다(self):
        """검토 지적을 반영한 문장은 원본과 일치하고 뜻이 하나이며 원본을 반복하지 않아야 한다."""
        # given
        text = self.read("instructions/shared-text.md")

        # when
        retry = " ".join(text.split("Exit 0:")[1].split("- Before posting, ask")[0].split())

        # then
        self.assertIn("each sentence you added or changed", retry)
        self.assertIn("matches the sources, has one meaning, and restates no source", retry)
        self.assertIn("then run `text_review.py check --kind <kind> <file>` on the changed text", retry)
        self.assertIn("Run the reviewer no second time", retry)

    def test_공유_글은_검토자가_돌지_않은_check_단계_지적을_고친_뒤_review를_다시_실행하게_한다(self):
        """검토 전 check 단계의 종료 코드 1은 지적을 고치고 review를 다시 실행하게 하고, 검토자 실행 뒤에만 check로 마친다."""
        # given
        text = self.read("instructions/shared-text.md")

        # when
        exits = " ".join(text.split("Exit 0:")[1].split("- Before posting, ask")[0].split())

        # then
        self.assertIn('Exit 1 with `"stage": "check"` means no reviewer ran: fix each finding and run `review` again', exits)
        self.assertLess(exits.index('"stage": "check"'), exits.index('"stage": "review"'))
        self.assertLess(exits.index('"stage": "review"'), exits.index("then run `text_review.py check"))
        self.assertIn("Before posting, ask the user about every `open-question` finding", text)
        self.assertIn("--user-message <file>", text)

    def test_공유_글은_절차의_단계와_구분을_제목으로_부른다(self):
        """단계 번호는 제목과 함께 쓰고 수량은 보존하며 구분과 항목에 같은 번호를 붙이지 않는다."""
        # given
        text = self.read("instructions/shared-text.md")

        # when
        completeness = text.split("2. Completeness pass:")[1].split("3. When")[0]

        # then
        self.assertIn("name it by its title", completeness)
        self.assertIn("stand beside the title but never alone", completeness)
        self.assertIn("Keep a number that states a quantity or a value", completeness)
        self.assertIn("give each item its title with its number", completeness)
        self.assertIn("name the division by its title so that no number names two things", completeness)


class DetailValueRulesTest(unittest.TestCase):
    def read(self, relative):
        return " ".join((REPO_ROOT / relative).read_text(encoding="utf-8").split())

    def test_공유_글_규칙은_값의_종류와_표_목록_그림_중복_금지와_예외를_적는다(self):
        """규칙이 시각과 날짜와 지속 시간을 값으로 이름 붙이지 않으면 작성자가 숫자만 지우고 나머지는 문장에 남기므로, 값의 종류와 되풀이 금지와 예외와 예시를 적는다."""
        # given
        text = self.read("instructions/shared-text.md")
        # when
        rules = text.split("## Readable shared text")[1]
        # then
        self.assertIn("A value is a number, an exact time, a date range, a data cutoff, a duration, or a count.", rules)
        self.assertIn("When a table, a list, or a figure of the same text already shows a fact or a value", rules)
        self.assertIn("a time or count that is itself the subject of the text, such as the start time in an incident report", rules)
        self.assertIn("even when a table, list, or figure shows the same value", rules)
        self.assertIn("never the figure or table", rules)
        self.assertIn("The job now finishes well inside its one-hour limit", rules)

    def test_공유_글_규칙은_관측_창을_값이_보이는_곳_한_번에_적고_모든_스킬에_적용한다(self):
        """정밀도 규칙이 요구한 관측 창을 문장마다 되풀이하면 문장이 길어지므로, 표나 목록이나 캡션에 한 번만 적고 이 배치가 모든 스킬에 적용된다고 적는다."""
        # given
        rules = self.read("instructions/shared-text.md").split("## Readable shared text")[1]
        skill = self.read("skills/technical-design-writer/SKILL.md")
        # then
        self.assertIn("write it once where the value is shown, in the table, the list, or the caption of the table or figure", rules)
        self.assertIn("This placement applies to every skill that writes shared text.", rules)
        self.assertIn("once where the values are shown (in the table, or in the caption of the table or figure) and in no other sentence", skill)

    def test_공유_글_규칙은_종류별_적용과_점검_사용법을_적는다(self):
        """종류마다 적용 범위가 다르고 점검이 문장을 멈추므로, 규칙에 세 종류와 PR 설명의 diff 기준과 --detail-reason 사용법과 읽지 못한 그림 보고가 있어야 한다."""
        # given
        text = self.read("instructions/shared-text.md")
        # then
        self.assertIn("a `shared-document` (shared documents and ticket descriptions) and a `ticket-comment`", text)
        self.assertIn("In a `pr-description`, write a detailed value only when the changed code does not let the reader confirm it", text)
        self.assertIn('--detail-reason "<exact sentence>=<reason>"', text)
        self.assertIn("`unreviewed_figures`, compare each such image with the text and say so in the final report", text)


if __name__ == "__main__":
    unittest.main()
