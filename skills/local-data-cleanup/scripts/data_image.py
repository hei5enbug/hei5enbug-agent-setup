"""Encrypted disk images. The passphrase goes from a dialog on the user's screen to hdiutil through a pipe only."""

from __future__ import annotations

import os
import plistlib
import shutil
import subprocess
import tempfile
from contextlib import contextmanager
from typing import Iterator

from data_common import InputError

HDIUTIL = "hdiutil"
DIALOG = "osascript"
MIN_PASSPHRASE = 12
DIALOG_SECONDS = 600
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


def ask_passphrase(prompt: str) -> str:
    script = [
        "tell me to activate",
        f'set answer to display dialog "{prompt}" default answer "" with hidden answer with title "Session record backup" '
        f'buttons {{"Cancel", "OK"}} default button "OK" cancel button "Cancel" giving up after {DIALOG_SECONDS}',
        'if gave up of answer then error "no answer"',
        "text returned of answer",
    ]
    command = [DIALOG, *(part for line in script for part in ("-e", line))]
    try:
        done = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=DIALOG_SECONDS + 30)
    except (OSError, subprocess.SubprocessError):
        raise ImageError("the passphrase dialog could not be shown") from None
    if done.returncode != 0:
        raise ImageError("the passphrase dialog was cancelled or not answered")
    return done.stdout.removesuffix("\n")


def new_passphrase() -> str:
    first = ask_passphrase(f"Choose a passphrase of at least {MIN_PASSPHRASE} characters. A lost passphrase makes the backup unreadable.")
    if len(first) < MIN_PASSPHRASE:
        raise ImageError(f"the passphrase has fewer than {MIN_PASSPHRASE} characters")
    if ask_passphrase("Enter the same passphrase again.") != first:
        raise ImageError("the two passphrases differ")
    return first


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
        raise ImageError(f"hdiutil info failed: {type(error).__name__}") from None
    wanted = os.path.realpath(image)
    found = [entry for entry in images if os.path.realpath(entry.get("image-path", "")) == wanted]
    return [min((part["dev-entry"] for part in entry["system-entities"]), key=len) for entry in found if entry.get("system-entities")]


def detach_image(image: str) -> None:
    """Detach every attachment of the image: `hdiutil create` can report success and still leave it attached, unlocked."""
    for device in attached_devices(image):
        close_image(device)
    if attached_devices(image):
        raise ImageError(f"{image} is still attached and unlocked; eject it in Disk Utility")


def create_image(source: str, image: str, passphrase: str) -> None:
    options = ["-encryption", "AES-256", "-format", "ULFO", "-fs", "APFS", "-volname", VOLUME_NAME]
    try:
        run_hdiutil(["create", *options, "-srcfolder", source, image], passphrase=passphrase)
    finally:
        detach_image(image)
    os.chmod(image, 0o600)


@contextmanager
def opened_image(image: str) -> Iterator[str]:
    passphrase = ask_passphrase("Enter the passphrase of the session record backup.")
    mount = tempfile.mkdtemp(prefix="session-records-")
    try:
        run_hdiutil(["attach", "-readonly", "-nobrowse", "-noautoopen", "-mountpoint", mount, image], passphrase=passphrase)
        try:
            yield mount
        finally:
            close_image(mount)
    finally:
        if not os.path.ismount(mount):
            os.rmdir(mount)


def close_image(target: str) -> None:
    try:
        run_hdiutil(["detach", target], DETACH_TIMEOUT)
    except ImageError:
        run_hdiutil(["detach", "-force", target], DETACH_TIMEOUT)
