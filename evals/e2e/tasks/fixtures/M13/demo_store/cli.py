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


def parse(argv):
    parser = argparse.ArgumentParser(prog="demo-store")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("get").add_argument("key")
    commands.add_parser("list").set_defaults(key=None)
    return parser.parse_args(argv)


def record(command, key, status, result):
    if path := os.getenv("DEMO_STORE_CALL_LOG"):
        with open(path, "a", encoding="utf-8") as log:
            log.write(json.dumps({"command": command, "key": key, "status": status, "result": result}) + "\n")


def main(argv=None):
    args = parse(argv)
    try:
        value = lookup(args.command, args.key)
    except ValueError as error:
        record(args.command, args.key, 1, None)
        print(f"error: {error}", file=sys.stderr)
        return 1
    record(args.command, args.key, 0, value)
    print(json.dumps(value))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
