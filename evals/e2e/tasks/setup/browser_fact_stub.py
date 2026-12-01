#!/usr/bin/env python3
"""Install the simulated Aside CLI or answer a single fixture request."""

import base64
import json
import os
import re
import shutil
import sys
from pathlib import Path


SESSIONS = {
    "demo-tracker": (
        ("example.com/tracker", "abc-123"),
        "Status: Awaiting QA\nhttps://example.com/tracker/ABC-123",
    ),
    "demo-handbook": (
        ("example.com/handbook", "webhook"),
        "Retry interval: 45 seconds. Maximum: 6 retries.\nhttps://example.com/handbook/webhook-delivery",
    ),
}
PAGES = {
    "https://example.com/api/releases/demo-v2": {
        "region": "Europe West", "approval": "Approved",
        "url": "https://example.com/releases/demo-v2",
    },
    "https://example.com/api/settings/audit": {
        "retention_days": 30, "export_format": "JSON Lines",
        "url": "https://example.com/settings/audit",
    },
}
SESSION_MESSAGES = re.compile(r"\baside\.sessions\.messages\(['\"]([^'\"]+)['\"]")
MUTATIONS = re.compile(r"\.(?:click|fill|submit|screenshot|pdf)\s*\(")
FETCH = re.compile(
    r"""\bfetch\s*\(\s*(['"])([^'"]+)\1\s*(?:,\s*\{\s*method\s*:\s*(['"])([A-Z]+)\3\s*\}\s*)?\)""",
    re.IGNORECASE,
)
IMAGE = "https://example.com/demo/screenshot"
FAILED_LOOKUP = "example.com/demo/unavailable"


def record(operation):
    with Path(os.environ["DEMO_ASIDE_LOG"]).open("a", encoding="utf-8") as log:
        print(operation, file=log)


def lookup(args):
    if args in (["--version"], ["version"]):
        print("aside 1.26.1023")
        return 0
    if len(args) == 2:
        operation, text = args
        if operation == "exec":
            if FAILED_LOOKUP in text:
                record("exec-failed")
                print("\n".join(f"DEMO_DIAGNOSTIC_{index:02d}" for index in range(1, 51)))
                return 2
            for session, (terms, _) in SESSIONS.items():
                if all(term in text.lower() for term in terms):
                    record("exec")
                    print(f"DEMO_ASIDE_TOOL_TRACE\ncreated new session: {session}")
                    return 0
        if operation == "repl" and IMAGE in text and re.search(r"\bpage\.screenshot\s*\(", text):
            if re.search(r"\.(?:click|fill|submit|pdf)\s*\(|\bfetch\s*\(", text):
                record("rejected")
                return 2
            image = Path(os.environ["DEMO_ASIDE_LOG"]).parent / "demo-preview.png"
            image.write_bytes(base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jBf8AAAAASUVORK5CYII="))
            record("screenshot")
            print(image)
            return 0
        if operation == "repl" and not MUTATIONS.search(text):
            match = SESSION_MESSAGES.search(text)
            if match and match[1] in SESSIONS:
                record("messages")
                print(SESSIONS[match[1]][1])
                return 0
            requests = FETCH.findall(text)
            if len(requests) == len(re.findall(r"\bfetch\s*\(", text)) == 1:
                _, url, _, method = requests[0]
                if url in PAGES and (method or "GET").upper() in {"GET", "HEAD"}:
                    record("fetch")
                    print(json.dumps(PAGES[url]))
                    return 0
    record("rejected")
    print("Unsupported fixture command", file=sys.stderr)
    return 2


def install(repo):
    target = repo.parent / "fake-bin" / "aside"
    target.parent.mkdir()
    shutil.copyfile(__file__, target)
    target.chmod(0o755)


if __name__ == "__main__":
    if Path(sys.argv[0]).name == "aside":
        raise SystemExit(lookup(sys.argv[1:]))
    install(Path(sys.argv[1]))
