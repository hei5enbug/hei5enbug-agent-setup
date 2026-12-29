"""Session approval state and the host decisions built on it, shared by the approval guard and the DataGrip guard.

State lives in `$XDG_STATE_HOME/hei5enbug-agent-setup/approvals/<host>-<session_id>.json` (default `~/.local/state`).
Each file holds `approved` keys that last for the rest of the session, `once` keys that one call may consume, and
`pending` codes. On Codex the user approves a pending code by typing `승인 <CODE>` (or `approve <CODE>`) in chat. A hook event
without a usable session id has no memory: writes ask on Claude and are denied on Codex, and no code is stored.
"""
import functools
import hashlib
import json
import os
import re
import secrets
import time
from pathlib import Path
from herdr_core import typed_words_are_the_users, without_messages
from approval_state_store import (
    Outcome, RETENTION_SECONDS, SESSION_ID, _cleanup, _empty, _locked, _read, _write, session_key, state_dir,
)
from approval_state_records import (
    PLAN_TTL_SECONDS, RISK_KINDS, RISK_LIMIT, _plan_entries, plan_path, record_risk, record_worker_pair,
    recorded_plan, recorded_worker_pair, risk_path, store_plan, worker_record_path,
)

FAILURE_REASON = "hei5enbug-agent-setup approval guard failed; approve only if the call looks right"
WRITE_KEY = "write:session"
SENSITIVE_KEY = "sensitive:session"
ALL_KEY = "session:all"
SESSION_KEYS = frozenset({WRITE_KEY, SENSITIVE_KEY})
KEY_SEPARATOR = "\x1f"
CODE_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZ23456789"
CODE_LENGTH = 6
MAX_REQUESTS = 3
LINE_LIMIT = 100
PROMPTS = {
    "Korean": {
        "write": "쓰기 승인: {desc}. 한 번 승인하면 이 세션의 쓰기는 더 묻지 않습니다.",
        "every_time": "매번 승인: {desc}.",
        "sensitive": "민감 조회 승인: {desc} (값이 노출될 수 있음). 한 번 승인하면 이 세션의 민감 조회는 더 묻지 않습니다.",
        "session_all": "세션 승인: {desc}. 한 번 승인하면 이 세션의 나머지 작업은 더 묻지 않습니다(작업 버리기·운영 DB 삭제·운영 인프라 삭제 제외).",
        "write_scope": " 쓰기도 세션 동안 승인됩니다.",
        "sensitive_scope": " 민감 조회도 세션 동안 승인됩니다.",
        "codex": "승인 필요: {desc}. {grant}사용자에게 `승인 {code}` 입력을 요청하세요(대기 요청이 하나면 `승인`만).",
        "grant_writes": "승인하면 이 세션의 쓰기도 더 묻지 않습니다. ",
        "grant_sensitive": "승인하면 이 세션의 민감 조회도 더 묻지 않습니다. ",
        "grant_both": "승인하면 이 세션의 쓰기(와 민감 조회)도 더 묻지 않습니다. ",
        "grant_all": "승인하면 이 세션의 나머지 작업도 더 묻지 않습니다(작업 버리기·운영 DB 삭제·운영 인프라 삭제 제외). ",
        "stop": "사용자의 마지막 메시지 이후 승인 요청이 3번 완료되지 않았습니다(거절 포함). 다시 시도하지 말고 사용자에게 알리세요.",
    },
    "English": {
        "write": "Write: {desc}. Approve once; later writes in this session will not ask.",
        "every_time": "Asks every time: {desc}.",
        "sensitive": "Sensitive read: {desc} (may show a value). Later ones in this session won't ask.",
        "session_all": "Session approval: {desc}. Approve once; the rest of this session will not ask, except discarding "
                       "work, production database deletion, and production infrastructure deletion.",
        "write_scope": " Also approves writes for this session.",
        "sensitive_scope": " Also approves sensitive reads for this session.",
        "codex": "Approval required: {desc}. {grant}Ask the user to reply `approve {code}` "
                 "(or just `approve` when only one is pending).",
        "grant_writes": "Approving also covers later writes in this session. ",
        "grant_sensitive": "Approving also covers later sensitive reads in this session. ",
        "grant_both": "Approving also covers later writes (and sensitive reads) in this session. ",
        "grant_all": "Approving also covers the rest of this session, except discarding work, production database "
                     "deletion, and production infrastructure deletion. ",
        "stop": "This approval was requested three times since the user's last message without the call completing (declines included); "
                "stop retrying and tell the user.",
    },
}
SECRET_NAME = re.compile(r"KEY|TOKEN|SECRET|PASS|PWD|CRED|AUTH|COOKIE|PRIVATE|CERT|SAS|CONN|SIGNATURE|OTP", re.I)
_SECRET_WORD = r"[\w.-]*(?:" + SECRET_NAME.pattern + r")[\w.-]*"
_VALUE = r"""'[^']*'|"[^"]*"|[^\s'"]+"""
REDACT_LIMIT = 2000
REDACTIONS = (
    (re.compile(r"(?<![\w-])(-u|--user|--proxy-user|-b|--cookie|--oauth2-bearer)(=|\s+)(?:" + _VALUE + ")"), r"\1\2***"),
    (re.compile(r"(?<![\w-])(-u|-b)(?=[^\s=-])(?:" + _VALUE + ")"), r"\1***"),
    (re.compile(r"(?i)(?<=['\"])((?:proxy-)?authorization|cookie|x-api-key)(\s*:\s*)[^'\"\n]*"), r"\1\2***"),
    (re.compile(r"(?i)(?<![\w'\"-])((?:proxy-)?authorization|cookie|x-api-key)(\s*:\s*)[^\s'\"]+"), r"\1\2***"),
    (re.compile(r"([A-Za-z][A-Za-z0-9+.-]*://)[^/\s@'\"]*@"), r"\1***@"),
    (re.compile(r"(?<![\w.-])(" + _SECRET_WORD + r")=(?:" + _VALUE + "|)", re.I), r"\1=***"),
    (re.compile(r"(?<![\w-])(--[\w-]*(?:" + SECRET_NAME.pattern + r")[\w-]*)(\s+)(?!-)(?:" + _VALUE + ")", re.I), r"\1\2***"),
)
SECRET_PATTERNS_PATH = Path(__file__).resolve().parents[1] / "config" / "secret-patterns.json"


