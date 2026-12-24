#!/usr/bin/env python3
"""Survey, back up, and delete local data that can be reclaimed on this machine."""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from typing import Any, NoReturn, Sequence

from data_backup import run_backup, run_verify, validate_backup
from data_common import DEFAULT_LARGE_MIN, HOST_CHOICES, HOSTS, SCOPES, InputError, parse_size, resolve_context
from data_drive import run_account, run_download, run_upload
from data_inputs import load_json, validate_peer, validate_plan, validate_survey
from data_merge import merge, rules_only, unavailable_peer
from data_removal import parse_selection, run_delete
from data_restore import run_restore
from data_survey import run_survey

DEFAULT_AGE_DAYS = 30
DEFAULT_RECENT_HOURS = 24.0
DEFAULT_MIN_SIZE = "1M"
PATH_OPTIONS = ("claude-dir", "claude-plugin-cache", "claude-install-dir", "claude-launcher", "codex-dir")


class JsonParser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        raise InputError(message)


def non_negative_int(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid whole number {text!r}") from None
    if value < 0:
        raise argparse.ArgumentTypeError(f"{text} must not be negative")
    return value


def non_negative_float(text: str) -> float:
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid number {text!r}") from None
    if value < 0 or not math.isfinite(value):
        raise argparse.ArgumentTypeError(f"{text} must be a finite number that is not negative")
    return value


def size_argument(text: str) -> int:
    try:
        return parse_size(text)
    except InputError as error:
        raise argparse.ArgumentTypeError(str(error)) from None


def add_root_options(command: argparse.ArgumentParser) -> None:
    for option in PATH_OPTIONS:
        command.add_argument(f"--{option}")
    command.add_argument("--temp-root", action="append", default=[])


def add_survey_parser(commands: Any) -> None:
    survey = commands.add_parser("survey", help="find reclaimable items and check them")
    survey.add_argument("--scope", choices=SCOPES, default="agents")
    survey.add_argument("--host", choices=HOST_CHOICES)
    survey.add_argument("--age-days", type=non_negative_int, default=DEFAULT_AGE_DAYS)
    survey.add_argument("--recent-hours", type=non_negative_float, default=DEFAULT_RECENT_HOURS)
    survey.add_argument("--min-size", type=size_argument, default=parse_size(DEFAULT_MIN_SIZE))
    survey.add_argument("--large-min", type=size_argument, default=DEFAULT_LARGE_MIN)
    add_root_options(survey)
    survey.add_argument("--protect", action="append", default=[])
    survey.add_argument("--out", required=True)


def add_backup_parsers(commands: Any) -> None:
    backing = commands.add_parser("backup", help="put the offered old session records in an encrypted image")
    backing.add_argument("--plan", required=True)
    backing.add_argument("--select", action="append", default=[])
    backing.add_argument("--out", required=True)
    verifying = commands.add_parser("verify-backup", help="compare a downloaded image with the backup")
    verifying.add_argument("--backup", required=True)
    verifying.add_argument("--downloaded", required=True)
    commands.add_parser("drive-account", help="show the signed-in Drive account")
    uploading = commands.add_parser("drive-upload", help="upload an image to the approved Drive account")
    uploading.add_argument("--image", required=True)
    uploading.add_argument("--account", required=True, help="the account the user approved")
    downloading = commands.add_parser("drive-download", help="fetch an uploaded image from Drive")
    downloading.add_argument("--name", required=True)
    downloading.add_argument("--out", required=True)
    restoring = commands.add_parser("restore", help="put records of an encrypted image back")
    restoring.add_argument("--image", required=True)
    restoring.add_argument("--all", action="store_true")
    restoring.add_argument("--select", action="append", default=[])
    add_root_options(restoring)
    restoring.set_defaults(
        scope="agents", host="both", age_days=DEFAULT_AGE_DAYS, recent_hours=DEFAULT_RECENT_HOURS, min_size=0,
        large_min=DEFAULT_LARGE_MIN, protect=[],
    )


def build_parser() -> argparse.ArgumentParser:
    parser = JsonParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True, parser_class=JsonParser)
    add_survey_parser(commands)
    add_backup_parsers(commands)
    merging = commands.add_parser("merge", help="combine a survey with the other host's verdicts")
    merging.add_argument("--survey", required=True)
    source = merging.add_mutually_exclusive_group()
    source.add_argument("--peer")
    source.add_argument("--peer-unavailable", metavar="REASON")
    merging.add_argument("--self-host", required=True, choices=HOSTS)
    merging.add_argument("--out", required=True)
    deleting = commands.add_parser("delete", help="delete the selected offered items")
    deleting.add_argument("--plan", required=True)
    deleting.add_argument("--select", action="append", default=[])
    deleting.add_argument("--backup")
    return parser


def write_json(path: str, data: dict[str, Any]) -> None:
    try:
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, separators=(",", ":"))
            handle.write("\n")
    except OSError as error:
        raise InputError(f"cannot write {path}: {error.strerror or error}") from None


def emit(data: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(data, ensure_ascii=False, separators=(",", ":")) + "\n")


def command_survey(args: argparse.Namespace) -> int:
    result = run_survey(resolve_context(args, os.environ))
    write_json(args.out, result)
    emit(result)
    return 0


def command_merge(args: argparse.Namespace) -> int:
    survey = validate_survey(load_json(args.survey, "survey"))
    if args.peer_unavailable is not None:
        peer = unavailable_peer(args.peer_unavailable)
    elif args.peer is None:
        peer = rules_only(survey)
    else:
        peer = validate_peer(load_json(args.peer, "peer"), args.self_host)
    result = merge(survey, peer, args.self_host)
    write_json(args.out, result)
    emit(result)
    return 0


def command_delete(args: argparse.Namespace) -> int:
    plan = validate_plan(load_json(args.plan, "plan"))
    backup = validate_backup(load_json(args.backup, "backup")) if args.backup else None
    result, code = run_delete(plan, parse_selection(args.select), backup)
    emit(result)
    return code


def command_backup(args: argparse.Namespace) -> int:
    result, code = run_backup(validate_plan(load_json(args.plan, "plan")), parse_selection(args.select), args.out)
    emit(result)
    return code


def command_verify(args: argparse.Namespace) -> int:
    result, code = run_verify(args.backup, validate_backup(load_json(args.backup, "backup")), args.downloaded)
    emit(result)
    return code


def command_account(_: argparse.Namespace) -> int:
    result, code = run_account()
    emit(result)
    return code


def command_upload(args: argparse.Namespace) -> int:
    result, code = run_upload(args.image, args.account)
    emit(result)
    return code


def command_download(args: argparse.Namespace) -> int:
    result, code = run_download(args.name, args.out)
    emit(result)
    return code


def command_restore(args: argparse.Namespace) -> int:
    result, code = run_restore(resolve_context(args, os.environ), args.image, args.select, args.all)
    emit(result)
    return code


COMMANDS = {
    "survey": command_survey,
    "merge": command_merge,
    "backup": command_backup,
    "drive-account": command_account,
    "drive-upload": command_upload,
    "drive-download": command_download,
    "verify-backup": command_verify,
    "delete": command_delete,
    "restore": command_restore,
}


def main(argv: Sequence[str] | None = None) -> int:
    try:
        args = build_parser().parse_args(argv)
        return COMMANDS[args.command](args)
    except InputError as error:
        emit({"error": str(error)})
        return 2


if __name__ == "__main__":
    sys.exit(main())
