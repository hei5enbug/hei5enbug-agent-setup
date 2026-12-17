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
        self.screen_fields = {}
        self.stream_fields = {}
        self.extra_mappings = []
        self.confirmation = "absent"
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
            sessions = [{"paneKey": f"{r.get('tabId')}:{r['leafId']}", "sessionId": r["ptyId"], "pid": n}
                        for n, r in enumerate(self.rows, 101)] if self.mapped else []
            return ok({"worktrees": [{"sessions": sessions + self.extra_mappings}]})
        if verb == ("ports", "--worktree"):
            return ok({"ports": []})
        if verb == ("terminal", "list"):
            rows = self.rows
            if self.closed:
                if self.confirmation == "failed":
                    return 1, "", "list failed"
                if self.confirmation == "partial":
                    return ok({"terminals": [], "truncated": True})
                if self.confirmation == "malformed":
                    return ok({"terminals": [{}]})
                if self.confirmation == "absent":
                    rows = [r for r in rows if r["handle"] not in self.closed]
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
                                    "truncated": False, "limited": False,
                                    **(self.screen_fields if screen else self.stream_fields)}})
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
    ("history", None), ("login", None), ("login-job", "process_running"), ("login-agent", "agent_running"),
    ("limited", "screen_unreadable"), ("stream", "screen_unreadable"), ("draft", "screen_not_idle"),
    ("ambiguous", "process_unreadable"), ("wrong-pty", "process_unreadable"),
    ("shell-command", "process_running"), ("wrapper-command", "process_running"),
    ("wrapped-command", "process_running"), ("wrong-tty", "process_unreadable"),
    ("unrelated", "process_running"), ("unknown-args", "process_unreadable"),
    ("split", "multiple_panes"), ("unknown-tab", "terminal_unreadable"),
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
    if problem in ("history", "login", "limited", "stream", "draft"):
        fake.screen_fields = {"truncated": True, "limited": problem == "limited",
                              "source": "stream" if problem == "stream" else "screen",
                              "draft": "echo" if problem == "draft" else ""}
    if problem in ("login", "login-job", "login-agent", "wrapper-command", "wrapped-command", "wrong-tty", "unrelated"):
        args = "login -fp demo" + (" /bin/zsh -c echo" if problem == "wrapper-command" else "")
        fake.processes[101] = (10, "ttys101", "/usr/bin/login", args)
        fake.processes[201] = (1 if problem == "unrelated" else 101, "ttys202" if problem == "wrong-tty" else "ttys101",
                               "/bin/zsh", "-zsh -ic echo" if problem == "wrapped-command" else "-zsh")
        if problem in ("login-job", "login-agent"):
            fake.processes[301] = (201, "??", "codex" if problem == "login-agent" else "sleep", "demo")
    if problem in ("shell-command", "unknown-args"):
        fake.processes[101] = (10, "ttys101", "zsh", "zsh -ic" if problem == "shell-command" else "")
    if problem == "ambiguous":
        fake.extra_mappings.append({"sessionId": target["ptyId"], "pid": 102})
    if problem == "wrong-pty":
        fake.extra_mappings.append({"sessionId": "other", "pid": 101, "paneKey": "tab-101:leaf-101"})
    if problem == "split":
        fake.shell("sibling", tabId=target["tabId"])
    if problem == "unknown-tab":
        del target["tabId"]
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


def test_truncated_history_cannot_prove_a_shell_was_never_used(tmp_path):
    """현재 프롬프트가 비어 있어도 기록이 잘렸으면 미사용 셸로 판단하지 않는다."""
    # given
    fake = ShellOrca(tmp_path)
    fake.first_shell("new")
    fake.screen_fields = fake.stream_fields = {"truncated": True}
    # when
    _, data, _ = run(fake, {"XDG_STATE_HOME": str(tmp_path)})
    # then
    assert data["shells_without_agent"][0]["untouched_since_create"] is None
    assert not data["shells_without_agent"][0]["preselected"]
    assert any(call[1:3] == ["terminal", "read"] and "--screen" not in call for call in fake.calls)


class HandoffOrca(ShellOrca):
    def __init__(self, tmp_path, main=False):
        super().__init__(tmp_path)
        self.old = self.shell("old", "project", agentIdentity="claude")
        self.new = self.shell("new", "project", agentIdentity="codex")
        self.shell("other")
        self.workspace = tmp_path / "project"
        self.workspace.mkdir()
        (self.workspace / "demo.txt").write_text("keep\n", encoding="utf-8")
        self.wts["project"].update(isMainWorktree=main, path=str(self.workspace), agents=[
            agent("tab-101:leaf-101", state="done", providerSession={"id": "demo-old"}),
            agent("tab-102:leaf-102", agentType="codex", providerSession={"id": "demo-new"}),
        ])
        self.screens["term_old"] = ["──────────", "❯ ", "──────────"]
        self.child(self.old, "claude")
        self.child(self.new, "codex")
        self.after_exit = {}
        self.still_running = False
        self.args = ["--session-tab", "demo-old", "term_old", "pty-101", "start-101",
                     "--intent", "end-and-clean-up", "--replacement", "demo-new", "--handoff-complete"]
        self.env = {"ORCA_TERMINAL_HANDLE": "term_other"}

    def __call__(self, argv):
        if argv[1:3] == ["terminal", "send"]:
            self.calls.append(argv)
            assert argv[argv.index("--terminal") + 1] == "term_old"
            assert argv[argv.index("--text") + 1] == "/exit" and "--enter" in argv
            self.old.pop("agentIdentity")
            self.wts["project"]["agents"].pop(0)
            if not self.still_running:
                del self.processes[1101]
            self.screens["term_old"] = ["agent exited", PROMPT]
            self.screen_fields = {"truncated": True}
            self.show_changes = self.after_exit
            return ok({"send": {"accepted": True}})
        return super().__call__(argv)


