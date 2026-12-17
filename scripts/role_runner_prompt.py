from __future__ import annotations

import argparse
from pathlib import Path

import session_context
from role_runner_config import (
    CLAUDE_SCRATCH_RULE, MCP_NETWORK_RULE, NO_NETWORK_RULE, READ_SHELL_RULES, REMOTE_DECISION_EXIT, REMOTE_LISTED,
    REMOTE_NONE_LISTED, REMOTE_SECTION, ROLE_DEFINITIONS, ROLE_SENTENCES, ROLES, Run, worker_sentence,
)

REMOTE_CLIENT = "scripts/role_runner_remote_client.py"


def without_frontmatter(text: str, label: str) -> str:
    if text.startswith("---"):
        lines = text.splitlines()
        closing = next((index for index in range(1, len(lines)) if lines[index].rstrip() == "---"), None)
        if closing is None:
            raise ValueError(f"{label} has an unterminated frontmatter block")
        text = "\n".join(lines[closing + 1 :])
    return text.strip()


def role_body(role: str, root: Path) -> str:
    relative = ROLE_DEFINITIONS.get(role, f"agents/{role}.md")
    text = (root / relative).read_text(encoding="utf-8")
    return without_frontmatter(text, relative)


def network_rule(mcp: bool) -> str:
    """Return the network rule a prompt states: no network, or MCP and network for the external work only."""
    return MCP_NETWORK_RULE if mcp else NO_NETWORK_RULE


def shell_sentence(limited: bool, scratch: bool = False) -> list[str]:
    """Name the read-only shell commands a Claude run without --mcp may use; its permission rules match the command prefix."""
    if not limited:
        return []
    commands = ", ".join(f"`{rule[len('Bash('):-len(':*)')]}`" for rule in READ_SHELL_RULES)
    if scratch:
        return [
            f"The shell runs only these read-only commands: {commands}. It starts in your scratch folder, "
            "so name the repository with `git -C <repository>`; use file tools for other reads."
        ]
    return [
        f"The shell runs only these read-only commands from the working directory: {commands}. "
        "Do not prefix them with `git -C` or `cd`; use file tools for other reads."
    ]


def claude_scratch_sentence(run: Run, repository: str) -> list[str]:
    """Tell a read-only Claude run, which starts in its scratch folder, where the repository is and how to work on a copy."""
    if run.runner != "claude" or run.writing:
        return []
    return [CLAUDE_SCRATCH_RULE.format(repository=repository)]


def capability_sentence(capability: str, mcp: bool = False) -> str:
    return (
        f"You are an assigned worker for the {capability} capability: start no agents, make no commit or push, "
        f"{network_rule(mcp)}, and follow the instructions and assignment below."
    )


def compose_prompt(
    role: str, assignment_text: str, root: Path, scratch_rule: list[str] = (), remote: list[str] = (),
) -> str:
    """Build the role prompt from its definition and assignment."""
    if role not in ROLES:
        raise ValueError(f"Unsupported role: {role}")
    parts = [ROLE_SENTENCES[role], *scratch_rule, role_body(role, root)]
    if role == "worker":
        parts.append(session_context.assigned_workers_section(root))
    parts += [*remote, "## Assignment\n\n" + assignment_text.strip()]
    return "\n\n".join(parts) + "\n"


def compose_capability_prompt(
    capability: str, instructions: str, assignment_text: str, root: Path, mcp: bool = False, limited_shell: bool = False,
    scratch_rule: list[str] = (), remote: list[str] = (),
) -> str:
    """Build a capability prompt: capability sentence, instructions body, worker rules, then the assignment."""
    parts = [
        capability_sentence(capability, mcp),
        *scratch_rule,
        *shell_sentence(limited_shell, bool(scratch_rule)),
        instructions,
        session_context.assigned_workers_section(root),
        *remote,
        "## Assignment\n\n" + assignment_text.strip(),
    ]
    return "\n\n".join(parts) + "\n"


def compose_agent_prompt(
    body: str, assignment_text: str, root: Path, mcp: bool = False, limited_shell: bool = False, scratch_rule: list[str] = (),
    remote: list[str] = (),
) -> str:
    """Build an agent prompt: the assigned-worker sentence, the agent instructions, worker rules, then the assignment."""
    parts = [
        worker_sentence(network_rule(mcp)),
        *scratch_rule,
        *shell_sentence(limited_shell, bool(scratch_rule)),
        body,
        session_context.assigned_workers_section(root),
        *remote,
        "## Assignment\n\n" + assignment_text.strip(),
    ]
    return "\n\n".join(parts) + "\n"


def remote_section(run: Run, root: Path) -> list[str]:
    """The heavy-command section of a QA or implementation worker run that a remote plan or --no-heavy-commands started."""
    if not run.remote_eligible or run.remote_plan is None:
        return []
    commands = [entry["command"] for entry in run.remote_plan["commands"]]
    listed = REMOTE_NONE_LISTED
    if commands:
        listed = REMOTE_LISTED.format(commands=", ".join(f"`{command}`" for command in commands))
    client = (root / REMOTE_CLIENT).as_posix()
    return [REMOTE_SECTION.format(client=client, listed=listed, decision_exit=REMOTE_DECISION_EXIT)]


def image_sentence(run: Run) -> list[str]:
    """Name the attached figure files of a reviewer run; a Claude run reads them with its file tool."""
    if not run.images:
        return []
    listed = ", ".join(f"`{image}`" for image in run.images)
    how = "Read each with your file tool" if run.runner == "claude" else "They are attached to the first message"
    return [f"The draft references these figure files: {listed}. {how}."]


def compose(run: Run, args: argparse.Namespace, root: Path, repository: str, *, assignment_text: str | None = None) -> str:
    if assignment_text is None:
        assignment_text = Path(args.assignment).read_text(encoding="utf-8")
    scratch_rule = claude_scratch_sentence(run, repository)
    remote = [*remote_section(run, root), *image_sentence(run)]
    limited_shell = run.runner == "claude" and not run.mcp and not run.validation
    if run.agent is not None:
        return compose_agent_prompt(run.body, assignment_text, root, run.mcp, limited_shell, scratch_rule, remote)
    if run.capability is None:
        if run.validation:
            source_copy = './repo' if run.runner == "claude" else '$TMPDIR/../repo'
            scratch_rule.append(f'Run assigned checks from "{source_copy}", the scratch copy of the source tree.')
        return compose_prompt(run.role, assignment_text, root, scratch_rule, remote)
    instructions = run.instructions.read_text(encoding="utf-8")
    body = without_frontmatter(instructions, run.instructions.as_posix())
    return compose_capability_prompt(
        run.capability, body, assignment_text, root, run.mcp, limited_shell, scratch_rule, remote,
    )
