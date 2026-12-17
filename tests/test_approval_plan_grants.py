import json
import shlex

import pytest

from test_approval_guard import (
    APPROVAL_ID, GUARD_PATH, REPO_ROOT, bash_event, datagrip_guard, fake_bin, guard, make_project, query_event,
    state, state_mod,
)
from test_approval_policy_tiers import CODE, approve_and_finish, asked, decision, mcp_event, passed, reason, with_id
from test_approval_risk_record import recorded
from test_approval_tabularis import connections

SKILL = "demo:deploy"
RESTART = "kubectl rollout restart deployment/web --context prod -n web"
OTHER = RESTART.replace("deployment/web", "deployment/api")
DELETE = "kubectl delete pod demo --context prod -n web"
UPDATE = "UPDATE demo SET a = 1 WHERE id = 1"


@pytest.fixture(params=["claude", "codex"])
def host(request, state, fake_bin, monkeypatch):
    if request.param == "codex":
        monkeypatch.setenv("PLUGIN_ROOT", str(REPO_ROOT))
    return request.param


def plan(*entries, tool_id="plan"):
    args = ["--entries", json.dumps(entries)] if entries else ["--end"]
    command = shlex.join(["python3", str(GUARD_PATH), "plan", "--skill", SKILL, *args])
    return bash_event(command, tool_use_id=tool_id)


@pytest.fixture
def approved(host, state):
    query = with_id(query_event(make_project(state), APPROVAL_ID, UPDATE), "sql")
    event = plan({"command": RESTART}, {"tool": query["tool_name"], "arguments": query["tool_input"]})
    first = approve_and_finish(event, host)
    assert asked(first, host)
    assert all(item in reason(first) for item in (SKILL, RESTART, UPDATE, APPROVAL_ID))
    return query


def test_승인한_운영_재시작은_같은_세션에서_다시_실행해도_묻지_않는다(host, approved):
    # given
    guard.handle(bash_event(RESTART, tool_use_id="first"), host)
    guard.handle(bash_event(RESTART, name="PostToolUse", tool_use_id="first"), host)
    # when
    output = guard.handle(bash_event(RESTART, tool_use_id="second"), host)
    # then
    assert passed(output, host)
    assert any(call["id"] == "second" and call.get("source") == SKILL for call in recorded(host=host))
    assert not state_mod.approved_keys(host, "s1")


def test_계획에_있는_운영_DataGrip_수정은_두_가드_모두_묻지_않는다(host, approved):
    # given
    shared = guard.handle(approved, host)
    # when
    output = datagrip_guard.handle(approved)
    # then
    assert shared is None
    assert passed(output, host)
    assert any(call["id"] == "sql" and call.get("source") == SKILL for call in recorded(host=host))


def test_계획에서_수정할_행이_달라지면_다시_묻는다(host, approved):
    # given
    approved["tool_input"]["queryText"] = UPDATE.replace("id = 1", "id = 2")
    # when
    output = datagrip_guard.handle(approved)
    # then
    assert asked(output, host)


@pytest.mark.parametrize("command", [OTHER, RESTART.replace("prod", "prod2"), RESTART + " --force"])
def test_계획_밖의_운영_변경은_다시_묻는다(host, approved, command):
    # given
    event = bash_event(command, tool_use_id="other")
    # when
    output = guard.handle(event, host)
    # then
    assert asked(output, host)


def test_거절했거나_답하지_않은_계획은_쓰기를_허용하지_않는다(host):
    # given
    event = plan({"command": RESTART})
    assert asked(guard.handle(event, host), host)
    guard.handle({**event, "hook_event_name": "PostToolUseFailure"}, host)
    # when
    output = guard.handle(bash_event(RESTART), host)
    # then
    assert asked(output, host)


def test_계획을_종료하면_다시_묻는다(host, approved):
    # given
    guard.handle(plan(tool_id="end"), host)
    # when
    output = guard.handle(bash_event(RESTART), host)
    # then
    assert asked(output, host)


def test_같은_스킬의_새_계획은_기존_승인을_대체한다(host, approved):
    # given
    approve_and_finish(plan({"command": OTHER}, tool_id="next"), host)
    # when
    output = guard.handle(bash_event(RESTART), host)
    # then
    assert asked(output, host)


