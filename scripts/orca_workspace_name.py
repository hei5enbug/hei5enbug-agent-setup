"""Resolve the repository label shared by Orca workspace naming and cleanup."""

import os
import re
import subprocess
from urllib.parse import unquote, urlsplit


def repository_label(path: str) -> str:
    """Use the upstream name only for a clone folder with one extra dotted component."""
    folder = os.path.basename(path.rstrip("/"))
    base, _, suffix = folder.rpartition(".")
    if not base or not suffix:
        return folder
    try:
        result = subprocess.run(
            ["git", "-C", path, "--git-dir=.git", "config", "--local", "--get", "remote.upstream.url"],
            capture_output=True, text=True, timeout=1, check=False,
        )
        url = result.stdout.removesuffix("\n")
        if result.returncode or re.search(r"[\x00-\x1f\x7f]|%(?![0-9a-fA-F]{2})", url):
            return folder
        if "://" in url:
            parsed = urlsplit(url)
            if not parsed.scheme or not (parsed.hostname or parsed.scheme == "file"):
                return folder
            location = parsed.path
        else:
            match = re.fullmatch(r"(?:[^/@:\s]+@)?(?:\[[^\]]+\]|[^/:\s]+):(.+)", url)
            if not match:
                return folder
            location = match[1]
        segment = location.rstrip("/").rsplit("/", 1)[-1]
        upstream = unquote(segment, errors="strict").removesuffix(".git")
    except (OSError, subprocess.SubprocessError, ValueError):
        return folder
    return base if base == upstream else folder