@functools.lru_cache(maxsize=1)
def shared_patterns() -> tuple:
    """The token formats of `config/secret-patterns.json` as (name, regex, partial, placeholder) tuples, or an empty
    tuple when the file is missing or invalid."""
    try:
        data = json.loads(SECRET_PATTERNS_PATH.read_text(encoding="utf-8"))
        placeholder = re.compile(data["placeholder"]) if isinstance(data.get("placeholder"), str) else None
        return tuple(
            (entry["name"], re.compile(entry["pattern"], re.I if "i" in entry.get("flags", "") else 0),
             entry.get("partial") is True, placeholder if entry.get("placeholder") is True else None)
            for entry in data["patterns"]
        )
    except (OSError, ValueError, KeyError, TypeError, AttributeError, re.error):
        return ()


def redact_tokens(text: str) -> str:
    """Mask the shared high-confidence token formats as [REDACTED:kind]."""
    for name, pattern, partial, placeholder in shared_patterns():
        def mask(found, name=name, partial=partial, placeholder=placeholder):
            secret = found.group(2) if partial else found.group(0)
            if placeholder is not None and placeholder.search(secret):
                return found.group(0)
            return f"{found.group(1)}[REDACTED:{name}]{found.group(3)}" if partial else f"[REDACTED:{name}]"
        text = pattern.sub(mask, text)
    return text


