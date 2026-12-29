"""Read `hc` (herdr-core) and `herdr-app` command lines: what they run, where, and what they send."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Iterator, Sequence
from typing import NamedTuple

from herdr_core import template_command

PROGRAMS = frozenset({"hc", "herdr-app"})
VALUE_OPTIONS = {
    "run": frozenset({"--name", "--cwd", "--on", "--label", "--parent", "--timeout"}),
    "exec": frozenset({"--on", "--cwd", "--env", "--timeout"}),
    "send": frozenset({"--if", "--timeout"}),
    "keys": frozenset(),
    "file": frozenset({"--on", "--cwd", "--old", "--new", "--offset", "--limit"}),
}
FLAGS = {
    "run": frozenset({"--json", "--no-parent", "--no-notify", "--outlive-parent", "--rm", "--keep", "--bg", "-h", "--help"}),
    "exec": frozenset({"--json", "-i", "--stdin", "-h", "--help"}),
}
RUNNERS = frozenset(FLAGS)
NAMED = re.compile(r"(?<![\w-])(?:hc|herdr-app)(?![\w-])")


def names_herdr(text: str) -> bool:
    return NAMED.search(text) is not None


class Call(NamedTuple):
    """One `hc` or `herdr-app do` call. `argv` is the program it starts, or None when it starts none; `readable` is False
    when an option before the program is not known or a template names no readable command, so the program cannot be told.
    `line` marks an `argv` that is one quoted shell command."""

    program: str
    action: str
    options: tuple[tuple[str, str | None], ...] = ()
    operands: tuple[str, ...] = ()
    argv: tuple[str, ...] | None = None
    readable: bool = True
    line: bool = False

    def values(self, name: str) -> list[str]:
        return [value for key, value in self.options if key == name and value is not None]

    def value(self, name: str) -> str | None:
        found = self.values(name)
        return found[-1] if found else None

    def has(self, name: str) -> bool:
        return any(key == name for key, _ in self.options)

    @property
    def machine(self) -> str | None:
        return self.value("--on") or self.value("--machine") or None

    @property
    def folder(self) -> str | None:
        return self.value("--cwd") or self.value("--folder")

    @property
    def command(self) -> tuple[str, ...] | None:
        """The words that run: a single quoted string is a shell command."""
        if not self.argv:
            return None
        return ("sh", "-c", self.argv[0]) if self.line else self.argv


def _options(words: Sequence[str], action: str, leading: bool) -> tuple[list, list[str], bool]:
    """Split words into options and operands. With `leading`, the first operand ends the options, as in `hc run`."""
    options: list[tuple[str, str | None]] = []
    operands: list[str] = []
    values, flags = VALUE_OPTIONS.get(action, frozenset()), FLAGS.get(action)
    index = 0
    while index < len(words):
        word = words[index]
        name, equals, inline = word.partition("=")
        if word == "--":
            return options, [*operands, *words[index + 1:]], True
        if name in values:
            if equals:
                options.append((name, inline))
            else:
                index += 1
                options.append((name, words[index] if index < len(words) else None))
        elif word.startswith("-") and len(word) > 1:
            if flags is not None and word not in flags:
                return options, [*operands, *words[index:]], False
            options.append((word, None))
        elif leading:
            return options, list(words[index:]), True
        else:
            operands.append(word)
        index += 1
    return options, operands, True


def _app_call(words: Sequence[str]) -> Call:
    if len(words) < 3 or words[1] != "do":
        return Call("herdr-app", words[1] if len(words) > 1 else "")
    action, rest = words[2], list(words[3:])
    fields: dict[str, object] = {}
    readable = True
    if len(rest) == 1 and not rest[0].startswith("--"):
        try:
            parsed = json.loads(rest[0])
        except ValueError:
            parsed = None
        readable = isinstance(parsed, dict)
        fields = parsed if isinstance(parsed, dict) else {}
    else:
        index = 0
        while index < len(rest):
            name, equals, inline = rest[index].partition("=")
            if not name.startswith("--"):
                readable = False
                break
            if not equals:
                index += 1
                inline = rest[index] if index < len(rest) else ""
            fields[name[2:]] = inline
            index += 1
    argv = fields.get("argv")
    if isinstance(argv, str):
        try:
            argv = json.loads(argv)
        except ValueError:
            argv = [argv]
    if argv is not None and not (isinstance(argv, list) and all(isinstance(word, str) for word in argv)):
        argv, readable = None, False
    options = tuple((f"--{key}", value if isinstance(value, str) else json.dumps(value))
                    for key, value in fields.items() if key != "argv")
    return from_template(Call("herdr-app", action, options, (), tuple(argv) if argv else None, readable))


def from_template(call: Call) -> Call:
    """The call with the command of the template it names in place of the name and its task."""
    command = template_command(call.argv[0]) if call.argv and call.readable else None
    if command is None:
        return call
    return call._replace(argv=tuple(command) or None, readable=bool(command), line=False)


def parse(words: Sequence[str]) -> Call | None:
    """The call that words starting with `hc` or `herdr-app` make, or None for another program."""
    program = os.path.basename(words[0]) if words else ""
    if program not in PROGRAMS:
        return None
    if program == "herdr-app":
        return _app_call(words)
    index = 1
    while index < len(words) and words[index] == "--json":
        index += 1
    if index >= len(words):
        return Call(program, "")
    action = words[index]
    options, operands, readable = _options(words[index + 1:], action, action in RUNNERS)
    if action in RUNNERS:
        call = Call(program, action, tuple(options), (), tuple(operands) if operands else None, readable, len(operands) == 1)
        return from_template(call) if action == "run" else call
    return Call(program, action, tuple(options), tuple(operands))


def unwrap(words: Sequence[str]) -> list[str] | None:
    """The command that an `hc run`, `hc exec`, or `herdr-app do` call runs, with the variables `--env` sets in front;
    None when the call runs none or cannot be read."""
    call = parse(words)
    if call is None or not call.readable or call.command is None:
        return None
    return [*call.values("--env"), *call.command]


def shell_line(words: Sequence[str]) -> str | None:
    """The one quoted string that `hc run` or `hc exec` hands to a shell, or None for any other call."""
    call = parse(words)
    return call.argv[0] if call is not None and call.readable and call.argv and call.line else None


def unreadable(words: Sequence[str]) -> bool:
    call = parse(words)
    return call is not None and not call.readable


def runs_elsewhere(words: Sequence[str]) -> tuple[bool, str | None]:
    """Whether the call runs its command on another machine, and the folder it names."""
    call = parse(words)
    return (False, None) if call is None else (call.machine is not None, call.folder)


def calls(command: str) -> Iterator[tuple[Call, bool]]:
    """Every `hc` and `herdr-app` call in a shell command, with whether another such call runs it."""
    from guard_shell import ParseError, SHELLS, _shell_c, _substitution_spans, strip_prefix, tokenize
    from reserved_cli_model import heredoc_substitutions

    pending: list[tuple[str | tuple[str, ...], bool]] = [(command, False)]
    while pending:
        source, inside = pending.pop()
        if isinstance(source, str):
            text, expansions = heredoc_substitutions(source)
            pending.extend((inner, inside) for inner in expansions)
            try:
                pending.extend((inner, inside) for _, _, inner in _substitution_spans(text))
                pending.extend((tuple(part.words), inside) for part in tokenize(text))
            except ParseError:
                continue
            continue
        words, _ = strip_prefix(source, herdr=False)
        if not words:
            continue
        if os.path.basename(words[0]) in SHELLS and (script := _shell_c(words[1:])):
            pending.append((script, inside))
        elif (call := parse(words)) is not None:
            yield call, inside
            if call.command is not None:
                pending.append((call.command, True))
