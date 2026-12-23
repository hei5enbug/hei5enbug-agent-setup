"""Encrypted disk images made and opened by macOS, which asks the user for the passphrase itself."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from contextlib import contextmanager
from typing import Iterator

from data_common import InputError

HDIUTIL = "hdiutil"
VOLUME_NAME = "session-records"
IMAGE_TIMEOUT = 3600
DETACH_TIMEOUT = 120


class ImageError(Exception):
    """macOS could not create or open the encrypted image."""


def images_available() -> bool:
    return shutil.which(HDIUTIL) is not None


def require_images() -> None:
    if not images_available():
        raise InputError("an encrypted backup needs the macOS hdiutil command, so old session records stay where they are")


def run_hdiutil(arguments: list[str], timeout: int = IMAGE_TIMEOUT) -> None:
    try:
        done = subprocess.run(
            [HDIUTIL, *arguments], stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace", timeout=timeout
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise ImageError(f"hdiutil {arguments[0]} failed: {error}") from None
    if done.returncode != 0:
        detail = (done.stderr.strip().splitlines() or ["no error message"])[-1]
        raise ImageError(f"hdiutil {arguments[0]} failed: {detail}")


def create_image(source: str, image: str) -> None:
    options = ["-encryption", "AES-256", "-format", "ULFO", "-fs", "APFS", "-volname", VOLUME_NAME]
    run_hdiutil(["create", *options, "-srcfolder", source, image])
    os.chmod(image, 0o600)


@contextmanager
def opened_image(image: str) -> Iterator[str]:
    mount = tempfile.mkdtemp(prefix="session-records-")
    try:
        run_hdiutil(["attach", "-readonly", "-nobrowse", "-noautoopen", "-mountpoint", mount, image])
        try:
            yield mount
        finally:
            close_image(mount)
    finally:
        if not os.path.ismount(mount):
            os.rmdir(mount)


def close_image(mount: str) -> None:
    try:
        run_hdiutil(["detach", mount], DETACH_TIMEOUT)
    except ImageError:
        run_hdiutil(["detach", "-force", mount], DETACH_TIMEOUT)
