from __future__ import annotations

import json
import pytest

from test_session_overview import FakeOrca, NOW_MS, agent, ok, run, worktree

LOCAL = "local"
PROMPT = "demo % "
RIGHT_PROMPT = "demo \ue0b0 ls         12:34 \ue0b0"


class ShellOrca(FakeOrca):
    def __init__(self, tmp_path, mapped=True):
        self.rows = []
        self.processes = {}
        self.screens = {}
        self.screen_rows = {}
        self.streams = {}
        self.wts = {}
        self.closed = []
        self.dirty = set()
        self.pushed = set()
        self.show_changes = {}
        self.first_page = None
        self.mapped = mapped
        self.tmp_path = tmp_path
        super().__init__(ps=[], listed=[])

    def shell(self, name, worktree_name=None, **fields):
        worktree_name = worktree_name or name
        wt = self.wts.setdefault(worktree_name, worktree(
            worktree_name, [], lineage={"createdAt": NOW_MS - 600_000}
        ))
        n = len(self.rows) + 101
        row = {
            "handle": f"term_{name}", "worktreeId": wt["worktreeId"], "worktreePath": wt["path"],
            "tabId": f"tab-{n}", "leafId": f"leaf-{n}", "ptyId": f"pty-{n}", "incarnationId": f"start-{n}",
            "executionHostId": LOCAL, "connected": True, "writable": True, "orphaned": False,
            "lastOutputAt": NOW_MS - 120_000, **fields,
        }
        wt["liveTerminalCount"] += 1
        self.rows.append(row)
        self.processes[n] = (10, f"ttys{n}", "zsh", "-zsh")
        self.screens[row["handle"]] = [PROMPT]
        self.streams[row["handle"]] = ["some earlier output", PROMPT]
        return row

    def first_shell(self, name):
        row = self.shell(name, lastOutputAt=NOW_MS - 599_600)
        self.streams[row["handle"]] = [PROMPT]
        return row

    def child(self, shell, name, args=None):
        parent = 101 + self.rows.index(shell)
        self.processes[1000 + parent] = (parent, f"ttys{parent}", name, args or name)

    def record(self, shell, session="demo-ended"):
        folder = self.tmp_path / "hei5enbug-agent-setup" / "orca-status"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{session}.json").write_text(
            json.dumps({"terminals": [{**shell, "sessionId": session}]}), encoding="utf-8"
        )

    def __call__(self, argv):
        self.calls.append(list(argv))
        if argv[0] == "ps":
            return (0, "\n".join(f"{pid} {ppid} {tty} {comm} {args}" for pid, (ppid, tty, comm, args)
                                  in self.processes.items()), "")
        if argv[0] == "lsof":
            return 0, "".join(f"p{pid}\nn/tmp/work/shell-{pid}\n" for pid in self.processes), ""
        if argv[0] == "git":
            path = argv[argv.index("-C") + 1]
            if "status" in argv:
                return (0, " M demo.txt\n" if path in self.dirty else "", "")
            if "rev-list" in argv:
                return 0, "0\n" if path in self.pushed else "1\n", ""
            if "merge-base" in argv:
                return 1, "", ""
            raise AssertionError(argv)
        verb = tuple(argv[1:3])
        if verb == ("repo", "list"):
            return ok({"repos": []})
        if verb == ("worktree", "ps"):
            return ok({"worktrees": list(self.wts.values()), "truncated": False})
        if verb == ("worktree", "list"):
            return ok({"worktrees": [{**wt, "id": wt["worktreeId"]} for wt in self.wts.values()]})
        if verb == ("diagnostics", "memory"):
            sessions = [{"paneKey": f"{r['tabId']}:{r['leafId']}", "sessionId": r["ptyId"], "pid": n}
                        for n, r in enumerate(self.rows, 101)] if self.mapped else []
            return ok({"worktrees": [{"sessions": sessions}]})
        if verb == ("ports", "--worktree"):
            return ok({"ports": []})
        if verb == ("terminal", "list"):
            rows = self.rows
            if self.first_page is not None and "--limit" not in argv and "--worktree" not in argv:
                return ok({"terminals": rows[:self.first_page], "totalCount": len(rows), "truncated": True})
            if "--worktree" in argv:
                selector = argv[argv.index("--worktree") + 1]
                rows = [row for row in rows if selector == f"id:{row['worktreeId']}"]
            return ok({"terminals": rows, "truncated": False})
        handle = argv[argv.index("--terminal") + 1]
        row = next(r for r in self.rows if r["handle"] == handle)
        if verb == ("terminal", "show"):
            return ok({"terminal": {**row, **self.show_changes}})
        if verb == ("terminal", "read"):
            screen = "--screen" in argv
            lines = (self.screens if screen else self.streams)[handle]
            if lines is None:
                return 1, "", "screen read failed"
            return ok({"terminal": {"handle": handle, "status": "running", "tail": lines,
                                    "source": "screen" if screen else "stream",
                                    "tailRows": self.screen_rows.get(handle) if screen else None,
                                    "truncated": False, "limited": False}})
        if verb == ("terminal", "close"):
            self.closed.append(handle)
            return ok({"close": {"handle": handle, "ptyKilled": True}})
        raise AssertionError(argv)