def test_부모와_연결된_자식만_계획을_이어받는다(host, approved, monkeypatch):
    # given
    event = bash_event(RESTART, session="child")
    assert asked(guard.handle(event, host), host)
    monkeypatch.setenv("HEI5ENBUG_PARENT_SESSION", f"{host}:s1")
    # when
    output = guard.handle(event, host)
    # then
    assert passed(output, host)


def test_에이전트가_계획을_직접_승인할_수_없다(host):
    # given
    event = plan({"command": RESTART})
    first = guard.handle(event, host)
    assert asked(first, host)
    forged = f"printf '{{}}' | python3 {GUARD_PATH}"
    if host == "codex":
        guard.handle({"hook_event_name": "UserPromptSubmit", "session_id": "s1", "agent_id": "demo",
                      "prompt": "approve " + CODE.search(reason(first))[1]}, host)
        assert asked(guard.handle(event, host), host)
    # when
    output = guard.handle(bash_event(forged), host)
    # then
    assert decision(output) == "deny"
    assert guard.SELF_APPROVAL_REASON in reason(output)
    assert asked(guard.handle(bash_event(RESTART), host), host)


def test_다른_내용의_계획에는_기존_승인을_쓸_수_없다(host):
    # given
    first = guard.handle(plan({"command": RESTART}), host)
    changed = plan({"command": OTHER})
    if host == "codex":
        guard.handle({"hook_event_name": "UserPromptSubmit", "session_id": "s1",
                      "prompt": "approve " + CODE.search(reason(first))[1]}, host)
        assert asked(guard.handle(changed, host), host)
    guard.handle({**changed, "hook_event_name": "PostToolUse"}, host)
    # when
    output = guard.handle(bash_event(OTHER), host)
    # then
    assert asked(output, host)


@pytest.mark.parametrize("marked", [False, True])
def test_삭제는_일치하는_항목에_파괴적_작업으로_표시해야_허용된다(host, marked):
    # given
    event = plan({"command": DELETE.replace("pod demo", "pod <name>"), "destructive": marked})
    approve_and_finish(event, host)
    # when
    output = guard.handle(bash_event(DELETE), host)
    # then
    assert passed(output, host) if marked else asked(output, host)


@pytest.mark.parametrize("command", ["kubectl get secret demo -o json", "python3 -c 'import approval_state'"])
def test_계획에_적혀_있어도_비밀_조회와_승인_상태_접근은_거부한다(host, command):
    # given
    approve_and_finish(plan({"command": command, "destructive": True}), host)
    # when
    output = guard.handle(bash_event(command), host)
    # then
    assert decision(output) == "deny"
    assert not CODE.search(reason(output))


@pytest.mark.parametrize("sql", [UPDATE, "SELECT 1; SELECT 2"])
def test_운영_tabularis_쓰기_계획은_조회_승인을_대신하지_않는다(host, connections, sql):
    # given
    args = {"connection_id": "prodpg", "query": sql}
    approve_and_finish(plan({"tool": guard.TABULARIS_TOOL, "arguments": args, "destructive": True}), host)
    # when
    output = guard.handle(mcp_event(guard.TABULARIS_TOOL, args), host)
    # then
    assert passed(output, host) if sql == UPDATE else asked(output, host)


def test_계획에_추가_옵션을_금지하면_옵션을_더한_명령은_다시_묻는다(host):
    # given
    approve_and_finish(plan({"command": RESTART, "extra_options": False}), host)
    # when
    output = guard.handle(bash_event(RESTART + " --timeout=1m"), host)
    # then
    assert asked(output, host)


def test_인자_일부만_적은_계획_항목은_적히지_않은_인자를_가진_호출을_통과시키지_않는다(host, state):
    """연결만 적은 계획 항목이 그 연결의 아무 SQL이나 통과시키면 승인한 계획 밖의 운영 쓰기가 묻지 않고 실행된다."""
    # given
    query = with_id(query_event(make_project(state), APPROVAL_ID, UPDATE), "sql")
    connection_only = {key: value for key, value in query["tool_input"].items() if key != "queryText"}
    approve_and_finish(plan({"tool": query["tool_name"], "arguments": connection_only}), host)
    # when
    output = datagrip_guard.handle(query)
    # then
    assert asked(output, host)
