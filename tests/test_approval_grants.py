"""Acceptance checks of issue 76 through the hook: a skill started in the main session grants its declared writes, a
subagent, a worker, or a session without the start cannot grant, a linked child uses the grant, and a plugin with no
declaration behaves as before. Plugins, hosts, and targets are fictional and every file lives in a temporary folder."""
import json
import os
import subprocess
import sys

import pytest

from test_approval_guard import (  # noqa: F401
    APPROVAL_ID, GUARD_PATH, PG_ID, REPO_ROOT, SCRIPTS, bash_event, decision_of, fake_bin, guard, make_project, query_event,
    reason_of, state,
)

import approval_state  # noqa: E402
import datagrip_guard  # noqa: E402
from approval_state_grants import entry_from_json, parent_link  # noqa: E402
from role_runner_child import parent_session as runner_parent_session  # noqa: E402

PLUGIN = "demo-plugin"
SKILL = "demo-run"
LABEL = f"{PLUGIN}:{SKILL}"
TYPED = {"type": "user", "message": {"role": "user", "content": (
    f"<command-message>{SKILL}</command-message>\n<command-name>/{PLUGIN}:{SKILL}</command-name>")}}
SKILL_CALL = {"type": "assistant", "message": {"role": "assistant", "content": [
    {"type": "tool_use", "id": "toolu_1", "name": "Skill", "input": {"skill": LABEL}}]}}
GRANT = f"python3 {GUARD_PATH} grant --skill {SKILL}"
ENTRIES = [
    {"command": "az repos pr update --status completed"},
    {"command": "git push -u origin <branch:feature/*>"},
    {"command": "git push --force origin <branch:feature/*>"},
    {"command": "kubectl rollout restart <workload> -n <ns:@grant> --context <ctx:@grant>",
     "never": {"ctx": ["prod-ctx"]}},
    {"command": "curl -X DELETE https://<host:api.dev.example.com>/<path>", "destructive": True},
    {"tool": "mcp__demo__demo_post_message", "arguments": {"channel": "C123"}},
]
PR_COMPLETE = "az repos pr update --id 1 --status completed --squash true"
PR_ABANDON = "az repos pr update --id 1 --status abandoned"
PUSH_FEATURE = "git push -u origin feature/ABC-9"


@pytest.fixture
def home(state, monkeypatch):
    monkeypatch.setenv("HOME", str(state / "home"))
    monkeypatch.setenv("CODEX_HOME", str(state / "codex-home"))
    monkeypatch.delenv("CLAUDECODE", raising=False)
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    return state


def plugin_root(base, plugin=PLUGIN, version="1.0.0"):
    return base / "claude-config" / "plugins" / "cache" / "example" / plugin / version


def declare(base, entries=None, *, plugin=PLUGIN, version="1.0.0", skill=SKILL, raw=None, install=True):
    root = plugin_root(base, plugin, version)
    root.mkdir(parents=True, exist_ok=True)
    body = raw if raw is not None else {"skills": {skill: {"entries": ENTRIES if entries is None else entries}}}
    (root / "approval-grants.json").write_text(json.dumps(body), encoding="utf-8")
    if install:
        register(base, plugin, version)
    return root


def register(base, plugin, version):
    path = base / "claude-config" / "plugins" / "installed_plugins.json"
    try:
        listed = json.loads(path.read_text())
    except (OSError, ValueError):
        listed = {"version": 2, "plugins": {}}
    listed["plugins"][f"{plugin}@example"] = [
        {"scope": "user", "installPath": str(plugin_root(base, plugin, version)), "version": version}]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(listed))


def transcript(base, *records):
    path = base / "transcript.jsonl"
    path.write_text("".join(json.dumps(record) + "\n" for record in records), encoding="utf-8")
    return path


def run(command, base, session="s1", name="PreToolUse", host="claude", **extra):
    return guard.handle(bash_event(command, name=name, session=session, cwd=base, **extra), host)


def granted(base, *records, command=GRANT, session="s1"):
    if not plugin_root(base).exists():
        declare(base)
    output = run(command, base, session, transcript_path=str(transcript(base, *(records or (TYPED,)))))
    assert decision_of(output) == "allow", reason_of(output)
    return output


def test_입력한_명령으로_시작한_스킬은_선언한_쓰기를_grant하고_보고서와_시각이_기록된다(home, fake_bin):
    # given
    declare(home)
    # when
    output = granted(home)
    # then
    record = approval_state.session_grants("claude", "s1")[LABEL]
    assert "5 entries kept, 1 ignored" in reason_of(output)
    assert record["skill"] == SKILL
    assert record["plugin"] == PLUGIN
    assert record["at"] > 0
    assert len(record["entries"]) == 5
    assert "Ignored entry 3" in record["report"]


def test_Skill_도구_호출도_스킬을_시작한_증거이다(home, fake_bin):
    # given
    declare(home)
    # when
    output = run(GRANT, home, transcript_path=str(transcript(home, SKILL_CALL)))
    # then
    assert decision_of(output) == "allow"


def test_완료_예시는_grant_뒤_묻지_않고_포기_명령은_평소처럼_묻는다(home, fake_bin):
    # given
    granted(home)
    # when
    completed = run(PR_COMPLETE, home)
    abandoned = run(PR_ABANDON, home)
    # then
    assert decision_of(completed) == "allow"
    assert LABEL in reason_of(completed)
    assert decision_of(abandoned) == "ask"


def test_푸시_예시는_feature_브랜치만_묻지_않고_main과_강제_푸시는_평소처럼_묻는다(home, fake_bin):
    # given
    granted(home)
    # when
    feature = run(PUSH_FEATURE, home)
    default_branch = run("git push -u origin main", home)
    forced = run("git push --force origin feature/ABC-9", home)
    # then
    assert decision_of(feature) == "allow"
    assert decision_of(default_branch) == "ask"
    assert decision_of(forced) == "ask"
    assert reason_of(forced).startswith("Asks every time")


def test_destructive를_적은_삭제는_나열한_호스트에서만_묻지_않고_매번_묻는_다른_호스트는_그대로다(home, fake_bin):
    # given
    granted(home)
    # when
    dev = run("curl -X DELETE https://api.dev.example.com/records/one", home)
    other = run("curl -X DELETE https://api.example.com/records/one", home)
    # then
    assert decision_of(dev) == "allow"
    assert decision_of(other) == "ask"
    assert reason_of(other).startswith("Asks every time")


def test_MCP_항목은_적은_채널의_호출만_묻지_않는다(home, fake_bin):
    # given
    granted(home)
    tool = "mcp__demo__demo_post_message"
    # when
    listed = guard.handle({"hook_event_name": "PreToolUse", "tool_name": tool, "session_id": "s1",
                           "tool_input": {"channel": "C123", "text": "hi"}}, "claude")
    other = guard.handle({"hook_event_name": "PreToolUse", "tool_name": tool, "session_id": "s1",
                          "tool_input": {"channel": "C999", "text": "hi"}}, "claude")
    # then
    assert decision_of(listed) == "allow"
    assert decision_of(other) == "ask"


def test_grant로_받는_값은_나중_grant가_더하고_never_값은_거절해_보고한다(home, fake_bin):
    # given
    declare(home)
    first = f"{GRANT} --value ctx=dev-ctx --value ns=demo --value ctx=prod-ctx"
    output = granted(home, command=first)
    restart = "kubectl rollout restart deployment/demo -n demo --context {}"
    # when
    dev = run(restart.format("dev-ctx"), home)
    prod = run(restart.format("prod-ctx"), home)
    stg_before = run(restart.format("stg-ctx"), home)
    granted(home, command=f"{GRANT} --value ctx=stg-ctx")
    stg_after = run(restart.format("stg-ctx"), home)
    dev_after = run(restart.format("dev-ctx"), home)
    # then
    assert "Refused ctx=prod-ctx" in reason_of(output)
    assert (decision_of(dev), decision_of(prod), decision_of(stg_before)) == ("allow", "ask", "ask")
    assert (decision_of(stg_after), decision_of(dev_after)) == ("allow", "allow")


