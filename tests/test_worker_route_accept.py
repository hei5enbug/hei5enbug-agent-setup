"""Acceptance checks for the Claude implementation worker routes."""
import json
import re
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import session_context  # noqa: E402

VARIABLE = "CLAUDE_PLUGIN_OPTION_IMPLEMENTATION_WORKER"


def context(monkeypatch, value=None):
    monkeypatch.delenv("PLUGIN_ROOT", raising=False)
    if value is None:
        monkeypatch.delenv(VARIABLE, raising=False)
    else:
        monkeypatch.setenv(VARIABLE, value)
    return session_context.render_context(REPO_ROOT, "claude")


@pytest.mark.parametrize(("value", "line"), [
    (None, "Implementation worker route: Auto (`auto`)."),
    ("", "Implementation worker route: Auto (`auto`)."),
    ("auto", "Implementation worker route: Auto (`auto`)."),
    (" AUTO ", "Implementation worker route: Auto (`auto`)."),
    ("bogus", "Implementation worker route: `bogus` (unavailable; stop)."),
    (" Claude ", "Implementation worker route: Claude (`claude`)."),
    ("sonnet", "Implementation worker route: Sonnet (`sonnet`)."),
    ("opus", "Implementation worker route: Opus (`opus`)."),
    ("codex", "Implementation worker route: Codex (`codex`)."),
    (" HaIku ", "Implementation worker route: Haiku (`haiku`)."),
    ("sol", "Implementation worker route: Sol (`sol`)."),
    ("SOL", "Implementation worker route: Sol (`sol`)."),
])
def test_세션_컨텍스트는_구현_경로_한_줄을_담는다(monkeypatch, value, line):
    """Claude 세션은 공백과 대소문자를 정리한 구현 경로를 한 줄로 알린다."""
    # Given
    monkeypatch.delenv("ORCA_TERMINAL_HANDLE", raising=False)

    # When
    text = context(monkeypatch, value)

    # Then
    assert line in text
    assert text.count("Implementation worker route:") == 1
    assert len(text.encode("utf-8")) < session_context.MAX_CONTEXT_BYTES


def test_codex_세션에는_구현_경로_줄이_없다(monkeypatch):
    monkeypatch.setenv("PLUGIN_ROOT", str(REPO_ROOT))
    monkeypatch.delenv("HEI5ENBUG_RESPONSE_LANGUAGE", raising=False)
    text = session_context.render_context(REPO_ROOT, "codex")
    assert "Implementation worker route" not in text


def test_매니페스트는_기존_경로와_호스트_모델_ID를_받고_auto를_기본으로_한다():
    """기존 경로를 계속 안내하되 새 모델 ID 입력을 고정 목록으로 막지 않는다."""
    # Given
    path = REPO_ROOT / ".claude-plugin" / "plugin.json"

    # When
    option = json.loads(path.read_text(encoding="utf-8"))["userConfig"]["implementation_worker"]

    # Then
    assert option["type"] == "string"
    assert option["default"] == "auto"
    assert "options" not in option
    assert "model ID" in option["description"]
    for route in ("auto", "claude", "codex", "haiku", "sol", "sonnet", "opus"):
        assert re.search(rf"\b{route}\b", option["description"])
    assert "Only auto switches models" in option["description"]
    routes = (REPO_ROOT / "instructions/claude-agents.md").read_text(encoding="utf-8")
    codex = next(line for line in routes.splitlines() if line.startswith("| `codex` |"))
    assert "GPT model" in codex and "Stop delegation" in codex and "fallback" not in codex
    assert option["description"].isascii()
