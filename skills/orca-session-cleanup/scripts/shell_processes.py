from __future__ import annotations

import os
import re

AGENTS = {"claude", "codex"}
SHELLS = {"bash", "dash", "fish", "ksh", "sh", "zsh"}
SESSION_ARGUMENT = re.compile(r"(?:^|\s)(?:--session-id[= ]|--resume[= ]|resume )([A-Za-z0-9._-]+)(?=\s|$)")


def pane_keys(row):
    keys = {row["recordedPaneKey"]} if isinstance(row.get("recordedPaneKey"), str) else set()
    if all(isinstance(row.get(field), str) for field in ("tabId", "leafId")):
        keys.add(f"{row['tabId']}:{row['leafId']}")
    return keys


def process_table(runner):
    code, out, error = runner(["ps", "-Aww", "-o", "pid=,ppid=,tty=,comm=,args="])
    if code or error.strip() or not out.strip():
        return None
    found = {}
    for line in out.splitlines():
        parts = line.split(None, 4)
        if len(parts) < 4 or not all(value.isdecimal() for value in parts[:2]):
            return None
        pid, parent, tty, command, *args = parts
        if int(pid) in found:
            return None
        found[int(pid)] = (int(parent), tty, os.path.basename(command).lstrip("-"), args[0] if args else "")
    return found


def idle_shell(command, args):
    if command not in SHELLS:
        return "process_running"
    words = args.split()
    if not words or os.path.basename(words[0]).removeprefix("-") != command:
        return "process_unreadable"
    if any(not re.fullmatch(r"-[il]+|--interactive|--login", arg) for arg in words[1:]):
        return "process_running"
    return None


def login_wrapper(args):
    words = args.split()
    if not words or os.path.basename(words[0]) != "login":
        return "process_unreadable"
    if len(words) < 2 or not re.fullmatch(r"[\w.][\w.-]*", words[-1]):
        return "process_running"
    if any(not re.fullmatch(r"-[fpql]+", arg) for arg in words[1:-1]):
        return "process_running"
    return None


class Processes:
    def __init__(self, runner, memory):
        self.table = process_table(runner)
        self.panes = {}
        self.ptys = {}
        self.pid_ptys = {}
        self.pid_panes = {}
        self.children = {}
        self.ttys = {}
        for wt in (memory or {}).get("worktrees") or []:
            if not isinstance(wt, dict) or not isinstance(wt.get("sessions", []), list):
                self.table = None
                break
            for session in wt.get("sessions", []):
                if not isinstance(session, dict):
                    self.table = None
                    break
                pid = session.get("pid")
                if type(pid) is not int or pid <= 0:
                    continue
                for key, index, reverse in (("paneKey", self.panes, self.pid_panes),
                                            ("sessionId", self.ptys, self.pid_ptys)):
                    value = session.get(key)
                    if isinstance(value, str) and value:
                        index.setdefault(value, set()).add(pid)
                        reverse.setdefault(pid, set()).add(value)
        if (memory or {}).get("truncated") or (memory or {}).get("limited"):
            self.table = None
        for pid, (parent, tty, _, _) in (self.table or {}).items():
            self.children.setdefault(parent, set()).add(pid)
            if tty not in {"?", "??", "-"}:
                self.ttys.setdefault(tty, set()).add(pid)

    def attached(self, row):
        pty = row.get("ptyId")
        panes = pane_keys(row)
        candidates = set(self.ptys.get(pty, ()))
        for key in panes:
            candidates.update(self.panes.get(key, ()))
        if len(candidates) != 1 or self.table is None:
            return None, set()
        root = next(iter(candidates))
        if (root not in self.table or (pty and self.pid_ptys.get(root) != {pty})
                or (panes and not self.pid_panes.get(root, set()) <= panes)):
            return None, set()
        attached = set()
        backlog = [root, *self.ttys.get(self.table[root][1], ())]
        while backlog:
            pid = backlog.pop()
            if pid not in attached:
                attached.add(pid)
                backlog.extend(self.children.get(pid, ()))
        return root, attached

    def check(self, root, attached, *, exiting=None):
        if root is None:
            return "process_unreadable"
        agents = {pid for pid in attached if self.table[pid][2] in AGENTS}
        if exiting:
            if len(agents) != 1 or self.table[next(iter(agents))][2] != exiting:
                return "agent_unverified"
            attached = attached - agents
        elif agents:
            return "agent_running"
        tty = self.table[root][1]
        if tty not in self.ttys or root not in attached:
            return "process_unreadable"
        if len(attached) == 2:
            wrappers = [pid for pid in attached if self.table[pid][2] == "login"]
            if len(wrappers) != 1:
                return "process_running"
            wrapper = wrappers[0]
            shell = next(iter(attached - {wrapper}))
            if self.table[shell][0] != wrapper:
                return "process_running"
            if self.table[shell][1] != tty or self.table[wrapper][1] != tty:
                return "process_unreadable"
            failed = login_wrapper(self.table[wrapper][3])
            if failed:
                return failed
        elif len(attached) == 1:
            shell = root
        else:
            return "process_running"
        if exiting and self.table[next(iter(agents))][:2] != (shell, tty):
            return "agent_unverified"
        return idle_shell(*self.table[shell][2:])

    def session_ids(self, worktrees):
        found = set()
        identified = set()
        for wt in worktrees:
            for agent in wt.get("agents") or []:
                if not isinstance(agent, dict):
                    continue
                provider = agent.get("providerSession")
                session_id = provider.get("id") if isinstance(provider, dict) else None
                if agent.get("agentType") in AGENTS and isinstance(session_id, str):
                    _, attached = self.attached({"recordedPaneKey": agent.get("paneKey")})
                    pids = {pid for pid in attached if self.table[pid][2] == agent["agentType"]}
                    if pids:
                        found.add(session_id)
                        identified.update(pids)
        complete = self.table is not None
        for pid, (_, _, command, args) in (self.table or {}).items():
            if command not in AGENTS:
                continue
            explicit = SESSION_ARGUMENT.search(args)
            if explicit:
                found.add(explicit[1])
            elif pid not in identified:
                complete = False
        return found, complete
