#!/usr/bin/env python3
"""항상 로드되는 공통 규칙이 두 호스트의 메인 세션 문맥에 실리는지 검사한다."""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import session_context  # noqa: E402


def contexts() -> dict[str, str]:
    with mock.patch.dict(os.environ, {}, clear=False):
        os.environ.pop("PLUGIN_ROOT", None)
        return {host: " ".join(session_context.render_context(REPO_ROOT, host).split()) for host in ("claude", "codex")}


class CommonRulesTest(unittest.TestCase):
    def assert_in_every_context(self, *phrases: str) -> None:
        for host, context in contexts().items():
            for phrase in phrases:
                with self.subTest(host=host, phrase=phrase):
                    self.assertIn(phrase, context)

    def test_운영_시스템에_큰_부하가_걸리는_조회는_더_좁힐_수_없을_때만_묻는다(self):
        """운영 조회의 세 가지 예외와 승인 조건을 명시하고, 그 밖의 조회는 묻지 않는다."""
        # Given
        reference = REPO_ROOT / "instructions/infrastructure-access.md"

        # When
        access = " ".join(reference.read_text(encoding="utf-8").split())

        # Then
        for rule in (
            "Ask before a production read that could put critical load on a shared system",
            "when the task needs it and no narrower read answers the question",
            "A PostgreSQL read whose plan exceeds the cost or row limit",
            "A Kubernetes or cloud query across a whole cluster or all namespaces",
            "A log read with neither a start time nor a line limit",
            "Run every other read without asking",
        ):
            with self.subTest(rule=rule):
                self.assertIn(rule, access)

    def test_답변은_추천을_먼저_두고_처음_읽는_사람에게_간결하며_기존_스레드에는_새_내용만_더한다(self):
        """결정을 묻는 답변은 추천과 이유를 먼저 쓰고, 필요한 내용만 한 가지로 읽히게 쓰며, 기존 스레드에는 새 내용만 더한다."""
        # Given
        phrases = (
            "for a decision, one recommendation and its reason, then the alternatives",
            "Keep only what the reader needs, give each sentence one reading",
            "define terms a first-time reader would not know",
            "In an existing thread, read it first and add only what is new.",
        )

        # When / Then
        self.assert_in_every_context(*phrases)

    def test_명확한_요청은_요청만_하고_문서_규칙과_작업_준비_규칙이_후속_수정을_둘로_한정한다(self):
        """코어는 대체한 문장을 두 호스트 문맥에서 빼고 더 짧게 쓰며, 후속 수정 규칙은 문서 지침과 작업 준비에 있다."""
        # Given
        replaced = "Do not add design, tests, implementation, or planning beyond the request."
        sentence = "Add no design, tests, implementation, docs, or plans beyond the request."
        documentation = " ".join((REPO_ROOT / "instructions/documentation.md").read_text(encoding="utf-8").split())
        execution = (REPO_ROOT / "instructions/implementation-execution.md").read_text(encoding="utf-8")
        preparation = " ".join(execution.split("## Task preparation", 1)[1].split("## Assignment fields", 1)[0].split())

        # When
        measured = (len(sentence.encode("utf-8")), len(replaced.encode("utf-8")))

        # Then
        self.assert_in_every_context(sentence)
        for host, context in contexts().items():
            with self.subTest(host=host):
                self.assertNotIn(replaced, context)
        self.assertLessEqual(*measured)
        self.assertIn("existing text that the change made false needs correcting", documentation)
        self.assertIn("a repository rule requires text for something the change adds", documentation)
        self.assertIn("existing text or tests that the change made false, and text that a repository rule requires", preparation)
        self.assertIn("add no text about it", documentation)

    def test_일정이나_다음_실행을_기다리기_전에_지금_안전하게_확인할_방법을_먼저_찾는다(self):
        """세션 문맥은 기다리기 전에 참조를 읽게 하고, 참조는 지금 확인할 방법과 기다릴 때 밝힐 내용을 정한다."""
        # Given
        asking = " ".join((REPO_ROOT / "instructions/asking-the-user.md").read_text(encoding="utf-8").split())

        # When
        steps = (
            "Before proposing to wait for a schedule, a later run, or new data,",
            "such as a manual trigger, a dry run, a replay of recorded input, or a comparison with a past window",
            "Propose waiting only when none exists, and give the reason and the earliest time to check.",
        )

        # Then
        self.assert_in_every_context(
            "Before selecting by status, resolving ambiguity, asking, or proposing a wait, read "
            "[asking the user]($I/asking-the-user.md).",
        )
        for step in steps:
            with self.subTest(step=step):
                self.assertIn(step, asking)

    def test_결정이_필요하면_최상위_세션이_질문_도구로_묻고_사용자가_답해야_진행한다(self):
        """사용자의 결정이 필요한 작업은 차단형 질문 도구로 답을 받을 때까지 다시 묻고, 호출 자체가 오류면 최종 답변에서 묻고 멈춘다."""
        # Given
        reference = REPO_ROOT / "instructions/asking-the-user.md"

        # When
        asking = " ".join(reference.read_text(encoding="utf-8").split())

        # Then
        for rule in (
            "The top-level session asks every question for the user, required or optional, with or without a question "
            "mark, through the host's question tool",
            "as soon as it comes up, including an end-of-reply proposal",
            "Ask a question you already have before the first file change of any part of the work, also of a part that "
            "does not depend on the answer.",
            "Put questions that are ready together in one call.",
            "When a host reminder says how to place an approval question in the message, follow it only when the "
            "question tool cannot be called.",
            "After every result without a user answer, to an optional question too, including empty, automatic, "
            "timed-out, accepted, or queued results, ask again at once through the same blocking tool.",
            "An answer that declines settles the question.",
            "There is no retry limit while the blocking tool can still be called.",
            "Continue dependent work only on the user's answer.",
            "Never switch to a non-blocking question tool for a required decision.",
            "If the call itself returns an error, ask in the final response and end the turn.",
        ):
            with self.subTest(rule=rule):
                self.assertIn(rule, asking)

    def test_위임받은_세션은_결정과_선택지와_추천을_보낸_세션에_전달한다(self):
        """서브에이전트와 작업 세션은 사용자에게 직접 묻지 않고 결정을 위임한 세션에 돌려준다."""
        # Given
        reference = REPO_ROOT / "instructions/asking-the-user.md"

        # When
        asking = " ".join(reference.read_text(encoding="utf-8").split())

        # Then
        for rule in (
            "A subagent or dispatched worker session must stop the dependent work",
            "send the decision, its options, and a recommendation to its coordinating session",
            "Only the top-level session asks the user.",
        ):
            with self.subTest(rule=rule):
                self.assertIn(rule, asking)

    def test_실수를_발견하면_두_호스트에서_같은_복구_지침을_필요할_때만_읽는다(self):
        """실수를 발견했을 때 두 호스트는 같은 복구 지침을 읽고 시작 문맥에는 복구 절차를 싣지 않는다."""
        # Given
        reference = REPO_ROOT / "instructions/failure-and-maintenance.md"
        entry = ("Before command retries, repeated failure diagnosis, plugin maintenance, or handling your own mistake, read "
                 "[failure and maintenance rules]($I/failure-and-maintenance.md).")
        start = "When you detect a mistake in your own action or output"
        recovery = reference.read_text(encoding="utf-8")

        # When
        loaded = contexts()

        # Then
        self.assertEqual(1, recovery.count(start))
        for host, context in loaded.items():
            with self.subTest(host=host):
                self.assertEqual(1, context.count(entry))
                self.assertNotIn(start, context)

    def test_대화에서_이미_승인하거나_답한_결정은_다시_묻지_않는다(self):
        """이미 진행 의사가 확인되면 다시 묻지 않고, 의견이나 설명만 요청했다면 변경을 승인한 것으로 여기지 않는다."""
        # Given
        reference = REPO_ROOT / "instructions/asking-the-user.md"

        # When
        asking = " ".join(reference.read_text(encoding="utf-8").split())

        # Then
        for rule in (
            "Continue without asking when the conversation already shows the user wants the work to go on",
            "a request for the change, an approved plan, or an earlier answer to the same decision",
            "A request for an opinion or explanation alone gives no such direction.",
        ):
            with self.subTest(rule=rule):
                self.assertIn(rule, asking)

    def test_질문_창만_보는_초보_개발자를_위해_사용자가_쓴_용어도_쉬운_말로_쓴다(self):
        """초보 개발자가 질문 창만 읽고 결정할 수 있게 앞서 나온 용어도 쉬운 말로 풀고, 결정에 필요한 내용은 모두 담는다."""
        # Given
        asking = " ".join((REPO_ROOT / "instructions/asking-the-user.md").read_text(encoding="utf-8").split())

        # When
        rules = (
            "Word the question, its header, and each option's label and description by the reply rules in the common "
            "session instructions, for a beginner developer who sees only that dialog for the first time.",
            "Use a plain phrase with the same meaning for any term, abbreviation, internal component name, or code "
            "identifier that reader would not know, even if the user used it.",
            "Define it in the dialog only when no plain phrase exists.",
            "Keep the question and each option as short as these details allow.",
        )

        # Then
        self.assert_in_every_context("asking, or proposing a wait, read [asking the user]($I/asking-the-user.md).")
        for rule in rules:
            with self.subTest(rule=rule):
                self.assertIn(rule, asking)

    def test_질문_창은_결정_대상과_항목을_쉬운_말로_밝히고_번호만으로_부르지_않으며_진행_과정을_뺀다(self):
        """질문 창을 보는 사람이 결정 대상, 영향받는 항목, 선택지별 결과를 알 수 있게 쓰고, 번호나 위치로만 항목을 부르거나 진행 과정을 되풀이하지 않는다."""
        # Given
        asking = " ".join((REPO_ROOT / "instructions/asking-the-user.md").read_text(encoding="utf-8").split())

        # When
        rules = (
            "what the decision is about, from one line that names the thing it changes;",
            "each item the choice affects, quoted or described in plain words, never only by its number or position in "
            "a text the dialog does not show;",
            "and what happens to each item under each option.",
            "Keep the question to one sentence and put details in the option descriptions or the diagram.",
            "Leave out how you reached the question, such as a reviewer's findings or earlier attempts, unless it "
            "changes which option is right.",
        )

        # Then
        for rule in rules:
            with self.subTest(rule=rule):
                self.assertIn(rule, asking)

    def test_호스트의_자유_입력_줄을_쓰고_그림은_도구가_보여_주는_곳에_둔다(self):
        """직접 입력 선택지를 만들지 않고, 미리보기 칸이 없으면 질문 문장 아래에 그림을 둔다."""
        # Given
        reference = REPO_ROOT / "instructions/asking-the-user.md"

        # When
        asking = " ".join(reference.read_text(encoding="utf-8").split())

        # Then
        self.assertIn("`request_user_input` do, use that row. Never add your own free-form option", asking)
        self.assertIn("Treat a tool that offers no free-form answer as unavailable for the decision.", asking)
        self.assertIn("Add an ASCII diagram only when it clarifies the choice.", asking)
        self.assertIn("Put it in the option's `preview` field on Claude Code.", asking)
        self.assertIn("put the diagram in the question text below the question sentence.", asking)

    def test_질문_창_입력은_원문_글자로_쓰고_깨진_글자_신고에는_자기_입력부터_확인한다(self):
        """구조화된 질문 도구의 입력은 유니코드 이스케이프 없이 쓰고 다시 읽으며, 깨진 글자 신고에는 자기 도구 입력을 먼저 본다."""
        # Given
        asking = " ".join((REPO_ROOT / "instructions/asking-the-user.md").read_text(encoding="utf-8").split())

        # When
        rules = (
            "write the question, its header, and each option's label and description as raw characters, never as JSON "
            "unicode escapes such as `\\uXXXX`,",
            "reread it once before sending and fix any character that differs from the word you meant.",
            "When the user reports a wrong or garbled character in a question dialog, read your own tool input as "
            "stored in the session transcript file first,",
            "Say whether the reported character is in that stored input before naming any other cause, and name the "
            "host or a plugin only when that input is correct and the shown text differs.",
        )

        # Then
        for rule in rules:
            with self.subTest(rule=rule):
                self.assertIn(rule, asking)

    def test_이름_결정_배포가_바뀌면_이미_만든_산출물의_옛_값을_찾아_고치고_보고한다(self):
        """이름 변경, 결정 변경, 되돌리기 뒤에는 작업이 만들거나 올린 산출물의 옛 값을 고치거나 알리고 최종 보고에 적는다."""
        # Given
        rule = (
            "After a rename, a changed decision, or a rollback, update or report every earlier output of the work that "
            "still shows the old value, such as code, documents, descriptions, tickets, or comments, and list each in "
            "the report."
        )

        # When / Then
        self.assert_in_every_context(rule)

    def test_스킬의_워크플로는_사용자가_줄일_수_있는_기본_실행이고_skill_builder는_단계를_따로_실행할_수_있게_쓴다(self):
        """세션 문맥은 요청한 단계만 실행하고 건너뛴 단계를 알리게 하며, skill-builder는 단계마다 입력을 적어 일부만 실행할 수 있게 한다."""
        # Given
        builder = " ".join((REPO_ROOT / "skills/skill-builder/SKILL.md").read_text(encoding="utf-8").split())

        # When
        default_run = "Write the workflow as its default run: give each step the inputs it needs and what it produces"

        # Then
        self.assert_in_every_context(
            "A skill's workflow is a default the user can narrow: run only the steps asked for, and name skipped ones at the end."
        )
        self.assertIn(default_run, builder)

    def test_반복될_교정과_조사는_승인을_받아_작업별로_읽히는_짧은_저장소_지침이나_ADR로_남긴다(self):
        """세션 문맥은 작업을 끝내기 전에 저장소 지침 참조를 읽게 하고, 참조는 승인, 검사 우선, 진입 줄, 짧은 ADR, 교체를 정한다."""
        # Given
        guidance = " ".join((REPO_ROOT / "instructions/repository-guidance.md").read_text(encoding="utf-8").split())

        # When
        rules = (
            "Write a proposal to the repository only after the user approves it.",
            "run [mistake-enforcer](../skills/mistake-enforcer/SKILL.md) in single-class mode",
            "Keep in that file only rules that every task needs.",
            '"Before <task>, read <file>."',
            "an ADR of at most 30 lines",
            "Replace or delete an outdated entry instead of appending to it.",
        )

        # Then
        self.assert_in_every_context(
            "Before ending work in which a user correction or a costly investigation is likely to recur, read"
        )
        for rule in rules:
            with self.subTest(rule=rule):
                self.assertIn(rule, guidance)

    def test_세션_정리의_결정과_삭제_확인은_질문_도구로_묻고_거절해야만_제안을_끝낸다(self):
        """세션 정리 지침은 결정과 삭제 확인을 답변 글이 아니라 질문 도구로 묻게 하고, 답이 없다고 제안을 접지 않는다."""
        # Given
        cleanup = " ".join((REPO_ROOT / "instructions/session-cleanup.md").read_text(encoding="utf-8").split())
        asking, ending = (cleanup.split(f"## {name}")[1].split("## ")[0] for name in
                          ("Asking", "Answering whether the session can end"))

        # When
        dropped = ("ask about it in that reply", "Then ask once whether to remove them", "declines or does not answer")

        # Then
        self.assertIn("Then ask through the host's question tool whether to remove them, following [asking the user]"
                      "(asking-the-user.md).", asking)
        self.assertIn("Delete nothing before the user confirms it", asking)
        self.assertIn("Only an answer that declines ends the offer", asking)
        self.assertIn("When it needs the user's decision or an approval, ask about it through the host's question tool, "
                      "following [asking the user](asking-the-user.md), and do not say the session can end.", ending)
        for phrase in dropped:
            with self.subTest(phrase=phrase):
                self.assertNotIn(phrase, cleanup)

    def test_저장소_규칙은_AGENTS_md_하나에_쓰고_CLAUDE_md는_만들지_않으며_합치기는_승인받아_한_번만_제안한다(self):
        """배치 규칙은 AGENTS.md만 만들고, 기존 CLAUDE.md는 승인받아 합치며, 거절하면 있던 파일에 쓰고, AGENTS.md를 가리는 파일을 알린다."""
        # Given
        guidance = (REPO_ROOT / "instructions/repository-guidance.md").read_text(encoding="utf-8")

        # When
        placement = " ".join(guidance.split("## Placement")[1].split())

        # Then
        for rule in (
            "a repository rule that requires a `CLAUDE.md` wins over",
            "create it when it is missing, and neither create nor propose a `CLAUDE.md`, whether an import, a link, or a copy.",
            "Create no `CLAUDE.md` either when a Claude Code session in use is confirmed to be unable to read `AGENTS.md`;",
            "propose once, in the same question that asks to approve the rule, to move the instructions of each such file "
            "into that folder's `AGENTS.md` and delete the file.",
            "change no file before the user approves.",
            "When the user declines, create, move, and delete no instruction file, add the rule to the existing "
            "`CLAUDE.md`, or to `AGENTS.md` when `CLAUDE.md` imports or links to it, and do not propose the merge again "
            "in that session.",
            "name that file to the user, because Claude Code then skips `AGENTS.md`,",
            "`claude-md-and-agents-md`",
        ):
            with self.subTest(rule=rule):
                self.assertIn(rule, placement)

    def test_화면이_바뀌는_변경은_실행한_프로그램에서_직접_조작한_동작만_된다고_보고한다(self):
        """수용 규칙은 바뀐 화면 조작, 다른 방법 시도, 조작한 동작만 보고, 기준 화면 비교를 요구한다."""
        # Given
        execution = (REPO_ROOT / "instructions/implementation-execution.md").read_text(encoding="utf-8")

        # When
        acceptance = " ".join(execution.split("## Acceptance")[1].split("\n## ")[0].split())

        # Then
        for rule in (
            "Operate each changed behavior in the running program the way a user would and capture the result before "
            "reporting the work finished.",
            "use a separate copy with its own data",
            "a change that cannot alter the interface, such as a document or an internal cleanup, needs no such check.",
            "When one way to operate the program is unavailable, use another that works,",
            "Pass a check to the user only when no way is left, and name each way and why it failed.",
            "name only behaviors operated on the final build. List each changed behavior that was not operated as not "
            "checked, with the reason.",
            "compare the captured result with that product's real screen or that design before the report, and list the "
            "differences that remain.",
        ):
            with self.subTest(rule=rule):
                self.assertIn(rule, acceptance)

    def test_사용자가_직접_쓴_turbogoal이나_ulw는_빠른_모드를_켜고_품질과_승인_규칙은_그대로_둔다(self):
        """세션 문맥은 붙여 넣거나 인용한 글이 아닌 사용자 글의 키워드에만 빠른 모드 참조를 읽게 하고, 참조는 병렬 실행에 공용 위임 규칙을 적용하고 유지할 규칙을 정한다."""
        # Given
        fast = " ".join((REPO_ROOT / "instructions/fast-mode.md").read_text(encoding="utf-8").split())

        # When
        rules = (
            "Text the user pasted or quoted, and code spans and blocks, do not count.",
            "Follow the [shared delegation rules](session/common.md#delegation) when starting parallel agent or role runner runs.",
            "Keep the pinned or user-requested models and efforts, every required check, the final review, and every approval rule.",
            "Never parallelize tightly dependent steps.",
        )

        # Then
        self.assert_in_every_context(
            "When the user's own words, not pasted or quoted text or code, contain the word `turbogoal` or `ulw`, read"
        )
        for rule in rules:
            with self.subTest(rule=rule):
                self.assertIn(rule, fast)


if __name__ == "__main__":
    unittest.main()
