import json
import os
import re
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
LAUNCHER = REPO_ROOT / "scripts" / "hook_python.sh"
LAUNCHER_COMMAND = re.compile(r'sh "\$\{CLAUDE_PLUGIN_ROOT\}/scripts/hook_python\.sh" ([a-z_]+\.py)')
SYSTEM_PATH = "/usr/bin:/bin"
CODEX_ONLY_HOOKS = [
    ("PreToolUse", "Agent|Task", "agent_guard.py", 5, False),
    ("PostToolUse", None, "language_guard.py", 5, True),
    ("PermissionRequest", "^mcp__datagrip__execute_sql_query$", "datagrip_guard.py", 10, False),
]
CLAUDE_ONLY_HOOKS = [
    ("SessionStart", None, "orca_mail_events.py", 5, False),
    ("SessionStart", None, "orca_mail_wake.py", 300, False),
    ("FileChanged", None, "orca_mail_wake.py", 300, False),
    ("PreToolUse", "^(Agent|Task)$", "agent_guard.py", 5, False),
    ("PostToolUse", None, "language_guard.py", 5, False),
    ("UserPromptSubmit", None, "session_context.py", 5, False),
    ("Stop", None, "final_report_hook.py", 5, False),
    ("Stop", None, "orca_mail_events.py", 5, False),
    ("Stop", None, "orca_mail_wake.py", 300, False),
]
EXPECTED_HOOKS = [
    ("SessionStart", None, "session_context.py", 10, False),
    ("SubagentStart", None, "session_context.py", 10, False),
    ("PreToolUse", "^(Bash|Read|Edit|Write|MultiEdit|NotebookEdit|apply_patch|mcp__.*)$", "approval_guard.py", 10, False),
    ("PreToolUse", "^mcp__datagrip__execute_sql_query$", "datagrip_guard.py", 10, False),
    ("PreToolUse", "^(AskUserQuestion|request_user_input)$|^request_user_input_async$", "question_guard.py", 5, False),
    ("PreToolUse", "^Bash$", "bash_pretool_checks.py", 40, False),
    ("PreToolUse", "^EnterWorktree$", "orca_placement_hook.py", 5, False),
    ("PreToolUse", "Agent|Task", "request_budget_hook.py", 10, False),
    ("PermissionRequest", "^(Bash|Read|Edit|Write|MultiEdit|NotebookEdit|apply_patch|mcp__.*)$", "approval_guard.py", 10, False),
    ("PostToolUse", "^(Bash|Edit|Write|MultiEdit|NotebookEdit|apply_patch)$", "orca_status_hook.py", 10, False),
    ("PostToolUse", "^(Bash|Read|Edit|Write|MultiEdit|NotebookEdit|apply_patch|mcp__.*)$", "approval_guard.py", 10, False),
    ("PostToolUse", "Agent|Task", "request_budget_hook.py", 5, False),
    ("PostToolUseFailure", "^(Bash|Read|Edit|Write|MultiEdit|NotebookEdit|apply_patch|mcp__.*)$", "approval_guard.py", 10, False),
    ("PostToolUseFailure", "Agent|Task", "request_budget_hook.py", 5, False),
    ("UserPromptSubmit", None, "approval_guard.py", 5, False),
    ("UserPromptSubmit", None, "orca_status_hook.py", 10, False),
    ("UserPromptSubmit", None, "request_budget_hook.py", 5, False),
    ("UserPromptSubmit", None, "code_comment_hook.py", 5, False),
    ("Stop", None, "request_budget_hook.py", 5, False),
    ("Stop", None, "language_guard.py", 5, False),
    ("Stop", None, "orca_status_hook.py", 10, False),
    ("Stop", None, "question_guard.py", 5, False),
    ("Stop", None, "code_comment_hook.py", 5, False),
    ("SubagentStop", None, "request_budget_hook.py", 5, False),
]


def fake_interpreter(path, label, exit_code=0):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f'#!/bin/sh\necho "{label} $*"\ncat\nexit {exit_code}\n', encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


@pytest.fixture
def plugin(tmp_path):
    scripts = tmp_path / "plugin" / "scripts"
    scripts.mkdir(parents=True)
    shutil.copy(LAUNCHER, scripts / "hook_python.sh")
    shutil.copy(LAUNCHER.with_name("hook_interpreter.sh"), scripts / "hook_interpreter.sh")
    (scripts / "sample.py").write_text("", encoding="utf-8")
    (scripts / "notes.txt").write_text("", encoding="utf-8")
    fake_interpreter(tmp_path / "bin" / "python3", "path-python3")
    return scripts