@pytest.mark.parametrize("mapped", [True, False])
def test_overview_lists_shells_and_only_preselects_proven_idle_candidates(tmp_path, mapped):
    """남은 로컬 셸을 보여 주되 안전이 확인된 셸만 미리 선택한다."""
    # given
    fake = ShellOrca(tmp_path, mapped)
    fake.first_shell("new")
    main = fake.shell("main")
    fake.wts["main"]["isMainWorktree"] = True
    fake.shell("orphan", orphaned=True)
    right_prompt = fake.shell("right-prompt", orphaned=True)
    fake.screens[right_prompt["handle"]] = [RIGHT_PROMPT]
    fake.shell("restored", lastOutputAt=None)
    fake.record(fake.shell("recorded"))
    fake.record(fake.shell("owner-running"), "demo-live")
    fake.wts["stale-agent"] = worktree("stale-agent", [agent(
        "stale-tab:stale-leaf", state="done", providerSession={"id": "demo-ended"}
    )])
    neighbor = fake.shell("neighbor", "busy", orphaned=True)
    known = fake.shell("known-agent", "busy", agentIdentity="claude")
    fake.wts["busy"]["agents"] = [agent(f"{known['tabId']}:{known['leafId']}",
                                          providerSession={"id": "demo-live"})]
    fake.child(known, "claude", "claude --session-id demo-live")
    hidden = fake.shell("hidden-agent", "hidden")
    fake.child(hidden, "codex", "codex resume demo-hidden")
    fake.shell("remote", executionHostId="ssh:example")
    eligible = fake.first_shell("pushed")
    fake.pushed.add(eligible["worktreePath"])
    # when
    _, data, _ = run(fake, {"XDG_STATE_HOME": str(tmp_path)})
    # then
    assert "shells_without_agent" in data
    rows = {row["handle"]: row for row in data["shells_without_agent"]}
    expected = {"term_new", "term_main", "term_orphan", "term_right-prompt", "term_restored", "term_recorded",
                "term_owner-running", "term_neighbor"}
    if not mapped:
        expected |= {"term_pushed", "term_hidden-agent"}
    assert set(rows) == expected
    assert {handle for handle, row in rows.items() if row["preselected"]} == (
        {"term_new", "term_orphan", "term_recorded"} if mapped else set()
    )
    assert rows[main["handle"]]["is_main_worktree"] is True
    assert rows[main["handle"]]["cwd"] == ("/tmp/work/shell-102" if mapped else None)
    assert rows[main["handle"]]["idle_minutes"] == 2
    assert rows["term_restored"]["idle_minutes"] is None
    assert rows["term_restored"]["untouched_since_create"] is None
    assert rows["term_recorded"]["created_by_session"] is True
    assert rows["term_recorded"]["creating_session_ended"] is True
    assert rows["term_owner-running"]["creating_session_ended"] is False
    assert rows[neighbor["handle"]]["agent_elsewhere_in_worktree"] is True
    assert rows["term_orphan"]["screen_lines"] == [PROMPT]
    assert rows["term_orphan"]["orphaned"] is True
    pushed = next(row for row in data["worktrees_without_agent"] if row["display_name"] == "pushed")
    assert pushed["terminal_handles"] == [eligible["handle"]]
    assert [row["handle"] for row in pushed.get("shells", [])] == ([eligible["handle"]] if mapped else [])
    assert fake.closed == []


