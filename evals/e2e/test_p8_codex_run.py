"""The evaluation exception permits Opus final QA without allowing Claude implementation."""

from p8_codex_run import allowed


def test_only_the_approved_final_qa_model_and_effort_can_start():
    """승인한 최종 QA 모델과 노력만 시작할 수 있다."""
    # given
    opus_high = ["-p", "--model", "claude-opus-5-5", "--effort", "high"]

    # when
    qa = allowed(opus_high, "qa")
    worker = allowed(opus_high, "worker")
    other_model = allowed(["-p", "--model", "claude-sonnet-5-5", "--effort", "high"], "qa")
    other_effort = allowed(["-p", "--model", "claude-opus-5-5", "--effort", "xhigh"], "qa")

    # then
    assert qa is True
    assert worker is False
    assert other_model is False
    assert other_effort is False
    assert allowed(["plugin", "list", "--json"], None) is True
