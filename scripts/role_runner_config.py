from __future__ import annotations

import argparse
import json
import re
from dataclasses import dataclass
from pathlib import Path


ASSIGNED_ROLE_ENV = "HEI5ENBUG_ASSIGNED_ROLE"
REVIEW_MODEL_ENV = "HEI5ENBUG_REVIEW_MODEL"
PARENT_SESSION_ENV = "HEI5ENBUG_PARENT_SESSION"
QA_SERVERS_ENV = "HEI5ENBUG_QA_MCP_SERVERS"
REGISTRY_PATH = Path(__file__).resolve().parents[1] / "config" / "model-registry.json"
REGISTRY = json.loads(REGISTRY_PATH.read_text(encoding="utf-8"))
ADVISOR_AGENT = "hei5enbug-agent-setup:advisor"
ADVISOR_FALLBACKS = REGISTRY["runner"]["advisor_fallbacks"]
VALIDATION_ROLES = REGISTRY["runner"]["independent_validation"]
WORKER_ROUTES = REGISTRY["runner"]["worker_routes"]
ROLES = ("scout", "researcher", "reviewer", "worker", "advisor", *VALIDATION_ROLES)
ROLE_EFFORT = REGISTRY["runner"]["effort"]
ROLE_ENTRY = {"effort": ROLE_EFFORT, "max_effort": REGISTRY["runner"].get("max_effort")}
CODEX_SKILLS_OFF = ("-c", "skills.max_context_tokens=1")
CLAUDE_SKILLS_OFF = "--disable-slash-commands"
DEFAULT_TIMEOUT = 2700
SERVICE_TIERS = ("fast",)
DEFAULT_REVIEW_MODEL = REGISTRY["runner"]["default_review_model"]
ROLE_MODEL = REGISTRY["runner"]["role_model"]
REVIEW_MODELS = tuple(REGISTRY["runner"]["review_models"])
REVIEWER_MODELS = tuple(dict.fromkeys((*REVIEW_MODELS, REGISTRY["pins"]["gpt-sol"])))
SIMPLE_DESIGN = {entry["model"]: entry for entry in REGISTRY["runner"]["simple_design"]}
WORKER_MODELS = tuple(REGISTRY["runner"]["worker_models"])
WORKER_AGENTS = frozenset(
    name for table in (REGISTRY["claude_agents"], REGISTRY["codex_agents"]) for name, entry in table.items()
    if entry.get("role") == "worker" or name == "worker"
)
CAPABILITIES = REGISTRY["capabilities"]
HOSTS = ("claude", "codex")
WRITING_CAPABILITIES = ("implementation", "design", "language")
ROOT = Path(__file__).resolve().parents[1]
AGENT_TARGET = "agent"
ROLE_DEFINITIONS = {
    "researcher": "agents/scout.md",
    **{role: f"instructions/roles/{role}.md" for role in VALIDATION_ROLES},
}
WEB_TOOLS = ("WebSearch", "WebFetch")
MCP_TOOL_RULE = "mcp__*"
READ_SHELL_RULES = (
    "Bash(git -C:*)", "Bash(git diff:*)", "Bash(git show:*)", "Bash(git grep:*)", "Bash(git log:*)", "Bash(git cat-file:*)",
    "Bash(git ls-tree:*)", "Bash(git ls-files:*)", "Bash(git rev-parse:*)", "Bash(git merge-base:*)",
    "Bash(rg:*)", "Bash(ls:*)", "Bash(cat:*)", "Bash(head:*)", "Bash(tail:*)", "Bash(wc:*)",
)
SYNTHETIC_MODEL = "<synthetic>"
PREFLIGHT_PROMPT = "Run the shell command `true` exactly once, then reply with OK only."
GUARD_COMMAND = re.compile(r'sh "[^"]*/scripts/hook_python\.sh" approval_guard\.py')
SHELL_TOOL = "Bash"
MCP_SERVER_NAME = re.compile(r"[A-Za-z0-9_-]+")
HOST_NAMES = {"codex": "Codex", "claude": "Claude Code"}
CODEX_HOOKS_MESSAGE = "The approval guard hooks are not trusted or not enabled in Codex; trust and enable them in /hooks"
GUARD_SWITCH_MESSAGE = "The approval guard is switched off in the environment of the {host} child by {variable}={value}"
GUARD_UNKNOWN_MESSAGE = "The approval guard wrote no heartbeat in {host} and its cause is unknown; looked for {heartbeat}"
NO_NETWORK_RULE = "use no network"
MCP_NETWORK_RULE = "use MCP tools and network only for the external work the assignment names"
CODEX_NETWORK_ON = "sandbox_workspace_write.network_access=true"
SCRATCH_PREFIX = "role-runner-scratch-"
SCRATCH_PROFILE = "role-runner-scratch"
SKIP_GIT_REPO_CHECK = "--skip-git-repo-check"
SCRATCH_VARIABLES = {
    "TMPDIR": "tmp",
    "TMPPREFIX": "tmp/zsh",
    "UV_CACHE_DIR": "cache/uv",
    "XDG_CACHE_HOME": "cache/xdg",
    "PYTHONPYCACHEPREFIX": "pycache",
    "npm_config_cache": "cache/npm",
    "PIP_CACHE_DIR": "cache/pip",
}
VALIDATION_PACKAGE_HOSTS = ("pypi.org", "files.pythonhosted.org", "registry.npmjs.org")
CLAUDE_SCRATCH_RULE = (
    "Your working directory is your scratch folder, the only path your shell can write. The repository is at {repository}: "
    "read it by absolute path, and run git as `git -C {repository} <subcommand>`."
)
REMOTE_MAILBOX_ENV = "HEI5ENBUG_REMOTE_MAILBOX"
REMOTE_DECISION_EXIT = 75
REMOTE_SECTION = (
    "## Heavy commands\n\n"
    "Run every build, test, and data command through `python3 {client} run -- <command>` from the folder where you "
    "would run it, and never start such a command another way. {listed} The client runs a command here or on another "
    "host and prints its output and exit status. When it prints a decision and exits {decision_exit}, start nothing "
    "more and end your run with a result that names that decision and its options. Open any page for the user's review "
    "through Aside on this local machine, never on another host."
)
REMOTE_LISTED = "Pass a listed command with exactly this text: {commands}."
REMOTE_NONE_LISTED = "The parent listed no heavy command."