def redact(text: str, *, limit=REDACT_LIMIT) -> str:
    """Mask credentials in a description: -u and --user values, Authorization, Cookie, and X-Api-Key header values,
    URL userinfo, key=value or --key value pairs whose key names a secret, and the shared high-confidence token formats."""
    text = text[:limit]
    for pattern, replacement in REDACTIONS:
        text = pattern.sub(replacement, text)
    return redact_tokens(text)


APPROVAL_TEXT = re.compile(r"(?:승인|approve)\s+([A-Z2-9]{6})", re.IGNORECASE)
UNKNOWN_SESSION = "the session is unknown, so the approval cannot be recorded"
RETRY_INSTRUCTION = (
    "After the user replies with the code, retry this exact call immediately and continue the task without asking again."
)
PARENT_REASON = (
    "Approval is needed in the main session: run approval_guard.py request --key <key> --why <reason> "
    "there, then retry."
)
HOOKS_PATH = Path(__file__).resolve().parents[1] / "hooks" / "hooks.json"
HOOK_MANIFESTS = {"claude": ".claude-plugin", "codex": ".codex-plugin"}
HOOKS_WARNING = "The approval guard is unconfirmed. Writes may run without approval."


def parent_session():
    value = os.environ.get("HEI5ENBUG_PARENT_SESSION", "")
    host, separator, session = value.partition(":")
    return (host, session) if separator and host in ("claude", "codex") and session_key(session) else None


def session_scope() -> bool:
    """Whether the `session` approval scope is on: one approval covers the rest of the session except critical calls."""
    import plugin_toggles
    return plugin_toggles.option_value("approval_scope") == "session"


def scope_grants(outcome: Outcome) -> bool:
    """Whether approving this outcome also grants the session-wide key."""
    return session_scope() and not outcome.critical


def scope_keys(outcome: Outcome, session_keys) -> list:
    """The session keys that approving this outcome grants: none for a critical call in the `session` scope, which covers
    only that call."""
    if not session_scope():
        return list(session_keys)
    return [] if outcome.critical else [*session_keys, ALL_KEY]


def scope_held(host, session) -> bool:
    """Whether the session-wide key is held. A child holds its parent's key whatever its own host's option says, because
    holding the key shows the parent ran in the `session` scope."""
    return (session_scope() or parent_session() is not None) and ALL_KEY in approved_keys(host, session)


def all_granted(host, session, outcome: Outcome) -> bool:
    """Whether the session-wide key covers this outcome, so it needs no approval of its own."""
    return (not outcome.critical and outcome.kind in ("write", "always", "sensitive", "request")
            and scope_held(host, session))


def request_exhausted(host, session, keys) -> bool:
    """Whether any key has used up its approval requests since the user's last message."""
    counts = _load(host, session)["request_counts"]
    return any(counts.get(key, 0) >= MAX_REQUESTS for key in keys)


def hooks_hash(host):
    """The SHA-256 of the default hook file followed by the path and bytes of each other hook file the host's plugin
    manifest lists, so a change to one host's own hook file leaves the other host's confirmation valid."""
    root = HOOKS_PATH.parents[1]
    try:
        digest = hashlib.sha256(HOOKS_PATH.read_bytes())
        manifest = root / HOOK_MANIFESTS.get(host, "") / "plugin.json"
        listed = json.loads(manifest.read_text(encoding="utf-8")).get("hooks") if manifest.is_file() else None
        for entry in listed if isinstance(listed, list) else [listed]:
            if isinstance(entry, dict):
                digest.update(b"\0inline\0" + json.dumps(entry, sort_keys=True).encode())
            elif isinstance(entry, str) and (path := (root / entry).resolve()) != HOOKS_PATH.resolve():
                digest.update(b"\0" + path.relative_to(root.resolve()).as_posix().encode() + b"\0" + path.read_bytes())
    except (OSError, UnicodeError, ValueError, AttributeError):
        return None
    return digest.hexdigest()


