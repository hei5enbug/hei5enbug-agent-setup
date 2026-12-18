"""Find the local images a draft references, so that the reviewer can see them."""
from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import unquote

IMAGE_REFERENCE = re.compile(r"!\[(?:[^\[\]\\]|\\.|\[(?:[^\[\]\\]|\\.)*\])*\]\(\s*(?:<([^<>]+)>|([^\s)]+))(?:\s+(?:\"[^\"]*\"|'[^']*'))?\s*\)")
REFERENCE_IMAGE = re.compile(r"!\[((?:[^\[\]\\]|\\.|\[(?:[^\[\]\\]|\\.)*\])*)\](?:\[((?:[^\[\]\\]|\\.)*)\])?(?!\()")
DEFINITION = re.compile(
    r"^ {0,3}\[((?:[^\[\]\\]|\\.)+)\]:\s*(?:<([^<>]*)>|(\S+))(?:\s+(?:\"[^\"]*\"|'[^']*'|\([^)]*\)))?\s*$")
DEFINITION_LABEL_ONLY = re.compile(r"^ {0,3}\[((?:[^\[\]\\]|\\.)+)\]:\s*$")
DESTINATION_LINE = re.compile(r"^\s+(?:<([^<>]*)>|(\S+))(?:\s+(?:\"[^\"]*\"|'[^']*'|\([^)]*\)))?\s*$")
IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".gif", ".webp"})
MAX_IMAGE_BYTES = 20 * 1024 * 1024
URL_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")


def label_key(label: str) -> str:
    """The case-folded, whitespace-collapsed form in which Markdown matches a reference label."""
    return " ".join(label.split()).casefold()


def definitions(lines: list[tuple[int, str]]) -> dict[str, str]:
    """Map each reference label to the target of its first definition line."""
    found: dict[str, str] = {}
    for index, (_, line) in enumerate(lines):
        match = DEFINITION.match(line)
        target = (match.group(2) or match.group(3)) if match else None
        label_only = None if match else DEFINITION_LABEL_ONLY.match(line)
        if label_only and index + 1 < len(lines):
            match, following = label_only, DESTINATION_LINE.match(lines[index + 1][1])
            target = (following.group(1) or following.group(2)) if following else None
        if target:
            found.setdefault(label_key(match.group(1)), target)
    return found


def references(lines: list[tuple[int, str]]) -> list[str]:
    """Return the image targets of the draft in order, once each, outside fenced code.

    Inline images and reference-style images (`![alt][label]`, `![label][]`, `![label]`) count; a reference whose
    label has no definition is not an image.
    """
    labelled = definitions(lines)
    found: list[str] = []
    for _, line in lines:
        if DEFINITION.match(line):
            continue
        spans = [(match.start(), match.group(1) or match.group(2)) for match in IMAGE_REFERENCE.finditer(line)]
        spans += [(match.start(), labelled.get(label_key(match.group(2) or match.group(1))))
                  for match in REFERENCE_IMAGE.finditer(line)]
        for _, target in sorted(spans, key=lambda span: span[0]):
            if target and target not in found:
                found.append(target)
    return found


def readable(target: str, folder: Path) -> Path | None:
    """The absolute path of a local image the runner can attach, or None."""
    if URL_SCHEME.match(target):
        return None
    path = (folder / unquote(target.split("#", 1)[0].split("?", 1)[0])).resolve()
    try:
        if path.suffix.lower() not in IMAGE_SUFFIXES or not path.is_file() or path.stat().st_size > MAX_IMAGE_BYTES:
            return None
        with path.open("rb") as handle:
            handle.read(1)
    except OSError:
        return None
    return path


def split_figures(lines: list[tuple[int, str]], folder: Path) -> tuple[list[Path], list[str]]:
    """Return the readable images and the references that cannot be read."""
    images: list[Path] = []
    unreviewed: list[str] = []
    for target in references(lines):
        path = readable(target, folder)
        if path is None:
            unreviewed.append(target)
        elif path not in images:
            images.append(path)
    return images, unreviewed
