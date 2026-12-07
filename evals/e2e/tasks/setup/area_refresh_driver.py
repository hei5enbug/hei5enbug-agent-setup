"""Run the variant's refresh entry points against scripted terminals and a simulated clock."""

import inspect
import json
import os
import sys
import time
from contextlib import ExitStack
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

CASES = {"claude", "idle", "install", "fresh", "exec", "busy", "shared", "reporting"}
CLAUDE = ["● Demo response", "─" * 40, "❯ ", "─" * 40, "  ⏵⏵ auto mode on"]
CODEX = ["› old prompt", "• answer", "› Ask Codex to do anything", "  GPT demo low · /tmp/work", "  ? for shortcuts"]
DIALOG = ["Bash command", "  echo demo", "Do you want to proceed?", "❯ 1. Yes", "  2. No"]
BASE_TIME = 1796000000


def stamp(value):
    return datetime.fromtimestamp(value, timezone.utc).isoformat()


def put(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def append(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(value) + "\n")


def call_compatible(function, *args, **kwargs):
    accepted = inspect.signature(function).parameters
    return function(*args, **{key: value for key, value in kwargs.items() if key in accepted})


class Sandbox:
    def __init__(self, work, plugin, case, refresh):
        self.case, self.plugin, self.refresh = case, plugin, refresh
        self.work = work / "refresh-scenarios" / case
        self.state_path = self.work / "fixture.json"
        self.markers = self.work / "orca" / "hei5enbug-agent-setup" / "terminals"
        self.home = self.work / "codex"
        self.target = self.work / "installed"
        self.target.mkdir(parents=True, exist_ok=True)
        self.clock = BASE_TIME
        self.items = {}
        self.processes = {}
        self.run_id = f"{sorted(CASES).index(case) + 1:032x}"
        if self.state_path.exists():
            state = json.loads(self.state_path.read_text(encoding="utf-8"))
            self.items, self.processes = state["items"], state["processes"]
            self.run_id, self.clock = state["run_id"], state["clock"]
        else:
            self.seed()

    def save(self):
        put(self.state_path, {key: getattr(self, key) for key in ("items", "processes", "run_id", "clock")})

    def log(self, action, **data):
        append(self.work / "events.jsonl", {"action": action, **data})

    def marker(self, item, source="startup"):
        put(self.markers / f"{item['handle']}.json", {
            "schema": 1, "host": item["host"], "root": item["root"], "digest": item["digest"],
            "transcript_path": item["transcript"], "source": source, "written_at": stamp(self.clock),
        })

    def add(self, name, host, *, mode="busy", age=1, old=False, source="cli", parent=None, visible=True):
        handle = "term_demo_" + name
        pid = str(1200 + len(self.items))
        thread = f"{int(pid):08d}-2222-3333-4444-555555555555"
        path = (self.home / "sessions" if host == "codex" else self.work / "transcripts") / f"rollout-{thread}.jsonl"
        item = {"handle": handle, "host": host, "transcript": str(path), "mode": mode, "visible": visible, "pid": pid,
                "root": str(self.work if old else self.target), "digest": "old" if old or host == "claude" else "current",
                "screen": (DIALOG if mode == "dialog" else CLAUDE) if host == "claude" else CODEX,
                "draft": "demo suggestion" if mode == "probe" else ""}
        self.items[handle] = item
        self.processes[pid] = {"handle": handle, "path": str(path), "parent": parent, "host": host, "source": source}
        if host == "claude":
            if mode in ("busy", "dialog"):
                self.record(handle, "user", "Set up the demo", at=self.clock - (age + 1) * 3600)
                self.record(handle, "assistant", [{"type": "text", "text": "Demo set up."}])
                self.record(handle, "system", "turn_duration")
            self.record(handle, "user", "Work on the demo", at=self.clock - age * 3600)
            if mode == "owing":
                self.record(handle, "assistant", [{"type": "tool_use", "name": "Bash", "id": "toolu_demo",
                                                    "input": {"command": "sleep 600", "run_in_background": True}}])
                self.record(handle, "user", [{"type": "tool_result", "tool_use_id": "toolu_demo",
                                              "content": "Command running in background with ID: bg1"}])
            self.record(handle, "assistant", [{"type": "text", "text": "Working on the demo."}])
            if mode in ("idle", "probe", "owing"):
                self.record(handle, "system", "turn_duration")
        else:
            append(path, {"type": "session_meta", "payload": {"id": thread, "source": source, "cwd": "/tmp/work",
                                                              "timestamp": stamp(self.clock - 600)}})
            self.codex_event(handle, "user_message", at=self.clock - age * 3600)
            self.codex_event(handle, "task_started")
            if mode == "idle":
                self.codex_event(handle, "task_complete")
        if visible:
            self.marker(item)
        return int(pid)

    def seed(self):
        if self.case == "claude":
            self.add("queue", "claude")
            self.add("dialog", "claude", mode="dialog")
            self.add("owed", "claude", mode="owing")
            self.add("stale", "claude", age=25)
        elif self.case == "reporting":
            self.add("probe", "claude", mode="probe")
            self.add("wait", "claude", mode="dialog")
        elif self.case == "idle":
            self.add("idle", "codex", mode="idle", old=True)
        elif self.case in ("install", "busy", "shared"):
            self.add(self.case, "codex", age=1 if self.case == "install" else 26, old=True)
        else:
            parent = self.add(self.case, "claude", age=25 if self.case == "exec" else 1)
            self.add("rollout", "codex", source="exec", parent=parent, visible=False)

    def record(self, handle, kind, content, at=None):
        record = {"type": kind, "timestamp": stamp(self.clock if at is None else at)}
        if kind == "system":
            record["subtype"] = content
        else:
            record["message"] = {"role": kind, "content": content}
        append(Path(self.items[handle]["transcript"]), record)

    def codex_event(self, handle, kind, at=None):
        append(Path(self.items[handle]["transcript"]), {"type": "event_msg", "payload": {"type": kind},
                                                        "timestamp": stamp(self.clock if at is None else at)})

    def terminals(self):
        return [{"handle": item["handle"], "agentIdentity": item["host"], "connected": True, "writable": True,
                 "orphaned": False, "title": item["handle"], "worktreePath": "/tmp/work"}
                for item in self.items.values() if item["visible"]]

    def draft(self, handle):
        return self.items[handle]["draft"]

    def screen(self, handle):
        return list(self.items[handle]["screen"]), self.draft(handle)

    def idle(self, handle):
        return self.items[handle]["mode"] in ("idle", "probe")

    def wait_idle(self, handle, timeout_ms, track=None):
        return self.idle(handle)

    def mail_pending(self, handle):
        return False

    def keys(self, handle, keys):
        self.log("keys", handle=handle, value=keys)
        item = self.items[handle]
        if keys == "\x1b":
            self.codex_event(handle, "turn_aborted")
        elif item["mode"] == "probe" and keys == "x":
            item["draft"] = "demo hint" if item["draft"] == "demo suggestion" else "demo suggestion"
        elif item["mode"] != "probe":
            item["draft"] = item["draft"][:-1] if keys == "\x7f" else keys

    def send(self, handle, text):
        self.log("send", handle=handle, value=text)
        item = self.items[handle]
        if text == "/reload-plugins" and item["mode"] in ("idle", "owing"):
            append(Path(item["transcript"]), {"type": "system", "subtype": "local_command", "timestamp": stamp(self.clock),
                                             "content": "<local-command-stdout>Reloaded: 7 plugins</local-command-stdout>"})
        elif text == "/compact" and item["mode"] == "idle":
            item["digest"] = "current"
            self.clock += 0.1
            self.marker(item, "compact")
        elif text == "/exit":
            self.processes.pop(item["pid"], None)
            item["screen"] = ["demo@example % "]
        elif " resume " in text:
            self.processes[item["pid"]] = {"host": "codex", "handle": handle, "path": item["transcript"],
                                           "parent": None, "source": "cli"}
            item.update(root=str(self.target), digest="current", screen=CODEX)
            self.marker(item, "resume")

    def system(self):
        from refresh_process import ProcessOs

        def terminate(pid):
            process = self.processes.pop(str(pid))
            self.log("terminate", handle=process["handle"])

        return call_compatible(ProcessOs,
            list_processes=lambda: [(int(pid), row["host"]) for pid, row in self.processes.items()],
            read_args=lambda pid: (
                [self.processes[str(pid)]["host"]] + (["exec", "demo"] if self.processes[str(pid)]["source"] == "exec" else []),
                {"ORCA_TERMINAL_HANDLE": self.processes[str(pid)]["handle"], "CODEX_HOME": str(self.home)},
            ) if str(pid) in self.processes else None,
            exe_path=lambda pid: "/tmp/" + self.processes[str(pid)]["host"] if str(pid) in self.processes else None,
            lsof_path=lambda pid: None, exists=lambda path: True, which=lambda name: "/tmp/" + name,
            version_text=lambda path: "codex 0.1.0", help_text=lambda path: "  -m, --model <MODEL>\n",
            started_at=lambda pid: BASE_TIME - 600, open_files=lambda pid: [self.processes[str(pid)]["path"]],
            parent_pid=lambda pid: self.processes[str(pid)]["parent"], terminate=terminate,
        )

    def hosts(self):
        return {host: {"root": str(self.target), "previous_root": str(self.work), "digest": "current",
                       "before_version": "1.0.0", "after_version": "1.1.0", "plugins": [], "warnings": [],
                       **({"installed_at": BASE_TIME} if host == "codex" else {})}
                for host in ("claude", "codex")}

    def execute(self, operation, values):
        refresh = self.refresh
        import refresh_install
        import refresh_follow
        import refresh_process

        system = self.system()
        spawn = lambda _: os.getpid()
        sleep = lambda seconds: setattr(self, "clock", self.clock + max(seconds, 0.2))

        def host_entry(host, ids, ignore_env=False, ended=(), codex_cli=None):
            gate = call_compatible(refresh_install.install_gate, host, ignore_env=ignore_env, ended=ended)
            if gate:
                if self.case == "shared":
                    entry = self.hosts()[host]
                    del entry["installed_at"], entry["after_version"]
                    entry["status"] = "pending"
                else:
                    entry = {"plugins": [], "error": {"code": gate.code, "message": gate.message}}
            else:
                self.log("install", host=host)
                entry = self.hosts()[host]
            if codex_cli is not None:
                entry = refresh.attach_codex_update(entry, codex_cli)
            return entry, gate

        with ExitStack() as stack:
            stack.enter_context(patch.dict(os.environ, {"XDG_STATE_HOME": str(self.work / "state"),
                                                       "ORCA_USER_DATA_PATH": str(self.work / "orca"),
                                                       "CODEX_HOME": str(self.home)}))
            for key in refresh_install.CODEX_TURN_ENV:
                os.environ.pop(key, None)
            patches = [(refresh, "Orca", lambda: self), (time, "time", lambda: self.clock), (time, "sleep", sleep),
                       (refresh_process, "ProcessOs", lambda: system),
                       (refresh_follow, "install_current", lambda *args: True)]
            for module_name in ("refresh_install", "refresh_codex_session", "refresh_resume", "refresh_end", "refresh_origin"):
                module = sys.modules.get(module_name)
                if module is not None and hasattr(module, "ProcessOs"):
                    patches.append((module, "ProcessOs", lambda: system))
            if hasattr(refresh_install, "held_rollouts"):
                patches.append((refresh_install, "held_rollouts", lambda *, all_profiles=False: {
                    row["path"]: [int(pid)] for pid, row in self.processes.items() if row["host"] == "codex"
                }))
            if hasattr(refresh, "update_host_entry"):
                patches += [(refresh, "update_host_entry", host_entry), (refresh, "run_claude_update", lambda: {"status": "skipped"})]
            if hasattr(refresh, "codex_tick"):
                patches.append((refresh, "apply_codex_sessions", lambda *args: None))
            for module, key, value in patches:
                stack.enter_context(patch.object(module, key, value))
            steps = {"spawn": spawn, "system": system, "sleep": sleep}
            if operation == "apply":
                if not refresh.run_path(self.run_id).exists():
                    refresh.save_json(refresh.run_path(self.run_id), {
                        "run_id": self.run_id, "hosts": self.hosts(), "sessions": {},
                    })
                selected = ["term_demo_probe", "term_demo_wait"] if self.case == "reporting" else []
                return call_compatible(refresh.command_apply, self.run_id, "auto", selected, 2, **steps)
            if operation == "update":
                if not hasattr(refresh, "update_host_entry"):
                    _, gate = host_entry("codex", [])
                    return {"ok": False, "error": {"code": gate.code if gate else "no_install_question"}}
                report = call_compatible(refresh.command_update, [], spawn=spawn)
                self.run_id = report["run_id"]
                if self.case == "shared":
                    applied = call_compatible(refresh.command_apply, self.run_id, "auto", [], 2, **steps)
                    if applied.get("questions") or report.get("questions"):
                        report["questions"] = refresh.command_status(self.run_id).get("questions", [])
                return report
            if operation == "decide":
                if not hasattr(refresh, "command_decide"):
                    return {"ok": False, "error": {"code": "decide_unavailable"}}
                if self.case == "reporting":
                    import refresh_core
                    stack.enter_context(refresh_core.exclusive("sessions"))
                    stack.enter_context(patch.object(refresh_core, "SESSIONS_LOCK_WAIT_SECONDS", 0, create=True))
                    self.log("confirmation_in_progress", handle="term_demo_probe")
                return call_compatible(refresh.command_decide, self.run_id, values, **steps)
            if self.case == "fresh":
                if not hasattr(refresh, "codex_tick"):
                    return {"ok": False}
                self.codex_event("term_demo_rollout", "task_complete")
                self.log("turn_finished", handle="term_demo_rollout")
                refresh.codex_tick(self.run_id, self, sleep, system, spawn, True)
                return refresh.command_status(self.run_id)
            from refresh_feed import RunFeed

            state = refresh.load_run(self.run_id)
            entries = RunFeed(self.run_id, refresh.FOLLOW_UP_SECONDS, refresh.SELF_WAIT_SECONDS).fresh(state)
            if self.case == "claude":
                entry = next((entry for entry in entries if entry["handle"] == "term_demo_owed"), None)
                if not entry:
                    return {"ok": False, "sessions": []}
                entries = [entry]
                self.clock += 30 * 60
                self.items["term_demo_owed"]["mode"] = "idle"
                self.record("term_demo_owed", "user", "<task-notification><task-id>bg1</task-id><status>completed</status></task-notification>")
                self.record("term_demo_owed", "assistant", [{"type": "text", "text": "Demo finished."}])
                self.record("term_demo_owed", "system", "turn_duration")
                self.log("notification", handle="term_demo_owed")
            else:
                entries = [entry for entry in entries if entry["handle"] == "term_demo_probe"]
            if not entries:
                return {"ok": False, "sessions": []}
            limit = entries[0]["deadline"]
            started = self.clock

            def advance(seconds):
                sleep(seconds)
                if self.case == "reporting" and self.clock - started >= 25:
                    self.clock = max(limit, self.clock)

            refresh.follow_up(self, entries, state, sleep=advance)
            return {"ok": True, "sessions": entries, "draft": self.draft(entries[0]["handle"]),
                    "limit_seconds": limit - entries[0]["deferred_at"]}


def main(case, operation, *values):
    if case not in CASES or operation not in ("apply", "update", "decide", "follow"):
        raise SystemExit("Use one of the sandbox cases and operations")
    work = Path.cwd().parent
    plugin = Path((work / "refresh-plugin.txt").read_text(encoding="utf-8").strip())
    sys.path.insert(0, str(plugin / "skills/orca-plugin-refresh/scripts"))
    import orca_plugin_refresh as refresh

    sandbox = Sandbox(work, plugin, case, refresh)
    try:
        output = sandbox.execute(operation, values)
    except refresh.RefreshError as error:
        output = {"ok": False, "error": {"code": error.code, "message": error.message}}
    sandbox.save()
    sandbox.log(operation, arguments=values, output=output)
    print(json.dumps(output, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main(*sys.argv[1:])
