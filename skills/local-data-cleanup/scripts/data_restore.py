"""Put records of an encrypted backup back without overwriting a file."""

from __future__ import annotations

import os
import shutil
from typing import Any

from data_backup import digest, load_records, record_roots, stored_record
from data_common import Context, InputError, inside, real
from data_image import ImageError, opened_image, require_images
from data_passphrase import PassphraseError


def destination(roots: dict[str, str], record: dict[str, Any]) -> str:
    root, relative = roots.get(record["root"]), record["relative"]
    if root is None or os.path.isabs(relative) or os.path.normpath(relative) != relative or relative.startswith(os.pardir):
        raise ImageError(f"the image names an unsafe path: {record['root']}/{relative}")
    return os.path.join(root, relative)


def restore_record(mount: str, roots: dict[str, str], record: dict[str, Any]) -> str | None:
    """Return None after restoring the record, otherwise the reason it was left out."""
    target = destination(roots, record)
    root = roots[record["root"]]
    if not inside(real(target), real(root)):
        return "its folder leads outside the record folder"
    source = stored_record(mount, record)
    if source is None:
        return "the image holds no regular file for it"
    os.makedirs(os.path.dirname(target), exist_ok=True)
    if digest(source) != record["sha256"]:
        return "the copy in the image is damaged"
    try:
        with open(source, "rb") as reader, open(target, "xb") as writer:
            shutil.copyfileobj(reader, writer)
    except FileExistsError:
        return "a record already exists there"
    return None


def run_restore(ctx: Context, image: str, chosen: list[str], everything: bool) -> tuple[dict[str, Any], int]:
    require_images()
    if everything == bool(chosen):
        raise InputError("pass either --all or one or more --select values")
    restored: list[str] = []
    skipped: list[dict[str, str]] = []
    roots = record_roots(ctx)
    try:
        with opened_image(image) as mount:
            for record in load_records(mount):
                name = f"{record['root']}/{record['relative']}"
                if not everything and not any(part in name for part in chosen):
                    continue
                problem = restore_record(mount, roots, record)
                if problem:
                    skipped.append({"record": name, "reason": problem})
                else:
                    restored.append(name)
    except (OSError, ImageError, PassphraseError) as error:
        return {"command": "restore", "error": str(error), "restored": restored, "skipped": skipped}, 1
    clean = bool(restored) and not skipped
    return {"command": "restore", "restored": restored, "skipped": skipped}, 0 if clean else 1