@pytest.mark.parametrize("main", [True, False])
@pytest.mark.parametrize("confirmation", ["absent", "present", "failed", "partial", "malformed"])
def test_handoff_closes_only_the_old_tab_and_verifies_absence(tmp_path, capsys, main, confirmation):
    """인계 후 이전 세션만 정상 종료하고 새 목록에서 사라진 탭만 정리 완료로 보고한다."""
    # given
    from test_session_overview import overview

    fake = HandoffOrca(tmp_path, main)
    fake.confirmation = confirmation
    # when
    code = overview.main(fake.args, runner=fake, env=fake.env)
    # then
    assert fake.closed == ["term_old"]
    calls = [call[1:3] for call in fake.calls if call[0] == "orca"]
    send, close = calls.index(["terminal", "send"]), calls.index(["terminal", "close"])
    assert ["worktree", "ps"] in calls[:send] and ["terminal", "read"] in calls[:send]
    assert ["terminal", "read"] in calls[send + 1:close] and ["terminal", "list"] in calls[close + 1:]
    assert sum(call == ["terminal", "send"] for call in calls) == 1
    assert all(call[0] in ("orca", "ps") for call in fake.calls)
    assert [call for call in calls if call[0] == "worktree"] == [["worktree", "ps"]] * calls.count(["worktree", "ps"])
    assert fake.new["agentIdentity"] == "codex"
    assert fake.wts["project"]["branch"] == "refs/heads/feature/project"
    assert (fake.workspace / "demo.txt").read_text(encoding="utf-8") == "keep\n"
    assert code == (0 if confirmation == "absent" else 1)
    assert json.loads(capsys.readouterr().out)["term_old"]["status"] == (
        "closed" if confirmation == "absent" else "unverified"
    )


@pytest.mark.parametrize("case,reason", [
    ("sleep", "keep"), ("resume", "keep"), ("unclear", "ask"),
    ("missing", "replacement_unverified"), ("stale", "replacement_unverified"), ("incomplete", "handoff_incomplete"),
    ("working", "session_not_finished"), ("typed", "screen_not_idle"), ("background", "background_task"),
    ("current", "current_terminal"), ("split", "multiple_panes"), ("unreadable", "screen_unreadable"),
    ("handle", "identity_changed"), ("ptyId", "identity_changed"), ("incarnationId", "identity_changed"),
    ("remaining", "agent_running"), ("changed-session", "session_unverified"),
])
def test_handoff_preserves_unsafe_or_unapproved_targets(tmp_path, capsys, case, reason):
    """종료 의도가 불분명하면 먼저 묻고 안전하지 않은 탭은 사유와 함께 남긴다."""
    # given
    from test_session_overview import overview

    fake = HandoffOrca(tmp_path)
    agents = fake.wts["project"]["agents"]
    if case in ("sleep", "resume", "unclear"):
        fake.args[6] = case
    elif case == "missing":
        agents.pop()
    elif case == "stale":
        del fake.processes[1102]
    elif case == "incomplete":
        fake.args.pop()
    elif case == "working":
        agents[0]["state"] = "working"
    elif case == "changed-session":
        agents[0]["providerSession"]["id"] = "other"
    elif case == "typed":
        fake.screens["term_old"][1] += "echo draft"
    elif case == "background":
        fake.screens["term_old"].append("  1 background task")
    elif case == "current":
        fake.env["ORCA_TERMINAL_HANDLE"] = "term_old"
    elif case == "split":
        fake.shell("sibling", tabId="tab-101")
    elif case == "unreadable":
        fake.screens["term_old"] = None
    elif case == "remaining":
        fake.still_running = True
    else:
        fake.after_exit = {case: "changed"}
    # when
    code = overview.main(fake.args, runner=fake, env=fake.env)
    # then
    assert fake.closed == []
    assert sum(call[1:3] == ["terminal", "send"] for call in fake.calls) == int(
        case in ("handle", "ptyId", "incarnationId", "remaining")
    )
    assert code != 2
    result = json.loads(capsys.readouterr().out)["term_old"]
    assert result.get("failed_check", result["status"]) == reason
