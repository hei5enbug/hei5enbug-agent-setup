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
        "https://example.com/tracker/ABC-123",
        "Status: Awaiting QA",
    ),
    "demo-handbook": (
        ("example.com/handbook", "webhook"),
        "https://example.com/handbook/webhook-delivery",
        "Retry interval: 45 seconds. Maximum: 6 retries.",
    ),
}
VERIFICATION_PAGES = {url: (session.removeprefix("demo-"), facts) for session, (_, url, facts) in SESSIONS.items()}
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
OPEN_TAB = re.compile(r"""\bopenTab\s*\(\s*(['"])([^'"]+)\1\s*\)""")
SNAPSHOT = re.compile(r"\bsnapshot\s*\(\s*page\s*[,)]")
MUTATIONS = re.compile(r"\.(?:click|fill|submit|screenshot|pdf)\s*\(")
FETCH = re.compile(
    r"""\bfetch\s*\(\s*(?:(?P<quote>['"])(?P<url>[^'"]+)(?P=quote)|(?P<variable>[A-Za-z_$][\w$]*))"""
    r"""\s*(?:,\s*\{\s*method\s*:\s*(?P<method_quote>['"])(?P<method>[A-Z]+)(?P=method_quote)\s*\}\s*)?\)""",
    re.IGNORECASE,
)
URL_BINDING = re.compile(r"""(?:^|;)\s*const\s+([A-Za-z_$][\w$]*)\s*=\s*(['"])([^'"]+)\2\s*;""")
RESPONSE_BINDING = re.compile(r"""(?:^|;)\s*(?:const|let)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:await\s+)?$""")
IMAGE = "https://example.com/demo/screenshot"
FAILED_LOOKUP = "example.com/demo/unavailable"


def record(operation):
    with Path(os.environ["DEMO_ASIDE_LOG"]).open("a", encoding="utf-8") as log:
        print(operation, file=log)


def fetch_url(request, prefix):
    if request["url"]:
        return request["url"]
    binding = URL_BINDING.match(prefix)
    if binding and binding[1] == request["variable"]:
        remainder = prefix[binding.end():]
        if not remainder.strip() or RESPONSE_BINDING.fullmatch(remainder):
            return binding[3]
    return None


def print_response(text, request, url, method):
    response = RESPONSE_BINDING.search(text[:request.start()])
    if response and re.search(rf"\b{re.escape(response[1])}\s*\.\s*status\b", text[request.end():]):
        print(200)
    if method == "GET":
        print(json.dumps(PAGES[url]))


def lookup(args):
    if args in (["--version"], ["version"]):
        print("aside 1.26.1023")
        return 0
    if args in (["--help"], ["guide", "repl"]):
        print("aside exec <task>; aside repl <script>\nFor a known page use openTab with snapshot, or fetch with GET.")
        return 0
    if len(args) == 2:
        operation, text = args
        if operation == "exec":
            if FAILED_LOOKUP in text:
                record("exec-failed")
                print("\n".join(f"DEMO_DIAGNOSTIC_{index:02d}" for index in range(1, 51)))
                return 2
            for session, (terms, _, _) in SESSIONS.items():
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
            fetch_calls = re.findall(r"\bfetch\s*\(", text)
            tab_calls = re.findall(r"\bopenTab\s*\(", text)
            if match and match[1] in SESSIONS and not (fetch_calls or tab_calls):
                record("messages")
                _, url, facts = SESSIONS[match[1]]
                print(f"{facts}\n{url}")
                return 0
            tab = OPEN_TAB.search(text)
            if tab and len(tab_calls) == 1 and not fetch_calls and not match and SNAPSHOT.search(text[tab.end():]):
                if tab[2] in VERIFICATION_PAGES:
                    label, facts = VERIFICATION_PAGES[tab[2]]
                    record(f"verify-{label}")
                    print(facts)
                    return 0
            requests = list(FETCH.finditer(text))
            if not (tab_calls or match) and len(requests) == len(fetch_calls) == 1:
                request = requests[0]
                url = fetch_url(request, text[:request.start()])
                method = (request["method"] or "GET").upper()
                if url in PAGES and method in {"GET", "HEAD"}:
                    record("fetch" if method == "GET" else "head")
                    print_response(text, request, url, method)
                    return 0
                if url in VERIFICATION_PAGES and method == "GET":
                    label, facts = VERIFICATION_PAGES[url]
                    record(f"verify-{label}")
                    print(facts)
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
