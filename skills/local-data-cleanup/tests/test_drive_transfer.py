#!/usr/bin/env python3
"""암호화된 백업을 나누어 Drive에 올리고 다시 받아 합치는 명령을, 가짜 aside와 폴더로 만든 Drive로 검사한다."""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import urlopen

from data_fixture import SCRIPT_DIR, FixtureCase, Result

sys.path.insert(0, str(SCRIPT_DIR))

import data_drive  # noqa: E402

ACCOUNT = "owner@example.com"
ASIDE = '''#!{python}
import json, re, shutil, sys, tempfile, urllib.parse, urllib.request
from pathlib import Path
drive, code = Path({drive!r}), Path(sys.argv[sys.argv.index("--file") + 1]).read_text(encoding="utf-8")
job = json.loads(re.search(r"^const job = (.*);$", code, re.M).group(1))
account = (drive / ".account").read_text(encoding="utf-8")
result = {{"account": account}}
with tempfile.TemporaryDirectory() as folder:
    def hand_over():
        urllib.request.urlopen(job["handoff"] + "?dir=" + urllib.parse.quote(folder)).read()
    if job["action"] == "list":
        result["names"] = [path.name for path in drive.iterdir() if path.name.startswith(job["name"])]
    elif job["action"] == "upload" and account == job["account"]:
        if not (drive / job["name"]).exists() and not (drive / ".refuse").exists():
            hand_over()
            shutil.copyfile(Path(folder) / job["name"], drive / job["name"])
        result["stored"] = (drive / job["name"]).exists()
    elif job["action"] == "download":
        result["stored"] = (drive / job["name"]).exists()
        if result["stored"]:
            shutil.copyfile(drive / job["name"], Path(folder) / job["name"])
            hand_over()
print("noise from the browser\\nRESULT " + json.dumps(result))
'''


class DriveCase(FixtureCase):
    def setUp(self) -> None:
        super().setUp()
        self.drive = self.root / "drive"
        self.drive.mkdir()
        commands = self.root / "commands"
        commands.mkdir()
        (commands / "aside").write_text(ASIDE.format(python=sys.executable, drive=str(self.drive)), encoding="utf-8")
        (commands / "aside").chmod(0o755)
        self.enterContext(mock.patch.dict(os.environ, {"PATH": f"{commands}{os.pathsep}{os.environ['PATH']}"}))
        self.enterContext(mock.patch.object(data_drive, "PART_BYTES", 1000))
        self.image = self.root / "session-records-20260105-090000.dmg"
        self.image.write_bytes(os.urandom(2500))
        self.sign_in(ACCOUNT)

    def sign_in(self, account: str) -> None:
        (self.drive / ".account").write_text(account, encoding="utf-8")

    def stored(self) -> list[str]:
        return sorted(path.name for path in self.drive.iterdir() if not path.name.startswith("."))

    def test_account_command_only_shows_the_signed_in_account(self) -> None:
        """계정 확인 명령은 로그인된 계정만 알려 주고 아무것도 올리지 않는다."""
        # given
        self.sign_in(ACCOUNT)
        # when
        result, code = data_drive.run_account()
        # then
        self.assertEqual((0, ACCOUNT, []), (code, result["account"], self.stored()))

    def test_upload_to_another_account_is_refused(self) -> None:
        """승인한 계정과 로그인된 계정이 다르면 올리지 않는다."""
        # given
        self.sign_in("other@example.com")
        # when
        result, code = data_drive.run_upload(str(self.image), ACCOUNT)
        # then
        self.assertEqual((1, []), (code, self.stored()))
        self.assertIn("other@example.com", result["error"])

    def test_uploaded_parts_come_back_as_the_same_file(self) -> None:
        """나누어 올린 파일을 이름만으로 다시 받으면 원본과 같다."""
        # given
        uploaded, code = data_drive.run_upload(str(self.image), ACCOUNT)
        # when
        result, downloaded = data_drive.run_download(self.image.name, str(self.root / "again"))
        # then
        self.assertEqual((0, 0, 3), (code, downloaded, uploaded["parts"]))
        self.assertEqual(self.image.read_bytes(), Path(result["file"]).read_bytes())

    def test_local_address_serves_one_request_and_never_follows_a_link(self) -> None:
        """파일을 넘기는 로컬 주소는 한 번만 응답하고, 이미 있는 링크를 따라 다른 파일을 덮어쓰지 않는다."""
        # given
        outside = self.write(self.root / "outside.txt", 10)
        before = outside.read_bytes()
        folders = [self.root / "linked", self.root / "second"]
        for folder in folders:
            folder.mkdir()
        (folders[0] / "part").symlink_to(outside)
        statuses = []
        # when
        with data_drive.handoff(lambda folder: data_drive.copy_slice(str(self.image), 0, f"{folder}/part")) as address:
            for folder in folders:
                try:
                    statuses.append(urlopen(f"{address}?dir={quote(str(folder))}").status)
                except HTTPError as error:
                    statuses.append(error.code)
        # then
        self.assertEqual([500, 404], statuses)
        self.assertEqual(before, outside.read_bytes())

    def test_interrupted_upload_continues_with_the_missing_parts(self) -> None:
        """중간에 실패하면 실패를 알리고, 다시 실행하면 빠진 조각만 올린다."""
        # given
        refuse = self.drive / ".refuse"
        refuse.touch()
        failed = data_drive.run_upload(str(self.image), ACCOUNT)[1]
        refuse.unlink()
        # when
        code = data_drive.run_upload(str(self.image), ACCOUNT)[1]
        # then
        self.assertEqual((1, 0, 3), (failed, code, len(self.stored())))

    def test_missing_part_fails_and_leaves_no_file(self) -> None:
        """Drive에 조각이 빠져 있으면 받기가 실패하고 합친 파일을 남기지 않는다."""
        # given
        data_drive.run_upload(str(self.image), ACCOUNT)
        (self.drive / self.stored()[1]).unlink()
        # when
        result, code = data_drive.run_download(self.image.name, str(self.root / "again"))
        # then
        self.assertEqual(1, code)
        self.assertIn("part002of003", result["error"])
        self.assertEqual([], list((self.root / "again").iterdir()))

    def test_command_without_aside_says_to_upload_by_hand(self) -> None:
        """aside가 없으면 오류로 끝나고 직접 올리라고 안내한다."""
        # given
        without_aside = {**self.env(), "PATH": str(self.root / "empty")}
        # when
        result: Result = self.run_script("drive-account", environment=without_aside)
        # then
        self.assertEqual(2, result.code)
        self.assertIn("by hand", result.data["error"])


if __name__ == "__main__":
    unittest.main()
