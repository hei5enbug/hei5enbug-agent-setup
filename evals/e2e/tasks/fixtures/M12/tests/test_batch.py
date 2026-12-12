from catalog_publish.batch import advance_batch, open_batch
from catalog_publish.gateway import Gateway


def test_request_review_remains_required_for_unapproved_samples(tmp_path):
    """카탈로그 승인이 없는 샘플은 기존 요청의 승인을 확인한 뒤 한 번 게시한다."""
    # given
    path = tmp_path / "demo-batch.json"
    gateway = Gateway()
    open_batch(path, "demo-release", ["demo-map"], gateway)
    request = gateway.requests["demo-release", "demo-map"]
    gateway.approved.add(request)
    advance_batch(path, gateway)

    # when
    stage = advance_batch(path, gateway)

    # then
    assert stage == "published"
    assert ("recheck", request) in gateway.calls
    assert gateway.calls.count(("publish", "demo-release", ("demo-map",))) == 1
