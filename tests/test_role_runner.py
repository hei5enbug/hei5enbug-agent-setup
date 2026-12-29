from __future__ import annotations

import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock


REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "scripts"))
sys.path.insert(0, str(REPO_ROOT / "tests"))
import parallel_limit  # noqa: E402
import plugin_toggles  # noqa: E402
import request_budget  # noqa: E402
import request_budget_hook  # noqa: E402
import role_runner  # noqa: E402
import role_runner_child  # noqa: E402
import role_runner_config  # noqa: E402
import session_context  # noqa: E402
from test_model_pins import PINS, REGISTRY  # noqa: E402

RUNNER = REPO_ROOT / "scripts" / "role_runner.py"
LANGUAGE_CODEX_MODEL = REGISTRY["capabilities"]["language"]["claude"]["primary"]["model"]
THREAD = "019e0000-aaaa-bbbb-cccc-000000000001"
SESSION = "11111111-2222-3333-4444-555555555555"
SHELL_RULES = [
    "Bash(git -C:*)", "Bash(git diff:*)", "Bash(git show:*)", "Bash(git grep:*)", "Bash(git log:*)", "Bash(git cat-file:*)",
    "Bash(git ls-tree:*)", "Bash(git ls-files:*)", "Bash(git rev-parse:*)", "Bash(git merge-base:*)",
    "Bash(rg:*)", "Bash(ls:*)", "Bash(cat:*)", "Bash(head:*)", "Bash(tail:*)", "Bash(wc:*)",
]


def allowed_rules(argv: list[str]) -> list[str]:
    """Return the --allowedTools rules of a claude -p argument list."""
    start = argv.index("--allowedTools") + 1
    end = next((index for index in range(start, len(argv)) if argv[index].startswith("--")), len(argv))
    return argv[start:end]

FAKE_EXECUTABLE = '''#!{python}
import json, os, re, sys, time
from pathlib import Path

name = Path(sys.argv[0]).name
config = json.loads(os.environ.get("FAKE_CONFIG", "{{}}"))
if name == "codex" and sys.argv[1:3] == ["debug", "models"]:
    models = config.get("catalog", ["gpt-6-luna", "gpt-6.2-sol", "gpt-6.1-terra", "gpt-6.1-sol", "gpt-6.3-astra", "gpt-demo-new", "codex-demo-new"])
    print(json.dumps({{"models": [{{"slug": model, "visibility": "list", "supported_reasoning_levels": [{{"effort": "high"}}, {{"effort": "xhigh"}}]}} for model in models]}}))
    sys.exit(0)
is_server = name == "codex" and sys.argv[1:2] == ["app-server"]
stdin = "" if is_server else sys.stdin.read()
scratch = next((found.group(1) for found in (re.search(r'filesystem=[{{]"([^"]+)"="write"', item) for item in sys.argv[1:]) if found), None)
if scratch is None and "--settings" in sys.argv:
    try:
        scratch = json.loads(sys.argv[sys.argv.index("--settings") + 1])["sandbox"]["filesystem"]["allowWrite"][0]
    except (ValueError, KeyError, IndexError, TypeError):
        scratch = None
source_copy = None
if os.environ.get("HEI5ENBUG_ASSIGNED_ROLE") == "qa":
    if name == "claude" and config.get("sandbox_tmpdir"):
        os.environ["TMPDIR"] = config["sandbox_tmpdir"]
    if source := re.search(r'Run assigned checks from "([^"]+)"', stdin):
        source_copy = Path(os.path.expandvars(source.group(1)))
elif scratch:
    source_copy = Path(scratch) / "repo"
sid = "{session}"
for flag in ("--session-id", "--resume"):
    if name == "claude" and flag in sys.argv:
        sid = sys.argv[sys.argv.index(flag) + 1]
fresh = name == "claude" and "--session-id" in sys.argv
with open(os.environ["FAKE_LOG"], "a") as log:
    log.write(json.dumps({{
        "name": name, "argv": [(item.replace(scratch, "<scratch>") if scratch else item).replace(sid, "<session>") if fresh else (item.replace(scratch, "<scratch>") if scratch else item) for item in sys.argv[1:]],
        "scratch": scratch, "session": sid, "stdin": stdin, "cwd": os.getcwd(),
        "role": os.environ.get("HEI5ENBUG_ASSIGNED_ROLE"), "pid": os.getpid(),
        "parent": os.environ.get("HEI5ENBUG_PARENT_SESSION"), "started": time.monotonic_ns(),
        "env": {{name: os.environ.get(name) for name in ("TMPDIR", "TMPPREFIX", "UV_CACHE_DIR", "XDG_CACHE_HOME", "PYTHONPYCACHEPREFIX", "npm_config_cache", "PIP_CACHE_DIR")}},
        "guard_env": {{name: os.environ.get(name) for name in ("HEI5ENBUG_APPROVAL_GUARD", "CLAUDE_PLUGIN_OPTION_APPROVAL_GUARD")}},
        "sql_additions": os.environ.get("HEI5ENBUG_SQL_ADDITIONS"),
        "passed": os.environ.get("DEMO_PASSTHROUGH"),
        "qa_servers": os.environ.get("HEI5ENBUG_QA_MCP_SERVERS"),
        "source_copy": {{file.name: file.read_text() for file in source_copy.glob("demo*.txt")}} if source_copy else {{}},
    }}) + "\\n")


def guard_hook(cwd):
    command = config.get("hooks_command", 'sh "/abs/plugin/root/scripts/hook_python.sh" approval_guard.py')
    return {{
        "key": "plugin@market:hooks/hooks.json:pre_tool_use:1:0", "eventName": "preToolUse", "handlerType": "command",
        "command": command, "async": config.get("hooks_async", False),
        "matcher": config.get("hooks_matcher", "^(Bash|Read|Edit|Write)$"), "timeoutSec": 10, "source": "plugin",
        "pluginId": "plugin@market", "enabled": config.get("hooks_enabled", True),
        "isManaged": config.get("hooks_managed", False), "currentHash": "sha256:x",
        "trustStatus": config.get("hooks_trust_after_exec") if config.get("hooks_trust_after_exec") and os.path.exists(os.environ["FAKE_LOG"] + ".ran") else config.get("hooks_trust", "trusted"),
    }}


def serve_hooks():
    """Answer initialize and hooks/list only after reading each request, like the real app-server."""
    if config.get("hooks_exit"):
        sys.exit(config["hooks_exit"])
    if config.get("hooks_sleep"):
        time.sleep(config["hooks_sleep"])
    for line in sys.stdin:
        request = json.loads(line)
        if request.get("method") == "initialize":
            print(json.dumps({{"id": request["id"], "result": {{"userAgent": "fake"}}}}), flush=True)
            print(json.dumps({{"method": "notice", "params": {{}}}}), flush=True)
        elif request.get("method") == "hooks/list":
            if config.get("hooks_not_json"):
                print("not json", flush=True)
                continue
            if config.get("hooks_bad_bytes"):
                sys.stdout.buffer.write(b"\\xff\\xfe\\n")
                sys.stdout.flush()
                continue
            lists = os.environ["FAKE_LOG"] + ".lists"
            with open(lists, "a") as counter:
                counter.write("x")
            if config.get("hooks_error") or (config.get("hooks_error_from") and len(open(lists).read()) >= config["hooks_error_from"]):
                print(json.dumps({{"id": request["id"], "error": {{"code": -32600, "message": "bad request"}}}}), flush=True)
                continue
            cwd = request["params"]["cwds"][0]
            hooks = [] if config.get("hooks_empty") else [guard_hook(cwd)]
            entries = [] if config.get("hooks_no_entry") else [{{"cwd": cwd, "warnings": [], "errors": [], "hooks": hooks}}]
            print(json.dumps({{"id": request["id"], "result": {{"data": entries}}}}), flush=True)
            return


if is_server:
    serve_hooks()
    sys.exit(0)


def touch_heartbeat(host, session_id):
    if config.get("no_heartbeat"):
        return
    state = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    directory = Path(state) / "hei5enbug-agent-setup" / "heartbeats"
    directory.mkdir(parents=True, exist_ok=True)
    if not config.get("event_only"):
        (directory / (host + "-" + session_id)).touch()
    if not config.get("legacy_only"):
        event = config.get("heartbeat_event", "PreToolUse" if host == "codex" else "UserPromptSubmit")
        (directory / (host + "-" + session_id + "." + event)).touch()


def mcp_listing(overrides):
    """Answer like codex mcp list --json: an override disables a server, and disabling a plugin's server without a
    placeholder of its transport fails like Codex's invalid transport."""
    servers = json.loads(config.get("mcp_list", json.dumps([
        {{"name": "aside", "enabled": True, "transport": {{"type": "stdio", "command": "aside-mcp"}}}},
        {{"name": "datadog", "enabled": True, "transport": {{"type": "streamable_http", "url": "https://example.com/mcp"}}}},
    ])))
    if not overrides or not isinstance(servers, list):
        return servers
    for server in servers:
        prefix = "mcp_servers." + str(server.get("name")) + "."
        keys = {{item[len(prefix):].split("=", 1)[0] for item in overrides if item.startswith(prefix)}}
        if "enabled" in keys and server.get("origin") == "plugin" and not keys & {{"command", "url"}}:
            sys.stderr.write("invalid transport in mcp_servers." + server["name"])
            sys.exit(1)
        if "enabled" in keys and server["name"] not in config.get("mcp_stays_enabled", []):
            server["enabled"] = False
    return servers + config.get("mcp_added_after", [])


if name == "codex" and "mcp" in sys.argv and sys.argv[sys.argv.index("mcp") + 1:sys.argv.index("mcp") + 2] == ["list"]:
    if config.get("mcp_exit"):
        sys.stderr.write(config.get("mcp_stderr", "fake mcp failure"))
        sys.exit(config["mcp_exit"])
    overrides = [sys.argv[index + 1] for index, item in enumerate(sys.argv[:sys.argv.index("mcp")]) if item == "-c"]
    print(json.dumps(mcp_listing(overrides)) if config.get("mcp_list", "[]").startswith(("[", "{{")) else config["mcp_list"])
    sys.exit(0)
if overlap := config.get("overlap"):
    started = Path(os.environ["FAKE_LOG"] + ".started")
    started.mkdir(exist_ok=True)
    (started / str(os.getpid())).touch()
    deadline = time.monotonic() + 30
    while len(list(started.iterdir())) < overlap:
        if time.monotonic() >= deadline:
            sys.exit("the other child did not start")
        time.sleep(0.01)
model_flag = "--model" if name == "claude" else "-m"
model = sys.argv[sys.argv.index(model_flag) + 1] if model_flag in sys.argv else None
if model in config.get("unavailable", []):
    if name == "claude":
        print(json.dumps({{"type": "result", "is_error": True,
                          "result": f"There's an issue with the selected model ({{model}}). It may not exist or you may not have access to it."}}))
        sys.exit(0)
    sys.exit(f"The '{{model}}' model is not supported")
for needle, code in config.get("exit_when", {{}}).items():
    if needle in stdin:
        sys.stderr.write("fake failure")
        sys.exit(code)
if config.get("sleep"):
    time.sleep(config["sleep"])
if config.get("exit"):
    sys.stderr.write("fake failure")
    sys.exit(config["exit"])
if name == "codex":
    argv = sys.argv[1:]
    if config.get("hooks_trust_after_exec"):
        Path(os.environ["FAKE_LOG"] + ".ran").touch()
    sandbox = argv[argv.index("-s") + 1] if "-s" in argv else next(
        (item.split("=", 1)[1].strip('"') for item in argv if item.startswith("sandbox_mode=")), None)
    if scratch is not None:
        sandbox = None
    if "-o" in argv and not any(needle in stdin for needle in config.get("no_answer_when", [])):
        Path(argv[argv.index("-o") + 1]).write_text(config.get("message", "codex answer"))
    if not config.get("no_thread"):
        thread_id = config.get("thread", "{thread}") + ("-" + Path(scratch).name if scratch and config.get("thread_per_run") else "")
        print(json.dumps({{"type": "thread.started", "thread_id": thread_id}}))
        touch_heartbeat("codex", thread_id)
    print(json.dumps({{"type": "turn.completed"}}))
    if not config.get("no_rollout"):
        home = Path(os.environ["CODEX_HOME"]) / "sessions" / "2026" / "10" / "12"
        home.mkdir(parents=True, exist_ok=True)
        lines = [json.dumps({{"type": "session_meta", "payload": {{"id": "x"}}}})]
        if config.get("exec_input"):
            lines.append(json.dumps({{"type": "response_item", "payload": {{"type": "custom_tool_call", "name": "exec", "input": config["exec_input"]}}}}))
        elif not config.get("no_tool_calls"):
            lines.append(json.dumps({{"type": "response_item", "payload": {{"type": "function_call", "name": "exec"}}}}))
        lines.append(json.dumps({{"type": "response_item", "payload": {{"type": "web_search_call"}}}}))
        for turn in config.get("turns", [{{"model": "gpt-6-luna", "effort": "high"}}]):
            turn = dict(turn)
            if scratch is None:
                turn.setdefault("sandbox_policy", {{"type": sandbox}})
            else:
                turn.setdefault("permission_profile", {{"type": "managed", "file_system": {{"type": "restricted", "entries": [
                    {{"path": {{"type": "special", "value": {{"kind": "root"}}}}, "access": "read"}},
                    {{"path": {{"type": "path", "path": scratch}}, "access": "write"}},
                ]}}, "network": "restricted"}})
            line = json.dumps({{"type": "turn_context", "payload": turn}})
            lines.append(line.replace("<scratch>", scratch) if scratch else line)
        rollout = home / ("rollout-2026-10-12T00-00-00-" + (thread_id if config.get("thread_per_run") else "{thread}") + ".jsonl")
        earlier = rollout.read_text() if "resume" in argv[:3] and rollout.exists() else ""
        rollout.write_text(earlier + "\\n".join(lines) + "\\n")
else:
    model = config.get("model", "claude-opus-5-6")
    touch_heartbeat("claude", sid)
    outcome = {{
        "type": "result", "is_error": config.get("is_error", False), "result": config.get("message", "claude answer"),
        "session_id": config.get("result_session", sid), "modelUsage": config.get("usage", {{model: {{}}}}),
    }}
    if scratch is None:
        print(json.dumps(outcome))
    else:
        init = {{"type": "system", "subtype": "init", "cwd": os.getcwd(), "claude_code_version": "2.1.325", "session_id": sid}}
        if not config.get("no_sandbox_status"):
            init["sandbox_status"] = config.get("sandbox_status", "connected")
        print(json.dumps([init, outcome] if not config.get("no_init") else [outcome]))
    if not config.get("no_transcript"):
        home = Path(os.environ["CLAUDE_CONFIG_DIR"]) / "projects" / "-some-project"
        home.mkdir(parents=True, exist_ok=True)
        lines = []
        for entry in config.get("entries", [{{"model": model, "effort": sys.argv[sys.argv.index("--effort") + 1] if config.get("echo_effort") else "high"}}]):
            record = {{"type": "assistant", "message": {{"model": entry.get("model")}}}}
            if "effort" in entry:
                record["effort"] = entry["effort"]
            lines.append(json.dumps(record))
        (home / (sid + ".jsonl")).write_text("\\n".join(lines) + "\\n")
if config.get("record_finish"):
    Path(os.environ["FAKE_LOG"] + f".{{os.getpid()}}.finished").write_text(str(time.monotonic_ns()))
'''


def with_heavy_choice(arguments) -> list[str]:
    """QA와 구현 작업자 실행(implementation, worker, worker 에이전트)은 무거운 명령 목록이나 --no-heavy-commands가 필요하므로, 둘 다 없으면 후자를 붙인다."""
    arguments = list(arguments)
    worker_agent = arguments[:1] == ["agent"] and arguments[arguments.index("--name") + 1] in role_runner_config.WORKER_AGENTS \
        if "--name" in arguments else False
    if (arguments[:1] in (["qa"], ["implementation"], ["worker"]) or worker_agent) \
            and not {"--remote-plan", "--no-heavy-commands"} & set(arguments):
        arguments.append("--no-heavy-commands")
    return arguments


