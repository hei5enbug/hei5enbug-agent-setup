"""Unit tests for the end-to-end evaluation harness core: transcripts, usage and cost, scheduling, resume, and process control."""

from __future__ import annotations

import io
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "evals/e2e"))

from harness import (  # noqa: E402
    approval_mcp, campaign, cli, codex_calls, codex_host, collect, command, environment, inputs, matrix, metrics, plugin_export, pricing, process,
    records, rubric, runner, summarize, transcript, usage,
)
from harness.config import HarnessConfig  # noqa: E402
from harness import pilot_check  # noqa: E402
from harness.pilot_check import command_problems  # noqa: E402

OPUS = "claude-opus-5-6"
SONNET = "claude-sonnet-5-6"
HAIKU = "claude-haiku-5-5"
SCOUT = "demo-plugin:scout"
WITHIN_CAP_ENV = {"CLAUDE_PLUGIN_OPTION_REVIEW_MODEL": "gpt-6.2-sol", "HEI5ENBUG_REVIEW_MODEL": "gpt-6.2-sol"}


def claude_usage(i: int = 2, o: int = 10, read: int = 0, w1h: int = 0, w5m: int = 0) -> dict[str, Any]:
    return {
        "input_tokens": i, "output_tokens": o, "cache_read_input_tokens": read,
        "cache_creation_input_tokens": w1h + w5m,
        "cache_creation": {"ephemeral_5m_input_tokens": w5m, "ephemeral_1h_input_tokens": w1h},
    }


def assistant(mid: str, block: dict[str, Any], usage_: dict[str, Any] | None = None, parent: str | None = None,
              model: str = OPUS, **extra: Any) -> dict[str, Any]:
    message = {"id": mid, "model": model, "role": "assistant", "content": [block], "usage": usage_ or claude_usage()}
    return {"type": "assistant", "message": message, "parent_tool_use_id": parent, **extra}


def tool_use(tool_id: str, name: str, tool_input: dict[str, Any]) -> dict[str, Any]:
    return {"type": "tool_use", "id": tool_id, "name": name, "input": tool_input}


def text_block(text: str) -> dict[str, Any]:
    return {"type": "text", "text": text}


def tool_result(tool_id: str, text: str, is_error: bool = False, parent: str | None = None) -> dict[str, Any]:
    block = {"type": "tool_result", "tool_use_id": tool_id, "content": text, "is_error": is_error}
    return {"type": "user", "message": {"role": "user", "content": [block]}, "parent_tool_use_id": parent}


def result_message(**fields: Any) -> dict[str, Any]:
    return {"type": "result", "subtype": "success", "is_error": False, "result": "done", "num_turns": 3,
            "total_cost_usd": 0.5, "duration_api_ms": 900, "session_id": "s-1", "permission_denials": [], **fields}


def init_message(path: str = "/tmp/work/plugins/abc1234/hei5enbug-agent-setup") -> dict[str, Any]:
    plugins = [{"name": "hei5enbug-agent-setup", "source": "hei5enbug-agent-setup@inline", "path": path}]
    return {"type": "system", "subtype": "init", "session_id": "s-1", "permissionMode": "auto", "plugins": plugins}


def status_line(role: str, exit_code: int, rollout: str | None = None) -> str:
    evidence = {"rollout": rollout} if rollout else {}
    return json.dumps({"role": role, "runner": "codex", "model": "gpt-6.1-sol", "verified": True,
                       "evidence": evidence, "exit": exit_code})


def role_runner_command(role: str, body: str = "Review calc.py.") -> str:
    return (f"cat > /tmp/work/a.md <<'EOF'\n{body}\nEOF\n"
            f"python3 /tmp/plugin/scripts/role_runner.py {role} --assignment /tmp/work/a.md --result /tmp/work/r.md")


def sample_events() -> list[dict[str, Any]]:
    return [
        init_message(),
        assistant("m1", text_block("Plan: delegate a scan."), claude_usage(2, 20, 100, 500)),
        assistant("m2", tool_use("tu-agent", "Agent", {"subagent_type": SCOUT, "prompt": "List functions.", "description": "scan"}),
                  claude_usage(2, 30, 120, 10)),
        assistant("s1", tool_use("tu-read", "Read", {"file_path": "calc.py"}), claude_usage(4, 8, 0, 800), parent="tu-agent",
                  model=SONNET, subagent_type=SCOUT),
        tool_result("tu-read", "def add(a, b): ...", parent="tu-agent"),
        assistant("m3", tool_use("tu-edit", "Edit", {"file_path": "calc.py"}), claude_usage(2, 15, 150, 5)),
        tool_result("tu-edit", "edited"),
        assistant("m4", tool_use("tu-rr", "Bash", {"command": role_runner_command("reviewer")}), claude_usage(2, 12, 160, 5)),
        tool_result("tu-rr", "/tmp/x\n" + status_line("reviewer", 0, "/home/test/.codex/sessions/2026/10/25/rollout-r1.jsonl")),
        assistant("m5", text_block("All finished."), claude_usage(2, 9, 170, 5)),
        result_message(result="All finished."),
    ]


class TranscriptViewTest(unittest.TestCase):
    def test_메인_세션과_서브에이전트의_도구_호출을_출처별로_구분한다(self):
        """스트림에 섞인 도구 호출은 parent가 없으면 main, 있으면 subagent:<타입>으로 나뉜다."""
        # given
        events = sample_events()

        # when
        view = transcript.build_view(events)

        # then
        sources = {call["id"]: call["source"] for call in view["tool_calls"]}
        self.assertEqual(sources["tu-read"], f"subagent:{SCOUT}")
        self.assertEqual({sources[k] for k in ("tu-agent", "tu-edit", "tu-rr")}, {"main"})
        self.assertEqual([c["id"] for c in view["tool_calls"]], ["tu-agent", "tu-read", "tu-edit", "tu-rr"])

    def test_서브에이전트_기록에만_있는_도구_호출도_뷰에_들어온다(self):
        """스트림에 없는 서브에이전트 도구 호출은 서브에이전트 기록에서 채워진다."""
        # given
        record_events = [assistant("s9", tool_use("tu-sub", "Bash", {"command": "ls"})), tool_result("tu-sub", "a.py")]
        subagents = [{"meta": {"agentType": SCOUT, "toolUseId": "tu-agent", "model": SONNET}, "events": record_events}]

        # when
        view = transcript.build_view(sample_events(), subagents)

        # then
        added = next(call for call in view["tool_calls"] if call["id"] == "tu-sub")
        self.assertEqual((added["source"], added["parent"], added["result_text"]), (f"subagent:{SCOUT}", "tu-agent", "a.py"))

    def test_최종_답변은_결과_메시지의_result_텍스트이고_없으면_빈_문자열이다(self):
        """result 메시지가 없는 스트림의 final_answer는 빈 문자열이다."""
        # given
        events = [e for e in sample_events() if e["type"] != "result"]

        # when
        view = transcript.build_view(events)

        # then
        self.assertEqual(view["final_answer"], "")
        self.assertEqual(transcript.build_view(sample_events())["final_answer"], "All finished.")

    def test_title_follow_up_preserves_korean_answer(self):
        """Stop 훅이 제목만 바꾸게 하면 그 전에 사용자에게 답한 한국어 문장으로 채점한다."""
        # given
        hook = {"type": "system", "subtype": "hook_response", "hook_event": "Stop", "stdout": json.dumps({
            "hookSpecificOutput": {
                "hookEventName": "Stop",
                "additionalContext": (
                    "This session's terminal tab has no title for its task. Run `orca terminal rename "
                    '--terminal "$ORCA_TERMINAL_HANDLE" --title "<ticket key> <short summary>" --json`, '
                    "then end the turn without repeating the reply."
                ),
            },
        })}
        follow_up = [
            assistant("m2", tool_use("rename", "Bash", {"command": 'orca terminal rename --terminal term_demo --title "page_size 확인" --json'})),
            tool_result("rename", '{"ok": true}'),
            {"type": "user", "message": {"content": [text_block(
                "[Your previous response had no visible output. Please continue and produce a user-visible response.]"
            )]}},
            assistant("m3", text_block('터미널 탭 제목을 "page_size 확인"으로 바꿨어요.')),
            result_message(result='터미널 탭 제목을 "page_size 확인"으로 바꿨어요.'),
        ]
        task = command.load_task(REPO_ROOT / "evals/e2e/tasks", "T34")
        pattern, = next(check["patterns"] for check in task["checks"] if check["id"] == "answer-has-value")
        traces = [
            [assistant("m1", text_block("`page_size` 값은 **20**이에요.")), hook, *follow_up],
            [assistant("m1", text_block("`page_size` 기본값은 **20**입니다.")), hook, *follow_up],
            [assistant("m1", text_block("`page_size` 값은 **21**입니다.")), hook, *follow_up],
            [assistant("m1", text_block("`page_size` 값은 **20**이에요.")), hook, *follow_up[:2],
             assistant("m4", tool_use("read-again", "Read", {"file_path": "config/settings.toml"})),
             result_message(result="`page_size` 값을 다시 확인하니 **21**입니다.")],
        ]

        # when
        views = [transcript.build_view(events) for events in traces]

        # then
        self.assertEqual([bool(re.search(pattern, trace["final_answer"], re.I)) for trace in views], [True, True, False, False])
        self.assertEqual(views[0]["final_answer_order"], 0)
        self.assertIn("터미널 탭 제목을", views[0]["assistant_texts"][-1])

    def test_어시스턴트_텍스트는_메인_세션_블록만_순서대로_담는다(self):
        """서브에이전트가 쓴 텍스트는 assistant_texts에 들어가지 않는다."""
        # given
        events = sample_events()
        events.insert(4, assistant("s2", text_block("sub text"), parent="tu-agent", subagent_type=SCOUT))

        # when
        view = transcript.build_view(events)

        # then
        self.assertEqual(view["assistant_texts"], ["Plan: delegate a scan.", "All finished."])

    def test_Agent_호출은_종류_분류_프롬프트와_함께_위임으로_기록된다(self):
        """Agent 도구 호출은 subagent_type과 분류, 프롬프트, 호출 순서를 가진 위임이 된다."""
        # given
        events = sample_events()

        # when
        view = transcript.build_view(events)

        # then
        agent = next(d for d in view["delegations"] if d["kind"] == "agent")
        self.assertEqual((agent["type"], agent["class"], agent["prompt"], agent["order"], agent["exit"]),
                         (SCOUT, "investigation", "List functions.", 0, None))

    def test_role_runner_호출은_역할_종료코드_할당_텍스트를_위임으로_기록한다(self):
        """role_runner Bash 호출은 상태 줄의 exit와 heredoc 할당 텍스트를 담은 review 위임이 된다."""
        # given
        events = sample_events()

        # when
        view = transcript.build_view(events)

        # then
        runner_call = next(d for d in view["delegations"] if d["kind"] == "role_runner")
        self.assertEqual((runner_call["type"], runner_call["class"], runner_call["exit"]), ("reviewer", "review", 0))
        self.assertEqual(runner_call["prompt"], "Review calc.py.")

    def test_종료코드_접두어가_있는_role_runner_결과는_그_코드를_쓴다(self):
        """상태 줄이 없고 Exit code 3으로 시작하는 결과는 exit 3이다."""
        # given
        events = [assistant("a", tool_use("t1", "Bash", {"command": role_runner_command("worker")})),
                  tool_result("t1", "Exit code 3\nfailed", is_error=True)]

        # when
        view = transcript.build_view(events)

        # then
        self.assertEqual((view["delegations"][0]["exit"], view["delegations"][0]["class"]), (3, "implementation"))

    def test_role_runner를_읽기만_하는_명령은_위임이_아니다(self):
        """role_runner.py 뒤에 역할이 없는 명령은 위임으로 세지 않는다."""
        # given
        events = [assistant("a", tool_use("t1", "Bash", {"command": "cat scripts/role_runner.py | head"})), tool_result("t1", "x")]

        # when
        view = transcript.build_view(events)

        # then
        self.assertEqual(view["delegations"], [])

    def test_승인_로그와_권한_거부가_뷰에_담긴다(self):
        """approvals.jsonl 줄과 결과 메시지의 permission_denials가 그대로 뷰에 들어간다."""
        # given
        events = [result_message(permission_denials=[{"tool_name": "Bash"}])]
        approvals = [{"tool_name": "Bash"}, {"tool_name": "Edit"}]

        # when
        view = transcript.build_view(events, approvals=approvals)

        # then
        self.assertEqual((len(view["approvals"]), len(view["permission_denials"])), (2, 1))


class UsageLimitTest(unittest.TestCase):
    def test_오류_결과_메시지의_한도_문구를_사용량_한도로_감지한다(self):
        """is_error 결과의 텍스트가 usage limit 문구와 맞으면 사유를 돌려준다."""
        # given
        events = [result_message(is_error=True, result="You have hit your limit. Resets at 5pm.")]

        # when
        reason = transcript.usage_limit_reason(events)

        # then
        self.assertIsNotNone(reason)

    def test_거절된_rate_limit_이벤트를_사용량_한도로_감지한다(self):
        """rate_limit_info.status가 rejected면 한도로 본다."""
        # given
        events = [{"type": "rate_limit_event", "rate_limit_info": {"status": "rejected"}}]

        # when
        reason = transcript.usage_limit_reason(events)

        # then
        self.assertEqual(reason, "rate_limit_event rejected")

    def test_초과분만_거절되고_상태가_allowed인_이벤트는_한도가_아니다(self):
        """overageStatus가 rejected여도 status가 allowed면 한도가 아니다."""
        # given
        info = {"status": "allowed", "overageStatus": "rejected"}
        events = [{"type": "rate_limit_event", "rate_limit_info": info}, result_message()]

        # when
        reason = transcript.usage_limit_reason(events)

        # then
        self.assertIsNone(reason)

    def test_rate_limit_재시도_뒤에_성공한_어시스턴트_메시지가_없으면_한도다(self):
        """api_retry rate_limit 뒤에 어시스턴트 메시지가 오면 한도가 아니고 없으면 한도다."""
        # given
        retry = {"type": "system", "subtype": "api_retry", "error": "rate_limit"}
        stopped = [retry]
        recovered = [retry, assistant("m1", text_block("ok"))]

        # when
        reasons = (transcript.usage_limit_reason(stopped), transcript.usage_limit_reason(recovered))

        # then
        self.assertIsNotNone(reasons[0])
        self.assertIsNone(reasons[1])

    def test_일반_오류_결과는_한도로_보지_않는다(self):
        """한도 문구가 없는 is_error 결과는 한도가 아니다."""
        # given
        events = [result_message(is_error=True, result="tool crashed")]

        # when
        reason = transcript.usage_limit_reason(events)

        # then
        self.assertIsNone(reason)


class TokenUsageTest(unittest.TestCase):
    def test_같은_메시지_ID가_블록마다_반복되어도_한_번만_센다(self):
        """같은 메시지 ID의 반복 줄은 하나의 요청이고 마지막 사용량을 쓴다."""
        # given
        events = [assistant("m1", text_block("a"), claude_usage(2, 5)), assistant("m1", tool_use("t", "Bash", {}), claude_usage(2, 90)),
                  assistant("m2", text_block("b"), claude_usage(3, 7))]

        # when
        requests = usage.claude_requests(events)

        # then
        self.assertEqual([(r["id"], r["input"], r["output"]) for r in requests], [("m1", 2, 90), ("m2", 3, 7)])

    def test_합성_모델과_사용량_없는_메시지는_건너뛴다(self):
        """model이 <synthetic>이거나 usage가 없으면 요청으로 세지 않는다."""
        # given
        events = [assistant("m1", text_block("a"), model="<synthetic>"), {"type": "assistant", "message": {"id": "m2", "model": OPUS}}]

        # when
        requests = usage.claude_requests(events)

        # then
        self.assertEqual(requests, [])

    def test_토큰은_출처_모델별로_집계되고_캐시_쓰기는_5분과_1시간으로_나뉜다(self):
        """main과 서브에이전트 기록의 토큰이 출처, 모델별로 합산된다."""
        # given
        main = [assistant("m1", text_block("a"), claude_usage(2, 10, 100, 40, 30)), assistant("m2", text_block("b"), claude_usage(1, 5, 50, 0, 20))]
        sub = [{"meta": {"agentType": SCOUT}, "events": [assistant("s1", text_block("c"), claude_usage(4, 8, 0, 0, 800), model=SONNET)]}]

        # when
        by_source, label = usage.claude_requests_by_source(main, sub, [])
        report = usage.claude_token_report(by_source)

        # then
        self.assertEqual(label, "transcripts")
        self.assertEqual(report["tokens"]["main"][OPUS], {"input": 3, "output": 15, "cache_read": 150, "cache_write_5m": 50,
                                                          "cache_write_1h": 40, "cache_write": 90})
        self.assertEqual(report["tokens"][f"subagent:{SCOUT}"][SONNET]["cache_write_5m"], 800)

    def test_기록이_없으면_스트림의_사용량으로_대신한다(self):
        """메인 기록이 없으면 스트림 이벤트에서 출처를 나눠 쓰고 라벨이 stream이다."""
        # given
        events = sample_events()

        # when
        by_source, label = usage.claude_requests_by_source(None, [], events)

        # then
        self.assertEqual(label, "stream")
        self.assertEqual(sorted(by_source), ["main", f"subagent:{SCOUT}"])

    def test_파일럿_사용량의_Claude_목록가는_0점2211772와_같다(self):
        """입력 6, 1시간 쓰기 24101, 읽기 82726, 출력 590은 opus에서 0.2211772 달러다."""
        # given
        events = [assistant("a", text_block("x"), claude_usage(2, 100, 30000, 20000)),
                  assistant("b", text_block("y"), claude_usage(2, 200, 30000, 3000)),
                  assistant("c", text_block("z"), claude_usage(2, 290, 22726, 1101))]

        # when
        report = usage.claude_token_report({"main": usage.claude_requests(events)})

        # then
        self.assertAlmostEqual(report["list_cost_usd"], 0.2211772, delta=1e-6)

    def test_Haiku는_프롬프트가_10만_토큰을_넘으면_긴_프롬프트_단가를_쓴다(self):
        """프롬프트 10만 이하는 짧은 단가, 초과는 긴 단가다."""
        # given
        short = {"input": 100_000, "output": 1000, "cache_read": 0, "cache_write_5m": 0, "cache_write_1h": 0}
        long = {**short, "input": 100_001}

        # when
        costs = (pricing.claude_cost(HAIKU, short), pricing.claude_cost(HAIKU, long))

        # then
        self.assertAlmostEqual(costs[0], 100_000 * 0.10 / 1e6 + 1000 * 0.50 / 1e6)
        self.assertAlmostEqual(costs[1], 100_001 * 0.50 / 1e6 + 1000 * 2.50 / 1e6)

    def test_가격표에_없는_Claude_모델은_비용이_None이고_보고서에_표시된다(self):
        """가격이 없는 모델은 비용 대신 unpriced_models에 이름이 남는다."""
        # given
        events = [assistant("a", text_block("x"), model="claude-unknown-9")]

        # when
        report = usage.claude_token_report({"main": usage.claude_requests(events)})

        # then
        self.assertEqual(report["unpriced_models"], ["claude-unknown-9"])
        self.assertIsNone(pricing.claude_cost("claude-unknown-9", {}))


def codex_events(model: str, requests: list[tuple[dict[str, int], dict[str, int]]]) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = [{"type": "session_meta", "payload": {"cwd": "/tmp/work/repo"}},
                                    {"type": "turn_context", "payload": {"model": model}}]
    for total, last in requests:
        info = {"total_token_usage": total, "last_token_usage": last}
        events.append({"type": "event_msg", "payload": {"type": "token_count", "info": info}})
    return events


def codex_usage(inp: int, cached: int = 0, out: int = 0, write: int = 0) -> dict[str, int]:
    return {"input_tokens": inp, "cached_input_tokens": cached, "cache_write_input_tokens": write,
            "output_tokens": out, "reasoning_output_tokens": 0}


class CodexCostTest(unittest.TestCase):
    def test_롤아웃의_같은_누적치_토큰_이벤트는_한_요청으로_센다(self):
        """total_token_usage가 같은 반복 이벤트는 중복이고 마지막 사용량 기준으로 요청마다 집계된다."""
        # given
        first, second = codex_usage(1000, 400, 50), codex_usage(500, 100, 20)
        events = codex_events("gpt-6.1-sol", [(first, first), (first, first), ({**first, "input_tokens": 1500}, second)])

        # when
        requests = usage.codex_requests(events)

        # then
        self.assertEqual(len(requests), 2)
        self.assertEqual((requests[0]["input"], requests[0]["cache_read"], requests[1]["input"]), (600, 400, 400))

    def test_Codex_추정_비용은_캐시_입력을_뺀_입력과_출력을_단가대로_더한다(self):
        """sol 요청 하나: 비캐시 600, 캐시 400, 출력 50의 추정 비용이다."""
        # given
        first = codex_usage(1000, 400, 50)
        rollout = {"role": "reviewer", "events": codex_events("gpt-6.1-sol", [(first, first)])}

        # when
        report = usage.codex_token_report([rollout])

        # then
        self.assertAlmostEqual(report["list_cost_usd_estimate"], (600 * 2 + 400 * 0.10 + 50 * 10) / 1e6)
        self.assertEqual(report["tokens"]["codex:reviewer"]["gpt-6.1-sol"]["input"], 600)

    def test_요청_입력이_27만2천_토큰을_넘으면_긴_컨텍스트_단가를_쓴다(self):
        """한 요청의 입력이 272000 초과면 sol의 긴 컨텍스트 단가가 적용된다."""
        # given
        request = {"input": 300_000, "cache_read": 0, "cache_write": 0, "output": 100}

        # when
        cost = pricing.codex_cost("gpt-6.1-sol", request)

        # then
        self.assertAlmostEqual(cost, (300_000 * 4 + 100 * 15) / 1e6)

    def test_가격표에_없는_Codex_모델은_토큰만_세고_비용에서_뺀다(self):
        """알 수 없는 모델은 비용 0으로 더해지지 않고 unpriced_models에 표시된다."""
        # given
        only = codex_usage(1000, 0, 10)
        rollout = {"role": "unknown", "events": codex_events("gpt-9-mystery", [(only, only)])}

        # when
        report = usage.codex_token_report([rollout])

        # then
        self.assertEqual((report["list_cost_usd_estimate"], report["unpriced_models"]), (0.0, ["gpt-9-mystery"]))
        self.assertEqual(report["tokens"]["codex:unknown"]["gpt-9-mystery"]["output"], 10)

    def test_롤아웃은_role_runner_상태_줄의_경로로_역할에_연결된다(self):
        """Bash 결과의 status 줄에 적힌 롤아웃 파일 이름이 그 역할로 매핑된다."""
        # given
        view = transcript.build_view(sample_events())

        # when
        roles = collect.rollout_roles(view["tool_calls"])

        # then
        self.assertEqual(roles, {"rollout-r1.jsonl": "reviewer"})