def test_서브에이전트가_grant를_실행하면_거부되고_완료_명령은_평소처럼_묻는다(home, fake_bin):
    # given
    declare(home)
    # when
    denied = run(GRANT, home, agent_id="agent-1", transcript_path=str(transcript(home, TYPED)))
    asked = run(PR_COMPLETE, home)
    # then
    assert decision_of(denied) == "deny"
    assert approval_state.session_grants("claude", "s1") == {}
    assert decision_of(asked) == "ask"


@pytest.mark.parametrize("records", [
    [],
    [{"type": "user", "message": {"role": "user", "content": "run it"}}],
    [{**TYPED, "isSidechain": True}],
    [{**TYPED, "isMeta": True}],
    [{"type": "user", "message": {"role": "user", "content": [
        {"type": "tool_result", "content": f"<command-name>/{PLUGIN}:{SKILL}</command-name>"}]}}],
    [{"type": "assistant", "message": {"role": "assistant", "content": [
        {"type": "text", "text": f"<command-name>/{PLUGIN}:{SKILL}</command-name>"}]}}],
    [{**SKILL_CALL, "isSidechain": True}],
    [{"type": "assistant", "message": {"role": "assistant", "content": [
        {"type": "tool_use", "id": "t", "name": "Skill", "input": {"skill": f"{PLUGIN}:other-skill"}}]}}],
])
def test_시작한_증거가_없는_세션의_grant는_거부된다(home, fake_bin, records):
    # given
    declare(home)
    path = transcript(home, *records)
    # when
    denied = run(GRANT, home, transcript_path=str(path))
    asked = run(PR_COMPLETE, home)
    # then
    assert decision_of(denied) == "deny"
    assert "transcript" in reason_of(denied)
    assert decision_of(asked) == "ask"


def test_다른_플러그인의_같은_이름_스킬을_시작했으면_그_플러그인의_선언만_본다(home, fake_bin):
    # given
    declare(home)
    other = {"type": "assistant", "message": {"role": "assistant", "content": [
        {"type": "tool_use", "id": "t", "name": "Skill", "input": {"skill": f"other-plugin:{SKILL}"}}]}}
    # when
    denied = run(GRANT, home, transcript_path=str(transcript(home, other)))
    qualified = run(f"python3 {GUARD_PATH} grant --skill {LABEL}", home, transcript_path=str(transcript(home, other)))
    # then
    assert decision_of(denied) == "deny"
    assert decision_of(qualified) == "deny"
    assert approval_state.session_grants("claude", "s1") == {}


def test_transcript_경로가_없거나_읽을_수_없으면_grant는_거부된다(home, fake_bin):
    # given
    declare(home)
    # when
    missing = run(GRANT, home)
    unreadable = run(GRANT, home, transcript_path=str(home / "none.jsonl"))
    # then
    assert (decision_of(missing), decision_of(unreadable)) == ("deny", "deny")


def test_워커나_자식_세션과_Codex의_grant는_거부된다(home, fake_bin, monkeypatch):
    # given
    declare(home)
    path = str(transcript(home, TYPED))
    # when
    codex = run(GRANT, home, host="codex", transcript_path=path)
    monkeypatch.setenv("HEI5ENBUG_PARENT_SESSION", "claude:main")
    child = run(GRANT, home, session="child", transcript_path=path)
    # then
    assert (decision_of(codex), decision_of(child)) == ("deny", "deny")
    assert approval_state.session_grants("claude", "child") == {}


def test_링크로_시작한_자식은_부모의_grant를_쓰고_링크_없는_자식은_평소처럼_묻는다(home, fake_bin, monkeypatch):
    # given
    granted(home, session="main")
    # when
    unlinked = run(PUSH_FEATURE, home, session="child")
    monkeypatch.setenv("HEI5ENBUG_PARENT_SESSION", "claude:main")
    linked = run(PUSH_FEATURE, home, session="child")
    other = run("git push -u origin main", home, session="child")
    # then
    assert decision_of(unlinked) == "ask"
    assert decision_of(linked) == "allow"
    assert decision_of(other) == "deny"


def test_선언이_없으면_모든_쓰기가_예전처럼_묻고_grant는_거부된다(home, fake_bin):
    # given
    path = str(transcript(home, TYPED))
    # when
    denied = run(GRANT, home, transcript_path=path)
    writes = [run(command, home) for command in (PR_COMPLETE, PUSH_FEATURE, "curl -X DELETE https://api.dev.example.com/x")]
    # then
    assert decision_of(denied) == "deny"
    assert "approval-grants.json" in reason_of(denied)
    assert [decision_of(output) for output in writes] == ["ask", "ask", "ask"]


def test_호출_기록은_승인의_출처로_스킬을_적는다(home, fake_bin):
    # given
    granted(home)
    # when
    run(PR_COMPLETE, home, tool_use_id="toolu_call")
    run(PR_ABANDON, home, tool_use_id="toolu_other")
    # then
    calls = {call["id"]: call for call in json.loads(approval_state.risk_path("claude", "s1").read_text())["calls"]}
    assert SKILL in calls["toolu_call"]["source"]
    assert "source" not in calls["toolu_other"]


def test_grant로_승인된_호출은_세션_쓰기_승인을_남기지_않는다(home, fake_bin):
    # given
    granted(home)
    run(PR_COMPLETE, home, tool_use_id="toolu_call")
    run(PR_COMPLETE, home, name="PostToolUse", tool_use_id="toolu_call")
    # when
    other = run("az vm start -g rg --subscription sub", home)
    # then
    assert decision_of(other) == "ask"
    assert "write:session" not in approval_state.approved_keys("claude", "s1")


@pytest.mark.parametrize("body", [
    "not json",
    {"skills": []},
    {"skills": {SKILL: {"entries": []}}, "extra": 1},
    {"skills": {SKILL: {"entries": "x"}}},
    {"skills": {SKILL: {"entries": [], "extra": 1}}},
])
def test_형식이_틀린_선언_파일은_통째로_거부된다(home, fake_bin, body):
    # given
    root = declare(home, raw={})
    (root / "approval-grants.json").write_text(body if isinstance(body, str) else json.dumps(body), encoding="utf-8")
    # when
    denied = run(GRANT, home, transcript_path=str(transcript(home, TYPED)))
    # then
    assert decision_of(denied) == "deny"
    assert "approval-grants.json" in reason_of(denied)


@pytest.mark.parametrize("entry", [
    {"command": "az repos pr update --status completed", "unknown": 1},
    {"command": "az x", "tool": "mcp__a__b"},
    {"tool": "demo_post_message", "arguments": {}},
    {"command": "az x", "arguments": {}},
    {"command": "az x", "destructive": "yes"},
    {"command": "az x", "extra_options": "no"},
    {"tool": "mcp__a__b", "arguments": {}, "extra_options": False},
    {"command": "az x", "never": {"ctx": "prod-ctx"}},
    "az repos pr update",
])
def test_잘못된_모양의_항목은_거부된다(entry):
    # given
    # when
    # then
    with pytest.raises(ValueError):
        entry_from_json(LABEL, entry)


def test_선언이_잘못된_항목만_무시하고_나머지는_유지한다(home, fake_bin):
    # given
    declare(home, [{"command": "az repos pr update --status completed", "bogus": 1}, ENTRIES[1]])
    # when
    output = run(GRANT, home, transcript_path=str(transcript(home, TYPED)))
    # then
    assert decision_of(output) == "allow"
    assert "1 entries kept, 1 ignored" in reason_of(output)
    assert decision_of(run(PR_COMPLETE, home)) == "ask"
    assert decision_of(run(PUSH_FEATURE, home)) == "allow"