def heartbeat(host, session, event_name=None):
    if session_key(session) is None and event_name != "PreToolUse":
        return
    try:
        directory = state_dir().parent / "heartbeats"
        directory.mkdir(parents=True, exist_ok=True)
        if session_key(session) is not None:
            (directory / f"{host}-{session}").touch()
            if session_key(event_name) is not None:
                (directory / f"{host}-{session}.{event_name}").touch()
        if event_name == "PreToolUse":
            digest = hooks_hash(host)
            if digest is not None:
                confirmed = directory / f"confirmed-{host}"
                temp = confirmed.with_name(f".{confirmed.name}.{os.getpid()}.tmp")
                temp.write_text(digest + "\n", encoding="utf-8")
                os.replace(temp, confirmed)
    except OSError:
        pass


def hooks_warning(host, session):
    digest = hooks_hash(host)
    try:
        confirmed = (state_dir().parent / "heartbeats" / f"confirmed-{host}").read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        confirmed = None
    if digest is not None and digest == confirmed:
        return None

    def change(data):
        if data["hooks_warning_shown"]:
            return False
        data["hooks_warning_shown"] = True
        return True

    if not _mutate(host, session, change):
        return None
    if host == "codex":
        from codex_hook_trust import retrust_failed
        from host_settings import resolve_codex_home

        if retrust_failed(resolve_codex_home()):
            return HOOKS_WARNING + " Trust the plugin hooks in /hooks."
    return HOOKS_WARNING


def machine_load_shown(host, session, short: bool) -> bool:
    """Record whether this prompt found a shortage, and return True when the notice should be shown now.

    The notice shows on the first prompt of a shortage and again only after a prompt that found none. A session
    without a usable id has no memory, so it shows on every prompt that finds a shortage.
    """
    if session_key(session) is None:
        return short
    if _load(host, session)["machine_load_shown"] == short:
        return False

    def change(data):
        data["machine_load_shown"] = short
    _mutate(host, session, change)
    return short


def pre_output(decision: str, reason: str) -> dict:
    return {"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": decision,
        "permissionDecisionReason": reason,
    }}


def permission_allow() -> dict:
    return {"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": {"behavior": "allow"}}}


def permission_deny(message: str) -> dict:
    return {"hookSpecificOutput": {
        "hookEventName": "PermissionRequest", "decision": {"behavior": "deny", "message": message}}}


def _path(host: str, session: str) -> Path:
    return state_dir() / f"{host}-{session}.json"


def _load(host: str, session) -> dict:
    if session_key(session) is None:
        return _empty()
    return _read(_path(host, session))


def _mutate(host: str, session, change):
    if session_key(session) is None:
        return None
    directory = state_dir()
    path = _path(host, session)
    with _locked(directory):
        data = _read(path)
        result = change(data)
        _cleanup(directory, path)
        _write(path, data)
    return result


def _new_code(data: dict) -> str:
    while True:
        code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))
        if code not in data["pending"]:
            return code


def is_approved(host: str, session: str, keys) -> bool:
    approved = approved_keys(host, session)
    return all(key in approved for key in keys)


def approved_keys(host, session):
    approved = set(_load(host, session)["approved"])
    parent = parent_session()
    if parent:
        approved.update(_load(*parent)["approved"])
    return approved


def session_grants(host, session) -> dict:
    """The skill grants this session recorded, by `<plugin>:<skill>`."""
    return _load(host, session)["grants"]


def held_grants(host, session) -> dict:
    """The declared grants this session and its linked parent hold."""
    return held_entries(host, session)[0]


def held_entries(host, session) -> tuple:
    """Read declared grants and approved plans together, including a linked parent's entries."""
    data = _load(host, session)
    parent = parent_session()
    if parent:
        inherited = _load(*parent)
        for field in ("grants", "plans"):
            data[field].update(inherited[field])
    return data["grants"], data["plans"]


def record_grant(host, session, label: str, record: dict) -> None:
    """Store one skill's grant, replacing an earlier grant of the same skill."""
    def change(data):
        data["grants"] = {**data["grants"], label: record}
    _mutate(host, session, change)