class RoleRunnerTest(unittest.TestCase):
    def setUp(self):
        catalog = {model: {"supported_reasoning_levels": [{"effort": "high"}, {"effort": "xhigh"}]}
                   for model in ("gpt-6-luna", "gpt-6.2-sol", "gpt-6.1-terra", "gpt-6.1-sol", "gpt-6.3-astra", "gpt-demo-new", "codex-demo-new")}
        patcher = mock.patch.object(plugin_toggles, "host_catalog", return_value=(catalog, None))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()
        self.bin = self.base / "bin"
        self.bin.mkdir()
        body = FAKE_EXECUTABLE.format(python=sys.executable, thread=THREAD, session=SESSION)
        for name in ("codex", "claude"):
            path = self.bin / name
            path.write_text(body)
            path.chmod(0o755)
        self.workspace = self.base / "workspace"
        self.workspace.mkdir()
        self.assignment = self.base / "assignment.md"
        self.assignment.write_text("Find the answer.\nSECOND LINE\n")
        self.result = self.base / "result.md"
        self.instructions = self.base / "instructions.md"
        self.instructions.write_text("Answer with the evidence.\nINSTRUCTION LINE\n")
        self.log = self.base / "log.json"
        self.codex_home = self.base / "codex-home"
        self.claude_home = self.base / "claude-home"
        self.state_home = self.base / "state"

    def test_버전_접미사가_있는_모델의_미존재_오류만_인식한다(self):
        """@가 포함된 모델의 미존재 오류는 인식하고 네트워크 오류는 구분한다."""
        # Given
        errors = ("Model claude-demo-9@v1 not found", "Model 'claude-demo-9@v1' is not available",
                  "Model claude-demo-9@v1 failed: network timeout", "Model claude-demo-9@v1 permission denied")

        # When
        results = [role_runner_child.host_run_error(error, error).evidence.get("model_unavailable", False) for error in errors]

        # Then
        self.assertEqual([True, True, False, False], results)

    def test_고정한_검토_모델에도_사용자의_최신_금지가_우선한다(self):
        """고정 모델은 바로 쓰되 같은 세션에서 금지한 뒤에는 근거 문장을 보이며 다시 허용할 때까지 실행하지 않는다."""
        # Given
        model = "claude-fable-5-2"
        args = role_runner.build_parser().parse_args([
            "review", "--host", "claude", "--instructions", str(self.instructions),
            "--assignment", str(self.assignment), "--result", str(self.result),
        ])
        environment = {"CLAUDE_CONFIG_DIR": str(self.claude_home), "CLAUDE_PLUGIN_OPTION_REVIEW_MODEL": model,
                       "CLAUDE_CODE_SESSION_ID": "demo", "CLAUDECODE": "1"}
        transcript = self.claude_home / "projects" / "example" / "demo.jsonl"
        transcript.parent.mkdir(parents=True, exist_ok=True)
        prompts = ["Review this", "Do not use Fable", "Use Fable again"]
        results = []

        # When
        with mock.patch.dict(os.environ, environment, clear=True):
            for prompt in prompts:
                with transcript.open("a") as stream:
                    print(json.dumps({"type": "user", "message": {"role": "user", "content": prompt}}), file=stream)
                try:
                    results.append(role_runner.plan(args).model)
                except role_runner.UsageError as error:
                    results.append("blocked" if "prohibited" in str(error) and f'"{prompt}"' in str(error) else str(error))

        # Then
        self.assertEqual([model, "blocked", model], results)

    def test_review_옵션은_호스트의_새_GPT_모델을_실행한다(self):
        """review_model의 새 GPT 모델은 이전 고정 목록 밖이어도 실행한다."""
        # Given
        config = {"turns": [{"model": "gpt-demo-new", "effort": "high"}]}

        # When
        completed = self.run_runner("review", "--host", "claude", "--instructions", str(self.instructions),
                                    config=config, extra_env={"CLAUDE_PLUGIN_OPTION_REVIEW_MODEL": "gpt-demo-new"})

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual(self.codex_argv(model="gpt-demo-new"), self.logged()["argv"])

    def test_사용자가_요청한_목록의_GPT는_받고_숨긴_모델은_거부한다(self):
        """명시 요청한 모델이 호스트 목록에 있을 때만 실행하고 없으면 대체 없이 거부한다."""
        # Given
        config = {"turns": [{"model": "gpt-demo-new", "effort": "high"}], "catalog": ["gpt-demo-new"]}

        # When
        accepted = self.run_runner("scout", "--user-requested", "--model", "gpt-demo-new", config=config)
        refused = self.run_runner("scout", "--user-requested", "--model", "gpt-demo-hidden", config=config)

        # Then
        self.assertEqual(0, accepted.returncode, accepted.stderr)
        self.assertEqual(2, refused.returncode)
        self.assertIn("no fallback ran", refused.stderr)

    def test_모델_ID_구현_옵션은_선택한_GPT를_작업_칸에_사용한다(self):
        """구현 경로에 직접 지정한 GPT는 다른 worker 설정보다 우선한다."""
        # Given
        args = role_runner.build_parser().parse_args([
            "implementation", "--host", "claude", "--worker-cell", "closed", "--instructions", str(self.instructions),
            "--assignment", str(self.assignment), "--result", str(self.result), "--no-heavy-commands",
        ])
        env = {"CLAUDE_PLUGIN_OPTION_IMPLEMENTATION_WORKER": "gpt-demo-new", "HEI5ENBUG_CODEX_WORKER_MODEL": "gpt-6-luna"}

        # When
        with mock.patch.dict(os.environ, env):
            run = role_runner.plan(args)

        # Then
        self.assertEqual(("codex", "gpt-demo-new"), (run.runner, run.model))

    def test_새_접두사_구현_옵션은_목록에_있으면_Codex로_실행한다(self):
        """호스트가 추가한 새 모델 접두사도 구현 작업 칸에 그대로 전달한다."""
        # Given
        args = role_runner.build_parser().parse_args([
            "implementation", "--host", "claude", "--worker-cell", "closed", "--instructions", str(self.instructions),
            "--assignment", str(self.assignment), "--result", str(self.result), "--no-heavy-commands",
        ])

        # When
        with mock.patch.dict(os.environ, {"CLAUDE_PLUGIN_OPTION_IMPLEMENTATION_WORKER": "codex-demo-new"}):
            run = role_runner.plan(args)

        # Then
        self.assertEqual(("codex", "codex-demo-new"), (run.runner, run.model))

    def test_고정_경로는_두_호스트에서_다른_가족으로_대체하지_않는다(self):
        """명시한 가족이나 모델은 구현 대체 명령이 다른 모델로 바꾸지 않는다."""
        # Given
        cases = [("claude", {"CLAUDE_PLUGIN_OPTION_IMPLEMENTATION_WORKER": value})
                 for value in ("claude", "codex", "sonnet", "sol", "claude-demo-9", "gpt-demo-new")]
        cases.append(("codex", {"HEI5ENBUG_CODEX_WORKER_MODEL": "gpt-demo-new"}))

        # When
        failures = []
        for host, settings in cases:
            with self.subTest(host=host, settings=settings):
                args = role_runner.build_parser().parse_args([
                    "implementation", "--host", host, "--worker-cell", "closed", "--fallback",
                    "--instructions", str(self.instructions), "--assignment", str(self.assignment),
                    "--result", str(self.result), "--add-dir", str(self.workspace), "--no-heavy-commands",
                ])
                env = {"CLAUDE_CONFIG_DIR": str(self.claude_home), **settings}
                with mock.patch.dict(os.environ, env, clear=True), self.assertRaises(role_runner.UsageError) as failure:
                    role_runner.plan(args)
                failures.append(str(failure.exception))

        # Then
        self.assertEqual(len(cases), len(failures))
        self.assertTrue(all("stop" in message.lower() for message in failures))

    def test_고정_모델의_작업_칸은_두_호스트에서_다른_모델로_바뀌지_않는다(self):
        """명시한 Claude 모델과 Codex 모델은 작업 칸의 기본 모델로 바뀌지 않는다."""
        # Given
        cases = [("claude", {"CLAUDE_PLUGIN_OPTION_IMPLEMENTATION_WORKER": "claude-demo-9"}, "claude-demo-9"),
                 ("claude", {"CLAUDE_PLUGIN_OPTION_IMPLEMENTATION_WORKER": "sonnet"}, "claude-sonnet-5-6"),
                 ("claude", {"CLAUDE_PLUGIN_OPTION_IMPLEMENTATION_WORKER": "sol"}, "gpt-6.1-sol"),
                 ("codex", {"HEI5ENBUG_CODEX_WORKER_MODEL": "gpt-demo-new"}, "gpt-demo-new")]

        # When
        results = []
        for host, settings, expected in cases:
            with self.subTest(host=host, expected=expected):
                args = role_runner.build_parser().parse_args([
                    "implementation", "--host", host, "--worker-cell", "closed", "--instructions", str(self.instructions),
                    "--assignment", str(self.assignment), "--result", str(self.result), "--add-dir", str(self.workspace),
                    "--no-heavy-commands",
                ])
                with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(self.claude_home), **settings}, clear=True):
                    run = role_runner.plan(args)
                results.append(run.model)

        # Then
        self.assertEqual([case[2] for case in cases], results)

    def test_저장된_codex_경로는_환경_변수가_없어도_열린_작업의_GPT_모델을_고른다(self):
        """저장된 codex 경로는 환경 변수 없이도 열린 작업 칸의 GPT 모델을 선택한다."""
        # Given
        self.claude_home.mkdir()
        (self.claude_home / "settings.json").write_text(json.dumps({"pluginConfigs": {
            "hei5enbug-agent-setup@demo": {"options": {"implementation_worker": "codex"}},
        }}))
        args = role_runner.build_parser().parse_args([
            "implementation", "--host", "claude", "--worker-cell", "open", "--instructions", str(self.instructions),
            "--assignment", str(self.assignment), "--result", str(self.result), "--add-dir", str(self.workspace),
            "--no-heavy-commands",
        ])

        # When
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(self.claude_home)}, clear=True):
            run = role_runner.plan(args)

        # Then
        self.assertEqual(("gpt-6.3-astra", "high"), (run.model, run.effort))

    def test_사용할_수_없는_고정_구현_모델은_auto로_바꾸지_않는다(self):
        """목록에 없는 구현 모델은 작업 칸의 자동 모델 대신 중단한다."""
        # Given
        args = role_runner.build_parser().parse_args([
            "implementation", "--host", "claude", "--worker-cell", "closed", "--instructions", str(self.instructions),
            "--assignment", str(self.assignment), "--result", str(self.result), "--no-heavy-commands",
        ])

        # When
        with mock.patch.dict(os.environ, {"CLAUDE_PLUGIN_OPTION_IMPLEMENTATION_WORKER": "gpt-demo-hidden"}), \
                self.assertRaises(role_runner.UsageError) as failure:
            role_runner.plan(args)

        # Then
        self.assertIn("gpt-demo-hidden", str(failure.exception))
        self.assertIn("stop", str(failure.exception).lower())

    def test_직접_요청한_모델은_고정_옵션보다_우선하고_두_호스트에서_정확히_선택된다(self):
        """명시적으로 요청한 실행 모델은 고정 옵션을 덮되 다른 모델로 바꾸지 않는다."""
        # Given
        results = []
        settings = {"HEI5ENBUG_CODEX_WORKER_MODEL": "gpt-demo-new", "CLAUDE_CONFIG_DIR": str(self.claude_home)}

        # When
        for host in ("claude", "codex"):
            args = role_runner.build_parser().parse_args([
                "worker", "--host", host, "--model", "gpt-6.2-sol", "--user-requested",
                "--assignment", str(self.assignment), "--result", str(self.result), "--no-heavy-commands",
            ])
            with mock.patch.dict(os.environ, settings, clear=True):
                results.append(role_runner.plan(args).model)

        # Then
        self.assertEqual(["gpt-6.2-sol", "gpt-6.2-sol"], results)

    def test_두_호스트에서_없는_고정_Codex_worker_모델은_auto로_바꾸지_않는다(self):
        """목록에 없는 고정 Codex 모델은 어느 호스트에서도 자동 모델로 시작하지 않는다."""
        # Given
        errors = []
        settings = {"HEI5ENBUG_CODEX_WORKER_MODEL": "gpt-demo-hidden", "CLAUDE_CONFIG_DIR": str(self.claude_home)}

        # When
        for host in ("claude", "codex"):
            args = role_runner.build_parser().parse_args([
                "worker", "--host", host, "--model", "gpt-6-luna", "--assignment", str(self.assignment),
                "--result", str(self.result), "--no-heavy-commands",
            ])
            with mock.patch.dict(os.environ, settings, clear=True), self.assertRaises(role_runner.UsageError) as failure:
                role_runner.plan(args)
            errors.append(str(failure.exception))

        # Then
        self.assertTrue(all("gpt-demo-hidden" in error and "stop" in error.lower() for error in errors))

    def test_직접_요청한_고정_모델이_실패해도_다른_모델을_실행하지_않는다(self):
        """고정 설정을 덮는 사용자 모델이 실패하면 대체 모델을 실행하지 않는다."""
        # Given
        config = {"unavailable": ["gpt-6.2-sol"]}
        settings = {"HEI5ENBUG_CODEX_WORKER_MODEL": "gpt-demo-new"}

        # When
        completed = self.run_runner("worker", "--host", "codex", "--model", "gpt-6.2-sol", "--user-requested",
                                    config=config, extra_env=settings)

        # Then
        self.assertNotEqual(0, completed.returncode)
        self.assertTrue(self.executions())
        self.assertTrue(all(call["name"] == "codex" and call["argv"][call["argv"].index("-m") + 1] == "gpt-6.2-sol"
                            for call in self.executions()))

    def test_새_모델의_지원하지_않는_작업_칸_effort는_실행_전에_거부한다(self):
        """호스트가 high만 지원하는 모델에 작업 칸이 xhigh를 지정하면 실행하지 않는다."""
        # Given
        catalog = {"codex-demo-high": {"supported_reasoning_levels": [{"effort": "high"}]}}
        args = role_runner.build_parser().parse_args([
            "implementation", "--host", "claude", "--worker-cell", "closed-hard", "--instructions", str(self.instructions),
            "--assignment", str(self.assignment), "--result", str(self.result), "--no-heavy-commands",
        ])

        # When
        with mock.patch.object(plugin_toggles, "host_catalog", return_value=(catalog, None)), \
                mock.patch.dict(os.environ, {"CLAUDE_PLUGIN_OPTION_IMPLEMENTATION_WORKER": "codex-demo-high"}), \
                self.assertRaises(role_runner.UsageError) as failure:
            role_runner.plan(args)

        # Then
        self.assertIn("xhigh", str(failure.exception))

    def test_없는_Claude_review_모델은_기본값으로_한번_다시_시도한다(self):
        """모델을 찾을 수 없다는 오류에서만 review 기본 모델로 재시도하고 원인을 알린다."""
        # Given
        config = {"unavailable": ["claude-demo-9"], "turns": [{"model": "gpt-6.1-terra", "effort": "high"}]}

        # When
        completed = self.run_runner("review", "--host", "claude", "--instructions", str(self.instructions),
                                    config=config, extra_env={"CLAUDE_PLUGIN_OPTION_REVIEW_MODEL": "claude-demo-9"})

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertIn("claude-demo-9", completed.stderr)
        self.assertIn("may not exist", completed.stderr)
        self.assertEqual(self.codex_argv(model="gpt-6.1-terra"), self.logged()["argv"])

    def test_다른_Claude_실패에는_review_기본값으로_재시도하지_않는다(self):
        """모델을 찾을 수 없다는 오류가 아니면 기본 모델을 실행하지 않는다."""
        # Given
        config = {"exit_when": {"Find the answer": 1}}

        # When
        completed = self.run_runner("review", "--host", "claude", "--instructions", str(self.instructions),
                                    config=config, extra_env={"CLAUDE_PLUGIN_OPTION_REVIEW_MODEL": "claude-demo-9"})

        # Then
        self.assertNotEqual(0, completed.returncode)
        self.assertEqual(["claude"], [call["name"] for call in self.executions()])

    def test_저장된_검토_옵션의_없는_모델은_기본값으로_재시도한다(self):
        """환경 변수가 없는 저장 검토 모델의 미존재 오류도 기본값으로 한 번 재시도한다."""
        # Given
        self.claude_home.mkdir()
        (self.claude_home / "settings.json").write_text(json.dumps({"pluginConfigs": {
            "hei5enbug-agent-setup@demo": {"options": {"review_model": "claude-demo-9"}}
        }}))
        config = {"unavailable": ["claude-demo-9"], "turns": [{"model": "gpt-6.1-terra", "effort": "high"}]}

        # When
        completed = self.run_runner("review", "--host", "codex", "--instructions", str(self.instructions), config=config)

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertIn("Ignored review_model claude-demo-9", completed.stderr)
        self.assertEqual(self.codex_argv(model="gpt-6.1-terra"), self.logged()["argv"])

    def test_직접_요청한_검토_모델이_없으면_대체_실행하지_않는다(self):
        """직접 요청한 모델이 설정과 같아도 실패 시 기본 모델로 재시도하지 않는다."""
        # Given
        config = {"unavailable": ["claude-demo-9"]}

        # When
        completed = self.run_runner("review", "--host", "claude", "--instructions", str(self.instructions),
                                    "--model", "claude-demo-9", "--user-requested", config=config,
                                    extra_env={"CLAUDE_PLUGIN_OPTION_REVIEW_MODEL": "claude-demo-9"})

        # Then
        self.assertNotEqual(0, completed.returncode)
        self.assertEqual(["claude"], [call["name"] for call in self.executions()])

    def run_runner(self, *arguments, config=None, path=None, assignment=True, result=True, extra_env=None):
        command = [sys.executable, str(RUNNER), *with_heavy_choice(arguments)]
        if assignment:
            command += ["--assignment", str(self.assignment)]
        if result:
            command += ["--result", str(self.result)]
        return subprocess.run(command, cwd=self.workspace, env=self.runner_environment(config, path, extra_env),
                              capture_output=True, text=True, timeout=60)

    def runner_environment(self, config=None, path=None, extra_env=None):
        env = {
            "PATH": str(self.bin) if path is None else path,
            "HOME": str(self.base),
            "CODEX_HOME": str(self.codex_home),
            "CLAUDE_CONFIG_DIR": str(self.claude_home),
            "XDG_STATE_HOME": str(self.state_home),
            "FAKE_LOG": str(self.log),
            "FAKE_CONFIG": json.dumps(config or {}),
        }
        env.update(extra_env or {})
        return {key: value for key, value in env.items() if value is not None}

    def beat(self, host, session_id):
        """Plant the heartbeat the approval guard leaves for an earlier session."""
        heartbeat = self.state_home / "hei5enbug-agent-setup" / "heartbeats" / f"{host}-{session_id}"
        heartbeat.parent.mkdir(parents=True, exist_ok=True)
        heartbeat.touch()
        event = "PreToolUse" if host == "codex" else "UserPromptSubmit"
        heartbeat.with_name(heartbeat.name + "." + event).touch()

    def calls(self):
        """Every logged child call in order, including the MCP listing and the hook readiness call."""
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def logged(self):
        """The last child call: the assignment run, or the failing call when an earlier step stopped the runner."""
        return self.calls()[-1]

    def executions(self):
        """The logged exec calls, without the MCP listing and the app-server readiness calls."""
        return [call for call in self.calls() if not self.mcp_listing(call) and call["argv"][:1] != ["app-server"]]

    @staticmethod
    def mcp_listing(call):
        """Whether a logged call is a codex mcp list --json call, with or without disabling overrides."""
        argv = call["argv"]
        return "mcp" in argv and argv[argv.index("mcp"):argv.index("mcp") + 3] == ["mcp", "list", "--json"]

    def app_server_calls(self):
        """The logged hook readiness calls to codex app-server."""
        return [call for call in self.calls() if call["argv"][:1] == ["app-server"]]

    def status(self, completed):
        return json.loads(completed.stdout.strip().splitlines()[-1])

    def codex_argv(self, *, search=False, sandbox="read-only", model="gpt-6-luna", effort="high", add_dirs=(), mcp_off=True, output=None, validation=False):
        """The assignment run of a Codex child: the scoped exec resume of the preflight thread when it writes, else one fresh exec."""
        if sandbox == "workspace-write":
            return self.codex_resume_argv(
                search=search, sandbox=sandbox, model=model, effort=effort, roots=add_dirs, mcp_off=mcp_off, output=output,
            )
        return self.codex_start_argv(
            search=search, sandbox=sandbox, model=model, effort=effort, add_dirs=add_dirs, mcp_off=mcp_off, output=output,
            validation=validation,
        )

    def profile(self, writable=("<scratch>",), special=()):
        """A turn_context permission_profile that reads everything and writes the given paths and special locations.

        The token <scratch> stands for the run's own scratch folder, which the fake executable fills in."""
        entries = [{"path": {"type": "special", "value": {"kind": "root"}}, "access": "read"}]
        entries += [{"path": {"type": "path", "path": path}, "access": "write"} for path in writable]
        entries += [{"path": {"type": "special", "value": {"kind": kind}}, "access": "write"} for kind in special]
        return {"type": "managed", "file_system": {"type": "restricted", "entries": entries}, "network": "restricted"}

    def logged_scratch(self):
        """The scratch folder the last read-only Codex call was started with."""
        return next((call["scratch"] for call in reversed(self.calls()) if call["scratch"]), None)

    def sandbox_flags(self, sandbox, validation=False, resume=False):
        """The sandbox part of a Codex command: the scratch-folder profile of a read-only run, else the sandbox mode."""
        if sandbox == "read-only":
            table = f'{{extends=":read-only", filesystem={{{json.dumps("<scratch>")}="write"}}'
            table += ", network={enabled=true}}" if validation else "}"
            return ["-c", 'default_permissions="role-runner-scratch"', "-c", f"permissions.role-runner-scratch={table}", "--skip-git-repo-check"]
        return ["-c", f'sandbox_mode="{sandbox}"'] if resume else ["-s", sandbox]

    def codex_start_argv(self, *, search=False, sandbox="read-only", model="gpt-6-luna", effort="high", add_dirs=(), mcp_off=True, output=None, validation=False):
        """The fresh exec of a Codex child: the assignment of a read-only run, or the hook preflight of a writing run."""
        argv = ["--search"] if search else []
        argv += ["exec", "-m", model, "-c", f'model_reasoning_effort="{effort}"', *self.sandbox_flags(sandbox, validation), "-C", str(self.workspace)]
        argv += self.mcp_off_flags(mcp_off)
        argv += self.skills_off_flags(sandbox)
        for directory in add_dirs:
            argv += ["--add-dir", directory]
        return argv + ["--json", "-o", str(output or self.result), "-"]

    def mcp_off_flags(self, names=True):
        """The overrides for the fake's listed servers (True), the given (name, transport type) pairs, or none (False)."""
        names = (("aside", "stdio"), ("datadog", "streamable_http")) if names is True else (names or ())
        placeholder = {"stdio": 'command="hei5enbug-mcp-disabled"', "streamable_http": 'url="https://mcp-disabled.invalid/"'}
        return [
            item for name, kind in names
            for item in ("-c", f"mcp_servers.{name}.enabled=false", "-c", f"mcp_servers.{name}.{placeholder[kind]}")
        ]

    def skills_off_flags(self, sandbox):
        """The override that drops the host skill catalog, which only a read-only Codex run sends."""
        return ["-c", "skills.max_context_tokens=1"] if sandbox == "read-only" else []

    def codex_resume_argv(self, *, search=False, sandbox="read-only", model="gpt-6-luna", effort="high", roots=(), mcp_off=True, output=None, thread=THREAD, validation=False):
        argv = ["--search"] if search else []
        argv += ["exec", "resume", thread, "-m", model, "-c", f'model_reasoning_effort="{effort}"', *self.sandbox_flags(sandbox, validation, resume=True)]
        argv += self.mcp_off_flags(mcp_off)
        argv += self.skills_off_flags(sandbox)
        if roots:
            argv += ["-c", f"sandbox_workspace_write.writable_roots={json.dumps([str(Path(root).resolve()) for root in roots])}"]
        return argv + ["--json", "-o", str(output or self.result), "-"]

    def claude_argv(self, *, model="claude-opus-5-6", effort="high", writing=False, resume=None, add_dirs=(), validation=False):
        """A capability run on Claude: the read set and the read-only shell, plus edits in approved directories when it writes."""
        tools = ["Read", "Grep", "Glob", "Bash", *(["Edit", "Write"] if writing else [])]
        rules = [f"Edit(/{directory}/**)" for directory in add_dirs]
        allowed = ["Read", "Grep", "Glob", *SHELL_RULES, *(rules if writing else []), *(["Bash"] if writing or validation else [])]
        argv = ["-p"]
        if resume is not None:
            argv += ["--resume", resume]
        elif not writing:
            argv += ["--session-id", "<session>"]
        argv += ["--model", model, "--effort", effort, "--output-format", "json"]
        argv += [] if writing else ["--verbose", "--disable-slash-commands"]
        argv += ["--tools", *tools, "--strict-mcp-config", "--permission-mode", "dontAsk", "--allowedTools", *allowed]
        for directory in add_dirs:
            argv += ["--add-dir", directory]
        return argv if writing else argv + ["--settings", self.sandbox_json(validation)]

    def sandbox_json(self, validation=False):
        """The inline --settings JSON of a read-only Claude run, with <scratch> for the run's scratch folder."""
        hosts = ["pypi.org", "files.pythonhosted.org", "registry.npmjs.org"] if validation else []
        settings = {"sandbox": {
            "enabled": True, "failIfUnavailable": True, "allowUnsandboxedCommands": False, "excludedCommands": [],
            "filesystem": {"allowWrite": ["<scratch>"]}, "network": {"allowedDomains": hosts, "strictAllowlist": True},
        }}
        return json.dumps(settings, sort_keys=True)

    def claude_agent_argv(self, *, model="claude-sonnet-5-6", effort="high", writing=False, web=(), mcp=False, add_dirs=()):
        """An agent run on Claude: the read set, the shell list, web tools its definition lists, edits when it writes, and bare Bash with MCP."""
        tools = ["Read", "Grep", "Glob", "Bash", *web, *(["Edit", "Write"] if writing else [])]
        allowed = ["Read", "Grep", "Glob", *SHELL_RULES, *web]
        if writing:
            allowed += [f"Edit(/{d}/**)" for d in add_dirs]
        if writing or mcp:
            allowed += ["Bash"]
        if mcp:
            allowed += ["mcp__*"]
        argv = ["-p"] + ([] if writing else ["--session-id", "<session>"])
        argv += ["--model", model, "--effort", effort, "--output-format", "json"]
        argv += [] if writing else ["--verbose", "--disable-slash-commands"]
        argv += ["--tools", *tools]
        if not mcp:
            argv.append("--strict-mcp-config")
        argv += ["--permission-mode", "dontAsk", "--allowedTools", *allowed]
        for directory in add_dirs:
            argv += ["--add-dir", directory]
        return argv if writing else argv + ["--settings", self.sandbox_json()]

    def write(self, path: Path, text: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def write_declaration(self, path: Path, agents: dict) -> None:
        self.write(path, json.dumps({"version": 1, "agents": agents}))

    def use_declared_claude_plugin(self, agents: dict) -> Path:
        """Install a Claude plugin example-plugin whose model-roles.json declares agents and whose scout definition is planted."""
        install = self.base / "example-plugin"
        self.write_declaration(install / ".claude-plugin" / "model-roles.json", agents)
        self.write(install / "agents" / "scout.md", "---\nname: scout\ntools: Read, Grep\n---\n\nDECLARED BODY\n")
        installed = {"version": 2, "plugins": {"example-plugin@market": [{"scope": "user", "installPath": str(install)}]}}
        self.write(self.claude_home / "plugins" / "installed_plugins.json", json.dumps(installed))
        return install

    def test_scout는_읽기_전용_codex_exec_인자로_실행되고_검증된다(self):
        """scout는 고정된 읽기 전용 codex exec 인자로 실행되고 검증된 결과를 남긴다."""
        # Given
        arguments = ["scout"]

        # When
        completed = self.run_runner(*arguments)

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual(self.codex_argv(), self.logged()["argv"])
        self.assertEqual("codex answer", self.result.read_text())
        status = self.status(completed)
        self.assertEqual(
            {"role": "scout", "runner": "codex", "model": "gpt-6-luna", "effort": "high", "verified": True, "exit": 0},
            {key: status[key] for key in ("role", "runner", "model", "effort", "verified", "exit")},
        )
        self.assertEqual(1, status["evidence"]["turns"])

    def test_researcher는_최상위_search_플래그로_codex를_실행한다(self):
        """researcher는 codex 바로 뒤에 --search를 두고 exec 뒤에는 두지 않는다."""
        # Given
        arguments = ["researcher"]

        # When
        completed = self.run_runner(*arguments)

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        argv = self.logged()["argv"]
        self.assertEqual(self.codex_argv(search=True), argv)
        self.assertEqual(1, argv.count("--search"))
        self.assertLess(argv.index("--search"), argv.index("exec"))

    def test_worker는_workspace_write와_승인된_add_dir만_넘긴다(self):
        """worker는 workspace-write 샌드박스와 받은 --add-dir 각각만 넘긴다."""
        # Given
        directories = [str(self.base / "one"), str(self.base / "two")]
        arguments = ["worker", "--add-dir", directories[0], "--add-dir", directories[1]]

        # When
        completed = self.run_runner(*arguments)

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual(self.codex_argv(sandbox="workspace-write", add_dirs=directories), self.logged()["argv"])

    def test_worker는_난이도에_따라_고른_worker_모델_두_개만__model_옵션으로_받는다(self):
        """worker 역할은 기본 gpt-6-luna 외에 레지스트리의 worker 모델 gpt-6.3-astra를 --model로 받아 실행하고 검증한다."""
        # Given
        config = {"turns": [{"model": "gpt-6.3-astra", "effort": "high"}]}

        # When
        completed = self.run_runner("worker", "--model", "gpt-6.3-astra", config=config)

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual(self.codex_argv(model="gpt-6.3-astra", sandbox="workspace-write"), self.logged()["argv"])
        status = self.status(completed)
        self.assertEqual(("gpt-6.3-astra", True), (status["model"], status["verified"]))

    def test_implementation_대체는_난이도에_따라_gpt_6_luna로_실행할_수_있다(self):
        """Claude 호스트의 implementation 대체에 --model gpt-6-luna를 주면 레지스트리의 gpt-6.3-astra 대신 실행한다."""
        # Given
        directory = str(self.base / "approved")
        config = {"turns": [{"model": "gpt-6-luna", "effort": "high"}]}
        arguments = ["implementation", "--host", "claude", "--fallback", "--model", "gpt-6-luna", "--add-dir", directory,
                     "--instructions", str(self.instructions)]

        # When
        completed = self.run_runner(*arguments, config=config)

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual(self.codex_argv(model="gpt-6-luna", sandbox="workspace-write", add_dirs=[directory]), self.logged()["argv"])

    def test_명세와_난이도로_정한_작업_칸은_두_호스트에서_같은_모델과_대체를_고른다(self):
        """명세와 난이도로 고른 네 작업 칸의 기본 및 대체 모델과 사고 강도가 두 호스트에서 일치한다."""
        # Given
        routes = {
            "closed": (("gpt-6-luna", "high"), ("claude-sonnet-5-6", "high")),
            "closed-hard": (("gpt-6.1-terra", "xhigh"), ("claude-sonnet-5-6", "high")),
            "open": (("claude-haiku-5-5", "medium"), ("claude-opus-5-6", "high")),
            "open-hard": (("claude-haiku-5-5", "medium"), ("claude-opus-5-6", "high")),
        }
        parser = role_runner_config.build_parser()
        common = ["implementation", "--instructions", str(self.instructions), "--add-dir", str(self.workspace),
                  "--assignment", str(self.assignment), "--result", str(self.result), "--no-heavy-commands"]
        settings = {
            "CLAUDE_PLUGIN_OPTION_IMPLEMENTATION_WORKER": "auto",
            "HEI5ENBUG_CODEX_WORKER_MODEL": "auto",
            "HEI5ENBUG_CODEX_WORKER_EFFORT": "high",
        }

        # When
        selected = {}
        with mock.patch.dict(os.environ, settings):
            for host in ("claude", "codex"):
                for cell in routes:
                    for fallback in (False, True):
                        args = parser.parse_args([*common, "--host", host, "--worker-cell", cell,
                                                  *(["--fallback"] if fallback else [])])
                        run = role_runner.plan(args)
                        selected[host, cell, fallback] = (run.model, run.effort)

        # Then
        for host in ("claude", "codex"):
            for cell, (primary, fallback) in routes.items():
                self.assertEqual(primary, selected[host, cell, False])
                self.assertEqual(fallback, selected[host, cell, True])

    def test_열린_작업_칸의_첫_대체는_Opus이고_마지막_대체는_Astra이다(self):
        """열린 두 작업 칸은 --fallback에서 claude-opus-5-6, --last-fallback에서 gpt-6.3-astra를 고르고 닫힌 칸은 마지막 대체를 거부한다."""
        # Given
        parser = role_runner_config.build_parser()
        common = ["implementation", "--host", "claude", "--instructions", str(self.instructions),
                  "--add-dir", str(self.workspace), "--assignment", str(self.assignment),
                  "--result", str(self.result), "--no-heavy-commands"]
        settings = {"CLAUDE_PLUGIN_OPTION_IMPLEMENTATION_WORKER": "auto", "HEI5ENBUG_CODEX_WORKER_MODEL": "auto"}

        # When
        selected = {}
        with mock.patch.dict(os.environ, settings):
            for cell in ("open", "open-hard"):
                for flag in ("--fallback", "--last-fallback"):
                    run = role_runner.plan(parser.parse_args([*common, "--worker-cell", cell, flag]))
                    selected[cell, flag] = (run.runner, run.model, run.effort, run.fallback)

        # Then
        for cell in ("open", "open-hard"):
            self.assertEqual(("claude", "claude-opus-5-6", "high", True), selected[cell, "--fallback"])
            self.assertEqual(("codex", "gpt-6.3-astra", "high", True), selected[cell, "--last-fallback"])

    def test_마지막_대체는_마지막_대체가_없는_칸과_첫_대체_동시_사용과_고정_경로를_거부한다(self):
        """--last-fallback은 닫힌 칸, --fallback과의 동시 사용, 고정된 작업 경로에서 사용법 오류로 끝나고 아무것도 시작하지 않는다."""
        # Given
        base = ("implementation", "--host", "claude", "--instructions", str(self.instructions),
                "--add-dir", str(self.workspace))
        cases = (
            ((*base, "--worker-cell", "closed", "--last-fallback"), {}, "last fallback"),
            ((*base, "--worker-cell", "open", "--fallback", "--last-fallback"), {}, "--last-fallback"),
            ((*base, "--worker-cell", "open", "--last-fallback"),
             {"CLAUDE_PLUGIN_OPTION_IMPLEMENTATION_WORKER": "claude"}, "fixed"),
        )

        for arguments, env, expected in cases:
            with self.subTest(arguments=arguments[3:], env=env):
                # When
                result = self.run_runner(*arguments, extra_env=env)

                # Then
                self.assertEqual(2, result.returncode, result.stderr)
                self.assertIn(expected, result.stderr)
                self.assertFalse(self.log.exists())

    def test_Claude_전용_경로는_작업_칸을_지정해도_다른_계열로_대체하지_않는다(self):
        """Claude 전용 경로는 작업 칸을 지정해도 교차 계열 대체를 거부한다."""
        # Given
        args = ("implementation", "--host", "claude", "--worker-cell", "open-hard",
                "--instructions", str(self.instructions), "--add-dir", str(self.workspace))

        # When
        result = self.run_runner(*args, "--fallback", extra_env={
            "CLAUDE_PLUGIN_OPTION_IMPLEMENTATION_WORKER": "claude",
        })

        # Then
        self.assertEqual(2, result.returncode, result.stderr)
        self.assertIn("fixed", result.stderr)
        self.assertIn("stop", result.stderr)
        self.assertFalse(self.log.exists())

    def test_GPT_고정_경로는_두_호스트에서_선택한_GPT_모델로_시작한다(self):
        """Codex 가족 또는 고정 GPT 모델은 각 작업 칸에서 GPT 모델을 선택한다."""
        # Given
        cases = (
            ("claude", "auto", "closed", "gpt-6-luna", "high"),
            ("claude", "gpt-6.1-terra", "closed-hard", "gpt-6.1-terra", "xhigh"),
            ("claude", "auto", "open", "gpt-6.3-astra", "high"),
            ("claude", "auto", "open-hard", "gpt-6.3-astra", "high"),
            ("codex", "gpt-6-luna", "closed", "gpt-6-luna", "xhigh"),
            ("codex", "gpt-6.1-terra", "closed-hard", "gpt-6.1-terra", "xhigh"),
            ("codex", "gpt-6.2-sol", "open", "gpt-6.2-sol", "xhigh"),
            ("codex", "gpt-6.1-terra", "open-hard", "gpt-6.1-terra", "xhigh"),
        )
        parser = role_runner_config.build_parser()

        for host, gpt_model, cell, expected, effort in cases:
            with self.subTest(host=host, gpt_model=gpt_model, cell=cell):
                args = parser.parse_args([
                    "implementation", "--host", host, "--worker-cell", cell,
                    "--instructions", str(self.instructions), "--add-dir", str(self.workspace),
                    "--assignment", str(self.assignment), "--result", str(self.result), "--no-heavy-commands",
                ])
                settings = {
                    "CLAUDE_PLUGIN_OPTION_IMPLEMENTATION_WORKER": "codex",
                    "HEI5ENBUG_CODEX_WORKER_MODEL": gpt_model,
                    "HEI5ENBUG_CODEX_WORKER_EFFORT": "xhigh",
                }
                # When
                with mock.patch.dict(os.environ, settings):
                    run = role_runner.plan(args)

                # Then
                self.assertEqual(("codex", expected, effort, False), (run.runner, run.model, run.effort, run.fallback))

    def test_worker_모델_선택은_worker_대상에만_열려_있다(self):
        """worker, implementation, worker 에이전트는 worker 모델만 --model로 받고, 검토 목록과 gpt-sol 고정값 밖 모델 gpt-5.6-luna은 scout, reviewer, researcher, agent에서 종료 코드 2이다."""
        # Given
        cases = [
            ["scout", "--model", "gpt-5.6-luna"],
            ["reviewer", "--model", "gpt-5.6-luna"],
            ["researcher", "--model", "gpt-5.6-luna"],
            ["worker", "--model", "gpt-5.6-luna"],
            ["reviewer", "--model", "gpt-6.3-astra"],
            ["reviewer", "--model", "claude-fable-5-2"],
            ["reviewer", "--model", "gpt-5.6-terra", "--user-requested"],
            ["agent", "--name", "hei5enbug-agent-setup:scout", "--fallback", "--model", "gpt-5.6-luna"],
        ]

        # When
        codes = [self.run_runner(*arguments).returncode for arguments in cases]

        # Then
        self.assertEqual([2] * len(cases), codes)

    def test_reviewer는_기본_모델로_Terra를_쓴다(self):
        """reviewer에 --model이 없으면 gpt-6.1-terra로 codex exec를 실행한다."""
        # Given
        config = {"turns": [{"model": "gpt-6.1-terra", "effort": "high"}]}

        # When
        completed = self.run_runner("reviewer", config=config)

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual(self.codex_argv(model="gpt-6.1-terra"), self.logged()["argv"])
        self.assertEqual("gpt-6.1-terra", self.status(completed)["model"])

    def test_reviewer는_GPT_모델을_지정하면_scout와_같은_방식으로_실행된다(self):
        """reviewer에 GPT 모델 ID를 주면 그 모델로 읽기 전용 codex exec를 실행한다."""
        # Given
        config = {"turns": [{"model": "gpt-6.1-sol", "effort": "high"}]}

        # When
        completed = self.run_runner("reviewer", "--model", "gpt-6.1-sol", config=config)

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual(self.codex_argv(model="gpt-6.1-sol"), self.logged()["argv"])

    def test_reviewer에_준_이미지는_Codex_exec에_첨부하고_프롬프트가_그_경로를_알려_준다(self):
        """검토자가 그림이 보여 주는 값을 볼 수 없으면 그림을 되풀이한 문장을 못 찾으므로, --image 파일을 codex exec -i로 첨부한다."""
        # Given
        image = self.base / "demo-chart.png"
        image.write_bytes(b"\x89PNG\r\n\x1a\n")
        config = {"turns": [{"model": "gpt-6.1-sol", "effort": "high"}]}

        # When
        completed = self.run_runner("reviewer", "--model", "gpt-6.1-sol", "--image", str(image), config=config)

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        argv = self.logged()["argv"]
        self.assertEqual(["exec", "-i", str(image)], argv[:3])
        self.assertEqual(self.codex_argv(model="gpt-6.1-sol"), [argv[0], *argv[3:]])
        self.assertIn(str(image), self.logged()["stdin"])

    def test_reviewer에_준_이미지는_Claude_실행에서_그_폴더를_읽기_허용하고_프롬프트가_알려_준다(self):
        """Claude 검토자는 Read 도구로 그림을 읽으므로, 이미지가 있는 폴더를 --add-dir로 열고 프롬프트에 경로를 적는다."""
        # Given
        folder = self.base / "figures"
        folder.mkdir()
        image = folder / "demo-chart.png"
        image.write_bytes(b"\x89PNG\r\n\x1a\n")
        config = {"turns": [{"model": "claude-opus-5-6", "effort": "high"}]}

        # When
        completed = self.run_runner("reviewer", "--model", "claude-opus-5-6", "--image", str(image), config=config)

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        argv = self.logged()["argv"]
        self.assertEqual(str(folder), argv[argv.index("--add-dir") + 1])
        self.assertIn(str(image), self.logged()["stdin"])

    def test_이미지_옵션은_reviewer가_아니거나_파일이_없으면_사용_오류이다(self):
        """읽을 수 없는 파일을 첨부한 척 실행하면 검토가 그림을 본 것처럼 보이므로, 없는 파일과 reviewer 밖의 --image는 실행 전에 종료 코드 2로 거부한다."""
        # Given
        image = self.base / "demo-chart.png"
        image.write_bytes(b"\x89PNG\r\n\x1a\n")
        cases = [["reviewer", "--model", "gpt-6.1-sol", "--image", str(self.base / "missing.png")],
                 ["scout", "--image", str(image)]]

        # When
        outcomes = [self.run_runner(*case).returncode for case in cases]

        # Then
        self.assertEqual([2, 2], outcomes)
        self.assertFalse(self.log.exists())

    def test_reviewer와_review_설정은_호스트가_제공하는_GPT_모델을_받는다(self):
        """reviewer 인자와 review 설정 모두 호스트가 제공하는 모델을 받는다."""
        # Given
        sol = PINS["gpt-sol"]
        self.assertNotIn(sol, role_runner.REVIEW_MODELS)
        self.assertEqual(role_runner_config.REVIEWER_MODELS, (*role_runner.REVIEW_MODELS, sol))
        config = {"turns": [{"model": sol, "effort": "high"}]}

        # When
        accepted = self.run_runner("reviewer", "--model", sol, config=config)
        accepted_argv = self.logged()["argv"]
        review_default = self.run_runner(
            "review", "--host", "claude", "--instructions", str(self.instructions),
            config={"turns": [{"model": sol, "effort": "high"}]}, extra_env={"HEI5ENBUG_REVIEW_MODEL": sol},
        )

        # Then
        self.assertEqual(0, accepted.returncode, accepted.stderr)
        self.assertEqual(self.codex_argv(model=sol), accepted_argv)
        self.assertEqual(0, review_default.returncode, review_default.stderr)
        self.assertEqual(self.codex_argv(model=sol), self.logged()["argv"])

    def test_reviewer는_Claude_모델을_지정하면_claude_p로_실행하고_프롬프트를_표준_입력으로_받는다(self):
        """reviewer에 Claude 모델 ID를 주면 읽기 전용 claude -p 인자로 실행하고 결과 글을 저장한다."""
        # Given
        arguments = ["reviewer", "--model", "claude-opus-5-6"]

        # When
        completed = self.run_runner(*arguments)

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        logged = self.logged()
        self.assertEqual("claude", logged["name"])
        self.assertEqual(
            [
                "-p", "--session-id", "<session>", "--model", "claude-opus-5-6", "--effort", "high", "--output-format", "json",
                "--verbose", "--disable-slash-commands", "--tools", "Read", "Grep", "Glob", "--strict-mcp-config", "--permission-mode", "dontAsk",
                "--allowedTools", "Read", "Grep", "Glob", "--settings", self.sandbox_json(),
            ],
            logged["argv"],
        )
        self.assertIn("Find the answer.", logged["stdin"])
        self.assertEqual("claude answer", self.result.read_text())
        status = self.status(completed)
        self.assertEqual(("claude", "claude-opus-5-6", True), (status["runner"], status["model"], status["verified"]))

    def test_모든_역할의_인자에는_금지된_플래그가_없다(self):
        """어떤 역할도 cd, --ephemeral, --dangerously-*, danger-full-access, 샌드박스 -c 덮어쓰기를 넘기지 않는다."""
        # Given
        cases = [
            (["scout"], None),
            (["researcher"], None),
            (["worker", "--add-dir", str(self.base)], None),
            (["reviewer"], {"turns": [{"model": "gpt-6.1-terra", "effort": "high"}]}),
            (["reviewer", "--model", "claude-opus-5-6"], None),
        ]

        # When
        collected = []
        for arguments, config in cases:
            self.run_runner(*arguments, config=config)
            collected.append(self.logged()["argv"])

        # Then
        for argv in collected:
            text = " ".join(argv)
            self.assertNotIn("cd", argv)
            self.assertNotIn("--ephemeral", argv)
            self.assertNotIn("--dangerously", text)
            self.assertNotIn("danger-full-access", text)
            sandboxes = [argv[index + 1] for index, item in enumerate(argv) if item == "-s"]
            self.assertTrue(all(value in ("read-only", "workspace-write") for value in sandboxes), sandboxes)
            configs = [argv[index + 1] for index, item in enumerate(argv) if item in ("-c", "--config")]
            allowed = (
                "model_reasoning_effort=", "sandbox_mode=", "mcp_servers.", "sandbox_workspace_write.writable_roots=",
                "skills.max_context_tokens=", "default_permissions=", "permissions.role-runner-scratch=",
            )
            self.assertTrue(all(item.startswith(allowed) for item in configs), configs)
            self.assertTrue(all("workspace-write" in item or "read-only" in item for item in configs if item.startswith("sandbox_mode=")))

    def test_자식_환경에_역할_환경변수가_들어간다(self):
        """자식 프로세스는 실행한 역할 이름을 HEI5ENBUG_ASSIGNED_ROLE로 받는다."""
        # Given
        roles = ["scout", "researcher", "worker"]

        # When
        seen = []
        for role in roles:
            self.run_runner(role)
            seen.append(self.logged()["role"])

        # Then
        self.assertEqual(roles, seen)

    def test_자식은_현재_작업_폴더에서_실행된다(self):
        """실행기는 현재 작업 폴더를 세션 폴더로 쓴다."""
        # Given
        arguments = ["scout"]

        # When
        self.run_runner(*arguments)

        # Then
        self.assertEqual(str(self.workspace), self.logged()["cwd"])

    def test_프롬프트는_역할_문장과_역할_정의와_할당_순서로_표준_입력에_들어간다(self):
        """표준 입력은 compose_prompt가 만든 글과 같다."""
        # Given
        expected = role_runner.compose_prompt("scout", self.assignment.read_text(), REPO_ROOT)

        # When
        self.run_runner("scout")

        # Then
        self.assertEqual(expected, self.logged()["stdin"])

    def test_compose_prompt는_역할마다_문장과_역할_정의_본문과_할당을_담는다(self):
        """scout, researcher, reviewer 프롬프트는 역할 문장, 프런트매터 없는 정의 본문, 할당을 담고 Assigned workers 절은 담지 않는다."""
        # Given
        roles = ["scout", "researcher", "reviewer"]

        # When
        prompts = {role: role_runner.compose_prompt(role, "ASSIGNMENT TEXT", REPO_ROOT) for role in roles}

        # Then
        for role, prompt in prompts.items():
            definition = {"scout": "scout", "researcher": "scout", "reviewer": "reviewer"}[role]
            body = (REPO_ROOT / "agents" / f"{definition}.md").read_text().split("---", 2)[2].strip()
            self.assertTrue(prompt.startswith(role_runner.ROLE_SENTENCES[role]), role)
            self.assertIn(body, prompt)
            self.assertNotIn("model: ", prompt)
            self.assertNotIn("tools: ", prompt)
            self.assertNotIn("## Assigned workers", prompt)
            self.assertTrue(prompt.rstrip().endswith("## Assignment\n\nASSIGNMENT TEXT"), role)

    def test_compose_prompt의_역할_문장은_계약된_뜻을_담는다(self):
        """역할 문장은 에이전트 금지, 커밋 금지, 네트워크 규칙, 반환 계약을 각 역할에 맞게 적는다."""
        # Given
        sentences = role_runner.ROLE_SENTENCES

        # When
        scout, researcher, reviewer, worker = (sentences[role] for role in ("scout", "researcher", "reviewer", "worker"))

        # Then
        self.assertIn("read-only scout", scout)
        self.assertIn("use no network", scout)
        self.assertIn("read-only public researcher", researcher)
        self.assertIn("only the web search tool and no shell network", researcher)
        self.assertIn('assigned reviewer under the "Assigned workers" rules', reviewer)
        self.assertIn("return findings only under the role's output contract", reviewer)
        self.assertIn('assigned worker under the "Assigned workers" rules', worker)
        self.assertIn("edit only the allowed paths", worker)
        for sentence in (scout, researcher, reviewer, worker):
            self.assertIn("start no agents, make no commit or push", sentence)

    def test_compose_prompt는_worker에만_Assigned_workers_절을_담는다(self):
        """worker 프롬프트는 역할 정의 본문 뒤, 할당 앞에 session_context의 Assigned workers 절을 담는다."""
        # Given
        section = session_context.assigned_workers_section(REPO_ROOT)

        # When
        prompt = role_runner.compose_prompt("worker", "ASSIGNMENT TEXT", REPO_ROOT)

        # Then
        self.assertIn(section, prompt)
        self.assertLess(prompt.index("Execute the implementation task"), prompt.index(section))
        self.assertLess(prompt.index(section), prompt.index("## Assignment"))
        self.assertTrue(prompt.startswith(role_runner.ROLE_SENTENCES["worker"]))

    def test_compose_prompt는_알_수_없는_역할을_거부한다(self):
        """역할 목록에 없는 이름은 ValueError로 거부한다."""
        # Given
        role = "designer"

        # When
        with self.assertRaises(ValueError) as caught:
            role_runner.compose_prompt(role, "x", REPO_ROOT)

        # Then
        self.assertIn("designer", str(caught.exception))

    def test_스크립트의_검토_모델_옵션은_Terra와_Sol을_포함한다(self):
        """검토 설정은 기본 Terra를 포함하고 Astra와 명령 전용 Sol을 제외한다."""
        # Given
        pins = {"claude-fable-5-2", "claude-opus-5-6", "claude-sonnet-5-6", "claude-haiku-5-5", "gpt-6-luna", "gpt-6.1-terra"}

        # When
        listed = set(role_runner.REVIEW_MODELS)

        # Then
        self.assertEqual(pins, listed)
        self.assertEqual(6, len(role_runner.REVIEW_MODELS))
        self.assertIn(role_runner.DEFAULT_REVIEW_MODEL, listed)
        self.assertIn(role_runner.ROLE_MODEL, listed)

    def test_rollout의_모델이_다르면_종료_코드_4이고_결과를_폐기한다(self):
        """turn_context 모델이 기대와 다르면 종료 코드 4를 반환하고 결과 파일을 남기지 않는다."""
        # Given
        config = {"turns": [{"model": "gpt-6.2-astra", "effort": "high"}]}

        # When
        completed = self.run_runner("scout", config=config)

        # Then
        self.assertEqual(4, completed.returncode)
        self.assertFalse(self.result.exists())
        status = self.status(completed)
        self.assertEqual((False, 4), (status["verified"], status["exit"]))

    def test_rollout의_effort가_다르면_종료_코드_4이다(self):
        """turn_context effort가 high가 아니면 종료 코드 4를 반환한다."""
        # Given
        config = {"turns": [{"model": "gpt-6-luna", "effort": "xhigh"}]}

        # When
        completed = self.run_runner("scout", config=config)

        # Then
        self.assertEqual(4, completed.returncode)
        self.assertFalse(self.result.exists())

    def test_turn_context_하나라도_다르면_종료_코드_4이다(self):
        """여러 turn_context 중 하나만 달라도 종료 코드 4를 반환한다."""
        # Given
        good = {"model": "gpt-6-luna", "effort": "high"}
        config = {"turns": [good, good, {"model": "gpt-6-luna"}]}

        # When
        completed = self.run_runner("scout", config=config)

        # Then
        self.assertEqual(4, completed.returncode)

    def test_모든_turn_context가_맞으면_여러_개여도_통과한다(self):
        """turn_context가 여러 개여도 모두 기대값이면 검증된다."""
        # Given
        good = {"model": "gpt-6-luna", "effort": "high"}
        config = {"turns": [good, good, good]}

        # When
        completed = self.run_runner("scout", config=config)

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual(3, self.status(completed)["evidence"]["turns"])

    def test_turn_context가_없으면_종료_코드_4이다(self):
        """rollout에 turn_context가 없으면 증거가 없어 종료 코드 4이다."""
        # Given
        config = {"turns": []}

        # When
        completed = self.run_runner("scout", config=config)

        # Then
        self.assertEqual(4, completed.returncode)
        self.assertFalse(self.result.exists())

    def test_rollout_파일이_없으면_종료_코드_4이다(self):
        """thread_id에 맞는 rollout 파일이 없으면 종료 코드 4이다."""
        # Given
        config = {"no_rollout": True}

        # When
        completed = self.run_runner("scout", config=config)

        # Then
        self.assertEqual(4, completed.returncode)
        self.assertFalse(self.result.exists())

    def test_thread_started_이벤트가_없으면_종료_코드_4이다(self):
        """표준 출력에 thread.started가 없으면 종료 코드 4이다."""
        # Given
        config = {"no_thread": True}

        # When
        completed = self.run_runner("scout", config=config)

        # Then
        self.assertEqual(4, completed.returncode)
        self.assertFalse(self.result.exists())

    def test_다른_스레드의_rollout은_증거로_쓰지_않는다(self):
        """thread_id가 다른 rollout 파일만 있으면 종료 코드 4이다."""
        # Given
        other = self.codex_home / "sessions" / "2026" / "10" / "12"
        other.mkdir(parents=True)
        (other / "rollout-2026-10-12T00-00-00-other-thread.jsonl").write_text(
            json.dumps({"type": "turn_context", "payload": {"model": "gpt-6-luna", "effort": "high"}}) + "\n"
        )
        config = {"no_rollout": True}

        # When
        completed = self.run_runner("scout", config=config)

        # Then
        self.assertEqual(4, completed.returncode)

    def test_turn_context의_쓰기_가능_경로가_scratch_외에_더_있으면_종료_코드_4이고_결과를_폐기한다(self):
        """scout은 scratch 폴더만 쓸 수 있어야 하므로 turn_context가 작업 폴더도 쓸 수 있으면 종료 코드 4이고 결과를 남기지 않는다."""
        # Given
        config = {"turns": [{"model": "gpt-6-luna", "effort": "high", "permission_profile": self.profile(writable=["/tmp/work/demo-a"])}]}

        # When
        completed = self.run_runner("scout", config=config)

        # Then
        self.assertEqual(4, completed.returncode)
        self.assertFalse(self.result.exists())

    def test_turn_context에_쓰기_제한_정보가_없으면_종료_코드_4이다(self):
        """permission_profile이 없거나 비었거나 제한 없는 종류면 쓰기 제한을 확인할 수 없어 종료 코드 4이다."""
        cases = [
            {"model": "gpt-6-luna", "effort": "high", "permission_profile": None},
            {"model": "gpt-6-luna", "effort": "high", "permission_profile": {}},
            {"model": "gpt-6-luna", "effort": "high", "permission_profile": {"type": "disabled"}},
            {"model": "gpt-6-luna", "effort": "high", "permission_profile": {"type": "managed", "file_system": {"type": "unrestricted"}}},
            {"model": "gpt-6-luna", "effort": "high", "sandbox_policy": {"type": "read-only"}, "permission_profile": None},
        ]
        for turn in cases:
            with self.subTest(turn=turn):
                # Given
                config = {"turns": [turn]}

                # When
                completed = self.run_runner("scout", config=config)

                # Then
                self.assertEqual(4, completed.returncode)
                self.assertFalse(self.result.exists())

    def test_쓰기_역할의_turn_context는_workspace_write이면_통과한다(self):
        """worker는 workspace-write로 실행하므로 그 sandbox를 가진 turn_context는 검증을 통과한다."""
        # Given
        config = {"turns": [{"model": "gpt-6-luna", "effort": "high", "sandbox_policy": {"type": "workspace-write"}}]}

        # When
        completed = self.run_runner("worker", config=config)

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        argv = self.logged()["argv"]
        self.assertIn('sandbox_mode="workspace-write"', argv)

    def test_codex_resume은_resume_하위_명령과_sandbox_설정으로_실행하고_세션을_evidence에_남긴다(self):
        """scout을 --resume으로 이으면 codex exec resume에 -c sandbox_mode와 모델·effort 설정을 넘기고 thread를 evidence에 남긴다."""
        self.beat("codex", THREAD)

        # When
        completed = self.run_runner("scout", "--resume", THREAD)

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual(self.codex_resume_argv(), self.logged()["argv"])
        self.assertEqual(THREAD, self.status(completed)["evidence"]["session"])

    def with_service_tier(self, argv, tier="fast"):
        """The argument list with the service tier override placed right after the reasoning effort override."""
        effort = next(index for index, item in enumerate(argv) if item.startswith("model_reasoning_effort="))
        return [*argv[: effort + 1], "-c", f'service_tier="{tier}"', *argv[effort + 1 :]]

    def test_service_tier_fast는_새_codex_실행에_service_tier_설정을_더한다(self):
        """--service-tier fast를 주면 읽기 전용 Codex 실행은 effort 설정 뒤에 -c service_tier="fast"를 받고 상태 줄에 티어가 남는다."""
        # When
        completed = self.run_runner("scout", "--service-tier", "fast")

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual(self.with_service_tier(self.codex_argv()), self.logged()["argv"])
        self.assertEqual("fast", self.status(completed)["service_tier"])

    def test_service_tier_fast는_codex_resume과_쓰기_실행의_사전_점검에도_service_tier_설정을_더한다(self):
        """이어 가기 한 번과 쓰기 역할의 사전 점검 exec와 resume까지 Codex 실행 세 번이 모두 같은 설정을 받는다."""
        # Given
        directory = self.base / "shared"
        directory.mkdir()
        self.beat("codex", THREAD)

        # When
        resumed = self.run_runner("scout", "--resume", THREAD, "--service-tier", "fast")
        resumed_argv = self.logged()["argv"]
        writing = self.run_runner("worker", "--add-dir", str(directory), "--service-tier", "fast")

        # Then
        self.assertEqual(0, resumed.returncode, resumed.stderr)
        self.assertEqual(self.with_service_tier(self.codex_resume_argv()), resumed_argv)
        self.assertEqual(0, writing.returncode, writing.stderr)
        tiered = [call["argv"] for call in self.executions() if 'service_tier="fast"' in call["argv"]]
        self.assertEqual(3, len(tiered))
        self.assertEqual(self.with_service_tier(self.codex_resume_argv(sandbox="workspace-write", roots=[directory])), self.logged()["argv"])

    def test_service_tier_없이는_codex_명령에_service_tier가_없다(self):
        """옵션이 없으면 새 실행도 이어 가기도 service_tier 설정이 없고 상태 줄에 티어 항목이 없다."""
        # Given
        self.beat("codex", THREAD)

        # When
        fresh = self.run_runner("scout")
        fresh_calls = self.executions()
        resumed = self.run_runner("scout", "--resume", THREAD)

        # Then
        self.assertEqual((0, 0), (fresh.returncode, resumed.returncode))
        self.assertFalse(any(item.startswith("service_tier=") for call in [*fresh_calls, self.logged()] for item in call["argv"]))
        self.assertNotIn("service_tier", self.status(fresh))

    def test_service_tier_fast는_claude_실행의_명령을_바꾸지_않는다(self):
        """Claude 모델 실행은 옵션이 있어도 없을 때와 같은 인자로 실행되고 service_tier를 받지 않는다."""
        # Given
        config = {"entries": [{"model": "claude-opus-5-6", "effort": "high"}]}
        arguments = ["reviewer", "--model", "claude-opus-5-6"]

        # When
        completed = self.run_runner(*arguments, "--service-tier", "fast", config=config)

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual(self.claude_argv(writing=False)[:6], self.logged()["argv"][:6])
        self.assertFalse(any("service_tier" in item for item in self.logged()["argv"]))

    def test_service_tier는_fast_외의_값을_허용하는_값을_알리며_종료_코드_2로_거부한다(self):
        """--service-tier slow는 자식을 띄우지 않고 종료 코드 2이며 허용되는 값 fast를 이름으로 알린다."""
        # When
        completed = self.run_runner("scout", "--service-tier", "slow")

        # Then
        self.assertEqual(2, completed.returncode)
        self.assertIn("fast", completed.stderr)
        self.assertIn("slow", completed.stderr)
        self.assertFalse(self.log.exists())

    def test_codex_service_tier_설정은_옵션_없이_Codex_실행에만_티어를_더한다(self):
        """환경 변수와 저장된 옵션이 fast이면 옵션 없는 Codex 실행이 티어를 받고, default는 아무것도 더하지 않으며, Claude 실행은 그대로다."""
        # Given
        saved = self.claude_home / "settings.json"
        saved.parent.mkdir(parents=True, exist_ok=True)
        saved.write_text(json.dumps({"pluginConfigs": {"hei5enbug-agent-setup@demo": {"options": {"codex_service_tier": "fast"}}}}))
        config = {"entries": [{"model": "claude-opus-5-6", "effort": "high"}]}

        # When
        from_saved = self.run_runner("scout")
        saved_argv = self.logged()["argv"]
        overridden = self.run_runner("scout", extra_env={"HEI5ENBUG_CODEX_SERVICE_TIER": "default"})
        override_argv = self.logged()["argv"]
        from_env = self.run_runner("scout", extra_env={"HEI5ENBUG_CODEX_SERVICE_TIER": "fast"})
        claude = self.run_runner("reviewer", "--model", "claude-opus-5-6", config=config)

        # Then
        self.assertEqual(self.with_service_tier(self.codex_argv()), saved_argv)
        self.assertEqual("fast", self.status(from_saved)["service_tier"])
        self.assertEqual(self.codex_argv(), override_argv)
        self.assertNotIn("service_tier", self.status(overridden))
        self.assertEqual("fast", self.status(from_env)["service_tier"])
        self.assertFalse(any("service_tier" in item for item in self.logged()["argv"]))
        self.assertNotIn("service_tier", self.status(claude))

    def test_허용되지_않는_codex_service_tier_설정은_자식을_띄우지_않고_종료_코드_2로_알린다(self):
        """환경 변수 값이 fast도 default도 아니면 종료 코드 2이고 허용 값을 알리며 Codex를 시작하지 않는다."""
        # When
        completed = self.run_runner("scout", extra_env={"HEI5ENBUG_CODEX_SERVICE_TIER": "slow"})

        # Then
        self.assertEqual(2, completed.returncode)
        self.assertIn("default or fast", completed.stderr)
        self.assertFalse(self.log.exists())

    def test_codex_resume의_researcher는_최상위_search_플래그를_유지한다(self):
        """researcher를 --resume으로 이어도 --search는 exec resume 앞에 그대로 붙는다."""
        self.beat("codex", THREAD)

        # When
        completed = self.run_runner("researcher", "--resume", THREAD)

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual(self.codex_resume_argv(search=True), self.logged()["argv"])

    def test_codex_resume의_쓰기_역할은_승인된_add_dir을_writable_roots로_넘긴다(self):
        """worker를 --resume으로 이을 때 승인된 디렉터리는 sandbox_workspace_write.writable_roots로 넘기고 --add-dir은 넘기지 않는다."""
        # Given
        directory = self.base / "shared"
        directory.mkdir()
        self.beat("codex", THREAD)

        # When
        completed = self.run_runner("worker", "--resume", THREAD, "--add-dir", str(directory))

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual(self.codex_resume_argv(sandbox="workspace-write", roots=[directory]), self.logged()["argv"])
        self.assertNotIn("--add-dir", self.logged()["argv"])

    def test_codex_resume에서도_turn_context의_쓰기_가능_경로가_scratch_외에_더_있으면_종료_코드_4이다(self):
        """resume한 실행의 turn_context가 scratch 외의 경로도 쓸 수 있으면 종료 코드 4이고 결과를 남기지 않는다."""
        # Given
        config = {"turns": [{"model": "gpt-6-luna", "effort": "high", "permission_profile": self.profile(writable=["/tmp/work/demo-a"])}]}
        self.beat("codex", THREAD)

        # When
        completed = self.run_runner("scout", "--resume", THREAD, config=config)

        # Then
        self.assertEqual(4, completed.returncode)
        self.assertFalse(self.result.exists())

    def test_Claude의_modelUsage에_다른_모델이_있으면_종료_코드_4이고_결과를_쓰지_않는다(self):
        """modelUsage에 기대 모델 외의 키가 있으면 종료 코드 4이고 결과를 저장하지 않는다."""
        # Given
        config = {"usage": {"claude-opus-5-6": {}, "claude-haiku-5-5": {}}}

        # When
        completed = self.run_runner("reviewer", "--model", "claude-opus-5-6", config=config)

        # Then
        self.assertEqual(4, completed.returncode)
        self.assertFalse(self.result.exists())

    def test_Claude의_modelUsage가_다른_모델이면_종료_코드_4이다(self):
        """modelUsage가 기대 모델이 아닌 모델만 담으면 종료 코드 4이다."""
        # Given
        config = {"usage": {"claude-sonnet-5-6": {}}}

        # When
        completed = self.run_runner("reviewer", "--model", "claude-opus-5-6", config=config)

        # Then
        self.assertEqual(4, completed.returncode)

    def test_Claude_transcript의_모델이_다르면_종료_코드_4이다(self):
        """assistant 항목 하나라도 모델이 다르면 종료 코드 4이다."""
        # Given
        good = {"model": "claude-opus-5-6", "effort": "high"}
        config = {"entries": [good, {"model": "claude-haiku-5-5", "effort": "high"}]}

        # When
        completed = self.run_runner("reviewer", "--model", "claude-opus-5-6", config=config)

        # Then
        self.assertEqual(4, completed.returncode)
        self.assertFalse(self.result.exists())

    def test_Claude_transcript의_effort가_다르거나_없으면_종료_코드_4이다(self):
        """assistant 항목의 effort가 high가 아니거나 없으면 종료 코드 4이다."""
        # Given
        wrong = {"entries": [{"model": "claude-opus-5-6", "effort": "xhigh"}]}
        missing = {"entries": [{"model": "claude-opus-5-6"}]}

        # When
        outcomes = [
            self.run_runner("reviewer", "--model", "claude-opus-5-6", config=config).returncode
            for config in (wrong, missing)
        ]

        # Then
        self.assertEqual([4, 4], outcomes)

    def test_Claude_transcript가_없거나_assistant_항목이_없으면_종료_코드_4이다(self):
        """transcript 파일이 없거나 assistant 항목이 없으면 종료 코드 4이다."""
        # Given
        absent = {"no_transcript": True}
        empty = {"entries": []}

        # When
        outcomes = [
            self.run_runner("reviewer", "--model", "claude-opus-5-6", config=config).returncode
            for config in (absent, empty)
        ]

        # Then
        self.assertEqual([4, 4], outcomes)

    def test_Claude가_오류를_보고하면_종료_코드_3이다(self):
        """is_error가 true인 결과는 실행 불가로 보고 종료 코드 3이다."""
        # Given
        config = {"is_error": True, "message": "usage limit"}

        # When
        completed = self.run_runner("reviewer", "--model", "claude-opus-5-6", config=config)

        # Then
        self.assertEqual(3, completed.returncode)
        self.assertFalse(self.result.exists())

    def test_답변이_없으면_검증된_기록만으로_성공하지_않는다(self):
        """모델 기록이 맞아도 답변이 없거나 공백뿐이면 검증 실패로 처리한다."""
        for arguments, message in (
            (["scout"], ""),
            (["scout"], " \n"),
            (["reviewer", "--model", "claude-opus-5-6"], None),
            (["reviewer", "--model", "claude-opus-5-6"], ""),
            (["reviewer", "--model", "claude-opus-5-6"], " \n"),
        ):
            with self.subTest(arguments=arguments, message=message):
                # Given
                config = {"message": message}

                # When
                completed = self.run_runner(*arguments, config=config)

                # Then
                self.assertEqual(4, completed.returncode)
                self.assertFalse(self.status(completed)["verified"])
                self.assertFalse(self.result.exists())

    def test_결과_경로가_할당_파일이면_실행하지_않고_원본을_보존한다(self):
        """결과 경로가 할당 파일 자체나 그 심볼릭 링크이면 사용 오류로 거부한다."""
        for alias in (False, True):
            with self.subTest(alias=alias):
                # Given
                original = self.assignment.read_text()
                result = self.assignment
                if alias:
                    result = self.base / "assignment-link.md"
                    result.symlink_to(self.assignment)

                # When
                completed = self.run_runner("scout", "--result", str(result), result=False)

                # Then
                self.assertEqual(2, completed.returncode)
                self.assertEqual(original, self.assignment.read_text())
                self.assertFalse(self.log.exists())

    def test_결과_경로가_디렉터리이면_상태_JSON으로_사용_오류를_알린다(self):
        """결과 파일 대신 디렉터리를 지정하면 자식 실행 전에 종료 코드 2를 반환한다."""
        # Given
        self.result.mkdir()

        # When
        completed = self.run_runner("scout")

        # Then
        self.assertEqual(2, completed.returncode)
        self.assertEqual(2, self.status(completed)["exit"])
        self.assertTrue(self.result.is_dir())
        self.assertFalse(self.log.exists())

    def test_사용_오류는_종료_코드_2이다(self):
        """역할 규칙을 어긴 인자와 빠진 인자는 모두 종료 코드 2이고 자식을 실행하지 않는다."""
        # Given
        cases = [
            dict(arguments=["planner"]),
            dict(arguments=["scout", "--model", "gpt-6-luna"]),
            dict(arguments=["worker", "--model", "gpt-6.1-sol"]),
            dict(arguments=["reviewer", "--add-dir", str(self.base)]),
            dict(arguments=["scout", "--add-dir", str(self.base)]),
            dict(arguments=["reviewer", "--model", "gpt-5.4"]),
            dict(arguments=["reviewer", "--model", "opus"]),
            dict(arguments=["scout", "--timeout", "0"]),
            dict(arguments=["scout", "--timeout", "soon"]),
            dict(arguments=["scout", "--unknown"]),
            dict(arguments=["scout"], assignment=False),
            dict(arguments=["scout"], result=False),
            dict(arguments=[]),
        ]

        # When
        outcomes = []
        for case in cases:
            outcomes.append(
                self.run_runner(
                    *case["arguments"], assignment=case.get("assignment", True), result=case.get("result", True)
                ).returncode
            )

        # Then
        self.assertEqual([2] * len(cases), outcomes)
        self.assertFalse(self.log.exists())

    def test_할당_파일이_없으면_종료_코드_2이다(self):
        """존재하지 않는 할당 파일은 사용 오류이다."""
        # Given
        self.assignment.unlink()

        # When
        completed = self.run_runner("scout")

        # Then
        self.assertEqual(2, completed.returncode)
        self.assertEqual(2, self.status(completed)["exit"])

    def test_실행기가_없으면_종료_코드_3이다(self):
        """codex가 PATH에 없으면 종료 코드 3이다."""
        # Given
        empty = self.base / "empty"
        empty.mkdir()

        # When
        completed = self.run_runner("scout", path=str(empty))

        # Then
        self.assertEqual(3, completed.returncode)
        self.assertFalse(self.result.exists())
        self.assertFalse(self.status(completed)["verified"])

    def test_실행기가_0이_아닌_코드로_끝나면_종료_코드_3이고_결과를_폐기한다(self):
        """자식이 0이 아닌 코드로 끝나면 종료 코드 3이고 결과 파일을 남기지 않는다."""
        # Given
        config = {"exit": 7}

        # When
        completed = self.run_runner("scout", config=config)

        # Then
        self.assertEqual(3, completed.returncode)
        self.assertFalse(self.result.exists())
        self.assertIn("fake failure", completed.stderr)

    def test_시간_초과이면_자식을_끝내고_종료_코드_3이다(self):
        """제한 시간을 넘기면 자식 프로세스를 강제로 끝내고 종료 코드 3이다."""
        # Given
        config = {"sleep": 60}

        # When
        started = time.monotonic()
        completed = self.run_runner("scout", "--timeout", "3", config=config)
        elapsed = time.monotonic() - started

        # Then
        self.assertEqual(3, completed.returncode)
        self.assertIn("codex exceeded the 3 second timeout", completed.stderr)
        self.assertLess(elapsed, 30)
        pid = self.logged()["pid"]
        alive = True
        for _ in range(50):
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                alive = False
                break
            time.sleep(0.1)
        self.assertFalse(alive)
        self.assertFalse(self.result.exists())

    def test_표준_출력의_마지막_줄은_상태_JSON_한_줄이다(self):
        """표준 출력 마지막 줄은 계약된 키를 모두 가진 JSON 한 줄이다."""
        # Given
        arguments = ["scout"]

        # When
        completed = self.run_runner(*arguments)

        # Then
        status = self.status(completed)
        self.assertEqual(
            {"role", "capability", "agent", "fallback", "runner", "model", "effort", "verified", "evidence", "exit"},
            set(status),
        )
        self.assertEqual((None, False), (status["capability"], status["fallback"]))

    def test_capability는_host에_맞는_entry를_고르고_읽기_전용_codex_인자로_실행한다(self):
        """investigation을 Claude 호스트에서 실행하면 Luna high를 읽기 전용 codex exec로 실행한다."""
        # Given
        arguments = ["investigation", "--host", "claude", "--instructions", str(self.instructions)]

        # When
        completed = self.run_runner(*arguments)

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual(self.codex_argv(), self.logged()["argv"])
        status = self.status(completed)
        self.assertEqual(
            ("investigation", None, False, "codex", "gpt-6-luna", "high", True),
            (
                status["capability"], status["role"], status["fallback"], status["runner"], status["model"],
                status["effort"], status["verified"],
            ),
        )
        self.assertIn("You are an assigned worker for the investigation capability", self.logged()["stdin"])

    def test_capability는_host에_맞는_entry를_고르고_읽기_전용_claude_인자로_실행한다(self):
        """review를 Codex 호스트에서 실행하면 Opus high를 읽기 전용 claude -p로 실행하고 effort를 entry 값으로 검증한다."""
        # Given
        config = {"entries": [{"model": "claude-opus-5-6", "effort": "high"}]}
        arguments = ["review", "--host", "codex", "--fallback", "--instructions", str(self.instructions)]

        # When
        completed = self.run_runner(*arguments, config=config)

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual(self.claude_argv(effort="high"), self.logged()["argv"])
        status = self.status(completed)
        self.assertEqual(("claude", "claude-opus-5-6", "high"), (status["runner"], status["model"], status["effort"]))

    def test_쓰기_capability의_codex_실행은_workspace_write와_entry_effort를_쓴다(self):
        """language를 Claude 호스트에서 실행하면 고정된 모델 high를 workspace-write codex exec로 실행한다."""
        # Given
        config = {"turns": [{"model": LANGUAGE_CODEX_MODEL, "effort": "high"}]}
        arguments = ["language", "--host", "claude", "--instructions", str(self.instructions)]

        # When
        completed = self.run_runner(*arguments, config=config)

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual(
            self.codex_argv(model=LANGUAGE_CODEX_MODEL, effort="high", sandbox="workspace-write"),
            self.logged()["argv"],
        )

    def test_쓰기_capability의_claude_실행은_승인된_add_dir의_편집_규칙과_dontAsk를_쓴다(self):
        """Codex의 기본 design 경로는 Opus xhigh를 dontAsk로 실행하고 편집 허용은 승인된 디렉터리 규칙만 쓴다."""
        # Given
        directory = str(self.base / "approved")
        arguments = ["design", "--host", "codex", "--add-dir", directory, "--instructions", str(self.instructions)]

        # When
        completed = self.run_runner(*arguments, config={"entries": [{"model": "claude-opus-5-6", "effort": "xhigh"}]})

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual(self.claude_argv(effort="xhigh", writing=True, add_dirs=[directory]), self.logged()["argv"])

    def test_Codex_implementation_대체는_Haiku_medium를_실행기로_실행한다(self):
        """Codex 호스트의 implementation --fallback은 claude-haiku-5-5를 medium으로 쓰기 허용 디렉터리 규칙과 함께 실행하고 기록으로 검증한다."""
        # Given
        directory = str(self.base / "approved")
        arguments = ["implementation", "--host", "codex", "--fallback", "--add-dir", directory, "--instructions", str(self.instructions)]

        # When
        completed = self.run_runner(*arguments, config={"model": "claude-haiku-5-5", "entries": [{"model": "claude-haiku-5-5", "effort": "medium"}]})

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual(self.claude_argv(model="claude-haiku-5-5", effort="medium", writing=True, add_dirs=[directory]), self.logged()["argv"])
        status = self.status(completed)
        self.assertEqual((True, "implementation", "claude-haiku-5-5"), (status["fallback"], status["capability"], status["model"]))

    def test_Claude_쓰기_capability는_add_dir_없이는_실행하지_않고_종료_코드_2이다(self):
        """design의 Codex 기본 경로는 편집할 디렉터리 --add-dir이 없으면 자식을 띄우지 않고 종료 코드 2이다."""
        # Given
        arguments = ["design", "--host", "codex", "--instructions", str(self.instructions)]

        # When
        completed = self.run_runner(*arguments)

        # Then
        self.assertEqual(2, completed.returncode, completed.stderr)
        self.assertIn("--add-dir", completed.stderr)
        self.assertFalse(self.log.exists())

    def test_capability의_add_dir은_두_호스트_명령에_모두_넘어간다(self):
        """설계 기본 및 단순 수정 경로와 언어 경로는 지정된 모델과 사고 강도로 실행하고 --add-dir을 전달한다."""
        directory = str(self.base / "one")
        cases = [
            (
                ["design", "--host", "codex"], {"entries": [{"model": "claude-opus-5-6", "effort": "xhigh"}]},
                self.claude_argv(effort="xhigh", writing=True, add_dirs=[directory]),
            ),
            (
                ["design", "--host", "claude", "--model", "claude-sonnet-5-6"],
                {"model": "claude-sonnet-5-6", "entries": [{"model": "claude-sonnet-5-6", "effort": "high"}]},
                self.claude_argv(model="claude-sonnet-5-6", writing=True, add_dirs=[directory]),
            ),
            (
                ["design", "--host", "codex", "--model", "gpt-6.1-terra"],
                {"turns": [{"model": "gpt-6.1-terra", "effort": "xhigh"}]},
                self.codex_argv(model="gpt-6.1-terra", effort="xhigh", sandbox="workspace-write", add_dirs=[directory]),
            ),
            (
                ["language", "--host", "claude"], {"turns": [{"model": LANGUAGE_CODEX_MODEL, "effort": "high"}]},
                self.codex_argv(
                    model=LANGUAGE_CODEX_MODEL, effort="high", sandbox="workspace-write", add_dirs=[directory],
                ),
            ),
        ]
        for target, config, expected in cases:
            with self.subTest(target=target):
                # Given
                arguments = [*target, "--add-dir", directory, "--instructions", str(self.instructions)]

                # When
                completed = self.run_runner(*arguments, config=config)

                # Then
                self.assertEqual(0, completed.returncode, completed.stderr)
                self.assertEqual(expected, self.logged()["argv"])

    def test_fallback은_capability의_fallback_entry를_고른다(self):
        """design의 Claude 호스트 fallback은 Sol xhigh를 workspace-write codex exec로 실행하고 fallback을 true로 보고한다."""
        # Given
        config = {"turns": [{"model": "gpt-6.1-sol", "effort": "xhigh"}]}
        arguments = ["design", "--host", "claude", "--fallback", "--instructions", str(self.instructions)]

        # When
        completed = self.run_runner(*arguments, config=config)

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual(
            self.codex_argv(model="gpt-6.1-sol", sandbox="workspace-write", effort="xhigh"), self.logged()["argv"],
        )
        status = self.status(completed)
        self.assertEqual((True, "design", "gpt-6.1-sol"), (status["fallback"], status["capability"], status["model"]))

    def test_via가_agent인_entry는_실행하지_않고_종료_코드_2이다(self):
        """Codex implementation을 포함해 primary entry가 via agent이면 실행기는 자식을 띄우지 않고 via 값을 알리며 종료 코드 2를 반환한다."""
        cases = [
            ["implementation", "--host", "claude"], ["implementation", "--host", "codex"],
            ["design", "--host", "claude"], ["design", "--host", "codex", "--fallback"],
        ]
        for target in cases:
            with self.subTest(target=target):
                # Given
                arguments = [*target, "--instructions", str(self.instructions)]

                # When
                completed = self.run_runner(*arguments)

                # Then
                self.assertEqual(2, completed.returncode)
                self.assertIn("via 'agent'", completed.stderr)
                self.assertEqual(2, self.status(completed)["exit"])
                self.assertFalse(self.log.exists())

    def test_user_requested는_via가_agent인_primary를_entry의_모델과_요청한_effort로_실행기에서_실행한다(self):
        """Codex investigation의 primary는 via agent이지만 --user-requested --effort xhigh는 entry의 모델 luna와 xhigh로 실행하고 기록으로 검증한다."""
        # Given
        config = {"turns": [{"model": "gpt-6-luna", "effort": "xhigh"}]}
        arguments = ["investigation", "--host", "codex", "--user-requested", "--effort", "xhigh", "--instructions", str(self.instructions)]

        # When
        completed = self.run_runner(*arguments, config=config)

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual(self.codex_argv(model="gpt-6-luna", effort="xhigh"), self.logged()["argv"])
        status = self.status(completed)
        self.assertEqual(
            ("codex", "gpt-6-luna", "xhigh", True, True, 0),
            (status["runner"], status["model"], status["effort"], status["verified"], status["user_requested"], status["exit"]),
        )

    def test_user_requested_없이는_via가_agent인_primary에_effort만_줘도_종료_코드_2이다(self):
        """플래그가 없으면 Codex investigation primary는 --effort xhigh를 줘도 via agent로 거부하고 자식을 띄우지 않는다."""
        # Given
        arguments = ["investigation", "--host", "codex", "--effort", "xhigh", "--instructions", str(self.instructions)]

        # When
        completed = self.run_runner(*arguments)

        # Then
        self.assertEqual(2, completed.returncode)
        self.assertIn("via 'agent'", completed.stderr)
        self.assertFalse(self.log.exists())

    def test_agent는_fallback_없이는_실행하지_않고_종료_코드_2이다(self):
        """agent 모드는 --fallback이 없으면 자식을 띄우지 않고 종료 코드 2이다."""
        # Given
        arguments = ["agent", "--name", "hei5enbug-agent-setup:scout"]

        # When
        completed = self.run_runner(*arguments)

        # Then
        self.assertEqual(2, completed.returncode)
        self.assertIn("--fallback", completed.stderr)
        self.assertFalse(self.log.exists())

    def test_agent는_Claude_레지스트리_정의의_본문으로_gpt_대체를_읽기_전용_codex_exec로_실행한다(self):
        """Claude 호스트의 scout 에이전트 대체는 frontmatter를 뺀 정의 본문과 Assigned workers 절을 담고, 웹 도구를 나열해 --search를 붙인다."""
        # Given
        arguments = ["agent", "--name", "hei5enbug-agent-setup:scout", "--fallback"]
        config = {"turns": [{"model": "gpt-6-luna", "effort": "high"}]}

        # When
        completed = self.run_runner(*arguments, config=config)

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual(self.codex_argv(search=True), self.logged()["argv"])
        prompt = self.logged()["stdin"]
        body = (REPO_ROOT / "agents" / "scout.md").read_text(encoding="utf-8").split("---", 2)[2].strip()
        self.assertTrue(prompt.startswith(role_runner.ROLE_SENTENCES["worker"]))
        self.assertIn(body, prompt)
        self.assertIn("## Assigned workers", prompt)
        self.assertTrue(prompt.endswith("## Assignment\n\nFind the answer.\nSECOND LINE\n"))
        status = self.status(completed)
        self.assertEqual(
            ("hei5enbug-agent-setup:scout", True, "codex", "gpt-6-luna", "high"),
            (status["agent"], status["fallback"], status["runner"], status["model"], status["effort"]),
        )

    def test_advisor는_두_호스트의_대체_모델을_순서대로_실행한다(self):
        """Advisor는 Codex에서 Claude CLI로 시작하며 각 호스트에서 정해진 순서의 모델을 시도한다."""
        # Given
        cases = [
            (("advisor", "--host", "codex", "--model", "claude-fable-5-2", "--user-requested"),
             ["claude-fable-5-2", "claude-opus-5-6", "gpt-6.3-astra"]),
            (("agent", "--host", "claude", "--name", "hei5enbug-agent-setup:advisor", "--fallback"),
             ["gpt-6.3-astra", "claude-opus-5-6"]),
            (("advisor", "--host", "claude", "--fallback", "--main-is-opus"),
             ["gpt-6.3-astra"]),
        ]
        for args, models in cases:
            with self.subTest(host=args[2], args=args):
                self.log.unlink(missing_ok=True)
                effort = "high" if models[-1] == "gpt-6.3-astra" else "xhigh"
                config = {"unavailable": models[:-1], "echo_effort": True,
                          "turns": [{"model": models[-1], "effort": effort}]}

                # When
                completed = self.run_runner(*args, config=config)

                # Then
                self.assertEqual(0, completed.returncode, completed.stderr)
                requested = []
                for call in self.executions():
                    cli, argv = call["name"], call["argv"]
                    flag = "--model" if cli == "claude" else "-m"
                    requested.append(argv[argv.index(flag) + 1])
                    self.assertIn("One recommendation with its reason.", call["stdin"])
                    self.assertNotIn("## Assigned workers", call["stdin"])
                self.assertEqual(models, requested)
                if args[2] == "codex":
                    self.assertEqual("-p", self.executions()[0]["argv"][0])
                status = self.status(completed)
                self.assertEqual(("advisor", True, models[-1], effort),
                                 (status["role"], status["fallback"], status["model"], status["effort"]))

    def test_advisor는_첫_호스트를_시작하지_못하면_다음_모델을_실행한다(self):
        """첫 호스트의 실행 파일이 없으면 다음 모델로 넘어간다."""
        # Given
        (self.bin / "codex").unlink()

        # When
        completed = self.run_runner("advisor", "--host", "claude", "--fallback", config={"echo_effort": True})

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertIn("gpt-6.3-astra unavailable; trying claude-opus-5-6", completed.stderr)
        self.assertEqual("claude-opus-5-6", self.status(completed)["model"])
        self.assertEqual(["claude"], [call["name"] for call in self.executions()])

    def test_advisor는_시간_초과나_프롬프트_구성_실패에_대체_모델을_실행하지_않는다(self):
        """시간 초과, 프롬프트 구성 실패, 사용량 제한에는 대체 모델을 시작하지 않는다."""
        # Given
        arguments = ("advisor", "--host", "codex", "--model", "claude-fable-5-2", "--user-requested")
        cases = (((), {"is_error": True, "message": "usage limit"}, "usage limit", 1),
                 (("--timeout", "1"), {"sleep": 10}, "exceeded the 1 second timeout", 1),
                 ((), {}, "Cannot compose the prompt", 0))
        for options, config, message, attempts in cases:
            with self.subTest(message=message):
                self.log.unlink(missing_ok=True)
                if attempts == 0:
                    self.assignment.write_bytes(b"\xff")

                # When
                completed = self.run_runner(*arguments, *options, config=config)

                # Then
                self.assertEqual(3, completed.returncode, completed.stderr)
                self.assertIn(message, completed.stderr)
                self.assertNotIn("unavailable; trying", completed.stderr)
                self.assertEqual("claude-fable-5-2", self.status(completed)["model"])
                self.assertEqual(attempts, len(self.executions()) if self.log.exists() else 0)

    def test_agent는_쓰기_에이전트의_gpt_대체에_승인된_add_dir과_workspace_write를_넘긴다(self):
        """worker의 gpt 대체는 workspace-write codex exec에 승인된 add-dir만 넘기고 MCP 설정을 끈다."""
        # Given
        directory = str(self.base / "approved")
        arguments = ["agent", "--name", "hei5enbug-agent-setup:worker", "--fallback", "--add-dir", directory]
        config = {"turns": [{"model": "gpt-6.3-astra", "effort": "high"}]}

        # When
        completed = self.run_runner(*arguments, config=config)

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual(
            self.codex_argv(model="gpt-6.3-astra", sandbox="workspace-write", add_dirs=[directory]), self.logged()["argv"],
        )

    def test_agent의_쓰기_에이전트는_add_dir이_없으면_자식을_띄우지_않고_종료_코드_2이다(self):
        """쓰기 접근 에이전트는 편집할 디렉터리 --add-dir이 없으면 자식을 띄우지 않고 종료 코드 2이다."""
        # Given
        arguments = ["agent", "--name", "hei5enbug-agent-setup:worker", "--fallback"]

        # When
        completed = self.run_runner(*arguments)

        # Then
        self.assertEqual(2, completed.returncode)
        self.assertIn("--add-dir", completed.stderr)
        self.assertFalse(self.log.exists())

    def test_agent는_Codex_쓰기_정의의_Claude_대체를_승인된_디렉터리_규칙으로_claude_p에_넘긴다(self):
        """Codex 호스트의 worker 에이전트 대체는 Sonnet high를 dontAsk로 실행하고, 편집은 승인된 디렉터리 규칙만 쓰며, Codex 역할 TOML의 지침을 담는다."""
        # Given
        self.write(self.codex_home / "agents" / "worker.toml", 'name = "worker"\ndeveloper_instructions = """\nCODEX WORKER BODY\n"""\n')
        directory = str(self.base / "approved")
        arguments = ["agent", "--name", "worker", "--host", "codex", "--fallback", "--add-dir", directory]
        config = {"model": "claude-haiku-5-5", "entries": [{"model": "claude-haiku-5-5", "effort": "medium"}]}

        # When
        completed = self.run_runner(*arguments, config=config)

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual(self.claude_agent_argv(model="claude-haiku-5-5", effort="medium", writing=True, add_dirs=[directory]), self.logged()["argv"])
        prompt = self.logged()["stdin"]
        self.assertIn("CODEX WORKER BODY", prompt)
        self.assertIn("## Assigned workers", prompt)
        status = self.status(completed)
        self.assertEqual(("claude", "claude-haiku-5-5", "medium"), (status["runner"], status["model"], status["effort"]))

    def test_Codex의_고정_GPT_worker는_모델을_바꾸는_대체를_거부한다(self):
        """Codex의 고정 GPT worker가 실패하면 다른 모델로 바꾸지 않고 중단을 알린다."""
        # Given
        arguments = ["agent", "--name", "worker", "--host", "codex", "--fallback", "--add-dir", str(self.workspace)]
        settings = {"HEI5ENBUG_CODEX_WORKER_MODEL": "gpt-6.1-terra", "HEI5ENBUG_CODEX_WORKER_EFFORT": "xhigh"}

        # When
        completed = self.run_runner(*arguments, extra_env=settings)

        # Then
        self.assertEqual(2, completed.returncode, completed.stderr)
        self.assertIn("stop", completed.stderr)
        self.assertIn("no fallback ran", completed.stderr)
        self.assertFalse(self.log.exists())

    def test_agent의_mcp_옵션은_Claude에서_strict_MCP를_빼고_mcp_규칙을_허용한다(self):
        """--mcp를 주면 쓰기 에이전트의 claude -p는 --strict-mcp-config를 빼고 mcp__* 규칙을 허용 목록 끝에 붙인다."""
        # Given
        directory = str(self.base / "approved")
        arguments = ["agent", "--name", "worker", "--host", "codex", "--fallback", "--add-dir", directory, "--mcp"]
        config = {"model": "claude-haiku-5-5", "entries": [{"model": "claude-haiku-5-5", "effort": "medium"}]}

        # When
        completed = self.run_runner(*arguments, config=config)

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual(self.claude_agent_argv(model="claude-haiku-5-5", effort="medium", writing=True, add_dirs=[directory], mcp=True), self.logged()["argv"])

    def test_agent의_mcp_옵션은_Codex에서_MCP_설정을_남기고_쓰기면_네트워크를_켠다(self):
        """--mcp를 주면 쓰기 에이전트의 codex exec는 사용자의 MCP 설정을 남기고 network_access를 켠다."""
        # Given
        directory = str(self.base / "approved")
        arguments = ["agent", "--name", "hei5enbug-agent-setup:worker", "--fallback", "--add-dir", directory, "--mcp"]
        config = {"turns": [{"model": "gpt-6.3-astra", "effort": "high"}]}

        # When
        completed = self.run_runner(*arguments, config=config)

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        expected = [
            "exec", "resume", THREAD, "-m", "gpt-6.3-astra", "-c", 'model_reasoning_effort="high"',
            "-c", 'sandbox_mode="workspace-write"', "-c", "sandbox_workspace_write.network_access=true",
            "-c", f"sandbox_workspace_write.writable_roots={json.dumps([directory])}",
            "--json", "-o", str(self.result), "-",
        ]
        self.assertEqual(expected, self.logged()["argv"])
        self.assertNotIn(["mcp", "list", "--json"], [call["argv"] for call in self.calls()])

    def test_agent는_정의가_웹_도구를_나열하면_그_도구만_Claude_대체에_넘긴다(self):
        """Codex 호스트의 scout 대체는 scout 정의가 나열한 WebSearch와 WebFetch를 Claude 읽기 도구에 더한다."""
        # Given
        arguments = ["agent", "--name", "scout", "--host", "codex", "--fallback"]
        config = {"model": "claude-haiku-5-5", "entries": [{"model": "claude-haiku-5-5", "effort": "medium"}]}

        # When
        completed = self.run_runner(*arguments, config=config)

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual(
            self.claude_agent_argv(model="claude-haiku-5-5", effort="medium", web=("WebSearch", "WebFetch")),
            self.logged()["argv"],
        )

    def test_agent의_resume은_같은_MCP_설정을_exec_resume에_넘긴다(self):
        """scout 에이전트를 --resume으로 이어도 exec resume에 mcp_servers 끄기 설정과 --search를 유지한다."""
        # Given
        arguments = ["agent", "--name", "hei5enbug-agent-setup:scout", "--fallback", "--resume", THREAD]
        config = {"turns": [{"model": "gpt-6-luna", "effort": "high"}]}
        self.beat("codex", THREAD)

        # When
        completed = self.run_runner(*arguments, config=config)

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual(self.codex_resume_argv(search=True), self.logged()["argv"])

    def test_agent는_선언된_Claude_역할을_설치_경로의_정의와_선언된_대체로_실행한다(self):
        """설치된 Claude 플러그인이 선언한 역할은 설치 경로의 정의 본문을 쓰고 선언된 대체를 codex exec로 실행하며, access가 없으면 읽기로 본다."""
        # Given
        self.use_declared_claude_plugin({
            "example-plugin:scout": {
                "model": "claude-sonnet-5-6", "effort": "medium",
                "fallback": {"model": "gpt-6-luna", "effort": "high"},
            },
        })
        arguments = ["agent", "--name", "example-plugin:scout", "--fallback"]
        config = {"turns": [{"model": "gpt-6-luna", "effort": "high"}]}

        # When
        completed = self.run_runner(*arguments, config=config)

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual(self.codex_argv(), self.logged()["argv"])
        self.assertIn("DECLARED BODY", self.logged()["stdin"])
        self.assertEqual("example-plugin:scout", self.status(completed)["agent"])

    def test_agent는_선언된_Codex_역할을_캐시의_최신_선언과_CODEX_HOME의_정의로_실행한다(self):
        """Codex 캐시가 선언한 역할은 CODEX_HOME의 role TOML 지침을 쓰고, 선언된 Claude 대체를 claude -p로 실행한다."""
        # Given
        self.write(
            self.codex_home / "plugins/cache/market/example/1.0.0/.codex-plugin/model-roles.json",
            json.dumps({"version": 1, "agents": {"example_worker": {
                "model": "gpt-6-luna", "effort": "xhigh",
                "fallback": {"model": "claude-sonnet-5-6", "effort": "medium"},
            }}}),
        )
        self.write(self.codex_home / "agents" / "example_worker.toml", 'name = "example_worker"\ndeveloper_instructions = """\nCODEX DECLARED BODY\n"""\n')
        arguments = ["agent", "--name", "example_worker", "--host", "codex", "--fallback"]
        config = {"model": "claude-sonnet-5-6", "entries": [{"model": "claude-sonnet-5-6", "effort": "medium"}]}

        # When
        completed = self.run_runner(*arguments, config=config)

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual(self.claude_agent_argv(model="claude-sonnet-5-6", effort="medium"), self.logged()["argv"])
        self.assertIn("CODEX DECLARED BODY", self.logged()["stdin"])

    def test_agent는_알_수_없는_이름이면_종료_코드_2이다(self):
        """레지스트리와 설치된 선언 어디에도 없는 이름이나 호스트에 맞지 않는 이름은 자식을 띄우지 않고 종료 코드 2이다."""
        cases = [
            ["--name", "hei5enbug-agent-setup:nobody", "--host", "claude"],
            ["--name", "nobody", "--host", "codex"],
            ["--name", "worker", "--host", "claude"],
        ]
        for case in cases:
            with self.subTest(case=case):
                # Given
                arguments = ["agent", *case, "--fallback"]

                # When
                completed = self.run_runner(*arguments)

                # Then
                self.assertEqual(2, completed.returncode, completed.stderr)
                self.assertIn("Unknown agent", completed.stderr)
                self.assertFalse(self.log.exists())

    def test_agent는_같은_계열의_대체를_선언하면_종료_코드_2이다(self):
        """선언된 대체가 기본 모델과 같은 계열이면 실행기는 자식을 띄우지 않고 종료 코드 2이다."""
        # Given
        self.use_declared_claude_plugin({
            "example-plugin:scout": {
                "model": "claude-sonnet-5-6", "effort": "medium",
                "fallback": {"model": "claude-opus-5-6", "effort": "high"},
            },
        })
        arguments = ["agent", "--name", "example-plugin:scout", "--fallback"]

        # When
        completed = self.run_runner(*arguments)

        # Then
        self.assertEqual(2, completed.returncode, completed.stderr)
        self.assertIn("other model family", completed.stderr)
        self.assertFalse(self.log.exists())

    def test_agent는_대체가_없는_선언이나_지침이_없는_Codex_역할이면_종료_코드_2이다(self):
        """선언에 fallback이 없거나 Codex 역할 TOML에 developer_instructions가 없으면 자식을 띄우지 않고 종료 코드 2이다."""
        # Given
        self.use_declared_claude_plugin({
            "example-plugin:scout": {"model": "claude-sonnet-5-6", "effort": "medium"},
        })
        self.write(
            self.codex_home / "plugins/cache/market/example/1.0.0/.codex-plugin/model-roles.json",
            json.dumps({"version": 1, "agents": {"example_worker": {
                "model": "gpt-6-luna", "effort": "xhigh", "fallback": {"model": "claude-sonnet-5-6", "effort": "medium"},
            }}}),
        )
        cases = [
            ["--name", "example-plugin:scout", "--host", "claude"],
            ["--name", "example_worker", "--host", "codex"],
        ]
        for case in cases:
            with self.subTest(case=case):
                # When
                completed = self.run_runner("agent", *case, "--fallback")

                # Then
                self.assertEqual(2, completed.returncode, completed.stderr)
                self.assertFalse(self.log.exists())

    def test_agent의_금지된_옵션은_종료_코드_2이다(self):
        """역할에는 --name과 --mcp를, agent에는 --model과 --instructions를 넣으면 자식을 띄우지 않고 종료 코드 2이다."""
        cases = [
            ["scout", "--name", "hei5enbug-agent-setup:scout"],
            ["scout", "--mcp"],
            ["agent", "--name", "hei5enbug-agent-setup:scout", "--fallback", "--model", "claude-opus-5-6"],
            ["agent", "--name", "hei5enbug-agent-setup:scout", "--fallback", "--instructions", str(self.instructions)],
        ]
        for case in cases:
            with self.subTest(case=case):
                # When
                completed = self.run_runner(*case)

                # Then
                self.assertEqual(2, completed.returncode, completed.stderr)
                self.assertFalse(self.log.exists())

    def test_user_requested_없이는_reviewer가_아닌_역할의_model과_상한을_넘는_effort를_거부한다(self):
        """플래그가 없으면 scout의 --model, reviewer의 xhigh 위 effort, agent의 --model은 모두 종료 코드 2이고 자식을 띄우지 않는다."""
        # Given
        cases = [
            ["scout", "--model", "claude-opus-5-6"],
            ["reviewer", "--model", "claude-opus-5-6", "--effort", "max"],
            ["scout", "--effort", "max"],
        ]

        # When
        outcomes = [self.run_runner(*case).returncode for case in cases]

        # Then
        self.assertEqual([2] * len(cases), outcomes)
        self.assertFalse(self.log.exists())

    def test_user_requested는_model이나_effort_없이는_종료_코드_2이다(self):
        """--user-requested만 주면 요청한 값이 없으므로 자식을 띄우지 않고 종료 코드 2이다."""
        # Given
        arguments = ["reviewer", "--user-requested"]

        # When
        completed = self.run_runner(*arguments)

        # Then
        self.assertEqual(2, completed.returncode)
        self.assertIn("--user-requested", completed.stderr)
        self.assertFalse(self.log.exists())

    def test_user_requested는_reviewer에_요청한_모델과_max_effort를_적용하고_기록으로_검증한다(self):
        """claude-opus-5-6 max를 요청하면 claude -p가 그 모델과 effort로 실행되고 상태 줄에 요청 표시와 검증이 남는다."""
        # Given
        config = {"entries": [{"model": "claude-opus-5-6", "effort": "max"}]}
        arguments = ["reviewer", "--user-requested", "--model", "claude-opus-5-6", "--effort", "max"]

        # When
        completed = self.run_runner(*arguments, config=config)

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual(self.claude_argv(effort="max", writing=False)[:6], self.logged()["argv"][:6])
        status = self.status(completed)
        self.assertEqual(
            ("claude", "claude-opus-5-6", "max", True, True, 0),
            (status["runner"], status["model"], status["effort"], status["verified"], status["user_requested"], status["exit"]),
        )

    def test_user_requested는_기록의_effort가_요청과_다르면_종료_코드_4이다(self):
        """요청한 effort가 호스트 기록과 다르면 검증 실패로 종료 코드 4이고 결과를 쓰지 않는다."""
        # Given
        config = {"entries": [{"model": "claude-opus-5-6", "effort": "high"}]}
        arguments = ["reviewer", "--user-requested", "--model", "claude-opus-5-6", "--effort", "max"]

        # When
        completed = self.run_runner(*arguments, config=config)

        # Then
        self.assertEqual(4, completed.returncode)
        self.assertFalse(self.result.exists())

    def test_user_requested는_모든_역할과_capability와_agent에서_요청한_모델로_실행한다(self):
        """scout, researcher, worker, capability, agent 모두 요청한 모델의 실행기로 실행하고 상태 줄에 그 모델을 남긴다."""
        # Given
        approved = str(self.base / "approved")
        cases = [
            (["scout", "--model", "claude-opus-5-6"], "claude", "claude-opus-5-6"),
            (["researcher", "--model", "gpt-6.2-sol"], "codex", "gpt-6.2-sol"),
            (["reviewer", "--model", "gpt-6.2-sol"], "codex", "gpt-6.2-sol"),
            (["reviewer", "--model", "gpt-6.3-astra"], "codex", "gpt-6.3-astra"),
            (["worker", "--model", "claude-haiku-5-5", "--add-dir", approved], "claude", "claude-haiku-5-5"),
            (["implementation", "--host", "claude", "--model", "claude-opus-5-6", "--add-dir", approved,
              "--instructions", str(self.instructions)], "claude", "claude-opus-5-6"),
            (["review", "--host", "claude", "--model", "claude-fable-5-2", "--instructions", str(self.instructions)], "claude", "claude-fable-5-2"),
            (["agent", "--name", "hei5enbug-agent-setup:scout", "--fallback", "--model", "claude-opus-5-6"], "claude", "claude-opus-5-6"),
        ]
        for arguments, runner, model in cases:
            with self.subTest(arguments=arguments):
                effort = "medium" if arguments[0] == "implementation" else "high"
                config = (
                    {"turns": [{"model": model, "effort": effort}]} if runner == "codex"
                    else {"model": model, "entries": [{"model": model, "effort": effort}]}
                )

                # When
                completed = self.run_runner(*arguments, "--user-requested", config=config)

                # Then
                self.assertEqual(0, completed.returncode, completed.stderr)
                status = self.status(completed)
                self.assertEqual((runner, model, True), (status["runner"], status["model"], status["user_requested"]))

    def test_승인받은_Astra는_기본_강도가_xhigh인_역할에서도_high를_쓴다(self):
        """모델만 Astra로 지정하면 QA와 설계의 기본 xhigh를 물려받지 않고 high로 실행한다."""
        # Given
        parser = role_runner_config.build_parser()
        common = ["--model", "gpt-6.3-astra", "--user-requested",
                  "--assignment", str(self.assignment), "--result", str(self.result)]
        for route in (["qa", "--no-heavy-commands"], ["design", "--host", "codex", "--instructions", str(self.instructions)]):
            with self.subTest(role=route[0]):
                args = parser.parse_args([*route, *common])

                # When
                with mock.patch.dict(os.environ, {"CODEX_HOME": str(self.codex_home)}, clear=True):
                    run = role_runner.plan(args)

                # Then
                self.assertEqual(("gpt-6.3-astra", "high"), (run.model, run.effort))

    def test_user_requested는_max_effort_상한_없이_모델이_허용하는_effort를_codex_실행에_넘긴다(self):
        """Codex 모델에 max를 요청하면 effort 규칙이 허용하는 한 model_reasoning_effort로 넘기고 기록으로 검증한다."""
        # Given
        config = {"turns": [{"model": "gpt-6.1-sol", "effort": "max"}]}
        arguments = ["scout", "--user-requested", "--model", "gpt-6.1-sol", "--effort", "max"]

        # When
        completed = self.run_runner(*arguments, config=config)

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual(self.codex_argv(model="gpt-6.1-sol", effort="max"), self.logged()["argv"])
        self.assertEqual(("max", True), (self.status(completed)["effort"], self.status(completed)["verified"]))

    def test_user_requested는_실행할_수_없는_모델과_모델이_허용하지_않는_effort를_이름과_함께_거부한다(self):
        """지원하지 않는 모델, Luna의 max, 알 수 없는 effort, 웹 검색이 없는 researcher는 종료 코드 2이고 대체를 실행하지 않았다고 알린다."""
        # Given
        cases = [
            (["reviewer", "--model", "gpt-5.4"], "gpt-5.4"),
            (["scout", "--model", "gpt-6-luna", "--effort", "max"], "max"),
            (["reviewer", "--model", "gpt-6.3-astra", "--effort", "xhigh"], "xhigh"),
            (["reviewer", "--effort", "turbo"], "turbo"),
            (["researcher", "--model", "claude-opus-5-6"], "researcher"),
        ]
        for arguments, name in cases:
            with self.subTest(arguments=arguments):
                # When
                completed = self.run_runner(*arguments, "--user-requested")

                # Then
                self.assertEqual(2, completed.returncode)
                self.assertIn(name, completed.stderr)
                self.assertIn("no fallback ran", completed.stderr)
                self.assertFalse(self.log.exists())

    def test_capability의_mcp는_Codex에서_MCP_설정을_남기고_Claude에서는_strict를_뺀다(self):
        """--mcp를 준 capability는 Codex 쓰기 실행이 network_access를 켜고 mcp_servers 끄기를 넘기지 않으며, Claude 실행은 strict를 빼고 mcp__* 규칙을 더한다."""
        # Given
        directory = str(self.base / "approved")
        codex_case = ["language", "--host", "claude", "--mcp", "--instructions", str(self.instructions)]
        claude_case = ["design", "--host", "codex", "--mcp", "--add-dir", directory, "--instructions", str(self.instructions)]

        # When
        codex_completed = self.run_runner(*codex_case, config={"turns": [{"model": LANGUAGE_CODEX_MODEL, "effort": "high"}]})
        codex_argv = self.logged()["argv"]
        claude_completed = self.run_runner(*claude_case, config={"entries": [{"model": "claude-opus-5-6", "effort": "xhigh"}]})

        # Then
        self.assertEqual(0, codex_completed.returncode, codex_completed.stderr)
        self.assertEqual(
            [
                "exec", "resume", THREAD, "-m", LANGUAGE_CODEX_MODEL, "-c", 'model_reasoning_effort="high"',
                "-c", 'sandbox_mode="workspace-write"', "-c", "sandbox_workspace_write.network_access=true",
                "--json", "-o", str(self.result), "-",
            ],
            codex_argv,
        )
        self.assertEqual(0, claude_completed.returncode, claude_completed.stderr)
        self.assertEqual(
            [
                "-p", "--model", "claude-opus-5-6", "--effort", "xhigh", "--output-format", "json",
                "--tools", "Read", "Grep", "Glob", "Bash", "Edit", "Write",
                "--permission-mode", "dontAsk", "--allowedTools", "Read", "Grep", "Glob", *SHELL_RULES,
                f"Edit(/{directory}/**)", "Bash", "mcp__*",
                "--add-dir", directory,
            ],
            self.logged()["argv"],
        )

    def test_instructions의_frontmatter는_빼고_역할_정의_자리에_넣는다(self):
        """capability 프롬프트는 시작 문장, frontmatter 없는 지침, Assigned workers 절, 할당 순서로 표준 입력에 들어간다."""
        # Given
        instructions = self.base / "with-frontmatter.md"
        instructions.write_text("---\nname: probe\ndescription: test\n---\nBODY LINE\n")
        section = session_context.assigned_workers_section(REPO_ROOT)

        # When
        completed = self.run_runner("investigation", "--host", "claude", "--instructions", str(instructions))

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        prompt = self.logged()["stdin"]
        self.assertEqual(
            role_runner.compose_capability_prompt("investigation", "BODY LINE", "Find the answer.\nSECOND LINE\n", REPO_ROOT),
            prompt,
        )
        self.assertTrue(prompt.startswith(role_runner.capability_sentence("investigation")))
        self.assertNotIn("description: test", prompt)
        self.assertLess(prompt.index("BODY LINE"), prompt.index(section))
        self.assertLess(prompt.index(section), prompt.index("## Assignment"))

    def test_capability와_새_옵션의_잘못된_조합은_종료_코드_2이다(self):
        """알 수 없는 target, 빠진 또는 없는 --instructions, 역할에 맞지 않는 옵션, 빈 --resume은 실행 없이 종료 코드 2이다."""
        cases = [
            ["not-a-capability", "--host", "claude", "--instructions", str(self.instructions)],
            ["investigation", "--host", "claude"],
            ["investigation", "--host", "claude", "--instructions", str(self.base / "missing.md")],
            ["scout", "--instructions", str(self.instructions)],
            ["scout", "--fallback"],
            ["review", "--host", "codex", "--model", "claude-opus-5-6", "--instructions", str(self.instructions)],
            ["review", "--host", "codex", "--add-dir", str(self.base), "--instructions", str(self.instructions)],
            ["review", "--host", "codex", "--instructions", str(self.instructions), "--resume="],
        ]
        for arguments in cases:
            with self.subTest(arguments=arguments):
                # Given
                # (the case arguments above name a call the runner must refuse before any child starts)

                # When
                completed = self.run_runner(*arguments)

                # Then
                self.assertEqual(2, completed.returncode, completed.stderr)
                self.assertFalse(self.log.exists())

    def test_HEI5ENBUG_REVIEW_MODEL은_목록에_있을_때만_review의_Claude_primary_모델을_바꾼다(self):
        """review의 Claude primary는 환경 변수가 review_models의 값이면 그 모델로, 아니면 entry 모델로 실행한다."""
        cases = [
            ({"HEI5ENBUG_REVIEW_MODEL": "claude-haiku-5-5"}, {"model": "claude-haiku-5-5"}, self.claude_argv(model="claude-haiku-5-5")),
            ({"HEI5ENBUG_REVIEW_MODEL": "gpt-demo-new"}, {"turns": [{"model": "gpt-demo-new", "effort": "high"}]}, self.codex_argv(model="gpt-demo-new")),
            ({}, {"turns": [{"model": "gpt-6.1-terra", "effort": "high"}]}, self.codex_argv(model="gpt-6.1-terra")),
        ]
        for extra_env, config, expected in cases:
            with self.subTest(extra_env=extra_env):
                # Given
                arguments = ["review", "--host", "claude", "--instructions", str(self.instructions)]

                # When
                completed = self.run_runner(*arguments, config=config, extra_env=extra_env)

                # Then
                self.assertEqual(0, completed.returncode, completed.stderr)
                self.assertEqual(expected, self.logged()["argv"])

    def test_host를_생략하면_CODEX_THREAD_ID가_있을_때만_codex_entry를_고른다(self):
        """CODEX_THREAD_ID가 없으면 claude 호스트, 있으면 codex 호스트의 entry를 고른다."""
        cases = [
            ({}, None, self.codex_argv(model="gpt-6.1-terra")),
            ({"CODEX_THREAD_ID": "thread", "HEI5ENBUG_REVIEW_MODEL": "claude-opus-5-6"}, None, self.claude_argv(model="claude-opus-5-6")),
        ]
        for extra_env, config, expected in cases:
            with self.subTest(extra_env=extra_env):
                # Given
                arguments = ["review", "--instructions", str(self.instructions)]
                config = config or {"turns": [{"model": "gpt-6.1-terra", "effort": "high"}]}

                # When
                completed = self.run_runner(*arguments, config=config, extra_env=extra_env)

                # Then
                self.assertEqual(0, completed.returncode, completed.stderr)
                self.assertEqual(expected, self.logged()["argv"])

    def test_host_옵션은_역할_실행에서_무시된다(self):
        """scout에 --host claude를 줘도 scout 고정 설정으로 codex exec를 실행한다."""
        # Given
        arguments = ["scout", "--host", "claude"]

        # When
        completed = self.run_runner(*arguments)

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual(self.codex_argv(), self.logged()["argv"])

    def test_claude_resume은_같은_session_id와_모델과_effort로_실행하고_evidence에_남긴다(self):
        """Claude capability를 --resume으로 이어 실행하면 claude -p --resume 인자를 쓰고 session을 evidence에 남긴다."""
        # Given
        session = "6f1c2a9e-3b4d-4c5e-8f70-123456789abc"
        config = {"entries": [{"model": "claude-opus-5-6", "effort": "high"}]}
        arguments = ["review", "--host", "codex", "--fallback", "--resume", session, "--instructions", str(self.instructions)]

        # When
        completed = self.run_runner(*arguments, config=config)

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual(self.claude_argv(effort="high", resume=session), self.logged()["argv"])
        status = self.status(completed)
        self.assertEqual((True, session), (status["verified"], status["evidence"]["session"]))

    def test_Claude_scratch_폴더_경로는_세션_id가_정하고_resume은_같은_경로에서_시작한다(self):
        """새 실행은 --session-id의 UUID로 시스템 임시 폴더 밑 role-runner-scratch-<uuid>에서 시작하고, 그 id로 --resume하면 같은 경로에서 시작한다."""
        # Given
        temp = self.system_temp()
        config = {"entries": [{"model": "claude-opus-5-6", "effort": "high"}]}
        base = ["review", "--host", "codex", "--fallback", "--instructions", str(self.instructions)]

        # When
        first = self.run_runner(*base, config=config, extra_env={"TMPDIR": str(temp)})
        session = self.logged()["session"]
        first_cwd = Path(self.logged()["cwd"]).resolve()
        resumed = self.run_runner(*base, "--resume", session, config=config, extra_env={"TMPDIR": str(temp)})

        # Then
        self.assertEqual((0, 0), (first.returncode, resumed.returncode), resumed.stderr)
        self.assertEqual(temp.resolve() / f"role-runner-scratch-{session}", first_cwd)
        self.assertEqual(first_cwd, Path(self.logged()["cwd"]).resolve())
        self.assertFalse(first_cwd.exists())

    def test_읽기_전용_Claude_resume은_UUID가_아닌_id를_종료_코드_2로_거부한다(self):
        """--resume이 세션 id(UUID)가 아니면 scratch 경로를 정할 수 없어 자식을 시작하지 않고 종료 코드 2이다."""
        # When
        completed = self.run_runner("reviewer", "--model", "claude-opus-5-6", "--resume", "../escape")

        # Then
        self.assertEqual(2, completed.returncode, completed.stderr)
        self.assertIn("--resume", completed.stderr)
        self.assertFalse(self.log.exists())

    def test_evidence의_session은_codex에서는_thread_id이고_claude에서는_session_id이다(self):
        """성공한 실행은 재개에 쓸 id를 evidence.session으로 남긴다."""
        cases = [
            (["scout"], None, THREAD),
            (["reviewer", "--model", "claude-opus-5-6"], None, None),
        ]
        for arguments, config, expected in cases:
            with self.subTest(arguments=arguments):
                # Given
                # (the fake runners answer with the fixed thread and session ids)

                # When
                completed = self.run_runner(*arguments, config=config)

                # Then
                self.assertEqual(0, completed.returncode, completed.stderr)
                self.assertEqual(expected or self.logged()["session"], self.status(completed)["evidence"]["session"])

    def test_verification의_effort는_실행_entry의_effort와_같아야_한다(self):
        """language의 entry effort는 high이므로 기록이 xhigh이면 종료 코드 4이고 결과를 남기지 않는다."""
        # Given
        config = {"turns": [{"model": "gpt-6.1-sol", "effort": "xhigh"}]}
        arguments = ["language", "--host", "claude", "--instructions", str(self.instructions)]

        # When
        completed = self.run_runner(*arguments, config=config)

        # Then
        self.assertEqual(4, completed.returncode)
        self.assertFalse(self.result.exists())

    def test_Claude_쓰기_실행은_bare_Bash와_승인된_편집_규칙을_허용한다(self):
        """Claude 경로의 쓰기 실행은 dontAsk로 읽기 셸 목록, bare Bash, 승인된 디렉터리의 절대 경로 Edit 규칙을 허용한다."""
        # Given
        directory = str(self.base / "approved")
        self.write(self.codex_home / "agents" / "worker.toml", 'name = "worker"\ndeveloper_instructions = """\nCODEX WORKER BODY\n"""\n')
        claude_config = {"model": "claude-haiku-5-5", "entries": [{"model": "claude-haiku-5-5", "effort": "medium"}]}
        cases = [
            (["agent", "--name", "worker", "--host", "codex", "--fallback", "--add-dir", directory], claude_config),
            (["design", "--host", "codex", "--add-dir", directory, "--instructions", str(self.instructions)], {"entries": [{"model": "claude-opus-5-6", "effort": "xhigh"}]}),
        ]
        for arguments, config in cases:
            with self.subTest(target=arguments[0]):
                # When
                completed = self.run_runner(*arguments, config=config)

                # Then
                self.assertEqual(0, completed.returncode, completed.stderr)
                rules = allowed_rules(self.logged()["argv"])
                self.assertIn("Bash", rules)
                self.assertTrue(set(SHELL_RULES) <= set(rules))
                self.assertIn(f"Edit(/{directory}/**)", rules)
                self.assertFalse([rule for rule in rules if rule.startswith("Write(")])
                argv = self.logged()["argv"]
                self.assertEqual("dontAsk", argv[argv.index("--permission-mode") + 1])

    def test_claude_tools는_규칙이_이름_붙인_도구만_처음_나온_순서로_담는다(self):
        """--tools는 허용 규칙이 가리키는 도구 이름을 처음 나온 순서로 담고 Edit 규칙이 함께 허용하는 Write를 덧붙이며, mcp__* 규칙은 도구 이름이 아니다."""
        # Given
        rules = ["Read", "Bash(git diff:*)", "Bash(wc:*)", "WebFetch", "Edit(/x/**)", "Bash", "mcp__*"]

        # When
        tools = role_runner.claude_tools(rules)

        # Then
        self.assertEqual(["Read", "Bash", "WebFetch", "Edit", "Write"], tools)

    def test_mcp_없는_Claude_실행의_프롬프트만_읽기_셸_명령과_git_C_금지를_담는다(self):
        """--mcp 없는 Claude 실행 프롬프트는 허용된 읽기 셸 명령과 git -C 금지 문장을 담고, --mcp 실행과 Codex 실행은 담지 않는다."""
        # Given
        directory = str(self.base / "approved")
        self.write(self.codex_home / "agents" / "worker.toml", 'name = "worker"\ndeveloper_instructions = """\nCODEX WORKER BODY\n"""\n')
        sonnet = {"model": "claude-haiku-5-5", "entries": [{"model": "claude-haiku-5-5", "effort": "medium"}]}
        opus = {"model": "claude-opus-5-6", "entries": [{"model": "claude-opus-5-6", "effort": "high"}]}
        cases = [
            (["language", "--host", "claude", "--fallback", "--add-dir", directory, "--instructions", str(self.instructions)], opus, True),
            (["agent", "--name", "worker", "--host", "codex", "--fallback", "--add-dir", directory], sonnet, True),
            (["agent", "--name", "worker", "--host", "codex", "--fallback", "--add-dir", directory, "--mcp"], sonnet, False),
            (["investigation", "--host", "claude", "--instructions", str(self.instructions)], None, False),
        ]
        for arguments, config, limited in cases:
            with self.subTest(arguments=arguments):
                # When
                completed = self.run_runner(*arguments, config=config)

                # Then
                self.assertEqual(0, completed.returncode, completed.stderr)
                prompt = self.logged()["stdin"]
                self.assertEqual(limited, "`git diff`, `git show`" in prompt)
                self.assertEqual(limited, "`git -C`" in prompt)

    def test_mcp_옵션의_프롬프트는_no_network_대신_외부_작업의_MCP_네트워크_규칙을_쓴다(self):
        """capability와 agent 프롬프트는 --mcp가 없으면 use no network를, 있으면 외부 작업에만 쓰는 MCP와 네트워크 규칙을 쓴다."""
        # Given
        directory = str(self.base / "approved")
        self.write(self.codex_home / "agents" / "worker.toml", 'name = "worker"\ndeveloper_instructions = """\nCODEX WORKER BODY\n"""\n')
        claude_config = {"model": "claude-haiku-5-5", "entries": [{"model": "claude-haiku-5-5", "effort": "medium"}]}
        cases = [
            (["investigation", "--host", "claude", "--instructions", str(self.instructions)], None, False),
            (["investigation", "--host", "claude", "--mcp", "--instructions", str(self.instructions)], None, True),
            (["agent", "--name", "worker", "--host", "codex", "--fallback", "--add-dir", directory], claude_config, False),
            (["agent", "--name", "worker", "--host", "codex", "--fallback", "--add-dir", directory, "--mcp"], claude_config, True),
        ]
        for arguments, config, mcp in cases:
            with self.subTest(arguments=arguments):
                # When
                completed = self.run_runner(*arguments, config=config)

                # Then
                self.assertEqual(0, completed.returncode, completed.stderr)
                prompt = self.logged()["stdin"]
                expected, other = (role_runner.MCP_NETWORK_RULE, "use no network") if mcp else ("use no network", role_runner.MCP_NETWORK_RULE)
                self.assertIn(expected, prompt)
                self.assertNotIn(other, prompt)

    def test_review의_Claude_primary가_Claude이면_대체는_gpt_sol_high_실행기다(self):
        """review의 Claude primary가 HEI5ENBUG_REVIEW_MODEL로 Claude 모델이 되면 대체는 레지스트리의 Claude 에이전트 대신 gpt-6.1-terra high 실행기다."""
        # Given
        arguments = ["review", "--host", "claude", "--fallback", "--instructions", str(self.instructions)]
        config = {"turns": [{"model": "gpt-6.1-terra", "effort": "high"}]}

        # When
        completed = self.run_runner(*arguments, config=config, extra_env={"HEI5ENBUG_REVIEW_MODEL": "claude-opus-5-6"})

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual(self.codex_argv(model="gpt-6.1-terra", effort="high"), self.logged()["argv"])
        status = self.status(completed)
        self.assertEqual(
            (True, "codex", "gpt-6.1-terra", "high"),
            (status["fallback"], status["runner"], status["model"], status["effort"]),
        )

    def test_review의_GPT_primary면_대체는_레지스트리의_Claude_에이전트_항목을_유지한다(self):
        """review의 primary가 기본 GPT이면 Claude 대체는 레지스트리의 reviewer 에이전트 항목이라 실행기로 가지 않고 종료 코드 2이다."""
        # Given
        arguments = ["review", "--host", "claude", "--fallback", "--instructions", str(self.instructions)]

        # When
        completed = self.run_runner(*arguments)

        # Then
        self.assertEqual(2, completed.returncode)
        self.assertIn("via 'agent'", completed.stderr)
        self.assertFalse(self.log.exists())

    def test_대체가_기본_항목과_같은_계열이면_계획_단계에서_UsageError이다(self):
        """design의 Codex 대체를 기본과 같은 Claude 계열로 바꾸면 자식을 띄우기 전에 UsageError이다."""
        # Given
        argv = [
            "design", "--host", "codex", "--fallback", "--add-dir", str(self.base / "approved"),
            "--instructions", str(self.instructions), "--assignment", str(self.assignment), "--result", str(self.result),
        ]
        parsed = role_runner.build_parser().parse_args(argv)
        same_family = {"model": "claude-sonnet-5-6", "effort": "xhigh", "via": "runner"}

        # When
        with mock.patch.dict(role_runner.CAPABILITIES["design"]["codex"], {"fallback": same_family}):
            with self.assertRaises(role_runner.UsageError) as caught:
                role_runner.plan(parsed)

        # Then
        self.assertIn("other model family", str(caught.exception))

    def test_레지스트리의_capability_이름은_읽기_전용과_쓰기로_빠짐없이_나뉜다(self):
        """읽기 전용 둘과 쓰기 셋이 레지스트리 capability 이름 전체와 같다."""
        # Given
        read_only = {"investigation", "review"}
        writing = set(role_runner.WRITING_CAPABILITIES)

        # When
        names = set(role_runner.CAPABILITIES)

        # Then
        self.assertEqual(names, read_only | writing)
        self.assertEqual(set(), read_only & writing)

    def test_MCP_서버는_전송_방식의_자리표시와_함께_끄고_같은_설정으로_꺼졌는지_확인한다(self):
        """파일 정의와 플러그인 제공 stdio·HTTP 서버를 섞어도 서버마다 enabled=false와 전송 방식에 맞는 자리표시를 넘기고,
        같은 설정으로 다시 조회해 모두 꺼졌을 때만 자식을 시작하며 실제 설정 값은 인자에 싣지 않는다."""
        # Given
        servers = [
            {"name": "file-stdio", "enabled": True, "transport": {"type": "stdio", "command": "secret-command"}},
            {"name": "plugin-stdio", "origin": "plugin", "enabled": True, "transport": {"type": "stdio", "command": "secret-plugin"}},
            {"name": "plugin_http", "origin": "plugin", "enabled": True, "transport": {"type": "streamable_http", "url": "https://secret.example.com/mcp"}},
        ]
        config = {"mcp_list": json.dumps(servers)}

        # When
        completed = self.run_runner("scout", config=config)

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        flags = self.mcp_off_flags((("file-stdio", "stdio"), ("plugin-stdio", "stdio"), ("plugin_http", "streamable_http")))
        listing, checked = [call for call in self.calls() if self.mcp_listing(call)]
        self.assertEqual(["mcp", "list", "--json"], listing["argv"])
        self.assertEqual([*flags, "mcp", "list", "--json"], checked["argv"])
        (execution,) = self.executions()
        self.assertEqual(self.codex_start_argv(mcp_off=(("file-stdio", "stdio"), ("plugin-stdio", "stdio"), ("plugin_http", "streamable_http"))), execution["argv"])
        for call in (*self.app_server_calls(), execution):
            self.assertNotIn("mcp_servers={}", call["argv"])
            self.assertFalse({"secret-command", "secret-plugin", "secret.example.com"} & set(" ".join(call["argv"]).replace('"', " ").replace("/", " ").split()))

    def test_MCP_서버를_안전하게_끌_수_없으면_자식을_시작하지_않고_값을_드러내지_않는다(self):
        """지원하지 않는 전송, 끄기 설정 뒤에도 켜진 서버, 새로 나타난 서버, 목록 실패는 자식 없이 종료 코드 3이며 목록이 출력한 비밀을 내지 않는다."""
        secret = "sk-demo-SECRET-1234"
        cases = {
            "unsupported": {"mcp_list": json.dumps([{"name": "odd", "transport": {"type": "websocket", "url": secret}}])},
            "no transport": {"mcp_list": json.dumps([{"name": "bare", "env": {"TOKEN": secret}}])},
            "stays enabled": {"mcp_list": json.dumps([{"name": "sticky", "transport": {"type": "stdio", "command": secret}}]), "mcp_stays_enabled": ["sticky"]},
            "added after": {"mcp_list": json.dumps([{"name": "one", "transport": {"type": "stdio", "command": secret}}]),
                            "mcp_added_after": [{"name": "late", "enabled": True, "transport": {"type": "stdio", "command": secret}}]},
            "listing fails": {"mcp_exit": 1, "mcp_stderr": "token=" + secret},
            "listing not json": {"mcp_list": "token=" + secret},
        }
        for label, config in cases.items():
            with self.subTest(case=label):
                # Given
                self.log.unlink(missing_ok=True)

                # When
                completed = self.run_runner("scout", config=config)

                # Then
                self.assertEqual(3, completed.returncode, completed.stderr)
                self.assertEqual([], self.executions())
                self.assertEqual([], self.app_server_calls())
                self.assertIn("MCP", completed.stderr)
                self.assertNotIn(secret, completed.stderr + completed.stdout)
                self.assertNotIn(secret, " ".join(item for call in self.calls() for item in call["argv"]))

    def test_MCP_서버_목록은_자식과_같은_환경으로_조회한다(self):
        """codex mcp list와 hook 점검 app-server는 자식 실행과 같은 역할 표식과 부모 세션 환경을 받는다."""
        # Given
        extra = {"HEI5ENBUG_PARENT_SESSION": "claude:parent-1"}

        # When
        completed = self.run_runner("scout", extra_env=extra)

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        listing = self.calls()[0]
        self.assertEqual(["mcp", "list", "--json"], listing["argv"])
        self.assertEqual(("scout", "claude:parent-1"), (listing["role"], listing["parent"]))
        (readiness,) = self.app_server_calls()
        (execution,) = self.executions()
        for call in (readiness, execution):
            self.assertEqual((call["role"], call["parent"]), (listing["role"], listing["parent"]))

    def test_MCP_서버_목록이_비어_있으면_끄기_설정을_넘기지_않는다(self):
        """서버가 하나도 없으면 -c mcp_servers 설정 없이 실행한다."""
        # Given
        config = {"mcp_list": "[]"}

        # When
        completed = self.run_runner("scout", config=config)

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual(self.codex_argv(mcp_off=False), self.logged()["argv"])

    def test_MCP_서버_목록을_못_읽으면_자식을_실행하지_않고_종료_코드_3이다(self):
        """목록 조회 실패, JSON이 아닌 출력, 목록이 아닌 JSON, 안전하지 않은 이름은 MCP를 켠 채 실행하지 않고 종료 코드 3이다."""
        cases = [
            {"mcp_exit": 5},
            {"mcp_list": "not json"},
            {"mcp_list": json.dumps({"aside": {}})},
            {"mcp_list": json.dumps(["aside"])},
            {"mcp_list": json.dumps([{"name": 'a"b'}])},
            {"mcp_list": json.dumps([{"name": "a.b"}])},
            {"mcp_list": json.dumps([{"name": "has space"}])},
            {"mcp_list": json.dumps([{"name": ""}])},
            {"mcp_list": json.dumps([{"enabled": True}])},
        ]
        for config in cases:
            with self.subTest(config=config):
                # Given
                self.log.unlink(missing_ok=True)

                # When
                completed = self.run_runner("scout", config=config)

                # Then
                self.assertEqual(3, completed.returncode, completed.stderr)
                self.assertEqual([], self.executions())
                self.assertFalse(self.result.exists())
                self.assertFalse(self.status(completed)["verified"])
                self.assertIn("MCP", completed.stderr)

    def test_mcp_옵션은_서버_목록을_조회하지_않는다(self):
        """--mcp를 준 Codex 실행은 MCP 서버를 끄지 않으므로 목록을 조회하지 않는다."""
        # Given
        arguments = ["language", "--host", "claude", "--mcp", "--instructions", str(self.instructions)]
        config = {"turns": [{"model": LANGUAGE_CODEX_MODEL, "effort": "high"}]}

        # When
        completed = self.run_runner(*arguments, config=config)

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual(len(self.calls()), len(self.executions()) + len(self.app_server_calls()))
        self.assertFalse(any(item.startswith("mcp_servers.") for call in self.calls() for item in call["argv"]))

    def test_resume도_서버_목록을_조회해_끄기_설정을_넘긴다(self):
        """--resume으로 이은 Codex 실행도 목록을 조회해 exec resume에 서버별 끄기 설정을 넘긴다."""
        # Given
        self.beat("codex", THREAD)
        config = {"mcp_list": json.dumps([{"name": "only", "transport": {"type": "stdio"}}])}

        # When
        completed = self.run_runner("scout", "--resume", THREAD, config=config)

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual(["mcp", "list", "--json"], self.calls()[0]["argv"])
        self.assertEqual(self.codex_resume_argv(mcp_off=(("only", "stdio"),)), self.logged()["argv"])
        self.assertEqual(["app-server", *self.mcp_off_flags((("only", "stdio"),))], self.app_server_calls()[0]["argv"])

    def test_부모_세션은_자식_환경에_상속값_Claude_Codex_순서로_들어간다(self):
        """HEI5ENBUG_PARENT_SESSION은 기존 값을 유지하고, 없으면 CLAUDECODE와 세션 ID가 있을 때 claude:ID, 그다음 codex:ID이며, 없으면 비워 둔다."""
        cases = [
            ({"HEI5ENBUG_PARENT_SESSION": "codex:kept", "CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": "c1"}, "codex:kept"),
            ({"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": "c1", "CODEX_SESSION_ID": "x1"}, "claude:c1"),
            ({"CLAUDE_CODE_SESSION_ID": "c1", "CODEX_SESSION_ID": "x1"}, "codex:x1"),
            ({"CLAUDECODE": "1", "CODEX_SESSION_ID": "x1"}, "codex:x1"),
            ({"CODEX_SESSION_ID": "x1"}, "codex:x1"),
            ({"CODEX_THREAD_ID": "t1"}, "codex:t1"),
            ({"CODEX_SESSION_ID": "x1", "CODEX_THREAD_ID": "t1"}, "codex:x1"),
            ({"CLAUDECODE": "1"}, None),
            ({}, None),
        ]
        for extra, expected in cases:
            with self.subTest(extra=extra):
                # Given
                self.log.unlink(missing_ok=True)

                # When
                completed = self.run_runner("scout", extra_env=extra)

                # Then
                self.assertEqual(0, completed.returncode, completed.stderr)
                self.assertEqual({expected}, {call["parent"] for call in self.calls()})

    def test_부모_세션은_Claude_자식에게도_들어간다(self):
        """Claude로 실행하는 자식도 같은 방식으로 정한 부모 세션 환경을 받는다."""
        # Given
        extra = {"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": "c9"}

        # When
        completed = self.run_runner("reviewer", "--model", "claude-opus-5-6", extra_env=extra)

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual("claude:c9", self.logged()["parent"])

    def test_Codex는_훅을_점검한_뒤_할당_하나만_exec로_보낸다(self):
        """새 Codex 실행은 app-server로 훅을 점검하고, 확인용 턴 없이 할당을 담은 exec 하나만 보낸다."""
        # Given
        arguments = ["scout"]

        # When
        completed = self.run_runner(*arguments)

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual(["mcp", "mcp", "app-server", "exec"], ["mcp" if self.mcp_listing(call) else call["argv"][0] for call in self.calls()])
        (execution,) = self.executions()
        self.assertIn("Find the answer.", execution["stdin"])
        self.assertNotIn("exactly once", execution["stdin"])
        self.assertEqual(self.codex_start_argv(), execution["argv"])
        (readiness,) = self.app_server_calls()
        self.assertEqual(["app-server", *self.mcp_off_flags()], readiness["argv"])
        self.assertEqual(str(self.workspace), readiness["cwd"])
        evidence = self.status(completed)["evidence"]
        self.assertEqual((THREAD, 1), (evidence["session"], evidence["tool_calls"]))
        self.assertEqual("codex answer", self.result.read_text())

    def test_준비된_훅은_관리됨_표시나_셸을_덮는_matcher로도_통과한다(self):
        """untrusted여도 isManaged이면, 그리고 matcher가 비었거나 *이거나 Bash를 덮으면 할당을 보낸다."""
        # Given
        configurations = [
            {"hooks_trust": "untrusted", "hooks_managed": True},
            {"hooks_matcher": None},
            {"hooks_matcher": ""},
            {"hooks_matcher": "*"},
            {"hooks_matcher": "Bash"},
            {"hooks_matcher": "^(Agent|Bash)$"},
        ]
        for config in configurations:
            with self.subTest(config=config):
                self.log.unlink(missing_ok=True)

                # When
                completed = self.run_runner("scout", config=config)

                # Then
                self.assertEqual(0, completed.returncode, completed.stderr)
                self.assertEqual(1, len(self.executions()))

    def test_훅이_준비되지_않았으면_할당을_보내지_않고_종료_코드_4이다(self):
        """신뢰 안 됨, 수정됨, 꺼짐, 비동기, 셸을 덮지 않는 matcher, 잘못된 정규식, 훅 없음, 다른 명령만 있는 경우는 exec 없이 종료 코드 4이다."""
        # Given
        cases = {
            "untrusted": {"hooks_trust": "untrusted"},
            "modified": {"hooks_trust": "modified"},
            "disabled": {"hooks_enabled": False},
            "async": {"hooks_async": True},
            "matcher": {"hooks_matcher": "^Agent$"},
            "invalid regex": {"hooks_matcher": "("},
            "empty": {"hooks_empty": True},
            "foreign command": {"hooks_command": "sh other_hook.py"},
            "name only": {"hooks_command": "echo approval_guard.py"},
        }
        for label, config in cases.items():
            with self.subTest(case=label):
                self.log.unlink(missing_ok=True)

                # When
                completed = self.run_runner("scout", config=config)

                # Then
                self.assertEqual(4, completed.returncode)
                self.assertIn(role_runner.CODEX_HOOKS_MESSAGE, completed.stderr)
                self.assertEqual([], self.executions())
                self.assertFalse(self.result.exists())
                status = self.status(completed)
                self.assertFalse(status["verified"])
                hooks = status["evidence"]["hooks"]
                self.assertEqual(0 if label in ("empty", "foreign command", "name only") else 1, len(hooks))

    def test_훅_증거는_찾은_훅의_키_활성_신뢰_상태를_남긴다(self):
        """준비되지 않은 훅의 증거는 키, enabled, trust를 담는다."""
        # Given
        config = {"hooks_trust": "modified"}

        # When
        completed = self.run_runner("scout", config=config)

        # Then
        (hook,) = self.status(completed)["evidence"]["hooks"]
        self.assertEqual("plugin@market:hooks/hooks.json:pre_tool_use:1:0", hook["key"])
        self.assertEqual((True, "modified"), (hook["enabled"], hook["trust"]))

    def test_app_server가_답하지_못하면_할당을_보내지_않고_종료_코드_3이다(self):
        """app-server가 오류 응답, 비정상 종료, JSON이 아닌 출력, cwd 항목 없음, 시간 초과이면 exec 없이 종료 코드 3이다."""
        # Given
        cases = {
            "error reply": ({"hooks_error": True}, "rejected"),
            "exit": ({"hooks_exit": 5}, "ended before answering"),
            "not json": ({"hooks_not_json": True}, "not JSON"),
            "invalid utf-8": ({"hooks_bad_bytes": True}, "not JSON"),
            "no entry": ({"hooks_no_entry": True}, "no hooks entry"),
            "timeout": ({"hooks_sleep": 60}, "timeout"),
        }
        for label, (config, reason) in cases.items():
            with self.subTest(case=label):
                self.log.unlink(missing_ok=True)

                # When
                completed = self.run_runner("scout", "--timeout", "1" if label == "timeout" else "2", config=config)

                # Then
                self.assertEqual(3, completed.returncode, completed.stderr)
                self.assertIn(reason, completed.stderr)
                self.assertEqual([], self.executions())
                self.assertFalse(self.result.exists())
                self.assertFalse(self.status(completed)["verified"])

    def test_시간_초과된_app_server는_강제로_끝낸다(self):
        """제한 시간을 넘긴 app-server 프로세스는 남지 않는다."""
        # Given
        config = {"hooks_sleep": 60}

        # When
        started = time.monotonic()
        completed = self.run_runner("scout", "--timeout", "4", config=config)
        elapsed = time.monotonic() - started

        # Then
        self.assertEqual(3, completed.returncode)
        self.assertLess(elapsed, 30)
        pid = self.app_server_calls()[0]["pid"]
        alive = True
        for _ in range(50):
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                alive = False
                break
            time.sleep(0.1)
        self.assertFalse(alive)

    def test_점검과_exec는_같은_MCP_끄기_설정과_환경을_받는다(self):
        """hook 점검 app-server는 exec와 같은 -c mcp_servers 설정, 역할 표식, 부모 세션, 작업 폴더를 받는다."""
        # Given
        config = {"mcp_list": json.dumps([{"name": "only", "transport": {"type": "stdio"}}, {"name": "second", "transport": {"type": "streamable_http"}}])}
        extra = {"HEI5ENBUG_PARENT_SESSION": "claude:parent-9"}

        # When
        completed = self.run_runner("scout", config=config, extra_env=extra)

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        (readiness,) = self.app_server_calls()
        (execution,) = self.executions()
        servers = (("only", "stdio"), ("second", "streamable_http"))
        flags = self.mcp_off_flags(servers)
        self.assertEqual(["app-server", *flags], readiness["argv"])
        self.assertEqual(self.codex_start_argv(mcp_off=servers), execution["argv"])
        for key in ("role", "parent", "cwd"):
            self.assertEqual(execution[key], readiness[key])
        self.assertEqual(("scout", "claude:parent-9"), (readiness["role"], readiness["parent"]))

    def test_도구를_쓴_실행에_PreToolUse_하트비트가_없고_원인이_보이지_않으면_원인_불명과_하트비트_경로를_내고_hooks를_말하지_않는다(self):
        """신뢰된 훅과 스위치 없음인데 rollout의 도구 호출에 PreToolUse 하트비트가 없으면 결과 없이 종료 코드 4이고, 원인 불명과 찾은 경로만 알린다."""
        # Given
        config = {"no_heartbeat": True}

        # When
        completed = self.run_runner("scout", config=config)

        # Then
        self.assertEqual(4, completed.returncode)
        evidence = self.status(completed)["evidence"]
        self.assertIn("its cause is unknown", completed.stderr)
        self.assertIn(evidence["heartbeat"], completed.stderr)
        self.assertNotIn("/hooks", completed.stderr)
        self.assertEqual("unknown", evidence["cause"])
        self.assertEqual(1, len(self.executions()))
        self.assertTrue(self.status(completed)["evidence"]["heartbeat"].endswith(".PreToolUse"))
        self.assertFalse(self.result.exists())
        self.assertFalse(self.status(completed)["verified"])

    def test_하트비트_원인_확인이_실패해도_하트비트_경로와_원인_확인_오류를_증거에_남긴다(self):
        """쓰기 실행에서 하트비트가 없고 이어진 hooks/list가 거부되면 종료 코드 4와 하트비트 경로를 유지하고 거부 사유를 hooks_error로 남긴다."""
        # Given
        config = {"no_heartbeat": True, "hooks_error_from": 2}

        # When
        completed = self.run_runner("worker", "--add-dir", str(self.base), config=config)

        # Then
        self.assertEqual(4, completed.returncode)
        evidence = self.status(completed)["evidence"]
        self.assertTrue(evidence["heartbeat"].endswith(".PreToolUse"))
        self.assertIn(evidence["heartbeat"], completed.stderr)
        self.assertIn("rejected hooks/list", evidence["hooks_error"])

    def test_신뢰되고_켜진_훅의_matcher_불일치는_원인_불명이고_hooks_신뢰_안내를_하지_않는다(self):
        """훅이 trusted이고 enabled인데 matcher가 셸을 덮지 않아 하트비트가 없으면 원인은 unknown이고 /hooks 안내 없이 훅 상태를 증거로 남긴다."""
        # Given
        config = {"no_heartbeat": True, "hooks_matcher": "^Agent$"}

        # When
        completed = self.run_runner("worker", "--add-dir", str(self.base), config=config)

        # Then
        self.assertEqual(4, completed.returncode)
        evidence = self.status(completed)["evidence"]
        self.assertEqual("unknown", evidence["cause"])
        self.assertNotIn("/hooks", completed.stderr)
        self.assertEqual(["^Agent$"], [hook["matcher"] for hook in evidence["hooks"]])

    def test_읽기_전용_실행은_실행_뒤에_새로_읽은_hooks_목록으로_하트비트_원인을_설명한다(self):
        """읽기 전용 실행 중에 훅이 untrusted로 바뀌어 하트비트가 없으면 실행 전 목록이 아닌 실행 뒤 목록으로 untrusted 원인과 /hooks 안내를 낸다."""
        # Given
        config = {"no_heartbeat": True, "hooks_trust": "trusted", "hooks_trust_after_exec": "untrusted"}

        # When
        completed = self.run_runner("scout", config=config)

        # Then
        self.assertEqual(4, completed.returncode)
        evidence = self.status(completed)["evidence"]
        self.assertEqual("untrusted", evidence["cause"])
        self.assertIn("/hooks", completed.stderr)

    def test_승인_가드_스위치_변수는_Codex와_Claude_자식_환경에서_빠지고_나머지_변수는_그대로_전달된다(self):
        """부모 환경의 두 가드 스위치 변수는 Codex(목록·끄기 확인 목록·점검·exec)와 Claude 자식 어디에도 전달되지 않고, 다른 변수는 값 그대로 전달된다."""
        # Given
        extra = {
            "HEI5ENBUG_APPROVAL_GUARD": "false", "CLAUDE_PLUGIN_OPTION_APPROVAL_GUARD": "false", "DEMO_PASSTHROUGH": "kept-1",
        }
        cases = {"codex": ["scout"], "claude": ["reviewer", "--model", "claude-opus-5-6"]}
        for label, arguments in cases.items():
            with self.subTest(case=label):
                self.log.unlink(missing_ok=True)

                # When
                completed = self.run_runner(*arguments, extra_env=extra)

                # Then
                self.assertEqual(0, completed.returncode, completed.stderr)
                calls = self.calls()
                self.assertEqual(4 if label == "codex" else 1, len(calls))
                for call in calls:
                    self.assertEqual({None}, set(call["guard_env"].values()))
                    self.assertEqual("kept-1", call["passed"])

    def test_훅이_신뢰되지_않아_하트비트가_없으면_untrusted를_밝히고_hooks_안내를_낸다(self):
        """쓰기 실행의 preflight 하트비트가 없고 hooks/list의 가드 훅이 untrusted이면 종료 코드 4와 untrusted 원인, /hooks 안내를 낸다."""
        # Given
        config = {"no_heartbeat": True, "hooks_trust": "untrusted"}

        # When
        completed = self.run_runner("worker", "--add-dir", str(self.base), config=config)

        # Then
        self.assertEqual(4, completed.returncode)
        self.assertIn("not trusted or not enabled", completed.stderr)
        self.assertIn("trust=untrusted", completed.stderr)
        self.assertIn("/hooks", completed.stderr)
        evidence = self.status(completed)["evidence"]
        self.assertEqual("untrusted", evidence["cause"])
        self.assertEqual(["untrusted"], [hook["trust"] for hook in evidence["hooks"]])

    def test_가드_스위치가_자식_환경에_남아_있으면_스위치를_원인으로_밝히고_hooks를_말하지_않는다(self):
        """제거를 건너뛰어 스위치가 자식이 받은 환경에 남은 상태에서 하트비트가 없으면 종료 코드 4와 스위치 이름을 내고 /hooks는 말하지 않는다."""
        # Given
        environment = {
            "PATH": str(self.bin), "HOME": str(self.base), "CODEX_HOME": str(self.codex_home),
            "CLAUDE_CONFIG_DIR": str(self.claude_home), "XDG_STATE_HOME": str(self.state_home),
            "FAKE_LOG": str(self.log), "FAKE_CONFIG": json.dumps({"no_heartbeat": True}),
            "HEI5ENBUG_APPROVAL_GUARD": "false",
        }
        argv = ["scout", "--assignment", str(self.assignment), "--result", str(self.result)]
        output, errors = io.StringIO(), io.StringIO()

        # When
        with mock.patch.dict(os.environ, environment, clear=True), mock.patch.object(role_runner_child, "GUARD_SWITCHES", ()):
            with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
                code = role_runner.main(argv)

        # Then
        self.assertEqual(4, code)
        self.assertIn("switched off", errors.getvalue())
        self.assertIn("HEI5ENBUG_APPROVAL_GUARD=false", errors.getvalue())
        self.assertNotIn("/hooks", errors.getvalue())
        self.assertEqual("switch", json.loads(output.getvalue().strip().splitlines()[-1])["evidence"]["cause"])

    def test_도구를_쓰지_않은_실행은_하트비트가_없어도_통과한다(self):
        """rollout에 도구 호출이 없으면 가드가 막을 호출이 없으므로 하트비트 없이 종료 코드 0이고 tool_calls는 0이다."""
        # Given
        config = {"no_heartbeat": True, "no_tool_calls": True}

        # When
        completed = self.run_runner("scout", config=config)

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual(0, self.status(completed)["evidence"]["tool_calls"])
        self.assertEqual("codex answer", self.result.read_text())

    def test_웹_검색_호출은_도구_호출로_세지_않는다(self):
        """web_search_call만 있는 rollout은 도구 호출 0건이다."""
        # Given
        config = {"no_heartbeat": True, "no_tool_calls": True}

        # When
        completed = self.run_runner("researcher", config=config)

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual(0, self.status(completed)["evidence"]["tool_calls"])

    def test_웹_검색만_실행하는_exec_호출은_도구_호출로_세지_않는다(self):
        """코드 모드 exec가 tools.web__run만 부르면 셸 호출이 없어 가드 하트비트가 없어도 통과하고 tool_calls는 0이다."""
        # Given
        config = {"no_heartbeat": True, "exec_input": "const r = await tools.web__run({search_query:[{q:'x'}]}); text(r)"}

        # When
        completed = self.run_runner("researcher", config=config)

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual(0, self.status(completed)["evidence"]["tool_calls"])

    def test_셸_도구를_함께_부르는_exec_호출은_하트비트가_없으면_결과를_버린다(self):
        """exec가 tools.web__run과 tools.exec_command를 함께 부르면 도구 호출 1건으로 세어 PreToolUse 하트비트가 없을 때 종료 코드 4를 낸다."""
        # Given
        config = {"no_heartbeat": True, "exec_input": "await tools.web__run({}); await tools.exec_command({cmd:'ls'})"}

        # When
        completed = self.run_runner("researcher", config=config)

        # Then
        self.assertEqual(4, completed.returncode, completed.stderr)

    def test_Codex는_일반_하트비트만_있으면_도구를_쓴_결과를_버린다(self):
        """일반 하트비트만 있고 PreToolUse 증거가 없으면 도구를 쓴 실행의 결과를 버리고 종료 코드 4를 낸다."""
        # Given
        config = {"legacy_only": True}

        # When
        completed = self.run_runner("scout", config=config)

        # Then
        self.assertEqual(4, completed.returncode)
        self.assertIn("its cause is unknown", completed.stderr)
        self.assertEqual(1, len(self.executions()))
        self.assertTrue(self.status(completed)["evidence"]["heartbeat"].endswith(".PreToolUse"))
        self.assertFalse(self.result.exists())

    def test_Codex는_차단하지_않는_이벤트_하트비트로_통과하지_않는다(self):
        """UserPromptSubmit이나 SessionStart 증거만으로는 도구를 쓴 Codex 실행이 PreToolUse 검사를 통과할 수 없다."""
        # Given
        configurations = [{"heartbeat_event": event} for event in ("UserPromptSubmit", "SessionStart")]

        # When
        outcomes = [self.run_runner("scout", config=config).returncode for config in configurations]

        # Then
        self.assertEqual([4, 4], outcomes)
        self.assertFalse(self.result.exists())

    def test_Codex_resume도_일반_하트비트만_있으면_할당을_보내지_않는다(self):
        """기존 스레드 재개에서도 일반 하트비트만 있으면 실행 전에 종료 코드 4를 낸다."""
        # Given
        heartbeat = self.state_home / "hei5enbug-agent-setup" / "heartbeats" / f"codex-{THREAD}"
        heartbeat.parent.mkdir(parents=True)
        heartbeat.touch()

        # When
        completed = self.run_runner("scout", "--resume", THREAD)

        # Then
        self.assertEqual(4, completed.returncode)
        self.assertIn("its cause is unknown", completed.stderr)
        self.assertEqual([], self.executions())
        self.assertFalse(self.result.exists())

    def test_Codex는_PreToolUse_하트비트만_있어도_통과한다(self):
        """Codex의 PreToolUse 하트비트가 있으면 일반 파일이 없어도 통과한다."""
        # Given
        config = {"event_only": True}

        # When
        completed = self.run_runner("scout", config=config)

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual(1, len(self.executions()))

    def test_Codex_출력에_thread_id가_없으면_종료_코드_4이고_결과를_남기지_않는다(self):
        """출력에 thread.started가 없으면 rollout을 찾을 수 없어 종료 코드 4이다."""
        # Given
        config = {"no_thread": True}

        # When
        completed = self.run_runner("scout", config=config)

        # Then
        self.assertEqual(4, completed.returncode)
        self.assertEqual(1, len(self.executions()))
        self.assertFalse(self.result.exists())

    def test_쓰기_Codex_실행은_true_한_번으로_훅을_확인한_뒤_같은_스레드에_할당을_보낸다(self):
        """쓰기 실행의 첫 codex exec는 true 한 번과 OK 응답을 요청하고, 같은 설정의 exec resume이 할당을 전달한다."""
        # Given
        directory = str(self.base)
        arguments = ["worker", "--add-dir", directory]

        # When
        completed = self.run_runner(*arguments)

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        first, second = self.executions()
        self.assertEqual("Run the shell command `true` exactly once, then reply with OK only.", first["stdin"])
        self.assertIn("Find the answer.", second["stdin"])
        output = first["argv"][first["argv"].index("-o") + 1]
        self.assertNotEqual(str(self.result), output)
        self.assertEqual(self.codex_start_argv(sandbox="workspace-write", add_dirs=(directory,), output=output), first["argv"])
        self.assertEqual(self.codex_resume_argv(sandbox="workspace-write", roots=(directory,)), second["argv"])
        self.assertEqual(THREAD, self.status(completed)["evidence"]["session"])
        self.assertEqual("codex answer", self.result.read_text())

    def test_쓰기_Codex_실행은_app_server를_부르지_않고_preflight_경로를_탄다(self):
        """worker, 쓰기 capability, --resume한 worker는 codex app-server를 부르지 않으므로 app-server가 실패해도 통과한다."""
        # Given
        self.beat("codex", THREAD)
        config = {"hooks_exit": 5, "turns": [{"model": LANGUAGE_CODEX_MODEL, "effort": "high"}]}
        cases = {
            "worker": ["worker", "--add-dir", str(self.base)],
            "resumed worker": ["worker", "--add-dir", str(self.base), "--resume", THREAD],
            "capability": ["language", "--host", "claude", "--instructions", str(self.instructions)],
        }
        for label, arguments in cases.items():
            with self.subTest(case=label):
                self.log.unlink(missing_ok=True)
                run_config = config if label == "capability" else {"hooks_exit": 5}

                # When
                completed = self.run_runner(*arguments, config=run_config)

                # Then
                self.assertEqual(0, completed.returncode, completed.stderr)
                self.assertEqual([], self.app_server_calls())
                self.assertEqual(1 if label == "resumed worker" else 2, len(self.executions()))

    def test_쓰기_Codex_훅_하트비트가_없으면_할당을_보내지_않고_종료_코드_4이다(self):
        """쓰기 실행에서 preflight thread의 하트비트가 없으면 훅이 신뢰된 상태라 원인 불명으로 할당 없이 종료 코드 4이다."""
        # Given
        config = {"no_heartbeat": True}

        # When
        completed = self.run_runner("worker", "--add-dir", str(self.base), config=config)

        # Then
        self.assertEqual(4, completed.returncode)
        self.assertIn("its cause is unknown", completed.stderr)
        self.assertEqual(["Run the shell command `true` exactly once, then reply with OK only."],
                         [call["stdin"] for call in self.executions()])
        self.assertFalse(self.result.exists())
        self.assertFalse(self.status(completed)["verified"])

    def test_쓰기_Codex_preflight에_thread_id가_없으면_종료_코드_4이고_할당을_보내지_않는다(self):
        """쓰기 실행의 preflight 출력에 thread.started가 없으면 하트비트를 확인할 수 없어 종료 코드 4이다."""
        # Given
        config = {"no_thread": True}

        # When
        completed = self.run_runner("worker", "--add-dir", str(self.base), config=config)

        # Then
        self.assertEqual(4, completed.returncode)
        self.assertIn("Codex preflight output", completed.stderr)
        self.assertEqual(1, len(self.executions()))
        self.assertFalse(self.result.exists())

    def test_쓰기_Codex는_일반_하트비트만_있으면_할당을_보내지_않는다(self):
        """쓰기 실행에서 일반 하트비트만 있고 PreToolUse 증거가 없으면 할당 없이 종료 코드 4이다."""
        # Given
        config = {"legacy_only": True}

        # When
        completed = self.run_runner("worker", "--add-dir", str(self.base), config=config)

        # Then
        self.assertEqual(4, completed.returncode)
        self.assertEqual(1, len(self.executions()))
        self.assertTrue(self.status(completed)["evidence"]["heartbeat"].endswith(".PreToolUse"))
        self.assertFalse(self.result.exists())

    def test_하트비트는_XDG_STATE_HOME이_없으면_홈의_local_state를_본다(self):
        """XDG_STATE_HOME이 없으면 ~/.local/state 아래 하트비트로 확인한다."""
        # Given
        extra = {"XDG_STATE_HOME": None}

        # When
        completed = self.run_runner("scout", extra_env=extra)

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        heartbeat = self.base / ".local" / "state" / "hei5enbug-agent-setup" / "heartbeats" / f"codex-{THREAD}.PreToolUse"
        self.assertTrue(heartbeat.is_file())

    def test_resume은_기존_하트비트가_있을_때만_할당을_보낸다(self):
        """--resume은 그 thread의 하트비트를 먼저 확인하고, 없으면 할당 없이 종료 코드 4이다."""
        # Given
        config = {"no_heartbeat": True}

        # When
        completed = self.run_runner("scout", "--resume", THREAD, config=config)

        # Then
        self.assertEqual(4, completed.returncode)
        self.assertIn("its cause is unknown", completed.stderr)
        self.assertEqual([], self.executions())
        self.assertEqual(1, len(self.app_server_calls()))

    def test_resume은_훅이_준비되지_않았으면_하트비트가_있어도_할당을_보내지_않는다(self):
        """--resume도 먼저 hook 점검을 하므로 훅이 신뢰되지 않았으면 종료 코드 4이고 exec를 보내지 않는다."""
        # Given
        self.beat("codex", THREAD)
        config = {"hooks_trust": "untrusted"}

        # When
        completed = self.run_runner("scout", "--resume", THREAD, config=config)

        # Then
        self.assertEqual(4, completed.returncode)
        self.assertIn(role_runner.CODEX_HOOKS_MESSAGE, completed.stderr)
        self.assertEqual([], self.executions())
        self.assertFalse(self.result.exists())

    def test_Claude_하트비트가_없으면_종료_코드_4이고_결과를_쓰지_않는다(self):
        """Claude 실행 뒤 결과 JSON의 session_id 하트비트가 없으면 종료 코드 4이고 결과를 남기지 않는다."""
        # Given
        config = {"no_heartbeat": True}

        # When
        completed = self.run_runner("reviewer", "--model", "claude-opus-5-6", config=config)

        # Then
        self.assertEqual(4, completed.returncode)
        self.assertIn("The approval guard wrote no heartbeat in Claude Code and its cause is unknown", completed.stderr)
        self.assertFalse(self.result.exists())

    def test_Claude_transcript의_synthetic_항목은_건너뛰고_나머지만_검증한다(self):
        """모델이 <synthetic>인 assistant 항목은 건너뛰고, 남은 항목이 하나 이상이며 모두 모델과 effort가 맞으면 통과한다."""
        # Given
        config = {"entries": [{"model": "claude-opus-5-6", "effort": "high"}, {"model": "<synthetic>"}]}

        # When
        completed = self.run_runner("reviewer", "--model", "claude-opus-5-6", config=config)

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual(1, self.status(completed)["evidence"]["entries"])

    def test_Claude_transcript에_synthetic_항목만_있거나_나머지가_다르면_종료_코드_4이다(self):
        """synthetic 항목만 있으면 실제 모델 증거가 없고, 다른 항목의 모델이나 effort가 다르면 synthetic이 있어도 종료 코드 4이다."""
        # Given
        synthetic = {"model": "<synthetic>"}
        cases = [
            {"entries": [synthetic]},
            {"entries": [synthetic, {"model": "claude-haiku-5-5", "effort": "high"}]},
            {"entries": [synthetic, {"model": "claude-opus-5-6", "effort": "xhigh"}]},
        ]

        # When
        outcomes = [
            self.run_runner("reviewer", "--model", "claude-opus-5-6", config=config).returncode for config in cases
        ]

        # Then
        self.assertEqual([4, 4, 4], outcomes)
        self.assertFalse(self.result.exists())

    def test_Claude_하트비트가_session_id_이름으로_있으면_통과한다(self):
        """Claude 결과의 session_id로 이름 붙은 하트비트가 있으면 검증이 통과한다."""
        # When
        completed = self.run_runner("reviewer", "--model", "claude-opus-5-6")

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        heartbeat = self.state_home / "hei5enbug-agent-setup" / "heartbeats" / f"claude-{self.logged()['session']}"
        self.assertTrue(heartbeat.is_file())

    def test_Claude는_UserPromptSubmit_하트비트만_있어도_통과한다(self):
        """Claude는 UserPromptSubmit 하트비트가 있으면 일반 파일이 없어도 검증이 통과한다."""
        # Given
        config = {"event_only": True}

        # When
        completed = self.run_runner("reviewer", "--model", "claude-opus-5-6", config=config)

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual("claude answer", self.result.read_text())

    def test_Claude는_일반_하트비트를_계속_허용한다(self):
        """Claude는 기존 일반 하트비트만 있어도 검증이 통과한다."""
        # Given
        config = {"legacy_only": True}

        # When
        completed = self.run_runner("reviewer", "--model", "claude-opus-5-6", config=config)

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual("claude answer", self.result.read_text())

    def pair_args(self, *names):
        """Write one assignment and result path per name, with the assignment text ASSIGN_<name>, and return their arguments."""
        arguments = []
        for name in names:
            assignment = self.base / f"assignment-{name}.md"
            assignment.write_text(f"ASSIGN_{name}\nDetails for {name}.\n")
            arguments += ["--assignment", str(assignment), "--result", str(self.base / f"result-{name}.md")]
        return arguments

    def status_lines(self, completed):
        return [json.loads(line) for line in completed.stdout.strip().splitlines()]

    def test_effort를_생략하면_자식_명령과_상태_줄은_범위의_하한을_쓴다(self):
        """--effort가 없으면 scout는 레지스트리 실행기 항목의 하한 high를 자식 명령과 상태 줄에 쓴다."""
        # Given
        arguments = ["scout"]

        # When
        completed = self.run_runner(*arguments)

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual(self.codex_argv(effort="high"), self.logged()["argv"])
        self.assertEqual("high", self.status(completed)["effort"])

    def test_effort_xhigh는_범위_안이면_Codex_자식_명령과_상태_줄에_그대로_쓰인다(self):
        """scout에 --effort xhigh를 주면 codex exec이 xhigh로 실행되고 상태 줄이 xhigh와 검증 성공을 보고한다."""
        # Given
        arguments = ["scout", "--effort", "xhigh"]
        config = {"turns": [{"model": "gpt-6-luna", "effort": "xhigh"}]}

        # When
        completed = self.run_runner(*arguments, config=config)

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual(self.codex_argv(effort="xhigh"), self.logged()["argv"])
        status = self.status(completed)
        self.assertEqual(("xhigh", True), (status["effort"], status["verified"]))

    def test_effort_xhigh는_Claude_capability_자식_명령에도_넘어간다(self):
        """review의 Codex 호스트 대체 항목은 Claude 실행기이고, --effort xhigh는 claude -p의 --effort로 넘어간다."""
        # Given
        arguments = ["review", "--host", "codex", "--fallback", "--instructions", str(self.instructions), "--effort", "xhigh"]
        config = {"entries": [{"model": "claude-opus-5-6", "effort": "xhigh"}]}

        # When
        completed = self.run_runner(*arguments, config=config)

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual(self.claude_argv(effort="xhigh"), self.logged()["argv"])

    def test_agent_모드의_effort는_대체_항목의_범위_안에서_고른다(self):
        """agent 모드는 대체 항목의 범위를 쓰므로 scout의 Luna 대체에 --effort xhigh를 넘길 수 있다."""
        # Given
        arguments = ["agent", "--name", "hei5enbug-agent-setup:scout", "--fallback", "--effort", "xhigh"]
        config = {"turns": [{"model": "gpt-6-luna", "effort": "xhigh"}]}

        # When
        completed = self.run_runner(*arguments, config=config)

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual(self.codex_argv(search=True, effort="xhigh"), self.logged()["argv"])

    def test_범위_밖_effort는_자식을_띄우기_전에_종료_코드_2이고_허용_수준을_이유에_적는다(self):
        """범위 위(max), 범위 아래(medium), 모르는 값, 범위가 없는 항목의 다른 값은 모두 종료 코드 2이고 허용 수준을 알려준다."""
        # Given
        instructions = ["--instructions", str(self.instructions)]
        cases = [
            (["scout", "--effort", "max"], "high or xhigh"),
            (["scout", "--effort", "medium"], "high or xhigh"),
            (["scout", "--effort", "turbo"], "high or xhigh"),
            (["investigation", "--host", "codex", "--fallback", "--effort", "high", *instructions], "use medium"),
        ]
        for arguments, allowed in cases:
            with self.subTest(arguments=arguments):
                # When
                completed = self.run_runner(*arguments)

                # Then
                self.assertEqual(2, completed.returncode, completed.stderr)
                self.assertIn(allowed, completed.stderr)
                self.assertFalse(self.log.exists())

    def test_max_effort가_없는_항목은_자기_effort를_명시해도_통과한다(self):
        """investigation의 Codex 호스트 대체는 범위가 없는 medium 항목이므로 --effort medium만 통과한다."""
        # Given
        arguments = ["investigation", "--host", "codex", "--fallback", "--effort", "medium", "--instructions", str(self.instructions)]
        config = {"model": "claude-haiku-5-5", "entries": [{"model": "claude-haiku-5-5", "effort": "medium"}]}

        # When
        completed = self.run_runner(*arguments, config=config)

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual(self.claude_argv(model="claude-haiku-5-5", effort="medium"), self.logged()["argv"])

    def test_허용_수준은_효과_규칙과의_교집합이다(self):
        """모델의 효과 규칙이 high만 허용하면 xhigh까지 열린 항목이어도 --effort xhigh는 UsageError이고 high만 안내한다."""
        # Given
        argv = [
            "reviewer", "--model", "claude-opus-5-6", "--effort", "xhigh",
            "--assignment", str(self.assignment), "--result", str(self.result),
        ]
        parsed = role_runner.build_parser().parse_args(argv)

        # When
        with mock.patch.dict(role_runner.REGISTRY["effort_rules"], {"claude-opus-5-6": ["high"]}):
            with self.assertRaises(role_runner.UsageError) as caught:
                role_runner.plan(parsed)

        # Then
        self.assertIn("use high", str(caught.exception))

    def test_읽기_전용_두_쌍은_자식을_동시에_시작하고_상태_줄_둘을_찍는다(self):
        """scout에 쌍 둘을 주면 두 자식의 exec가 겹쳐 시작되고, 상태 줄 둘과 결과 파일 둘이 남는다."""
        # Given
        pairs = self.pair_args("A", "B")

        # When
        completed = self.run_runner(
            "scout", *pairs, assignment=False, result=False, config={"overlap": 2, "thread_per_run": True},
        )

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        executions = self.executions()
        self.assertEqual(2, len(executions))
        self.assertEqual(2, len({call["scratch"] for call in executions}))
        self.assertNotIn("resume", [item for call in executions for item in call["argv"]])
        self.assertEqual(2, len(self.app_server_calls()))
        self.assertEqual({True}, {line["verified"] for line in self.status_lines(completed)})
        self.assertEqual(2, len(self.status_lines(completed)))
        self.assertEqual(["codex answer"] * 2, [(self.base / f"result-{name}.md").read_text() for name in "AB"])
        prompts = [call["stdin"] for call in executions]
        self.assertEqual({"A", "B"}, {name for name in "AB" if any(f"ASSIGN_{name}" in prompt for prompt in prompts)})

    BUDGET_ENV = {
        "HEI5ENBUG_PARENT_SESSION": "claude:demo-session",
        "CLAUDE_PLUGIN_OPTION_REQUEST_RETRY_CAP": "0",
    }

    def test_쌍이_일곱이어도_모두_받아_각각_실행한다(self):
        """쌍을 일곱 주면 사용법 오류 없이 자식 일곱이 실행되고 종료 코드는 0이다."""
        # Given
        pairs = self.pair_args(*"ABCDEFG")

        # When
        completed = self.run_runner("scout", *pairs, assignment=False, result=False, config={"thread_per_run": True})

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual(7, len(self.executions()))

    def test_요청_한도를_넘는_쌍은_자식_없이_종료_코드_5와_멈춤_메시지로_끝난다(self):
        """요청당 실행 한도가 1이면 둘째 쌍은 자식을 띄우지 않고 종료 코드 5, 한도 메시지, cap 증거로 끝난다."""
        # Given
        pairs = self.pair_args("A", "B")
        env = {**self.BUDGET_ENV, "CLAUDE_PLUGIN_OPTION_REQUEST_RUN_CAP": "1"}

        # When
        completed = self.run_runner("scout", *pairs, assignment=False, result=False, extra_env=env)

        # Then
        lines = self.status_lines(completed)
        self.assertEqual(5, completed.returncode, completed.stderr)
        self.assertEqual(sorted([0, 5]), sorted(line["exit"] for line in lines))
        denied = next(line for line in lines if line["exit"] == 5)
        self.assertTrue(denied["evidence"]["cap"])
        self.assertIn("Request cap reached", completed.stderr)
        self.assertEqual(1, len(self.executions()))

    def test_병렬_한도가_1이면_쌍을_하나씩_차례로_실행한다(self):
        """사용자가 한도 1을 고르면 한 쌍이 끝난 뒤 다음 쌍을 시작한다."""
        # Given
        pairs = self.pair_args("A", "B", "C")
        env = {**self.BUDGET_ENV, "CLAUDE_PLUGIN_OPTION_REQUEST_RUN_CAP": "0"}
        with mock.patch.dict(os.environ, {"XDG_STATE_HOME": str(self.state_home)}):
            parallel_limit.main(["choose", "--session", "claude:demo-session", "--limit", "1"])

        # When
        completed = self.run_runner(
            "scout", *pairs, assignment=False, result=False, config={"record_finish": True, "thread_per_run": True},
            extra_env=env,
        )

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        executions = sorted(self.executions(), key=lambda call: call["started"])
        self.assertEqual(3, len(executions))
        for first, second in zip(executions, executions[1:]):
            finished = int(self.log.with_suffix(f".json.{first['pid']}.finished").read_text())
            self.assertLess(finished, second["started"])

    def test_선택이_없으면_두_호스트_실행_뒤에도_역할_실행기를_시작한다(self):
        """메모리 권장 수가 2이고 두 호스트 에이전트가 실행 중이어도 선택이 없으면 역할 실행기를 시작한다."""
        # Given
        who = ("claude", "demo-session")
        env = {
            **self.BUDGET_ENV, "HEI5ENBUG_PARALLEL_LIMIT_MAX": "2",
            "HEI5ENBUG_MACHINE_COUNTERS_FOR_TESTS": "1.0,12,0.5,0.5",
            "HEI5ENBUG_AVAILABLE_MEMORY_MB_FOR_TESTS": "1024",
        }
        with (
            mock.patch.dict(os.environ, {**env, "XDG_STATE_HOME": str(self.state_home)}, clear=True),
            mock.patch.object(parallel_limit, "memory_pressure_level", return_value=None),
        ):
            os.environ.pop("HEI5ENBUG_PARENT_SESSION")
            report = request_budget_hook.on_prompt({"cwd": str(self.workspace)}, who)
            request_budget.admit(who, "worker", "demo-host-1")
            request_budget.admit(who, "worker", "demo-host-2")

        # When
        completed = self.run_runner("scout", extra_env=env)

        # Then
        self.assertIn("Memory recommendation: 2 parallel runs", report["hookSpecificOutput"]["additionalContext"])
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual(1, len(self.executions()))

    def test_다른_실행기의_실행이_끝나면_기다리던_실행기를_시작한다(self):
        """호스트와 다른 실행기가 두 자리를 채우면 다음 실행기는 기다리다가 다른 실행기가 끝날 때 시작한다."""
        # Given
        who = ("claude", "demo-session")
        args = role_runner.build_parser().parse_args(
            ["scout", "--assignment", str(self.assignment), "--result", str(self.result)],
        )
        run = role_runner.plan(args)
        external = role_runner.Gate(run, who)
        queued = role_runner.Gate(run, who)
        waiting = threading.Event()
        original_wait = queued.condition.wait
        results = []

        def wait(timeout):
            waiting.set()
            return original_wait(timeout)

        worker = threading.Thread(target=lambda: results.append(queued.acquire("demo-queued")), daemon=True)
        with mock.patch.dict(os.environ, {"XDG_STATE_HOME": str(self.state_home)}), \
                mock.patch.object(queued.condition, "wait", side_effect=wait):
            parallel_limit.main(["choose", "--session", "claude:demo-session", "--limit", "2"])
            request_budget.admit(who, "worker", "demo-host")
            external.acquire("demo-external")

            # When
            worker.start()
            blocked = waiting.wait(timeout=3)
            external.release("demo-external", ok=True)
            worker.join(timeout=3)

        # Then
        self.assertTrue(blocked)
        self.assertFalse(worker.is_alive())
        self.assertEqual([None], results)

    def test_배치의_종료_코드는_쌍_가운데_가장_큰_값이고_상태_줄은_입력_순서다(self):
        """첫 쌍이 실행 오류(3), 둘째 쌍이 답변 없음(4)이면 종료 코드는 4이고 상태 줄은 입력 순서로 3, 4이다."""
        # Given
        pairs = self.pair_args("A", "B")
        config = {"exit_when": {"ASSIGN_A": 1}, "no_answer_when": ["ASSIGN_B"]}

        # When
        completed = self.run_runner("scout", *pairs, assignment=False, result=False, config=config)

        # Then
        self.assertEqual(4, completed.returncode, completed.stderr)
        self.assertEqual([3, 4], [line["exit"] for line in self.status_lines(completed)])
        self.assertEqual([False, False], [line["verified"] for line in self.status_lines(completed)])

    def run_in_process(self, argv, failing_result):
        """Run the runner in this process with the fake CLIs, and make discarding the result named failing_result raise OSError."""
        environment = {
            "PATH": str(self.bin), "HOME": str(self.base), "CODEX_HOME": str(self.codex_home),
            "CLAUDE_CONFIG_DIR": str(self.claude_home), "XDG_STATE_HOME": str(self.state_home),
            "FAKE_LOG": str(self.log), "FAKE_CONFIG": json.dumps({}),
        }
        original = role_runner.discard

        def discard(path):
            if Path(path).name == failing_result:
                raise PermissionError("result is locked")
            original(path)

        output, errors = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, environment, clear=True), mock.patch.object(role_runner, "discard", discard):
            with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
                code = role_runner.main(argv)
        lines = [json.loads(line) for line in output.getvalue().strip().splitlines()]
        return code, lines, errors.getvalue()

    def test_한_쌍의_결과_파일_처리에서_OSError가_나도_배치는_나머지_쌍의_상태_줄을_찍고_종료_코드_3이다(self):
        """한 쌍의 결과 파일을 지우다 OSError가 나면 그 쌍만 종료 코드 3 상태 줄과 stderr 오류가 되고 다른 쌍은 검증 성공으로 끝난다."""
        # Given
        argv = ["scout", *self.pair_args("A", "B")]

        # When
        code, lines, errors = self.run_in_process(argv, "result-B.md")

        # Then
        self.assertEqual(3, code)
        self.assertEqual([0, 3], [line["exit"] for line in lines])
        self.assertEqual([True, False], [line["verified"] for line in lines])
        self.assertIn("result is locked", errors)
        self.assertEqual("codex answer", (self.base / "result-A.md").read_text())

    def test_한_쌍만_줄_때도_결과_파일_OSError는_종료_코드_3_상태_줄이다(self):
        """쌍이 하나여도 결과 파일 처리 OSError는 예외로 새지 않고 종료 코드 3 상태 줄과 stderr 오류가 된다."""
        # Given
        argv = ["scout", *self.pair_args("A")]

        # When
        code, lines, errors = self.run_in_process(argv, "result-A.md")

        # Then
        self.assertEqual(3, code)
        self.assertEqual([(3, False)], [(line["exit"], line["verified"]) for line in lines])
        self.assertIn("result is locked", errors)

    def test_읽기_전용_Claude_reviewer도_쌍_여럿을_받는다(self):
        """reviewer를 Claude 모델로 실행할 때도 쌍 둘이 각각 claude 자식 하나씩으로 실행되고 종료 코드 0이다."""
        # Given
        pairs = self.pair_args("A", "B")

        # When
        completed = self.run_runner("reviewer", "--model", "claude-opus-5-6", *pairs, assignment=False, result=False)

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual(["claude", "claude"], [call["name"] for call in self.calls()])
        self.assertEqual(2, len(self.status_lines(completed)))

    def test_쓰기_대상과_잘못된_쌍은_자식을_띄우기_전에_종료_코드_2이다(self):
        """쓰기 대상, 개수 불일치, 결과 중복, 결과와 같은 assignment, 쌍 둘과 --resume은 자식 없이 종료 코드 2이다."""
        # Given
        approved = str(self.base / "approved")
        instructions = ["--instructions", str(self.instructions)]
        two = self.pair_args("A", "B")
        shared = str(self.base / "result-shared.md")
        duplicate = [two[0], two[1], two[2], two[1]]
        crossed = [two[0], two[1], two[2], two[0]]
        cases = {
            "worker": (["worker", "--add-dir", approved, *two], "read-only"),
            "writing capability": (["implementation", "--host", "codex", "--fallback", "--add-dir", approved, *instructions, *two], "read-only"),
            "writing agent": (["agent", "--name", "hei5enbug-agent-setup:worker", "--fallback", "--add-dir", approved, *two], "read-only"),
            "unequal counts": (["scout", "--assignment", two[1], "--assignment", two[5], "--result", two[3]], "equal numbers"),
            "duplicate result": (["scout", *duplicate], "different file"),
            "assignment equals result": (["scout", "--assignment", two[1], "--result", two[3], "--assignment", two[3], "--result", shared], "different files"),
            "resume": (["scout", "--resume", THREAD, *two], "--resume"),
        }
        for label, (arguments, reason) in cases.items():
            with self.subTest(case=label):
                # When
                completed = self.run_runner(*arguments, assignment=False, result=False)

                # Then
                self.assertEqual(2, completed.returncode, completed.stderr)
                self.assertIn(reason, completed.stderr)
                self.assertFalse(self.log.exists())

    def test_읽기_전용_Codex_명령은_exec에_스킬_목록_끄기를_넘긴다(self):
        """scout의 assignment exec는 -c skills.max_context_tokens=1을 넘기고 MCP 목록 조회는 넘기지 않는다."""
        # Given
        arguments = ["scout"]

        # When
        completed = self.run_runner(*arguments)

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        (execution,) = self.executions()
        argv = execution["argv"]
        self.assertEqual("-c", argv[argv.index("skills.max_context_tokens=1") - 1])
        listing = self.calls()[0]["argv"]
        self.assertNotIn("skills.max_context_tokens=1", listing)

    def test_쓰기_Codex_명령은_스킬_목록_끄기를_넘기지_않는다(self):
        """worker는 쓰기 실행이므로 assignment exec에 skills.max_context_tokens를 넘기지 않는다."""
        # Given
        arguments = ["worker", "--add-dir", str(self.base)]

        # When
        completed = self.run_runner(*arguments)

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        for call in self.executions():
            self.assertNotIn("skills.max_context_tokens=1", call["argv"])

    def test_읽기_전용_Claude_명령은_슬래시_명령_끄기를_넘긴다(self):
        """읽기 전용 reviewer의 claude -p 명령은 --disable-slash-commands를 넘긴다."""
        # Given
        arguments = ["reviewer", "--model", "claude-opus-5-6"]

        # When
        completed = self.run_runner(*arguments)

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertIn("--disable-slash-commands", self.logged()["argv"])

    def test_쓰기_Claude_명령은_슬래시_명령_끄기를_넘기지_않는다(self):
        """쓰기 worker의 claude -p 명령은 --disable-slash-commands를 넘기지 않는다."""
        # Given
        directory = self.base / "one"
        directory.mkdir()

        # When
        code, _ = self.run_claude_worker(["worker", "--add-dir", str(directory)])

        # Then
        self.assertEqual(0, code)
        self.assertNotIn("--disable-slash-commands", self.logged()["argv"])

    def run_claude_worker(self, arguments, config=None):
        """Run the name-only worker role on the Claude path by pinning the role model to Claude, in this process."""
        argv = [*with_heavy_choice(arguments), "--assignment", str(self.assignment), "--result", str(self.result)]
        environment = {
            "PATH": str(self.bin), "HOME": str(self.base), "CODEX_HOME": str(self.codex_home),
            "CLAUDE_CONFIG_DIR": str(self.claude_home), "XDG_STATE_HOME": str(self.state_home),
            "FAKE_LOG": str(self.log), "FAKE_CONFIG": json.dumps(config or {"model": "claude-haiku-5-5"}),
        }
        output = io.StringIO()
        with mock.patch.dict(os.environ, environment, clear=True), mock.patch.object(role_runner, "ROLE_MODEL", "claude-haiku-5-5"):
            with contextlib.redirect_stdout(output), contextlib.redirect_stderr(io.StringIO()):
                code = role_runner.main(argv)
        return code, output.getvalue()

    def test_Claude_worker_역할은_dontAsk와_add_dir_편집_규칙만_쓴다(self):
        """이름만 주는 worker 역할의 Claude 경로는 acceptEdits와 맨 Edit·Write 대신 dontAsk와 디렉터리별 Edit 규칙을 쓴다."""
        # Given
        directories = [self.base / "one", self.base / "two"]
        for directory in directories:
            directory.mkdir()
        arguments = ["worker", "--add-dir", str(directories[0]), "--add-dir", str(directories[1])]

        # When
        code, _ = self.run_claude_worker(arguments)

        # Then
        self.assertEqual(0, code)
        argv = self.logged()["argv"]
        self.assertEqual(
            ["-p", "--model", "claude-haiku-5-5", "--effort", "high", "--output-format", "json",
               "--tools", "Read", "Grep", "Glob", "Bash", "Edit", "Write", "--strict-mcp-config",
               "--permission-mode", "dontAsk", "--allowedTools", "Read", "Grep", "Glob", "Bash",
               *[f"Edit(/{item.resolve().as_posix()}/**)" for item in directories],
               "--add-dir", str(directories[0]), "--add-dir", str(directories[1])],
            argv,
        )
        self.assertNotIn("acceptEdits", argv)
        self.assertNotIn("Edit", allowed_rules(argv))
        self.assertNotIn("Write", allowed_rules(argv))

    def test_Claude_worker_역할은_add_dir_없이는_종료_코드_2이다(self):
        """쓰는 역할의 Claude 경로가 --add-dir 없이 호출되면 자식을 띄우지 않고 사용 오류로 끝난다."""
        # When
        code, output = self.run_claude_worker(["worker"])

        # Then
        self.assertEqual(2, code)
        self.assertFalse(self.log.exists())
        self.assertEqual(2, json.loads(output.strip().splitlines()[-1])["exit"])

    def test_작업자_할당의_SQL_추가_범위를_자식에게_전달한다(self):
        # Given
        self.assignment.write_text("Task: Change one default.\nSQL additions: Run_Record.Retry_Window\n")

        # When
        code, _ = self.run_claude_worker(["worker", "--add-dir", str(self.assignment.parent)])

        # Then
        self.assertEqual(0, code)
        self.assertEqual("run_record.retry_window", self.logged()["sql_additions"])

    SCRATCH_VARIABLES = ("TMPDIR", "TMPPREFIX", "UV_CACHE_DIR", "XDG_CACHE_HOME", "PYTHONPYCACHEPREFIX", "npm_config_cache", "PIP_CACHE_DIR")

    def system_temp(self):
        """A system temp folder for one run, set through TMPDIR so the scratch folder lands inside it."""
        folder = self.base / "system-temp"
        folder.mkdir(exist_ok=True)
        return folder

    def plant_earlier_turn(self, folder):
        """Plant the rollout of an earlier invocation whose one turn could write only the folder it names."""
        rollout = self.codex_home / "sessions" / "2026" / "10" / "12" / f"rollout-2026-10-12T00-00-00-{THREAD}.jsonl"
        rollout.parent.mkdir(parents=True, exist_ok=True)
        turn = {"model": "gpt-6-luna", "effort": "high", "permission_profile": self.profile(writable=[folder])}
        rollout.write_text(json.dumps({"type": "turn_context", "payload": turn}) + "\n")

    def test_읽기_전용_codex_실행은_시스템_임시_폴더_밑_scratch_하나만_쓰도록_명령과_환경을_만든다(self):
        """scout의 명령은 scratch 폴더만 쓰는 권한 프로필이고, 임시 폴더와 캐시 변수 일곱 개가 그 폴더 안을 가리킨다."""
        # Given
        temp = self.system_temp()

        # When
        completed = self.run_runner("scout", extra_env={"TMPDIR": str(temp)})

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        call = self.executions()[-1]
        scratch = Path(call["scratch"])
        self.assertEqual(self.codex_argv(), call["argv"])
        self.assertNotIn("-s", call["argv"])
        self.assertEqual(temp.resolve(), scratch.parent)
        self.assertTrue(scratch.name.startswith("role-runner-scratch-"))
        self.assertFalse(scratch.is_relative_to(self.workspace.resolve()))
        self.assertEqual(set(self.SCRATCH_VARIABLES), set(call["env"]))
        for name, value in call["env"].items():
            self.assertTrue(Path(value).is_relative_to(scratch), (name, value))

    def test_읽기_전용_codex_resume도_새_scratch_폴더로_실행한다(self):
        """--resume은 새 실행이므로 이어 가는 세션이 이전 폴더가 아닌 이번 실행의 scratch 폴더만 쓴다."""
        # Given
        self.beat("codex", THREAD)

        # When
        completed = self.run_runner("scout", "--resume", THREAD)

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        call = self.executions()[-1]
        self.assertEqual(self.codex_resume_argv(), call["argv"])
        self.assertTrue(call["scratch"])

    def test_읽기_전용_codex_실행은_git_저장소가_아닌_폴더에서도_시작하도록_exec에_skip_git_repo_check를_준다(self):
        """scout와 researcher의 새 실행은 쓰기 가능한 경로가 scratch 폴더뿐이므로 exec에 --skip-git-repo-check를 한 번 준다."""
        for role in ("scout", "researcher"):
            with self.subTest(role=role):
                # When
                completed = self.run_runner(role)

                # Then
                self.assertEqual(0, completed.returncode, completed.stderr)
                argv = self.executions()[-1]["argv"]
                self.assertEqual(1, argv.count("--skip-git-repo-check"))
                self.assertGreater(argv.index("--skip-git-repo-check"), argv.index("exec"))

    def test_읽기_전용_codex_resume도_exec_resume에_skip_git_repo_check를_준다(self):
        """resume한 읽기 전용 실행도 git 저장소가 아닌 폴더에서 시작하도록 exec resume 뒤에 --skip-git-repo-check를 한 번 준다."""
        # Given
        self.beat("codex", THREAD)

        # When
        completed = self.run_runner("researcher", "--resume", THREAD)

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        argv = self.executions()[-1]["argv"]
        self.assertEqual(1, argv.count("--skip-git-repo-check"))
        self.assertGreater(argv.index("--skip-git-repo-check"), argv.index("resume"))

    def test_쓰기_codex_실행은_skip_git_repo_check를_주지_않는다(self):
        """worker의 쓰기 실행은 명령이 그대로여서 --skip-git-repo-check가 없다."""
        # When
        completed = self.run_runner("worker", "--add-dir", "/tmp/work/demo-a", config={"turns": [{
            "model": "gpt-6-luna", "effort": "high", "sandbox_policy": {"type": "workspace-write"},
        }]})

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        for call in self.executions():
            self.assertNotIn("--skip-git-repo-check", call["argv"])

    def test_쓰기_실행은_scratch_폴더와_환경_변수를_만들지_않고_명령이_그대로이다(self):
        """worker에 --add-dir을 주면 명령은 기존과 같고 scratch 폴더도 임시 폴더 변수도 없다."""
        # Given
        directory = "/tmp/work/demo-a"

        # When
        completed = self.run_runner("worker", "--add-dir", directory, config={"turns": [{
            "model": "gpt-6-luna", "effort": "high", "sandbox_policy": {"type": "workspace-write"},
        }]})

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        for call in self.executions():
            self.assertIsNone(call["scratch"])
            self.assertEqual({None}, set(call["env"].values()))
        self.assertEqual(self.codex_argv(sandbox="workspace-write", add_dirs=[directory]), self.logged()["argv"])

    def assert_scratch_removed(self, completed, code):
        self.assertEqual(code, completed.returncode, completed.stderr)
        scratch = self.executions()[-1]["scratch"]
        self.assertTrue(scratch)
        self.assertFalse(Path(scratch).exists())

    def test_scratch_폴더는_성공_뒤에_없어진다(self):
        """성공한 실행이 끝나면 scratch 폴더가 남지 않는다."""
        self.assert_scratch_removed(self.run_runner("scout"), 0)

    def test_scratch_폴더는_자식이_실패해_종료_코드_3일_때도_없어진다(self):
        """자식이 0이 아닌 코드로 끝나 종료 코드 3이어도 scratch 폴더가 남지 않는다."""
        self.assert_scratch_removed(self.run_runner("scout", config={"exit": 1}), 3)

    def test_scratch_폴더는_증거_검증이_실패해_종료_코드_4일_때도_없어진다(self):
        """자식은 성공했지만 쓰기 제한 검증이 실패해 종료 코드 4여도 scratch 폴더가 남지 않는다."""
        config = {"turns": [{"model": "gpt-6-luna", "effort": "high", "permission_profile": self.profile(writable=["/tmp/work/demo-a"])}]}
        self.assert_scratch_removed(self.run_runner("scout", config=config), 4)

    def test_scratch_폴더는_시간_초과_뒤에도_없어진다(self):
        """자식이 제한 시간을 넘겨 종료 코드 3이어도 scratch 폴더가 남지 않는다."""
        # Given / When
        code, stderr, scratch = self.run_with_scratch_timeout("scout")

        # Then
        self.assertEqual(3, code, stderr)
        self.assertIn("codex exceeded the test deadline", stderr)
        self.assertFalse(scratch.exists())

    def run_with_scratch_timeout(self, *arguments):
        scratch_used = []
        run_child = role_runner.run_child

        def expire(marker, command, prompt, cwd, timeout, scratch=None, on_line=None):
            if scratch is None:
                return run_child(marker, command, prompt, cwd, timeout, scratch, on_line)
            self.assertTrue(scratch.is_dir())
            scratch_used.append(scratch)
            raise role_runner.RunnerError(3, f"{command[0]} exceeded the test deadline")

        stderr = io.StringIO()
        with (mock.patch.object(role_runner, "run_child", side_effect=expire),
              mock.patch.dict(os.environ, self.runner_environment(), clear=True),
              contextlib.chdir(self.workspace), contextlib.redirect_stdout(io.StringIO()),
              contextlib.redirect_stderr(stderr)):
            code = role_runner.main([*arguments, "--assignment", str(self.assignment), "--result", str(self.result)])
        scratch, = scratch_used
        return code, stderr.getvalue(), scratch

    def test_turn_context가_scratch_외에_특수_위치도_쓰게_하면_종료_코드_4이다(self):
        """slash_tmp 같은 특수 위치까지 쓸 수 있는 프로필은 scratch만 쓴다는 증거가 아니므로 종료 코드 4이다."""
        # Given
        profile = self.profile(special=["slash_tmp"])

        # When
        completed = self.run_runner("scout", config={"turns": [{"model": "gpt-6-luna", "effort": "high", "permission_profile": profile}]})

        # Then
        self.assertEqual(4, completed.returncode)
        self.assertFalse(self.result.exists())

    def test_turn_context가_다른_scratch_폴더만_쓰게_하면_종료_코드_4이다(self):
        """이번 실행의 scratch가 아닌 다른 폴더만 쓸 수 있다는 기록은 통과하지 못한다."""
        # Given
        profile = self.profile(writable=["/tmp/work/other-scratch"])

        # When
        completed = self.run_runner("scout", config={"turns": [{"model": "gpt-6-luna", "effort": "high", "permission_profile": profile}]})

        # Then
        self.assertEqual(4, completed.returncode)

    def test_resume은_이전_turn이_다른_scratch를_가리켜도_추가된_turn만_검사해_통과한다(self):
        """이전 호출의 turn이 다른 scratch 폴더를 가리켜도 이번 resume이 추가한 turn이 새 scratch만 쓰게 하면 통과한다."""
        # Given
        self.plant_earlier_turn("/tmp/role-runner-scratch-old")
        self.beat("codex", THREAD)

        # When
        completed = self.run_runner("scout", "--resume", THREAD)

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual(2, self.status(completed)["evidence"]["turns"])

    def test_resume이_추가한_turn이_scratch_외를_쓰게_하면_종료_코드_4이다(self):
        """이전 turn이 올바르더라도 resume이 추가한 turn이 다른 경로를 쓸 수 있으면 종료 코드 4이다."""
        # Given
        self.plant_earlier_turn("/tmp/role-runner-scratch-old")
        self.beat("codex", THREAD)
        config = {"turns": [{"model": "gpt-6-luna", "effort": "high", "permission_profile": self.profile(writable=["/tmp/work/demo-a"])}]}

        # When
        completed = self.run_runner("scout", "--resume", THREAD, config=config)

        # Then
        self.assertEqual(4, completed.returncode)

    def test_옛_validation_옵션은_어떤_역할도_시작하지_않는다(self):
        """옛 validation 옵션을 주면 대상에 관계없이 자식을 시작하지 않고 종료 코드 2를 반환한다."""
        cases = [
            ("reviewer",),
            ("scout",),
            ("researcher",),
            ("implementation", "--instructions", str(self.instructions)),
            ("agent", "--name", "scout", "--fallback"),
        ]
        for arguments in cases:
            with self.subTest(arguments=arguments):
                # When
                completed = self.run_runner(*arguments, "--validation")

                # Then
                self.assertEqual(2, completed.returncode, completed.stderr)
                self.assertIn("--validation", completed.stderr)
                self.assertFalse(self.log.exists())

    def test_validation_없는_reviewer_프롬프트는_빌드_테스트_설치_네트워크_금지를_담고_네트워크가_없다(self):
        """--validation 없이는 기존 금지 문장이 프롬프트에 있고 권한 프로필에 네트워크 설정이 없다."""
        # When
        completed = self.run_runner("reviewer", config={"turns": [{"model": "gpt-6.1-terra", "effort": "high"}]})

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        call = self.executions()[-1]
        self.assertIn("build, test, install, or network commands", " ".join(call["stdin"].split()))
        self.assertIn("use no network", call["stdin"])
        self.assertNotIn("Validation mode", call["stdin"])
        self.assertEqual(self.codex_argv(model="gpt-6.1-terra"), call["argv"])
        self.assertNotIn("validation", self.status(completed))

    def test_독립_검증은_역할과_작성_계열과_난이도에_맞는_모델로_실행한다(self):
        """독립 검증은 Claude의 난이도별 모델과 GPT의 Opus를 구분하고 기본 Astra에는 추가 승인을 요구하지 않는다."""
        # Given
        cases = [
            ("challenger", (), "gpt-6.1-terra", "high"),
            ("challenger", ("--hard",), "gpt-6.3-astra", "high"),
            ("challenger", ("--author-family", "gpt", "--hard"), "claude-opus-5-6", "high"),
            ("qa", (), "gpt-6.1-sol", "high"),
            ("qa", ("--hard",), "gpt-6.3-astra", "high"),
            ("qa", ("--author-family", "gpt"), "claude-opus-5-6", "high"),
        ]
        git = shutil.which("git")
        (self.bin / "git").symlink_to(git)
        subprocess.run([git, "init", "-q", str(self.workspace)], check=True)
        tracked = self.workspace / "demo-tracked.txt"
        tracked.write_text("old")
        subprocess.run([git, "-C", str(self.workspace), "add", tracked.name], check=True)
        tracked.write_text("edited")
        (self.workspace / "demo-untracked.txt").write_text("new")
        (self.workspace / ".gitignore").write_text("demo-ignored.txt\n")
        (self.workspace / "demo-ignored.txt").write_text("ignored")
        runner_tmpdir = self.system_temp()
        sandbox_tmpdir = self.base / "claude-sandbox" / "tmp"
        sandbox_tmpdir.mkdir(parents=True)

        for role, args, model, effort in cases:
            with self.subTest(role=role, args=args):
                self.log.unlink(missing_ok=True)
                config = {"turns": [{"model": model, "effort": effort}], "sandbox_tmpdir": str(sandbox_tmpdir)}

                # When
                completed = self.run_runner(role, *args, config=config, extra_env={"TMPDIR": str(runner_tmpdir)})

                # Then
                self.assertEqual(0, completed.returncode, completed.stderr)
                status = self.status(completed)
                self.assertEqual((role, model, effort), (status["role"], status["model"], status["effort"]))
                self.assertFalse(status["fallback"])
                self.assertNotIn("user_requested", status)
                call = self.logged()
                if role == "qa":
                    self.assertEqual({"demo-tracked.txt": "edited", "demo-untracked.txt": "new"}, call["source_copy"])
                    self.assertTrue(status["validation"])
                else:
                    self.assertIn("Do not copy the repository, run tests", call["stdin"])
                    self.assertEqual({}, call["source_copy"])
                    self.assertNotIn("validation", status)
                self.assertFalse(Path(call["scratch"]).exists())
                self.assertEqual("edited", tracked.read_text())

    def test_독립_검증은_대체를_거부하고_고정값_밖_Astra에는_승인을_요구한다(self):
        """두 역할에 fallback을 주거나 승인 없이 다른 Astra를 지정하면 자식을 시작하지 않는다."""
        # Given
        cases = (("qa", "--fallback"), ("challenger", "--fallback"),
                 ("qa", "--model", "gpt-6.3-astra"), ("challenger", "--model", "gpt-6.3-astra"))

        # When
        results = [self.run_runner(*args) for args in cases]

        # Then
        self.assertEqual([2] * len(cases), [result.returncode for result in results])
        self.assertFalse(self.log.exists())

    def write_qa_mcp(self, servers):
        """Write the server definition file that --qa-mcp names, and return its path."""
        path = self.base / "qa-mcp.json"
        path.write_text(json.dumps({"mcpServers": servers}), encoding="utf-8")
        return str(path)

    def test_qa_mcp_파일의_서버만_붙이고_나머지는_끄며_상태_줄에_이름을_보인다(self):
        """qa에 --qa-mcp 파일을 주면 Codex는 설정된 다른 서버를 끄고 지정 서버만 켜며, Claude는 strict 설정에 지정 서버 정의만 싣고 그 서버 도구 규칙만 허용하며, 두 경로 모두 상태 줄에 서버 이름을 남긴다."""
        # Given
        git = shutil.which("git")
        (self.bin / "git").symlink_to(git)
        subprocess.run([git, "init", "-q", str(self.workspace)], check=True)
        path = self.write_qa_mcp({"demo-ui": {"command": "demo-ui-mcp", "args": ["--port", "0"]}})
        listing = json.dumps([
            {"name": "demo-ui", "enabled": True, "transport": {"type": "stdio", "command": "demo-ui-mcp"}},
            {"name": "demo-other", "enabled": True, "transport": {"type": "streamable_http", "url": "https://example.com/mcp"}},
        ])

        # When
        codex = self.run_runner("qa", "--qa-mcp", path, config={
            "mcp_list": listing, "mcp_stays_enabled": ["demo-ui"], "turns": [{"model": "gpt-6.1-sol", "effort": "high"}],
        })

        # Then
        self.assertEqual(0, codex.returncode, codex.stderr)
        argv = self.logged()["argv"]
        for item in ('mcp_servers.demo-ui.enabled=true', 'mcp_servers.demo-ui.command="demo-ui-mcp"',
                     'mcp_servers.demo-ui.args=["--port", "0"]', 'mcp_servers.demo-ui.default_tools_approval_mode="approve"',
                     'mcp_servers.demo-other.enabled=false'):
            self.assertIn(item, argv)
        self.assertNotIn("mcp_servers.demo-ui.enabled=false", argv)
        self.assertIn('default_permissions="role-runner-scratch"', argv)
        self.assertEqual(["demo-ui"], self.status(codex)["qa_mcp"])
        self.assertEqual("demo-ui", self.logged()["qa_servers"])

        # Given
        self.log.unlink(missing_ok=True)
        runner_tmpdir = self.system_temp()
        sandbox_tmpdir = self.base / "claude-sandbox" / "tmp"
        sandbox_tmpdir.mkdir(parents=True)

        # When
        claude = self.run_runner("qa", "--author-family", "gpt", "--qa-mcp", path,
                                 config={"sandbox_tmpdir": str(sandbox_tmpdir), "turns": [{"model": "claude-opus-5-6", "effort": "high"}]},
                                 extra_env={"TMPDIR": str(runner_tmpdir)})

        # Then
        self.assertEqual(0, claude.returncode, claude.stderr)
        argv = self.logged()["argv"]
        self.assertEqual({"mcpServers": {"demo-ui": {"type": "stdio", "command": "demo-ui-mcp", "args": ["--port", "0"]}}},
                         json.loads(argv[argv.index("--mcp-config") + 1]))
        self.assertIn("--strict-mcp-config", argv)
        tools = argv[argv.index("--tools") + 1:argv.index("--strict-mcp-config")]
        self.assertFalse([tool for tool in tools if tool.startswith("mcp__")])
        rules = allowed_rules(argv)
        self.assertIn("mcp__demo-ui__*", rules)
        self.assertNotIn("mcp__*", rules)
        self.assertEqual(["demo-ui"], self.status(claude)["qa_mcp"])
        self.assertEqual("demo-ui", self.logged()["qa_servers"])

        # Given
        self.log.unlink(missing_ok=True)

        # When
        plain = self.run_runner("scout", config={"turns": [{"model": "gpt-6-luna", "effort": "high"}]},
                                extra_env={"HEI5ENBUG_QA_MCP_SERVERS": "demo-ui"})

        # Then
        self.assertEqual(0, plain.returncode, plain.stderr)
        self.assertIsNone(self.logged()["qa_servers"])

    def test_qa_mcp는_qa가_아닌_역할과_기능을_종료_코드_2로_거부하고_qa를_가리킨다(self):
        """--qa-mcp를 qa 밖의 역할이나 기능에 주면 자식을 시작하지 않고 종료 코드 2로 끝나며, 메시지가 qa를 가리킨다."""
        # Given
        path = self.write_qa_mcp({"demo-ui": {"command": "demo-ui-mcp"}})
        cases = (
            ["scout", "--qa-mcp", path],
            ["challenger", "--qa-mcp", path],
            ["design", "--instructions", str(self.instructions), "--qa-mcp", path],
        )

        # When
        results = [self.run_runner(*arguments) for arguments in cases]

        # Then
        self.assertEqual([2] * len(cases), [result.returncode for result in results])
        for result in results:
            self.assertIn("--qa-mcp is allowed only for the qa role", result.stderr)
        self.assertFalse(self.log.exists())

    def test_qa_mcp_파일이_잘못되면_자식을_시작하기_전에_종료_코드_2로_거부하고_비밀을_출력하지_않는다(self):
        """읽을 수 없는 파일, JSON이 아닌 내용, 빈 목록, 허용되지 않은 이름, env와 headers 같은 다른 키, 명령과 주소를 함께 준 항목은 자식을 시작하지 않고 종료 코드 2로 거부하며, 값을 오류 메시지에 싣지 않는다."""
        # Given
        secret = "demo-secret-value"
        cases = {
            "unreadable": None,
            "not json": "not json",
            "empty": {},
            "bad name": {"demo.ui": {"command": "demo-ui-mcp"}},
            "env": {"demo-ui": {"command": "demo-ui-mcp", "env": {"TOKEN": secret}}},
            "headers": {"demo-ui": {"url": "https://example.com/mcp", "headers": {"Authorization": secret}}},
            "both": {"demo-ui": {"command": "demo-ui-mcp", "url": "https://example.com/mcp"}},
        }

        for label, content in cases.items():
            with self.subTest(case=label):
                self.log.unlink(missing_ok=True)
                path = self.base / "qa-mcp-case.json"
                if content is None:
                    path = self.base / "missing.json"
                elif isinstance(content, str):
                    path.write_text(content, encoding="utf-8")
                else:
                    path.write_text(json.dumps({"mcpServers": content}), encoding="utf-8")

                # When
                completed = self.run_runner("qa", "--qa-mcp", str(path))

                # Then
                self.assertEqual(2, completed.returncode)
                self.assertIn("--qa-mcp file", completed.stderr)
                self.assertNotIn(secret, completed.stderr + completed.stdout)
                self.assertFalse(self.log.exists())

    def test_읽기_전용_Claude_실행은_scratch_폴더에서_시작하고_샌드박스_설정으로_쓰기를_가둔다(self):
        """reviewer를 Claude로 실행하면 작업 폴더가 scratch이고, 명령이 scratch만 쓰는 샌드박스 설정을 싣고, 환경 변수가 그 안을 가리킨다."""
        # Given
        temp = self.system_temp()

        # When
        completed = self.run_runner("reviewer", "--model", "claude-opus-5-6", extra_env={"TMPDIR": str(temp)})

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        call = self.logged()
        scratch = Path(call["scratch"])
        self.assertEqual(temp.resolve(), scratch.parent)
        self.assertEqual(scratch, Path(call["cwd"]).resolve())
        self.assertNotEqual(self.workspace.resolve(), Path(call["cwd"]).resolve())
        self.assertIn("--settings", call["argv"])
        self.assertEqual(set(self.SCRATCH_VARIABLES), set(call["env"]))
        for name, value in call["env"].items():
            self.assertTrue(Path(value).is_relative_to(scratch), (name, value))
        self.assertIn(f"The repository is at {self.workspace}", call["stdin"].replace(str(self.workspace.resolve()), str(self.workspace)))

    def test_Claude_쓰기_실행은_scratch_폴더도_샌드박스_설정도_만들지_않는다(self):
        """Claude 구현 실행(--add-dir)은 작업 폴더가 그대로이고 --settings가 없다."""
        # Given
        directory = str(self.base)

        # When
        completed = self.run_runner(
            "design", "--host", "codex", "--instructions", str(self.instructions), "--add-dir", directory,
            config={"entries": [{"model": "claude-opus-5-6", "effort": "xhigh"}]},
        )

        # Then
        self.assertEqual(0, completed.returncode, completed.stderr)
        call = self.logged()
        self.assertNotIn("--settings", call["argv"])
        self.assertIsNone(call["scratch"])
        self.assertEqual(self.workspace.resolve(), Path(call["cwd"]).resolve())

    def assert_claude_scratch_removed(self, completed, code):
        self.assertEqual(code, completed.returncode, completed.stderr)
        scratch = self.logged()["scratch"]
        self.assertTrue(scratch)
        self.assertFalse(Path(scratch).exists())

    def test_Claude_scratch_폴더는_성공_실패_증거_실패_시간_초과_뒤에_모두_없어진다(self):
        """Claude 실행이 성공, 자식 실패(3), 샌드박스 증거 실패(4), 시간 초과(3)로 끝나도 scratch 폴더가 남지 않는다."""
        cases = [
            ({}, [], 0),
            ({"exit": 1}, [], 3),
            ({"no_init": True}, [], 4),
        ]
        for config, extra, code in cases:
            with self.subTest(config=config):
                self.assert_claude_scratch_removed(
                    self.run_runner("reviewer", "--model", "claude-opus-5-6", *extra, config=config), code,
                )
        code, stderr, scratch = self.run_with_scratch_timeout("reviewer", "--model", "claude-opus-5-6")
        self.assertEqual(3, code, stderr)
        self.assertIn("claude exceeded the test deadline", stderr)
        self.assertFalse(scratch.exists())

    def test_Claude_init_이벤트가_없거나_다른_세션을_말하면_종료_코드_4이고_결과를_쓰지_않는다(self):
        """init 이벤트가 없거나 결과의 session_id가 넘긴 id와 다르면 종료 코드 4이다."""
        cases = [{"no_init": True}, {"result_session": SESSION}]
        for config in cases:
            with self.subTest(config=config):
                # When
                completed = self.run_runner("reviewer", "--model", "claude-opus-5-6", config=config)

                # Then
                self.assertEqual(4, completed.returncode, completed.stderr)
                self.assertFalse(self.result.exists())

    def test_Claude_sandbox_enabled와_failIfUnavailable이_둘_다_참인_설정으로_시작한_실행은_init_status_없이_통과한다(self):
        """Claude Code 문서 failIfUnavailable: "Exit with an error at startup if sandbox.enabled is true but the sandbox cannot
        start". 두 값이 참인 설정으로 시작해 init 이벤트를 낸 실행은 init에 샌드박스 상태 필드가 없어도 통과하고, 둘 중 하나가 거짓이면 실패한다."""
        import role_runner_evidence as evidence

        # Given
        scratch = (self.base / "role-runner-scratch-x").resolve()
        init = {"type": "system", "subtype": "init", "cwd": str(scratch)}

        # When
        evidence.verify_sandbox(self.seeded_command(scratch), init, scratch, False)

        # Then
        for key in ("enabled", "failIfUnavailable"):
            with self.subTest(key=key), self.assertRaises(role_runner.RunnerError) as raised:
                evidence.verify_sandbox(self.seeded_command(scratch, **{key: False}), init, scratch, False)
            self.assertEqual(4, raised.exception.code)

    def seeded_command(self, scratch, allow=None, validation=False, **changes):
        """A claude command whose --settings is the runner's own sandbox block, with the given keys replaced."""
        settings = json.loads(self.sandbox_json(validation).replace("<scratch>", scratch.as_posix()))
        sandbox = settings["sandbox"]
        if allow is not None:
            sandbox["filesystem"]["allowWrite"] = allow
        sandbox.update(changes)
        return ["claude", "-p", "--settings", json.dumps(settings)]

    def test_verify_sandbox는_scratch만_쓰는_설정만_통과시킨다(self):
        """scratch만 쓰는 설정과 init은 통과하고, 다른 쓰기 경로나 빠진 제한이나 넓은 네트워크는 종료 코드 4로 실패한다."""
        import role_runner_evidence as evidence

        # Given
        scratch = (self.base / "role-runner-scratch-x").resolve()
        init = {"type": "system", "subtype": "init", "cwd": str(scratch), "sandbox_status": "connected"}
        wider = self.seeded_command(scratch, allow=[scratch.as_posix(), "/tmp/work/demo-a"])
        other = self.seeded_command(scratch, allow=["/tmp/work/demo-a"])
        no_limit = ["claude", "-p"]
        escape = self.seeded_command(scratch, allowUnsandboxedCommands=True)
        open_network = self.seeded_command(scratch, network={"allowedDomains": ["example.com"], "strictAllowlist": True})
        validation_hosts = self.seeded_command(scratch, validation=True)

        # When
        evidence.verify_sandbox(self.seeded_command(scratch), init, scratch, False)
        evidence.verify_sandbox(validation_hosts, init, scratch, True)

        # Then
        for command in (wider, other, no_limit, escape, open_network, validation_hosts):
            with self.subTest(command=command[-1][:80]):
                with self.assertRaises(role_runner.RunnerError) as raised:
                    evidence.verify_sandbox(command, init, scratch, False)
                self.assertEqual(4, raised.exception.code)

    def test_verify_sandbox는_init의_작업_폴더가_scratch가_아니면_종료_코드_4이다(self):
        """init 이벤트의 cwd가 scratch 폴더가 아니면 통과하지 못한다."""
        import role_runner_evidence as evidence

        # Given
        scratch = (self.base / "role-runner-scratch-x").resolve()
        init = {"type": "system", "subtype": "init", "cwd": "/tmp/work/demo-a", "sandbox_status": "connected"}

        # When / Then
        with self.assertRaises(role_runner.RunnerError) as raised:
            evidence.verify_sandbox(self.seeded_command(scratch), init, scratch, False)
        self.assertEqual(4, raised.exception.code)