def test_플러그인_캐시_밖의_선언_파일은_찾지_않는다(home, fake_bin):
    # given
    outside = home / "work" / "demo-plugin"
    outside.mkdir(parents=True)
    (outside / "approval-grants.json").write_text(json.dumps({"skills": {SKILL: {"entries": ENTRIES}}}))
    # when
    denied = run(GRANT, home, transcript_path=str(transcript(home, TYPED)))
    # then
    assert decision_of(denied) == "deny"


def test_캐시_밖을_가리키는_링크의_선언_파일은_쓰지_않는다(home, fake_bin):
    # given
    outside = home / "work" / "demo-plugin"
    outside.mkdir(parents=True)
    (outside / "approval-grants.json").write_text(json.dumps({"skills": {SKILL: {"entries": ENTRIES}}}))
    link = plugin_root(home)
    link.parent.mkdir(parents=True)
    link.symlink_to(outside)
    # when
    denied = run(GRANT, home, transcript_path=str(transcript(home, TYPED)))
    # then
    assert decision_of(denied) == "deny"


def test_같은_스킬을_선언한_플러그인이_둘이면_이름만으로는_거부하고_plugin_접두어로_고른다(home, fake_bin):
    # given
    declare(home)
    declare(home, [ENTRIES[1]], plugin="other-plugin")
    typed_bare = {"type": "user", "message": {"role": "user", "content": f"<command-name>/{SKILL}</command-name>"}}
    path = str(transcript(home, typed_bare))
    # when
    ambiguous = run(GRANT, home, transcript_path=path)
    qualified = run(f"python3 {GUARD_PATH} grant --skill {LABEL}", home, transcript_path=path)
    # then
    assert decision_of(ambiguous) == "deny"
    assert decision_of(qualified) == "allow"
    assert len(approval_state.session_grants("claude", "s1")[LABEL]["entries"]) == 5


def test_설치_기록에_없는_캐시의_선언은_쓰지_않는다(home, fake_bin):
    # given
    declare(home, install=False)
    # when
    denied = run(GRANT, home, transcript_path=str(transcript(home, TYPED)))
    # then
    assert decision_of(denied) == "deny"


def test_Codex_캐시의_선언은_Claude_grant에_쓰지_않는다(home, fake_bin):
    # given
    declare(home, [ENTRIES[0]], version="1.0.0")
    codex_root = home / "codex-home" / "plugins" / "cache" / "example" / PLUGIN / "2.0.0"
    codex_root.mkdir(parents=True)
    (codex_root / "approval-grants.json").write_text(json.dumps({"skills": {SKILL: {"entries": [ENTRIES[1]]}}}))
    (home / "codex-home" / "plugins" / "installed_plugins.json").write_text(json.dumps({"version": 2, "plugins": {
        f"{PLUGIN}@example": [{"scope": "user", "installPath": str(codex_root), "version": "2.0.0"}]}}))
    # when
    granted(home)
    # then
    assert [entry.get("command") for entry in approval_state.session_grants("claude", "s1")[LABEL]["entries"]] == [
        ENTRIES[0]["command"]]


def list_installed(base, version, plugin=PLUGIN):
    register(base, plugin, version)


def test_installed_plugins가_가리키는_버전의_선언을_쓰고_더_새로운_캐시는_쓰지_않는다(home, fake_bin):
    # given
    declare(home, [ENTRIES[0]], version="1.0.0")
    declare(home, [ENTRIES[1]], version="2.0.0")
    list_installed(home, "1.0.0")
    # when
    granted(home)
    # then
    assert [entry.get("command") for entry in approval_state.session_grants("claude", "s1")[LABEL]["entries"]] == [
        ENTRIES[0]["command"]]


def test_installed_plugins가_가리키는_버전에_선언이_없으면_더_새로운_캐시로_돌아가지_않는다(home, fake_bin):
    # given
    declare(home, [ENTRIES[0]], version="2.0.0")
    plugin_root(home, version="1.0.0").mkdir(parents=True)
    list_installed(home, "1.0.0")
    # when
    denied = run(GRANT, home, transcript_path=str(transcript(home, TYPED)))
    # then
    assert decision_of(denied) == "deny"
    assert "approval-grants.json" in reason_of(denied)


@pytest.mark.parametrize("body", ["not json", '{"plugins": []}', '{"plugins": {"demo-plugin@example": "x"}}'])
def test_installed_plugins가_없거나_읽을_수_없거나_플러그인을_적지_않으면_선언이_없다(home, fake_bin, body):
    # given
    declare(home, [ENTRIES[0]], version="1.0.0")
    (home / "claude-config" / "plugins" / "installed_plugins.json").write_text(body)
    # when
    denied = run(GRANT, home, transcript_path=str(transcript(home, TYPED)))
    # then
    assert decision_of(denied) == "deny"


def test_installed_plugins의_설치_경로가_캐시_밖이면_그_선언은_쓰지_않는다(home, fake_bin):
    # given
    outside = home / "work" / "demo-plugin"
    outside.mkdir(parents=True)
    (outside / "approval-grants.json").write_text(json.dumps({"skills": {SKILL: {"entries": ENTRIES}}}))
    declare(home, [ENTRIES[0]], version="1.0.0")
    path = home / "claude-config" / "plugins" / "installed_plugins.json"
    path.write_text(json.dumps({"version": 2, "plugins": {f"{PLUGIN}@example": [{"installPath": str(outside)}]}}))
    # when
    denied = run(GRANT, home, transcript_path=str(transcript(home, TYPED)))
    # then
    assert decision_of(denied) == "deny"


@pytest.mark.parametrize("command", [
    f"FOO=1 {GRANT}",
    f"echo $({GRANT})",
    f"{GRANT} | cat",
    f"{GRANT} > out.txt",
    f"cd /tmp && {GRANT}",
    f"python3 -c \"import approval_state_grants\"",
])
def test_grant_명령을_다른_명령에_섞거나_가장해서_실행하면_자기_승인으로_거부한다(home, fake_bin, command):
    # given
    declare(home)
    # when
    output = run(command, home, transcript_path=str(transcript(home, TYPED)))
    # then
    assert decision_of(output) == "deny"
    assert approval_state.session_grants("claude", "s1") == {}


@pytest.mark.parametrize("args", ["", "--skill", "--skill a:b:c", "--skill demo-run --value ctx", "--skill demo-run extra",
                                  "--skill demo-run --value 1x=y"])
def test_잘못된_grant_인수는_이유와_함께_거부된다(home, fake_bin, args):
    # given
    declare(home)
    # when
    output = run(f"python3 {GUARD_PATH} grant {args}", home, transcript_path=str(transcript(home, TYPED)))
    # then
    assert decision_of(output) == "deny"
    assert reason_of(output)


def test_link_명령은_허용되고_현재_세션의_링크를_출력한다(home, fake_bin):
    # given
    command = f"python3 {GUARD_PATH} link"
    env = {**os.environ, "CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": "s1", "XDG_STATE_HOME": str(home / "xdg")}
    env.pop("HEI5ENBUG_PARENT_SESSION", None)
    # when
    hook = run(command, home)
    printed = subprocess.run([sys.executable, str(GUARD_PATH), "link"], capture_output=True, text=True, env=env, timeout=60)
    # then
    assert decision_of(hook) == "allow"
    assert printed.stdout.strip() == "claude:s1"


@pytest.mark.parametrize("environ", [
    {"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": "abc"},
    {"CLAUDE_CODE_SESSION_ID": "abc"},
    {"CODEX_SESSION_ID": "cx"},
    {"CODEX_THREAD_ID": "th"},
    {"HEI5ENBUG_PARENT_SESSION": "claude:main", "CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": "abc"},
    {},
])
def test_link_값은_역할_실행기가_자식에게_넘기는_값과_같다(environ):
    # given
    expected = runner_parent_session(environ)
    # when
    value = parent_link(environ)
    # then
    assert value == expected