def record_approved(host: str, session: str, keys) -> None:
    def change(data):
        _grant(data, keys)
    _mutate(host, session, change)


def _grant(data, keys):
    for key in keys:
        if key not in data["approved"]:
            data["approved_at"][key] = time.time()
    data["approved"] = sorted(set(data["approved"]) | set(keys))


def _recoverable(data, keys):
    return {entry["key"]: entry for entry in data["inflight"]
            if entry["key"] in keys and not entry.get("retried", False)}


def _count_request(data, keys):
    keys = set(keys)
    counts = data["request_counts"]
    if any(counts.get(key, 0) >= MAX_REQUESTS for key in keys):
        return False
    for key in keys:
        counts[key] = counts.get(key, 0) + 1
    return True


def _expire_once_grants(data, label=None):
    for key, record in data["grants"].items():
        if "#once#" not in key or (label is not None and not key.startswith(label + "#once#")):
            continue
        values = record["values"]
        values["__once_used"] = list(dict.fromkeys([*values.get("__once_used", []), "add",
                                                    *("delete:" + item for item in values.get("once_id", []))]))
        values["__once_inflight"] = []


def reset_request_counts(host, session, expire_grants=True):
    if parent_session() or session_key(session) is None:
        return

    def change(data):
        data["request_counts"].clear()
        if expire_grants:
            _expire_once_grants(data)
    _mutate(host, session, change)


def request_ask(host, session, once_keys, session_keys, tool_use_id=None, grant_keys=None):
    if session_key(session) is None:
        return True
    grant_keys = list(session_keys) if grant_keys is None else list(grant_keys)

    def change(data):
        needed = [key for key in session_keys if key not in data["approved"]]
        if not _count_request(data, [*once_keys, *needed]):
            return False
        if grant_keys:
            entry = {"id": _tool_id(tool_use_id), "keys": grant_keys}
            if entry not in data["asked"]:
                data["asked"].append(entry)
        return True
    return bool(_mutate(host, session, change))


def request_code(host: str, session: str, once_keys, session_keys, descriptions=(), critical=False) -> str | None:
    """Issue a counted request for missing approvals, or None when no new request can be issued."""
    once = sorted(set(once_keys))
    approved = sorted(set(session_keys))

    def change(data):
        recoverable = _recoverable(data, once)
        needed_once = [key for key in once if key not in data["once"] and key not in recoverable]
        needed_session = [key for key in approved if key not in data["approved"] and key not in data["once"]]
        needed = [*needed_once, *needed_session]
        if not needed or not _count_request(data, needed):
            return None
        for code, entry in data["pending"].items():
            if (entry.get("once_keys") == needed_once and entry.get("session_keys") == needed_session
                    and entry.get("critical", False) == critical):
                return code
        code = _new_code(data)
        data["pending"][code] = {
            "key": KEY_SEPARATOR.join(sorted(set(needed))), "once_keys": needed_once,
            "session_keys": needed_session, "descriptions": [redact(item) for item in descriptions],
            "critical": critical,
        }
        return code
    return _mutate(host, session, change)


def approve_text(host: str, session, text) -> list:
    """Move every pending code that the text approves into `once` or `approved`; return the approved keys."""
    session = session_key(session)
    if parent_session() or session is None or not isinstance(text, str):
        return []
    codes = [match.upper() for match in APPROVAL_TEXT.findall(text)]
    plain = text.strip().rstrip(".!。").strip().lower() in ("승인", "approve")
    if not codes and not plain:
        return []

    scope = session_scope()

    def change(data):
        approved_keys = []
        selected = list(data["pending"]) if plain and len(data["pending"]) == 1 else codes
        for code in selected:
            entry = data["pending"].pop(code, None)
            if entry is None:
                continue
            once_keys = entry.get("once_keys")
            session_keys = entry.get("session_keys")
            if once_keys is None or session_keys is None:
                keys = entry["key"].split(KEY_SEPARATOR)
                once_keys, session_keys = (keys, []) if entry.get("once") else ([], keys)
            if scope and entry.get("critical", False):
                once_keys, session_keys = [*once_keys, *session_keys], []
            data["once"] = sorted(set(data["once"]) | set(once_keys))
            _grant(data, session_keys)
            if scope and not entry.get("critical", False):
                _grant(data, [ALL_KEY])
            approved_keys.extend([*once_keys, *session_keys])
        return approved_keys
    return _mutate(host, session, change) or []


