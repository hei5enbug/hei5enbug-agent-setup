"""The Bash PreToolUse dispatcher runs public boundary, required checks, Orca placement and Orca send checks together.

The logic tests drive `run_checks` with seeded fake checks. The equivalence tests run each real check alone and the
dispatcher on the same input and compare the decision the host would take from the separate hooks with the decision
of the dispatcher.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = REPO_ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))
import bash_pretool_checks as dispatcher  # noqa: E402
import hook_runtime  # noqa: E402

PUBLIC_REPO = "demo-owner/demo-public"
HOME_PATH = "/home/" + "jdoe" + "/project"
ORDER = ("public_boundary_hook.py", "required_checks_hook.py", "orca_placement_hook.py", "orca_send_guard.py")
BASH_EVENT = "PreToolUse"


def event_bytes(command: str, cwd: str | None = None) -> bytes:
    event = {"hook_event_name": BASH_EVENT, "tool_name": "Bash", "tool_input": {"command": command}}
    if cwd is not None:
        event["cwd"] = cwd
    return json.dumps(event).encode()


@pytest.fixture
def fakes(tmp_path, monkeypatch):
    """Fake check modules that record their calls in `log.calls`; each is written from a body of `main`."""
    folder = tmp_path / "fakes"
    folder.mkdir()
    (folder / "fake_log.py").write_text("calls = []\n", encoding="utf-8")
    monkeypatch.syspath_prepend(str(folder))
    sys.modules.pop("fake_log", None)
    made = []

    def make(name: str, body: str) -> str:
        source = "import sys, time, json\nimport fake_log\n\ndef main():\n    fake_log.calls.append(NAME)\n"
        source = source.replace("NAME", repr(name)) + textwrap.indent(textwrap.dedent(body), "    ") + "\n"
        (folder / f"{name}.py").write_text(source, encoding="utf-8")
        made.append(name)
        return name

    yield make
    for name in (*made, "fake_log"):
        sys.modules.pop(name, None)


def calls() -> list[str]:
    import fake_log

    return fake_log.calls


def fake_check(script: str, module: str, limit: float | None = None, needs: tuple[str, ...] = ()):
    return dispatcher.Check(script, module, needs=needs, limit=limit)


def test_출력_없이_통과하는_검사들은_모두_실행되고_출력도_종료_상태도_없다(fakes):
    # given
    checks = tuple(fake_check(script, fakes(f"pass_{index}", "return 0")) for index, script in enumerate(ORDER))
    # when
    stdout, stderr, code = dispatcher.run_checks(event_bytes("ls /tmp/work"), checks, start=hook_runtime.time.time())
    # then
    assert (stdout, stderr, code) == ("", "", 0)
    assert calls() == ["pass_0", "pass_1", "pass_2", "pass_3"]


def test_종료_상태_2로_막은_검사는_이름과_함께_반환되고_뒤_검사는_실행되지_않는다(fakes):
    # given
    first = fakes("deny_exit", 'print("finding at command:1", file=sys.stderr)\nreturn 2')
    later = [fakes("later_a", "return 0"), fakes("later_b", "return 0")]
    checks = (fake_check(ORDER[0], first), fake_check(ORDER[1], later[0]), fake_check(ORDER[2], later[1]))
    # when
    stdout, stderr, code = dispatcher.run_checks(event_bytes("git push"), checks, start=hook_runtime.time.time())
    # then
    assert code == 2 and stdout == ""
    assert ORDER[0] in stderr and "finding at command:1" in stderr
    assert calls() == ["deny_exit"]


def test_결정_형식으로_막은_검사는_앞_검사의_맥락과_함께_반환되고_뒤_검사는_실행되지_않는다(fakes):
    # given
    context = fakes("context", 'print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", '
                               '"additionalContext": "remember"}}))\nreturn 0')
    deny = fakes("deny_json", 'print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", '
                              '"permissionDecision": "deny", "permissionDecisionReason": "no top level"}}))\nreturn 0')
    later = fakes("later", "return 0")
    checks = (fake_check(ORDER[0], fakes("first", "return 0")), fake_check(ORDER[1], context),
              fake_check(ORDER[2], deny), fake_check("agent_guard.py", later))
    # when
    stdout, stderr, code = dispatcher.run_checks(event_bytes("orca x"), checks, start=hook_runtime.time.time())
    # then
    output = json.loads(stdout)["hookSpecificOutput"]
    assert (code, stderr) == (0, "")
    assert output["permissionDecision"] == "deny" and ORDER[2] in output["permissionDecisionReason"]
    assert "no top level" in output["permissionDecisionReason"] and output["additionalContext"] == "remember"
    assert calls() == ["first", "context", "deny_json"]


@pytest.mark.parametrize("script", ORDER)
def test_예산을_넘긴_검사는_이름과_그_검사의_기존_시간_초과_결과로_보고되고_나머지_검사는_계속_실행된다(fakes, script):
    # given
    slow = fakes("slow", "time.sleep(30)\nreturn 0")
    checks = [fake_check(name, fakes(f"quick_{index}", "return 0")) for index, name in enumerate(ORDER)]
    position = ORDER.index(script)
    checks[position] = fake_check(script, slow, limit=0.3)
    alone = hook_runtime.timeout_result(script, BASH_EVENT, 0.3)
    # when
    stdout, stderr, code = dispatcher.run_checks(event_bytes("ls"), tuple(checks), start=hook_runtime.time.time())
    # then
    ran = [name for name in calls()]
    denied = alone[2] == 2 or bool(alone[0])
    assert ran == [f"quick_{index}" for index in range(position)] + ["slow"] + (
        [] if denied else [f"quick_{index}" for index in range(position + 1, len(ORDER))])
    if denied:
        assert hook_runtime.title_of(script) in stdout + stderr and script in stdout + stderr
        assert "machine is busy" in stdout + stderr
        assert (code == 2) == (alone[2] == 2)
    else:
        assert (stdout, stderr, code) == ("", "", 0)


def test_내부_오류를_낸_검사는_이름으로_알리되_막지_않고_뒤_검사는_실행된다(fakes):
    # given
    broken = fakes("broken", "raise RuntimeError('detail')")
    after = fakes("after", "return 0")
    checks = (fake_check(ORDER[0], broken), fake_check(ORDER[1], after))
    # when
    stdout, stderr, code = dispatcher.run_checks(event_bytes("ls"), checks, start=hook_runtime.time.time())
    # then
    output = json.loads(stdout)
    assert (code, stderr) == (0, "")
    assert "hookSpecificOutput" not in output
    assert "public boundary hook" in output["systemMessage"] and "RuntimeError" in output["systemMessage"]
    assert "detail" not in output["systemMessage"]
    assert calls() == ["broken", "after"]


@pytest.mark.parametrize(("outcome", "failure"), [
    pytest.param("raise RuntimeError('detail')", "could not check", id="증거 검사 내부 오류가 푸시를 막는다"),
    pytest.param("time.sleep(30)", "ran out of time", id="증거 검사 시간 초과가 푸시를 막는다"),
    pytest.param("return 0", None, id="제시간에 마친 증거 검사는 통과한다"),
])
def test_push_evidence_failure_denies_tool_call(fakes, outcome, failure):
    """푸시 증거 검사에 실패하면 도구 호출을 거부하고 성공하면 남은 검사를 실행한다."""
    # given
    evidence = fakes("evidence", outcome)
    after = fakes("later", "return 0")
    checks = (fake_check(ORDER[1], evidence, limit=0.3), fake_check(ORDER[2], after))

    # when
    stdout, stderr, code = dispatcher.run_checks(event_bytes("git push origin main"), checks,
                                                start=hook_runtime.time.time())

    # then
    assert (code, stderr) == (0, "")
    if failure:
        output = json.loads(stdout)["hookSpecificOutput"]
        assert output["permissionDecision"] == "deny"
        reason = output["permissionDecisionReason"]
        assert ORDER[1] in reason and failure in reason and "\n" not in reason
        assert "required_checks.py run --" in reason and "retry the push" in reason
        assert "detail" not in reason and calls() == ["evidence"]
    else:
        assert stdout == "" and calls() == ["evidence", "later"]


def test_입력에_필요한_낱말이_없으면_그_검사는_불러오지도_않는다(fakes):
    # given
    skipped = fakes("skipped", "return 0")
    ran = fakes("ran", "return 0")
    checks = (fake_check(ORDER[2], skipped, needs=("orca", "EnterWorktree")), fake_check(ORDER[1], ran))
    # when
    dispatcher.run_checks(event_bytes("ls /tmp/work"), checks, start=hook_runtime.time.time())
    # then
    assert calls() == ["ran"] and "skipped" not in sys.modules


def test_합친_등록은_40초를_유지하고_검사_예산의_합은_그_안에_든다():
    # given
    registered = json.loads((REPO_ROOT / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"]["PreToolUse"]
    # when
    entry = [handler for group in registered for handler in group["hooks"]
             if "bash_pretool_checks.py" in handler["command"]]
    # then
    assert [handler["timeout"] for handler in entry] == [40]
    assert hook_runtime.DECLARED_TIMEOUTS[("bash_pretool_checks.py", BASH_EVENT)] == 40
    assert sum(check.budget() for check in dispatcher.CHECKS) < 40
    assert [check.script for check in dispatcher.CHECKS] == [
        *ORDER, "herdr_send_guard.py", "detached_command_hook.py", "reserved_cli_model.py", "orca_status_hook.py", "clarification_guard.py",
    ]


class Sandbox:
    """A copy of the plugin that declares one public repository, with a session repository outside it."""

    def __init__(self, base: Path) -> None:
        self.base = base
        self.root = base / "own"
        shutil.copytree(SCRIPTS, self.root / "scripts", ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copytree(REPO_ROOT / ".githooks", self.root / ".githooks", ignore=shutil.ignore_patterns("__pycache__"))
        (self.root / "issue-target.json").write_text(json.dumps(
            {"version": 1, "tracker": {"kind": "github", "location": PUBLIC_REPO}, "public": True}), encoding="utf-8")
        self.session = base / "work" / "demo-a"
        self.session.mkdir(parents=True)
        for command in (["git", "init", "-q", "-b", "main"],
                        ["git", "remote", "add", "origin", "https://github.com/demo-owner/demo-a.git"]):
            subprocess.run(command, cwd=self.session, check=True, capture_output=True)
        self.env = {
            **{key: value for key, value in os.environ.items()
               if not key.startswith(("GIT_", "HEI5ENBUG_", "CLAUDE_", "CODEX_", "ORCA_"))},
            "HOME": str(base / "home"), "XDG_STATE_HOME": str(base / "state"),
            "CLAUDE_CONFIG_DIR": str(base / "claude"), "CODEX_HOME": str(base / "codex"),
            "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
            "HEI5ENBUG_AVAILABLE_MEMORY_MB_FOR_TESTS": "100000",
        }

    def run(self, script: str, command: str, **extra: str) -> tuple[str, str, int]:
        payload = event_bytes(command, str(self.session)).decode()
        result = subprocess.run([sys.executable, str(self.root / "scripts" / script)], input=payload, text=True,
                                capture_output=True, cwd=self.base, env={**self.env, **extra}, timeout=60)
        return result.stdout, result.stderr, result.returncode


@pytest.fixture
def sandbox(tmp_path):
    return Sandbox(tmp_path)


RESERVED_CLAUDE = 'claude -p --model claude-fable-5-2 "classify demo-a"'
NO_MODEL_PROMPT = "Classify demo-a."


def reserved_prompt(host, text):
    if host == "claude":
        return {"type": "user", "message": {"role": "user", "content": text}}
    return codex_item("message", role="user", content=[{"type": "input_text", "text": text}])


def codex_item(kind, **fields):
    return {"type": "response_item", "payload": {"type": kind, **fields}}


def reserved_dialog(host, answer, question="Use claude-fable-5-2 once for the quoted estimate?", call_id="call-1"):
    item = {
        "question": question,
        "options": [{"label": "Use claude-fable-5-2"}, {"label": "Use Sonnet"}],
    }
    if host == "claude":
        call = {"type": "tool_use", "id": call_id, "name": "AskUserQuestion", "input": {"questions": [item]}}
        result = {"type": "tool_result", "tool_use_id": call_id, "content": "The user answered."}
        return (
            {"type": "assistant", "message": {"role": "assistant", "content": [call]}},
            {"type": "user", "message": {"role": "user", "content": [result]},
             "toolUseResult": {"questions": [item], "answers": {question: answer}}},
        )
    item["id"] = "choose_model"
    return (
        codex_item("function_call", call_id=call_id, name="request_user_input", arguments=json.dumps({"questions": [item]})),
        codex_item("function_call_output", call_id=call_id,
                   output=json.dumps({"answers": {item["id"]: {"answers": [answer]}}})),
    )


@pytest.fixture(params=("claude", "codex"))
def registered_bash(sandbox, request):
    host = request.param
    files = ["./hooks/hooks.json"]
    if host == "codex":
        manifest = json.loads((REPO_ROOT / ".codex-plugin" / "plugin.json").read_text(encoding="utf-8"))
        files = manifest["hooks"]
    [(command, timeout)] = [
        (handler["command"], handler["timeout"])
        for path in files
        for group in json.loads((REPO_ROOT / path).read_text(encoding="utf-8"))["hooks"].get(BASH_EVENT, [])
        if group.get("matcher") == "^Bash$" and re.fullmatch(group["matcher"], "Bash")
        for handler in group["hooks"]
    ]

    def run(command_text, entries):
        transcript = sandbox.base / "session.jsonl"
        transcript.write_text("\n".join(map(json.dumps, entries)) + "\n", encoding="utf-8")
        tool_input = {"command": command_text}
        if host == "claude":
            tool_input.update(description="Check a demo command", run_in_background=False)
        else:
            tool_input.update(workdir=str(sandbox.session), yield_time_ms=1000)
        event = {
            "session_id": "demo-session", "transcript_path": str(transcript), "cwd": str(sandbox.session),
            "permission_mode": "default", "hook_event_name": BASH_EVENT, "tool_name": "Bash",
            "tool_use_id": "demo-call", "tool_input": tool_input,
        }
        if host == "codex":
            event.update(turn_id="demo-turn", model="gpt-6-luna")
        payload = json.dumps(event)
        env = {**sandbox.env, "CLAUDE_PLUGIN_ROOT": str(sandbox.root), "CODEX_PLUGIN_ROOT": str(sandbox.root)}
        result = subprocess.run(["sh", "-c", command], input=payload, text=True, env=env,
                                cwd=sandbox.session, capture_output=True, timeout=timeout, check=True)
        return dispatcher_decision((result.stdout, result.stderr, result.returncode))["denied"]

    return host, run


def test_등록된_배시_훅은_승인_없이_직접_Fable을_실행하면_차단하고_가능한_경로를_안내한다(registered_bash):
    """모델을 지정하지 않은 사용자 프롬프트가 있으면 Fable 실행에 필요한 승인과 작업별 경로를 안내한다."""
    # Given
    host, run = registered_bash
    # When
    reasons = run(RESERVED_CLAUDE, [reserved_prompt(host, NO_MODEL_PROMPT)])
    # Then
    assert len(reasons) == 1, f"the registered Bash hook let the direct launch pass: {reasons}"
    assert all(word in reasons[0] for word in (
        "claude-fable-5-2", "role_runner.py researcher", "scout", "aside-browser-tasks", "advisor",
        "AskUserQuestion", "request_user_input", "number of runs", "expected cost",
    ))


@pytest.mark.parametrize("command", [
    'sh -c \'claude -p --model fable "x"\'', 'bash -lc \'claude -p --model=fable x\'',
    "env FOO=1 claude --model claude-fable-5-2 -p x", "exec claude --model claude-fable-5-2 -p x",
    "time command nohup claude --model fable -p x", "echo $(claude -p --model claude-fable-5-2 x)",
    'echo "$(claude -p --model claude-fable-5-2 x)"',
    "cat <<EOF\n$(claude -p --model claude-fable-5-2 x)\nEOF",
    "cat <<EOF | wc -c\n$(claude -p --model fable x)\nEOF",
    'codex exec -m gpt-6.2-astra "x"', 'codex exec -c model="gpt-6.2-astra" "x"',
    'codex exec --config model=gpt-6.2-astra "x"',
])
def test_등록된_배시_훅은_래퍼와_명령_치환과_Codex_모델_옵션에서도_승인을_요구한다(registered_bash, command):
    """래퍼와 셸 치환으로 실행하거나 Codex 옵션으로 모델을 정해도 승인 없이 예약 모델을 실행할 수 없다."""
    # Given
    host, run = registered_bash
    # When
    reasons = run(command, [reserved_prompt(host, NO_MODEL_PROMPT)])
    # Then
    assert len(reasons) == 1
    assert "expected cost" in reasons[0]


@pytest.mark.parametrize("command", [
    "rg claude-fable-5-2 /tmp/work", 'echo "--model claude-fable-5-2"',
    "true # claude -p --model claude-fable-5-2", "true # $(claude -p --model fable x)",
    "cat <<'EOF'\nclaude -p --model claude-fable-5-2\n$(claude -p --model fable x)\nEOF",
    "cat <<\\EOF\n$(claude -p --model fable x)\nEOF",
    "cat <<'EOF' | wc -c\nclaude -p --model fable x\n$(claude -p --model fable x)\nEOF",
    "cat <<EOF > /tmp/work/notes\nclaude -p --model claude-fable-5-2\nEOF",
    "some-tool -- --model claude-fable-5-2", "claude -p -- --model claude-fable-5-2",
    'claude -p "x"', 'claude -p --model claude-sonnet-5-5 "x"', 'codex exec -m gpt-6-luna "x"',
    "python3 scripts/role_runner.py advisor --host claude --model claude-fable-5-2 --effort high "
    "--user-requested --assignment /tmp/work/a.md --result /tmp/work/r.md",
])
def test_등록된_배시_훅은_예약_모델을_사용하지_않는_명령을_통과시킨다(registered_bash, command):
    """모델 이름을 데이터로 쓰는 명령과 예약 모델 없이 실행하는 명령, 플러그인 역할 실행기를 통과시킨다."""
    # Given
    host, run = registered_bash
    # When
    reasons = run(command, [reserved_prompt(host, NO_MODEL_PROMPT)])
    # Then
    assert not reasons


@pytest.mark.parametrize(("prompt", "allowed"), [
    ("run this once on Fable", True), ("do not use Fable for this", False),
    ("Fable is not approved for this.", False), ("Fable은 사용하지 마세요.", False),
    ("Do not use Sonnet. Run this once on Fable.", True),
])
def test_최신_프롬프트는_같은_문장에서_모델_사용을_부정하지_않아야_승인으로_인정한다(registered_bash, prompt, allowed):
    """최신 프롬프트가 Fable을 지정하면 통과하고, 같은 문장에서 Fable 사용을 부정하면 그 문장을 보이며 승인을 다시 요청한다."""
    # Given
    host, run = registered_bash
    # When
    reasons = run(RESERVED_CLAUDE, [reserved_prompt(host, prompt)])
    # Then
    assert not reasons if allowed else reasons and "expected cost" in reasons[0] and f'"{prompt}"' in reasons[0]


@pytest.mark.parametrize(("answer", "question", "later_prompt", "allowed"), [
    ("Use claude-fable-5-2", "Use claude-fable-5-2 once?", None, True),
    ("yes", "Use claude-fable-5-2 once?", None, True),
    ("yes, use claude-fable-5-2", "Use claude-fable-5-2 once?", None, True),
    ("Use Sonnet", "Use claude-fable-5-2 once?", None, False),
    ("yes, use claude-fable-5-2", "Use claude-fable-5-2 once?", "Classify demo-b.", True),
    ("yes, use claude-fable-5-2", "Which task should run?", None, True),
    ("No, do not use claude-fable-5-2", "Use claude-fable-5-2 once?", None, False),
    ("No", "Use claude-fable-5-2 once?", None, False),
])
def test_질문_창에서_모델을_명시한_답변이_실행을_승인하면_통과한다(
    registered_bash, answer, question, later_prompt, allowed,
):
    """모델을 지정한 질문의 선택지나 자유 입력 답변이 승인하면 이후 프롬프트가 있어도 통과한다."""
    # Given
    host, run = registered_bash
    entries = [reserved_prompt(host, NO_MODEL_PROMPT), *reserved_dialog(host, answer, question)]
    if later_prompt:
        entries.append(reserved_prompt(host, later_prompt))
    # When
    reasons = run(RESERVED_CLAUDE, entries)
    # Then
    assert not reasons if allowed else reasons and "expected cost" in reasons[0]


def test_질문_창에서_나중에_다른_모델을_고르면_이전_승인을_적용하지_않는다(registered_bash):
    """나중에 다른 모델을 고른 답변은 같은 프롬프트 아래에서 받은 Fable 승인을 대체한다."""
    # Given
    host, run = registered_bash
    entries = [reserved_prompt(host, NO_MODEL_PROMPT), *reserved_dialog(host, "Use claude-fable-5-2"),
               *reserved_dialog(host, "Use Sonnet", call_id="call-2")]
    # When
    reasons = run(RESERVED_CLAUDE, entries)
    # Then
    assert reasons and "expected cost" in reasons[0]


@pytest.mark.parametrize("registered_bash", ["codex"], indirect=True)
@pytest.mark.parametrize(("answer", "source", "later_prompt", "allowed"), [
    ("Yes, use claude-fable-5-2", "retained_context", None, True),
    ("No, do not use claude-fable-5-2", "retained_context", None, False),
    ("Yes, use claude-fable-5-2", "response_item", None, False),
    ("Yes, use claude-fable-5-2", "retained_context", "before answer", False),
    ("Yes, use claude-fable-5-2", "retained_context", "after answer", True),
])
def test_확인된_exec_대화에서_명시적으로_승인한_모델의_실행을_허용한다(
    registered_bash, answer, source, later_prompt, allowed,
):
    """Codex에서 확인된 답이 최신 프롬프트의 모델 실행을 명시적으로 승인하면 실행을 허용한다."""
    # Given
    host, run = registered_bash
    question = "Use claude-fable-5-2 once for the quoted estimate?"
    wrapped = codex_item("custom_tool_call", call_id="call_dialog", name="exec",
                         input="text(await tools.message_user__request_user_input(question));")
    receipt = {"type": source, "payload": {
        "type": "verified_answer", "turn_id": "demo-turn", "call_id": "exec-demo-question",
        "questions": [{"question": question, "answer": answer}], "acceptance_order": 2,
    }}
    first = reserved_prompt(host, NO_MODEL_PROMPT)
    first["payload"]["internal_chat_message_metadata_passthrough"] = {"turn_id": "demo-turn"}
    second = reserved_prompt(host, "Classify demo-b.")
    second["payload"]["internal_chat_message_metadata_passthrough"] = {"turn_id": "new-turn"}
    entries = [first, wrapped, *([second] if later_prompt == "before answer" else []), receipt]
    if later_prompt == "after answer":
        entries.append(second)

    # When
    reasons = run(RESERVED_CLAUDE, entries)

    # Then
    assert not reasons if allowed else reasons and "expected cost" in reasons[0]


def issue(body: str) -> str:
    return f'gh issue create --repo {PUBLIC_REPO} --title t --body "{body}"'


def host_decision(answers: list[tuple[str, tuple[str, str, int]]]) -> dict:
    """What the host decides from the separate hooks: a deny from any, and the context and messages of the rest."""
    denied, contexts, messages = [], [], []
    for script, (stdout, stderr, code) in answers:
        if code == 2:
            denied.append(script)
            continue
        try:
            output = json.loads(stdout) if stdout.strip() else {}
        except ValueError:
            output = {}
        specific = output.get("hookSpecificOutput", {})
        if specific.get("permissionDecision") == "deny":
            denied.append(script)
        elif code == 0:
            contexts += [specific["additionalContext"]] if "additionalContext" in specific else []
            messages += [output["systemMessage"]] if "systemMessage" in output else []
    return {"denied": denied, "contexts": contexts, "messages": messages}


def dispatcher_decision(answer: tuple[str, str, int]) -> dict:
    stdout, stderr, code = answer
    if code == 2:
        return {"denied": [stderr], "contexts": "", "messages": "", "code": 2}
    output = json.loads(stdout) if stdout.strip() else {}
    specific = output.get("hookSpecificOutput", {})
    denied = [specific["permissionDecisionReason"]] if specific.get("permissionDecision") == "deny" else []
    contexts = specific.get("additionalContext", "")
    messages = output.get("systemMessage", "")
    return {"denied": denied, "contexts": contexts, "messages": messages, "code": code}


COMMANDS = [
    "ls /tmp/work",
    "echo orca",
    "git commit -m demo",
    "git push origin main",
    "git status && ls",
    issue("clean text"),
    issue(f"see {HOME_PATH}"),
    f"git push origin main && {issue(f'see {HOME_PATH}')}",
    "orca worktree create --repo path:/tmp/work/demo --name demo-b --no-parent",
    "git commit -m demo && orca worktree create --repo path:/tmp/work/demo --name demo-b --no-parent",
    f"{issue(f'see {HOME_PATH}')} && orca worktree create --repo path:/tmp/work/demo --name demo-b --no-parent",
    f"{issue('clean text')} && git push origin main",
    "orca orchestration worker-start --worktree new-top-level --agent claude",
    "cat <<'EOF'\norca worktree create --no-parent\nEOF",
    "echo $(orca worktree create --no-parent)",
    "orca worktree list --json",
]


@pytest.mark.parametrize("command", COMMANDS)
def test_합친_실행은_세_검사를_따로_돌린_것과_같은_거부와_허용과_맥락을_낸다(sandbox, command):
    # given
    separate = [(script, sandbox.run(script, command)) for script in ORDER]
    expected = host_decision(separate)
    # when
    actual = dispatcher_decision(sandbox.run("bash_pretool_checks.py", command))
    # then
    assert bool(actual["denied"]) == bool(expected["denied"])
    if expected["denied"]:
        first = expected["denied"][0]
        assert first in actual["denied"][0]
        alone = dict(separate)[first]
        reason = alone[1].strip() if alone[2] == 2 else json.loads(alone[0])["hookSpecificOutput"][
            "permissionDecisionReason"]
        assert reason in actual["denied"][0]
        if actual["code"] == 0:
            earlier = host_decision(separate[:ORDER.index(first)])
            assert actual["contexts"] == "\n".join(earlier["contexts"])
    else:
        assert actual["contexts"] == "\n".join(expected["contexts"])
        assert actual["messages"] == "\n".join(expected["messages"])
        assert actual["code"] == 0


def test_공개_저장소로_가는_쓰기에_시드한_경계_결과가_있으면_공개_경계_사유로_막고_세_검사_모두_통과하는_명령은_통과한다(sandbox):
    # given
    blocked = f"git commit -m demo && {issue(f'see {HOME_PATH}')}"
    # when
    denied = sandbox.run("bash_pretool_checks.py", blocked)
    passed = sandbox.run("bash_pretool_checks.py", "ls /tmp/work")
    # then
    assert denied[2] == 2 and "public_boundary_hook.py" in denied[1] and "public boundary: blocked" in denied[1]
    assert HOME_PATH not in denied[1] and "orca" not in denied[1].lower()
    assert passed == ("", "", 0)


def test_런처를_거친_합친_훅도_거부는_종료_상태_2와_통과는_빈_출력으로_끝난다(sandbox):
    # given
    launcher = sandbox.root / "scripts" / "hook_python.sh"
    def launch(command):
        result = subprocess.run(["sh", str(launcher), "bash_pretool_checks.py"],
                                input=event_bytes(command, str(sandbox.session)).decode(), text=True,
                                capture_output=True, cwd=sandbox.base, env=sandbox.env, timeout=60)
        return result.stdout, result.returncode
    # when
    denied = launch(issue(f"see {HOME_PATH}"))
    passed = launch("ls /tmp/work")
    # then
    assert denied[1] == 2 and passed == ("", 0)


def test_합친_훅은_오르카_터미널의_기록할_수_없는_워크트리_추가를_오르카_배치_검사로_막고_리터럴_단독_명령과_오르카_밖은_통과시킨다(sandbox):
    # given
    literal = "git -C /tmp/work/demo-a worktree add /tmp/work/demo-a-wt -b feature/ABC-1 origin/main"
    joined = "cd /tmp/work/demo-a && git worktree add /tmp/work/demo-a-wt -b feature/ABC-1 origin/main"
    detached = "git -C /tmp/work/demo-a worktree add --detach /tmp/work/scratch/wt HEAD"
    inside = {"ORCA_TERMINAL_HANDLE": "term_demo-a"}
    # when
    denied = dispatcher_decision(sandbox.run("bash_pretool_checks.py", joined, **inside))
    allowed = [sandbox.run("bash_pretool_checks.py", literal, **inside),
               sandbox.run("bash_pretool_checks.py", detached, **inside), sandbox.run("bash_pretool_checks.py", joined)]
    # then
    assert "orca_placement_hook.py" in denied["denied"][0]
    assert "one literal creation command" in denied["denied"][0]
    assert allowed == [("", "", 0), ("", "", 0), ("", "", 0)]


def test_엔터워크트리_입력은_합친_훅_없이_오르카_배치_훅_자신의_등록으로_거부된다(sandbox):
    # given
    event = json.dumps({"hook_event_name": BASH_EVENT, "tool_name": "EnterWorktree", "tool_input": {}})
    launcher = sandbox.root / "scripts" / "hook_python.sh"
    env = {**sandbox.env, "ORCA_TERMINAL_HANDLE": "term_demo-a"}
    # when
    result = subprocess.run(["sh", str(launcher), "orca_placement_hook.py"], input=event, text=True,
                            capture_output=True, cwd=sandbox.base, env=env, timeout=60)
    # then
    output = json.loads(result.stdout)["hookSpecificOutput"]
    assert result.returncode == 0 and output["permissionDecision"] == "deny"


@pytest.mark.parametrize(("prompt", "allowed"), [
    ("Fable", False), ("What is Fable?", False), ("Fable 써도 돼?", False),
    ("Fable 사용해 주세요", True), ("Astra 말고 Fable 써줘", True),
])
def test_직접_CLI는_사용을_명확히_요청한_모델만_실행한다(registered_bash, prompt, allowed):
    """이름이나 질문만으로 허용하지 않고 명확한 사용 요청만 허용한다."""
    # Given
    host, run = registered_bash
    # When
    reasons = run(RESERVED_CLAUDE, [reserved_prompt(host, prompt)])
    # Then
    assert bool(reasons) is not allowed