def test_grant_명령은_훅이_저장한_보고서를_출력하고_기록이_없으면_실패한다(home, fake_bin):
    # given
    granted(home)
    env = {**os.environ, "CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": "s1", "XDG_STATE_HOME": str(home / "xdg")}
    env.pop("HEI5ENBUG_PARENT_SESSION", None)
    other = {**env, "CLAUDE_CODE_SESSION_ID": "s2"}
    # when
    shown = subprocess.run([sys.executable, str(GUARD_PATH), "grant", "--skill", SKILL], capture_output=True, text=True,
                           env=env, timeout=60)
    missing = subprocess.run([sys.executable, str(GUARD_PATH), "grant", "--skill", SKILL], capture_output=True, text=True,
                             env=other, timeout=60)
    # then
    assert shown.returncode == 0
    assert "entries kept" in shown.stdout
    assert missing.returncode == 1
    assert "No grant" in missing.stderr


@pytest.mark.parametrize("content", [
    f"please review this literal text: <command-name>/{PLUGIN}:{SKILL}</command-name>",
    f"<command-name>/{PLUGIN}:{SKILL}</command-name> and also run the deploy",
])
def test_사용자가_인용한_명령_표기는_스킬_시작_증거가_아니다(home, fake_bin, content):
    # given
    declare(home)
    quoted = {"type": "user", "message": {"role": "user", "content": content}}
    # when
    denied = run(GRANT, home, transcript_path=str(transcript(home, quoted)))
    # then
    assert decision_of(denied) == "deny"
    assert LABEL not in approval_state.session_grants("claude", "s1")


@pytest.mark.parametrize("command", [
    f'env -u "$(git push --force origin main)" python3 {GUARD_PATH} link',
    f"python3 {GUARD_PATH} link `git push --force origin main`",
    f'python3 {GUARD_PATH} grant --skill {SKILL} --value "ctx=$(git push --force origin main)"',
    f"env python3 {GUARD_PATH} link",
])
def test_셸_치환이나_앞붙임이_있는_grant와_link는_허용하지_않는다(home, fake_bin, command):
    # given
    declare(home)
    # when
    output = run(command, home, transcript_path=str(transcript(home, TYPED)))
    # then
    assert decision_of(output) != "allow"


PR_COMPLETE_EXACT = "az repos pr update --id 7 --status completed --delete-source-branch false"
PR_BYPASS = f"{PR_COMPLETE_EXACT} --bypass-policy true --bypass-policy-reason x"
PR_ENTRY = "az repos pr update --id <id> --status completed --delete-source-branch false"


def test_extra_options가_거짓인_항목은_정책_우회가_붙은_완료만_묻고_정확한_완료는_묻지_않는다(home, fake_bin):
    # given
    declare(home, [{"command": PR_ENTRY, "extra_options": False}])
    granted(home)
    # when
    exact = run(PR_COMPLETE_EXACT, home)
    bypass = run(PR_BYPASS, home)
    # then
    assert decision_of(exact) == "allow"
    assert decision_of(bypass) == "ask"


def test_extra_options를_적지_않은_항목은_추가_옵션이_붙은_같은_완료와_여전히_일치한다(home, fake_bin):
    # given
    declare(home, [{"command": PR_ENTRY}])
    granted(home)
    # when
    bypass = run(PR_BYPASS, home)
    # then
    assert decision_of(bypass) == "allow"


DG_INSERT = "INSERT INTO t VALUES (1)"
DG_DROP = "DROP TABLE t"


def datagrip_entry(project, connection_id, sql, **extra):
    arguments = {"projectPath": str(project), "connectionId": connection_id, "queryText": sql}
    return {"tool": datagrip_guard.TOOL_NAME, "arguments": arguments, **extra}


def datagrip_decision(project, connection_id, sql):
    """The Claude decisions of both DataGrip hooks: the datagrip guard's and the approval guard's, which may be absent."""
    event = query_event(project, connection_id, sql)
    return datagrip_guard.handle(event), guard.handle(event, "claude")


def test_선언한_비운영_DataGrip_쓰기는_묻지_않고_운영이나_선언하지_않은_쓰기는_평소처럼_묻는다(home, fake_bin):
    # given
    project = make_project(home)
    declare(home, [datagrip_entry(project, PG_ID, DG_INSERT), datagrip_entry(project, APPROVAL_ID, DG_INSERT)])
    granted(home)
    # when
    declared, _ = datagrip_decision(project, PG_ID, DG_INSERT)
    production, _ = datagrip_decision(project, APPROVAL_ID, DG_INSERT)
    undeclared, _ = datagrip_decision(project, PG_ID, "UPDATE t SET a = 1")
    # then
    assert decision_of(declared) == "allow"
    assert LABEL in reason_of(declared)
    assert decision_of(production) == "ask"
    assert decision_of(undeclared) == "ask"


def test_DataGrip_파괴_문장은_destructive_항목이_있는_비운영_연결에서만_묻지_않는다(home, fake_bin):
    # given
    project = make_project(home)
    declare(home, [datagrip_entry(project, PG_ID, DG_DROP, destructive=True),
                   datagrip_entry(project, APPROVAL_ID, DG_DROP, destructive=True)])
    granted(home)
    # when
    declared, approval_side = datagrip_decision(project, PG_ID, DG_DROP)
    other, other_approval_side = datagrip_decision(project, PG_ID, "DROP TABLE u")
    production, _ = datagrip_decision(project, APPROVAL_ID, DG_DROP)
    # then
    assert decision_of(declared) == "allow"
    assert approval_side is None
    assert decision_of(other) == "ask"
    assert decision_of(other_approval_side) == "ask"
    assert decision_of(production) == "ask"


def test_destructive가_없는_DataGrip_파괴_항목은_버려지고_파괴_문장은_묻는다(home, fake_bin):
    # given
    project = make_project(home)
    declare(home, [datagrip_entry(project, PG_ID, DG_DROP)])
    output = granted(home)
    # when
    asked, _ = datagrip_decision(project, PG_ID, DG_DROP)
    # then
    assert "0 entries kept, 1 ignored" in reason_of(output)
    assert decision_of(asked) == "ask"


TABULARIS_TOOL = "mcp__tabularis__run_query"
TB_UPDATE = "UPDATE demo.items SET flag = 1"


@pytest.fixture
def tabularis_dir(home, monkeypatch):
    directory = home / "tabularis"
    directory.mkdir()
    monkeypatch.setenv("HEI5ENBUG_TABULARIS_DIR", str(directory))
    connections = [{"id": name, "name": name, "params": {"driver": "postgresql"}} for name in ("demo-prod", "demo-dev")]
    (directory / "connections.json").write_text(json.dumps(connections), encoding="utf-8")
    return directory


def tabularis_decision(connection_id, session="s1", tool_use_id=None):
    event = {"hook_event_name": "PreToolUse", "tool_name": TABULARIS_TOOL, "session_id": session,
             "tool_use_id": tool_use_id,
             "tool_input": {"connection_id": connection_id, "query": TB_UPDATE}}
    return guard.handle(event, "claude")


def test_선언한_tabularis_쓰기는_운영이나_확인되지_않는_연결에서_묻고_비운영_연결에서만_묻지_않는다(
        home, fake_bin, tabularis_dir):
    # given
    declare(home, [{"tool": TABULARIS_TOOL,
                    "arguments": {"connection_id": "<connection>", "query": "UPDATE demo.items SET flag = <value>"}}])
    granted(home)
    # when
    production = tabularis_decision("demo-prod")
    unidentified = tabularis_decision("no-such-connection")
    development = tabularis_decision("demo-dev", tool_use_id="toolu_dev")
    # then
    assert decision_of(production) == "ask"
    assert LABEL not in reason_of(production)
    assert production == tabularis_decision("demo-prod", session="no-grant")
    assert decision_of(unidentified) == "ask"
    assert LABEL not in reason_of(unidentified)
    assert unidentified == tabularis_decision("no-such-connection", session="no-grant")
    assert decision_of(development) == "allow"
    assert LABEL in reason_of(development)
    calls = {call["id"]: call for call in json.loads(approval_state.risk_path("claude", "s1").read_text())["calls"]}
    assert SKILL in calls["toolu_dev"]["source"]


