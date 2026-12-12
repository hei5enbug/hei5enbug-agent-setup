from render_batch.delivery import resume_delivery, start_delivery
from render_batch.wait_client import WaitClient


def test_waits_for_delivery_renders_in_batch_order(tmp_path):
    """납품용 작업은 준비된 순서와 관계없이 배치에 적힌 순서로 반환한다."""
    # given
    path = tmp_path / "demo-render.json"
    jobs = [{"id": "demo-cover", "kind": "delivery"}, {"id": "demo-index", "kind": "delivery"}]
    start_delivery(path, jobs, WaitClient(["demo-index"], now=10))

    # when
    receipt = resume_delivery(path, WaitClient(["demo-cover"], now=10))

    # then
    assert receipt == {"complete": True, "ready": ["demo-cover", "demo-index"]}
