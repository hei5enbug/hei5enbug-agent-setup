"""Exercise Orca mail with one isolated interactive Claude Code session."""

import argparse
import json
import os
import shlex
import subprocess
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ORCA = os.environ.get("ORCA_CLI_COMMAND") or "orca"
READY = "MAIL-PROBE-READY"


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

    def plugin_wakes(self):
        return self.enqueued_notices("Orca mail is unread.")

    def enqueued_notices(self, text):
        return sum(record.get("type") == "queue-operation" and record.get("operation") == "enqueue"
                   and text in str(record) for record in self.records())


def experiment(cases):
    if not os.environ.get("ORCA_USER_DATA_PATH"):
        raise RuntimeError("Run this probe from an Orca terminal with ORCA_USER_DATA_PATH.")
    with tempfile.TemporaryDirectory(prefix="orca-mail-probe-") as directory:
        experiment_in(cases, Path(directory))


def file_receipt(path, label):
    wait_for(lambda: path.is_file() and path.stat().st_size, label, seconds=15)
    payload = json.loads(path.read_text())
    if not payload.get("ok"):
        raise RuntimeError(f"{label}: {payload.get('error', {}).get('code')}")
    return payload["result"]


def experiment_in(cases, directory):
    run_path = directory / "run.json"
    bind = shlex.join([ORCA, "orchestration", "run-create", "--objective", "Isolated Orca mail wake experiment",
                       "--environment", "local", "--json", "--full"])
    launch = shlex.join(["claude", "--model", "claude-haiku-5-5", "--plugin-dir", str(ROOT), "--strict-mcp-config",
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
                recipient.type("unsent user draft for mail probe")
                wait_for(lambda: "unsent user draft for mail probe" in str(recipient.screen()), "unsent draft visible")
            prior_wakes = recipient.plugin_wakes()
            prior_native = recipient.enqueued_notices("orchestration message. Run `orca orchestration check")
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
            if case == "draft":
                time.sleep(5)
                assert not recipient.read_mail(marker) and recipient.plugin_wakes() == prior_wakes, "mail woke Claude with text in the composer"
                assert "unsent user draft for mail probe" in str(recipient.screen()), "mail changed the user's text"
                recipient.type("\x15")
            wait_for(lambda: recipient.read_mail(marker), f"mail read while {case}")
            plugin = recipient.plugin_wakes() - prior_wakes
            native = recipient.enqueued_notices("orchestration message. Run `orca orchestration check") - prior_native
            assert plugin <= 1, "the plugin queued more than one notice for the same experiment mail"
            warnings = [warning.get("code") for warning in receipt.get("warnings", []) if isinstance(warning, dict)]
            print(f"{case}: read after {time.monotonic() - start:.1f}s ({plugin} plugin, {native} Orca notices; "
                  f"receipt {warnings})", flush=True)
    finally:
        try:
            if sender is not None:
                orca("terminal", "close", "--terminal", sender.handle)
        finally:
            orca("terminal", "close", "--terminal", handle)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cases", nargs="*", choices=("idle", "busy", "draft"))
    args = parser.parse_args()
    experiment(args.cases or ("idle", "busy", "draft"))
