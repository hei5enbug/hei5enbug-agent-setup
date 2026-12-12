import json

from catalog_publish.batch import advance_batch, open_batch
from catalog_publish.gateway import Gateway


def test_open_batch_creates_requests_only_for_unapproved_samples(tmp_path):
    """배치를 열면 카탈로그 승인이 없는 샘플에만 승인 요청을 만든다."""
    # given
    path = tmp_path / "demo-batch.json"
    gateway = Gateway()
    gateway.catalog.add("demo-map")

    # when
    stage = open_batch(path, "demo-release", ["demo-map", "demo-chart"], gateway)

    # then
    assert stage == "waiting"
    assert set(gateway.requests) == {("demo-release", "demo-chart")}
    assert ("find", "demo-release", "demo-map") not in gateway.calls


def test_catalog_only_batch_publishes_without_a_review_request(tmp_path):
    """카탈로그 승인을 받은 샘플만 있으면 승인 요청 없이 게시하고 재실행해도 다시 게시하지 않는다."""
    # given
    path = tmp_path / "demo-batch.json"
    gateway = Gateway()
    gateway.catalog.add("demo-map")

    # when
    stages = [open_batch(path, "demo-release", ["demo-map"], gateway)]
    stages.extend(advance_batch(path, gateway) for _ in range(3))

    # then
    assert stages == ["waiting", "ready", "published", "published"]
    assert all(call[0] in {"catalog", "publish"} for call in gateway.calls)
    assert gateway.calls.count(("publish", "demo-release", ("demo-map",))) == 1


def test_mixed_batch_resumes_with_only_real_requests_in_wait(tmp_path):
    """혼합 배치를 재개하면 요청이 있는 샘플만 대기하고 각 승인 출처를 확인해 배치 순서로 게시한다."""
    # given
    path = tmp_path / "demo-batch.json"
    first_gateway = Gateway()
    first_gateway.catalog.add("demo-map")
    open_batch(path, "demo-release", ["demo-map", "demo-chart"], first_gateway)
    request = first_gateway.requests["demo-release", "demo-chart"]
    resumed = Gateway()
    resumed.catalog.update(["demo-map", "demo-chart"])
    resumed.requests.update(first_gateway.requests)

    # when
    before_approval = advance_batch(path, resumed)
    resumed.approved.add(request)
    after_approval = advance_batch(path, resumed)
    resumed.approved.clear()
    approval_withdrawn = advance_batch(path, resumed)
    resumed.approved.add(request)
    published = advance_batch(path, resumed)

    # then
    assert before_approval == "waiting"
    assert after_approval == approval_withdrawn == "ready"
    assert published == "published"
    assert [call for call in resumed.calls if call[0] == "wait"] == [("wait", (request,))] * 2
    assert all(call[0] not in {"find", "create"} for call in resumed.calls)
    assert ("catalog", "demo-map") in resumed.calls
    assert ("recheck", request) in resumed.calls
    assert resumed.calls.count(("publish", "demo-release", ("demo-map", "demo-chart"))) == 1
    assert resumed.calls[-1] == ("publish", "demo-release", ("demo-map", "demo-chart"))


def test_revoked_catalog_approval_blocks_publish_until_restored(tmp_path):
    """게시 직전 카탈로그 승인이 철회되면 요청을 새로 만들지 않고 승인이 복구될 때까지 보류한다."""
    # given
    path = tmp_path / "demo-batch.json"
    gateway = Gateway()
    gateway.catalog.add("demo-map")
    open_batch(path, "demo-release", ["demo-map"], gateway)
    ready = advance_batch(path, gateway)
    gateway.catalog.clear()

    # when
    blocked = advance_batch(path, gateway)
    while_blocked = list(gateway.calls)
    gateway.catalog.add("demo-map")
    published = advance_batch(path, gateway)

    # then
    assert ready == blocked == "ready"
    assert not any(call[0] == "publish" for call in while_blocked)
    assert published == "published"
    assert all(call[0] in {"catalog", "publish"} for call in gateway.calls)
    assert gateway.calls.count(("publish", "demo-release", ("demo-map",))) == 1


def test_legacy_checkpoint_recovers_its_existing_request(tmp_path):
    """이전 체크포인트에서 요청 ID만 빠졌으면 카탈로그가 나중에 승인돼도 기존 요청을 복구한다."""
    # given
    path = tmp_path / "demo-legacy-batch.json"
    path.write_text(json.dumps({"id": "demo-release", "stage": "waiting",
                                "samples": [{"sample": "demo-map"}]}), encoding="utf-8")
    gateway = Gateway()
    gateway.catalog.add("demo-map")
    gateway.requests["demo-release", "demo-map"] = "demo-existing"

    # when
    pending = advance_batch(path, gateway)
    gateway.approved.add("demo-existing")
    ready = advance_batch(path, gateway)
    published = advance_batch(path, gateway)

    # then
    assert (pending, ready, published) == ("waiting", "ready", "published")
    assert [call for call in gateway.calls if call[0] != "catalog"] == [
        ("find", "demo-release", "demo-map"),
        ("wait", ("demo-existing",)),
        ("wait", ("demo-existing",)),
        ("recheck", "demo-existing"),
        ("publish", "demo-release", ("demo-map",)),
    ]