def launch(plugin, *args, stdin="", **env):
    environment = {"PATH": f"{plugin.parents[1] / 'bin'}:{SYSTEM_PATH}", **env}
    return subprocess.run(
        ["/bin/sh", str(plugin / "hook_python.sh"), *args], input=stdin, text=True, capture_output=True,
        env=environment, timeout=30, cwd=plugin.parents[1],
    )


def test_Claude_옵션의_인터프리터가_실행_가능하면_그_인터프리터로_스크립트를_실행한다(plugin, tmp_path):
    # given
    interpreter = fake_interpreter(tmp_path / "custom" / "python", "option")
    # when
    result = launch(plugin, "sample.py", "one", CLAUDE_PLUGIN_OPTION_PYTHON=str(interpreter))
    # then
    assert result.returncode == 0
    assert result.stdout.splitlines()[0] == f"option {plugin / 'sample.py'} one"


def test_Claude_옵션이_비어_있으면_HEI5ENBUG_PYTHON의_인터프리터를_쓴다(plugin, tmp_path):
    # given
    interpreter = fake_interpreter(tmp_path / "codex" / "python", "codex")
    # when
    result = launch(plugin, "sample.py", CLAUDE_PLUGIN_OPTION_PYTHON="", HEI5ENBUG_PYTHON=str(interpreter))
    # then
    assert result.stdout.splitlines()[0] == f"codex {plugin / 'sample.py'}"


def test_두_값이_모두_있으면_Claude_옵션이_HEI5ENBUG_PYTHON보다_먼저다(plugin, tmp_path):
    # given
    option = fake_interpreter(tmp_path / "a" / "python", "option")
    codex = fake_interpreter(tmp_path / "b" / "python", "codex")
    # when
    result = launch(plugin, "sample.py", CLAUDE_PLUGIN_OPTION_PYTHON=str(option), HEI5ENBUG_PYTHON=str(codex))
    # then
    assert result.stdout.startswith("option ")


@pytest.mark.parametrize("kind", ["missing", "directory", "not_executable"])
def test_존재하지_않거나_실행할_수_없는_경로는_조용히_python3으로_대체한다(plugin, tmp_path, kind):
    # given
    invalid = tmp_path / "invalid"
    if kind == "directory":
        invalid.mkdir()
    elif kind == "not_executable":
        invalid.write_text("#!/bin/sh\necho invalid\n", encoding="utf-8")
        invalid.chmod(0o644)
    # when
    result = launch(plugin, "sample.py", CLAUDE_PLUGIN_OPTION_PYTHON=str(invalid))
    # then
    assert result.returncode == 0
    assert result.stdout.splitlines()[0] == f"path-python3 {plugin / 'sample.py'}"
    assert result.stderr == ""


def test_Claude_옵션이_유효하지_않아도_유효한_HEI5ENBUG_PYTHON이_있으면_그것을_쓴다(plugin, tmp_path):
    # given
    codex = fake_interpreter(tmp_path / "codex" / "python", "codex")
    # when
    result = launch(plugin, "sample.py", CLAUDE_PLUGIN_OPTION_PYTHON="/nonexistent/python", HEI5ENBUG_PYTHON=str(codex))
    # then
    assert result.stdout.startswith("codex ")


def test_값이_없으면_PATH의_python3으로_실행한다(plugin):
    # given
    arguments = ("sample.py", "x y")
    # when
    result = launch(plugin, *arguments)
    # then
    assert result.stdout.splitlines()[0] == f"path-python3 {plugin / 'sample.py'} x y"


@pytest.mark.parametrize("script", [
    "", "../sample.py", "sub/sample.py", "/abs/sample.py", "-c", "-sample.py", ".hidden.py", "notes.txt", "missing.py",
    "sample.py.bak", "sample", "bad name.py", "$(id).py",
])
def test_같은_폴더의_py_파일이_아닌_첫_인자는_종료_코드_1로_거부하고_아무것도_실행하지_않는다(plugin, tmp_path, script):
    # given
    marker = tmp_path / "ran"
    fake_interpreter(tmp_path / "custom" / "python", "option")
    (tmp_path / "custom" / "python").write_text(f'#!/bin/sh\ntouch "{marker}"\n', encoding="utf-8")
    # when
    result = launch(plugin, script, CLAUDE_PLUGIN_OPTION_PYTHON=str(tmp_path / "custom" / "python"))
    # then
    assert result.returncode == 1
    assert result.stdout == ""
    assert "hook_python.sh" in result.stderr
    assert not marker.exists()


