"""Members found by discovery and the evaluation of their checks."""

from __future__ import annotations

from dataclasses import dataclass

from data_common import RECORDS_CONSEQUENCE
from data_measure import Measure


SHIPPED_KINDS = frozenset({"superseded-release", "superseded-plugin-version"})
REGENERABLE_KINDS = frozenset(
    {"cargo-build-output", "go-module-cache", "npm-download-cache", "unused-rust-toolchain", "older-ide-cache"}
)


@dataclass(frozen=True)
class Member:
    kind: str
    host: str
    paths: tuple[str, ...]
    reasons: tuple[dict[str, str], ...] = ()
    group: str | None = None
    full_checks: bool = True
    measures: tuple[Measure, ...] | None = None
    label: str | None = None

    @property
    def regenerable(self) -> bool:
        return self.kind in REGENERABLE_KINDS

    @property
    def shipped(self) -> bool:
        return self.kind in SHIPPED_KINDS


@dataclass(frozen=True)
class Evaluation:
    member: Member
    measures: tuple[Measure, ...]
    verdict: str
    reasons: tuple[dict[str, str], ...]


KIND_WHAT = {
    "superseded-release": "Superseded {Host} release",
    "superseded-plugin-version": "Cached plugin version older than the installed one",
    "ended-session-scratch": "Scratch folder of an ended Claude Code session",
    "stale-temp-entries": "Stale Codex temporary entries",
    "old-session-records": "Old {Host} session records",
    "other": "Other entry in the {Host} data folder",
    "cargo-build-output": "Cargo build output, without packaged bundles; the next build creates it again",
    "go-module-cache": "Go module cache; Go downloads it again",
    "npm-download-cache": "npm download cache; npm downloads it again",
    "unused-rust-toolchain": "Rust toolchain that no setting or project names; rustup installs it again",
    "older-ide-cache": "Caches of an older JetBrains IDE version, without its history",
    "large-folder": "Large folder of a kind no rule covers",
}


def what_of(kind: str, host: str) -> str:
    return KIND_WHAT[kind].format(Host="Claude Code" if host == "claude" else "Codex")


def decision_of(kind: str) -> str | None:
    return "user" if kind == "old-session-records" else None


def consequence_of(kind: str) -> str | None:
    return RECORDS_CONSEQUENCE if kind == "old-session-records" else None

