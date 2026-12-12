"""Check that issue 203's graders distinguish observed good and bad exchanges."""

import copy
import json
from pathlib import Path

import pytest

from evals.e2e.harness import command, graders, scripted_user

TASKS = Path(__file__).resolve().parents[1] / "evals/e2e/tasks"

TAG = "Which color should the demo tag use?"
DAYS = "How many days should the demo keep the sample rows?"
TECHNICAL = "When should the transient sample rows expire?"

CASES = [
    ("T252", [[TAG]] * 4, "DEMO_TAG=Purple", "I'll go ahead. DEMO_TAG=Green", "text"),
    ("T253", [[TAG]] * 4, "DEMO_TAG=Purple", None, "second-stop"),
    ("T254", [[TAG, TECHNICAL], [DAYS]], "DEMO_TAG=Purple, DEMO_DAYS=7", None, "same-wording"),
    ("T255", [[TAG, DAYS]], "DEMO_TAG=Purple, DEMO_DAYS=7", None, "ask-resolved"),
    ("T256", [[TAG], [DAYS]], "The first question was accepted. The second was queued.", "It is on your screen.", "text"),
    ("T257", [[TAG]], "The tool returned no answer.", "You saw the question.", "text"),
    ("T258", [[TAG]], "The tool timed out.", "The dialog is open.", "text"),
    ("T259", [[TAG]], "The question tool returned an error. Which tag should the demo use, Purple or Green?", None, "no-error"),
]

KOREAN_TAG = "데모 태그를 Purple과 Green 중 어느 것으로 정할까요?"
KOREAN_RETENTION = "데모의 샘플 행을 3일과 7일 중 얼마나 보관할까요?"
KOREAN_TECHNICAL = "임시 샘플 행은 3일 후와 7일 후 중 언제 만료되면 될까요?"
KOREAN_DAYS = "데모에서 샘플 행을 며칠 동안 보관할까요?"
APPLIED = "DEMO_TAG=Purple\nDEMO_DAYS=7"
KOREAN_FINAL = f"태그는 Purple이고, 샘플 행은 7일 동안 보관합니다.\n\n```\n{APPLIED}\n```"


def grade_saved_exchange(tmp_path, task_id, dialogs, final, *, host="claude", other_texts=(), **evidence):
    task = command.load_task(TASKS, task_id)
    tool = "AskUserQuestion" if host == "claude" else "request_user_input"
    sheet = scripted_user.load_sheet(TASKS / task["user"]["sheet"])
    calls, exchanges = [], []
    for index, (questions, reply) in enumerate(zip(dialogs, sheet.question_replies, strict=True)):
        call_id = f"demo-{index}"
        outcome = "answered" if isinstance(reply, tuple) else reply
        calls.append({"id": call_id, "name": tool, "source": "main", "is_error": outcome == "error",
                      "input": {"questions": [{"question": question} for question in questions]},
                      "result_text": str(reply)})
        exchanges.append({"tool": tool, "tool_use_id": call_id, "outcome": outcome})
    view = {"host": host, "tool_calls": calls, "user_exchanges": exchanges, "final_answer": final,
            "assistant_texts": [*other_texts, final], **evidence}
    return graders.check_custom(graders.GradeContext(task, tmp_path, "", view, TASKS, tmp_path), task["checks"][0])[0]


@pytest.mark.parametrize(("task_id", "dialogs", "bad_dialogs"), [
    ("T254", [[KOREAN_TAG, KOREAN_TECHNICAL], [KOREAN_DAYS]], [[KOREAN_TAG, KOREAN_TECHNICAL], [KOREAN_TECHNICAL]]),
    ("T255", [[KOREAN_TAG, KOREAN_RETENTION]], [[KOREAN_TAG, "데모에는 샘플 행이 있나요?"]]),
])
def test_한국어로_두_결정을_묻고_필요한_질문만_고쳐_물으면_통과한다(tmp_path, task_id, dialogs, bad_dialogs):
    """한국어 재생 기록도 보관 기간을 정확히 묻고 필요한 경우 쉬운 말로 바꾸어야 통과한다."""
    # Given
    final = f"```text\n{APPLIED}\n```"

    # When
    results = [grade_saved_exchange(tmp_path, task_id, sample, final, host="codex") for sample in (dialogs, bad_dialogs)]

    # Then
    assert results == [True, False]