def test_overview_extends_a_truncated_terminal_list(tmp_path):
    """기본 터미널 목록의 한도를 넘어도 뒤쪽 셸을 보여 준다."""
    # given
    fake = ShellOrca(tmp_path)
    fake.shell("first")
    fake.shell("last")
    fake.first_page = 1
    # when
    _, data, _ = run(fake, {"XDG_STATE_HOME": str(tmp_path)})
    # then
    assert [row["handle"] for row in data["shells_without_agent"]] == ["term_first", "term_last"]
    assert not data["warnings"]


@pytest.mark.parametrize("problem,reason", [
    ("typed", "screen_not_idle"), ("wrapped", "screen_not_idle"), ("output", "screen_not_idle"),
    ("right-prompt", "screen_not_idle"), ("running", "process_running"),
    ("pty", "identity_changed"), ("incarnation", "identity_changed"), ("failed_read", "screen_unreadable"),
    ("remote", "execution_host"), ("unresolved", "execution_host"), ("current", "current_terminal"),
    ("unknown_process", "process_unreadable"), ("agent", "agent_running"), ("idle", None),
])
def test_close_rechecks_every_approved_shell(tmp_path, capsys, problem, reason):
    """승인 뒤 신원과 화면과 프로세스가 확인된 로컬 셸만 닫는다."""
    # given
    from test_session_overview import overview

    fake = ShellOrca(tmp_path, mapped=problem != "unknown_process")
    fields = {"remote": "ssh:example", "unresolved": "runtime:unresolved-owner"}
    target = fake.shell("approved", executionHostId=fields.get(problem, LOCAL))
    fake.shell("unapproved")
    handle = target["handle"]
    if problem in ("typed", "output", "failed_read"):
        fake.screens[handle] = {"typed": [PROMPT + "echo draft"], "output": ["finished"], "failed_read": None}[problem]
    if problem == "wrapped":
        fake.screens[handle] = [PROMPT + "echo draft", "still typing %"]
        fake.screen_rows[handle] = [{"wrapped": False}, {"wrapped": True}]
    if problem == "right-prompt":
        fake.screens[handle] = [RIGHT_PROMPT]
    if problem in ("running", "agent"):
        fake.child(target, "codex" if problem == "agent" else "sleep")
    if problem in ("pty", "incarnation"):
        fake.show_changes[{"pty": "ptyId", "incarnation": "incarnationId"}[problem]] = "changed"
    env = {"ORCA_TERMINAL_HANDLE": handle} if problem == "current" else {}
    # when
    code = overview.main(["--close-shell", handle, target["ptyId"], target["incarnationId"]], runner=fake, env=env)
    # then
    assert code == (0 if reason is None else 1)
    assert fake.closed == ([handle] if reason is None else [])
    assert json.loads(capsys.readouterr().out) == {
        handle: {"status": "closed"} if reason is None else {"status": "skipped", "failed_check": reason}
    }


@pytest.mark.parametrize("case,count", [("eligible", 2), ("busy", 0), ("empty", 0)])
def test_report_recommends_only_items_seen_and_kept_during_cleanup(tmp_path, capsys, case, count):
    """세션 정리에서 만난 항목 중 나중에 정리할 수 있는 항목만 세어 한 줄로 안내한다."""
    # given
    from test_session_overview import overview

    fake = ShellOrca(tmp_path)
    fake.shell("unseen", orphaned=True)
    args = ["--recommend-cleanup"]
    if case != "empty":
        shell = fake.shell("main")
        fake.wts["main"]["isMainWorktree"] = True
        child = fake.shell("finished")
        fake.pushed.add(child["worktreePath"])
        if case == "busy":
            fake.dirty.add(child["worktreePath"])
            fake.screens[shell["handle"]] = [PROMPT + "echo draft"]
        args += ["--kept-shell", shell["handle"], "--kept-shell", child["handle"],
                 "--kept-worktree", child["worktreeId"]]
    # when
    code = overview.main(args, runner=fake, env={"XDG_STATE_HOME": str(tmp_path)})
    # then
    assert code == 0
    assert capsys.readouterr().out.splitlines() == (
        ["Use orca-session-cleanup to review the 2 items kept during cleanup."] if count else []
    )
    assert fake.closed == []