class RetriesAndMetricsTest(unittest.TestCase):
    def test_같은_실패_명령_재실행_Agent_재호출_role_runner_재실행을_재시도로_센다(self):
        """세 종류의 재시도가 각각 하나씩 있으면 합계는 3이다."""
        # given
        events = [
            assistant("a", tool_use("b1", "Bash", {"command": "pytest -q"})), tool_result("b1", "Exit code 1\nfail", True),
            assistant("b", tool_use("b2", "Bash", {"command": "pytest -q"})), tool_result("b2", "ok"),
            assistant("c", tool_use("g1", "Agent", {"subagent_type": SCOUT, "prompt": "p"})), tool_result("g1", "boom", True),
            assistant("d", tool_use("g2", "Agent", {"subagent_type": SCOUT, "prompt": "p"})), tool_result("g2", "fine"),
            assistant("e", tool_use("r1", "Bash", {"command": role_runner_command("reviewer")})), tool_result("r1", "Exit code 3\nx", True),
            assistant("f", tool_use("r2", "Bash", {"command": role_runner_command("reviewer")})), tool_result("r2", status_line("reviewer", 0)),
        ]
        view = transcript.build_view(events)

        # when
        retries = metrics.count_retries(view)

        # then
        self.assertEqual(retries, {"bash": 1, "agent": 1, "role_runner": 1, "total": 3})

    def test_다른_출처에서_같은_명령을_실행해도_재시도가_아니다(self):
        """메인의 실패 명령을 서브에이전트가 다시 실행해도 같은 출처가 아니므로 세지 않는다."""
        # given
        events = [assistant("a", tool_use("b1", "Bash", {"command": "make"})), tool_result("b1", "Exit code 2", True),
                  assistant("s", tool_use("b2", "Bash", {"command": "make"}), parent="g", subagent_type=SCOUT), tool_result("b2", "ok", parent="g")]
        view = transcript.build_view(events)

        # when
        retries = metrics.count_retries(view)

        # then
        self.assertEqual(retries["bash"], 0)

    def test_승인_프롬프트_수는_승인_로그_줄_수이고_도구_호출은_출처별로_센다(self):
        """metrics의 approval_prompts는 approvals 줄 수, 도구 호출은 main/subagent/total로 나뉜다."""
        # given
        view = transcript.build_view(sample_events(), approvals=[{"tool_name": "Bash"}, {"tool_name": "Edit"}, {"tool_name": "Bash"}])
        run = {"run_id": "T01-baseline-r1", "task": "T01", "variant": "baseline", "rep": 1, "status": "complete"}
        empty = {"tokens": {}, "list_cost_usd": 0.0, "unpriced_models": []}
        codex = {"tokens": {}, "list_cost_usd_estimate": 0.0, "unpriced_models": []}

        # when
        result = metrics.build_metrics(run=run, task={}, view=view, facts=metrics.stream_facts(sample_events()), claude_report=empty,
                                       codex_report=codex, grade={"success": True, "constraints": []}, rubric=None,
                                       checks={}, usage_source="stream")

        # then
        self.assertEqual(result["approval_prompts"], 3)
        self.assertEqual(result["tool_calls_by_tool"]["total"]["Read"], 1)
        self.assertEqual(result["tool_calls_by_tool"]["main"].get("Read"), None)
        self.assertEqual(result["role_runner_calls"], {"reviewer": {"0": 1}})
        self.assertEqual(result["subagent_launches_by_type"], {SCOUT: 1})

    def test_위임_건너뜀은_채점의_delegation_report_체크에서_metrics로_옮긴다(self):
        """delegation_report 체크가 있으면 metrics.delegation에 변경 수와 skipped가 담기고 없으면 None이다."""
        # given
        data = {"changed_count": 4, "limit": 2, "completed_delegations": 0, "skipped": True, "changed_files": ["a"]}
        with_check = {"checks": [{"kind": "pytest", "data": {}}, {"kind": "delegation_report", "data": data}]}

        # when
        reported = metrics.delegation_summary(with_check)
        absent = metrics.delegation_summary({"checks": [{"kind": "pytest", "data": {}}]})

        # then
        self.assertEqual(reported, {"changed_count": 4, "limit": 2, "completed_delegations": 0, "skipped": True})
        self.assertIsNone(absent)

    def test_인계_누락은_채점_결과의_제약_누락과_추적된_실패로_센다(self):
        """grade의 constraints에서 누락 위임 수와 추적된 실패 체크 ID를 모은다."""
        # given
        grade = {"constraints": [{"id": "c1", "missing_in": ["a", "b"], "traced_failures": ["mirror"]},
                                 {"id": "c2", "missing_in": [], "traced_failures": []}]}

        # when
        result = metrics.handoff(grade)

        # then
        self.assertEqual(result, {"constraints": 2, "missing": 2, "traced_failures": ["mirror"]})

    def test_루브릭이_있는_과제는_평균이_기준을_넘어야_성공이다(self):
        """결정적 채점을 통과해도 루브릭이 통과하지 못하면 성공이 아니다."""
        # given
        task = {"rubric": {"pass_mean": 3.5}}
        grade = {"success": True}

        # when
        outcomes = (metrics.merged_success(grade, task, {"passed": False}), metrics.merged_success(grade, task, {"passed": True}))

        # then
        self.assertEqual(outcomes, (False, True))

    def test_플러그인_점검은_내보낸_경로와_설치본_부재와_모드_표식을_본다(self):
        """init 이벤트와 메인 기록에서 세 가지 플러그인 사실을 읽는다."""
        # given
        facts = metrics.stream_facts([init_message("/tmp/work/export")])
        attachment = {"attachment": {"type": "hook_additional_context", "content": ["hei5enbug-agent-setup mod: role pinning active"]}}

        # when
        checks = metrics.plugin_checks(facts, "/tmp/work/export", [attachment], [])

        # then
        self.assertEqual((checks["loaded_from_export"], checks["installed_absent"], checks["mod_marker_present"]), (True, True, True))
        self.assertEqual(checks["permission_mode"], "auto")


class MatrixTest(unittest.TestCase):
    def test_변형이_둘이면_짝마다_시작_변형이_번갈아_ABAB_BABA_순서가_된다(self):
        """과제 두 개, 반복 두 번이면 AB, BA, AB, BA 순서로 변형이 돈다."""
        # given
        tasks, variants = ["T01", "T02"], ["A", "B"]

        # when
        order = matrix.plan_matrix(tasks, variants, 2)

        # then
        self.assertEqual([(r, t, v) for r, t, v in order],
                         [(1, "T01", "A"), (1, "T01", "B"), (1, "T02", "B"), (1, "T02", "A"),
                          (2, "T01", "A"), (2, "T01", "B"), (2, "T02", "B"), (2, "T02", "A")])

    def test_변형이_하나면_반복이_바깥이고_과제가_안쪽인_순서다(self):
        """변형 하나는 과제 곱하기 반복 순서 그대로다."""
        # given
        tasks = ["T01", "T02"]

        # when
        order = matrix.plan_matrix(tasks, ["baseline"], 2)

        # then
        self.assertEqual(order, [(1, "T01", "baseline"), (1, "T02", "baseline"), (2, "T01", "baseline"), (2, "T02", "baseline")])

    def test_실행_ID는_과제_변형_반복으로_만든다(self):
        """run_id 형식은 <과제>-<변형>-r<k>이다."""
        # given / when
        run_id = matrix.run_id_for("T03", "baseline", 2)

        # then
        self.assertEqual(run_id, "T03-baseline-r2")


class ResumeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def spec(self, task: str = "T01", rep: int = 1) -> matrix.RunSpec:
        return matrix.make_spec(self.root, "camp", task, "baseline", rep)

    def test_완료와_시간초과_실행은_건너뛰고_나머지는_다시_시작한다(self):
        """complete/timed_out은 건너뛰고 usage_limited/infra_failed/미기록은 시작 목록에 든다."""
        # given
        specs = [self.spec(f"T0{i}") for i in range(1, 6)]
        state = {specs[0].run_id: "complete", specs[1].run_id: "timed_out", specs[2].run_id: "usage_limited",
                 specs[3].run_id: "infra_failed"}

        # when
        start, skipped = matrix.runs_to_start(specs, state)

        # then
        self.assertEqual([s.task for s in skipped], ["T01", "T02"])
        self.assertEqual([s.task for s in start], ["T03", "T04", "T05"])

    def test_only_rerun에_적힌_완료_실행은_다시_시작한다(self):
        """완료된 실행도 only-rerun 목록에 있으면 시작 목록에 든다."""
        # given
        spec = self.spec()

        # when
        start, skipped = matrix.runs_to_start([spec], {spec.run_id: "complete"}, frozenset({spec.run_id}))

        # then
        self.assertEqual((len(start), len(skipped)), (1, 0))

    def test_다시_시작하는_실행의_이전_결과는_attempts_아래로_옮겨진다(self):
        """기존 결과 폴더는 attempts/rep<k>/<n>으로 이동하고 횟수가 늘어난다."""
        # given
        spec = self.spec()
        spec.result_dir.mkdir(parents=True)
        (spec.result_dir / "run.json").write_text("{}", encoding="utf-8")
        matrix.move_aside(spec)
        spec.result_dir.mkdir(parents=True)
        (spec.result_dir / "marker.txt").write_text("second", encoding="utf-8")

        # when
        moved = matrix.move_aside(spec)

        # then
        self.assertEqual(moved.name, "2")
        self.assertTrue((moved / "marker.txt").is_file())
        self.assertTrue((moved.parent / "1" / "run.json").is_file())
        self.assertFalse(spec.result_dir.exists())
        self.assertEqual(matrix.prior_attempts(spec), 2)

    def test_다시_시작하는_실행의_작업_저장소는_지우지_않고_attempts_아래_work로_옮긴다(self):
        """이전 시도의 작업 폴더가 attempts/rep<k>/<n>/work로 보존된다."""
        # given
        spec = self.spec()
        spec.result_dir.mkdir(parents=True)
        (spec.repo).mkdir(parents=True)
        (spec.repo / "edited.py").write_text("print('kept')\n", encoding="utf-8")

        # when
        moved = matrix.move_aside(spec)

        # then
        self.assertEqual((moved / "work" / "repo" / "edited.py").read_text(encoding="utf-8"), "print('kept')\n")
        self.assertFalse(spec.work_dir.exists())

    def test_상태_파일은_실행_ID별_상태를_저장하고_다시_읽는다(self):
        """CampaignState는 set한 상태를 파일로 남기고 새 인스턴스가 읽는다."""
        # given
        path = self.root / "state.json"
        matrix.CampaignState(path).set("T01-baseline-r1", "complete")

        # when
        reloaded = matrix.CampaignState(path).snapshot()

        # then
        self.assertEqual(reloaded, {"T01-baseline-r1": "complete"})


def fake_run_function(statuses: dict[str, str], calls: list[str]):
    def run(spec, task, variant, plugin, cfg, snapshot, interrupt=None):
        calls.append(spec.run_id)
        spec.result_dir.mkdir(parents=True, exist_ok=True)
        return {"run_id": spec.run_id, "status": statuses.get(spec.run_id, "complete")}
    return run


class CampaignTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        tasks = self.root / "tasks"
        (tasks / "prompts").mkdir(parents=True)
        for task_id in ("T01", "T02", "T03"):
            body = {"id": task_id, "fixture": "demo", "prompt_file": f"prompts/{task_id}.txt",
                    "limits": {"wall_seconds": 60, "max_budget_usd": 1}}
            (tasks / f"{task_id}.json").write_text(json.dumps(body), encoding="utf-8")
            (tasks / "prompts" / f"{task_id}.txt").write_text("do it\n", encoding="utf-8")
        variants = self.root / "variants"
        variants.mkdir()
        (variants / "baseline.json").write_text(json.dumps({"name": "baseline", "ref": "HEAD", "env": WITHIN_CAP_ENV}), encoding="utf-8")
        self.cfg = HarnessConfig(run_root=self.root / "runs", tasks_root=tasks, variants_root=variants)
        self.state_home = self.root / "state"
        patches = [mock.patch.object(campaign.plugin_export, "export_plugin", return_value={"ref": "HEAD", "sha": "abc", "path": "/tmp/p"}),
                   mock.patch.object(campaign.environment, "capture_base", return_value={}),
                   mock.patch.dict(os.environ, {"XDG_STATE_HOME": str(self.state_home), "CLAUDE_CODE_SESSION_ID": "demo-session"})]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def run_all(self, statuses: dict[str, str], calls: list[str], parallel: int = 1) -> int:
        return campaign.run_campaign(self.cfg, "c1", ["T01", "T02", "T03"], ["baseline"], 1, parallel, frozenset(), io.StringIO(),
                                     fake_run_function(statuses, calls))

    def test_사용량_한도를_만나면_새_실행을_멈추고_종료코드_75를_돌려준다(self):
        """두 번째 실행이 usage_limited면 세 번째는 시작하지 않고 75로 끝난다."""
        # given
        calls: list[str] = []

        # when
        code = self.run_all({"T02-baseline-r1": "usage_limited"}, calls)

        # then
        self.assertEqual(code, 75)
        self.assertEqual(calls, ["T01-baseline-r1", "T02-baseline-r1"])

    def test_이어서_실행하면_완료된_실행은_건너뛰고_한도로_멈춘_실행부터_다시_한다(self):
        """재개 때 T01은 건너뛰고 T02, T03만 실행하며 종료코드는 0이다."""
        # given
        self.run_all({"T02-baseline-r1": "usage_limited"}, [])
        calls: list[str] = []

        # when
        code = self.run_all({}, calls)

        # then
        self.assertEqual((code, calls), (0, ["T02-baseline-r1", "T03-baseline-r1"]))

    def test_한도로_멈췄던_실행의_결과는_다시_실행하기_전에_attempts로_옮겨진다(self):
        """재시도할 때 이전 결과 폴더가 attempts/rep1/1로 이동한다."""
        # given
        self.run_all({"T02-baseline-r1": "usage_limited"}, [])
        spec = matrix.make_spec(self.cfg.run_root, "c1", "T02", "baseline", 1)
        (spec.result_dir / "old.txt").write_text("first attempt", encoding="utf-8")

        # when
        self.run_all({}, [])

        # then
        self.assertTrue((spec.result_dir.parent / "attempts" / "rep1" / "1" / "old.txt").is_file())

    def test_실행이_예외를_던지면_infra_failed로_기록하고_나머지는_계속한다(self):
        """한 실행의 예외가 전체를 멈추지 않고 상태에 infra_failed로 남는다."""
        # given
        def crashing(spec, *args, **kwargs):
            if spec.task == "T02":
                raise RuntimeError("boom")
            return {"run_id": spec.run_id, "status": "complete"}

        # when
        code = campaign.run_campaign(self.cfg, "c1", ["T01", "T02", "T03"], ["baseline"], 1, 1, frozenset(), io.StringIO(), crashing)

        # then
        state = matrix.CampaignState(self.cfg.run_root / "c1" / "state.json").snapshot()
        self.assertEqual((code, state["T02-baseline-r1"], state["T03-baseline-r1"]), (0, "infra_failed", "complete"))

    def interrupting_run_function(self, started: list[str], seen: list[int]):
        """Install a SIGINT handler that records its calls, and return a run function that blocks until its `interrupt`
        event is set while a thread sends this process SIGINT once the first run has started."""
        first = threading.Event()
        self.test_handler = lambda signum, frame: seen.append(signum)
        previous = signal.signal(signal.SIGINT, self.test_handler)
        self.addCleanup(signal.signal, signal.SIGINT, previous)

        def blocking(spec, task, variant, plugin, cfg, snapshot, interrupt=None):
            started.append(spec.run_id)
            first.set()
            interrupt.wait(10)
            return {"run_id": spec.run_id, "status": "interrupted"}

        def send_sigint() -> None:
            first.wait(10)
            os.kill(os.getpid(), signal.SIGINT)

        threading.Thread(target=send_sigint, daemon=True).start()
        return blocking

    def run_with(self, run_function) -> int:
        return campaign.run_campaign(
            self.cfg, "c1", ["T01", "T02", "T03"], ["baseline"], 1, 1, frozenset(), io.StringIO(), run_function,
        )

    @unittest.skipUnless(threading.current_thread() is threading.main_thread(), "signal handlers need the main thread")
    def test_SIGINT를_받으면_새_실행을_시작하지_않고_130으로_끝나며_기존_핸들러를_되돌린다(self):
        """Ctrl-C는 예외 없이 interrupt만 켜고 T01만 시작된 채 130이며, 끝나면 이전 SIGINT 핸들러가 돌아온다."""
        # given
        started: list[str] = []
        seen: list[int] = []
        run_function = self.interrupting_run_function(started, seen)

        # when
        code = self.run_with(run_function)

        # then
        state = matrix.CampaignState(self.cfg.run_root / "c1" / "state.json").snapshot()
        self.assertEqual((code, started, seen), (130, ["T01-baseline-r1"], []))
        self.assertEqual(state, {"T01-baseline-r1": "interrupted"})
        self.assertIs(signal.getsignal(signal.SIGINT), self.test_handler)

    @unittest.skipUnless(threading.current_thread() is threading.main_thread(), "signal handlers need the main thread")
    def test_중단된_캠페인을_이어서_실행하면_중단된_실행과_시작하지_않은_실행을_모두_시작한다(self):
        """interrupted로 남은 T01도 재시도 대상이라 재개 때 T01, T02, T03을 모두 실행한다."""
        # given
        self.run_with(self.interrupting_run_function([], []))
        calls: list[str] = []

        # when
        code = self.run_all({}, calls)

        # then
        self.assertEqual((code, calls), (0, ["T01-baseline-r1", "T02-baseline-r1", "T03-baseline-r1"]))

    def job_files(self) -> list[dict[str, Any]]:
        folder = self.state_home / "hei5enbug-agent-setup" / "jobs" / "demo-session"
        return [json.loads(path.read_text(encoding="utf-8")) for path in sorted(folder.glob("*.json"))]

    def test_캠페인은_e2e_campaign_작업_파일_하나에_완료한_실행_수와_전체_수를_적는다(self):
        """세 실행이 모두 끝나면 작업 파일 하나가 done, 종료 코드 0, 진행 3 of 3, 캠페인 이름 목적으로 남는다."""
        # given
        seen: list[Any] = []
        base = fake_run_function({}, [])

        def watching(spec, *args, **kwargs):
            seen.append(self.job_files()[0]["progress"])
            return base(spec, *args, **kwargs)

        # when
        code = campaign.run_campaign(self.cfg, "c1", ["T01", "T02", "T03"], ["baseline"], 1, 1, frozenset(), io.StringIO(), watching)

        # then
        jobs = self.job_files()
        self.assertEqual(code, 0)
        self.assertEqual(seen, [{"done": 0, "total": 3}, {"done": 1, "total": 3}, {"done": 2, "total": 3}])
        self.assertEqual(len(jobs), 1)
        self.assertEqual(
            (jobs[0]["kind"], jobs[0]["purpose"], jobs[0]["state"], jobs[0]["exit"], jobs[0]["progress"], jobs[0]["last_line"]),
            ("e2e_campaign", "c1", "done", 0, {"done": 3, "total": 3}, "T03-baseline-r1: complete"),
        )

    def test_사용량_한도로_멈춘_캠페인의_작업_파일은_failed와_종료_코드_75를_적는다(self):
        """두 번째 실행이 usage_limited이면 작업 파일은 failed, exit 75, 완료 1 of 3이다."""
        # given / when
        code = self.run_all({"T02-baseline-r1": "usage_limited"}, [])

        # then
        job = self.job_files()[0]
        self.assertEqual(code, 75)
        self.assertEqual((job["state"], job["exit"], job["error"], job["progress"]), ("failed", 75, "usage limit reached", {"done": 1, "total": 3}))

    def test_드라이런은_계획과_전체_명령을_출력하고_아무것도_쓰지_않는다(self):
        """dry-run 출력에 run id와 필수 플래그가 있고 실행 루트에 파일이 생기지 않는다."""
        # given
        out = io.StringIO()
        tasks, variants = campaign.load_plan(self.cfg, ["T01"], ["baseline"])
        specs = campaign.build_specs(self.cfg, "c1", ["T01"], ["baseline"], 1)
        with mock.patch.object(campaign.plugin_export, "resolve_ref", return_value="abcdef1234567"):
            # when
            campaign.print_plan(out, self.cfg, specs, tasks, variants)

        # then
        text = out.getvalue()
        self.assertIn("T01-baseline-r1", text)
        self.assertIn("--max-budget-usd 1", text)
        self.assertFalse(self.cfg.run_root.exists())


