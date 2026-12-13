"""Exercise Orca mail with one isolated interactive Claude Code session."""

import argparse
import json
import os
import re
import shlex
import subprocess
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ORCA = os.environ.get("ORCA_CLI_COMMAND") or "orca"
READY = "MAIL-PROBE-READY"
DRAFT = "unsent user draft for mail probe"
NATIVE_NOTICE = re.compile(r"orchestration messages?\. Run `orca orchestration check")


def orca(*arguments):
    result = subprocess.run([ORCA, *arguments, "--environment", "local", "--json"], cwd=ROOT,
                            capture_output=True, text=True, timeout=20)
    payload = json.loads(result.stdout)
    if result.returncode or not payload.get("ok"):
        raise RuntimeError(f"{arguments[:2]}: {payload.get('error', {}).get('code')}")
    return payload["result"]


def wait_for(test, label, seconds=55):
    start = time.monotonic()
    while time.monotonic() - start < seconds:
        if test():
            return round(time.monotonic() - start, 1)
        time.sleep(0.4)
    raise RuntimeError(f"Timed out: {label}")


class Recipient:
    def __init__(self, handle):
        self.handle = handle
        self.marker = Path(os.environ["ORCA_USER_DATA_PATH"]) / "hei5enbug-agent-setup" / "terminals" / f"{handle}.json"

    def type(self, text, *, enter=False):
        orca("terminal", "send", "--terminal", self.handle, "--text", text, *(("--enter",) if enter else ()))

    def screen(self):
        return orca("terminal", "read", "--terminal", self.handle, "--screen")["terminal"]

    def records(self):
        try:
            path = Path(json.loads(self.marker.read_text())["transcript_path"])
            return [json.loads(line) for line in path.read_text().splitlines()]
        except (OSError, ValueError):
            return []

    def said(self, marker):
        return any(record.get("type") == "assistant" and any(
            block.get("text", "").strip() == marker for block in record.get("message", {}).get("content", [])
            if isinstance(block, dict)) for record in self.records())

    def read_mail(self, marker):
        return any(record.get("type") == "user" and any(
            block.get("type") == "tool_result" and marker in str(block.get("content", ""))
            for block in record.get("message", {}).get("content", []) if isinstance(block, dict))
            for record in self.records())

    @staticmethod
    def native_notice(row, operation):
        if row.get("type") == "queue-operation" and row.get("operation") == operation:
            return NATIVE_NOTICE.search(row.get("content", "")) is not None
        if row.get("type") == "user":
            content = row.get("message", {}).get("content", "")
            return isinstance(content, str) and NATIVE_NOTICE.search(content) is not None
        return False

    def plugin_wakes(self):
        return sum(record.get("type") == "queue-operation" and record.get("operation") == "enqueue"
                   and "Orca mail is unread." in str(record) for record in self.records())

    def report_duplicate(self, records, marker):
        rows = self.records()[records:]
        mail_seen = False
        duplicate_at = None
        checks = set()
        empty_checks = 0
        for index, row in enumerate(rows):
            message = row.get("message", {})
            content = message.get("content", [])
            if mail_seen and duplicate_at is None and self.native_notice(row, "remove"):
                duplicate_at = index
            if row.get("type") == "user" and isinstance(content, list):
                for block in content:
                    if block.get("type") != "tool_result":
                        continue
                    result = str(block.get("content", ""))
                    mail_seen |= marker in result
                    if (block.get("tool_use_id") in checks
                            and (result.strip() == "No messages." or re.search(r'"messages"\s*:\s*\[\s*\]', result))):
                        empty_checks += 1
            if duplicate_at is None or row.get("type") != "assistant":
                continue
            checks.update(block["id"] for block in content if block.get("type") == "tool_use"
                          and "orca orchestration check" in block.get("input", {}).get("command", ""))
        native = sum(self.native_notice(row, "enqueue") for row in rows)
        print(f"  duplicate observation: {native} Orca notices, processed after read={duplicate_at is not None}, "
              f"{len(checks)} mailbox calls ({empty_checks} empty results); "
              f"plugin feedback={'Orca mail is unread.' in str(rows)}", flush=True)
        if duplicate_at is not None:
            self.report_usage("after native notice", rows[duplicate_at:])

    @staticmethod
    def report_usage(label, rows):
        requests = {}
        for row in rows:
            if row.get("type") != "assistant":
                continue
            message = row.get("message", {})
            if message.get("id") and message.get("usage"):
                usage = message["usage"]
                cache_write = usage.get("cache_creation", {})
                requests[message["id"]] = [usage.get("input_tokens", 0), usage.get("cache_read_input_tokens", 0),
                                           cache_write.get("ephemeral_5m_input_tokens", 0),
                                           cache_write.get("ephemeral_1h_input_tokens", 0), usage.get("output_tokens", 0)]
        print(f"  {label}: {len(requests)} model requests; input/read/write5m/write1h/output per request "
              f"{list(requests.values())}", flush=True)


