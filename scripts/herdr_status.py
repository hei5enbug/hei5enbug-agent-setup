"""The worktree status hook in a Herdr terminal: tab title, created worktrees and terminals, and cleanup."""

from __future__ import annotations

import os

import herdr_command
import herdr_terminals
import herdr_window
import orca_status_hook as hook

RENAME = '`herdr-app do tab.rename --id {tab} --name "<ticket key> <short summary>"`'
TITLE_REASON = "This session's Herdr tab has no title for its task. Run {rename}, {end}"


def record_title(event: dict, state: hook.State) -> None:
    """Remember the literal name this session gave its own tab."""
    command = herdr_terminals.command_of(event)
    if "tab.rename" not in command or '"error"' in hook.response_text(event):
        return
    for call, _ in herdr_command.calls(command):
        name = call.value("--name") if call.action == "tab.rename" else None
        if name and "$" not in name and "`" not in name and call.value("--id") == herdr_window.tab_of(os.environ["HC_TERMINAL_ID"]):
            state.tab_title = " ".join(name.split())
            state.save()


def record_space(event: dict, state: hook.State) -> None:
    """Remember a space this session opened, with the folder it opened it for."""
    calls = [call for call, _ in herdr_command.calls(herdr_terminals.command_of(event)) if call.action == "space.new"]
    if len(calls) != 1 or not calls[0].folder or calls[0].machine:
        return
    created = next((item["space"] for item in hook.json_objects(hook.response_text(event)) if isinstance(item.get("space"), str)), None)
    if created:
        folder = os.path.realpath(os.path.join(str(event.get("cwd") or os.sep), os.path.expanduser(calls[0].folder)))
        state.spaces = [*state.spaces, {"id": created, "folder": folder}][-50:]
        state.save()


def title_reminder(event: dict, state: hook.State) -> str | None:
    if state.tab_title or "R4" in state.fired or not isinstance(event.get("transcript_path"), str):
        return None
    turns = hook.read_turns(event["transcript_path"])
    if not any(turn.tools for turn in turns):
        return None
    tab = herdr_window.tab_of(os.environ["HC_TERMINAL_ID"])
    if tab is None or not state.mark("R4"):
        return None
    return TITLE_REASON.format(rename=RENAME.format(tab=tab), end=hook.END_TURN)


def handle_event(name: str, event: dict, state: hook.State) -> dict | None:
    output = None
    stage_ended = False
    if name == "PreToolUse":
        hook.record_git(name, event, state)
        return None
    if name == "Stop":
        herdr_terminals.keep_mentioned(event.get("last_assistant_message"), state)
        if event.get("stop_hook_active") is not True and (reason := title_reminder(event, state)):
            output = hook.stop_output(reason)
    elif name == "PostToolUse":
        stage_ended = hook.record_git(name, event, state)
        if herdr_command.names_herdr(herdr_terminals.command_of(event)):
            herdr_terminals.record_terminal(event, state, hook.response_text(event))
            record_title(event, state)
            record_space(event, state)
    else:
        output = hook.title_context(state)
    user, context = hook.cleanup_step(name, event, state, stage_ended, herdr=True)
    return hook.with_notices(output, name, user, context)


def terminal_action(verb: str, target: str, state: hook.State) -> str | None:
    """Close or keep a recorded terminal for the session; return the reason when nothing was done."""
    record = herdr_terminals.owned(state, target)
    if record is None:
        return f"this session recorded no Herdr terminal {target} from `hc run --bg`"
    if verb == "keep-terminal":
        record["keep"] = True
        return None if state.save() else "the record could not be saved"
    return herdr_terminals.unclosed_reason(state, record, finished=True)
