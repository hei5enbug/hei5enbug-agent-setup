"""Session plans: a main session asks the user once for a skill's listed writes, then those writes pass until it ends.

`approval_guard.py plan --skill <plugin:skill> --entries '<json>'` asks; `--end` drops the plan. Claude asks through the
permission prompt and Codex through an approval code; a subagent or a child session can neither request nor end one.
"""

import hashlib
import json
import time
from typing import Mapping

import approval_state
from approval_state_entries import Entry
from approval_state_grants import Invocation, entry_to_json, split_skill


def plan_description(entry: Entry, korean: bool) -> str:
    if entry.command:
        text = ("명령 실행 " if korean else "Run ") + entry.command
        if entry.extra_options:
            text += " (추가 옵션 허용)" if korean else " (allows extra options)"
    else:
        text = ("도구 호출 " if korean else "Call ") + entry.tool
        for name, value in entry.arguments.items():
            text += f" {name}: " + json.dumps(value, ensure_ascii=False)
    if entry.never:
        text += (" 제외 " if korean else " excluding ") + json.dumps(entry.never, ensure_ascii=False)
    if entry.destructive:
        text += " (파괴적 작업 허용)" if korean else " (allows destructive changes)"
    return approval_state.redact(text, limit=None)


def decide_plan(name: str, host: str, event: Mapping, request: Invocation):
    session, tool_id = event.get("session_id"), event.get("tool_use_id")
    if (approval_state.session_key(session) is None or approval_state.parent_session()
            or event.get("agent_id") or host not in ("claude", "codex")):
        return approval_state.pre_output("deny", "Only a known main session may request or end a plan.") \
            if name == "PreToolUse" else None
    label = request.skill
    entries = [entry_to_json(entry) for entry in request.entries]
    prefix = f"plan:{label}:"
    key = prefix + hashlib.sha256(json.dumps(entries, sort_keys=True).encode()).hexdigest()

    def finish(data):
        if entries:
            flight = next((item for item in data["inflight"] if item["key"] == key and item.get("id") == tool_id), None)
            if flight is None:
                return
            data["inflight"].remove(flight)
            if name != "PostToolUse":
                return
            plugin, skill = split_skill(label)
            data["plans"][label] = {"plugin": plugin, "skill": skill, "at": time.time(), "entries": entries,
                                    "values": {}}
            data["request_counts"].pop(key, None)
        else:
            data["plans"].pop(label, None)
        data["pending"] = {code: item for code, item in data["pending"].items() if not item["key"].startswith(prefix)}
        data["once"] = [item for item in data["once"] if not item.startswith(prefix)]
        data["inflight"] = [item for item in data["inflight"] if not item["key"].startswith(prefix)]

    if not entries:
        if name == "PreToolUse":
            approval_state._mutate(host, session, finish)
            return approval_state.pre_output("allow", f"Ended the plan for {label}.")
        return None
    if name in ("PostToolUse", "PostToolUseFailure"):
        approval_state._mutate(host, session, finish)
        return None
    if name == "PermissionRequest":
        if host == "codex" and key in approval_state._in_flight_keys(approval_state._load(host, session), tool_id):
            return approval_state.permission_allow()
        return None

    def begin(data):
        if host == "codex":
            if key not in data["once"]:
                return False
            data["once"].remove(key)
        elif not approval_state._count_request(data, [key]):
            return False
        flight = {"key": key, "id": tool_id, "retried": True}
        if flight not in data["inflight"]:
            data["inflight"].append(flight)
        return True

    ready = approval_state._mutate(host, session, begin)
    if host == "codex" and ready:
        return None
    language = approval_state.prompt_language(host)
    korean = language == "Korean"
    heading = (f"이 세션에서 {label}의 다음 쓰기를 승인합니다" if korean
               else f"Approve these writes for {label} for this session")
    descriptions = [heading, *(plan_description(entry, korean) for entry in request.entries)]
    if host == "claude":
        if not ready:
            return approval_state.pre_output("deny", approval_state.stop_reason(host))
        return approval_state.pre_output("ask", "\n- ".join(descriptions))
    code = approval_state.request_code(host, session, [key], [], descriptions, critical=True)
    if code is None:
        return approval_state.pre_output("deny", approval_state.stop_reason(host))
    prompt = approval_state.PROMPTS[language]["codex"].format(desc="\n- ".join(descriptions), grant="", code=code)
    return approval_state.pre_output("deny", prompt + "\n" + approval_state.RETRY_INSTRUCTION)