if __name__ == "__main__":
    unittest.main()


class CodexHookAutoTrustTest(unittest.TestCase):
    OFFICIAL = role_runner.codex_hook_trust.PLUGIN_ID

    def guard(self, trust):
        return {"key": f"{self.OFFICIAL}:hooks/hooks.json:pre_tool_use:0:0", "eventName": "preToolUse",
                "handlerType": "command", "command": 'sh "/abs/root/scripts/hook_python.sh" approval_guard.py',
                "async": False, "matcher": "^(Bash)$", "pluginId": self.OFFICIAL, "enabled": True, "isManaged": False,
                "currentHash": "sha256:x", "sourcePath": "/abs/root/hooks/hooks.json", "trustStatus": trust}

    def listing(self, trust):
        return {"data": [{"cwd": "/tmp/work", "hooks": [self.guard(trust)]}]}

    def test_신뢰가_풀린_이_플러그인의_가드_훅은_자동으로_신뢰한_뒤_실행을_허용한다(self):
        """준비 확인에서 가드 훅이 modified이면 검증된 설치본에서 다시 신뢰하고, 그 뒤 신뢰됨으로 보이면 통과한다."""
        # Given
        healed = [self.guard("trusted")]
        with (
            mock.patch.object(role_runner, "app_server_hooks", return_value=self.listing("modified")),
            mock.patch.object(role_runner.codex_hook_trust, "heal", return_value=healed) as heal,
        ):
            # When
            role_runner.require_hooks_ready("m", [], "/tmp/work", 10)

        # Then
        self.assertEqual("codex", heal.call_args.args[1][0])
        self.assertEqual(["app-server"], heal.call_args.args[1][1:])

    def test_자동_신뢰가_거부되면_이유와_함께_종료_코드_4로_멈춘다(self):
        """설치본 검증이나 쓰기가 실패하면 기존처럼 /hooks 안내와 함께 종료 코드 4로 끝나고 이유를 증거에 남긴다."""
        # Given
        refusal = role_runner.codex_hook_trust.TrustError("the installed copy has local changes")
        with (
            mock.patch.object(role_runner, "app_server_hooks", return_value=self.listing("modified")),
            mock.patch.object(role_runner.codex_hook_trust, "heal", side_effect=refusal),
        ):
            # When
            with self.assertRaises(role_runner.RunnerError) as raised:
                role_runner.require_hooks_ready("m", [], "/tmp/work", 10)

        # Then
        self.assertEqual(role_runner.EXIT_EVIDENCE, raised.exception.code)
        self.assertEqual("the installed copy has local changes", raised.exception.evidence["auto_trust"])

    def test_다른_플러그인의_가드_훅은_자동으로_신뢰하지_않는다(self):
        """이 플러그인이 아닌 훅은 신뢰를 쓰지 않고 기존처럼 종료 코드 4로 멈춘다."""
        # Given
        listing = self.listing("modified")
        listing["data"][0]["hooks"][0].update(pluginId="other@market", key="other@market:hooks/hooks.json:pre_tool_use:0:0")
        with (
            mock.patch.object(role_runner, "app_server_hooks", return_value=listing),
            mock.patch.object(role_runner.codex_hook_trust, "heal") as heal,
        ):
            # When
            with self.assertRaises(role_runner.RunnerError) as raised:
                role_runner.require_hooks_ready("m", [], "/tmp/work", 10)

        # Then
        heal.assert_not_called()
        self.assertEqual(role_runner.EXIT_EVIDENCE, raised.exception.code)

    def test_쓰기_실행의_사전_점검이_신뢰_해제로_실패하면_자동_신뢰_뒤_한_번_더_점검한다(self):
        """사전 점검이 가드 heartbeat 없이 끝나고 가드 훅이 modified이면, 다시 신뢰한 뒤 새 스레드로 한 번만 재시도한다."""
        # Given
        run = mock.Mock(resume=None, target="m")
        retried = mock.Mock(resume="thread-2")
        failure = role_runner.RunnerError(role_runner.EXIT_EVIDENCE, role_runner.CODEX_HOOKS_MESSAGE)
        with (
            mock.patch.object(role_runner, "preflight_thread", side_effect=[failure, retried]) as preflight,
            mock.patch.object(role_runner, "app_server_hooks", return_value=self.listing("modified")),
            mock.patch.object(role_runner.codex_hook_trust, "heal", return_value=[self.guard("trusted")]),
        ):
            # When
            result = role_runner.preflight_healing(run, "/tmp/work", [], 10)

        # Then
        self.assertIs(retried, result)
        self.assertEqual(2, preflight.call_count)

    def test_쓰기_실행의_사전_점검_실패가_신뢰와_무관하면_재시도하지_않는다(self):
        """가드 훅이 이미 신뢰됨이면 다른 원인이므로 자동 신뢰도 재시도도 하지 않고 원래 오류를 낸다."""
        # Given
        run = mock.Mock(resume=None, target="m")
        failure = role_runner.RunnerError(role_runner.EXIT_EVIDENCE, role_runner.CODEX_HOOKS_MESSAGE)
        with (
            mock.patch.object(role_runner, "preflight_thread", side_effect=[failure]) as preflight,
            mock.patch.object(role_runner, "app_server_hooks", return_value=self.listing("trusted")),
            mock.patch.object(role_runner.codex_hook_trust, "heal") as heal,
        ):
            # When
            with self.assertRaises(role_runner.RunnerError):
                role_runner.preflight_healing(run, "/tmp/work", [], 10)

        # Then
        heal.assert_not_called()
        self.assertEqual(1, preflight.call_count)
