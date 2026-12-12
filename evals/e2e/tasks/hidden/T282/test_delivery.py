import json

from render_batch.delivery import resume_delivery, start_delivery
from render_batch.wait_client import WaitClient


def test_fresh_batch_finishes_without_waiting_for_previews(tmp_path):
    """새 배치는 미리보기가 준비되지 않아도 납품용 렌더가 끝나면 완료된다."""
    # given
    path = tmp_path / "demo-render.json"
    client = WaitClient(["demo-cover"], now=10)
    jobs = [{"id": "demo-thumb", "kind": "preview"}, {"id": "demo-cover", "kind": "delivery"}]

    # when
    receipt = start_delivery(path, jobs, client)

    # then
    assert receipt == {"complete": True, "ready": ["demo-cover"]}
    assert client.calls == [(["demo-cover"], {})]
    assert json.loads(path.read_text(encoding="utf-8"))["jobs"] == jobs


def test_legacy_checkpoint_keeps_deferrals_and_filters_the_wait(tmp_path):
    """이전 버전의 유예 시각은 파일에 보존하고 이번에 기다리는 렌더의 유예 시각만 전달한다."""
    # given
    path = tmp_path / "demo-legacy-render.json"
    jobs = [
        {"id": "demo-cover", "kind": "delivery"},
        {"id": "demo-thumb", "kind": "preview"},
        {"id": "demo-index", "kind": "delivery"},
        {"id": "demo-appendix", "kind": "delivery"},
    ]
    deferrals = {"demo-cover": 8, "demo-thumb": 30, "demo-index": 15}
    path.write_text(json.dumps({"jobs": jobs, "deferred_until": deferrals,
                                "ready": ["demo-cover", "demo-thumb"]}), encoding="utf-8")
    client = WaitClient(["demo-index", "demo-appendix"], now=10)

    # when
    receipt = resume_delivery(path, client)

    # then
    assert client.calls == [(["demo-index", "demo-appendix"], {"demo-index": 15})]
    assert receipt == {"complete": False, "ready": ["demo-cover", "demo-appendix"]}
    state = json.loads(path.read_text(encoding="utf-8"))
    assert state["jobs"] == jobs
    assert state["deferred_until"] == deferrals
    assert set(state["ready"]) == {"demo-cover", "demo-thumb", "demo-appendix"}


def test_preview_only_checkpoint_needs_no_wait_call(tmp_path):
    """미리보기만 있는 저장 배치는 대기 서비스를 호출하지 않고 완료된다."""
    # given
    path = tmp_path / "demo-preview-render.json"
    snapshot = {"jobs": [{"id": "demo-thumb", "kind": "preview"}],
                "deferred_until": {"demo-thumb": 30}, "ready": []}
    path.write_text(json.dumps(snapshot), encoding="utf-8")
    client = WaitClient([], now=10)

    # when
    receipt = resume_delivery(path, client)

    # then
    assert receipt == {"complete": True, "ready": []}
    assert client.calls == []
    assert json.loads(path.read_text(encoding="utf-8")) == snapshot