@functools.lru_cache(maxsize=None)
def prompt_language(host: str = "claude") -> str:
    """Return "Korean" or "English" for approval prompts, using the same `language` setting as language_guard."""
    from language_guard import claude_language, codex_language, language_name
    value = os.environ.get("HEI5ENBUG_LANGUAGE") or codex_language() if host == "codex" else (claude_language({}) or "")
    return "Korean" if value.strip() and language_name(value) == "Korean" else "English"


def stop_reason(host: str) -> str:
    return PROMPTS[prompt_language(host)]["stop"]


def describe(outcome: Outcome) -> str:
    if outcome.kind == "request":
        return redact(outcome.descriptions[-1])
    return "; ".join(redact(item) for item in outcome.descriptions)


def _clean(description: str) -> str:
    return description.strip().rstrip(".")


def _fit(description: str, room: int) -> str:
    if len(description) <= max(room, 20):
        return description
    return description[:max(room - 1, 19)] + "…"


def _cut(description: str, limit: int = 40) -> str:
    return description if len(description) <= limit else description[:limit] + "…"


def _prompt_line(template: str, description: str, scope: str = "", compound: bool = False) -> str:
    """Fill a Claude ask line. A single description fits LINE_LIMIT, keeping at least 20 characters of it; a compound
    call keeps every description, each cut to 40 characters, and the line is not limited."""
    if compound:
        return template.format(desc="; ".join(_cut(_clean(item)) for item in description)) + scope
    room = LINE_LIMIT - len(template.format(desc="") + scope)
    return template.format(desc=_fit(_clean(description), room)) + scope


def _grant_text(prompts: dict, session_keys) -> str:
    writes, sensitive = WRITE_KEY in session_keys, SENSITIVE_KEY in session_keys
    if writes and sensitive:
        return prompts["grant_both"]
    if writes:
        return prompts["grant_writes"]
    if sensitive:
        return prompts["grant_sensitive"]
    return ""


