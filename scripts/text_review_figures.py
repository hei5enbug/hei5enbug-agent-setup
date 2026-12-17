"""Find the local images a draft references, so that the reviewer can see them."""
from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import unquote

IMAGE_REFERENCE = re.compile(r"!\[[^\]]*\]\(\s*(?:<([^<>]+)>|([^\s)]+))(?:\s+(?:\"[^\"]*\"|'[^']*'))?\s*\)")
IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".gif", ".webp"})
MAX_IMAGE_BYTES = 20 * 1024 * 1024
URL_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")


def references(lines: list[tuple[int, str]]) -> list[str]:
    """Return the image targets of the draft in order, once each, outside fenced code."""
    found: list[str] = []
    for _, line in lines:
        for match in IMAGE_REFERENCE.finditer(line):
            target = match.group(1) or match.group(2)
            if target not in found:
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
