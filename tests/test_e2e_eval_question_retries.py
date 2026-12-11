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
