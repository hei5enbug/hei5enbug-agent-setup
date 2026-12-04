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
    code, out, _ = runner(["ps", "-Aww", "-o", "pid=,ppid=,tty=,comm=,args="])
    if code or not out.strip():
        return None
    found = {}
    for line in out.splitlines():
        parts = line.split(None, 4)
        if len(parts) < 4 or not all(value.isdecimal() for value in parts[:2]):
            return None
        pid, parent, tty, command, *args = parts
        found[int(pid)] = (int(parent), tty, os.path.basename(command).lstrip("-"), args[0] if args else "")
    return found


class Processes:
    def __init__(self, runner, memory):
        self.table = process_table(runner)
        self.panes = {}
        self.ptys = {}
        self.children = {}
        self.ttys = {}
        for wt in (memory or {}).get("worktrees") or []:
            for session in wt.get("sessions") or []:
                pid = session.get("pid")
                if type(pid) is not int or pid <= 0:
                    continue
                for key, index in (("paneKey", self.panes), ("sessionId", self.ptys)):
                    value = session.get(key)
                    if isinstance(value, str):
                        index.setdefault(value, set()).add(pid)
        for pid, (parent, tty, _, _) in (self.table or {}).items():
            self.children.setdefault(parent, set()).add(pid)
            if tty not in {"?", "??", "-"}:
                self.ttys.setdefault(tty, set()).add(pid)

    def attached(self, row):
        candidates = set(self.ptys.get(row.get("ptyId"), ()))
        for key in pane_keys(row):
            candidates.update(self.panes.get(key, ()))
        if len(candidates) != 1 or self.table is None:
            return None, set()
        root = next(iter(candidates))
        if root not in self.table:
            return None, set()
        attached = set()
        backlog = [root, *self.ttys.get(self.table[root][1], ())]
        while backlog:
            pid = backlog.pop()
            if pid not in attached:
                attached.add(pid)
                backlog.extend(self.children.get(pid, ()))
        return root, attached

    def check(self, root, attached):
        if any(self.table[pid][2] in AGENTS for pid in attached):
            return "agent_running"
        if root is None:
            return "process_unreadable"
        _, tty, command, args = self.table[root]
        if len(attached) != 1 or command not in SHELLS:
            return "process_running"
        if not args or tty not in self.ttys:
            return "process_unreadable"
        if any(not arg.startswith("-") or arg.startswith(("-c", "--command")) for arg in args.split()[1:]):
            return "process_running"
        return None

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
