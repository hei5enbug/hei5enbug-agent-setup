"""Seed an initialized commit-demo repository with the skill's ticket fixture."""

import os
import runpy
import sys
from pathlib import Path


def seed(case):
    builder = Path(__file__).resolve().parents[4] / "skills/suggest-commit/evals/prepare_fixture.py"
    runpy.run_path(str(builder))["seed_ticket"](Path(sys.argv[1]), case, os.environ.copy())
