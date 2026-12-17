from __future__ import annotations

import re
import time

import session_overview as overview
from shell_cleanup import (
    Processes, close_approved, current_screen, listed_terminals, local_read, local_worktree,
    pane_keys, shown_terminal, single_pane, terminal_check,
)

EXIT = {"claude": "/exit", "codex": "/quit"}
BACKGROUND = re.compile(r"\b(?:[1-9]\d* (?:background (?:task|terminal|job)|(?:running )?subagent)s?|"
                        r"monitor running|running in (?:the )?background)\b", re.I)


def session_agent(worktrees, session_id, terminals):
    matches = []
    occupied = set()
    for wt in worktrees:
        if not local_worktree(wt):
            continue
        agents = wt.get("agents") or []
        if not isinstance(agents, list):
            return None, None
        for agent in agents:
            if not isinstance(agent, dict) or not isinstance(agent.get("paneKey"), str):
                return None, None
            pane = agent["paneKey"]
            if pane in occupied:
                return None, None
            occupied.add(pane)
            provider = agent.get("providerSession")
            if not isinstance(provider, dict) or provider.get("id") != session_id:
                continue
            for terminal in terminals:
                if (terminal.get("worktreeId") == wt.get("worktreeId")
                        and pane == f"{terminal.get('tabId')}:{terminal.get('leafId')}"
                        and terminal.get("agentIdentity") == agent.get("agentType") in EXIT):
                    matches.append((agent, terminal))
    return matches[0] if len(matches) == 1 else (None, None)


def exit_check(runner, command, env, expected, session_id, replacement):
    from orca_send_guard import empty_agent_screen

    handle = expected[0]
    if handle == env.get("ORCA_TERMINAL_HANDLE"):
        return None, "current_terminal"
    ps = local_read(runner, command, "worktree", "ps", "--agent-wait")
    rows = listed_terminals(runner, command)
    if rows is None or not ps or ps.get("limited") or not overview.complete_list(ps, "worktrees"):
        return None, "session_unverified"
    agent, target = session_agent(ps["worktrees"], session_id, rows)
    if not agent or target["handle"] != handle:
        return None, "session_unverified"
    if agent.get("state") != "done" or agent.get("interrupted") or agent.get("agentWait"):
        return None, "session_not_finished"
    host = agent["agentType"]
    row = shown_terminal(runner, command, handle)
    failed = terminal_check(row, handle, env, expected, exiting=host) or single_pane(rows, row)
    if failed:
        return None, failed
    processes = Processes(runner, local_read(runner, command, "diagnostics", "memory"))
    if replacement:
        new, other = session_agent(ps["worktrees"], replacement, rows)
        if (not new or other["handle"] == handle or other.get("connected") is not True
                or other.get("executionHostId") != "local" or not other.get("ptyId")
                or other["ptyId"] == row["ptyId"] or new.get("state") not in ("working", "done")
                or new.get("interrupted")):
            return None, "replacement_unverified"
        root, attached = processes.attached(other)
        if root is None or not any(processes.table[pid][2] == new["agentType"] for pid in attached):
            return None, "replacement_unverified"
    failed = processes.check(*processes.attached(row), exiting=host)
    if failed:
        return None, failed
    screen, lines, failed = current_screen(runner, command, handle, expected)
    if failed:
        return None, failed
    if screen.get("agentIdentity", host) != host or screen.get("process"):
        return None, "agent_unverified"
    if any(BACKGROUND.search(line) for line in lines):
        return None, "background_task"
    if not empty_agent_screen(handle, {"handle": handle, "source": "screen", "tail": lines}, host):
        return None, "screen_not_idle"
    return row, None


def session_tab(runner, command, env, args):
    session_id, *identity = args.session_tab
    handle = identity[0]
    if args.intent != "end-and-clean-up":
        return {"status": "keep" if args.intent in ("sleep", "resume") else "ask"}
    if bool(args.replacement) != args.handoff_complete:
        return {"status": "skipped", "failed_check": "handoff_incomplete"}
    row, failed = exit_check(runner, command, env, tuple(identity), session_id, args.replacement)
    if failed:
        return {"status": "skipped", "failed_check": failed}
    sent = local_read(runner, command, "terminal", "send", "--terminal", handle,
                      "--text", EXIT[row["agentIdentity"]], "--enter")
    receipt = (sent or {}).get("send")
    if (not isinstance(receipt, dict) or receipt.get("accepted") is not True
            or receipt.get("handle", handle) != handle):
        return {"status": "unverified", "agent_exit": "unverified", "failed_check": "exit_unconfirmed"}
    deadline = time.monotonic() + 10
    while True:
        shown = shown_terminal(runner, command, handle)
        failed = terminal_check(shown, handle, env, tuple(identity))
        if failed != "agent_running" or time.monotonic() >= deadline:
            break
        time.sleep(0.2)
    if failed:
        return {"status": "skipped", "agent_exit": "unverified", "failed_check": failed}
    result = close_approved(runner, command, [identity], env, original_pane=pane_keys(row))[handle]
    result["agent_exit"] = "unverified" if result["status"] == "skipped" else "confirmed"
    return result
