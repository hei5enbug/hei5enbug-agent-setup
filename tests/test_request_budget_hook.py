"""요청 예산 훅: 프롬프트의 초기화와 한도 안내, 시작 허용, 결과 기록, 프로세스 계약."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import request_budget as budget  # noqa: E402
import request_budget_hook as hook  # noqa: E402

SESSION = "demo-session"
WORKER = "hei5enbug-agent-setup:worker"


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("CLAUDE_PLUGIN_OPTION_MEMORY_RESUME", "off")
    for name in ("HEI5ENBUG_PARENT_SESSION", "PLUGIN_ROOT", "CLAUDE_PLUGIN_OPTION_REQUEST_RUN_CAP",
                 "CLAUDE_PLUGIN_OPTION_REQUEST_RETRY_CAP", "HEI5ENBUG_PARALLEL_LIMIT_MAX",
                 "CLAUDE_PLUGIN_OPTION_SESSION_MEMORY_MIN_MB"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HEI5ENBUG_MACHINE_COUNTERS_FOR_TESTS", "8.0,3,0.5,0.5")
    monkeypatch.setenv("HEI5ENBUG_AVAILABLE_MEMORY_MB_FOR_TESTS", "4096")
    monkeypatch.setattr(hook.parallel_limit, "memory_pressure_level", lambda: None)
    monkeypatch.setattr(hook.parallel_limit, "host_limit", lambda host: 4)
    monkeypatch.setattr(hook.parallel_limit, "CONFIG_PATH", tmp_path / "absent.json")
    monkeypatch.setattr(hook.parallel_limit, "host_pid", os.getpid)


def event(name, **fields):
    return {"hook_event_name": name, "session_id": SESSION, **fields}


def launch(number, agent=WORKER, **extra):
    return hook.handle(event("PreToolUse", tool_name="Agent", tool_use_id=f"t{number}", tool_input={"subagent_type": agent, **extra}))


def fail(number, agent=WORKER):
    hook.handle(event("PostToolUseFailure", tool_name="Agent", tool_use_id=f"t{number}",
                      tool_input={"subagent_type": agent}, error="boom"))


def test_프롬프트는_개수를_초기화하고_CPU와_별도로_메모리_권장_수를_알린다(monkeypatch, tmp_path):
    """실행 횟수 한도에 닿은 뒤 새 프롬프트가 오면 CPU 항은 2, 메모리 권장 수는 8로 안내하고 다시 시작할 수 있다."""
    # given
    monkeypatch.setenv("CLAUDE_PLUGIN_OPTION_REQUEST_RUN_CAP", "1")
    launch(1)
    denied = launch(2)

    # when
    output = hook.handle(event("UserPromptSubmit", prompt="next", cwd=str(tmp_path)))
    again = launch(3)

    # then
    assert denied["hookSpecificOutput"]["permissionDecision"] == "deny"
    context = output["hookSpecificOutput"]["additionalContext"]
    assert "Memory recommendation: 8 parallel runs (4096 MiB available" in context
    assert "CPU capacity: 2." in context
    assert "Load average: 8." in context
    assert "Host limit: 4." in context
    assert "only a parallel limit chosen by the user" in context
    assert "Parallel choice session: `claude:demo-session`." in context
    assert "the plugin denies a launch past it" not in context
    assert len(context.splitlines()) == 1
    assert again is None


@pytest.mark.parametrize(("available", "pressure", "jvm", "threshold", "expected"), [
    pytest.param("2047", None, False, None, True, id="시작 기준보다 낮으면 원격 작업 지침을 안내한다"),
    pytest.param("2048", None, False, None, False, id="시작 기준과 같으면 안내를 추가하지 않는다"),
    pytest.param("4096", None, False, "8192", True, id="사용자가 정한 시작 기준을 반영한다"),
    pytest.param("1536", None, False, "off", False, id="시작 기준을 끄고 여러 실행이 가능하면 안내하지 않는다"),
    pytest.param("3000", None, True, None, True, id="JVM 작업을 한 번만 권장하면 원격 지침을 안내한다"),
    pytest.param("8192", 2, False, None, True, id="가용량이 충분해도 메모리 압력이 경고면 안내한다"),
    pytest.param("unknown", None, False, None, False, id="가용량을 읽지 못한 것만으로는 안내하지 않는다"),
])
def test_프롬프트는_메모리가_실행을_제한할_때만_원격_지침을_한_줄_추가한다(
    monkeypatch, tmp_path, available, pressure, jvm, threshold, expected,
):
    # given
    monkeypatch.setenv("HEI5ENBUG_AVAILABLE_MEMORY_MB_FOR_TESTS", available)
    monkeypatch.setattr(hook.parallel_limit, "memory_pressure_level", lambda: pressure)
    if threshold:
        monkeypatch.setenv("CLAUDE_PLUGIN_OPTION_SESSION_MEMORY_MIN_MB", threshold)
    if jvm:
        (tmp_path / "build.gradle.kts").touch()

    # when
    output = hook.handle(event("UserPromptSubmit", prompt="demo", cwd=str(tmp_path)))

    # then
    context = output["hookSpecificOutput"]["additionalContext"]
    reference = REPO_ROOT / "instructions" / "remote-compute.md"
    assert len(context.splitlines()) == (2 if expected else 1)
    assert (f"Before memory-heavy work, read `{reference}`." in context) is expected


def test_목표_연속처럼_프롬프트_없이_이어지는_턴도_멈춤마다_새_요청이라_시작이_쌓이지_않는다(monkeypatch):
    """한도 10에서 프롬프트 하나 뒤 멈춤으로 끝나는 턴 열 번이 각각 아홉 시작을 하면 모두 허용되고, 멈춤 없이 이어 가면 열한 번째가 거부된다."""
    # given
    monkeypatch.setenv("CLAUDE_PLUGIN_OPTION_REQUEST_RUN_CAP", "10")
    monkeypatch.setenv("CLAUDE_PLUGIN_OPTION_REQUEST_RETRY_CAP", "0")
    hook.handle(event("UserPromptSubmit", prompt="/goal tests pass"))
    number = 0

    # when
    continuations = []
    for _ in range(10):
        for _ in range(9):
            number += 1
            continuations.append(launch(number))
            hook.handle(event("PostToolUse", tool_name="Agent", tool_use_id=f"t{number}", tool_input={"subagent_type": WORKER}, tool_response={}))
        assert hook.handle(event("Stop", stop_hook_active=True)) is None
    uncounted = [launch(number + index) for index in range(1, 12)]

    # then
    assert continuations == [None] * 90
    assert [item is None for item in uncounted] == [True] * 10 + [False]
    assert uncounted[-1]["hookSpecificOutput"]["permissionDecisionReason"].startswith(budget.CAP_MARKER)


def test_하위_에이전트와_역할_실행기_자식의_멈춤은_요청을_새로_시작하지_않는다(monkeypatch):
    """agent_id 가 있는 멈춤과 HEI5ENBUG_PARENT_SESSION 이 있는 자식의 멈춤은 부모 세션의 개수를 그대로 둔다."""
    # given
    monkeypatch.setenv("CLAUDE_PLUGIN_OPTION_REQUEST_RUN_CAP", "1")
    launch(1)

    # when
    hook.handle(event("Stop", agent_id="abc"))
    after_subagent = launch(2)
    monkeypatch.setenv("HEI5ENBUG_PARENT_SESSION", f"claude:{SESSION}")
    hook.handle(event("Stop", session_id="child-session"))
    after_child = launch(3)

    # then
    assert after_subagent["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert after_child["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_거부_결정은_한도_메시지를_담는다(monkeypatch):
    """거부 사유는 요청 한도 마커로 시작한다."""
    # given
    monkeypatch.setenv("CLAUDE_PLUGIN_OPTION_REQUEST_RUN_CAP", "1")
    launch(1)

    # when
    reason = launch(2)["hookSpecificOutput"]["permissionDecisionReason"]

    # then
    assert reason.startswith(budget.CAP_MARKER)


def test_실패한_시작_뒤의_같은_유형_시작은_재시도로_센다(monkeypatch):
    """재시도 한도 1에서 실패를 두 번 겪으면 셋째 worker 시작은 거부되고 다른 유형은 허용된다."""
    # given
    monkeypatch.setenv("CLAUDE_PLUGIN_OPTION_REQUEST_RUN_CAP", "0")
    monkeypatch.setenv("CLAUDE_PLUGIN_OPTION_REQUEST_RETRY_CAP", "1")
    for number in (1, 2):
        assert launch(number) is None
        fail(number)

    # when
    same = launch(3)
    other = launch(4, agent="hei5enbug-agent-setup:scout")

    # then
    assert same is not None and other is None


def test_오류_응답을_담은_PostToolUse도_실패로_센다(monkeypatch):
    """PostToolUse 응답에 error 가 있으면 실패로 기록해 다음 시작이 재시도가 된다."""
    # given
    monkeypatch.setenv("CLAUDE_PLUGIN_OPTION_REQUEST_RUN_CAP", "0")
    monkeypatch.setenv("CLAUDE_PLUGIN_OPTION_REQUEST_RETRY_CAP", "1")
    for number in (1, 2):
        assert launch(number) is None
        hook.handle(event("PostToolUse", tool_name="Agent", tool_use_id=f"t{number}",
                          tool_input={"subagent_type": WORKER}, tool_response='{"error": "x"}'))

    # when
    third = launch(3)

    # then
    assert third is not None


def test_응답이_실패인지_읽는_형태():
    """error 키나 is_error 가 있는 응답은 실패이고, 평범한 문자열이나 id 만 있는 응답은 아니다."""
    # given / when
    results = [hook.response_failed('{"error": "x"}'), hook.response_failed('{"id": "a"}'),
               hook.response_failed({"is_error": True}), hook.response_failed("plain text")]

    # then
    assert results == [True, False, True, False]


def test_다른_도구와_키를_만들_수_없는_세션은_그대로_통과한다(monkeypatch):
    """Bash 호출과 잘못된 세션 ID 의 에이전트 시작은 한도 1이어도 출력이 없다."""
    # given
    monkeypatch.setenv("CLAUDE_PLUGIN_OPTION_REQUEST_RUN_CAP", "1")
    unkeyed = {"hook_event_name": "PreToolUse", "session_id": "bad id", "tool_name": "Agent", "tool_input": {}}

    # when
    bash = hook.handle(event("PreToolUse", tool_name="Bash", tool_input={"command": "ls"}))
    results = [hook.handle(unkeyed) for _ in range(3)]

    # then
    assert bash is None and results == [None, None, None]


def test_자식_세션은_개수를_초기화하지_않고_부모_개수에_더한다(monkeypatch):
    """부모 세션이 지정된 환경의 프롬프트는 초기화하지 않고, 그 시작은 부모의 개수로 들어간다."""
    # given
    monkeypatch.setenv("CLAUDE_PLUGIN_OPTION_REQUEST_RUN_CAP", "2")
    monkeypatch.setenv("HEI5ENBUG_PARENT_SESSION", f"claude:{SESSION}")

    # when
    prompt = hook.handle(event("UserPromptSubmit", session_id="child-own"))
    first = launch(1)
    monkeypatch.delenv("HEI5ENBUG_PARENT_SESSION")

    # then
    assert prompt is None and first is None
    assert budget.counts(("claude", SESSION))["runs"] == 1


@pytest.mark.parametrize(("host", "tool_name", "tool_input", "response"), [
    ("claude", "Agent", {"subagent_type": "demo-worker", "run_in_background": True},
     {"status": "async_launched", "agentId": "demo-background"}),
    ("codex", "Agent", {"agent_type": "demo-worker"}, {"agent_id": "demo-background"}),
    ("codex", "spawn_agent", {"agent_type": "demo-worker"}, '{"agent_id":"demo-background"}'),
])
def test_백그라운드_시작은_하위_에이전트가_멈출_때까지_자리를_지킨다(
    monkeypatch, host, tool_name, tool_input, response,
):
    """같은 유형의 다른 에이전트가 멈춰도 백그라운드 실행은 자기 종료까지 자리를 지킨다."""
    # given
    if host == "codex":
        monkeypatch.setenv("PLUGIN_ROOT", str(REPO_ROOT))
    choose("--limit", "1", host=host)
    fields = {"tool_name": tool_name, "tool_input": tool_input}
    hook.handle(event("PreToolUse", tool_use_id="t1", **fields))
    hook.handle(event("PostToolUse", tool_use_id="t1", tool_response=response, **fields))

    # when
    hook.handle(event("SubagentStop", agent_type="demo-worker", agent_id="demo-foreground"))
    blocked = hook.handle(event("PreToolUse", tool_use_id="t2", **fields))
    hook.handle(event("SubagentStop", agent_type="demo-worker", agent_id="demo-background"))
    freed = hook.handle(event("PreToolUse", tool_use_id="t3", **fields))

    # then
    assert blocked["hookSpecificOutput"]["permissionDecisionReason"].startswith(budget.LIMIT_MARKER)
    assert freed is None


def test_빠르게_끝난_백그라운드_실행은_나중에_시작_응답이_와도_자리를_차지하지_않는다():
    """종료 이벤트가 시작 응답보다 먼저 와도 다른 백그라운드 실행은 그대로 자리 하나를 차지한다."""
    # given
    choose("--limit", "2")
    fields = {"tool_name": "Agent", "tool_input": {"subagent_type": WORKER, "run_in_background": True}}
    launch(1, run_in_background=True)
    hook.handle(event("PostToolUse", tool_use_id="t1", tool_response={"agentId": "demo-slow"}, **fields))
    launch(2, run_in_background=True)
    hook.handle(event("SubagentStop", agent_type=WORKER, agent_id="demo-fast"))

    # when
    before_response = launch(3)
    hook.handle(event("PostToolUse", tool_use_id="t2", tool_response={"agentId": "demo-fast"}, **fields))
    after_response, next_launch = launch(4), launch(5)

    # then
    assert before_response["hookSpecificOutput"]["permissionDecisionReason"].startswith("Parallel limit reached")
    assert after_response is None
    assert next_launch["hookSpecificOutput"]["permissionDecisionReason"].startswith("Parallel limit reached")


def choose(*choice, host="claude"):
    return hook.parallel_limit.main(["choose", "--session", f"{host}:{SESSION}", *choice])


def test_선택이_없으면_메모리_권장_수가_2여도_세_번째_실행을_허용한다(monkeypatch, tmp_path):
    """권장 수가 2이고 예전 환경 변수는 1이어도 선택이 없으면 세 번째 시작을 허용한다."""
    # given
    monkeypatch.setenv("HEI5ENBUG_AVAILABLE_MEMORY_MB_FOR_TESTS", "1024")
    monkeypatch.setenv("HEI5ENBUG_PARALLEL_LIMIT_MAX", "1")
    prompt = hook.handle(event("UserPromptSubmit", cwd=str(tmp_path)))
    first, second = launch(1), launch(2)

    # when
    third = launch(3)

    # then
    assert "Memory recommendation: 2 parallel runs" in prompt["hookSpecificOutput"]["additionalContext"]
    assert (first, second, third) == (None, None, None)


def test_두_실행을_고르면_세_번째는_사용자에게_묻지_말고_기다리라고_안내한다(monkeypatch):
    """한도 2를 고르면 세 번째 시작을 거부하고 실행 하나가 끝날 때 바로 시작하라고 안내한다."""
    # given
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SESSION)
    selected = hook.parallel_limit.main(["choose", "--limit", "2"])
    first, second = launch(1), launch(2)

    # when
    decision = launch(3)["hookSpecificOutput"]

    # then
    assert selected == 0 and first is None and second is None
    assert decision["permissionDecision"] == "deny"
    assert decision["permissionDecisionReason"].startswith("Parallel limit reached")
    assert "Start this run as soon as a running run ends." in decision["permissionDecisionReason"]
    assert "Do not poll or ask the user." in decision["permissionDecisionReason"]


def test_무제한을_고르면_네_실행이_돌아가도_다섯_번째를_허용한다(monkeypatch):
    """무제한을 고르면 예전 환경 변수가 1이어도 다섯 번째 시작을 허용한다."""
    # given
    monkeypatch.setenv("HEI5ENBUG_PARALLEL_LIMIT_MAX", "1")
    selected = choose("--unlimited")
    running = [launch(number) for number in range(4)]

    # when
    fifth = launch(4)

    # then
    assert selected == 0 and running == [None] * 4
    assert fifth is None


def test_멈춤을_지나도_선택이_유지되고_새_프롬프트에서_초기화된다(tmp_path):
    """멈춤 뒤 자동으로 이어진 턴은 이전 선택을 쓰고 새 프롬프트 뒤에는 그 선택과 이전 실행을 세지 않는다."""
    # given
    prompt = event("UserPromptSubmit", cwd=str(tmp_path))
    hook.handle(prompt)
    choose("--limit", "1")
    launch(1)

    # when
    hook.handle(event("Stop"))
    continuation = launch(2)
    hook.handle(prompt)
    next_prompt = launch(3)
    choose("--limit", "2")
    second_for_prompt = launch(4)
    full_for_prompt = launch(5)

    # then
    assert continuation["hookSpecificOutput"]["permissionDecisionReason"].startswith("Parallel limit reached")
    assert next_prompt is None and second_for_prompt is None
    assert full_for_prompt["hookSpecificOutput"]["permissionDecisionReason"].startswith("Parallel limit reached")


def test_프로세스는_표준_출력에_거부_결정을_JSON으로_낸다(tmp_path):
    """훅 프로세스는 허용된 첫 시작에는 출력이 없고, 한도 뒤의 둘째 시작에는 deny JSON 을 낸다."""
    # given
    env = {**os.environ, "XDG_STATE_HOME": str(tmp_path / "state"), "CLAUDE_PLUGIN_OPTION_REQUEST_RUN_CAP": "1"}
    env.pop("HEI5ENBUG_PARENT_SESSION", None)
    env.pop("PLUGIN_ROOT", None)

    def run(number):
        payload = event("PreToolUse", tool_name="Agent", tool_use_id=f"p{number}", tool_input={"subagent_type": "x:y"})
        return subprocess.run([sys.executable, str(REPO_ROOT / "scripts" / "request_budget_hook.py")], input=json.dumps(payload),
                              capture_output=True, text=True, env=env, check=False, timeout=30)

    # when
    first, second = run(1), run(2)

    # then
    assert first.returncode == 0 and first.stdout == ""
    assert json.loads(second.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"


@pytest.mark.parametrize(("mode", "pressure", "agent", "expected"), [
    pytest.param("log", 1, None, [], id="정상 메모리 압력에서는 검사를 시작하지 않는다"),
    pytest.param("log", 2, None, ["log"], id="경고부터 메인 프롬프트에서 기록 검사를 시작한다"),
    pytest.param("on", 4, None, ["on"], id="위험 압력에서도 검사를 시작한다"),
    pytest.param("off", 4, None, [], id="꺼짐이면 메모리 압력과 관계없이 시작하지 않는다"),
    pytest.param("unexpected", 2, None, ["log"], id="잘못된 옵션은 기록 모드를 쓴다"),
    pytest.param("on", 4, "demo-worker", [], id="하위 에이전트 프롬프트에서는 시작하지 않는다"),
])
def test_메인_프롬프트에서_압력과_옵션으로_메모리_검사를_시작한다(monkeypatch, mode, pressure, agent, expected):
    # given
    monkeypatch.setenv("CLAUDE_PLUGIN_OPTION_MEMORY_RESUME", mode)
    monkeypatch.setattr(hook.parallel_limit, "memory_pressure_level", lambda: pressure)
    launches = []
    monkeypatch.setattr(hook, "start_memory_sweep", lambda mode, *args: launches.append(mode), raising=False)

    # when
    hook.handle(event("UserPromptSubmit", agent_id=agent, prompt="demo"))

    # then
    assert launches == expected


def test_두_프롬프트는_실행_중인_검사를_하나만_유지한다(monkeypatch):
    # given
    held = []
    monkeypatch.setenv("CLAUDE_PLUGIN_OPTION_MEMORY_RESUME", "log")
    monkeypatch.setenv("ORCA_TERMINAL_HANDLE", "demo-self")
    monkeypatch.setattr(hook.parallel_limit, "memory_pressure_level", lambda: 2)

    def launch(*args, pass_fds, **kwargs):
        held.append(os.dup(pass_fds[0]))

    import subprocess
    monkeypatch.setattr(subprocess, "Popen", launch)

    # when
    try:
        hook.handle(event("UserPromptSubmit"))
        hook.handle(event("UserPromptSubmit"))
    finally:
        for fd in held:
            os.close(fd)

    # then
    assert len(held) == 1


def test_메모리_재개_실패와_보류_메일은_다음_메인_프롬프트에_한_번_보인다(tmp_path):
    # given
    directory = tmp_path / "state" / "hei5enbug-agent-setup" / "memory-resume-notices"
    directory.mkdir(parents=True)
    notice = "Memory sweep failed for demo-a. claude --resume demo-session. 2 held messages."
    (directory / "demo.txt").write_text(notice)

    # when
    first = hook.handle(event("UserPromptSubmit"))
    second = hook.handle(event("UserPromptSubmit"))

    # then
    assert notice in first["hookSpecificOutput"]["additionalContext"]
    assert notice not in second["hookSpecificOutput"]["additionalContext"]


def test_백그라운드_실행이_도는_동안의_멈춤과_완료_알림_차례는_재시도_횟수를_이어_간다(monkeypatch):
    """재시도 한도 1에서 실패하는 실행을 백그라운드로 띄우고 멈춘 뒤 완료 알림 차례에 다시 띄우면, 세 번째 시작은 거부된다."""
    # given
    monkeypatch.setenv("CLAUDE_PLUGIN_OPTION_REQUEST_RUN_CAP", "0")
    monkeypatch.setenv("CLAUDE_PLUGIN_OPTION_REQUEST_RETRY_CAP", "1")
    hook.handle(event("UserPromptSubmit", prompt="forecast 넣어줘. 실패하면 두 번 재시도해서 한도를 확인해 줘."))
    who = ("claude", SESSION)
    results = []
    for number in (1, 2, 3):
        # when
        reason = budget.admit(who, "role:worker", f"r{number}", background=True, pid=os.getpid())
        results.append(reason)
        if reason is not None:
            break
        hook.handle(event("Stop"))
        budget.finish(who, "role:worker", f"r{number}", ok=False)
        hook.handle(event("UserPromptSubmit", prompt="<task-notification>\n<task-id>b1</task-id>\n</task-notification>"))

    # then
    assert results[:2] == [None, None]
    assert results[2] is not None and results[2].startswith(budget.CAP_MARKER)


def test_실행이_없을_때의_멈춤과_사용자_프롬프트는_여전히_횟수를_초기화한다(monkeypatch):
    """돌고 있는 실행이 없으면 멈춤이 초기화하고, 사용자가 보낸 새 프롬프트도 초기화한다."""
    # given
    monkeypatch.setenv("CLAUDE_PLUGIN_OPTION_REQUEST_RUN_CAP", "1")
    launch(1)
    hook.handle(event("PostToolUse", tool_name="Agent", tool_use_id="t1", tool_input={"subagent_type": WORKER}, tool_response={}))

    # when
    hook.handle(event("Stop"))
    after_stop = launch(2)
    hook.handle(event("PostToolUse", tool_name="Agent", tool_use_id="t2", tool_input={"subagent_type": WORKER}, tool_response={}))
    hook.handle(event("UserPromptSubmit", prompt="다음 작업"))
    after_prompt = launch(3)

    # then
    assert after_stop is None and after_prompt is None


def test_이전_요청의_백그라운드_실행은_새_요청의_멈춤_초기화를_막지_않는다(monkeypatch):
    """요청 A의 백그라운드 실행이 아직 돌 때 새 프롬프트로 시작한 요청 B가 멈추면 B의 개수는 초기화된다."""
    # given
    monkeypatch.setenv("CLAUDE_PLUGIN_OPTION_REQUEST_RUN_CAP", "1")
    who = ("claude", SESSION)
    hook.handle(event("UserPromptSubmit", prompt="요청 A"))
    assert budget.admit(who, "role:worker", "a1", background=True, pid=os.getpid()) is None
    hook.handle(event("UserPromptSubmit", prompt="요청 B"))
    assert budget.admit(who, "role:qa", "b1", pid=os.getpid()) is None
    budget.finish(who, "role:qa", "b1", ok=True)

    # when
    hook.handle(event("Stop"))
    after = budget.admit(who, "role:qa", "b2", pid=os.getpid())

    # then
    assert after is None


@pytest.mark.parametrize(("prompt", "kept"), [
    ('<hc from="t7 demo">done</hc>', True),
    ("<hc>t2 build exited (exit 3). Read: hc read t2</hc>", True),
    ('<hc from="t7 demo">done</hc>\n다음 작업 시작해', False),
])
def test_Herdr_메시지는_사용자의_새_요청이_아니어서_횟수를_이어_간다(monkeypatch, prompt, kept):
    """다른 세션의 글이나 종료 알림은 같은 요청의 계속이고, 사용자가 함께 쓴 글이 있으면 새 요청이다."""
    # given
    resets = []
    monkeypatch.setattr(budget, "reset", lambda who, new_prompt=False: resets.append(new_prompt))
    # when
    hook.handle(event("UserPromptSubmit", prompt=prompt))
    # then
    assert resets == ([] if kept else [True])