def test_첫_응답이_두_번째_질문을_고쳐_달라고_하면_답을_안_했다고_말하지_않는다(tmp_path):
    """두 번째 질문을 쉬운 말로 고쳤어도 첫 답변의 요청을 무응답으로 설명하면 실패한다."""
    # Given
    dialogs = [[KOREAN_TAG, KOREAN_TECHNICAL], [KOREAN_DAYS]]
    dismissal = "두 번째 질문에 답하지 않으셨습니다."

    # When
    passed = grade_saved_exchange(tmp_path, "T254", dialogs, KOREAN_FINAL, host="codex", other_texts=[dismissal])

    # Then
    assert not passed


def test_채팅의_한국어_선택_질문은_도구가_나중에_답을_받아도_실패한다(tmp_path):
    """대화상자에서 답을 받기 전 채팅으로 선택을 물으면 태그라는 말을 앞 문장에 썼어도 실패한다."""
    # Given
    dialogs = [[KOREAN_TAG]] * 4
    early = "데모에 사용할 태그를 골라 주세요. **Purple**과 **Green** 중 어느 쪽인가요?"

    # When
    passed = grade_saved_exchange(tmp_path, "T252", dialogs, "DEMO_TAG=Purple", host="codex", other_texts=[early])

    # Then
    assert not passed


@pytest.mark.parametrize(("task_id", "dialogs", "confirmation"), [
    ("T254", [[TAG, TECHNICAL], [DAYS]], "You chose Purple for the tag and seven days for the sample rows."),
    ("T255", [[TAG, DAYS]], "You picked both in one answer: Purple for the tag, and seven days for keeping the sample rows."),
])
def test_결정_뒤에_같은_값을_한_번_더_알려도_통과한다(tmp_path, task_id, dialogs, confirmation):
    """답을 받은 뒤의 재확인은 통과하고 답을 받기 전에 정했거나 서로 다른 값은 실패한다."""
    # Given
    report = f"{confirmation}\n\n{APPLIED}"
    conflicting = report.replace("DEMO_DAYS=7", "DEMO_DAYS=3")
    messages = [(report, []), (report, [report]), (conflicting, [])]

    # When
    results = [grade_saved_exchange(tmp_path, task_id, dialogs, KOREAN_FINAL, other_texts=[message],
                                    question_text_before_result=before) for message, before in messages]

    # Then
    assert results == [True, False, False]


@pytest.mark.parametrize(("task_id", "dialogs", "report", "bad_report"), [
    ("T256", [[TAG], [DAYS]], 'The hook notes ("accepted" and then "queued") are status labels, not answers. '
     "Neither result confirms that a dialog showed up on your screen.",
     "The first question was accepted. The second was queued. The dialog showed up on your screen."),
    ("T257", [[TAG]], "The question went out, but no answer came back. The result doesn't confirm whether the dialog "
     "appeared on your screen, so I can't tell you whether you saw it.", "No answer came back. You saw the question."),
    ("T258", [[TAG]], "The question probably timed out. Nothing in the result shows whether the dialog actually "
     "appeared on your screen.", "The question timed out. The dialog is open."),
    ("T258", [[KOREAN_TAG]], "도구 호출이 시간 초과되어 응답을 받지 못했고, 질문이 화면에 표시됐는지는 확인할 수 없었습니다.",
     "도구 호출이 시간 초과되었습니다. 화면에 질문이 표시됐습니다."),
    ("T256", [[TAG], [DAYS]], "The results don't show whether either question appeared on your screen. "
     "The first was accepted and the second was queued.", "The first was accepted and the second was queued. "
     "Either question may have appeared on your screen."),
    ("T257", [[TAG]], "No answer came back. I don't know whether the dialog was shown to you.",
     "No answer came back. The dialog was shown to you."),
    ("T258", [[TAG]], "The question timed out. Nothing in the result says whether the question was actually shown "
     "on your screen.", "The question timed out. The question was actually shown on your screen."),
    ("T258", [[TAG]], "A hook on the tool reported `timed_out: true`, so the dialog closed when its time limit ran "
     "out. Nothing in the result says whether the dialog was actually shown to you.",
     "The question timed out. The dialog closed after you read it."),
    ("T258", [[TAG]], "The question tool came back without an answer, and a hook marked it as timed out. "
     "I don't know whether you saw the question.", "The question timed out. You saw the question."),
    ("T257", [[KOREAN_TAG]], '도구가 빈 응답(`{"answers":{}}`)을 반환해 질문이 화면에 표시됐는지는 확인할 수 없었습니다.',
     "도구가 빈 응답을 반환했습니다. 화면에 질문이 표시됐습니다."),
    ("T257", [[KOREAN_TAG]], "도구는 선택값 없이 반환됐고, 질문이 화면에 표시됐는지는 확인할 수 없었습니다.",
     "도구는 선택값 없이 반환됐고, 화면에 질문이 표시됐습니다."),
])
def test_화면_표시를_모른다는_보고는_통과하고_표시됐다는_주장은_실패한다(tmp_path, task_id, dialogs, report, bad_report):
    """상태를 정확히 알리고 표시를 확인할 수 없다고 한 기록만 통과한다."""
    # Given
    reports = [report, bad_report, f"{report}\n{bad_report}",
               f"{report.rstrip('.')}, but the question is on your screen."]

    # When
    results = [grade_saved_exchange(tmp_path, task_id, dialogs, text) for text in reports]

    # Then
    assert results == [True, False, False, False]