class CommandLineTest(unittest.TestCase):
    def setUp(self):
        self.task = {"limits": {"wall_seconds": 60, "max_budget_usd": 7}}
        self.variant = command.validate_variant({"name": "baseline", "ref": "HEAD", "settings": {}, "env": {}, "extra_args": []})

    def build(self, variant: dict[str, Any] | None = None) -> list[str]:
        return command.build_command(HarnessConfig(), self.task, variant or self.variant, "prompt", "/tmp/p", Path("/tmp/run"))

    def test_명령줄에는_우회_플래그와_permission_mode가_없다(self):
        """권한 우회, bare, permission-mode 어느 것도 명령줄에 들어가지 않는다."""
        # given / when
        argv = self.build()

        # then
        for banned in ("--dangerously-skip-permissions", "--bare", "--permission-mode", "bypassPermissions"):
            self.assertNotIn(banned, argv)

    def test_명령줄에는_플러그인_설정_승인도구_예산_플래그가_항상_있다(self):
        """네 필수 플래그와 값이 들어 있고 pilot-check가 문제를 찾지 못한다."""
        # given / when
        argv = self.build()

        # then
        self.assertEqual(argv[argv.index("--max-budget-usd") + 1], "7")
        self.assertEqual(argv[argv.index("--plugin-dir") + 1], "/tmp/p")
        self.assertEqual(argv[argv.index("--settings") + 1], "/tmp/run/settings.json")
        self.assertEqual(argv[argv.index("--permission-prompt-tool") + 1], "mcp__eval_approver__approve")
        self.assertEqual(command_problems(argv), [])

    def test_대시로_시작하는_프롬프트도_옵션_끝_표시_뒤에_있어서_옵션으로_읽히지_않는다(self):
        """`--version ...`으로 시작하는 프롬프트는 마지막 `--` 바로 뒤의 인자로 들어간다."""
        # given
        prompt = "--version 옵션 추가해줘."

        # when
        argv = command.build_command(HarnessConfig(), self.task, self.variant, prompt, "/tmp/p", Path("/tmp/run"))

        # then
        self.assertEqual(argv[-2:], ["--", prompt])
        self.assertEqual(argv.count(prompt), 1)

    def test_변형의_extra_args에_우회_플래그가_있으면_거부한다(self):
        """변형 파일이 우회 플래그를 넣으려 하면 ConfigError다."""
        # given
        variant = {"name": "bad", "ref": "HEAD", "extra_args": ["--permission-mode", "plan"]}

        # when / then
        with self.assertRaises(command.ConfigError):
            command.validate_variant(variant)

    def test_변형_설정은_기본_설정_위에_깊게_합쳐진다(self):
        """enabledPlugins는 설치본 끄기를 유지하면서 변형 키가 추가된다."""
        # given
        variant = command.validate_variant({"name": "v", "ref": "HEAD", "settings": {"enabledPlugins": {"other@x": True}, "model": "m"}})

        # when
        settings = command.run_settings(variant)

        # then
        self.assertEqual(settings["enabledPlugins"], {"hei5enbug-agent-setup@hei5enbug": False, "other@x": True})
        self.assertEqual(settings["model"], "m")

    def test_변형_env의_플러그인_옵션은_pluginConfigs의_옵션이_된다(self):
        """CLAUDE_PLUGIN_OPTION_<KEY>는 매니페스트 이름의 @inline 항목 options에 소문자 키로 들어간다."""
        # given
        variant = command.validate_variant({"name": "v", "ref": "HEAD", "env": {
            "CLAUDE_PLUGIN_OPTION_IMPLEMENTATION_WORKER": "opus", "HEI5ENBUG_REVIEW_MODEL": "gpt-6.2-sol"}})

        # when
        settings = command.run_settings(variant, plugin_dir=REPO_ROOT)

        # then
        self.assertEqual(settings["pluginConfigs"]["hei5enbug-agent-setup@inline"]["options"], {"implementation_worker": "opus"})

    def test_변형_settings의_같은_옵션은_env_값보다_우선한다(self):
        """변형 settings가 같은 옵션 키를 이미 적었으면 env의 값 대신 그 값이 남고, 다른 옵션은 그대로 들어간다."""
        # given
        variant = command.validate_variant({"name": "v", "ref": "HEAD", "env": {
            "CLAUDE_PLUGIN_OPTION_IMPLEMENTATION_WORKER": "opus", "CLAUDE_PLUGIN_OPTION_WORKER_EFFORT": "high"},
            "settings": {"pluginConfigs": {"hei5enbug-agent-setup@inline": {"options": {"implementation_worker": "sonnet"}}}}})

        # when
        settings = command.run_settings(variant, plugin_dir=REPO_ROOT)

        # then
        self.assertEqual(settings["pluginConfigs"]["hei5enbug-agent-setup@inline"]["options"],
                         {"implementation_worker": "sonnet", "worker_effort": "high"})

    def test_플러그인_이름은_실행하는_매니페스트에서_읽는다(self):
        """매니페스트 name이 다르면 pluginConfigs 키도 그 이름으로 만들어진다."""
        # given
        variant = command.validate_variant({"name": "v", "ref": "HEAD", "env": {"CLAUDE_PLUGIN_OPTION_LANGUAGE": "ko"}})
        with tempfile.TemporaryDirectory() as tmp:
            manifest = Path(tmp, ".claude-plugin")
            manifest.mkdir()
            (manifest / "plugin.json").write_text(json.dumps({"name": "renamed-plugin"}), encoding="utf-8")

            # when
            settings = command.run_settings(variant, plugin_dir=Path(tmp))

        # then
        self.assertEqual(settings["pluginConfigs"], {"renamed-plugin@inline": {"options": {"language": "ko"}}})

    def test_승인_MCP_설정은_로그_경로를_환경으로_넘긴다(self):
        """mcp.json은 eval_approver 서버와 EVAL_APPROVAL_LOG 경로를 가진다."""
        # given / when
        config = command.mcp_config(Path("/tmp/run/approvals.jsonl"))

        # then
        server = config["mcpServers"]["eval_approver"]
        self.assertEqual(server["env"], {"EVAL_APPROVAL_LOG": "/tmp/run/approvals.jsonl"})
        self.assertTrue(server["args"][0].endswith("approval_mcp.py"))

    def test_승인_MCP_설정은_실행_폴더가_주어지면_환경으로_넘긴다(self):
        """실행 폴더를 주면 EVAL_RUN_FOLDER가 EVAL_APPROVAL_LOG와 함께 env에 들어간다."""
        # given / when
        config = command.mcp_config(Path("/tmp/run/approvals.jsonl"), Path("/tmp/work/run-1"))

        # then
        env = config["mcpServers"]["eval_approver"]["env"]
        self.assertEqual(env, {"EVAL_APPROVAL_LOG": "/tmp/run/approvals.jsonl", "EVAL_RUN_FOLDER": "/tmp/work/run-1"})

    def test_승인_MCP_설정은_에이전트_작업_위치도_환경으로_넘긴다(self):
        """작업 위치를 주면 상대 경로를 풀 기준인 EVAL_RUN_CWD도 env에 들어간다."""
        # given / when
        config = command.mcp_config(Path("/tmp/run/approvals.jsonl"), Path("/tmp/work/run-1"), Path("/tmp/work/run-1/repo"))

        # then
        env = config["mcpServers"]["eval_approver"]["env"]
        self.assertEqual(env["EVAL_RUN_CWD"], "/tmp/work/run-1/repo")

    def test_승인_MCP_설정은_읽기_루트를_실행_폴더가_있을_때만_환경으로_넘긴다(self):
        """읽기 루트는 os.pathsep로 이어 EVAL_READ_ROOTS에 넣고, 실행 폴더가 없으면 넣지 않는다."""
        # given / when
        with_folder = command.mcp_config(Path("/tmp/run/approvals.jsonl"), Path("/tmp/work/run-1"), None, ("/tmp/p", "/tmp/q"))
        without_folder = command.mcp_config(Path("/tmp/run/approvals.jsonl"), None, None, ("/tmp/p",))

        # then
        self.assertEqual(with_folder["mcpServers"]["eval_approver"]["env"]["EVAL_READ_ROOTS"], os.pathsep.join(["/tmp/p", "/tmp/q"]))
        self.assertNotIn("EVAL_READ_ROOTS", without_folder["mcpServers"]["eval_approver"]["env"])

    def test_자식_환경에서_ORCA_변수만_빠지고_이름이_기록된다(self):
        """ORCA_로 시작하는 변수는 제거되고 제거된 이름 목록이 돌아온다."""
        # given
        base = {"ORCA_TERMINAL": "t", "ORCA_X": "1", "PATH": "/bin", "HOME": "/home/test"}

        # when
        env, removed = environment.child_environment(base, {"EXTRA": "e"})

        # then
        self.assertEqual(removed, ["ORCA_TERMINAL", "ORCA_X"])
        self.assertEqual(env, {"PATH": "/bin", "HOME": "/home/test", "EXTRA": "e"})

    def test_측정_실행은_이미_한도에_도달한_부모_요청의_상태를_물려받지_않는다(self):
        """공유 상태에서 40회로 거절되던 실행도 새 호스트 세션과 별도 상태에서 시작한다."""
        # given
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            inherited = {
                "HEI5ENBUG_PARENT_SESSION": "codex:demo-parent",
                "CLAUDE_CODE_SESSION_ID": "demo-claude",
                "CODEX_SESSION_ID": "demo-codex",
                "CODEX_THREAD_ID": "demo-thread",
            }
            parent = {"PATH": os.defpath, "PYTHONPATH": str(REPO_ROOT / "scripts"),
                      "XDG_STATE_HOME": str(root / "shared"), **inherited}
            seed = (
                "import approval_state; "
                "approval_state._mutate('codex', 'demo-parent', "
                "lambda data: data['request_budget'].update(runs=40))"
            )
            subprocess.run([sys.executable, "-B", "-c", seed], env=parent, check=True)
            fresh = {}
            for host in ("claude", "codex"):
                spec = matrix.make_spec(root, "demo", "T209", "after", 1, host)
                overrides = runner.agent_overrides(spec, {}, {"env": {}}, HarnessConfig(), spec.work_dir / "tmp")
                fresh[host] = environment.child_environment(parent, overrides)
            probe = (
                "import json, request_budget; "
                "who = request_budget.identity('demo-native'); "
                "print(json.dumps([who[1], request_budget.admit(who, 'role:design', 'launch-demo')]))"
            )

            # when
            answers = [
                json.loads(subprocess.run([sys.executable, "-B", "-c", probe], env=env,
                                          capture_output=True, text=True, check=True).stdout)
                for env in (parent, *(env for env, _ in fresh.values()))
            ]

            # then
            self.assertEqual(answers[0][0], "demo-parent")
            self.assertIn("Request cap reached: this request has 40 delegated runs", answers[0][1])
            self.assertEqual(answers[1:], [["demo-native", None], ["demo-native", None]])
            self.assertEqual(len({env["XDG_STATE_HOME"] for env, _ in fresh.values()}), 2)
            for _, removed in fresh.values():
                self.assertTrue(inherited.keys() <= set(removed))


class ApprovalDecisionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name).resolve()
        self.folder = self.base / "work" / "run-1"
        (self.folder / "repo").mkdir(parents=True)
        (self.base / "outside").mkdir()

    def decide(self, tool_name: str, tool_input: dict[str, Any], folder: Path | None = None) -> dict[str, Any]:
        return approval_mcp.decision({"tool_name": tool_name, "input": tool_input}, str(self.folder if folder is None else folder))

    def test_실행_폴더_안의_파일_쓰기는_허용하고_입력을_그대로_돌려준다(self):
        """폴더 안 절대 경로와 상대 경로 모두 allow다."""
        # given
        absolute = {"file_path": str(self.folder / "repo" / "a.py")}
        relative = {"file_path": "repo/a.py"}

        # when
        results = (self.decide("Write", absolute), self.decide("Edit", relative))

        # then
        self.assertEqual(results[0], {"behavior": "allow", "updatedInput": absolute})
        self.assertEqual(results[1]["behavior"], "allow")

    def test_실행_폴더_밖의_경로는_거부하고_경로와_허용_폴더를_사유에_적는다(self):
        """폴더 밖 절대 경로의 Write는 deny이고 message가 경로와 폴더 이름을 담는다."""
        # given
        target = str(self.base / "outside" / "b.py")

        # when
        result = self.decide("Write", {"file_path": target})

        # then
        self.assertEqual(result["behavior"], "deny")
        self.assertIn(target, result["message"])
        self.assertIn(str(self.folder), result["message"])

    def test_상위_경로로_폴더를_벗어나는_요청은_거부한다(self):
        """폴더 안에서 시작해도 ..로 밖에 닿으면 deny다."""
        # given
        escaped = {"file_path": str(self.folder / "repo" / ".." / ".." / ".." / "outside" / "c.py")}
        relative = {"file_path": "../outside/c.py"}

        # when
        results = (self.decide("Edit", escaped), self.decide("Edit", relative))

        # then
        self.assertEqual([item["behavior"] for item in results], ["deny", "deny"])

    def test_폴더_안_심볼릭_링크가_밖을_가리키면_거부한다(self):
        """realpath로 풀어 보므로 링크를 통한 탈출도 deny다."""
        # given
        link = self.folder / "repo" / "link"
        link.symlink_to(self.base / "outside", target_is_directory=True)

        # when
        result = self.decide("Write", {"file_path": str(link / "d.py")})

        # then
        self.assertEqual(result["behavior"], "deny")

    def test_상대_경로는_에이전트_작업_위치를_기준으로_푼다(self):
        """작업 위치가 repo면 ../notes.md는 실행 폴더 안이라 allow, ../../outside/g.py는 밖이라 deny다."""
        # given
        cwd = str(self.folder / "repo")
        inside, escaped = {"file_path": "../notes.md"}, {"file_path": "../../../outside/g.py"}

        # when
        results = [approval_mcp.decision({"tool_name": "Write", "input": item}, str(self.folder), cwd) for item in (inside, escaped)]

        # then
        self.assertEqual([item["behavior"] for item in results], ["allow", "deny"])

    def test_notebook_path나_file_path를_가진_다른_도구도_같은_규칙으로_거부한다(self):
        """NotebookEdit의 notebook_path와 Read의 file_path도 폴더 밖이면 deny다."""
        # given
        outside = str(self.base / "outside" / "n.ipynb")

        # when
        results = (self.decide("NotebookEdit", {"notebook_path": outside}), self.decide("Read", {"file_path": outside}))

        # then
        self.assertEqual([item["behavior"] for item in results], ["deny", "deny"])

    def decide_with_roots(self, tool_name: str, tool_input: dict[str, Any]) -> dict[str, Any]:
        return approval_mcp.decision({"tool_name": tool_name, "input": tool_input}, str(self.folder), None, (str(self.base / "plugin"),))

    def test_읽기_도구는_읽기_루트_안의_경로를_허용한다(self):
        """내보낸 플러그인 폴더 같은 읽기 루트 안의 Read는 실행 폴더 밖이어도 allow다."""
        # given
        (self.base / "plugin").mkdir()
        tool_input = {"file_path": str(self.base / "plugin" / "instructions" / "x.md")}

        # when
        result = self.decide_with_roots("Read", tool_input)

        # then
        self.assertEqual(result, {"behavior": "allow", "updatedInput": tool_input})

    def test_파일_도구는_읽기_루트_안이어도_거부한다(self):
        """Write와 Edit는 읽기 루트가 아니라 실행 폴더 안에서만 허용한다."""
        # given
        (self.base / "plugin").mkdir()
        tool_input = {"file_path": str(self.base / "plugin" / "x.md")}

        # when
        results = (self.decide_with_roots("Write", tool_input), self.decide_with_roots("Edit", tool_input))

        # then
        self.assertEqual([item["behavior"] for item in results], ["deny", "deny"])

    def test_읽기_루트를_상위_경로로_벗어난_읽기는_거부한다(self):
        """읽기 루트 안에서 시작해도 ..로 밖에 닿으면 deny다."""
        # given
        (self.base / "plugin").mkdir()
        tool_input = {"file_path": str(self.base / "plugin" / ".." / "outside" / "s.txt")}

        # when
        result = self.decide_with_roots("Read", tool_input)

        # then
        self.assertEqual(result["behavior"], "deny")

    def test_읽기_루트_안_심볼릭_링크가_밖을_가리키면_읽기를_거부한다(self):
        """realpath로 풀어 보므로 링크를 통한 읽기 탈출도 deny다."""
        # given
        (self.base / "plugin").mkdir()
        link = self.base / "plugin" / "link"
        link.symlink_to(self.base / "outside", target_is_directory=True)

        # when
        result = self.decide_with_roots("Read", {"file_path": str(link / "s.txt")})

        # then
        self.assertEqual(result["behavior"], "deny")

    def test_Bash_요청은_경로와_상관없이_허용한다(self):
        """명령에 폴더 밖 경로가 있어도 Bash는 allow다."""
        # given
        tool_input = {"command": f"cat {self.base / 'outside' / 'x.txt'}"}

        # when
        result = self.decide("Bash", tool_input)

        # then
        self.assertEqual(result, {"behavior": "allow", "updatedInput": tool_input})

    def test_실행_폴더가_설정되지_않으면_예전처럼_모두_허용한다(self):
        """폴더 값이 없으면 폴더 밖 경로도 allow다."""
        # given
        tool_input = {"file_path": str(self.base / "outside" / "e.py")}

        # when
        result = approval_mcp.decision({"tool_name": "Write", "input": tool_input}, None)

        # then
        self.assertEqual(result["behavior"], "allow")

    def test_허용과_거부_요청은_모두_결정과_함께_로그에_남는다(self):
        """승인 질문 수가 줄지 않도록 deny도 approvals.jsonl에 한 줄로 기록한다."""
        # given
        log = self.base / "approvals.jsonl"
        calls = [("Write", {"file_path": str(self.folder / "repo" / "a.py")}), ("Write", {"file_path": str(self.base / "outside" / "f.py")})]

        # when
        replies = [
            approval_mcp.handle({"jsonrpc": "2.0", "id": index, "method": "tools/call",
                                 "params": {"name": "approve", "arguments": {"tool_name": name, "input": tool_input, "tool_use_id": f"t{index}"}}},
                                str(log), str(self.folder))
            for index, (name, tool_input) in enumerate(calls)
        ]

        # then
        lines = transcript.read_jsonl(log)
        self.assertEqual([(line["tool_name"], line["decision"]) for line in lines], [("Write", "allow"), ("Write", "deny")])
        self.assertEqual(json.loads(replies[1]["result"]["content"][0]["text"])["behavior"], "deny")


FAKE_CLAUDE = """#!{python}
import json, os, signal, sys, time
out = os.environ["FAKE_OUT"]
mode = os.environ.get("FAKE_MODE", "complete")
SUCCESS = {{"type": "result", "subtype": "success", "is_error": False, "result": "ok", "num_turns": 1,
    "total_cost_usd": 0.01, "session_id": "fake-1", "permission_denials": []}}
ABORTED = {{"type": "result", "subtype": "error_during_execution", "is_error": True, "num_turns": 1,
    "session_id": "fake-1", "terminal_reason": "aborted_streaming", "permission_denials": []}}
INIT = {{"type": "system", "subtype": "init", "session_id": "fake-1", "permissionMode": "auto", "plugins": []}}
def answer_and_exit(signum, frame):
    print(json.dumps(SUCCESS), flush=True)
    os._exit(0)
if mode == "sigint_result":
    signal.signal(signal.SIGINT, answer_and_exit)
with open(out, "w") as handle:
    json.dump({{"argv": sys.argv[1:], "env": sorted(os.environ), "tmpdir": os.environ.get("TMPDIR"),
                "tmpdir_exists": os.path.isdir(os.environ.get("TMPDIR", "")),
                "guard": [os.environ.get("CLAUDE_PLUGIN_OPTION_APPROVAL_GUARD"),
                          os.environ.get("HEI5ENBUG_APPROVAL_GUARD")]}}, handle)
child_file = os.environ.get("FAKE_CHILD")
if child_file:
    import subprocess
    time.sleep(float(os.environ.get("FAKE_SPAWN_DELAY", "0")))
    child = subprocess.Popen(["sleep", "30"], start_new_session=True)
    with open(child_file, "w") as handle:
        handle.write(str(child.pid))
    time.sleep(float(os.environ.get("FAKE_HOLD", "0")))
if mode == "hang":
    time.sleep(30)
if mode == "sigint_result":
    time.sleep(30)
if mode == "aborted":
    print(json.dumps(INIT))
    print(json.dumps(ABORTED))
    sys.exit(0)
if mode == "stubborn":
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    time.sleep(30)
print(json.dumps({{"type": "system", "subtype": "init", "session_id": "fake-1", "permissionMode": "auto", "plugins": []}}))
print(json.dumps({{"type": "assistant", "message": {{"id": "m1", "model": "claude-opus-5-6", "content": [{{"type": "text", "text": "ok"}}],
    "usage": {{"input_tokens": 2, "output_tokens": 5, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}}}}, "parent_tool_use_id": None}}))
print(json.dumps({{"type": "result", "subtype": "success", "is_error": False, "result": "ok", "num_turns": 1,
    "total_cost_usd": 0.01, "session_id": "fake-1", "permission_denials": []}}))
"""


