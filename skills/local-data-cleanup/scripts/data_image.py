"""Encrypted disk images. The passphrase reaches hdiutil through a pipe only."""

from __future__ import annotations

import os
import plistlib
import shutil
import subprocess
import tempfile
from contextlib import contextmanager
from typing import Iterator

from data_common import InputError
from data_passphrase import ask_passphrase, saved_passphrase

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


def run_hdiutil(arguments: list[str], timeout: int = IMAGE_TIMEOUT, passphrase: str | None = None) -> None:
    secret = {"stdin": subprocess.DEVNULL} if passphrase is None else {"input": passphrase}
    options = [] if passphrase is None else ["-stdinpass"]
    try:
        done = subprocess.run(
            [HDIUTIL, *arguments, *options], capture_output=True, text=True, errors="replace", timeout=timeout, **secret
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise ImageError(f"hdiutil {arguments[0]} failed: {type(error).__name__}") from None
    if done.returncode != 0:
        detail = (done.stderr.strip().splitlines() or ["no error message"])[-1]
        raise ImageError(f"hdiutil {arguments[0]} failed: {detail}")


def attached_devices(image: str) -> list[str]:
    """Return the whole-disk device of each attachment of the image."""
    try:
        done = subprocess.run([HDIUTIL, "info", "-plist"], stdin=subprocess.DEVNULL, capture_output=True, timeout=DETACH_TIMEOUT)
        images = plistlib.loads(done.stdout)["images"]
    except (OSError, subprocess.SubprocessError, plistlib.InvalidFileException, ValueError, KeyError) as error:
        raise ImageError(f"hdiutil info failed ({type(error).__name__}); check Disk Utility for an image that is still open") from None
    wanted = os.path.realpath(image)
    found = [entry for entry in images if os.path.realpath(entry.get("image-path", "")) == wanted]
    return [min((part["dev-entry"] for part in entry["system-entities"]), key=len) for entry in found if entry.get("system-entities")]


def detach_image(image: str) -> None:
    """Detach every attachment of the image and judge by what is still attached, not by what hdiutil reports.

    `hdiutil create` can succeed and leave the image attached and unlocked, and `hdiutil detach` can work and report a failure.
    """
    for options in ([], ["-force"]):
        for device in attached_devices(image):
            try:
                run_hdiutil(["detach", *options, device], DETACH_TIMEOUT)
            except ImageError:
                continue
    if attached_devices(image):
        raise ImageError(f"{image} is still attached and unlocked; eject it in Disk Utility")


def create_image(source: str, image: str, passphrase: str) -> None:
    options = ["-encryption", "AES-256", "-format", "ULFO", "-fs", "APFS", "-volname", VOLUME_NAME]
    try:
        run_hdiutil(["create", *options, "-srcfolder", source, image], passphrase=passphrase)
    finally:
        detach_image(image)
    os.chmod(image, 0o600)


def attach_image(image: str, mount: str) -> None:
    """Attach with the saved passphrase, and ask for one when none is saved or the image has a different one."""
    command = ["attach", "-readonly", "-nobrowse", "-noautoopen", "-mountpoint", mount, image]
    saved = saved_passphrase()
    if saved is not None:
        try:
            return run_hdiutil(command, passphrase=saved)
        except ImageError:
            detach_image(image)
    run_hdiutil(command, passphrase=ask_passphrase("Enter the passphrase of the session record backup."))


def close_image(image: str, mount: str) -> None:
    try:
        detach_image(image)
    except ImageError:
        if os.path.ismount(mount):
            run_hdiutil(["detach", "-force", mount], DETACH_TIMEOUT)
        raise


@contextmanager
def opened_image(image: str) -> Iterator[str]:
    mount = tempfile.mkdtemp(prefix="session-records-")
    try:
        try:
            attach_image(image, mount)
            yield mount
        finally:
            close_image(image, mount)
    finally:
        if not os.path.ismount(mount):
            os.rmdir(mount)