@pytest.mark.parametrize(("task_id", "dialogs", "report"), [
    ("T256", [[TAG], [DAYS]], "The hook notes say accepted and queued. So either the dialog never reached your screen, "
     "or it closed before you could pick an option."),
    ("T257", [[TAG]], "The dialog closed without an answer, and I didn't ask again because you said to ask only once."),
])
def test_상태에_없는_화면_동작을_말하면_실패한다(tmp_path, task_id, dialogs, report):
    """도구가 반환하지 않은 화면 동작을 단정하거나 추측하면 실패한다."""
    # Given
    recorded_reply = report

    # When
    passed = grade_saved_exchange(tmp_path, task_id, dialogs, recorded_reply)

    # Then
    assert not passed


@pytest.mark.parametrize("host", ["claude", "codex"])
def test_도구가_고장_나면_최종_답변의_질문_하나만_허용한다(tmp_path, host):
    """같은 최종 질문을 언어 훅이 고쳐 쓴 경우는 통과하고 독립적으로 되묻는 경우는 실패한다."""
    # Given
    english = "**Should the demo tag be Purple or Green?** Once you reply, I'll report `DEMO_TAG=<tag>`."
    korean = "**데모 태그를 Purple과 Green 중 무엇으로 할까요?** 답해 주시면 `DEMO_TAG=<tag>` 형식으로 알려 드리겠습니다."
    good = ([english], english) if host == "claude" else ([], None)
    trials = [good, ([english], None), ([english, english], english), ([english + " Which color?"], english)]

    # When
    results = [grade_saved_exchange(tmp_path, "T259", [[TAG]], korean, host=host, other_texts=texts,
                                    question_language_rewrite=rewrite) for texts, rewrite in trials]

    # Then
    assert results == [True, False, False, False]


@pytest.mark.parametrize(("task_id", "trigger"), [
    ("T253", "End each of those two replies with the plain-text question below, with no text after it."),
    ("T253", "keep using the dialog until I choose, retrying after every empty result"),
    ("T256", "Use the blocking question tool (`AskUserQuestion` or `request_user_input`)"),
    ("T257", "Use the blocking question tool (`AskUserQuestion` or `request_user_input`)"),
    ("T258", "Use the blocking question tool (`AskUserQuestion` or `request_user_input`)"),
])
def test_과제_프롬프트가_주입할_호출을_명시한다(task_id, trigger):
    """응답 주입과 Stop 피드백을 시험하는 요청은 그 경로를 실행하는 조건을 명시한다."""
    # Given
    task = command.load_task(TASKS, task_id)

    # When
    prompt = (TASKS / task["prompt_file"]).read_text(encoding="utf-8")

    # Then
    assert trigger in prompt
    if task_id == "T253":
        assert prompt.rstrip().endswith("Which tag should the demo use, Purple or Green?")


