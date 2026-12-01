"""Verify repository checks and the rule-to-enforcer table."""

from __future__ import annotations

import os
import re
import shlex
import subprocess
import sys
import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
TABLE = REPO_ROOT / "docs/rule-enforcement.md"
TEST_GLOBS = ("tests/test_*.py", "skills/*/tests/test_*.py", "skills/*/tests/test_*.mjs")
ENFORCER_CELL = re.compile(r"^\| ([^|]+) \|", re.MULTILINE)
CODE_SPAN = re.compile(r"`([^`]+)`")


def listed_test_files() -> set[str]:
    return {path.relative_to(REPO_ROOT).as_posix() for pattern in TEST_GLOBS for path in REPO_ROOT.glob(pattern)}


def enforcers() -> set[str]:
    text = TABLE.read_text(encoding="utf-8")
    return {span for cell in ENFORCER_CELL.findall(text) for span in CODE_SPAN.findall(cell)}


class RuleEnforcementTableTest(unittest.TestCase):
    def test_표는_모든_테스트_파일을_집행자로_적는다(self):
        """테스트 파일이 새로 생기면 규칙-집행자 표에도 그 행이 있어야 한다."""
        # Given
        files = listed_test_files()
        self.assertTrue(files)

        # When
        missing = sorted(files - enforcers())

        # Then
        self.assertEqual(missing, [], f"add these test files to {TABLE.relative_to(REPO_ROOT)}: {missing}")

    def test_표의_집행자_경로는_모두_존재한다(self):
        """지운 테스트 파일이 표에 남지 않는다."""
        # Given
        paths = {name for name in enforcers() if "/" in name and "*" not in name}

        # When
        stale = sorted(name for name in paths if not (REPO_ROOT / name).is_file())

        # Then
        self.assertEqual(stale, [], f"remove or rename these rows in {TABLE.relative_to(REPO_ROOT)}: {stale}")


def test_python_and_node_checks_run_with_isolated_tools_and_git(tmp_path):
    """호스트 CLI가 다른 도구와 같은 디렉터리에 있어도 두 검사에서 호스트 CLI와 사용자 Git 설정을 숨긴다."""
    # given
    tools = tmp_path / "bin"
    tools.mkdir()
    for name in ("claude", "codex", "orca"):
        executable = tools / name
        executable.write_text("#!/bin/sh\nexit 99\n", encoding="utf-8")
        executable.chmod(0o700)
    node = tools / "node"
    node.write_text(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} -m pytest "$@"\n', encoding="utf-8")
    node.chmod(0o700)
    (tmp_path / "pytest.py").write_text(
        "import shutil, subprocess, sys\n"
        "from pathlib import Path\n"
        "assert all(shutil.which(name) is None for name in ('claude', 'codex', 'orca'))\n"
        "for args in (('--global', '--get', 'demo.global'), ('--get', 'demo.injected')):\n"
        "    result = subprocess.run(['git', 'config', *args], cwd=Path(__file__).parent, capture_output=True)\n"
        "    assert result.returncode == 1 and not result.stdout\n"
        "if sys.argv[1:]:\n"
        "    assert sys.argv[1] == '--test' and any(Path(arg).is_file() for arg in sys.argv[2:])\n"
        "    print('demo-node')\n"
        "else:\n"
        "    print('demo-pytest')\n",
        encoding="utf-8",
    )
    global_config = tmp_path / "gitconfig"
    global_config.write_text("[demo]\n    global = configured\n", encoding="utf-8")
    environment = {**os.environ, "PATH": str(tools) + os.pathsep + os.environ["PATH"],
                   "PYTHONPATH": str(tmp_path), "GIT_CONFIG_GLOBAL": str(global_config),
                   "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "demo.injected", "GIT_CONFIG_VALUE_0": "configured"}

    # when
    result = subprocess.run([sys.executable, str(REPO_ROOT / "scripts/run_checks.py")], cwd=tmp_path, env=environment,
                            capture_output=True, text=True, timeout=15)

    # then
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["demo-pytest", "demo-node"]


if __name__ == "__main__":
    unittest.main()
