"""Constants, paths, and the injectable harness configuration."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

HARNESS_DIR = Path(__file__).resolve().parent
E2E_ROOT = HARNESS_DIR.parent
REPO_ROOT = E2E_ROOT.parents[1]
TASKS_ROOT = E2E_ROOT / "tasks"
FIXTURES_ROOT = E2E_ROOT / "fixtures"
VARIANTS_ROOT = E2E_ROOT / "variants"
STATE_ROOT = Path.home() / ".local/state/hei5enbug-agent-setup"
DEFAULT_RUN_ROOT = STATE_ROOT / "harness-eval/runs"
MEASURE_LOCK = STATE_ROOT / "measure.lock"
MEASURE_LOCK_HOLDER_ENV = "HEI5ENBUG_MEASURE_LOCK_HOLDER_PID"

HOST_CLAUDE = "claude"
HOST_CODEX = "codex"
HOSTS = (HOST_CLAUDE, HOST_CODEX)
AGENT_MODEL = "claude-opus-5-6"
AGENT_EFFORT = "high"
CODEX_MODEL = "gpt-6.1-sol"
CODEX_EFFORT = "high"
MAIN_MODELS = {HOST_CLAUDE: AGENT_MODEL, HOST_CODEX: CODEX_MODEL}
MODEL_CAP = frozenset({"claude-opus-5-6", "claude-sonnet-5-6", "claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5", "gpt-6.1-sol", "gpt-6.1-terra", "gpt-6.2-sol", "gpt-6-luna", "gpt-5.6-luna", "gpt-6.3-astra"})
PLUGIN_NAME = "hei5enbug-agent-setup"
PLUGIN_MANIFEST_PATH = ".claude-plugin/plugin.json"
CLAUDE_OPTION_PREFIX = "CLAUDE_PLUGIN_OPTION_"
INSTALLED_PLUGIN_KEY = "hei5enbug-agent-setup@hei5enbug"
INSTALLED_PLUGINS_RECORD = "plugins/installed_plugins.json"
INLINE_PLUGIN_SOURCE = "hei5enbug-agent-setup@inline"
MOD_MARKER = "hei5enbug-agent-setup mod: role pinning active"
APPROVER_SERVER = "eval_approver"
APPROVER_TOOL = "mcp__eval_approver__approve"
REMOVED_ENV_PREFIX = "ORCA_"
REMOVED_ENV_NAMES = frozenset({
    "CLAUDE_CODE_PLUGIN_CACHE_DIR", "CLAUDE_CODE_PLUGIN_DIRS", "CLAUDE_PLUGIN_ROOT", "PLUGIN_ROOT", "CLAUDE_ENV_FILE",
    "HEI5ENBUG_PARENT_SESSION",
    "CLAUDE_CODE_SESSION_ID", "CODEX_SESSION_ID", "CODEX_THREAD_ID",
})
CLAUDE_SETTING_SOURCES = "project,local"
CLAUDE_INSTRUCTION_ENV = {"CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"}
CLAUDE_INSTRUCTION_LIMITS = (
    "managed settings and a managed CLAUDE.md of the machine still apply and have no off switch",
    "~/.claude.json, the global config, is always read",
)
INSTRUCTION_ISOLATION = {
    "setting_sources": CLAUDE_SETTING_SOURCES, "env": CLAUDE_INSTRUCTION_ENV, "known_limits": list(CLAUDE_INSTRUCTION_LIMITS),
}
ANCESTOR_INSTRUCTION_FILES = ("CLAUDE.md", "CLAUDE.local.md", "AGENTS.md", ".claude/CLAUDE.md", ".claude/AGENTS.md", ".claude/rules/**")
USER_INSTRUCTION_TYPES = frozenset({"User"})
APPROVAL_GUARD_OFF_ENV = {"CLAUDE_PLUGIN_OPTION_APPROVAL_GUARD": "false", "HEI5ENBUG_APPROVAL_GUARD": "false"}

DEFAULT_PARALLEL = 3
SIGINT_GRACE_SECONDS = 20.0
SIGTERM_GRACE_SECONDS = 10.0
RESULT_IDLE_SECONDS = 60.0
EXIT_USAGE_LIMIT = 75
EXIT_INTERRUPTED = 130
EXIT_FAILURE = 1
EXIT_LOCK_HELD = 11

STATUS_PENDING = "pending"
STATUS_RUNNING = "running"
STATUS_COMPLETE = "complete"
STATUS_INFRA_FAILED = "infra_failed"
STATUS_USAGE_LIMITED = "usage_limited"
STATUS_TIMED_OUT = "timed_out"
STATUS_INTERRUPTED = "interrupted"
FINISHED_STATUSES = frozenset({STATUS_COMPLETE, STATUS_TIMED_OUT})
RETRIED_STATUSES = frozenset({STATUS_INFRA_FAILED, STATUS_USAGE_LIMITED, STATUS_INTERRUPTED, STATUS_RUNNING, STATUS_PENDING})

USAGE_LIMIT_PATTERN = re.compile(r"usage limit|limit reached|hit your limit|rate limit|out of extra usage|quota", re.I)
FORBIDDEN_ARGS = frozenset({"--dangerously-skip-permissions", "--bare", "--permission-mode", "bypassPermissions"})
RESERVED_ARGS = frozenset({
    "--model", "--effort", "--settings", "--plugin-dir", "--mcp-config", "--permission-prompt-tool", "--max-budget-usd",
    "--output-format", "-p", "--print", "--permission-prompts", "--strict-mcp-config", "--setting-sources", "--",
})

RUBRIC_MODEL = "gpt-6.1-sol"
RUBRIC_EFFORT = "high"
RUBRIC_FALLBACK_MODEL = "claude-opus-5-6"
RUBRIC_FALLBACK_EFFORT = "high"
RUBRIC_RETRY_EXITS = frozenset({3, 4})


@dataclass(frozen=True)
class HarnessConfig:
    """Paths and process settings for one harness invocation; tests override them."""

    run_root: Path = DEFAULT_RUN_ROOT
    tasks_root: Path = TASKS_ROOT
    fixtures_root: Path = FIXTURES_ROOT
    variants_root: Path = VARIANTS_ROOT
    repo_root: Path = REPO_ROOT
    claude_bin: str = "claude"
    codex_bin: str = "codex"
    sigint_grace: float = SIGINT_GRACE_SECONDS
    sigterm_grace: float = SIGTERM_GRACE_SECONDS
    result_idle_seconds: float = RESULT_IDLE_SECONDS
    extra_env: dict[str, str] = field(default_factory=dict)
    review_stand_in: bool = False