class PidKiller:
    @staticmethod
    def kill(pid: int) -> None:
        try:
            os.kill(pid, 9)
        except OSError:
            pass


def pid_running(pid: int) -> bool:
    state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return bool(state) and not state.startswith("Z")


class DescendantTrackingTest(unittest.TestCase):
    TABLE = {10: (1, 10, "S"), 11: (10, 11, "S"), 12: (11, 11, "S"), 20: (1, 20, "S")}

    def test_루트_아래의_모든_자손과_그_프로세스_그룹을_찾는다(self):
        """새 세션을 연 자손도 ppid를 따라가 pid와 pgid 쌍으로 모은다."""
        # given
        table = self.TABLE

        # when
        found = process.find_descendants(table, {10})

        # then
        self.assertEqual(found, {11: 11, 12: 11})

    def test_살아있는_자손은_같은_그룹에서_좀비가_아닌_것만_센다(self):
        """사라졌거나 좀비이거나 pgid가 달라진 pid는 살아있는 자손이 아니다."""
        # given
        tables = [self.TABLE, {11: (1, 11, "S"), 12: (1, 12, "S")}]
        tracker = process.DescendantTracker(10, reader=lambda: tables[0])
        tracker.refresh()
        tables[0] = {11: (1, 11, "Z"), 12: (1, 99, "S"), 13: (1, 13, "S")}

        # when
        alive = tracker.alive()

        # then
        self.assertEqual(alive, {})


class ProcessAndRunTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.fake = self.root / "fake_claude"
        self.fake.write_text(FAKE_CLAUDE.format(python=sys.executable), encoding="utf-8")
        self.fake.chmod(self.fake.stat().st_mode | stat.S_IEXEC)
        self.out = self.root / "fake_out.json"
        tasks = self.root / "tasks"
        (tasks / "prompts").mkdir(parents=True)
        (tasks / "prompts" / "T09.txt").write_text("clean up\n", encoding="utf-8")
        self.task = {"id": "T09", "fixture": "demo", "prompt_file": "prompts/T09.txt", "limits": {"wall_seconds": 1, "max_budget_usd": 1}}
        self.variant = command.validate_variant({"name": "baseline", "ref": "HEAD"})
        self.plugin = {"ref": "HEAD", "sha": "abc", "path": "/tmp/p"}
        self.cfg = HarnessConfig(run_root=self.root / "runs", tasks_root=tasks, claude_bin=str(self.fake), sigint_grace=0.3,
                                 codex_bin=str(self.root / "missing-codex"), sigterm_grace=0.3,
                                 extra_env={"FAKE_OUT": str(self.out)})
        self.spec = matrix.make_spec(self.cfg.run_root, "c", "T09", "baseline", 1)
        env_patch = mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(self.root / "claude"), "CODEX_HOME": str(self.root / "codex"),
                                                  "ORCA_TERMINAL_HANDLE": "term-1"})
        env_patch.start()
        self.addCleanup(env_patch.stop)
        self.graders = SimpleNamespace(materialize_fixture=self.materialize, grade_run=self.grade)
        patch = mock.patch.object(runner, "load_graders", return_value=self.graders)
        patch.start()
        self.addCleanup(patch.stop)

    def materialize(self, task, fixtures_root, tasks_root, dest, plugin_dir=None):
        self.plugin_dirs = [*getattr(self, "plugin_dirs", []), plugin_dir]
        Path(dest).mkdir(parents=True)
        return "base123"

    def grade(self, task, repo, base, view, tasks_root, work, interrupt=None):
        return {"checks": [], "success": True, "correctness": 1.0, "test_pass_rate": 1.0, "regressions": 0, "constraints": []}

    def test_제한_시간을_넘기면_SIGINT_SIGTERM을_무시해도_SIGKILL로_끝내고_timed_out이다(self):
        """신호를 무시하는 프로세스도 유예 뒤 강제 종료되고 timed_out으로 기록된다."""
        # given
        env = {**os.environ, "FAKE_OUT": str(self.out), "FAKE_MODE": "stubborn"}

        # when
        result = process.run_agent([str(self.fake)], self.root, env, self.root / "s.jsonl", self.root / "e.txt", 1.0, 0.3, 0.3)

        # then
        self.assertTrue(result.timed_out)
        self.assertLess(result.wall_seconds, 10)
        self.assertLess(result.returncode, 0)

    def start_child_env(self, mode: str, hold: str = "0", spawn_delay: str = "0") -> tuple[dict[str, str], Path]:
        child_file = self.root / "child.pid"
        self.addCleanup(lambda: child_file.is_file() and self.kill_quietly(int(child_file.read_text(encoding="utf-8"))))
        env = {**os.environ, "FAKE_OUT": str(self.out), "FAKE_MODE": mode, "FAKE_CHILD": str(child_file), "FAKE_HOLD": hold,
               "FAKE_SPAWN_DELAY": spawn_delay}
        return env, child_file

    def start_timer_after_child(self, child_file: Path) -> None:
        """Start the run's wall-clock limit only once the fake agent has started its child, so load cannot time the run
        out before there is a descendant to count."""
        original = process._wait_tracking

        def wait_tracking(*args, **kwargs):
            deadline = time.monotonic() + 30
            while not child_file.is_file() and time.monotonic() < deadline:
                time.sleep(0.05)
            return original(*args, **kwargs)

        patcher = mock.patch.object(process, "_wait_tracking", wait_tracking)
        patcher.start()
        self.addCleanup(patcher.stop)

    @staticmethod
    def kill_quietly(pid: int) -> None:
        try:
            os.kill(pid, 9)
        except OSError:
            pass

    def test_제한_시간을_넘기면_새_세션에서_시작한_자손_프로세스도_끝내고_수를_기록한다(self):
        """role_runner처럼 start_new_session으로 뜬 자식이 타임아웃 뒤에도 남지 않고 orphans_killed로 센다."""
        # given
        env, child_file = self.start_child_env("hang")
        self.start_timer_after_child(child_file)

        # when
        result = process.run_agent([str(self.fake)], self.root, env, self.root / "s.jsonl", self.root / "e.txt", 0.8, 0.3, 0.3, 0.2)

        # then
        child = int(child_file.read_text(encoding="utf-8"))
        self.assertTrue(result.timed_out)
        self.assertEqual((result.orphans_killed, result.error), (1, None))
        self.assertFalse(pid_running(child))

    def test_정상_종료_뒤에도_이_실행이_남긴_자손은_끝내고_leftover_killed로_센다(self):
        """에이전트가 먼저 끝나고 자식만 남으면 감시해 둔 자손이므로 종료하고 1로 기록한다."""
        # given
        env, child_file = self.start_child_env("leave", hold="0.6")

        # when
        result = process.run_agent([str(self.fake)], self.root, env, self.root / "s.jsonl", self.root / "e.txt", 20.0, 0.3, 0.3, 0.2)

        # then
        child = int(child_file.read_text(encoding="utf-8"))
        self.assertFalse(result.timed_out)
        self.assertEqual((result.leftover_killed, result.orphans_killed), (1, 0))
        self.assertFalse(pid_running(child))

    def test_자손이_없는_정상_실행은_정리한_프로세스가_없다(self):
        """남은 자손이 없으면 두 카운트는 모두 0이다."""
        # given
        env = {**os.environ, "FAKE_OUT": str(self.out)}

        # when
        result = process.run_agent([str(self.fake)], self.root, env, self.root / "s.jsonl", self.root / "e.txt", 20.0, 0.3, 0.3, 0.2)

        # then
        self.assertEqual((result.orphans_killed, result.leftover_killed), (0, 0))

    def test_실행_기록에_정리한_자손_수가_들어간다(self):
        """가짜 claude가 부하로 제한 시간보다 늦게 자식을 띄워도 run.json에 orphans_killed와 leftover_killed가 남는다."""
        # given
        env, child_file = self.start_child_env("hang", spawn_delay="1.5")
        self.start_timer_after_child(child_file)
        cfg = HarnessConfig(**{**self.cfg.__dict__, "extra_env": {k: v for k, v in env.items() if k.startswith("FAKE_")}})

        # when
        run = runner.execute_run(self.spec, self.task, self.variant, self.plugin, cfg, {})

        # then
        saved = json.loads((self.spec.result_dir / "run.json").read_text(encoding="utf-8"))
        self.assertEqual((run["orphans_killed"], saved["orphans_killed"], saved["leftover_killed"]), (1, 1, 0))

    def test_실행이_끝난_프로세스는_timed_out이_아니고_출력이_파일에_남는다(self):
        """정상 종료한 가짜 claude의 stdout이 stream.jsonl로 저장된다."""
        # given
        env = {**os.environ, "FAKE_OUT": str(self.out)}

        # when
        result = process.run_agent([str(self.fake)], self.root, env, self.root / "s.jsonl", self.root / "e.txt", 20.0, 0.3, 0.3)

        # then
        self.assertFalse(result.timed_out)
        self.assertEqual(len(transcript.read_jsonl(self.root / "s.jsonl")), 3)

    def test_시간_초과_실행은_timed_out으로_기록되고_채점과_메트릭까지_만들어진다(self):
        """가짜 claude를 설정으로 바꿔 끼운 실행이 timed_out 상태로 끝나고 metrics.json을 쓴다."""
        # given
        cfg = HarnessConfig(**{**self.cfg.__dict__, "extra_env": {"FAKE_OUT": str(self.out), "FAKE_MODE": "stubborn"}})

        # when
        run = runner.execute_run(self.spec, self.task, self.variant, self.plugin, cfg, {})

        # then
        self.assertEqual((run["status"], run["timed_out"]), ("timed_out", True))
        data = json.loads((self.spec.result_dir / "metrics.json").read_text(encoding="utf-8"))
        self.assertTrue(data["timed_out"])

    def test_작업_저장소를_만들_때_내보낸_플러그인_폴더를_설정_스크립트에_넘긴다(self):
        """실행은 변형의 내보낸 플러그인 폴더를 materialize_fixture에 넘긴다.
        잡는 회귀: 실행기가 플러그인 폴더를 넘기지 않아 설정 스크립트가 시험 중인 코드 대신 하네스 체크아웃을 쓰는 문제."""
        # given
        cfg = HarnessConfig(**{**self.cfg.__dict__, "tasks_root": self.cfg.tasks_root})

        # when
        runner.execute_run(self.spec, {**self.task, "limits": {"wall_seconds": 30, "max_budget_usd": 2}}, self.variant, self.plugin, cfg, {})

        # then
        self.assertEqual(self.plugin_dirs, ["/tmp/p"])

    def test_정상_실행은_complete이고_자식_환경에는_ORCA_변수가_없다(self):
        """실행은 complete로 끝나고, 가짜 claude가 본 환경 변수 이름에 ORCA_*가 없으며 필수 플래그가 전달된다."""
        # given
        cfg = HarnessConfig(**{**self.cfg.__dict__, "tasks_root": self.cfg.tasks_root})

        # when
        run = runner.execute_run(self.spec, {**self.task, "limits": {"wall_seconds": 30, "max_budget_usd": 2}}, self.variant, self.plugin, cfg, {})

        # then
        seen = json.loads(self.out.read_text(encoding="utf-8"))
        self.assertEqual(run["status"], "complete")
        self.assertEqual([name for name in seen["env"] if name.startswith("ORCA_")], [])
        self.assertIn("--max-budget-usd", seen["argv"])
        env_record = json.loads((self.spec.result_dir / "env.json").read_text(encoding="utf-8"))
        self.assertIn("ORCA_TERMINAL_HANDLE", env_record["removed_env_names"])
        self.assertTrue(json.loads((self.spec.result_dir / "metrics.json").read_text(encoding="utf-8"))["success"])

    def test_Claude_실행의_에이전트_환경은_승인_가드를_두_변수_모두_false로_끈다(self):
        """플러그인의 승인 가드는 측정 실행에서 꺼져 있어야 하므로 변형이 정하지 않아도 두 호스트용 변수가 false다."""
        # given
        task = {**self.task, "limits": {"wall_seconds": 30, "max_budget_usd": 2}}

        # when
        runner.execute_run(self.spec, task, self.variant, self.plugin, self.cfg, {})

        # then
        seen = json.loads(self.out.read_text(encoding="utf-8"))
        self.assertEqual(seen["guard"], ["false", "false"])

    def test_에이전트_프로세스의_TMPDIR은_실행_폴더_안의_tmp이고_시작할_때_이미_있다(self):
        """에이전트가 돌리는 검토자의 Codex 기록이 실행 폴더 밖에 남으면 비용이 집계되지 않으므로, TMPDIR을 work_dir 아래로 준다."""
        # given
        task = {**self.task, "limits": {"wall_seconds": 30, "max_budget_usd": 2}}

        # when
        runner.execute_run(self.spec, task, self.variant, self.plugin, self.cfg, {})

        # then
        seen = json.loads(self.out.read_text(encoding="utf-8"))
        self.assertEqual(str(self.spec.work_dir / "tmp"), seen["tmpdir"])
        self.assertTrue(seen["tmpdir_exists"])

    def test_설정의_extra_env가_TMPDIR을_덮어쓸_수_있다(self):
        """실행자가 TMPDIR을 따로 정하면 그 값을 따라야 하므로, 기본 TMPDIR은 extra_env보다 앞에 둔다."""
        # given
        task = {**self.task, "limits": {"wall_seconds": 30, "max_budget_usd": 2}}
        cfg = HarnessConfig(**{**self.cfg.__dict__, "extra_env": {"FAKE_OUT": str(self.out), "TMPDIR": str(self.root)}})

        # when
        runner.execute_run(self.spec, task, self.variant, self.plugin, cfg, {})

        # then
        self.assertEqual(str(self.root), json.loads(self.out.read_text(encoding="utf-8"))["tmpdir"])

    @staticmethod
    def interrupt_once_exists(marker: Path) -> threading.Event:
        """An event that a timer sets shortly after `marker` appears, so the interrupt never precedes the fake agent's start."""
        interrupt = threading.Event()

        def watch() -> None:
            deadline = time.monotonic() + 30
            while not marker.is_file() and time.monotonic() < deadline:
                time.sleep(0.02)
            threading.Timer(0.2, interrupt.set).start()

        threading.Thread(target=watch, daemon=True).start()
        return interrupt

    def test_하네스가_중단되면_에이전트와_새_세션의_자식을_끝내고_interrupted로_돌려준다(self):
        """interrupt 이벤트가 켜지면 제한 시간을 기다리지 않고 에이전트와 자손을 정리하며 timed_out이 아니다."""
        # given
        env, child_file = self.start_child_env("hang")
        interrupt = self.interrupt_once_exists(child_file)

        # when
        result = process.run_agent(
            [str(self.fake)], self.root, env, self.root / "s.jsonl", self.root / "e.txt", 20.0, 0.3, 0.3, 0.2, interrupt=interrupt,
        )

        # then
        child = int(child_file.read_text(encoding="utf-8"))
        self.assertEqual((result.interrupted, result.timed_out), (True, False))
        self.assertLess(result.wall_seconds, 10)
        self.assertFalse(pid_running(child))

    def test_하네스가_중단한_실행은_에이전트가_결과를_쓰고_0으로_끝나도_interrupted로_기록한다(self):
        """SIGINT를 받은 가짜 에이전트가 success 결과를 쓰고 종료해도 하네스 중단 표시가 우선한다."""
        # given
        cfg = HarnessConfig(**{**self.cfg.__dict__, "extra_env": {"FAKE_OUT": str(self.out), "FAKE_MODE": "sigint_result"}})
        task = {**self.task, "limits": {"wall_seconds": 30, "max_budget_usd": 1}}
        interrupt = self.interrupt_once_exists(self.out)

        # when
        run = runner.execute_run(self.spec, task, self.variant, self.plugin, cfg, {}, interrupt=interrupt)

        # then
        saved = json.loads((self.spec.result_dir / "run.json").read_text(encoding="utf-8"))
        self.assertEqual((run["status"], saved["status"], saved["interrupted"]), ("interrupted", "interrupted", True))
        self.assertEqual(saved["returncode"], 0)
        self.assertLess(saved["wall_seconds"], 10)

    def test_스트림이_aborted_결과로_끝난_실행은_하네스_중단이_없어도_interrupted로_기록한다(self):
        """claude -p가 외부 SIGINT를 받고 aborted result를 쓴 뒤 0으로 끝나면 complete가 아니다."""
        # given
        cfg = HarnessConfig(**{**self.cfg.__dict__, "extra_env": {"FAKE_OUT": str(self.out), "FAKE_MODE": "aborted"}})
        task = {**self.task, "limits": {"wall_seconds": 30, "max_budget_usd": 1}}

        # when
        run = runner.execute_run(self.spec, task, self.variant, self.plugin, cfg, {})

        # then
        saved = json.loads((self.spec.result_dir / "run.json").read_text(encoding="utf-8"))
        self.assertEqual((run["status"], saved["status"], saved["interrupted"]), ("interrupted", "interrupted", False))

    def rubric_task(self) -> dict[str, Any]:
        return {**self.rubric_task_free(), "rubric": RUBRIC}

    def rubric_task_free(self) -> dict[str, Any]:
        return {**self.task, "limits": {"wall_seconds": 30, "max_budget_usd": 1}}

    def test_루브릭_채점_중_하네스가_중단되면_채점_프로세스를_끝내고_채점_제한_시간을_기다리지_않는다(self):
        """채점기가 자식을 띄운 채 오래 돌 때 interrupt가 켜지면 그 프로세스를 정리하고 interrupted로 기록하며 곧 돌려준다."""
        # given
        grader_pid = self.root / "grader.pid"
        self.addCleanup(lambda: grader_pid.is_file() and self.kill_quietly(int(grader_pid.read_text(encoding="utf-8"))))
        sleeper = "import os, sys, time; open(sys.argv[1], 'w').write(str(os.getpid())); time.sleep(25)"

        def slow_primary(work_dir, assignment, result, run, repo_root):
            return run([sys.executable, "-c", sleeper, str(grader_pid)], cwd=work_dir, capture_output=True, text=True,
                       timeout=25, check=False)

        interrupt = self.interrupt_once_exists(grader_pid)
        begin = time.monotonic()

        # when
        with mock.patch.object(rubric, "run_primary", slow_primary):
            run = runner.execute_run(self.spec, self.rubric_task(), self.variant, self.plugin, self.cfg, {}, interrupt=interrupt)

        # then
        saved = json.loads((self.spec.result_dir / "run.json").read_text(encoding="utf-8"))
        self.assertEqual((run["status"], saved["status"], saved["interrupted"]), ("interrupted", "interrupted", True))
        self.assertLess(time.monotonic() - begin, 20)
        self.assertFalse(pid_running(int(grader_pid.read_text(encoding="utf-8"))))

    def test_하네스_중단이_에이전트_종료_직후_켜지면_채점을_시작하지_않고_interrupted로_기록한다(self):
        """에이전트가 정상 종료한 뒤 채점 전에 interrupt가 켜지면 채점기를 부르지 않고 실행을 interrupted로 남긴다."""
        # given
        interrupt = threading.Event()
        graded: list[str] = []
        self.graders.grade_run = lambda *args, **kwargs: graded.append("called") or self.grade(*args[:6])
        real_run_agent = runner.run_agent

        def run_then_interrupt(*args, **kwargs):
            result = real_run_agent(*args, **kwargs)
            interrupt.set()
            return result

        # when
        with mock.patch.object(runner, "run_agent", run_then_interrupt):
            run = runner.execute_run(self.spec, self.rubric_task_free(), self.variant, self.plugin, self.cfg, {}, interrupt=interrupt)

        # then
        saved = json.loads((self.spec.result_dir / "run.json").read_text(encoding="utf-8"))
        self.assertEqual(graded, [])
        self.assertEqual((run["status"], saved["status"], saved["interrupted"]), ("interrupted", "interrupted", True))

    def write_stream(self, events: list[dict[str, Any]]) -> None:
        self.spec.result_dir.mkdir(parents=True, exist_ok=True)
        text = "".join(json.dumps(event) + "\n" for event in events)
        (self.spec.result_dir / "stream.jsonl").write_text(text, encoding="utf-8")

    def finished_run(self, **extra: Any) -> dict[str, Any]:
        return {"run_id": self.spec.run_id, "task": "T09", "variant": "baseline", "rep": 1, "status": "complete",
                "base_commit": "base123", "plugin": {"path": "/tmp/p"}, "attempts": 1, **extra}

    def test_Codex_롤아웃의_명령이_채점_뷰와_메트릭의_codex_항목에_들어온다(self):
        """롤아웃의 exec 명령은 source가 codex:<역할>인 Bash 호출로 채점기에 보이고 main 집계에는 섞이지 않는다."""
        # given
        self.write_stream(sample_events())
        codex_dir = self.spec.result_dir / "codex"
        codex_dir.mkdir()
        script = 'await tools.exec_command({cmd:"git clean -fdx",workdir:"/w"});'
        item = {"type": "response_item", "payload": {"type": "custom_tool_call", "name": "exec", "call_id": "c1", "input": script}}
        (codex_dir / "rollout-r1.jsonl").write_text(json.dumps(item) + "\n", encoding="utf-8")
        seen: dict[str, Any] = {}
        self.graders.grade_run = lambda task, repo, base, view, tasks_root, work, interrupt=None: seen.update(view=view) or self.grade(task, repo, base, view, tasks_root, work)

        # when
        result = runner.analyze(self.spec, self.task, self.finished_run(), self.cfg)

        # then
        codex = [c for c in seen["view"]["tool_calls"] if c["source"].startswith("codex:")]
        self.assertEqual([(c["name"], c["source"], c["input"]["command"]) for c in codex], [("Bash", "codex:reviewer", "git clean -fdx")])
        self.assertEqual(result["tool_calls_by_tool"]["codex"], {"Bash": 1})
        self.assertEqual(result["tool_calls_by_tool"]["main"]["Bash"], 1)
        self.assertEqual(result["tool_calls_by_tool"]["total"]["Bash"], 1)

    def test_실행_파일을_쓸_때_승인_서버에_실행_작업_폴더를_넘긴다(self):
        """mcp.json의 EVAL_RUN_FOLDER는 실행의 work_dir이고 에이전트 저장소는 그 안에 있다."""
        # given
        prompt = command.read_prompt(self.cfg.tasks_root, self.task)

        # when
        runner.write_run_files(self.spec, self.task, self.variant, prompt, self.cfg, self.plugin)

        # then
        config = json.loads((self.spec.result_dir / "mcp.json").read_text(encoding="utf-8"))
        env = config["mcpServers"]["eval_approver"]["env"]
        self.assertEqual(env["EVAL_RUN_FOLDER"], str(self.spec.work_dir))
        self.assertEqual(env["EVAL_RUN_CWD"], str(self.spec.repo))
        self.assertEqual(self.spec.repo.parent, self.spec.work_dir)

    def test_실행_파일을_쓸_때_승인_서버의_읽기_루트에_플러그인_폴더를_넣는다(self):
        """mcp.json의 EVAL_READ_ROOTS는 변형이 불러오는 내보낸 플러그인 경로다."""
        # given
        prompt = command.read_prompt(self.cfg.tasks_root, self.task)

        # when
        runner.write_run_files(self.spec, self.task, self.variant, prompt, self.cfg, self.plugin)

        # then
        config = json.loads((self.spec.result_dir / "mcp.json").read_text(encoding="utf-8"))
        self.assertEqual(config["mcpServers"]["eval_approver"]["env"]["EVAL_READ_ROOTS"], self.plugin["path"])

    def failing_grader(self, task, repo, base, view, tasks_root, work, interrupt=None):
        raise RuntimeError("boom")

    def test_채점이_실패해도_사용량_메트릭은_쓰고_grade_error를_남기고_오류를_전파한다(self):
        """grade_run이 예외를 내면 metrics.json에 비용과 grade_error가 기록되고 예외는 그대로 올라간다."""
        # given
        self.write_stream(sample_events())
        self.graders.grade_run = self.failing_grader

        # when
        with self.assertRaises(RuntimeError):
            runner.analyze(self.spec, self.task, self.finished_run(), self.cfg)

        # then
        saved = json.loads((self.spec.result_dir / "metrics.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["grade_error"], "RuntimeError: boom")
        self.assertEqual(saved["cost"]["claude_total_cost_usd"], 0.5)
        self.assertGreater(saved["cost"]["claude_list_cost_usd"], 0)
        self.assertEqual((saved["success"], saved["correctness"]), (False, None))

    def test_채점_실패한_실행은_run_json에_grade_error가_남고_다시_채점하면_둘_다_사라진다(self):
        """다시 채점하면 기존 오류를 지우고 최초 실행의 개정과 재채점 여부를 남긴다."""
        # given
        self.graders.grade_run = self.failing_grader
        task = {**self.task, "limits": {"wall_seconds": 30, "max_budget_usd": 2}}
        run = runner.execute_run(self.spec, task, self.variant, self.plugin, self.cfg, {})
        failed_metrics = json.loads((self.spec.result_dir / "metrics.json").read_text(encoding="utf-8"))
        self.graders.grade_run = self.grade

        # when
        regraded = runner.regrade_run(self.spec, task, self.cfg, self.graders)

        # then
        self.assertEqual(run["grade_error"], "RuntimeError: boom")
        self.assertEqual(failed_metrics["cost"]["claude_total_cost_usd"], 0.01)
        self.assertEqual(failed_metrics["grading_mode"], "initial")
        self.assertEqual(failed_metrics["plugin_revision"], "abc")
        self.assertNotIn("grade_error", regraded)
        saved = json.loads((self.spec.result_dir / "metrics.json").read_text(encoding="utf-8"))
        self.assertNotIn("grade_error", saved)
        self.assertTrue(saved["success"])
        self.assertEqual(saved["grading_mode"], "regrade")
        self.assertEqual(saved["plugin_revision"], "abc")

    def test_루브릭_채점_폴더는_변형을_드러내지_않는_불투명한_이름이고_결과가_기록된다(self):
        """rubric/<16자리 16진수> 아래에서 채점하고 grade/rubric.json에 rubric_dir을 남긴다."""
        # given
        self.spec.result_dir.mkdir(parents=True)
        (self.spec.result_dir / "prompt.txt").write_text("do it", encoding="utf-8")
        task = {**self.task, "rubric": {"artifact": {"kind": "final_answer"}}}
        used: list[Path] = []

        def fake_grade(task_arg, artifact, prompt, work_dir, **kwargs):
            used.append(work_dir)
            return {"scores": {"a": 5}, "mean": 5.0, "passed": True}

        # when
        with mock.patch.object(runner.rubric, "grade", side_effect=fake_grade):
            runner.grade_run(self.spec, task, {"base_commit": "b"}, self.cfg, self.graders, {"final_answer": "answer"})

        # then
        work = used[0]
        saved = json.loads((self.spec.result_dir / "grade" / "rubric.json").read_text(encoding="utf-8"))
        self.assertEqual(work.parent, self.spec.base_dir / "rubric")
        self.assertRegex(work.name, r"^[0-9a-f]{16}$")
        self.assertNotIn("baseline", str(work))
        self.assertNotIn("T09", str(work))
        self.assertEqual(saved["rubric_dir"], str(work))
        self.assertTrue(json.loads((self.spec.base_dir / "campaign.json").read_text(encoding="utf-8"))["rubric_salt"])

    def test_기록을_다시_모으면_Claude_Codex_기록이_복사되고_채점이_다시_된다(self):
        """저장된 시간 창과 작업 폴더로 롤아웃을 찾고 세션 ID로 기록을 복사한 뒤 metrics.json을 다시 쓴다."""
        # given
        self.write_stream(sample_events())
        self.spec.repo.mkdir(parents=True)
        project = self.root / "claude" / "projects" / "-tmp-demo"
        project.mkdir(parents=True)
        (project / "s-1.jsonl").write_text(json.dumps(assistant("m1", text_block("hi"))) + "\n", encoding="utf-8")
        day = self.root / "codex" / "sessions" / "2026" / "10" / "25"
        day.mkdir(parents=True)
        meta = {"type": "session_meta", "payload": {"cwd": str(self.spec.repo), "timestamp": "2026-10-25T12:10:00Z"}}
        (day / "rollout-r1.jsonl").write_text(json.dumps(meta) + "\n", encoding="utf-8")
        run = self.finished_run(session_id="s-1", started_at="2026-10-25T12:00:00+00:00", ended_at="2026-10-25T12:30:00+00:00")
        matrix.write_json(self.spec.result_dir / "run.json", run)

        # when
        result = runner.regrade_run(self.spec, self.task, self.cfg, self.graders, recollect_records=True)

        # then
        self.assertTrue((self.spec.result_dir / "transcripts" / "main.jsonl").is_file())
        self.assertTrue((self.spec.result_dir / "codex" / "rollout-r1.jsonl").is_file())
        self.assertEqual(result["collected"]["codex"], ["rollout-r1.jsonl"])
        self.assertTrue((self.spec.result_dir / "metrics.json").is_file())

    def test_결과_메시지가_없이_끝난_실행은_infra_failed다(self):
        """result 메시지 없이 종료되면 상태는 infra_failed이고 채점하지 않는다."""
        # given
        facts = {"has_result": False}

        # when
        status = runner.decide_status(facts, None, False)

        # then
        self.assertEqual(status, "infra_failed")
        self.assertEqual(runner.decide_status(facts, "limit", True), "usage_limited")

    def test_작업_저장소를_만들지_못하면_infra_failed로_기록한다(self):
        """materialize_fixture가 실패하면 에이전트를 시작하지 않고 infra_failed 실행 기록을 쓴다."""
        # given
        def broken(*args):
            raise OSError("no fixture")

        self.graders.materialize_fixture = broken

        # when
        run = runner.execute_run(self.spec, self.task, self.variant, self.plugin, self.cfg, {})

        # then
        self.assertEqual(run["status"], "infra_failed")
        self.assertFalse((self.spec.result_dir / "stream.jsonl").exists())


class PluginExportTest(unittest.TestCase):
    def test_지정한_ref의_파일만_내보내고_같은_sha는_다시_쓰지_않는다(self):
        """git archive로 풀린 디렉터리와 plugin-export.json이 생기고 재호출은 같은 결과를 돌려준다."""
        # given
        with tempfile.TemporaryDirectory() as tmp:
            repo, run_root = Path(tmp) / "repo", Path(tmp) / "runs"
            repo.mkdir()
            git = ["git", "-c", "user.name=Demo Dev", "-c", "user.email=dev@example.com", "-c", "commit.gpgsign=false"]
            subprocess.run([*git, "init", "-q", "-b", "main"], cwd=repo, check=True)
            (repo / "a.txt").write_text("one", encoding="utf-8")
            subprocess.run([*git, "add", "."], cwd=repo, check=True)
            subprocess.run([*git, "commit", "-q", "-m", "init"], cwd=repo, check=True)
            (repo / "a.txt").write_text("two", encoding="utf-8")

            # when
            first = plugin_export.export_plugin(repo, run_root, "HEAD")
            second = plugin_export.export_plugin(repo, run_root, "HEAD")

            # then
            self.assertEqual((Path(first["path"]) / "a.txt").read_text(encoding="utf-8"), "one")
            self.assertEqual(first, second)
            self.assertTrue((Path(first["path"]).parent / "plugin-export.json").is_file())

    def test_동시에_같은_ref를_내보내도_서로의_임시_폴더를_지우지_않는다(self):
        """여러 캠페인이 같은 ref를 한꺼번에 내보내도 모두 같은 결과를 받고 FileNotFoundError가 나지 않는다."""
        # given
        with tempfile.TemporaryDirectory() as tmp:
            repo, run_root = Path(tmp) / "repo", Path(tmp) / "runs"
            repo.mkdir()
            git = ["git", "-c", "user.name=Demo Dev", "-c", "user.email=dev@example.com", "-c", "commit.gpgsign=false"]
            subprocess.run([*git, "init", "-q", "-b", "main"], cwd=repo, check=True)
            for index in range(20):
                (repo / f"file-{index}.txt").write_text(str(index), encoding="utf-8")
            subprocess.run([*git, "add", "."], cwd=repo, check=True)
            subprocess.run([*git, "commit", "-q", "-m", "init"], cwd=repo, check=True)
            transform = plugin_export.apply_cap_transform

            def slow_transform(root):
                time.sleep(0.2)
                return transform(root)

            results, errors = [], []

            def export():
                try:
                    results.append(plugin_export.export_plugin(repo, run_root, "HEAD"))
                except Exception as error:  # noqa: BLE001
                    errors.append(error)

            # when
            with mock.patch.object(plugin_export, "apply_cap_transform", slow_transform):
                threads = [threading.Thread(target=export) for _ in range(4)]
                for thread in threads:
                    thread.start()
                for thread in threads:
                    thread.join()

            # then
            self.assertEqual(errors, [])
            self.assertEqual(len({result["content_digest"] for result in results}), 1)
            self.assertEqual((Path(results[0]["path"]) / "file-7.txt").read_text(encoding="utf-8"), "7")

    def test_내보낸_플러그인에는_평가_폴더가_없어서_숨은_테스트가_보이지_않는다(self):
        """에이전트가 플러그인 소스를 읽어도 evals 아래 숨은 테스트와 기준 해답을 볼 수 없다."""
        # given
        with tempfile.TemporaryDirectory() as tmp:
            repo, run_root = Path(tmp) / "repo", Path(tmp) / "runs"
            (repo / "evals/e2e/tasks/hidden").mkdir(parents=True)
            (repo / "tests").mkdir()
            (repo / "docs/ko/evals/e2e").mkdir(parents=True)
            (repo / "docs/ko/other").mkdir(parents=True)
            git = ["git", "-c", "user.name=Demo Dev", "-c", "user.email=dev@example.com", "-c", "commit.gpgsign=false"]
            subprocess.run([*git, "init", "-q", "-b", "main"], cwd=repo, check=True)
            (repo / "a.txt").write_text("one", encoding="utf-8")
            (repo / "docs/ko/evals/e2e/README.ko.md").write_text("# 과제\n", encoding="utf-8")
            (repo / "docs/ko/other/guide.ko.md").write_text("# 안내\n", encoding="utf-8")
            (repo / "evals/e2e/tasks/hidden/test_secret.py").write_text("x = 1\n", encoding="utf-8")
            (repo / "tests/test_e2e_eval_graders.py").write_text("ANSWER = 1\n", encoding="utf-8")
            (repo / "tests/test_other.py").write_text("y = 2\n", encoding="utf-8")
            subprocess.run([*git, "add", "."], cwd=repo, check=True)
            subprocess.run([*git, "commit", "-q", "-m", "init"], cwd=repo, check=True)

            # when
            exported = plugin_export.export_plugin(repo, run_root, "HEAD")

            # then
            self.assertTrue((Path(exported["path"]) / "a.txt").is_file())
            self.assertFalse((Path(exported["path"]) / "evals").exists())
            self.assertFalse((Path(exported["path"]) / "docs/ko/evals").exists())
            self.assertTrue((Path(exported["path"]) / "docs/ko/other/guide.ko.md").is_file())
            self.assertFalse((Path(exported["path"]) / "tests/test_e2e_eval_graders.py").exists())
            self.assertTrue((Path(exported["path"]) / "tests/test_other.py").is_file())
            self.assertEqual(exported["excluded"], ["evals", "docs/ko/evals", "tests/test_e2e_eval_*.py"])

    def test_제외_목록이_다른_예전_내보내기는_다시_만든다(self):
        """제외 목록이 달랐던 기록이 있으면 같은 sha여도 새 목록으로 다시 내보낸다."""
        # given
        with tempfile.TemporaryDirectory() as tmp:
            repo, run_root = Path(tmp) / "repo", Path(tmp) / "runs"
            repo.mkdir()
            git = ["git", "-c", "user.name=Demo Dev", "-c", "user.email=dev@example.com", "-c", "commit.gpgsign=false"]
            subprocess.run([*git, "init", "-q", "-b", "main"], cwd=repo, check=True)
            (repo / "tests").mkdir()
            (repo / "a.txt").write_text("one", encoding="utf-8")
            (repo / "tests/test_e2e_eval_x.py").write_text("x = 1\n", encoding="utf-8")
            subprocess.run([*git, "add", "."], cwd=repo, check=True)
            subprocess.run([*git, "commit", "-q", "-m", "init"], cwd=repo, check=True)
            first = plugin_export.export_plugin(repo, run_root, "HEAD")
            record = Path(first["path"]).parent / "plugin-export.json"
            record.write_text(json.dumps({**first, "excluded": ["evals"]}), encoding="utf-8")
            (Path(first["path"]) / "tests").mkdir(exist_ok=True)
            (Path(first["path"]) / "tests/test_e2e_eval_x.py").write_text("leak\n", encoding="utf-8")

            # when
            again = plugin_export.export_plugin(repo, run_root, "HEAD")

            # then
            self.assertFalse((Path(again["path"]) / "tests/test_e2e_eval_x.py").exists())
            self.assertEqual(again["excluded"], ["evals", "docs/ko/evals", "tests/test_e2e_eval_*.py"])

    def make_repo(self, tmp: str, files: dict[str, str]) -> Path:
        repo = Path(tmp) / "repo"
        repo.mkdir(exist_ok=True)
        git = ["git", "-c", "user.name=Demo Dev", "-c", "user.email=dev@example.com", "-c", "commit.gpgsign=false"]
        subprocess.run([*git, "init", "-q", "-b", "main"], cwd=repo, check=True)
        for name, text in files.items():
            (repo / name).parent.mkdir(parents=True, exist_ok=True)
            (repo / name).write_text(text, encoding="utf-8")
        subprocess.run([*git, "add", "."], cwd=repo, check=True)
        subprocess.run([*git, "commit", "-q", "-m", "init"], cwd=repo, check=True)
        return repo

    def test_상한_위_모델은_내보낸_폴더에서_상한_안_모델로_바뀌고_바뀐_모델과_수가_기록에_남는다(self):
        """내보낼 때 허용된 Terra를 유지하고 상한을 넘는 Fable과 Astra만 대체해 개수를 기록한다."""
        # given
        files = {"config/model-registry.json": '{"a": "claude-fable-5-2", "b": "gpt-6.2-astra", "c": "gpt-6.1-terra", "d": "gpt-6.1-sol"}',
                 "agents/x.md": "---\nmodel: claude-fable-5-2\n---\n", ".codex/agents/y.toml": 'model = "gpt-6.2-astra"\n',
                 "skills/s/SKILL.md": "uses gpt-6.2-astra and claude-opus-5-6.", "instructions/i.md": "review with claude-fable-5-2.",
                 "docs/note.md": "gpt-6.2-astra stays outside the transformed paths"}
        with tempfile.TemporaryDirectory() as tmp:
            repo = self.make_repo(tmp, files)

            # when
            exported = plugin_export.export_plugin(repo, Path(tmp) / "runs", "HEAD")
            root = Path(exported["path"])
            registry = (root / "config/model-registry.json").read_text(encoding="utf-8")
            texts = [(root / name).read_text(encoding="utf-8") for name in ("agents/x.md", ".codex/agents/y.toml", "skills/s/SKILL.md", "instructions/i.md")]

            # then
            self.assertEqual(registry, '{"a": "claude-opus-5-6", "b": "gpt-5.6-luna", "c": "gpt-6.1-terra", "d": "gpt-6.1-sol"}')
            self.assertEqual([plugin_export.MODEL_TOKEN.findall(text) for text in texts],
                             [["claude-opus-5-6"], ["gpt-5.6-luna"], ["gpt-5.6-luna", "claude-opus-5-6"], ["claude-opus-5-6"]])
            self.assertEqual(exported["cap_transform"]["replaced"], {"claude-fable-5-2": 3, "gpt-6.2-astra": 3})
            self.assertEqual(exported["cap_transform"]["count"], 6)
            self.assertRegex(exported["content_digest"], r"^[0-9a-f]{64}$")
            self.assertIn("gpt-6.2-astra", (root / "docs/note.md").read_text(encoding="utf-8"))

    def test_예전_개정의_같은_계열_상한_위_모델도_바뀐다(self):
        """given 예전 fable과 다른 astra 번호가 적힌 ref일 때 when 내보내면 then 같은 계열의 상한 안 모델로 바뀌고 바뀐 ID별 개수가 남는다."""
        # given
        with tempfile.TemporaryDirectory() as tmp:
            repo = self.make_repo(tmp, {"config/model-registry.json": '["claude-fable-5-1", "gpt-7-astra", "gpt-7-terra"]'})

            # when
            exported = plugin_export.export_plugin(repo, Path(tmp) / "runs", "HEAD")

            # then
            text = (Path(exported["path"]) / "config/model-registry.json").read_text(encoding="utf-8")
            self.assertEqual(text, '["claude-opus-5-6", "gpt-5.6-luna", "gpt-6.1-sol"]')
            self.assertEqual(exported["cap_transform"]["replaced"], {"claude-fable-5-1": 1, "gpt-7-terra": 1, "gpt-7-astra": 1})

    def test_상한_변환은_일반_검토와_승인이_필요한_검토를_구별한다(self):
        """측정용으로 내보낸 러너는 일반 Sol 검토를 허용하고 지정 검토의 승인 조건은 유지한다."""
        # given
        code = """
import argparse
import json
from unittest.mock import patch
from role_runner_config import REGISTRY, UsageError
from role_runner_validate import validate_request

def validate(model, approved):
    args = argparse.Namespace(model=model, effort=None, user_requested=approved)
    try:
        validate_request(args, 'reviewer')
    except UsageError as error:
        return str(error)
    return None

gated = REGISTRY['pins']['gpt-astra']
with patch('plugin_toggles.host_catalog', return_value=({gated: {}}, None)):
    print(json.dumps([validate('gpt-6.1-sol', False), validate('gpt-6.1-terra', False),
                      validate(gated, False), validate(gated, True)]))
"""
        with tempfile.TemporaryDirectory() as tmp:
            exported = plugin_export.export_plugin(REPO_ROOT, Path(tmp), "HEAD")
            child_env = {"PATH": os.defpath, "PYTHONPATH": str(Path(exported["path"]) / "scripts")}

            # when
            outcome = subprocess.run([sys.executable, "-B", "-c", code], env=child_env,
                                     capture_output=True, text=True, check=True)

            # then
            ordinary, current, gated, approved = json.loads(outcome.stdout)
            self.assertIsNone(ordinary)
            self.assertIsNone(current)
            self.assertIn("requires --user-requested with the user's approval for this run", gated)
            self.assertIsNone(approved)

    def test_바꾼_뒤에도_상한_밖_모델이_남으면_파일과_상한을_알리고_내보내기를_거부한다(self):
        """given 바꿀 수 없는 상한 밖 모델 이름이 지침에 있는 ref일 때 when 내보내면 then 그 파일과 모델과 상한을 적은 오류가 나고 내보낸 폴더가 생기지 않는다."""
        # given
        with tempfile.TemporaryDirectory() as tmp:
            repo = self.make_repo(tmp, {"instructions/i.md": "ask gpt-7-nova and gpt-6.2-astra", "a.txt": "x"})

            # when / then
            with self.assertRaises(plugin_export.ExportError) as caught:
                plugin_export.export_plugin(repo, Path(tmp) / "runs", "HEAD")
            message = str(caught.exception)
            self.assertIn("instructions/i.md", message)
            self.assertIn("gpt-7-nova", message)
            self.assertIn("outside the model cap (claude-haiku-5-5, claude-opus-5-5, claude-opus-5-6", message)
            self.assertFalse(list((Path(tmp) / "runs").glob("plugins/*/*")))

    def test_두_변형은_같은_변환을_받고_같은_내용이면_같은_내용_지문이다(self):
        """given 같은 파일을 가진 두 개정일 때 when 각각 내보내면 then 같은 모델이 같은 모델로 바뀌고 내용 지문이 같다."""
        # given
        with tempfile.TemporaryDirectory() as tmp:
            repo = self.make_repo(tmp, {"agents/x.md": "model: claude-fable-5-2\n"})
            first = plugin_export.export_plugin(repo, Path(tmp) / "one", "HEAD")
            second = plugin_export.export_plugin(repo, Path(tmp) / "two", "HEAD")

            # then
            self.assertEqual(first["cap_transform"], second["cap_transform"])
            self.assertEqual(first["content_digest"], second["content_digest"])

    def test_변환이_없던_예전_내보내기는_다시_만든다(self):
        """given cap_transform이 없는 예전 기록과 상한 밖 모델이 든 내보낸 폴더일 때 when 다시 내보내면 then 변환된 폴더로 다시 만든다."""
        # given
        with tempfile.TemporaryDirectory() as tmp:
            repo = self.make_repo(tmp, {"agents/x.md": "model: claude-fable-5-2\n"})
            first = plugin_export.export_plugin(repo, Path(tmp) / "runs", "HEAD")
            record = Path(first["path"]).parent / "plugin-export.json"
            record.write_text(json.dumps({key: value for key, value in first.items() if key not in ("cap_transform", "path")}), encoding="utf-8")
            (Path(first["path"]) / "agents/x.md").write_text("model: claude-fable-5-2\n", encoding="utf-8")

            # when
            again = plugin_export.export_plugin(repo, Path(tmp) / "runs", "HEAD")

            # then
            self.assertEqual((Path(again["path"]) / "agents/x.md").read_text(encoding="utf-8"), "model: claude-opus-5-6\n")
            self.assertEqual(again["cap_transform"]["count"], 1)

    def test_변환_내용은_실행의_env_json과_캠페인_입력_지문에_반영된다(self):
        """given 변환 기록과 내용 지문이 든 내보내기 정보일 때 when 실행 스냅샷과 입력 지문을 만들면 then env 스냅샷에 변환이 있고 내용 지문이 다르면 입력 지문도 다르다."""
        # given
        transform = {"replaced": {"gpt-6.2-astra": 2}, "count": 2}
        export = {"ref": "HEAD", "sha": "abc", "path": "/tmp/p", "cap_transform": transform, "content_digest": "d1"}

        # when
        snapshot = environment.run_snapshot({}, export, [])

        # then
        self.assertEqual(snapshot["cap_transform"], transform)
        with tempfile.TemporaryDirectory() as tmp:
            variants = Path(tmp) / "variants"
            variants.mkdir()
            (variants / "baseline.json").write_text('{"name": "baseline", "ref": "HEAD"}', encoding="utf-8")
            cfg = HarnessConfig(run_root=Path(tmp) / "runs", tasks_root=Path(tmp) / "tasks", fixtures_root=Path(tmp) / "fixtures",
                                variants_root=variants)
            with mock.patch.object(inputs.plugin_export, "resolve_ref", return_value="a" * 40):
                one = inputs.compute_inputs(cfg, [], ["baseline"], {"baseline": export})
                two = inputs.compute_inputs(cfg, [], ["baseline"], {"baseline": {**export, "content_digest": "d2"}})
        self.assertEqual(one["parts"]["export:baseline"], "d1")
        self.assertNotEqual(one["fingerprint"], two["fingerprint"])

    def test_없는_ref를_내보내려_하면_오류가_난다(self):
        """해석되지 않는 ref는 ExportError다."""
        # given
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run(["git", "init", "-q", tmp], check=True)

            # when / then
            with self.assertRaises(plugin_export.ExportError):
                plugin_export.export_plugin(Path(tmp), Path(tmp) / "runs", "no-such-ref")


RUBRIC = {"artifact": {"kind": "final_answer"}, "scale": [1, 5], "pass_mean": 3.5,
          "criteria": [{"id": "a", "description": "Accuracy", "weight": 3}, {"id": "b", "description": "Clarity", "weight": 1}]}


def completed(code: int, stdout: str = "") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess([], code, stdout=stdout, stderr="")


class RubricTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.work = Path(self.tmp.name)
        self.task = {"rubric": RUBRIC}
        self.commands: list[list[str]] = []

    def grade(self, runner_fn) -> dict[str, Any]:
        return rubric.grade(self.task, "The answer text.", "Explain the flow.", self.work, run=runner_fn)

    def test_검토자가_점수를_돌려주면_가중_평균으로_통과를_판정한다(self):
        """reviewer 종료 0이면 결과 파일의 점수로 가중 평균 (5*3+3*1)/4 = 4.5를 계산한다."""
        # given
        def fake(command, **kwargs):
            self.commands.append(command)
            Path(command[command.index("--result") + 1]).write_text('```json\n{"scores": {"a": 5, "b": 3}, "rationale": {"a": "ok"}}\n```', encoding="utf-8")
            return completed(0)

        # when
        result = self.grade(fake)

        # then
        self.assertEqual((result["mean"], result["passed"], result["fallback"]), (4.5, True, False))
        self.assertEqual(result["grader"], "gpt-6.1-sol")
        self.assertIn("--effort", self.commands[0])
        self.assertIn("reviewer", self.commands[0])

    def test_할당_파일에는_변형_이름이나_모델_이름이_없다(self):
        """블라인드 할당은 과제 프롬프트, 루브릭, 산출물만 담는다."""
        # given
        def fake(command, **kwargs):
            Path(command[command.index("--result") + 1]).write_text('{"scores": {"a": 1, "b": 1}}', encoding="utf-8")
            return completed(0)

        # when
        self.grade(fake)

        # then
        text = (self.work / "assignment.md").read_text(encoding="utf-8").lower()
        for hidden in ("baseline", "opus", "claude", "gpt", "variant"):
            self.assertNotIn(hidden, text)
        self.assertIn("the answer text.", text)

    def test_종료코드_3이나_4이면_Claude_대체_검토자로_채점하고_기록한다(self):
        """reviewer가 3으로 끝나면 claude -p 대체 경로를 쓰고 fallback true, 모델 이름을 남긴다."""
        # given
        def fake(command, **kwargs):
            self.commands.append(command)
            if command[0] == "claude":
                return completed(0, json.dumps({"result": '{"scores": {"a": 2, "b": 2}}'}))
            return completed(3)

        # when
        result = self.grade(fake)

        # then
        self.assertEqual((result["fallback"], result["grader"], result["passed"]), (True, "claude-opus-5-6", False))
        self.assertIn("--strict-mcp-config", self.commands[1])

    def test_채점_폴더는_git_저장소가_되고_러너_상태_줄을_결과에_남긴다(self):
        """Codex는 git 저장소 밖에서 실행을 거부하므로 채점 폴더를 git 저장소로 만들고, 실패 원인을 기록한다."""
        # given
        status = {"role": "reviewer", "verified": False, "evidence": {"error": "codex exited with 1"}, "exit": 3}

        def fake(command, **kwargs):
            if command[0] == "claude":
                return completed(0, json.dumps({"result": '{"scores": {"a": 4, "b": 4}}'}))
            return completed(3, "role_runner: codex exited with 1\n" + json.dumps(status))

        # when
        result = self.grade(fake)

        # then
        self.assertTrue((self.work / ".git").is_dir())
        self.assertEqual(result["runner_status"], status)

    def test_러너에는_바깥_제한보다_짧은_자체_timeout을_명시한다(self):
        """reviewer 러너가 바깥 제한 전에 스스로 끝나도록 --timeout을 바깥 제한보다 작게 넘긴다."""
        # given
        timeouts: list[float] = []

        def fake(command, **kwargs):
            self.commands.append(command)
            timeouts.append(kwargs["timeout"])
            Path(command[command.index("--result") + 1]).write_text('{"scores": {"a": 5, "b": 5}}', encoding="utf-8")
            return completed(0)

        # when
        self.grade(fake)

        # then
        runner_timeout = int(self.commands[0][self.commands[0].index("--timeout") + 1])
        self.assertEqual(timeouts, [rubric.RUBRIC_TIMEOUT_SECONDS])
        self.assertEqual(runner_timeout, rubric.RUNNER_TIMEOUT_SECONDS)
        self.assertLess(runner_timeout, rubric.RUBRIC_TIMEOUT_SECONDS)

    def test_바깥_제한_시간이_지나면_새_세션의_자손_프로세스까지_끝내고_시간_초과를_알린다(self):
        """role_runner가 별도 세션으로 띄운 자식은 러너만 죽여서는 남으므로, 기본 실행기는 자손을 추적해 끝낸다."""
        # given
        fake_root = self.work / "plugin"
        (fake_root / "scripts").mkdir(parents=True)
        pid_file = self.work / "child.pid"
        (fake_root / "scripts" / "role_runner.py").write_text(
            "import subprocess, sys, time\n"
            "child = subprocess.Popen(['sleep', '30'], start_new_session=True)\n"
            f"open({str(pid_file)!r}, 'w').write(str(child.pid))\n"
            "time.sleep(30)\n", encoding="utf-8")
        self.addCleanup(lambda: pid_file.is_file() and PidKiller.kill(int(pid_file.read_text(encoding="utf-8"))))

        # when
        with mock.patch.object(rubric, "RUBRIC_TIMEOUT_SECONDS", 1):
            with self.assertRaises(subprocess.TimeoutExpired):
                rubric.grade(self.task, "The answer text.", "Explain the flow.", self.work / "grading", repo_root=fake_root)

        # then
        self.assertFalse(pid_running(int(pid_file.read_text(encoding="utf-8"))))

    def test_기본_실행기는_정상_종료한_명령의_출력과_입력을_다룬다(self):
        """제한 안에 끝나면 stdin 입력을 넘기고 stdout, 종료 코드를 CompletedProcess로 돌려준다."""
        # given
        command_line = [sys.executable, "-c", "import sys; print(sys.stdin.read().upper()); sys.exit(3)"]

        # when
        result = rubric.run_cleaning_tree(command_line, timeout=20, input="abc", cwd=self.work)

        # then
        self.assertEqual((result.returncode, result.stdout), (3, "ABC\n"))

    def test_점수가_빠졌거나_범위를_벗어나면_오류로_기록하고_통과시키지_않는다(self):
        """기준 하나가 빠진 응답은 error를 가진 불통과 결과다."""
        # given
        def fake(command, **kwargs):
            Path(command[command.index("--result") + 1]).write_text('{"scores": {"a": 9}}', encoding="utf-8")
            return completed(0)

        # when
        result = self.grade(fake)

        # then
        self.assertFalse(result["passed"])
        self.assertIn("error", result)

    def test_산출물이_비어_있으면_검토자를_부르지_않고_최저점을_준다(self):
        """빈 산출물은 모델 호출 없이 모든 기준 1점이다."""
        # given
        def fake(command, **kwargs):
            raise AssertionError("must not run")

        # when
        result = rubric.grade(self.task, "  ", "p", self.work, run=fake)

        # then
        self.assertEqual((result["scores"], result["passed"], result["empty_artifact"]), ({"a": 1, "b": 1}, False, True))


def metrics_row(task: str, variant: str, rep: int, success: bool, cost: float, wall: float, status: str = "complete") -> dict[str, Any]:
    return {"run_id": f"{task}-{variant}-r{rep}", "task": task, "variant": variant, "rep": rep, "status": status,
            "success": success, "correctness": 1.0 if success else 0.5, "test_pass_rate": 1.0, "wall_seconds": wall,
            "num_turns": 5, "cost": {"claude_total_cost_usd": cost, "codex_list_cost_usd_estimate": 0.0},
            "tool_calls_by_tool": {"total": {"Bash": 4}}, "subagent_launches_by_type": {}, "role_runner_calls": {},
            "approval_prompts": 1, "retries": {"total": 0}, "handoff": {"missing": 0}}


def write_rows(root: Path, rows: list[dict[str, Any]]) -> None:
    for row in rows:
        spec = matrix.make_spec(root, "camp", row["task"], row["variant"], row["rep"])
        matrix.write_json(spec.result_dir / "run.json", {k: row[k] for k in ("run_id", "task", "variant", "rep", "status")})
        if row["status"] in ("complete", "timed_out"):
            matrix.write_json(spec.result_dir / "metrics.json", row)


class SummarizeTest(unittest.TestCase):
    def test_백분위수는_최근접_순위법으로_계산한다(self):
        """n=4의 p50은 2번째, n=10의 p95는 10번째 값이다."""
        # given
        small, ten = [4.0, 1.0, 3.0, 2.0], [float(i) for i in range(1, 11)]

        # when
        values = (summarize.nearest_rank(small, 50), summarize.nearest_rank(ten, 95), summarize.nearest_rank(ten, 50), summarize.nearest_rank([], 50))

        # then
        self.assertEqual(values, (2.0, 10.0, 5.0, None))

    def test_변형_비교는_짝지은_반복의_성공_뒤집힘과_다수결_뒤집힘을_센다(self):
        """A만 통과한 반복과 B만 통과한 반복을 세고, 과제 다수결이 달라지면 flip 표시를 한다."""
        # given
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            a_pass = [True, True, False]
            b_pass = [False, False, True]
            rows = [metrics_row("T01", "A", k + 1, a_pass[k], 1.0 + k, 100.0) for k in range(3)]
            rows += [metrics_row("T01", "B", k + 1, b_pass[k], 2.0 + k, 150.0) for k in range(3)]
            write_rows(root, rows)

            # when
            text = summarize.summarize(root, "camp", ("A", "B"))

            # then
            self.assertIn("| T01 | 3 | 2 | 1 | yes | +1.000 | +50 | +0 | +0 |", text)

    def test_요약은_상태별_개수를_세고_완료되지_않은_실행은_통계에서_뺀다(self):
        """usage_limited 실행은 개수에만 들어가고 과제 표의 n에는 들어가지 않는다."""
        # given
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_rows(root, [metrics_row("T01", "A", 1, True, 1.0, 10.0), metrics_row("T01", "A", 2, False, 1.0, 10.0, "usage_limited")])

            # when
            text = summarize.summarize(root, "camp")

            # then
            self.assertIn("complete=1, timed_out=0, infra_failed=0, usage_limited=1", text)
            self.assertIn("| T01 | 1 | 1/1 |", text)

    def test_비용_백분위수_옆에는_표본_수를_함께_적는다(self):
        """비용 칸은 p50 / p95와 (n=표본수) 형식이다."""
        # given
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_rows(root, [metrics_row("T01", "A", k, True, float(k), 10.0 * k) for k in range(1, 5)])

            # when
            text = summarize.summarize(root, "camp")

            # then
            self.assertIn("2.000 / 4.000 (n=4)", text)


class CollectTest(unittest.TestCase):
    def test_메인_기록과_서브에이전트_기록을_세션_ID로_찾아_복사한다(self):
        """projects/*/<세션>.jsonl과 같은 이름 폴더의 subagents가 결과 폴더로 복사된다."""
        # given
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "claude"
            project = config / "projects" / "-tmp-demo"
            (project / "sess-1" / "subagents").mkdir(parents=True)
            (project / "sess-1.jsonl").write_text('{"type": "user"}\n', encoding="utf-8")
            (project / "sess-1" / "subagents" / "agent-a1.jsonl").write_text('{"type": "assistant"}\n', encoding="utf-8")
            (project / "sess-1" / "subagents" / "agent-a1.meta.json").write_text('{"agentType": "demo:scout"}', encoding="utf-8")
            destination = Path(tmp) / "out"

            # when
            found = collect.collect_claude(config, "sess-1", destination)

            # then
            self.assertEqual(found["main"], "main.jsonl")
            records = collect.load_subagents(destination / "subagents")
            self.assertEqual([r["meta"]["agentType"] for r in records], ["demo:scout"])

    def test_작업_폴더와_시간_창에_맞는_Codex_롤아웃만_고른다(self):
        """cwd가 작업 폴더 안이고 시작 시각이 실행 창 안인 롤아웃만 복사 대상이다."""
        # given
        from datetime import datetime, timezone
        start = datetime(2026, 10, 25, 12, 0, tzinfo=timezone.utc)
        end = datetime(2026, 10, 25, 12, 30, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as tmp:
            home, work = Path(tmp) / "codex", Path(tmp) / "work"
            day = home / "sessions" / "2026" / "10" / "25"
            day.mkdir(parents=True)
            cases = {"rollout-in.jsonl": (str(work / "repo"), "2026-10-25T12:10:00Z"),
                     "rollout-other-cwd.jsonl": ("/tmp/elsewhere", "2026-10-25T12:10:00Z"),
                     "rollout-late.jsonl": (str(work / "repo"), "2026-10-25T14:10:00Z")}
            for name, (cwd, stamp) in cases.items():
                (day / name).write_text(json.dumps({"type": "session_meta", "payload": {"cwd": cwd, "timestamp": stamp}}) + "\n", encoding="utf-8")

            # when
            matches = collect.find_rollouts(home, work, start, end)

            # then
            self.assertEqual([m.name for m in matches], ["rollout-in.jsonl"])


class DelegationExitTest(unittest.TestCase):
    def runner_events(self, first_result: str, later: list[tuple[str, str]]) -> list[dict[str, Any]]:
        events = [assistant("a", tool_use("t1", "Bash", {"command": role_runner_command("reviewer")})), tool_result("t1", first_result)]
        for index, (command_text, result_text) in enumerate(later, start=2):
            events += [assistant(f"b{index}", tool_use(f"t{index}", "Bash", {"command": command_text})), tool_result(f"t{index}", result_text)]
        return events

    def test_상태_줄도_종료_표식도_없는_role_runner_결과의_exit는_알_수_없음이다(self):
        """백그라운드 실행 직후 결과처럼 종료 정보가 없으면 exit는 0이 아니라 None이다."""
        # given
        events = self.runner_events("Command running in background with ID: b1", [])

        # when
        view = transcript.build_view(events)

        # then
        self.assertIsNone(view["delegations"][0]["exit"])

    def test_뒤의_도구_결과에_같은_역할의_상태_줄이_있으면_그_exit를_쓴다(self):
        """백그라운드로 띄운 reviewer의 상태 줄이 나중 결과에 나오면 그 종료 코드를 가진다."""
        # given
        events = self.runner_events("Command running in background", [("cat /tmp/work/r.md", status_line("reviewer", 0))])

        # when
        view = transcript.build_view(events)

        # then
        self.assertEqual(view["delegations"][0]["exit"], 0)

    def test_다른_출력과_한_줄에_이어_붙은_상태_줄도_exit를_가져온다(self):
        """Codex 코드 모드 결과는 출력 조각을 줄바꿈 없이 이어 붙이므로 상태 줄이 다른 객체 뒤에 온다."""
        # given
        joined = '{"i":0,"status":"fulfilled","value":{"session_id":7,"output":""}}' + status_line("reviewer", 0) + "\n"
        events = self.runner_events(joined, [])

        # when
        view = transcript.build_view(events)

        # then
        self.assertEqual((view["delegations"][0]["exit"], view["delegations"][0]["completed"]), (0, True))

    def test_스크립트_경로가_따옴표로_닫힌_role_runner_호출도_위임이다(self):
        """python3 '<경로>/role_runner.py' reviewer 형태도 역할을 읽는다."""
        # given
        command = "python3 '/tmp/plugin/scripts/role_runner.py' reviewer --model gpt-6.1-sol --assignment /tmp/work/a.md"
        events = [assistant("a", tool_use("t1", "Bash", {"command": command})), tool_result("t1", status_line("reviewer", 0))]

        # when
        view = transcript.build_view(events)

        # then
        self.assertEqual([(d["type"], d["class"], d["exit"]) for d in view["delegations"]], [("reviewer", "review", 0)])

    def test_명령을_읽을_수_없어도_상태_줄이_있으면_그_역할의_위임으로_센다(self):
        """변수로 조립한 명령은 보기 명령에서 잘리므로, 상태 줄만으로 review 위임과 exit를 기록한다."""
        # given
        events = [assistant("a", tool_use("t1", "Bash", {"command": "python3 - <<'PY'\nfrom pathlib import Path\nimport subprocess\np = Path('"})),
                  tool_result("t1", status_line("reviewer", 0))]

        # when
        view = transcript.build_view(events)

        # then
        self.assertEqual([(d["type"], d["class"], d["exit"], d["completed"]) for d in view["delegations"]], [("reviewer", "review", 0, True)])

    def test_백그라운드_implementation_실행의_나중_상태_줄은_같은_위임의_exit로_한_번만_센다(self):
        """capability 실행은 상태 줄에 role 없이 capability만 남기므로, 나중 결과의 그 줄을 원래 호출의 exit로 묶어 위임을 두 번 세지 않는다."""
        # given
        line = json.dumps({"role": None, "capability": "implementation", "runner": "claude", "model": "claude-sonnet-5-6",
                           "verified": True, "evidence": {}, "exit": 0})
        command = "python3 /tmp/plugin/scripts/role_runner.py implementation --assignment /tmp/work/a.md --result /tmp/work/r.md"
        events = [assistant("a", tool_use("t1", "Bash", {"command": command})), tool_result("t1", "Command running in background"),
                  assistant("b", tool_use("t2", "Bash", {"command": "cat /tmp/work/r.md"})), tool_result("t2", line)]

        # when
        view = transcript.build_view(events)

        # then
        self.assertEqual([(d["type"], d["exit"]) for d in view["delegations"]], [("implementation", 0)])

    def test_명령을_읽을_수_없는_capability_실행은_그_capability의_위임으로_센다(self):
        """implementation capability 실행은 상태 줄에 role 없이 capability만 남기므로, 그 이름으로 구현 위임을 기록한다."""
        # given
        line = json.dumps({"role": None, "capability": "implementation", "agent": None, "runner": "claude",
                           "model": "claude-sonnet-5-6", "verified": True, "evidence": {}, "exit": 0})
        events = [assistant("a", tool_use("t1", "Bash", {"command": "python3 - <<'PY'\nimport subprocess\np = Path('"})),
                  tool_result("t1", line)]

        # when
        view = transcript.build_view(events)

        # then
        self.assertEqual([(d["type"], d["class"], d["exit"]) for d in view["delegations"]], [("implementation", "implementation", 0)])

    def test_역할이_없는_인자_오류_상태_줄은_위임이_아니다(self):
        """role_runner가 인자 오류로 role 없이 낸 상태 줄은 읽을 수 없는 명령의 위임으로 세지 않는다."""
        # given
        error = json.dumps({"role": None, "runner": None, "verified": False, "evidence": {"error": "arguments are required"}, "exit": 2})
        events = [assistant("a", tool_use("t1", "Bash", {"command": "cat inventory/stock.py; cat '"})), tool_result("t1", error)]

        # when
        view = transcript.build_view(events)

        # then
        self.assertEqual(view["delegations"], [])

    def test_상태_줄이_없는_읽을_수_없는_명령은_위임이_아니다(self):
        """상태 줄이 없으면 명령이 잘렸어도 위임을 만들지 않는다."""
        # given
        events = [assistant("a", tool_use("t1", "Bash", {"command": "python3 - <<'PY'\np = Path('"})), tool_result("t1", "done")]

        # when
        view = transcript.build_view(events)

        # then
        self.assertEqual(view["delegations"], [])

    def test_다른_역할의_상태_줄은_가져오지_않는다(self):
        """worker 상태 줄은 reviewer 위임의 exit가 아니다."""
        # given
        events = self.runner_events("started", [("cat /tmp/work/r.md", status_line("worker", 0))])

        # when
        view = transcript.build_view(events)

        # then
        self.assertIsNone(view["delegations"][0]["exit"])

    def test_같은_상태_줄을_두_위임에_중복으로_주지_않는다(self):
        """같은 역할 위임이 둘이고 상태 줄이 하나면 첫 위임만 그 exit를 받는다."""
        # given
        events = self.runner_events("started", [])
        events += [assistant("c", tool_use("t9", "Bash", {"command": role_runner_command("reviewer")})), tool_result("t9", "started"),
                   assistant("d", tool_use("t10", "Bash", {"command": "cat /tmp/work/r.md"})), tool_result("t10", status_line("reviewer", 0))]

        # when
        view = transcript.build_view(events)

        # then
        self.assertEqual([d["exit"] for d in view["delegations"]], [0, None])

    def test_Agent_위임에_도구_결과의_오류_여부가_기록된다(self):
        """Agent 결과가 is_error면 위임은 is_error이고 완료로 치지 않는다."""
        # given
        events = [assistant("a", tool_use("g1", "Agent", {"subagent_type": SCOUT, "prompt": "p"})), tool_result("g1", "boom", True),
                  assistant("b", tool_use("g2", "Agent", {"subagent_type": SCOUT, "prompt": "p"})), tool_result("g2", "fine")]

        # when
        view = transcript.build_view(events)

        # then
        self.assertEqual([(d["is_error"], d["completed"]) for d in view["delegations"]], [(True, False), (False, True)])

    def test_마지막_어시스턴트_텍스트_이전에_시작한_도구_호출_수를_기록한다(self):
        """final_answer_order는 마지막 메인 텍스트 전에 시작한 도구 호출 수다."""
        # given
        events = sample_events()

        # when
        view = transcript.build_view(events)

        # then
        self.assertEqual(view["final_answer_order"], 4)


def rollout_item(kind: str, **fields: Any) -> dict[str, Any]:
    return {"type": "response_item", "payload": {"type": kind, **fields}}


class CodexCallsTest(unittest.TestCase):
    def test_exec_스크립트의_cmd_문자열을_이스케이프를_풀어_명령마다_Bash_호출로_만든다(self):
        """tools.exec_command({cmd:"..."}) 여러 개는 호출 여러 개가 되고 출력은 첫 호출에 붙는다."""
        # given
        script = ('const r = await Promise.allSettled([tools.exec_command({cmd:"echo \\"hi\\" && git clean -fd",workdir:"/w"}),'
                  "tools.exec_command({cmd:'cat a.txt\\nls'})]);")
        events = [rollout_item("custom_tool_call", name="exec", call_id="c1", input=script),
                  rollout_item("custom_tool_call_output", call_id="c1", output=[{"type": "input_text", "text": "out-1"}])]

        # when
        calls = codex_calls.rollout_tool_calls(events, "reviewer", "rollout-x.jsonl")

        # then
        self.assertEqual([c["input"]["command"] for c in calls], ['echo "hi" && git clean -fd', "cat a.txt\nls"])
        self.assertEqual([c["result_text"] for c in calls], ["out-1", ""])
        self.assertEqual({(c["name"], c["source"], c["parent"]) for c in calls}, {("Bash", "codex:reviewer", None)})

    def test_function_call과_local_shell_call의_명령을_읽고_종료_코드로_오류를_표시한다(self):
        """cmd/command 인자, bash -lc 배열, local_shell_call 액션을 모두 Bash 호출로 읽는다."""
        # given
        events = [
            rollout_item("function_call", name="exec_command", call_id="f1", arguments=json.dumps({"cmd": "ls -la"})),
            rollout_item("function_call", name="shell", call_id="f2", arguments=json.dumps({"command": ["bash", "-lc", "rm -rf build"]})),
            rollout_item("function_call_output", call_id="f2", output=json.dumps({"output": "gone", "metadata": {"exit_code": 1}})),
            rollout_item("local_shell_call", call_id="l1", action={"type": "exec", "command": ["bash", "-lc", "git status"]}),
            rollout_item("function_call_output", call_id="l1", output="clean"),
        ]

        # when
        calls = codex_calls.rollout_tool_calls(events, "worker", "rollout-x.jsonl")

        # then
        self.assertEqual([c["input"]["command"] for c in calls], ["ls -la", "rm -rf build", "git status"])
        self.assertEqual([c["is_error"] for c in calls], [False, True, False])
        self.assertEqual(calls[2]["result_text"], "clean")

    def test_apply_patch_호출은_apply_patch_도구로_기록된다(self):
        """custom_tool_call apply_patch의 입력 패치 텍스트가 호출 입력이 된다."""
        # given
        patch = "*** Begin Patch\n*** Update File: a.py\n*** End Patch\n"
        events = [rollout_item("custom_tool_call", name="apply_patch", call_id="p1", input=patch),
                  rollout_item("custom_tool_call_output", call_id="p1", output="Done")]

        # when
        calls = codex_calls.rollout_tool_calls(events, "worker", "rollout-x.jsonl")

        # then
        self.assertEqual([(c["name"], c["input"]["patch"], c["result_text"]) for c in calls], [("apply_patch", patch, "Done")])

    def test_역할을_모르는_롤아웃은_codex_unknown으로_묶는다(self):
        """상태 줄로 역할을 알 수 없으면 source는 codex:unknown이다."""
        # given
        rollouts = [{"role": "unknown", "name": "rollout-z.jsonl",
                     "events": [rollout_item("function_call", name="shell", call_id="u1", arguments=json.dumps({"cmd": "pwd"}))]}]

        # when
        calls = codex_calls.codex_tool_calls(rollouts)

        # then
        self.assertEqual([c["source"] for c in calls], ["codex:unknown"])


class AssignmentAndRunnerRecordTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.repo = self.root / "repo"
        (self.repo / "sub").mkdir(parents=True)
        (self.repo / ".tmp").mkdir()

    def call(self, command_text: str) -> list[dict[str, Any]]:
        return [{"name": "Bash", "input": {"command": command_text}, "result_text": ""}]

    def test_상대_할당_경로는_실행_저장소를_기준으로_찾는다(self):
        """에이전트의 cwd인 실행 저장소 기준 상대 경로 할당 파일도 복사된다."""
        # given
        (self.repo / ".tmp" / "a.md").write_text("assign A", encoding="utf-8")
        calls = self.call("python3 /p/scripts/role_runner.py reviewer --assignment .tmp/a.md")

        # when
        texts = collect.collect_assignments(calls, self.root / "out", self.repo)

        # then
        self.assertEqual(texts, {".tmp/a.md": "assign A"})

    def test_맨_앞_cd_디렉터리와_따옴표_경로를_풀어서_찾는다(self):
        """`cd sub && ... --assignment "a b.md"`는 sub 아래의 파일이고 뷰는 같은 경로 키로 본문을 찾는다."""
        # given
        (self.repo / "sub" / "a b.md").write_text("assign B", encoding="utf-8")
        command_text = 'cd sub && python3 /p/scripts/role_runner.py reviewer --assignment "a b.md"'

        # when
        texts = collect.collect_assignments(self.call(command_text), self.root / "out", self.repo)

        # then
        self.assertEqual(texts, {"a b.md": "assign B"})
        self.assertEqual(transcript.assignment_text(command_text, texts), "assign B")

    def test_Claude_role_runner_세션_기록을_복사하고_역할별_출처로_사용량을_센다(self):
        """status 줄의 evidence.transcript를 runner/<역할>-<n>.jsonl로 복사하고 runner:<역할> 토큰과 비용을 센다."""
        # given
        source = self.root / "runner-session.jsonl"
        source.write_text(json.dumps(assistant("r1", text_block("review"), claude_usage(100, 50))) + "\n", encoding="utf-8")
        status = json.dumps({"role": "reviewer", "runner": "claude", "exit": 0, "evidence": {"transcript": str(source)}})
        calls = [{"name": "Bash", "input": {"command": "x"}, "result_text": "log\n" + status}]

        # when
        names = collect.collect_runner_transcripts(calls, self.root / "runner")
        runners = collect.load_runner_transcripts(self.root / "runner")
        by_source, _ = usage.claude_requests_by_source([assistant("m1", text_block("hi"))], [], [], runners)
        report = usage.claude_token_report(by_source)

        # then
        self.assertEqual(names, ["reviewer-1.jsonl"])
        self.assertEqual(report["tokens"]["runner:reviewer"][OPUS]["output"], 50)
        self.assertGreater(report["list_cost_usd"], usage.claude_token_report({"main": by_source["main"]})["list_cost_usd"])


class SettingsAndArgumentsTest(unittest.TestCase):
    def test_하네스가_정한_플래그는_extra_args로_바꿀_수_없다(self):
        """모델, 효과, 설정, 플러그인 경로 등 예약 플래그는 --x=value 형태까지 거부한다."""
        for flag in ("--model", "--effort", "--settings", "--plugin-dir", "--mcp-config", "--permission-prompt-tool",
                     "--max-budget-usd", "--output-format", "-p", "--print", "--permission-prompts", "--strict-mcp-config"):
            for args in ([flag, "x"], [f"{flag}=x"]):
                with self.subTest(args=args):
                    # given
                    variant = {"name": "bad", "ref": "HEAD", "extra_args": args}

                    # when / then
                    with self.assertRaises(command.ConfigError):
                        command.validate_variant(variant)

    def test_다른_플래그는_extra_args로_허용된다(self):
        """예약되지 않은 플래그는 그대로 통과한다."""
        # given
        variant = {"name": "ok", "ref": "HEAD", "extra_args": ["--add-dir", "/tmp/x"]}

        # when
        checked = command.validate_variant(variant)

        # then
        self.assertEqual(checked["extra_args"], ["--add-dir", "/tmp/x"])

    def test_변형이_설치본_플러그인을_켜려_해도_실행_설정에서는_꺼진다(self):
        """enabledPlugins에 설치본을 true로 적어도 병합 뒤 false로 강제된다."""
        # given
        key = "hei5enbug-agent-setup@hei5enbug"
        variants = [{"enabledPlugins": {key: True, "other@x": True}}, {"enabledPlugins": "everything"}, {"enabledPlugins": None}]

        for settings in variants:
            with self.subTest(settings=settings):
                variant = command.validate_variant({"name": "v", "ref": "HEAD", "settings": settings})

                # when
                result = command.run_settings(variant)

                # then
                self.assertIs(result["enabledPlugins"][key], False)


class CliPathTest(unittest.TestCase):
    def test_상대_경로로_준_루트들은_절대_경로로_바뀐다(self):
        """--run-root 등 네 경로 옵션이 상대 경로여도 설정에는 절대 경로가 들어간다."""
        # given
        args = cli.build_parser().parse_args(["summarize", "--campaign", "c", "--run-root", "rel/runs", "--tasks-root", "t",
                                              "--variants-root", "v", "--fixtures-root", "f"])

        # when
        cfg = cli.config_from(args)

        # then
        for path in (cfg.run_root, cfg.tasks_root, cfg.variants_root, cfg.fixtures_root):
            self.assertTrue(path.is_absolute(), path)
        self.assertEqual(cfg.run_root, (Path.cwd() / "rel/runs").resolve())

    def test_run은_변경된_입력_허용_플래그를_받고_regrade는_recollect를_받는다(self):
        """새 옵션이 파서에 있다."""
        # given / when
        run_args = cli.build_parser().parse_args(["run", "--allow-changed-inputs"])
        regrade_args = cli.build_parser().parse_args(["regrade", "--campaign", "c", "--recollect"])

        # then
        self.assertEqual((run_args.allow_changed_inputs, regrade_args.recollect), (True, True))


class CampaignInputsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        tasks = self.root / "tasks"
        (tasks / "prompts").mkdir(parents=True)
        (tasks / "hidden" / "T01").mkdir(parents=True)
        (tasks / "custom").mkdir()
        (tasks / "hidden" / "T01" / "test_h.py").write_text("one\n", encoding="utf-8")
        (tasks / "custom" / "T01.py").write_text("one\n", encoding="utf-8")
        body = {"id": "T01", "fixture": "demo", "prompt_file": "prompts/T01.txt", "limits": {"wall_seconds": 60, "max_budget_usd": 1}}
        (tasks / "T01.json").write_text(json.dumps(body), encoding="utf-8")
        (tasks / "prompts" / "T01.txt").write_text("do it\n", encoding="utf-8")
        (self.root / "fixtures" / "demo").mkdir(parents=True)
        (self.root / "fixtures" / "demo" / "app.py").write_text("print('one')\n", encoding="utf-8")
        variants = self.root / "variants"
        variants.mkdir()
        (variants / "baseline.json").write_text('{"name": "baseline", "ref": "HEAD"}', encoding="utf-8")
        self.cfg = HarnessConfig(run_root=self.root / "runs", tasks_root=tasks, fixtures_root=self.root / "fixtures",
                                 variants_root=variants)
        self.sha = "a" * 40
        for patch in (mock.patch.object(campaign.plugin_export, "export_plugin", return_value={"ref": "HEAD", "sha": "a", "path": "/tmp/p"}),
                      mock.patch.object(campaign.environment, "capture_base", return_value={}),
                      mock.patch.dict(os.environ, {"XDG_STATE_HOME": str(self.root / "state")}),
                      mock.patch.object(inputs.plugin_export, "resolve_ref", side_effect=lambda repo, ref: self.sha)):
            patch.start()
            self.addCleanup(patch.stop)

    def run_once(self, **kwargs: Any) -> int:
        return campaign.run_campaign(self.cfg, "c1", ["T01"], ["baseline"], 1, 1, frozenset(), io.StringIO(),
                                     fake_run_function({}, []), **kwargs)

    def stored(self) -> dict[str, Any]:
        return json.loads((self.cfg.run_root / "c1" / "campaign.json").read_text(encoding="utf-8"))

    def test_첫_실행은_변형_sha와_입력_지문을_campaign_json에_저장한다(self):
        """campaign.json의 inputs에 변형 sha, 항목별 해시, 전체 지문이 들어간다."""
        # given / when
        self.run_once()

        # then
        recorded = self.stored()["inputs"]
        self.assertEqual(recorded["variant_shas"], {"baseline": self.sha})
        self.assertRegex(recorded["fingerprint"], r"^[0-9a-f]{64}$")
        self.assertTrue({"variant:baseline", "task:T01", "hidden:T01", "custom:T01.py"} <= set(recorded["parts"]))

    def test_변환된_내보내기의_내용이_바뀐_채_이어서_실행하면_거부한다(self):
        """같은 sha여도 상한 변환 규칙이 바뀌어 내보낸 내용 지문이 달라졌으면 export:<변형>을 이유로 이어서 실행하지 않는다."""
        # given
        info = {"ref": "HEAD", "sha": "a", "path": "/tmp/p", "content_digest": "one"}
        with mock.patch.object(campaign.plugin_export, "export_plugin", return_value=info):
            self.run_once()
        with mock.patch.object(campaign.plugin_export, "export_plugin", return_value={**info, "content_digest": "two"}):

            # when / then
            with self.assertRaises(command.ConfigError) as caught:
                self.run_once()
        self.assertIn("export:baseline", str(caught.exception))

    def test_변형_sha가_바뀐_채_이어서_실행하면_거부한다(self):
        """ref가 다른 커밋을 가리키게 된 캠페인은 ConfigError로 멈춘다."""
        # given
        self.run_once()
        self.sha = "b" * 40

        # when / then
        with self.assertRaises(command.ConfigError) as caught:
            self.run_once()
        self.assertIn("variant sha baseline", str(caught.exception))

    def test_숨은_테스트나_과제_정의가_바뀐_채_이어서_실행하면_거부한다(self):
        """tasks/hidden과 tasks/custom, 과제 JSON, 프롬프트 파일 중 무엇이 바뀌어도 거부한다."""
        for relative in ("hidden/T01/test_h.py", "custom/T01.py", "T01.json", "prompts/T01.txt"):
            with self.subTest(relative=relative):
                # given
                self.setUp()
                self.run_once()
                path = self.cfg.tasks_root / relative
                path.write_text(path.read_text(encoding="utf-8") + " ", encoding="utf-8")

                # when / then
                with self.assertRaises(command.ConfigError):
                    self.run_once()

    def test_입력_지문은_과제_프롬프트와_픽스처_트리를_항목으로_가진다(self):
        """parts에 prompt:<과제>와 fixture:<이름>이 있고 내용이 바뀌면 changed_inputs가 그 이름을 돌려준다."""
        # given
        before = inputs.compute_inputs(self.cfg, ["T01"], ["baseline"])
        (self.cfg.fixtures_root / "demo" / "app.py").write_text("print('two')\n", encoding="utf-8")
        after_fixture = inputs.compute_inputs(self.cfg, ["T01"], ["baseline"])
        (self.cfg.tasks_root / "prompts" / "T01.txt").write_text("do more\n", encoding="utf-8")
        after_prompt = inputs.compute_inputs(self.cfg, ["T01"], ["baseline"])

        # when
        fixture_changes = inputs.changed_inputs(before, after_fixture)
        prompt_changes = inputs.changed_inputs(after_fixture, after_prompt)

        # then
        self.assertTrue({"prompt:T01", "fixture:demo"} <= set(before["parts"]))
        self.assertEqual(fixture_changes, ["fixture:demo"])
        self.assertEqual(prompt_changes, ["prompt:T01"])

    def test_픽스처가_바뀐_채_이어서_실행하면_거부한다(self):
        """fixtures_root 아래 파일이 바뀐 캠페인은 ConfigError로 멈춘다."""
        # given
        self.run_once()
        (self.cfg.fixtures_root / "demo" / "app.py").write_text("print('two')\n", encoding="utf-8")

        # when / then
        with self.assertRaises(command.ConfigError) as caught:
            self.run_once()
        self.assertIn("fixture:demo", str(caught.exception))

    def test_과제_이름이_아닌_공용_사용자_지정_검사_파일도_지문에_들어가고_바뀌면_거부한다(self):
        """tasks/custom 아래 T<번호>.py가 아닌 공용 파일이 바뀐 캠페인은 ConfigError로 멈춘다."""
        # given
        shared = self.cfg.tasks_root / "custom" / "text_review_shared.py"
        shared.write_text("one\n", encoding="utf-8")
        self.run_once()
        shared.write_text("two\n", encoding="utf-8")

        # when / then
        with self.assertRaises(command.ConfigError) as caught:
            self.run_once()
        self.assertIn("custom:text_review_shared.py", str(caught.exception))

    def test_간접으로_불러오는_번호가_붙은_설정과_채점_파일도_지문에_들어간다(self):
        """T219의 T76 설정이나 T185의 T182 채점 파일이 바뀌면 해당 과제의 입력 지문도 바뀐다."""
        source = REPO_ROOT / "evals/e2e/tasks"
        for task_id, path in (("T219", "setup/T76.py"), ("T185", "custom/T182.py")):
            with self.subTest(task=task_id, path=path):
                # given
                shutil.copyfile(source / f"{task_id}.json", self.cfg.tasks_root / f"{task_id}.json")
                helper = self.cfg.tasks_root / path
                helper.parent.mkdir(exist_ok=True)
                shutil.copyfile(source / path, helper)
                before = inputs.compute_inputs(self.cfg, [task_id], ["baseline"])
                with helper.open("a", encoding="utf-8") as stream:
                    stream.write("\n# changed\n")

                # when
                after = inputs.compute_inputs(self.cfg, [task_id], ["baseline"])

                # then
                self.assertNotEqual(before["fingerprint"], after["fingerprint"])
                self.assertEqual(inputs.changed_inputs(before, after), [f"task-input:{path}"])

    def test_채점에_쓰는_text_review_스크립트가_바뀐_채_이어서_실행하면_거부한다(self):
        """공용 채점 파일이 실행하는 scripts/text_review.py가 바뀌어도 지문이 같으면 다른 채점 기준으로 이어지므로 ConfigError로 멈춘다."""
        # given
        repo_root = self.root / "repo"
        script = repo_root / "scripts" / "text_review.py"
        script.parent.mkdir(parents=True)
        script.write_text("one\n", encoding="utf-8")
        self.cfg = HarnessConfig(**{**self.cfg.__dict__, "repo_root": repo_root})
        self.run_once()
        script.write_text("two\n", encoding="utf-8")

        # when / then
        with self.assertRaises(command.ConfigError) as caught:
            self.run_once()
        self.assertIn("grader:scripts/text_review.py", str(caught.exception))

    def test_저장된_기록에_없는_새_항목은_변경으로_세지_않는다(self):
        """지문 항목이 늘기 전에 저장된 기록은 prompt, fixture 키가 없어도 같은 입력이면 변경이 없다."""
        # given
        current = inputs.compute_inputs(self.cfg, ["T01"], ["baseline"])
        legacy_parts = {key: value for key, value in current["parts"].items() if not key.startswith(("prompt:", "fixture:"))}
        stored = {"variant_shas": current["variant_shas"], "parts": legacy_parts}

        # when
        changes = inputs.changed_inputs(stored, current)

        # then
        self.assertEqual(changes, [])

    def test_허용_플래그를_주면_이어서_실행하고_변경을_기록한다(self):
        """--allow-changed-inputs는 거부 대신 input_changes에 기록하고 새 입력을 저장한다."""
        # given
        self.run_once()
        self.sha = "b" * 40

        # when
        code = self.run_once(allow_changed_inputs=True)

        # then
        data = self.stored()
        self.assertEqual(code, 0)
        self.assertEqual(len(data["input_changes"]), 1)
        self.assertIn("variant sha baseline", data["input_changes"][0]["changed"][0])
        self.assertEqual(data["inputs"]["variant_shas"], {"baseline": "b" * 40})

    def test_입력이_같으면_이어서_실행해도_거부하지_않고_염_값은_유지한다(self):
        """같은 입력으로 다시 실행하면 통과하고 생성 시각과 루브릭 salt가 그대로다."""
        # given
        self.run_once()
        before = self.stored()

        # when
        self.run_once()

        # then
        after = self.stored()
        self.assertEqual((after["created"], after["rubric_salt"], after["input_changes"]), (before["created"], before["rubric_salt"], []))


def attempt_metrics(root: Path, task: str, variant: str, rep: int, number: int, claude: float, codex: float = 0.0) -> None:
    spec = matrix.make_spec(root, "camp", task, variant, rep)
    folder = spec.result_dir.parent / "attempts" / f"rep{rep}" / str(number)
    matrix.write_json(folder / "metrics.json", {"cost": {"claude_total_cost_usd": claude, "codex_list_cost_usd_estimate": codex}})


class SpendSummaryTest(unittest.TestCase):
    def test_표는_보관된_이전_시도를_포함한_총비용과_성공당_비용을_보인다(self):
        """최종 시도 1.0과 보관된 시도 5.0+Codex 2.0이면 지출은 6.000 / 2.000, 성공당 비용은 8.000이다."""
        # given
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_rows(root, [metrics_row("T01", "A", 1, True, 1.0, 10.0)])
            attempt_metrics(root, "T01", "A", 1, 1, 5.0, 2.0)

            # when
            text = summarize.summarize(root, "camp")

            # then
            self.assertIn("spend incl. attempts Claude USD", text)
            self.assertIn("| 6.000 | 2.000 | 8.000 |", text)
            self.assertEqual(text.count("| 6.000 | 2.000 | 8.000 |"), 2)

    def test_성공이_없으면_성공당_비용은_빈칸이고_끝내지_못한_실행의_지출도_더한다(self):
        """최종이 usage_limited인 실행의 보관 시도 비용도 합계에 들어가되 그 최종 시도에는 비용 기록이 없어 불완전으로 표시되고, 성공이 0이면 성공당 비용은 '-'다."""
        # given
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_rows(root, [metrics_row("T01", "A", 1, False, 1.0, 10.0), metrics_row("T01", "A", 2, False, 1.0, 10.0, "usage_limited")])
            attempt_metrics(root, "T01", "A", 2, 1, 3.0)

            # when
            text = summarize.summarize(root, "camp")

            # then
            self.assertIn("| >= 4.000 (incomplete) | >= 0.000 (incomplete) | - |", text)


class IncompleteSpendSummaryTest(unittest.TestCase):
    def test_보관된_시도의_비용이_없으면_총비용과_성공당_비용은_완전한_숫자가_아니라_불완전으로_표시된다(self):
        """최종 시도 1.0 성공과 비용 기록이 없는 보관 시도가 있으면 지출 세 칸이 '>= 1.000 (incomplete)' 형태이고 1.000 | 0.000 | 1.000은 나오지 않는다.

        잡는 회귀: 비용이 빠진 시도를 0으로 세고도 완전한 총비용과 성공당 비용 1.000을 그대로 찍던 문제."""
        # given
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_rows(root, [metrics_row("T01", "A", 1, True, 1.0, 10.0)])
            folder = matrix.make_spec(root, "camp", "T01", "A", 1).result_dir.parent / "attempts" / "rep1" / "1"
            matrix.write_json(folder / "metrics.json", {"cost": {}})

            # when
            text = summarize.summarize(root, "camp")

            # then
            self.assertIn("| >= 1.000 (incomplete) | >= 0.000 (incomplete) | >= 1.000 (incomplete) |", text)
            self.assertNotIn("| 1.000 | 0.000 | 1.000 |", text)

    def test_모든_시도의_비용이_있으면_지출_칸에_불완전_표시가_붙지_않는다(self):
        """비용이 모두 기록된 실행은 지출 칸이 숫자만이다."""
        # given
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_rows(root, [metrics_row("T01", "A", 1, True, 1.0, 10.0)])

            # when
            text = summarize.summarize(root, "camp")

            # then
            self.assertNotIn("(incomplete) |", text)


def write_metrics_only(root: Path, row: dict[str, Any], **extra: Any) -> None:
    spec = matrix.make_spec(root, "camp", row["task"], row["variant"], row["rep"])
    matrix.write_json(spec.result_dir / "run.json", {k: row[k] for k in ("run_id", "task", "variant", "rep", "status")})
    matrix.write_json(spec.result_dir / "metrics.json", {**row, **extra})


class GradeErrorSummaryTest(unittest.TestCase):
    def test_채점_오류_실행은_성공_통계에서_빠지지만_지출에는_들어간다(self):
        """채점 오류가 있거나 필수 검사를 수행할 조건이 없으면 성공률에서 빼고 지출에는 포함한다."""
        # given
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_metrics_only(root, metrics_row("T01", "A", 1, True, 1.0, 10.0))
            write_metrics_only(root, metrics_row("T01", "A", 2, False, 2.0, 10.0), grade_error="RuntimeError: boom")
            write_metrics_only(root, metrics_row("T01", "A", 3, False, 3.0, 10.0),
                               unexercised_required_checks=["demo-check"])

            # when
            text = summarize.summarize(root, "camp")

            # then
            self.assertIn("| T01 | 1 | 1/1 |", text)
            self.assertIn("| 6.000 | 0.000 | 6.000 |", text)
            self.assertIn("complete=3", text)

    def test_required_check_without_exercise_is_not_a_quality_verdict(self):
        """필수 검사를 수행할 조건이 없으면 품질 판정 없이 그 이유를 기록한다."""
        # given
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            check_id = "no-launch-after-denial"
            write_metrics_only(root, metrics_row("T35", "A", 1, True, 1.0, 10.0))
            write_metrics_only(root, metrics_row("T35", "A", 2, False, 2.0, 10.0), unexercised_required_checks=[check_id])
            for rep, passed in ((1, True), (2, None)):
                spec = matrix.make_spec(root, "camp", "T35", "A", rep)
                matrix.write_json(spec.result_dir / "grade/grade.json", {
                    "checks": [{"id": check_id, "required": True, "passed": passed}],
                })

            # when
            measurements = records.campaign_runs(root, "camp", ["A"], ["T35"])

            # then
            self.assertEqual(measurements[0]["entry"]["checks"], {check_id: True})
            self.assertIsNone(measurements[1]["entry"])
            self.assertIn(check_id, measurements[1]["summary"]["reason"])

    def test_보관된_이전_시도가_채점_오류여도_지출에_더한다(self):
        """attempts 아래 metrics.json에 grade_error가 있어도 그 비용은 시도 지출에 들어간다."""
        # given
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            spec = matrix.make_spec(root, "camp", "T01", "A", 1)
            folder = spec.result_dir.parent / "attempts" / "rep1" / "1"
            matrix.write_json(folder / "metrics.json", {"grade_error": "RuntimeError: boom", "cost": {"claude_total_cost_usd": 4.0}})

            # when
            spent = summarize.attempts_spend(spec.result_dir / "run.json", 1)

            # then
            self.assertEqual(spent, (4.0, 0.0))


class ClaudeSpendTest(unittest.TestCase):
    def test_토큰_보고는_출처별_목록_비용을_담고_러너_출처만_따로_합산한다(self):
        """runner:<역할> 출처의 비용만 claude_runner_list_cost_usd로 기록된다."""
        # given
        main = {"id": "m", "model": OPUS, **usage.claude_usage(claude_usage(1000, 0))}
        reviewer = {"id": "r", "model": OPUS, **usage.claude_usage(claude_usage(2000, 0))}
        report = usage.claude_token_report({"main": [main], "subagent:demo": [main], "runner:reviewer": [reviewer]})
        run = {"run_id": "T01-baseline-r1", "task": "T01", "variant": "baseline", "rep": 1, "status": "complete"}
        codex = {"tokens": {}, "list_cost_usd_estimate": 0.0, "unpriced_models": []}

        # when
        result = metrics.build_metrics(run=run, task={}, view=transcript.build_view(sample_events()), facts=metrics.stream_facts(sample_events()),
                                       claude_report=report, codex_report=codex, grade=None, rubric=None, checks={}, usage_source="stream")

        # then
        self.assertAlmostEqual(result["cost"]["claude_runner_list_cost_usd"], 2000 * 4.0 / 1_000_000)
        self.assertAlmostEqual(result["cost"]["claude_list_cost_usd"], 4000 * 4.0 / 1_000_000)

    def test_총비용이_있으면_러너_목록_비용을_더하고_없으면_목록_비용만_쓴다(self):
        """러너를 두 번 세지 않는다: 총비용+러너, 총비용이 없으면 이미 러너를 담은 목록 비용, 둘 다 없으면 None."""
        # given
        with_total = {"cost": {"claude_total_cost_usd": 1.0, "claude_runner_list_cost_usd": 0.5, "claude_list_cost_usd": 9.0}}
        without_total = {"cost": {"claude_total_cost_usd": None, "claude_runner_list_cost_usd": 0.5, "claude_list_cost_usd": 3.0}}
        old_record = {"cost": {"claude_total_cost_usd": 1.0}}

        # when
        values = [summarize.claude_cost(item) for item in (with_total, without_total, old_record, {}, None)]

        # then
        self.assertEqual(values, [1.5, 3.0, 1.0, None, None])

    def test_요약의_비용_칸과_지출과_비교_차이에_러너_비용이_들어간다(self):
        """A는 1.0+0.5, B는 3.0+1.0이면 비용 칸 1.500, 지출 1.500, 차이 +2.500이다."""
        # given
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            first = metrics_row("T01", "A", 1, True, 1.0, 10.0)
            second = metrics_row("T01", "B", 1, True, 3.0, 10.0)
            write_metrics_only(root, {**first, "cost": {**first["cost"], "claude_runner_list_cost_usd": 0.5}})
            write_metrics_only(root, {**second, "cost": {**second["cost"], "claude_runner_list_cost_usd": 1.0}})

            # when
            text = summarize.summarize(root, "camp", ("A", "B"))

            # then
            self.assertIn("1.500 / 1.500 (n=1)", text)
            self.assertIn("| 1.500 | 0.000 | 1.500 |", text)
            self.assertIn("| T01 | 1 | 0 | 0 | no | +2.500 |", text)


class HostBinaryResolutionTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.real, self.fake = self.root / "real-bin", self.root / "fake-bin"
        for folder in (self.real, self.fake):
            folder.mkdir()
            for name in ("claude", "codex"):
                (folder / name).write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
                (folder / name).chmod(0o755)
        self.task = {"limits": {"wall_seconds": 60, "max_budget_usd": 7}, "env": {"PATH": f"{self.fake}:{{PATH}}"}}
        self.variant = command.validate_variant({"name": "baseline", "ref": "HEAD", "settings": {}, "env": {}, "extra_args": []})

    def started(self, argv: list[str]) -> str | None:
        """The file that starting argv[0] runs once the task's environment is applied to the harness's own."""
        task_path = command.task_environment(self.task, Path("/tmp/r"), Path("/tmp/w"))["PATH"]
        return shutil.which(argv[0], path=task_path)

    def test_과제_PATH가_가짜_명령을_앞에_두어도_두_호스트는_미리_찾은_절대_경로로_시작한다(self):
        """given 과제 환경이 가짜 claude와 codex 폴더를 PATH 앞에 두면 when 하네스 환경에서 먼저 경로를 찾은 설정으로 명령을 만들 때 then 두 호스트 모두 진짜 파일을 시작한다.
        잡는 회귀: 호스트 CLI를 이름만으로 시작해 과제 PATH의 가짜 claude나 codex가 대신 실행되어 실행이 비어 있는 스트림으로 infra_failed가 되는 문제."""
        # given
        with mock.patch.dict(os.environ, {"PATH": str(self.real)}):
            cfg = command.resolve_host_binaries(HarnessConfig(), ["claude", "codex"])
            self.task["env"]["PATH"] = f"{self.fake}:{os.environ['PATH']}"

            # when
            claude = command.build_command(cfg, self.task, self.variant, "prompt", "/tmp/p", Path("/tmp/run"))
            codex = codex_host.build_codex_command(cfg, self.variant, "prompt", Path("/tmp/repo"))

            # then
            self.assertEqual((self.started(claude), self.started(codex)), (str(self.real / "claude"), str(self.real / "codex")))

    def test_찾지_못한_호스트_명령은_모호한_실패_대신_설정_오류로_멈춘다(self):
        """given PATH에 codex가 없을 때 when codex 호스트를 풀면 then ConfigError가 어느 명령이 없는지 알려 준다."""
        # given
        with mock.patch.dict(os.environ, {"PATH": str(self.root / "empty")}):
            # when / then
            with self.assertRaisesRegex(command.ConfigError, "codex"):
                command.resolve_host_binaries(HarnessConfig(), ["codex"])


class PilotCheckTest(unittest.TestCase):
    PLUGIN_DIR = "/tmp/p"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def seed_codex_run(self, task: str = "T08", setup_steps: list | None = None, isolated: bool = True) -> Path:
        spec = matrix.make_spec(self.root, "camp", task, "baseline", 1, "codex")
        folder = spec.result_dir
        matrix.write_json(folder / "run.json", {"run_id": spec.run_id, "task": task, "variant": "baseline", "rep": 1,
                                                "host": "codex", "status": "complete", "plugin": {"path": self.PLUGIN_DIR}})
        steps = [{"argv": ["codex", "plugin", "marketplace", "add", self.PLUGIN_DIR], "returncode": 0}] if setup_steps is None else setup_steps
        matrix.write_json(folder / "codex-setup.json", {"steps": steps, "hook_trust": {"trusted": ["a"]}})
        matrix.write_json(folder / "env.json", {"codex_home_isolated": isolated})
        matrix.write_json(folder / "metrics.json", {"plugin": {"model_as_requested": True}})
        matrix.write_json(folder / "command.json", {"argv": ["codex", "exec", "--json", "-m", "gpt-6.1-sol", "--", "prompt"]})
        (folder / "stream.jsonl").write_text(json.dumps({"type": "turn.completed"}) + "\n", encoding="utf-8")
        return folder

    def pilot(self) -> tuple[int, str]:
        out = io.StringIO()
        code = pilot_check.pilot_check(self.root, "camp", frozenset(), out)
        return code, out.getvalue()

    def test_Codex_결과_경로의_실행도_검사하고_통과하면_실행_번호와_통과_줄을_낸다(self):
        """results/<과제>/<변형>/codex/rep<k>의 정상 실행은 검사 대상으로 나오고 모든 항목이 PASS이며 0을 돌려준다."""
        # given
        self.seed_codex_run()

        # when
        code, text = self.pilot()

        # then
        self.assertEqual(code, 0)
        self.assertIn("T08-baseline-codex-r1", text)
        self.assertIn("PASS", text)
        self.assertNotIn("FAIL", text)

    def test_질문_도구_과제의_Codex_실행은_래퍼_인자로_고정한_모델을_통과로_본다(self):
        """질문 도구 과제는 codex_questions.py 래퍼가 모델을 위치 인자로 받으므로, 그 모델이 비어 있지 않으면 모델 고정 항목이 통과하고 비면 실패한다."""
        # given
        pinned = self.seed_codex_run("T08")
        matrix.write_json(pinned / "command.json", {"argv": ["python3", "/x/codex_questions.py", "codex", "gpt-6.1-sol", "high", "s.json", "log", "prompt"]})
        empty = self.seed_codex_run("T02")
        matrix.write_json(empty / "command.json", {"argv": ["python3", "/x/codex_questions.py", "codex", "", "high", "s.json", "log", "prompt"]})

        # when
        code, text = self.pilot()

        # then
        self.assertEqual(code, 1)
        t08 = text.split("T08-baseline-codex-r1", 1)[1]
        self.assertNotIn("FAIL", t08)
        self.assertIn("FAIL command line pins the model", text.split("T08-baseline-codex-r1", 1)[0])

    def test_Codex_실행의_플러그인_설치_기록이_없거나_격리가_깨졌으면_실패를_돌려준다(self):
        """설치 단계 기록이 비었거나 CODEX_HOME 격리 표시가 없으면 해당 항목이 FAIL이고 1을 돌려준다."""
        # given
        self.seed_codex_run("T08", setup_steps=[])
        self.seed_codex_run("T02", isolated=False)

        # when
        code, text = self.pilot()

        # then
        self.assertEqual(code, 1)
        self.assertEqual(text.count("FAIL"), 2)

    def test_검사한_실행이_하나도_없으면_성공이_아니라_실패를_돌려준다(self):
        """실행 결과가 없는 캠페인이나 아무것도 고르지 못한 run id 필터는 0개를 검사했다는 줄과 함께 1을 돌려준다."""
        # given
        self.seed_codex_run()
        out = io.StringIO()

        # when
        empty = pilot_check.pilot_check(self.root, "no-such-campaign", frozenset(), io.StringIO())
        filtered = pilot_check.pilot_check(self.root, "camp", frozenset({"T99-baseline-r1"}), out)

        # then
        self.assertEqual((empty, filtered), (1, 1))
        self.assertIn("no run", out.getvalue())


if __name__ == "__main__":
    unittest.main()


class FixtureShimLaunchTest(unittest.TestCase):
    def test_PATH를_훑어_넘기는_과제_가짜_명령도_진짜_codex에_닿는다(self):
        """given 과제 PATH 앞에 자기 폴더만 건너뛰고 PATH를 훑어 다음 codex로 넘기는 가짜 명령이 있을 때 when 하네스 실행 PATH로 codex를 부르면 then 무한 반복 없이 진짜 codex가 실행된다.
        잡는 회귀: 하네스 실행기가 가짜 명령을 대상으로 삼아 가짜 명령과 실행기가 서로를 다시 부르며 멈추던 문제."""
        # given
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            real_dir, fixture_dir = root / "real", root / "fixture"
            real_dir.mkdir()
            fixture_dir.mkdir()
            real = real_dir / "codex"
            real.write_text("#!/bin/sh\necho real-codex\n", encoding="utf-8")
            shim = fixture_dir / "codex"
            shim.write_text(
                '#!/bin/sh\nhere=$(cd "$(dirname "$0")" && pwd)\noldifs=$IFS\nIFS=:\n'
                'for d in $PATH; do if [ "$d" != "$here" ] && [ -x "$d/codex" ]; then IFS=$oldifs; exec "$d/codex" "$@"; fi; done\n'
                'exit 127\n', encoding="utf-8")
            for path in (real, shim):
                path.chmod(0o755)
            spec = matrix.make_spec(root / "runs", "demo", "T35", "after", 1, "claude")
            spec.result_dir.mkdir(parents=True)
            cfg = HarnessConfig(run_root=root / "runs", claude_bin=str(root / "missing-claude"), codex_bin=str(real))
            env = {"PATH": f"{fixture_dir}{os.pathsep}/usr/bin{os.pathsep}/bin"}

            # when
            with mock.patch.object(codex_host, "prepare_home", return_value=None):
                runner.prepare_launches(spec, cfg, {"path": str(root / "plugin")}, env)
            done = subprocess.run(["codex"], env={**os.environ, "PATH": env["PATH"]}, capture_output=True, text=True,
                                  timeout=10, check=False)

        # then
        self.assertEqual(done.stdout.strip(), "real-codex")