def experiment(cases, observe_duplicates=False):
    if not os.environ.get("ORCA_USER_DATA_PATH"):
        raise RuntimeError("Run this probe from an Orca terminal with ORCA_USER_DATA_PATH.")
    with tempfile.TemporaryDirectory(prefix="orca-mail-probe-") as directory:
        experiment_in(cases, Path(directory), observe_duplicates)


def file_receipt(path, label):
    wait_for(lambda: path.is_file() and path.stat().st_size, label, seconds=15)
    payload = json.loads(path.read_text())
    if not payload.get("ok"):
        raise RuntimeError(f"{label}: {payload.get('error', {}).get('code')}")
    return payload["result"]


def experiment_in(cases, directory, observe_duplicates):
    run_path = directory / "run.json"
    bind = shlex.join([ORCA, "orchestration", "run-create", "--objective", "Isolated Orca mail wake experiment",
                       "--environment", "local", "--json", "--full"])
    launch = shlex.join(["claude", "--model", "claude-haiku-5-5", "--effort", "low", "--plugin-dir", str(ROOT),
                         "--strict-mcp-config",
                         "--permission-mode", "dontAsk", "--allowedTools", "Bash(sleep *)",
                         "Bash(orca orchestration check *)", "--", f"Reply with only {READY}. Do not use tools."])
    handle = orca("terminal", "create", "--worktree", f"path:{ROOT}", "--title", "Orca mail wake experiment",
                  "--command", f"{bind} > {shlex.quote(str(run_path))} && {launch}")["terminal"]["handle"]
    recipient = Recipient(handle)
    sender = None
    try:
        run = file_receipt(run_path, "bind an isolated Orca Run")["run"]["id"]
        wait_for(lambda: recipient.said(READY), "Claude startup and first turn")
        wait_for(lambda: any(line.strip().startswith("❯") for line in recipient.screen()["tail"][-6:]), "idle composer")
        sender = Recipient(orca("terminal", "create", "--worktree", f"path:{ROOT}", "--title",
                                "Orca mail experiment sender")["terminal"]["handle"])
        for case in cases:
            marker = f"MAIL-PROBE-{case.upper()}"
            if case == "busy":
                recipient.type("Run exactly `sleep 12` in Bash in the foreground, then say BUSY-TURN-DONE.", enter=True)
                wait_for(lambda: any('"command":"sleep 12"' in json.dumps(row, separators=(",", ":"))
                                     for row in recipient.records()), "foreground Bash started")
            if case == "draft":
                recipient.type(DRAFT)
                wait_for(lambda: recipient.screen().get("draft") == DRAFT, "unsent draft visible")
            prior_wakes = recipient.plugin_wakes()
            prior_records = len(recipient.records())
            start = time.monotonic()
            receipt_path = directory / f"{case}.json"
            send = shlex.join([ORCA, "orchestration", "send", "--to", f"run:{run}", "--type", "handoff",
                               "--subject", f"Wake experiment ({case})", "--body",
                               f"After reading this message with the Orca check command, reply with only {marker}.",
                               "--environment", "local", "--json", "--full"])
            sender.type(f"{send} > {shlex.quote(str(receipt_path))}", enter=True)
            receipt = file_receipt(receipt_path, "send experiment mail")
            if case == "busy":
                time.sleep(2)
                assert not recipient.read_mail(marker) and recipient.plugin_wakes() == prior_wakes, "mail woke Claude while busy"
                assert not recipient.said("BUSY-TURN-DONE"), "busy turn had already ended"
                print("busy: mail remained unread during the running Bash command", flush=True)
            if case == "draft":
                time.sleep(5)
                assert not recipient.read_mail(marker) and recipient.plugin_wakes() == prior_wakes, "mail woke Claude with text in the composer"
                assert recipient.screen().get("draft") == DRAFT, "mail changed the user's text"
                print("draft: mail remained unread and composer text matched exactly after 5s", flush=True)
                recipient.type("\x15")
                cleared = time.monotonic()
            wait_for(lambda: recipient.read_mail(marker), f"mail read while {case}")
            plugin = recipient.plugin_wakes() - prior_wakes
            native = sum(recipient.native_notice(row, "enqueue") for row in recipient.records()[prior_records:])
            assert plugin <= 1, "the plugin queued more than one notice for the same experiment mail"
            warnings = [warning.get("code") for warning in receipt.get("warnings", []) if isinstance(warning, dict)]
            print(f"{case}: read after {time.monotonic() - start:.1f}s ({plugin} plugin, {native} Orca notices; "
                  f"receipt {warnings})", flush=True)
            if case == "draft":
                print(f"  read {time.monotonic() - cleared:.1f}s after clearing the composer", flush=True)
            if observe_duplicates:
                time.sleep(12)
                recipient.report_duplicate(prior_records, marker)
    finally:
        try:
            if observe_duplicates:
                recipient.report_usage("whole session", recipient.records())
        finally:
            try:
                if sender is not None:
                    orca("terminal", "close", "--terminal", sender.handle)
            finally:
                orca("terminal", "close", "--terminal", handle)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--observe-duplicates", action="store_true")
    parser.add_argument("cases", nargs="*", choices=("idle", "busy", "draft"))
    args = parser.parse_args()
    experiment(args.cases or ("idle", "busy", "draft"), args.observe_duplicates)