def worker_sentence(network: str) -> str:
    return (
        'You are an assigned worker under the "Assigned workers" rules: start no agents, make no commit or push, '
        f"{network}, edit only the allowed paths, and end with the changed paths, check results, and blockers."
    )


ROLE_SENTENCES = {
    "scout": (
        "You are Codex acting as a read-only scout for this session: start no agents, make no commit or push, "
        "use no network, make no edits, and return the result the assignment defines."
    ),
    "researcher": (
        "You are Codex acting as a read-only public researcher for this session: start no agents, make no commit "
        "or push, use only the web search tool and no shell network, make no edits, and return the result the "
        "assignment defines."
    ),
    "reviewer": (
        'You are an assigned reviewer under the "Assigned workers" rules: start no agents, make no commit or push, '
        "use no network, make no edits, and return findings only under the role's output contract."
    ),
    "worker": worker_sentence(NO_NETWORK_RULE),
    "advisor": "You are the assigned advisor. Use read-only tools and no network.",
    "challenger": "You are the assigned challenger. Make no edits and start no agents.",
    "qa": "You are the assigned QA worker. Keep checks and writes inside the scratch folder and start no agents.",
}
EXIT_OK = 0
EXIT_USAGE = 2
EXIT_RUN = 3
EXIT_EVIDENCE = 4
EXIT_CAP = 5


class RunnerError(Exception):
    def __init__(self, code: int, message: str, evidence: dict | None = None):
        super().__init__(message)
        self.code = code
        self.evidence = evidence or {"error": message}


class UsageError(Exception):
    pass


class Parser(argparse.ArgumentParser):
    def error(self, message: str):
        raise UsageError(message)


@dataclass(frozen=True)
class Run:
    """A validated call: the role or capability, the registry entry it resolves to, and the call options."""

    target: str
    role: str | None
    capability: str | None
    fallback: bool
    runner: str
    model: str
    effort: str
    writing: bool
    add_dirs: tuple[str, ...]
    resume: str | None
    instructions: Path | None
    agent: str | None = None
    body: str | None = None
    web_tools: tuple[str, ...] = ()
    mcp: bool = False
    user_requested: bool = False
    alternatives: tuple[dict, ...] = ()

    @property
    def validation(self) -> bool:
        return self.role == "qa"
    service_tier: str | None = None
    remote_plan: dict | None = None
    sql_additions: str = ""
    images: tuple[str, ...] = ()
    qa_servers: tuple[dict, ...] = ()

    @property
    def remote_eligible(self) -> bool:
        """A run that may start checks: QA and any implementation worker run (the implementation capability, the worker
        role, and the worker agent's fallback), by the role given, never by the assignment text."""
        return self.role in ("qa", "worker") or self.capability == "implementation" or self.agent in WORKER_AGENTS


def build_parser() -> argparse.ArgumentParser:
    parser = Parser(prog="role_runner.py", add_help=False)
    parser.add_argument("role")
    parser.add_argument("--assignment", required=True, action="append")
    parser.add_argument("--result", required=True, action="append")
    parser.add_argument("--model")
    parser.add_argument("--effort")
    parser.add_argument("--add-dir", action="append", default=[], dest="add_dirs")
    parser.add_argument("--image", action="append", default=[], dest="images")
    parser.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT)
    parser.add_argument("--host", choices=HOSTS)
    parser.add_argument("--fallback", action="store_true")
    parser.add_argument("--last-fallback", action="store_true", dest="last_fallback")
    parser.add_argument("--instructions")
    parser.add_argument("--resume")
    parser.add_argument("--name")
    parser.add_argument("--mcp", action="store_true")
    parser.add_argument("--qa-mcp", dest="qa_mcp")
    parser.add_argument("--user-requested", action="store_true", dest="user_requested")
    parser.add_argument("--author-family", choices=("claude", "gpt"))
    parser.add_argument("--hard", action="store_true")
    parser.add_argument("--main-is-opus", action="store_true")
    parser.add_argument("--worker-cell", choices=WORKER_ROUTES)
    parser.add_argument("--service-tier", choices=SERVICE_TIERS, dest="service_tier")
    parser.add_argument("--remote-plan", dest="remote_plan")
    parser.add_argument("--no-heavy-commands", action="store_true", dest="no_heavy_commands")
    return parser