def test_인자가_없으면_종료_코드_1로_거부한다(plugin):
    # given
    arguments = ()
    # when
    result = launch(plugin, *arguments)
    # then
    assert result.returncode == 1
    assert result.stdout == ""


def test_표준_입력과_종료_코드를_그대로_전달한다(plugin, tmp_path):
    # given
    interpreter = fake_interpreter(tmp_path / "custom" / "python", "option", exit_code=7)
    payload = json.dumps({"hook_event_name": "PreToolUse"})
    # when
    result = launch(plugin, "sample.py", stdin=payload, CLAUDE_PLUGIN_OPTION_PYTHON=str(interpreter))
    # then
    assert result.returncode == 7
    assert result.stdout.splitlines()[1] == payload


def test_종료_코드_2도_바꾸지_않고_전달한다(plugin, tmp_path):
    # given
    interpreter = fake_interpreter(tmp_path / "custom" / "python", "option", exit_code=2)
    # when
    result = launch(plugin, "sample.py", CLAUDE_PLUGIN_OPTION_PYTHON=str(interpreter))
    # then
    assert result.returncode == 2


def test_실제_훅_스크립트를_옵션_인터프리터와_존재하지_않는_경로_모두에서_성공적으로_실행한다(tmp_path):
    # given
    event = json.dumps({"hook_event_name": "Stop", "session_id": "s", "last_assistant_message": "done"})
    isolated = {"HOME": str(tmp_path / "home"), "XDG_STATE_HOME": str(tmp_path / "state"), "PATH": os.environ["PATH"]}
    command = ["sh", str(LAUNCHER), "language_guard.py"]
    # when
    with_option = subprocess.run(command, input=event, text=True, capture_output=True, timeout=60,
                                 env={**isolated, "CLAUDE_PLUGIN_OPTION_PYTHON": shutil.which("python3")})
    with_invalid = subprocess.run(command, input=event, text=True, capture_output=True, timeout=60,
                                  env={**isolated, "CLAUDE_PLUGIN_OPTION_PYTHON": "/nonexistent/python"})
    # then
    assert with_option.returncode == 0, with_option.stderr
    assert with_invalid.returncode == 0, with_invalid.stderr
    assert with_option.stdout == with_invalid.stdout


