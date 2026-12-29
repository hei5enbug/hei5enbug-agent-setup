from __future__ import annotations

import json
import re
from pathlib import Path

from role_runner_config import QA_SERVERS_ENV, UsageError

SERVER_NAME = re.compile(r"[A-Za-z0-9_-]+")
ENTRY_KEYS = frozenset({"command", "args", "url"})
FILE_PREFIX = "--qa-mcp file"


def load_qa_servers(path: str) -> tuple[dict, ...]:
    """Read the server definition file that --qa-mcp names and return its servers, or exit 2 when it is not one mcpServers
    map of command or url entries. A value of the file never reaches an error message."""
    try:
        document = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as error:
        raise UsageError(f"{FILE_PREFIX} cannot be read as JSON: {path}") from error
    servers = document.get("mcpServers") if isinstance(document, dict) and set(document) == {"mcpServers"} else None
    if not isinstance(servers, dict) or not servers:
        raise UsageError(f'{FILE_PREFIX} must hold one "mcpServers" map with at least one server')
    return tuple(server_definition(name, entry) for name, entry in servers.items())


def server_definition(name: object, entry: object) -> dict:
    """Return one server as {name, command, args} or {name, url}; any other key, a missing or doubled transport, or a value of
    the wrong type exits 2."""
    if not isinstance(name, str) or not SERVER_NAME.fullmatch(name):
        raise UsageError(f"{FILE_PREFIX} server name {name!r} may hold only letters, digits, underscore, and hyphen")
    if not isinstance(entry, dict) or not set(entry) <= ENTRY_KEYS:
        raise UsageError(f"{FILE_PREFIX} server {name!r} may hold only command, args, or url")
    command, url = entry.get("command"), entry.get("url")
    if (command is None) == (url is None):
        raise UsageError(f"{FILE_PREFIX} server {name!r} needs exactly one of command or url")
    if url is not None:
        if not isinstance(url, str) or not url or "args" in entry:
            raise UsageError(f"{FILE_PREFIX} server {name!r} takes a non-empty url string and no args")
        return {"name": name, "url": url}
    args = entry.get("args", [])
    if not isinstance(command, str) or not command or not isinstance(args, list) or not all(isinstance(item, str) for item in args):
        raise UsageError(f"{FILE_PREFIX} server {name!r} takes a non-empty command string and args of strings")
    return {"name": name, "command": command, "args": list(args)}


def server_names(servers: tuple[dict, ...]) -> list[str]:
    return [server["name"] for server in servers]


def review_environment(servers: tuple[dict, ...], keywords: dict) -> dict:
    """Add the names of the attached servers to run_child's environment keyword, for the child's approval guard."""
    if not servers:
        return keywords
    return {**keywords, "extra_env": {**(keywords.get("extra_env") or {}), QA_SERVERS_ENV: ",".join(server_names(servers))}}


def codex_server_flags(servers: tuple[dict, ...]) -> list[str]:
    """Return the Codex overrides that turn each named server on with its definition and let its tools run without a
    per-tool approval prompt."""
    flags: list[str] = []
    for server in servers:
        name = server["name"]
        values = [f"mcp_servers.{name}.enabled=true", f'mcp_servers.{name}.default_tools_approval_mode="approve"']
        if "command" in server:
            values += [f"mcp_servers.{name}.command={json.dumps(server['command'])}",
                       f"mcp_servers.{name}.args={json.dumps(server['args'])}"]
        else:
            values.append(f"mcp_servers.{name}.url={json.dumps(server['url'])}")
        flags += [flag for value in values for flag in ("-c", value)]
    return flags


def claude_servers_config(servers: tuple[dict, ...]) -> str:
    """Return the Claude --mcp-config JSON that holds only the named servers, each with its transport type."""
    entries = {
        server["name"]: {"type": "stdio", "command": server["command"], "args": server["args"]} if "command" in server
        else {"type": "http", "url": server["url"]}
        for server in servers
    }
    return json.dumps({"mcpServers": entries}, sort_keys=True)