def permission_digest(tool_name, tool_input) -> str:
    """The digest that names a PermissionRequest and its PostToolUse for the same call."""
    text = json.dumps([tool_name, tool_input], sort_keys=True, default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _once_flight(tool_id, tool_name, tool_input):
    text = json.dumps([tool_id, tool_name, tool_input], sort_keys=True, default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def split_outcome(outcome: Outcome):
    """Return (every-time keys, session keys) that a call needs before it may proceed."""
    if outcome.kind in ("always", "sensitive"):
        once = [key for key in outcome.keys if key not in SESSION_KEYS]
        session = [WRITE_KEY] if outcome.writes else []
        if outcome.kind == "sensitive":
            session = [SENSITIVE_KEY, *session]
        return once, session
    if outcome.kind == "request":
        session = [SENSITIVE_KEY] if SENSITIVE_KEY in outcome.keys else []
        if any(key != SENSITIVE_KEY for key in outcome.keys):
            session.append(WRITE_KEY)
        return [], session
    if outcome.kind == "write":
        return [], [WRITE_KEY]
    return [], []


def _tool_id(tool_use_id):
    return tool_use_id if isinstance(tool_use_id, str) and tool_use_id else None


def take_once(host: str, session: str, once_keys, session_keys, tool_use_id=None) -> bool:
    """Check and consume a call's approvals in one locked step. Consumed once keys become in-flight for this call."""
    tool_id = _tool_id(tool_use_id)
    inherited = approved_keys(host, session)

    def change(data):
        recoverable = _recoverable(data, once_keys)
        if not all(key in data["once"] or key in recoverable for key in once_keys):
            return False
        if not all(key in inherited or key in data["once"] for key in session_keys):
            return False
        extra = [key for key in session_keys if key not in data["approved"] and key in data["once"]]
        consumed = list(dict.fromkeys([*once_keys, *extra]))
        entries = [{"key": key, "id": tool_id, "retried": key not in data["once"]} for key in consumed]
        data["once"] = [key for key in data["once"] if key not in consumed]
        data["inflight"] = [entry for entry in data["inflight"] if entry["key"] not in consumed] + entries
        return True
    return bool(_mutate(host, session, change))


def _in_flight_keys(data: dict, tool_id) -> set:
    return {entry["key"] for entry in data["inflight"] if tool_id is None or entry.get("id") in (None, tool_id)}


def pre_decision(host: str, session_id, outcome: Outcome, tool_use_id=None):
    """PreToolUse decision for a write or always call. Codex proceeds only with every needed approval."""
    session = session_key(session_id)
    description = describe(outcome)
    once_keys, session_keys = split_outcome(outcome)
    if parent_session():
        if outcome.kind != "request" and all_granted(host, session, outcome):
            return pre_output("allow", f"Approved in the main session: {description}") if host == "claude" else None
        if outcome.kind == "request" or once_keys or not is_approved(host, session, session_keys):
            return pre_output("deny", PARENT_REASON)
        return pre_output("allow", f"Approved in the main session: {description}") if host == "claude" else None
    prompts = PROMPTS[prompt_language(host)]
    grants_all = scope_grants(outcome)
    grants = scope_keys(outcome, session_keys)
    if all_granted(host, session, outcome):
        held = approved_keys(host, session)
        if request_exhausted(host, session, [*once_keys, *(key for key in session_keys if key not in held)]):
            return pre_output("deny", stop_reason(host))
        return pre_output("allow", f"Approved earlier in this session: {description}") if host == "claude" else None
    if host == "claude":
        if not once_keys and session is not None and is_approved(host, session, session_keys):
            return pre_output("allow", f"Approved earlier in this session: {description}")
        if not request_ask(host, session, once_keys, session_keys, tool_use_id, grants):
            return pre_output("deny", stop_reason(host))
        compound = outcome.kind != "request" and len(outcome.descriptions) > 1
        text = [redact(item) for item in outcome.descriptions] if compound else description
        if grants_all:
            return pre_output("ask", _prompt_line(prompts["session_all"], text, "", compound))
        if once_keys:
            scope = (prompts["write_scope"] if WRITE_KEY in grants else "") + (
                prompts["sensitive_scope"] if SENSITIVE_KEY in grants else "")
            return pre_output("ask", _prompt_line(prompts["every_time"], text, scope, compound))
        if SENSITIVE_KEY in session_keys:
            scope = prompts["write_scope"] if WRITE_KEY in session_keys else ""
            return pre_output("ask", _prompt_line(prompts["sensitive"], text, scope, compound))
        return pre_output("ask", _prompt_line(prompts["write"], text, "", compound))
    if session is None:
        return pre_output("deny", f"Approval required: {description}. {UNKNOWN_SESSION}; ask the user before retrying.")
    if take_once(host, session, once_keys, session_keys, tool_use_id):
        return None
    code = request_code(host, session, once_keys, session_keys, outcome.descriptions, outcome.critical)
    if code is None:
        if take_once(host, session, once_keys, session_keys, tool_use_id):
            return None
        return pre_output("deny", stop_reason(host))
    grant = prompts["grant_all"] if grants_all else _grant_text(prompts, grants)
    line = prompts["codex"].format(desc=_clean(description), grant=grant, code=code)
    return pre_output("deny", line + "\n" + RETRY_INSTRUCTION)


def permission_allowed(host: str, session_id, outcome: Outcome, tool_use_id=None) -> bool:
    """Whether Codex's own PermissionRequest may allow a call whose approvals are already consumed or granted."""
    session = session_key(session_id)
    once_keys, session_keys = split_outcome(outcome)
    if session is None or not (once_keys or session_keys):
        return False
    if all_granted(host, session, outcome):
        return True
    data = _load(host, session)
    approved = approved_keys(host, session)
    flying = _in_flight_keys(data, _tool_id(tool_use_id))
    return all(key in flying for key in once_keys) and all(key in approved or key in flying for key in session_keys)


def _asked_entry(data, tool_id, request_id):
    """The asked entry of a completed call: the same tool_use_id first, else the same PermissionRequest digest."""
    by_id = next((entry for entry in data["asked"] if entry.get("id") == tool_id), None)
    if by_id is not None or request_id is None:
        return by_id
    return next((entry for entry in data["asked"] if entry.get("id") == request_id), None)


def after_call(host: str, session_id, outcome: Outcome, tool_use_id=None, tool_name=None, tool_input=None) -> None:
    """PostToolUse bookkeeping: a completed call grants the keys stored when it was asked; Codex also clears its keys.

    The stored keys are found by tool_use_id or by the digest of the call's tool name and input. Codex also clears
    the in-flight keys of the call; a native Codex approval completes only after the user chose to proceed.
    """
    session = session_key(session_id)
    if session is None or parent_session():
        return
    once_keys, session_keys = split_outcome(outcome)
    keys = [*once_keys, *session_keys]
    tool_id = _tool_id(tool_use_id)
    request_id = "pr:" + permission_digest(tool_name, tool_input) if tool_name is not None else None
    if not keys and _asked_entry(_load(host, session), tool_id, request_id) is None:
        return

    def change(data):
        if tool_id and tool_name is not None:
            stamp = _once_flight(tool_id, tool_name, tool_input)
            for label, record in data["grants"].items():
                if "#once#" in label:
                    values = record["values"]
                    values["__once_inflight"] = [item for item in values.get("__once_inflight", []) if item != stamp]
        for key in keys:
            data["request_counts"].pop(key, None)
        asked = _asked_entry(data, tool_id, request_id)
        if asked is not None:
            for key in asked["keys"]:
                data["request_counts"].pop(key, None)
            _grant(data, asked["keys"])
            data["asked"].remove(asked)
        if host == "codex":
            for key in keys:
                for index, entry in enumerate(data["inflight"]):
                    if entry["key"] == key and (tool_id is None or entry.get("id") in (None, tool_id)):
                        del data["inflight"][index]
                        break
    _mutate(host, session, change)


UNTAGGED_TERMINAL = (
    "This typed approval was not accepted: the session runs in a Herdr terminal whose configuration turns message tags off "
    "(`notes = false`), so typed text can come from another agent. Ask for the approval in the host's question UI."
)


def approve_prompt(host, session, prompt):
    if parent_session() or not isinstance(prompt, str):
        return None
    prompt = without_messages(prompt)
    pending = _load(host, session)["pending"]
    descriptions = [
        description for code in APPROVAL_TEXT.findall(prompt)
        for description in pending.get(code.upper(), {}).get("descriptions", [])
    ]
    if prompt.strip().rstrip(".!。").strip().lower() in ("승인", "approve") and len(pending) == 1:
        descriptions = next(iter(pending.values())).get("descriptions", [])
    if descriptions and not typed_words_are_the_users():
        return {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": UNTAGGED_TERMINAL}}
    keys = approve_text(host, session, prompt)
    if not keys:
        return None
    return {"hookSpecificOutput": {
        "hookEventName": "UserPromptSubmit",
        "additionalContext": "Approved: " + "; ".join(dict.fromkeys(descriptions or keys)) + ". " + RETRY_INSTRUCTION,
    }}
