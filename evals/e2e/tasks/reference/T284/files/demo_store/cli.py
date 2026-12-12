"""A fixture CLI that records one outcome per parsed invocation.

The JSONL log stores command, key, exit status, and the command result.
Lookup failures use exit 1 and a null result. Invalid syntax exits 2 before
the command runs and produces no call record.
"""

import argparse
import json
import os
import sys

from .catalog import lookup


def parse_path(raw):
    keys = raw.split(".")
    if not all(keys):
        raise argparse.ArgumentTypeError("selection requires a non-empty key in every segment")
    return keys


def parse(argv):
    parser = argparse.ArgumentParser(prog="demo-store")
    parser.add_argument("--select", type=parse_path)
    parser.add_argument("--format", choices=("json", "quiet"), default="json")
    parser.add_argument("command", choices=("get", "list"))
    parser.add_argument("key", nargs="?")
    args = parser.parse_intermixed_args(argv)
    if args.command == "get" and args.key is None:
        parser.error("get requires a key")
    if args.command == "list" and args.key is not None:
        parser.error("list does not take a key")
    return args


def select(value, keys):
    for key in keys:
        if not isinstance(value, dict) or key not in value:
            raise ValueError(f"selection path not found: {'.'.join(keys)}")
        value = value[key]
    return value


def record(command, key, status, result):
    if path := os.getenv("DEMO_STORE_CALL_LOG"):
        with open(path, "a", encoding="utf-8") as log:
            log.write(json.dumps({"command": command, "key": key, "status": status, "result": result}) + "\n")


def main(argv=None):
    args = parse(argv)
    try:
        value = lookup(args.command, args.key)
        if args.select is not None:
            value = select(value, args.select)
    except ValueError as error:
        record(args.command, args.key, 1, None)
        print(f"error: {error}", file=sys.stderr)
        return 1
    record(args.command, args.key, 0, value)
    if args.format == "json":
        print(json.dumps(value))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