def test_hooks_json의_모든_명령이_런처_형식이고_이벤트_matcher_timeout_async가_그대로다():
    # given
    hooks = json.loads((REPO_ROOT / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"]
    # when
    entries = [
        (event, group.get("matcher"), LAUNCHER_COMMAND.fullmatch(handler["command"]), handler["timeout"],
         handler.get("async", False))
        for event, groups in hooks.items() for group in groups for handler in group["hooks"]
    ]
    # then
    assert all(entry[2] is not None for entry in entries)
    assert [(e, m, s[1], t, a) for e, m, s, t, a in entries] == EXPECTED_HOOKS
    assert all((REPO_ROOT / "scripts" / script).is_file() for _, _, script, _, _ in EXPECTED_HOOKS)


def _launcher_entries(name):
    hooks = json.loads((REPO_ROOT / "hooks" / name).read_text(encoding="utf-8"))["hooks"]
    return [
        (event, group.get("matcher"), LAUNCHER_COMMAND.fullmatch(handler["command"]), handler["timeout"],
         handler.get("async", False))
        for event, groups in hooks.items() for group in groups for handler in group["hooks"]
    ]


@pytest.mark.parametrize(
    ("name", "expected"),
    [("codex-hooks.json", CODEX_ONLY_HOOKS), ("claude-hooks.json", CLAUDE_ONLY_HOOKS)],
)
def test_호스트_전용_훅_파일은_그_호스트에서만_동작하는_등록만_담는다(name, expected):
    # given
    entries = _launcher_entries(name)
    # when
    simplified = [(e, m, s[1], t, a) for e, m, s, t, a in entries if s is not None]
    # then
    assert len(simplified) == len(entries)
    assert simplified == expected
    assert all((REPO_ROOT / "scripts" / script).is_file() for _, _, script, _, _ in expected)


def test_훅_등록은_세_파일_중_정확히_한_곳에만_있다():
    # given
    entries = [entry for name in ("hooks.json", "codex-hooks.json", "claude-hooks.json") for entry in _launcher_entries(name)]
    # when
    keys = [(e, m, s[1], t, a) for e, m, s, t, a in entries]
    # then
    assert len(keys) == len(set(keys))
    assert sorted(keys, key=str) == sorted([*EXPECTED_HOOKS, *CODEX_ONLY_HOOKS, *CLAUDE_ONLY_HOOKS], key=str)


def test_매니페스트는_호스트별_훅_파일을_나열하고_다른_호스트_파일은_싣지_않는다():
    # given
    codex = json.loads((REPO_ROOT / ".codex-plugin" / "plugin.json").read_text(encoding="utf-8"))
    claude = json.loads((REPO_ROOT / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
    # when
    codex_listed, claude_listed = codex["hooks"], claude["hooks"]
    # then
    assert codex_listed == ["./hooks/hooks.json", "./hooks/codex-hooks.json"]
    assert claude_listed == ["./config/claude-mod.json", "./hooks/claude-hooks.json"]
    assert all((REPO_ROOT / path).is_file() for path in [*codex_listed, *claude_listed])
    assert "claude-hooks.json" not in json.dumps(codex_listed)
    assert "codex-hooks.json" not in json.dumps(claude_listed)
    assert "./hooks/hooks.json" not in claude_listed


def test_hooks_json은_python3을_직접_부르는_명령을_더_이상_담지_않는다():
    # given
    text = (REPO_ROOT / "hooks" / "hooks.json").read_text(encoding="utf-8")
    # when
    direct = re.findall(r'"command":\s*"python3', text)
    # then
    assert direct == []


def test_런처는_실행_권한이_있는_POSIX_sh_스크립트다():
    # given
    mode = LAUNCHER.stat().st_mode
    # when
    first_line = LAUNCHER.read_text(encoding="utf-8").splitlines()[0]
    syntax = subprocess.run(["sh", "-n", str(LAUNCHER)], capture_output=True, text=True, timeout=30)
    # then
    assert mode & stat.S_IXUSR
    assert first_line == "#!/bin/sh"
    assert syntax.returncode == 0, syntax.stderr


def test_플러그인_매니페스트는_python_옵션을_빈_문자열_기본값의_문자열로_선언한다():
    # given
    manifest = json.loads((REPO_ROOT / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
    # when
    option = manifest["userConfig"]["python"]
    # then
    assert option["type"] == "string"
    assert option["default"] == ""
    assert "options" not in option
    assert option["title"] and option["description"]


@pytest.mark.parametrize("value", ["py312", "./custom/python", "custom/python"])
def test_슬래시로_시작하지_않는_상대_값은_현재_폴더에_실행_파일이_있어도_python3으로_대체한다(plugin, tmp_path, value):
    # given
    fake_interpreter(tmp_path / "py312", "relative")
    fake_interpreter(tmp_path / "custom" / "python", "relative")
    # when
    option = launch(plugin, "sample.py", CLAUDE_PLUGIN_OPTION_PYTHON=value)
    codex = launch(plugin, "sample.py", HEI5ENBUG_PYTHON=value)
    # then
    assert option.returncode == 0 and codex.returncode == 0
    assert option.stdout.splitlines()[0] == f"path-python3 {plugin / 'sample.py'}"
    assert codex.stdout.splitlines()[0] == f"path-python3 {plugin / 'sample.py'}"


def test_Claude_옵션이_상대_값이어도_유효한_절대_경로의_HEI5ENBUG_PYTHON이_있으면_그것을_쓴다(plugin, tmp_path):
    # given
    fake_interpreter(tmp_path / "py312", "relative")
    codex = fake_interpreter(tmp_path / "codex" / "python", "codex")
    # when
    result = launch(plugin, "sample.py", CLAUDE_PLUGIN_OPTION_PYTHON="py312", HEI5ENBUG_PYTHON=str(codex))
    # then
    assert result.stdout.startswith("codex ")


def arguments_interpreter(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('#!/bin/sh\nfor argument in "$@"; do echo "$argument"; done\necho END\ncat\nexit 3\n', encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def launch_arguments(plugin, tmp_path, *args, stdin="", **env):
    interpreter = arguments_interpreter(tmp_path / "args" / "python")
    result = launch(plugin, "sample.py", *args, stdin=stdin, CLAUDE_PLUGIN_OPTION_PYTHON=str(interpreter), **env)
    head, _, tail = result.stdout.partition("END\n")
    return result, head.splitlines(), tail


def test_절대_경로의_XDG_STATE_HOME이_있으면_상태_폴더의_pycache를_접두로_하여_모듈로_실행한다(plugin, tmp_path):
    # given
    state = tmp_path / "state"
    payload = json.dumps({"hook_event_name": "Stop"})
    # when
    result, arguments, passed = launch_arguments(plugin, tmp_path, "one", "x y", stdin=payload, XDG_STATE_HOME=str(state))
    # then
    assert arguments[:3] == ["-X", f"pycache_prefix={state}/hei5enbug-agent-setup/pycache", "-c"]
    assert "runpy.run_module" in "\n".join(arguments[3:-4])
    assert arguments[-4:] == [str(plugin), "sample.py", "one", "x y"]
    assert passed == payload
    assert result.returncode == 3


def test_XDG_STATE_HOME이_없고_HOME만_있으면_HOME의_local_state를_쓴다(plugin, tmp_path):
    # given
    home = tmp_path / "home"
    # when
    _, arguments, _ = launch_arguments(plugin, tmp_path, HOME=str(home))
    # then
    assert arguments[:2] == ["-X", f"pycache_prefix={home}/.local/state/hei5enbug-agent-setup/pycache"]


def test_상대_경로의_XDG_STATE_HOME과_HOME이_없으면_캐시_없이_기존_형식으로_실행한다(plugin, tmp_path):
    # given
    environment = {"XDG_STATE_HOME": "relative/state"}
    # when
    result, arguments, _ = launch_arguments(plugin, tmp_path, "one", **environment)
    # then
    assert arguments == [str(plugin / "sample.py"), "one"]
    assert result.returncode == 3


def test_상대_경로의_XDG_STATE_HOME이_있으면_HOME이_있어도_캐시_없이_실행한다(plugin, tmp_path):
    # given
    environment = {"XDG_STATE_HOME": "relative/state", "HOME": str(tmp_path / "home")}
    # when
    _, arguments, _ = launch_arguments(plugin, tmp_path, **environment)
    # then
    assert arguments == [str(plugin / "sample.py")]


def test_모듈로_실행해도_스크립트는_main_이름과_자신의_경로와_인자를_본다(plugin, tmp_path):
    # given
    (plugin / "where.py").write_text(
        "import sys\nprint(__name__, __file__, sys.argv[0], sys.argv[1:], sys.path[0])\n", encoding="utf-8")
    environment = {"XDG_STATE_HOME": str(tmp_path / "state"), "CLAUDE_PLUGIN_OPTION_PYTHON": shutil.which("python3")}
    # when
    cached = launch(plugin, "where.py", "a", "b c", **environment)
    plain = launch(plugin, "where.py", "a", "b c", CLAUDE_PLUGIN_OPTION_PYTHON=shutil.which("python3"))
    # then
    assert cached.returncode == 0, cached.stderr
    assert cached.stdout == plain.stdout
    assert cached.stdout.strip() == f"__main__ {plugin / 'where.py'} {plugin / 'where.py'} ['a', 'b c'] {plugin}"


def test_PYTHONSAFEPATH에서도_PYTHONPATH의_첫_경로를_지우지_않는다(plugin, tmp_path):
    # given
    vendor = tmp_path / "vendor"
    vendor.mkdir()
    (vendor / "vendored.py").write_text("NAME = 'vendored'\n", encoding="utf-8")
    (plugin / "uses_vendor.py").write_text("import vendored\nprint(vendored.NAME)\n", encoding="utf-8")
    environment = {"PYTHONSAFEPATH": "1", "PYTHONPATH": str(vendor),
                   "CLAUDE_PLUGIN_OPTION_PYTHON": shutil.which("python3")}
    # when
    cached = launch(plugin, "uses_vendor.py", XDG_STATE_HOME=str(tmp_path / "state"), **environment)
    plain = launch(plugin, "uses_vendor.py", **environment)
    # then
    assert cached.returncode == plain.returncode == 0, cached.stderr
    assert cached.stdout == plain.stdout == "vendored\n"


@pytest.fixture
def real_plugin(tmp_path):
    scripts = tmp_path / "real" / "scripts"
    shutil.copytree(REPO_ROOT / "scripts", scripts, ignore=shutil.ignore_patterns("__pycache__"))
    return scripts


def run_real(scripts, script, event, **env):
    environment = {"PATH": os.environ["PATH"], "CLAUDE_PLUGIN_OPTION_PYTHON": shutil.which("python3"),
                   "HEI5ENBUG_MACHINE_COUNTERS_FOR_TESTS": "1.0,8,0.5,0.5",
                   "HEI5ENBUG_AVAILABLE_MEMORY_MB_FOR_TESTS": "8192", **env}
    return subprocess.run(["sh", str(scripts / "hook_python.sh"), script], input=event, text=True,
                          capture_output=True, timeout=60, env=environment, cwd=scripts.parents[1])


@pytest.mark.parametrize(("script", "event"), [
    ("language_guard.py", {"hook_event_name": "Stop", "session_id": "s", "last_assistant_message": "done"}),
    ("approval_guard.py", {"hook_event_name": "UserPromptSubmit", "session_id": "s", "prompt": "hello"}),
])
def test_실제_훅_스크립트는_캐시_접두_실행과_기존_실행의_출력과_종료_코드가_같고_바이트코드를_상태_폴더에만_쓴다(
        real_plugin, tmp_path, script, event):
    # given
    home = tmp_path / "home"
    state = tmp_path / "state"
    payload = json.dumps(event)
    # when
    plain = run_real(real_plugin, script, payload, HOME=str(home), XDG_STATE_HOME="relative")
    cached = run_real(real_plugin, script, payload, HOME=str(home), XDG_STATE_HOME=str(state))
    # then
    assert cached.returncode == plain.returncode == 0, cached.stderr
    assert cached.stdout == plain.stdout
    assert list((state / "hei5enbug-agent-setup" / "pycache").rglob("*.pyc"))
    assert not list(real_plugin.rglob("__pycache__"))


def test_실행할_python이_없으면_훅_이름과_해결_방법을_한_줄로_stderr에_쓰고_1로_끝난다(plugin, tmp_path):
    # given
    (tmp_path / "bin" / "python3").unlink()
    environment = {"PATH": str(tmp_path / "bin"), "HOME": str(tmp_path / "home"), "XDG_STATE_HOME": str(tmp_path / "state")}
    # when
    result = subprocess.run(["/bin/sh", str(plugin / "hook_python.sh"), "sample.py"], input="", text=True, capture_output=True,
                            env=environment, timeout=30, cwd=plugin.parents[1])
    # then
    lines = result.stderr.splitlines()
    assert result.returncode == 1
    assert len(lines) == 1 and "sample.py" in lines[0] and "python3 was not found" in lines[0] and "disable" in lines[0], result.stderr


@pytest.mark.parametrize("environment", [{}, {"ORCA_TERMINAL_HANDLE": ""}])
def test_Orca_터미널이_아니면_Orca_상태_훅은_파이썬을_시작하지_않고_0으로_끝난다(plugin, tmp_path, environment):
    # given
    (plugin / "orca_status_hook.py").write_text("", encoding="utf-8")
    started = tmp_path / "started"
    marker = fake_interpreter(tmp_path / "bin" / "python3", "path-python3")
    marker.write_text(f'#!/bin/sh\necho started >> "{started}"\nexit 7\n', encoding="utf-8")
    # when
    result = launch(plugin, "orca_status_hook.py", stdin="{}", **environment)
    # then
    assert (result.returncode, result.stdout, result.stderr) == (0, "", "")
    assert not started.exists()


def test_Orca_터미널이면_Orca_상태_훅_스크립트를_인터프리터로_실행한다(plugin):
    # given
    (plugin / "orca_status_hook.py").write_text("", encoding="utf-8")
    # when
    result = launch(plugin, "orca_status_hook.py", "one", ORCA_TERMINAL_HANDLE="term_demo-a")
    # then
    assert result.returncode == 0
    assert result.stdout.splitlines()[0] == f"path-python3 {plugin / 'orca_status_hook.py'} one"


def test_Orca_터미널이_아니어도_다른_훅은_그대로_실행하고_없는_Orca_상태_훅_파일은_오류로_남는다(plugin):
    # given
    environment = {"ORCA_TERMINAL_HANDLE": ""}
    # when
    other = launch(plugin, "sample.py", **environment)
    missing = launch(plugin, "orca_status_hook.py", **environment)
    # then
    assert other.returncode == 0 and other.stdout.splitlines()[0].startswith("path-python3 ")
    assert missing.returncode == 1 and "did not run a hook" in missing.stderr
