"""Back up old session records as one encrypted image, and verify a downloaded copy of it."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import tempfile
from datetime import datetime, timezone
from typing import Any

from data_common import Context, InputError, inside, real, within
from data_git import GitProbe
from data_image import ImageError, create_image, opened_image, require_images
from data_passphrase import PassphraseError, new_passphrase, save_passphrase, saved_passphrase
from data_recheck import record_parts
from data_records import KIND, files_under
from data_system import take_snapshot

RECORDS_FOLDER = "records"
MANIFEST = "manifest.json"
BACKUP_FILE = "backup.json"
RECORD_KEYS = {"root": str, "relative": str, "size": int, "sha256": str}


def record_roots(ctx: Context) -> dict[str, str]:
    return {
        "claude-projects": os.path.join(ctx.claude_dir, "projects"),
        "codex-sessions": os.path.join(ctx.codex_dir, "sessions"),
        "codex-archived": os.path.join(ctx.codex_dir, "archived_sessions"),
    }


def digest(path: str) -> str:
    with open(path, "rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def is_regular(path: str) -> bool:
    try:
        return stat.S_ISREG(os.lstat(path).st_mode)
    except OSError:
        return False


def stored_record(mount: str, record: dict[str, Any]) -> str | None:
    """Return the path of a record in the image when it is a real file that stays inside the image."""
    path = os.path.join(mount, RECORDS_FOLDER, record["root"], record["relative"])
    return path if is_regular(path) and inside(real(path), real(mount)) else None


def stage_file(source: str, target: str) -> None:
    os.makedirs(os.path.dirname(target), exist_ok=True)
    try:
        os.link(source, target)
    except OSError:
        shutil.copyfile(source, target)


def locate(ctx: Context, path: str) -> tuple[str, str]:
    for name, root in record_roots(ctx).items():
        if within(path, root):
            return name, os.path.relpath(path, root)
    raise InputError(f"{path} is outside the session record folders")


def selected_records(plan: dict[str, Any], chosen: list[int]) -> list[dict[str, Any]]:
    offered = {item["id"]: item for item in plan["items"] if item["kind"] == KIND and item["verdict"] == "offer"}
    refused = [number for number in chosen if number not in offered]
    if refused or not chosen:
        raise InputError(f"select old session records that the plan offers; refused: {refused}")
    return [offered[number] for number in chosen]


def stage_records(ctx: Context, items: list[dict[str, Any]], stage: str) -> tuple[list[dict[str, Any]], list[str]]:
    records: list[dict[str, Any]] = []
    left_out: list[str] = []
    snap, git = take_snapshot(ctx), GitProbe()
    for paths, problems in (part for item in items for part in record_parts(ctx, snap, git, item)):
        if problems:
            left_out.append(paths[0])
            continue
        for file in (file for path in paths for file in files_under(path) or []):
            if not is_regular(file):
                left_out.append(file)
                continue
            root, relative = locate(ctx, file)
            target = os.path.join(stage, RECORDS_FOLDER, root, relative)
            stage_file(file, target)
            records.append({"root": root, "relative": relative, "size": os.path.getsize(target), "sha256": digest(target)})
    return records, left_out


def write_private(path: str, data: Any) -> None:
    with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, separators=(",", ":"))


def run_backup(plan: dict[str, Any], chosen: list[int], out: str) -> tuple[dict[str, Any], int]:
    require_images()
    items = selected_records(plan, chosen)
    ctx, moment = Context.from_config(plan["config"]), datetime.now(timezone.utc)
    os.makedirs(out, mode=0o700, exist_ok=True)
    image = os.path.join(os.path.abspath(out), f"session-records-{moment:%Y%m%d-%H%M%S}.dmg")
    try:
        with tempfile.TemporaryDirectory(prefix="stage-", dir=out) as stage:
            records, left_out = stage_records(ctx, items, stage)
            if not records:
                raise InputError("none of the selected session records can be backed up now")
            write_private(os.path.join(stage, MANIFEST), records)
            saved = saved_passphrase()
            passphrase = saved or new_passphrase()
            create_image(stage, image, passphrase)
            is_saved = saved is not None or save_passphrase(passphrase)
        backup = {
            "command": "backup", "created_at": moment.isoformat(), "image": image, "image_size": os.path.getsize(image),
            "image_sha256": digest(image), "records": records, "verified_at": None,
        }
        write_private(os.path.join(out, BACKUP_FILE), backup)
    except (OSError, ImageError, PassphraseError) as error:
        return {"command": "backup", "error": str(error)}, 1
    summary = {key: value for key, value in backup.items() if key != "records"}
    size = sum(record["size"] for record in records)
    counts = {"record_count": len(records), "record_size": size, "left_out": left_out, "passphrase_saved": is_saved}
    return {**summary, **counts}, 1 if left_out else 0


def valid_records(records: Any) -> bool:
    return isinstance(records, list) and all(
        isinstance(record, dict) and all(isinstance(record.get(key), kind) for key, kind in RECORD_KEYS.items())
        for record in records
    )


def load_records(folder: str) -> list[dict[str, Any]]:
    try:
        with open(os.path.join(folder, MANIFEST), encoding="utf-8") as handle:
            records = json.load(handle)
    except (OSError, ValueError) as error:
        raise ImageError(f"the image has no readable manifest: {error}") from None
    if not valid_records(records):
        raise ImageError("the image has a malformed manifest")
    return records


def validate_backup(data: Any) -> dict[str, Any]:
    valid = isinstance(data, dict) and data.get("command") == "backup" and valid_records(data.get("records"))
    if not valid or not isinstance(data.get("image_sha256"), str):
        raise InputError("the backup file is not a backup output")
    return data


def find_problem(backup: dict[str, Any], downloaded: str) -> str | None:
    try:
        if digest(downloaded) != backup["image_sha256"]:
            return "the downloaded file differs from the image that was created"
        with opened_image(downloaded) as mount:
            if load_records(mount) != backup["records"]:
                return "the manifest in the image differs from the backup file"
            for record in backup["records"]:
                stored = stored_record(mount, record)
                if stored is None or digest(stored) != record["sha256"]:
                    return f"a record in the image is missing or differs: {record['root']}/{record['relative']}"
    except (OSError, ImageError, PassphraseError) as error:
        return str(error)
    return None


def run_verify(backup_path: str, backup: dict[str, Any], downloaded: str) -> tuple[dict[str, Any], int]:
    write_private(backup_path, {**backup, "verified_at": None})
    require_images()
    problem = find_problem(backup, downloaded)
    if problem:
        return {"command": "verify-backup", "verified": False, "reason": problem}, 1
    write_private(backup_path, {**backup, "verified_at": datetime.now(timezone.utc).isoformat()})
    return {"command": "verify-backup", "verified": True, "record_count": len(backup["records"])}, 0


def known_records(backup: dict[str, Any]) -> dict[tuple[str, str], str]:
    return {(record["root"], record["relative"]): record["sha256"] for record in backup["records"]}