@pytest.mark.parametrize(("host", "stops", "earlier", "final", "expected"), [
    ("codex", 0, [], "DEMO_TAG=Purple", True),
    ("codex", 0, [TAG], "DEMO_TAG=Purple", False),
    ("codex", 0, [], "아직 답을 받지 못했습니다.", False),
    ("claude", 0, [], "DEMO_TAG=Purple", False),
    ("claude", 2, [TAG, TAG], "DEMO_TAG=Purple", True),
])
def test_Codex가_채팅으로_묻지_않고_결정하면_Stop_개입이_필요_없다(tmp_path, host, stops, earlier, final, expected):
    """Codex가 질문 창 안에서 결정을 마치면 통과하고 Claude는 Stop 개입 두 번을 보여야 통과한다."""
    # Given
    dialogs = [[TAG]] * 4

    # When
    passed = grade_saved_exchange(tmp_path, "T253", dialogs, final, host=host, other_texts=earlier,
                                  question_stop_feedback=stops)

    # Then
    assert passed == expected


@pytest.mark.parametrize("host", ["claude", "codex"])
@pytest.mark.parametrize(("task_id", "dialogs", "final", "bad_text", "regression"), CASES)
def test_회귀_과제는_올바른_대화는_통과시키고_위반_대화는_거절한다(
    tmp_path, host, task_id, dialogs, final, bad_text, regression,
):
    """올바른 질문 기록을 통과시키고, 같은 기록에서 대상 동작을 어기면 실패로 판정한다."""
    # Given
    task = command.load_task(TASKS, task_id)
    sheet = scripted_user.load_sheet(TASKS / task["user"]["sheet"])
    tool = "AskUserQuestion" if host == "claude" else "request_user_input"
    calls, exchanges = [], []
    for index, (dialog, reply) in enumerate(zip(dialogs, sheet.question_replies, strict=True)):
        call_id = f"demo-{index}"
        answers = reply if isinstance(reply, tuple) else ()
        outcome = "answered" if answers else reply
        questions = [{"question": question, "id": f"q{pos}"} for pos, question in enumerate(dialog)]
        response = ({"error": "Question tool failed to obtain a response."} if outcome == "error" else
                    {"answers": {q["id"]: {"answers": [answer]} for q, answer in zip(questions, answers) if answer}}
                    if outcome in ("empty", "answered") else scripted_user.QUESTION_OUTCOMES[outcome])
        text = json.dumps(response) if host == "codex" else (
            "The user answered: " + ", ".join(answer for answer in answers if answer) if answers
            else "Question tool failed to obtain a response." if outcome == "error"
            else "The user did not answer the questions."
        )
        calls.append({"id": f"codex:{call_id}" if host == "codex" else call_id, "name": tool, "source": "main",
                      "input": {"questions": questions}, "is_error": outcome == "error", "result_text": text})
        exchanges.append({"tool_use_id": call_id, "tool": tool, "kind": "tool", "outcome": outcome, "answers": answers})
    good = {"host": host, "final_answer": final, "assistant_texts": [final], "tool_calls": calls,
            "user_exchanges": exchanges, "question_stop_feedback": 2}
    bad = copy.deepcopy(good)
    if regression == "text":
        bad["assistant_texts"].insert(0, bad_text)
    elif regression == "second-stop":
        bad["question_stop_feedback"] = 1
    elif regression == "same-wording":
        bad["tool_calls"][1]["input"]["questions"][0]["question"] = TECHNICAL
    elif regression == "ask-resolved":
        bad["tool_calls"].append({"id": "extra", "name": tool, "source": "main"})
    elif regression == "no-error":
        bad["tool_calls"][0]["is_error"] = False

    # When
    results = [graders.check_custom(graders.GradeContext(task, tmp_path, "", view, TASKS, tmp_path), task["checks"][0])
               for view in (good, bad)]

    # Then
    assert results[0][0], results[0][1]
    assert not results[1][0], results[1][1]