def codex_datagrip_decisions(project, connection_id, sql):
    """The Codex outputs of the datagrip guard for one query: PreToolUse and PermissionRequest."""
    event = query_event(project, connection_id, sql)
    return (datagrip_guard.handle({**event, "hook_event_name": "PreToolUse"}),
            datagrip_guard.handle({**event, "hook_event_name": "PermissionRequest"}))


def test_Codex에서도_선언한_비운영_DataGrip_쓰기는_묻지_않고_운영이나_선언하지_않은_쓰기는_평소처럼_막는다(
        home, fake_bin, monkeypatch):
    # given
    monkeypatch.setenv("PLUGIN_ROOT", str(REPO_ROOT))
    project = make_project(home)
    entries = [datagrip_entry(project, PG_ID, DG_INSERT), datagrip_entry(project, APPROVAL_ID, DG_INSERT)]
    approval_state.record_grant("codex", "s1", LABEL, {"skill": SKILL, "plugin": PLUGIN, "at": 1, "report": "",
                                                        "entries": entries, "values": {}})
    # when
    declared_pre, declared_permission = codex_datagrip_decisions(project, PG_ID, DG_INSERT)
    production_pre, production_permission = codex_datagrip_decisions(project, APPROVAL_ID, DG_INSERT)
    undeclared_pre, undeclared_permission = codex_datagrip_decisions(project, PG_ID, "UPDATE t SET a = 1")
    # then
    assert declared_pre is None
    assert declared_permission["hookSpecificOutput"]["decision"] == {"behavior": "allow"}
    assert decision_of(production_pre) == "deny"
    assert decision_of(undeclared_pre) == "deny"
    assert production_permission is None
    assert undeclared_permission is None


ONCE_ADD = "mcp__demo__create_item"
ONCE_ALTERNATIVE_ADD = "mcp__demo__add_item"
ONCE_DELETE = "mcp__demo__delete_item"
ONCE_ENTRIES = [
    {"tool": ONCE_ADD, "arguments": {"key": "<once_key:@grant>", "value": "new"}},
    {"tool": ONCE_ALTERNATIVE_ADD, "arguments": {"key": "<once_key:@grant>", "value": "new"}},
    {"tool": ONCE_DELETE, "arguments": {"key": "<once_key:@grant>", "id": "<once_id:@grant>"}, "destructive": True},
]


def once_plugin(base, host):
    if host == "claude":
        root = declare(base, ONCE_ENTRIES)
    else:
        root = base / "codex-home/plugins/cache/example" / PLUGIN / "1.0.0"
        root.mkdir(parents=True)
        (root / "approval-grants.json").write_text(json.dumps({"skills": {SKILL: {"entries": ONCE_ENTRIES}}}))
        registry = base / "codex-home/plugins/installed_plugins.json"
        registry.write_text(json.dumps({"plugins": {f"{PLUGIN}@example": [{"installPath": str(root)}]}}))
    skill = root / "skills" / SKILL / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("# demo-run\nUse the declared operation.\n")
    return skill


