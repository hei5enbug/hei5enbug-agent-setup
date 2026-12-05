from __future__ import annotations

import json
import os
import shlex
import stat
from pathlib import Path

from approval_state import redact

CONFIG_OPTIONS = {"--mcp-config", "--settings"}
MAX_CONFIG_BYTES = 1024 * 1024


def config_arguments(argv):
    """Yield the index of each configuration value, with its flag if attached."""
    index = 0
    while index < len(argv):
        token = argv[index]
        if token == "--":
            break
        name, equals, value = token.partition("=")
        if name not in CONFIG_OPTIONS:
            index += 1
            continue
        if equals:
            yield index, name, value, True
        index += 1
        if name == "--settings":
            if not equals and index < len(argv):
                yield index, name, argv[index], False
                index += 1
            continue
        while index < len(argv) and not argv[index].startswith("-"):
            yield index, name, argv[index], False
            index += 1


def safe_resume_line(line: str | None, *, hide_paths: bool = True) -> str | None:
    if line is None:
        return None
    try:
        argv = shlex.split(line)
    except ValueError:
        return None
    changed = False
    for index, name, value, attached in config_arguments(argv):
        if hide_paths or value.lstrip().startswith(("{", "[")):
            argv[index] = f"{name}=[REDACTED]" if attached else "[REDACTED]"
            changed = True
    if changed:
        prefix = []
        if argv[0].startswith("CLAUDE_CONFIG_DIR="):
            prefix.append(f"CLAUDE_CONFIG_DIR={shlex.quote(argv.pop(0).partition('=')[2])}")
        line = " ".join([*prefix, shlex.join(argv)])
    return redact(line)


def load_config(source: str, cwd) -> dict | None:
    try:
        if source.lstrip().startswith(("{", "[")):
            config = json.loads(source)
        else:
            path = Path(source)
            if not path.is_absolute():
                base = cwd()
                if not base:
                    return None
                path = Path(base) / path
            with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK), "rb") as stream:
                if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                    return None
                data = stream.read(MAX_CONFIG_BYTES + 1)
            if len(data) > MAX_CONFIG_BYTES:
                return None
            config = json.loads(data)
    except (OSError, ValueError, RecursionError):
        return None
    servers = config.get("mcpServers") if isinstance(config, dict) else None
    return servers if isinstance(servers, dict) else None


def mcp_commands(process, system) -> tuple[dict[tuple[str, ...], str | None], bool]:
    """Return matchable commands and whether other sources may account for unmatched processes."""
    options = process.argv[1:]
    if "--" in options:
        options = options[:options.index("--")]
    unknown = "--strict-mcp-config" not in options
    by_server = {}
    cwd = None

    def current_directory():
        nonlocal cwd
        if cwd is None:
            cwd = system.cwd(process.pid) or ""
        return cwd

    for _, name, source, _ in config_arguments(options):
        if name != "--mcp-config":
            continue
        servers = load_config(source, current_directory)
        if servers is None:
            unknown = True
            continue
        for server, entry in servers.items():
            if server in by_server and by_server[server] != entry:
                by_server[server] = None
            else:
                by_server[server] = entry

    commands = {}
    for server, entry in by_server.items():
        if not isinstance(entry, dict):
            unknown = True
            continue
        kind = entry.get("type", "stdio")
        if kind in ("http", "sse", "ws"):
            continue
        command, args = entry.get("command"), entry.get("args", [])
        if (kind != "stdio" or not isinstance(command, str) or not command or not isinstance(args, list)
                or not all(isinstance(arg, str) for arg in args)
                or any("${" in token for token in [command, *args])):
            unknown = True
            continue
        key = (Path(command).name, *args)
        commands[key] = None if key in commands else server
    return commands, unknown
