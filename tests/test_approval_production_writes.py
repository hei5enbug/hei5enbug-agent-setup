"""운영 대상의 상태 변경은 세션 쓰기 승인이나 다른 작업의 승인으로 통과하지 않고 그 작업마다 승인을 받는다."""
import pytest

from test_approval_guard import bash_event, fake_bin, guard, state, state_mod  # noqa: F401
from test_approval_policy_tiers import approve_and_finish, asked, passed, with_id

HOSTS = ("claude", "codex")
DEV_WRITE = "kubectl apply -f app.yaml --context dev -n web"
PRODUCTION_WRITES = [
    "kubectl apply -f app.yaml --context prod -n web",
    "kubectl scale deployment/web --replicas=3 --context prod -n web",
    "kubectl rollout restart deployment/web --context prod -n web",
    "helm upgrade web ./chart --kube-context prod -n web",
    "aws ecs update-service --cluster web --service api --desired-count 2 --profile prod",
    "gcloud run deploy api --image example/api:1 --project prod-project",
    "az webapp restart --name api --resource-group web --subscription prod",
]
NON_PRODUCTION_WRITES = [
    "kubectl scale deployment/web --replicas=3 --context dev -n web",
    "helm upgrade web ./chart --kube-context staging -n web",
    "aws ecs update-service --cluster web --service api --desired-count 2 --profile dev",
]


@pytest.mark.parametrize("host", HOSTS)
@pytest.mark.parametrize("command", PRODUCTION_WRITES)
def test_운영_쓰기는_세션_쓰기_승인으로_통과하지_않는다(state, fake_bin, host, command):
    # given: 다른 작업에서 비운영 쓰기를 승인해 세션 쓰기 승인이 있다
    approve_and_finish(bash_event(DEV_WRITE, session="s1"), host)
    assert passed(guard.handle(bash_event(NON_PRODUCTION_WRITES[0], session="s1"), host), host)

    # when
    output = guard.handle(with_id(bash_event(command, session="s1"), "t2"), host)

    # then
    assert asked(output, host)


@pytest.mark.parametrize("host", HOSTS)
def test_운영_쓰기_승인은_다른_운영_쓰기를_승인하지_않는다(state, fake_bin, host):
    # given
    first, second = PRODUCTION_WRITES[0], PRODUCTION_WRITES[1]
    approve_and_finish(bash_event(first, session="s1"), host)

    # when
    output = guard.handle(with_id(bash_event(second, session="s1"), "t2"), host)

    # then
    assert asked(output, host)


@pytest.mark.parametrize("host", HOSTS)
@pytest.mark.parametrize("command", PRODUCTION_WRITES)
def test_운영_쓰기는_매번_묻는_승인으로_분류된다(state, fake_bin, host, command):
    # when
    outcome = guard.classify_text(command, str(state))

    # then
    assert outcome.kind == "always" and outcome.every_time and outcome.critical


@pytest.mark.parametrize("command", NON_PRODUCTION_WRITES)
def test_비운영_쓰기는_세션_쓰기로_남는다(state, fake_bin, command):
    # when
    outcome = guard.classify_text(command, str(state))

    # then
    assert outcome.kind == "write" and not outcome.critical


SQL_CLI_WRITES = [
    ("psql -h prod-db.example.com -d app -c 'UPDATE t SET a = 1 WHERE id = 1'", True),
    ("sqlcmd -S AcmeProdSQL -d app -Q 'UPDATE t SET a = 1 WHERE id = 1'", True),
    ("psql -h dev-db.example.com -d app -c 'UPDATE t SET a = 1 WHERE id = 1'", False),
]


@pytest.mark.parametrize(("command", "production"), SQL_CLI_WRITES)
def test_운영_DB_쓰기는_CLI에서도_매번_묻는다(state, fake_bin, command, production):
    # when
    outcome = guard.classify_text(command, str(state))

    # then
    assert (outcome.kind, outcome.critical) == (("always", True) if production else ("write", False))


def test_운영_DataGrip_쓰기는_매번_묻는다(state):
    # given
    from test_approval_guard import APPROVAL_ID, PG_ID, datagrip_guard, make_project
    project = make_project(state)

    # when
    production = datagrip_guard.classify_query(
        {"projectPath": str(project), "connectionId": APPROVAL_ID, "queryText": "UPDATE t SET a = 1 WHERE id = 1"})
    development = datagrip_guard.classify_query(
        {"projectPath": str(project), "connectionId": PG_ID, "queryText": "UPDATE t SET a = 1 WHERE id = 1"})

    # then
    assert (production.kind, production.critical) == ("always", True)
    assert (development.kind, development.keys) == ("write", ["mcp:session"])


def test_운영_쓰기_승인은_옵션_값까지_같은_작업에만_해당한다(state):
    """레플리카 3으로 늘리는 승인이 0으로 줄이는 호출을 덮으면 사용자가 승인한 변경과 다른 운영 변경이 실행된다."""
    # given
    scale_up = "kubectl scale deployment/web --replicas=3 --context prod -n web"
    scale_down = scale_up.replace("--replicas=3", "--replicas=0")

    # when
    up, down = guard.classify_text(scale_up, str(state)), guard.classify_text(scale_down, str(state))

    # then
    assert set(up.keys).isdisjoint(down.keys)
    assert any("--replicas=0" in text for text in down.descriptions)


def test_운영_대상의_prune_적용은_세션_승인이_덮지_않는_운영_변경이다(state):
    """항상 묻는 분기의 운영 명령이 critical이 아니면 session 승인 범위의 세션 전체 승인이 그 호출을 덮는다."""
    # when
    outcome = guard.classify_text("kubectl apply --prune -l app=web -f app.yaml --context prod -n web", str(state))

    # then
    assert outcome.kind == "always" and outcome.critical