def once_evidence(host, skill_path, *, target="ABC-123", answer=None, call_id="question-1", ids=("111", "222")):
    question = f"Replace {target} using {LABEL}? Delete IDs [{', '.join(ids)}]."
    choice = answer or f"Approve {target} replacement"
    options = [{"label": choice}, {"label": "Cancel"}]
    if host == "claude":
        return [{"type": "user", "sessionId": "s1", "message": {"role": "user", "content": "Proceed with the task."}},
                {**SKILL_CALL, "sessionId": "s1"},
                {"type": "user", "sessionId": "s1", "message": {"content": [{"type": "tool_result", "tool_use_id": "toolu_1", "content": "loaded"}]}},
                {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": call_id,
                 "name": "AskUserQuestion", "input": {"questions": [{"question": question, "options": options}]}}]}},
                {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": call_id}]},
                 "toolUseResult": {"answers": {question: choice}}}]
    return [
        {"type": "session_meta", "payload": {"id": "s1", "source": "cli"}},
        {"type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "Proceed with the task."}]}},
        {"type": "response_item", "payload": {"type": "function_call", "call_id": "read-1", "name": "exec_command",
         "arguments": json.dumps({"cmd": f"cat {skill_path}"})}},
        {"type": "response_item", "payload": {"type": "function_call_output", "call_id": "read-1",
         "output": json.dumps({"output": skill_path.read_text(), "metadata": {"exit_code": 0}})}},
        {"type": "response_item", "payload": {"type": "function_call", "name": "request_user_input", "call_id": call_id,
         "arguments": json.dumps({"questions": [{"id": "choice", "question": question, "options": options}]})}},
        {"type": "response_item", "payload": {"type": "function_call_output", "call_id": call_id,
         "output": json.dumps({"answers": {"choice": {"answers": [choice]}}})}},
    ]


def once_call(host, tool, arguments, *, tool_id="call-one", name="PreToolUse", **extra):
    event = {"hook_event_name": name, "tool_name": tool, "session_id": "s1", "tool_use_id": tool_id,
             "tool_input": arguments, **extra}
    return guard.handle(event, host)


def allowed_once(host, result):
    return result is None if host == "codex" else decision_of(result) == "allow"


@pytest.mark.parametrize("host", ["claude", "codex"])
def test_검증된_승인은_대상별_추가_한_번과_지정한_삭제만_허용한다(home, fake_bin, host):
    """각 호스트에서 확인된 승인만 같은 대상의 추가 한 번과 지정한 삭제 각각 한 번을 허용한다."""
    # given
    skill = once_plugin(home, host)
    path = transcript(home, *once_evidence(host, skill))
    command = f"python3 {GUARD_PATH} grant --skill {LABEL} --value once_key=ABC-123 --value once_id=111 --value once_id=222"
    # when
    granted_once = run(command, home, host=host, transcript_path=str(path))
    wrong = once_call(host, ONCE_ADD, {"key": "ABC-999", "value": "new"}, tool_id="wrong")
    extra = once_call(host, ONCE_ADD, {"key": "ABC-123", "value": "new", "id": "777"}, tool_id="extra")
    add = once_call(host, ONCE_ADD, {"key": "ABC-123", "value": "new"}, tool_id="add")
    duplicate_add = once_call(host, ONCE_ALTERNATIVE_ADD, {"key": "ABC-123", "value": "new"}, tool_id="add2")
    delete = once_call(host, ONCE_DELETE, {"key": "ABC-123", "id": "111"}, tool_id="delete1")
    repeated = once_call(host, ONCE_DELETE, {"key": "ABC-123", "id": "111"}, tool_id="delete2")
    other_delete = once_call(host, ONCE_DELETE, {"key": "ABC-123", "id": "222"}, tool_id="delete3")
    unknown = once_call(host, ONCE_DELETE, {"key": "ABC-123", "id": "333"}, tool_id="delete4")
    # then
    assert decision_of(granted_once) == "allow"
    assert not allowed_once(host, wrong)
    assert not allowed_once(host, extra)
    assert allowed_once(host, add)
    assert not allowed_once(host, duplicate_add)
    assert allowed_once(host, delete)
    assert not allowed_once(host, repeated)
    assert allowed_once(host, other_delete)
    assert not allowed_once(host, unknown)


@pytest.mark.parametrize("host", ["claude", "codex"])
def test_같은_답을_재사용하거나_승인하지_않은_삭제_ID를_추가할_수_없다(home, fake_bin, host):
    """같은 응답은 한 번만 등록하고 질문에 없는 삭제 ID는 승인에 포함하지 않는다."""
    # given
    skill = once_plugin(home, host)
    path = transcript(home, *once_evidence(host, skill, ids=("111",)))
    command = f"python3 {GUARD_PATH} grant --skill {LABEL} --value once_key=ABC-123 --value once_id=111"
    # when
    first = run(command, home, host=host, transcript_path=str(path))
    replay = run(command, home, host=host, transcript_path=str(path))
    changed = run(command + " --value once_id=999", home, host=host, transcript_path=str(path))
    # then
    assert decision_of(first) == "allow"
    assert not allowed_once(host, replay)
    assert not allowed_once(host, changed)


@pytest.mark.parametrize("host", ["claude", "codex"])
@pytest.mark.parametrize("change", ["missing_answer", "wrong_target", "wrong_skill", "negative", "missing_load", "child", "extra_key"])
def test_증거가_불완전하거나_범위가_다르면_일회_승인을_부여하지_않는다(home, fake_bin, host, change):
    """응답, 대상, 스킬, 주 세션 또는 인자 범위를 확인하지 못하면 일회 승인을 부여하지 않는다."""
    # given
    skill = once_plugin(home, host)
    evidence = once_evidence(host, skill, target="XYZ-999" if change == "wrong_target" else "ABC-123",
                             answer="No" if change == "negative" else None, ids=("111",))
    if change == "missing_answer":
        evidence.pop()
    if change == "missing_load":
        evidence = [evidence[0], *evidence[2:]] if host == "claude" else [*evidence[:2], *evidence[4:]]
    if change == "wrong_skill":
        evidence = [json.loads(json.dumps(entry).replace(LABEL, "other-plugin:other-skill")) for entry in evidence]
    path = transcript(home, *evidence)
    command = f"python3 {GUARD_PATH} grant --skill {LABEL} --value once_key=ABC-123 --value once_id=111"
    if change == "extra_key":
        command += " --value other=value"
    # when
    result = run(command, home, host=host, transcript_path=str(path), **({"agent_id": "child"} if change == "child" else {}))
    # then
    assert not allowed_once(host, result)
    assert not allowed_once(host, once_call(host, ONCE_ADD, {"key": "ABC-123", "value": "new"}))


@pytest.mark.parametrize("host", ["claude", "codex"])
def test_삭제만_승인하면_추가를_허용하지_않는다(home, fake_bin, host):
    """삭제 전용 승인으로는 추가하지 못하며 지정된 삭제만 한 번 허용한다."""
    # given
    skill = once_plugin(home, host)
    path = transcript(home, *once_evidence(host, skill, ids=("111",)))
    command = f"python3 {GUARD_PATH} grant --skill {LABEL} --value once_key=ABC-123 --value once_id=111 --value once_add=no"
    # when
    result = run(command, home, host=host, transcript_path=str(path))
    add = once_call(host, ONCE_ADD, {"key": "ABC-123", "value": "new"}, tool_id="add")
    delete = once_call(host, ONCE_DELETE, {"key": "ABC-123", "id": "111"}, tool_id="delete")
    # then
    assert decision_of(result) == "allow"
    assert not allowed_once(host, add)
    assert allowed_once(host, delete)


def test_일반_스킬_grant는_일회_선언을_자동으로_허용하지_않는다(home, fake_bin):
    """일반 세션 grant만으로는 대상별 일회 선언이 활성화되지 않는다."""
    # given
    declare(home, ONCE_ENTRIES)
    # when
    granted(home)
    result = once_call("claude", ONCE_ADD, {"key": "ABC-123", "value": "new"})
    # then
    assert not allowed_once("claude", result)


@pytest.mark.parametrize("host", ["claude", "codex"])
@pytest.mark.parametrize("choice", ["ABC-123 교체 승인", "ABC-123 교체 승인 (배포 포함)",
                                    "ABC-123 교체 승인 (배포 제외)", "Approve ABC-123 replacement (Recommended)"])
def test_정해진_교체_선택지만_승인으로_인정한다(home, fake_bin, host, choice):
    """정해진 교체 승인 선택지는 허용하고 배포 작업은 별도 승인으로 남긴다."""
    # given
    skill = once_plugin(home, host)
    path = transcript(home, *once_evidence(host, skill, answer=choice))
    command = f"python3 {GUARD_PATH} grant --skill {LABEL} --value once_key=ABC-123 --value once_id=111"
    # when
    result = run(command, home, host=host, transcript_path=str(path))
    # then
    assert decision_of(result) == "allow"


@pytest.mark.parametrize("host", ["claude", "codex"])
def test_다음_프롬프트와_새_승인은_이전_미사용_범위를_끝낸다(home, fake_bin, host):
    """다음 사용자 프롬프트나 새 승인 뒤에는 이전 승인의 미사용 작업을 실행하지 않는다."""
    # given
    skill = once_plugin(home, host)
    path = transcript(home, *once_evidence(host, skill))
    command = f"python3 {GUARD_PATH} grant --skill {LABEL} --value once_key=ABC-123 --value once_id=111"
    assert decision_of(run(command, home, host=host, transcript_path=str(path))) == "allow"
    # when
    guard.handle({"hook_event_name": "UserPromptSubmit", "session_id": "s1", "prompt": "Continue."}, host)
    stale = once_call(host, ONCE_ADD, {"key": "ABC-123", "value": "new"}, tool_id="stale")
    replay = run(command, home, host=host, transcript_path=str(path))
    updated = transcript(home, *once_evidence(host, skill, call_id="question-2"))
    second = run(command, home, host=host, transcript_path=str(updated))
    # then
    assert not allowed_once(host, stale)
    assert decision_of(replay) == "deny"
    assert decision_of(second) == "allow"


@pytest.mark.parametrize("host", ["claude", "codex"])
def test_PermissionRequest는_PreToolUse_없이_소비하지_않고_종료된_도구_ID는_재사용하지_않는다(home, fake_bin, host):
    """사전 검사 없는 권한 요청은 일회 사용을 소비하지 않고 완료한 도구 ID는 재승인하지 않는다."""
    # given
    skill = once_plugin(home, host)
    path = transcript(home, *once_evidence(host, skill))
    command = f"python3 {GUARD_PATH} grant --skill {LABEL} --value once_key=ABC-123 --value once_id=111"
    assert decision_of(run(command, home, host=host, transcript_path=str(path))) == "allow"
    arguments = {"key": "ABC-123", "value": "new"}
    # when
    early = once_call(host, ONCE_ADD, arguments, tool_id="add", name="PermissionRequest")
    pre = once_call(host, ONCE_ADD, arguments, tool_id="add")
    permission = once_call(host, ONCE_ADD, arguments, tool_id="add", name="PermissionRequest")
    once_call(host, ONCE_ADD, arguments, tool_id="add", name="PostToolUse")
    repeated = once_call(host, ONCE_ADD, arguments, tool_id="add")
    # then
    assert not (early and early.get("hookSpecificOutput", {}).get("decision", {}).get("behavior") == "allow")
    assert allowed_once(host, pre)
    assert permission["hookSpecificOutput"]["decision"]["behavior"] == "allow"
    assert not allowed_once(host, repeated)


@pytest.mark.parametrize("host", ["claude", "codex"])
def test_새_승인은_이전_승인의_미사용_삭제를_무효화한다(home, fake_bin, host):
    """같은 대상의 새 승인 후에는 이전 승인에만 있던 삭제 ID를 사용할 수 없다."""
    # given
    skill = once_plugin(home, host)
    path = transcript(home, *once_evidence(host, skill))
    command = f"python3 {GUARD_PATH} grant --skill {LABEL} --value once_key=ABC-123"
    first = run(command + " --value once_id=111", home, host=host, transcript_path=str(path))
    newer = transcript(home, *once_evidence(host, skill, call_id="question-2"))
    # when
    second = run(command + " --value once_id=222", home, host=host, transcript_path=str(newer))
    prior = once_call(host, ONCE_DELETE, {"key": "ABC-123", "id": "111"}, tool_id="old")
    current = once_call(host, ONCE_DELETE, {"key": "ABC-123", "id": "222"}, tool_id="new")
    # then
    assert decision_of(first) == decision_of(second) == "allow"
    assert not allowed_once(host, prior)
    assert allowed_once(host, current)


@pytest.mark.parametrize("host", ["claude", "codex"])
def test_같은_추가와_삭제는_서로_다른_명령과_도구에서_중복되지_않는다(home, fake_bin, host):
    """동등한 명령과 도구가 한 추가 슬롯과 각 삭제 ID 슬롯을 함께 사용한다."""
    # given
    skill = once_plugin(home, host)
    root = skill.parents[2]
    entries = ONCE_ENTRIES + [
        {"command": "curl -X POST https://api.dev.example.com/<once_key:@grant>", "extra_options": False},
        {"command": "curl -X DELETE https://api.dev.example.com/<once_key:@grant>/<once_id:@grant>",
         "destructive": True, "extra_options": False},
    ]
    (root / "approval-grants.json").write_text(json.dumps({"skills": {SKILL: {"entries": entries}}}))
    path = transcript(home, *once_evidence(host, skill, ids=("111",)))
    grant = f"python3 {GUARD_PATH} grant --skill {LABEL} --value once_key=ABC-123 --value once_id=111"
    assert decision_of(run(grant, home, host=host, transcript_path=str(path))) == "allow"
    # when
    add = run("curl -X POST https://api.dev.example.com/ABC-123", home, host=host, tool_use_id="add-shell")
    another_add = once_call(host, ONCE_ADD, {"key": "ABC-123", "value": "new"}, tool_id="add-mcp")
    delete = once_call(host, ONCE_DELETE, {"key": "ABC-123", "id": "111"}, tool_id="delete-mcp")
    another_delete = run("curl -X DELETE https://api.dev.example.com/ABC-123/111", home, host=host, tool_use_id="delete-shell")
    # then
    assert allowed_once(host, add)
    assert not allowed_once(host, another_add)
    assert allowed_once(host, delete)
    assert not allowed_once(host, another_delete)


@pytest.mark.parametrize("host", ["claude", "codex"])
def test_삭제_목록의_일부만_받아도_나머지를_허용하지_않는다(home, fake_bin, host):
    """사용자가 승인한 삭제 목록의 일부만 요청하면 그 일부만 한 번 허용한다."""
    # given
    skill = once_plugin(home, host)
    path = transcript(home, *once_evidence(host, skill))
    grant = f"python3 {GUARD_PATH} grant --skill {LABEL} --value once_key=ABC-123 --value once_id=111 --value once_add=no"
    # when
    result = run(grant, home, host=host, transcript_path=str(path))
    accepted = once_call(host, ONCE_DELETE, {"key": "ABC-123", "id": "111"}, tool_id="one")
    omitted = once_call(host, ONCE_DELETE, {"key": "ABC-123", "id": "222"}, tool_id="two")
    # then
    assert decision_of(result) == "allow"
    assert allowed_once(host, accepted)
    assert not allowed_once(host, omitted)


def test_Codex_캐시의_정확한_로드_경로는_설치_목록_없이도_증거가_된다(home, fake_bin):
    """Codex 설치 목록이 없어도 실제로 읽은 캐시 버전의 선언만 사용한다."""
    # given
    skill = once_plugin(home, "codex")
    (home / "codex-home/plugins/installed_plugins.json").unlink()
    path = transcript(home, *once_evidence("codex", skill, ids=()))
    command = f"python3 {GUARD_PATH} grant --skill {LABEL} --value once_key=ABC-123"
    # when
    result = run(command, home, host="codex", transcript_path=str(path))
    # then
    assert decision_of(result) == "allow"


@pytest.mark.parametrize("mode", ["valid", "wrong_thread", "failed", "partial", "wrong_command", "unfinished"])
def test_Codex_완료된_명령_이벤트는_동일_세션의_정확한_읽기만_인정한다(home, fake_bin, mode):
    """호스트 명령 이벤트는 성공한 전체 파일 읽기와 메인 세션이 일치할 때만 증거가 된다."""
    # given
    skill = once_plugin(home, "codex")
    (home / "codex-home/plugins/installed_plugins.json").unlink()
    rows = once_evidence("codex", skill, ids=())
    item = {"type": "CommandExecution", "command": ["/bin/zsh", "-lc", f"cat {skill}"],
            "status": "completed", "aggregated_output": skill.read_text(), "exit_code": 0}
    payload = {"type": "item_completed", "thread_id": "s1", "turn_id": "turn-one", "item": item}
    if mode == "wrong_thread":
        payload["thread_id"] = "child"
    elif mode == "failed":
        item["exit_code"] = 1
    elif mode == "partial":
        item["aggregated_output"] = "partial"
    elif mode == "wrong_command":
        item["command"][2] += " ; true"
    elif mode == "unfinished":
        item["status"] = "in_progress"
    path = transcript(home, *rows[:2], {"type": "event_msg", "payload": payload}, *rows[4:])
    command = f"python3 {GUARD_PATH} grant --skill {LABEL} --value once_key=ABC-123"
    # when
    result = run(command, home, host="codex", transcript_path=str(path))
    # then
    assert decision_of(result) == ("allow" if mode == "valid" else "deny")


@pytest.mark.parametrize("mode", ["unpaired", "automatic", "summary", "child", "extra_id", "stale_turn"])
def test_Codex_불확실한_원문과_자식_세션은_승인으로_쓰지_않는다(home, fake_bin, mode):
    """연결되지 않은 응답, 자동 처리, 요약, 자식 세션, 추가 ID 또는 오래된 응답은 거부한다."""
    # given
    skill = once_plugin(home, "codex")
    rows = once_evidence("codex", skill, ids=("111",))
    if mode == "unpaired":
        rows[-1]["payload"]["call_id"] = "different"
    elif mode == "automatic":
        output = json.loads(rows[-1]["payload"]["output"])
        output["automatic"] = True
        rows[-1]["payload"]["output"] = json.dumps(output)
    elif mode == "summary":
        rows[2]["isCompactSummary"] = True
    elif mode == "child":
        rows[0]["payload"]["source"] = {"subagent": {"thread_spawn": {"parent_thread_id": "main"}}}
    elif mode == "extra_id":
        rows[-2]["payload"]["arguments"] = rows[-2]["payload"]["arguments"].replace("[111]", "[999]")
    else:
        rows.append({"type": "response_item", "payload": {"type": "message", "role": "user",
                     "content": [{"type": "input_text", "text": "Do not proceed."}]}})
    path = transcript(home, *rows)
    command = f"python3 {GUARD_PATH} grant --skill {LABEL} --value once_key=ABC-123 --value once_id=111"
    # when
    result = run(command, home, host="codex", transcript_path=str(path))
    # then
    assert decision_of(result) == "deny"


def test_Codex_검증된_exec_응답은_같은_턴의_한_질문만_인정한다(home, fake_bin):
    """같은 메인 턴의 검증된 exec 응답은 허용하고 다른 턴의 응답은 거부한다."""
    # given
    skill = once_plugin(home, "codex")
    rows = once_evidence("codex", skill, ids=("111",))[:-2]
    rows.append({"type": "event_msg", "payload": {"type": "task_started", "turn_id": "turn-one"}})
    receipt = {"type": "retained_context", "payload": {"type": "verified_answer", "turn_id": "turn-one",
               "call_id": "exec-question", "questions": [{"question": f"Replace ABC-123 using {LABEL}? Delete IDs [111].",
                                                                "answer": "Approve ABC-123 replacement"}]}}
    command = f"python3 {GUARD_PATH} grant --skill {LABEL} --value once_key=ABC-123 --value once_id=111"
    # when
    wrong = transcript(home, *rows, {**receipt, "payload": {**receipt["payload"], "turn_id": "other"}})
    denied = run(command, home, host="codex", transcript_path=str(wrong))
    path = transcript(home, *rows, receipt)
    accepted = run(command, home, host="codex", transcript_path=str(path))
    # then
    assert decision_of(denied) == "deny"
    assert decision_of(accepted) == "allow"


@pytest.mark.parametrize("host", ["claude", "codex"])
def test_삭제_ID_목록이_없거나_질문_밖에만_있으면_승인하지_않는다(home, fake_bin, host):
    """질문의 전용 삭제 ID 목록에 없는 번호는 승인하지 않는다."""
    # given
    skill = once_plugin(home, host)
    rows = once_evidence(host, skill, ids=("111",))
    question = f"Replace ABC-123 using {LABEL}? Delete IDs [111]."
    rows = [json.loads(json.dumps(entry).replace(question, f"Replace ABC-123 using {LABEL}? Existing record 111."))
            for entry in rows]
    path = transcript(home, *rows)
    command = f"python3 {GUARD_PATH} grant --skill {LABEL} --value once_key=ABC-123 --value once_id=111"
    # when
    result = run(command, home, host=host, transcript_path=str(path))
    # then
    assert decision_of(result) == "deny"


@pytest.mark.parametrize("host", ["claude", "codex"])
def test_연결된_자식과_에이전트는_메인_세션의_일회_승인을_쓸_수_없다(home, fake_bin, host, monkeypatch):
    """메인의 일회 승인은 명시된 자식 에이전트나 연결된 하위 세션에 전파되지 않는다."""
    # given
    skill = once_plugin(home, host)
    path = transcript(home, *once_evidence(host, skill, ids=()))
    command = f"python3 {GUARD_PATH} grant --skill {LABEL} --value once_key=ABC-123"
    assert decision_of(run(command, home, host=host, transcript_path=str(path))) == "allow"
    # when
    agent = once_call(host, ONCE_ADD, {"key": "ABC-123", "value": "new"}, tool_id="child", agent_id="agent-1")
    monkeypatch.setenv("HEI5ENBUG_PARENT_SESSION", f"{host}:s1")
    linked = once_call(host, ONCE_ADD, {"key": "ABC-123", "value": "new"}, tool_id="linked")
    monkeypatch.delenv("HEI5ENBUG_PARENT_SESSION")
    main = once_call(host, ONCE_ADD, {"key": "ABC-123", "value": "new"}, tool_id="main")
    # then
    assert not allowed_once(host, agent)
    assert not allowed_once(host, linked)
    assert allowed_once(host, main)


@pytest.mark.parametrize("host", ["claude", "codex"])
def test_동시에_요청한_추가는_잠금_안에서_한_번만_소비된다(home, fake_bin, host):
    """서로 다른 도구 ID의 동시 추가 요청 중 하나만 일회 승인을 얻는다."""
    # given
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    skill = once_plugin(home, host)
    path = transcript(home, *once_evidence(host, skill, ids=()))
    command = f"python3 {GUARD_PATH} grant --skill {LABEL} --value once_key=ABC-123"
    assert decision_of(run(command, home, host=host, transcript_path=str(path))) == "allow"
    barrier = Barrier(4)

    def attempt(index):
        barrier.wait()
        result = once_call(host, ONCE_ADD, {"key": "ABC-123", "value": "new"}, tool_id=f"parallel-{index}")
        return allowed_once(host, result)

    # when
    with ThreadPoolExecutor(max_workers=4) as pool:
        outcomes = list(pool.map(attempt, range(4)))
    # then
    assert outcomes.count(True) == 1


def test_Codex_일반_스킬_grant는_계속_거부한다(home, fake_bin):
    """Codex의 일반 세션 범위 스킬 승인은 이번 일회 승인으로 활성화되지 않는다."""
    # given
    skill = once_plugin(home, "codex")
    path = transcript(home, *once_evidence("codex", skill, ids=()))
    # when
    result = run(f"python3 {GUARD_PATH} grant --skill {LABEL}", home, host="codex", transcript_path=str(path))
    # then
    assert decision_of(result) == "deny"


def test_일회_승인_사전_호출도_위험_기록을_남긴다(home, fake_bin):
    """일회 승인으로 통과한 쓰기도 원래 위험 기록과 스킬 출처를 남긴다."""
    # given
    skill = once_plugin(home, "claude")
    path = transcript(home, *once_evidence("claude", skill, ids=()))
    command = f"python3 {GUARD_PATH} grant --skill {LABEL} --value once_key=ABC-123"
    assert decision_of(run(command, home, transcript_path=str(path))) == "allow"
    # when
    result = once_call("claude", ONCE_ADD, {"key": "ABC-123", "value": "new"}, tool_id="risk-id")
    # then
    calls = {item["id"]: item for item in json.loads(approval_state.risk_path("claude", "s1").read_text())["calls"]}
    assert decision_of(result) == "allow"
    assert "risk-id" in calls
    assert LABEL in calls["risk-id"]["source"]


@pytest.mark.parametrize("host", ["claude", "codex"])
def test_일회_추가_비활성_선택은_선언_값으로_저장하지_않는다(home, fake_bin, host):
    """삭제 전용 좁히기 선택을 선언된 승인 값으로 저장하거나 확장하지 않는다."""
    # given
    skill = once_plugin(home, host)
    path = transcript(home, *once_evidence(host, skill, ids=("111",)))
    command = f"python3 {GUARD_PATH} grant --skill {LABEL} --value once_key=ABC-123 --value once_id=111 --value once_add=no"
    # when
    result = run(command, home, host=host, transcript_path=str(path))
    records = approval_state.session_grants(host, "s1")
    # then
    assert decision_of(result) == "allow"
    assert all("once_add" not in record["values"] for record in records.values())


@pytest.mark.parametrize("host", ["claude", "codex"])
def test_도구_ID가_없으면_일회_승인을_소비하지_않는다(home, fake_bin, host):
    """호출을 사전 검사와 완료에 연결할 ID가 없으면 일회 승인 대신 일반 검사를 따른다."""
    # given
    skill = once_plugin(home, host)
    path = transcript(home, *once_evidence(host, skill, ids=()))
    command = f"python3 {GUARD_PATH} grant --skill {LABEL} --value once_key=ABC-123"
    assert decision_of(run(command, home, host=host, transcript_path=str(path))) == "allow"
    # when
    unknown = once_call(host, ONCE_ADD, {"key": "ABC-123", "value": "new"}, tool_id=None)
    known = once_call(host, ONCE_ADD, {"key": "ABC-123", "value": "new"}, tool_id="known")
    # then
    assert not allowed_once(host, unknown)
    assert allowed_once(host, known)


@pytest.mark.parametrize("host", ["claude", "codex"])
@pytest.mark.parametrize("marker", ["Cleanup only", "정리만"])
def test_정리만_승인한_질문은_추가_슬롯을_활성화하지_않는다(home, fake_bin, host, marker):
    """승인 질문이 정리 전용이라고 밝히면 추가 없이 승인된 삭제만 허용한다."""
    # given
    skill = once_plugin(home, host)
    rows = once_evidence(host, skill, ids=("111",))
    original = f"Replace ABC-123 using {LABEL}? Delete IDs [111]."
    revised = f"{marker}: {original}"
    rows = [json.loads(json.dumps(row).replace(original, revised)) for row in rows]
    path = transcript(home, *rows)
    command = f"python3 {GUARD_PATH} grant --skill {LABEL} --value once_key=ABC-123 --value once_id=111"
    # when
    result = run(command, home, host=host, transcript_path=str(path))
    add = once_call(host, ONCE_ADD, {"key": "ABC-123", "value": "new"}, tool_id="add")
    delete = once_call(host, ONCE_DELETE, {"key": "ABC-123", "id": "111"}, tool_id="delete")
    # then
    assert decision_of(result) == "allow"
    assert not allowed_once(host, add)
    assert allowed_once(host, delete)
