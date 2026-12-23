"""The backup passphrase: typed once into a hidden dialog, then kept in the user's macOS keychain.

No function prints it, puts it in an argument, or writes it to a file of this skill.
"""

from __future__ import annotations

import subprocess

DIALOG = "osascript"
DIALOG_SECONDS = 600
KEYCHAIN = "security"
KEYCHAIN_SECONDS = 60
MIN_PASSPHRASE = 12
SERVICE = "agent-session-record-backup"
ACCOUNT = "session-records"


class PassphraseError(Exception):
    """The user gave no usable passphrase."""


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
        raise PassphraseError("the passphrase dialog could not be shown") from None
    if done.returncode != 0:
        raise PassphraseError("the passphrase dialog was cancelled or not answered")
    return done.stdout.removesuffix("\n")


def new_passphrase() -> str:
    first = ask_passphrase(
        f"Choose a passphrase of at least {MIN_PASSPHRASE} letters, digits, or symbols. It is saved in your keychain. "
        "Keep a copy outside this Mac: without it the backup is unreadable."
    )
    if len(first) < MIN_PASSPHRASE or not (first.isascii() and first.isprintable()):
        raise PassphraseError(f"the passphrase needs at least {MIN_PASSPHRASE} characters, all of them ASCII")
    if ask_passphrase("Enter the same passphrase again.") != first:
        raise PassphraseError("the two passphrases differ")
    return first


def saved_passphrase() -> str | None:
    """Return the passphrase in the keychain, or None when there is none or the keychain refuses."""
    command = [KEYCHAIN, "find-generic-password", "-a", ACCOUNT, "-s", SERVICE, "-w"]
    try:
        done = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=KEYCHAIN_SECONDS)
    except (OSError, subprocess.SubprocessError):
        return None
    return (done.stdout.removesuffix("\n") or None) if done.returncode == 0 else None


def save_passphrase(passphrase: str) -> bool:
    """Save the passphrase through standard input, which no other process can read, and read it back."""
    line = f"add-generic-password -a {ACCOUNT} -s {SERVICE} -X {passphrase.encode().hex()}\n"
    try:
        subprocess.run([KEYCHAIN, "-i"], input=line, capture_output=True, text=True, timeout=KEYCHAIN_SECONDS)
    except (OSError, subprocess.SubprocessError):
        return False
    return saved_passphrase() == passphrase
