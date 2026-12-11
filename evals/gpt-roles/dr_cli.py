#!/usr/bin/env python3
"""Run the frozen issue-drafting comparison."""

import argparse

import gr_drafting
import gr_cli

if __name__ == "__main__":
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--draft-language", choices=("en", "ko"), default="en")
    options, remaining = parser.parse_known_args()
    gr_drafting.install(options.draft_language)
    raise SystemExit(gr_cli.main(remaining))
