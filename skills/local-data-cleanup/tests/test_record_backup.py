#!/usr/bin/env python3
"""오래된 세션 기록을 암호화해 백업하고, 확인된 기록만 지우고, 덮어쓰지 않고 되돌리는지 검사한다."""

from __future__ import annotations

import hashlib
import json
import os
import shlex
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

from data_fixture import SCRIPT_DIR, FixtureCase, Result

sys.path.insert(0, str(SCRIPT_DIR))

import data_image  # noqa: E402
from data_image import detach_image  # noqa: E402

PASSPHRASE = "demo-only-passphrase"
SESSIONS = {
    "first": "0199aaaa-0000-7000-8000-000000000001",
    "second": "0199aaaa-0000-7000-8000-000000000002",
}
HDIUTIL = shutil.which("hdiutil")


@unittest.skipUnless(sys.platform == "darwin" and HDIUTIL, "encrypted disk images need macOS")
class BackupCase(FixtureCase):
    def setUp(self) -> None:
        super().setUp()
        self.records = {name: self.record(session) for name, session in SESSIONS.items()}
        self.claude_record = self.claude / "projects" / "demo" / "0199bbbb-0000-4000-8000-000000000003.jsonl"
        self.write(self.claude_record, 5000)
        self.age(self.claude / "projects")
        self.backup_dir = self.out / "backup"
        self.argument_log = self.root / "hdiutil-arguments"
        self.keychain = self.root / "keychain"
        self.unlocked = self.with_passphrase(PASSPHRASE)

    def record(self, session: str) -> Path:
        folder = self.codex / "sessions" / "2026" / "01" / "01"
        path = self.write(folder / f"rollout-{session}.jsonl", 9000)
        self.age(self.codex / "sessions")
        return path

    def with_passphrase(self, passphrase: str) -> dict[str, str]:
        """Answer the passphrase dialog in place of a person, and log the arguments of the real hdiutil."""
        environment = self.probe_environment()
        script = Path(environment["PATH"].split(os.pathsep)[0]) / "hdiutil"
        script.write_text(
            f"#!/bin/sh\necho \"$@\" >> {shlex.quote(str(self.argument_log))}\nexec {HDIUTIL} \"$@\"\n", encoding="utf-8")
        script.chmod(0o755)
        dialog = script.with_name("osascript")
        dialog.write_text(
            f"#!/bin/sh\necho \"$@\" >> {shlex.quote(str(self.argument_log))}\necho {shlex.quote(passphrase)}\n", encoding="utf-8")
        dialog.chmod(0o755)
        keychain = script.with_name("security")
        keychain.write_text(
            f"#!/bin/sh\necho \"$@\" >> {shlex.quote(str(self.argument_log))}\nstore={shlex.quote(str(self.keychain))}\n"
            "case \"$1\" in\n-i) sed 's/.* -X //' | xxd -r -p > \"$store\" ;;\n"
            "find-generic-password) [ -s \"$store\" ] || exit 44; cat \"$store\"; echo ;;\n*) exit 2 ;;\nesac\n", encoding="utf-8")
        keychain.chmod(0o755)
        return environment

    def dialogs_shown(self) -> int:
        return self.argument_log.read_text(encoding="utf-8").count("display dialog")

    def test_saved_passphrase_is_asked_for_only_in_the_first_backup(self) -> None:
        """첫 백업에서 정한 암호를 키체인에 저장해, 검증과 다음 백업에서는 다시 묻지 않는다."""
        # given
        first = self.back_up()
        asked = self.dialogs_shown()
        # when
        verified = self.verify(self.downloaded(first))
        shutil.rmtree(self.backup_dir)
        second = self.verify(self.downloaded(self.back_up()))
        # then
        self.assertEqual((0, 0), (verified.code, second.code))
        self.assertEqual((2, 2), (asked, self.dialogs_shown()))

    def test_image_with_an_older_passphrase_is_opened_after_asking(self) -> None:
        """저장된 암호로 열리지 않는 이미지는 대화 상자로 물어 연다."""
        # given
        copy = self.downloaded(self.back_up())
        self.keychain.write_text("newer-passphrase", encoding="utf-8")
        # when
        verified = self.verify(copy)
        # then
        self.assertEqual(0, verified.code)
        self.assertEqual("newer-passphrase", self.keychain.read_text(encoding="utf-8"))

    def test_image_left_attached_by_create_is_detached(self) -> None:
        """hdiutil create가 성공하고도 이미지를 연결해 두면 백업이 끝날 때 연결을 끊는다."""
        # given
        self.plan()
        script = Path(self.unlocked["PATH"].split(os.pathsep)[0]) / "hdiutil"
        script.write_text(
            f"#!/bin/sh\n{HDIUTIL} \"$@\" || exit 1\n[ \"$1\" = create ] || exit 0\n"
            f"printf %s {PASSPHRASE} | {HDIUTIL} attach -quiet -readonly -nomount -stdinpass {shlex.quote(str(self.backup_dir))}/*.dmg\n",
            encoding="utf-8")
        # when
        result = self.run_script(
            *self.backup_command(), environment=self.unlocked)
        # then
        attached = subprocess.run([HDIUTIL, "info"], capture_output=True, text=True, check=True).stdout
        self.assertEqual(0, result.code, result.data)
        self.assertNotIn(os.path.realpath(result.data["image"]), attached)

    def refuse_first(self, action: str, times: int) -> Path:
        """Make the first `times` calls of one hdiutil action fail the way a busy volume does, and log every action."""
        log = self.root / "hdiutil-actions"
        script = Path(self.unlocked["PATH"].split(os.pathsep)[0]) / "hdiutil"
        script.write_text(
            f"#!/bin/sh\nlog={shlex.quote(str(log))}\necho \"$1\" >> \"$log\"\n"
            f"if [ \"$1\" = {action} ] && [ \"$(grep -c '^{action}$' \"$log\")\" -le {times} ]; then\n"
            f"  [ {action} != create ] || for last; do case $last in *.dmg) echo partial > \"$last\" ;; esac; done\n"
            f"  echo 'hdiutil: {action} failed - Resource busy' >&2; exit 1\nfi\nexec {HDIUTIL} \"$@\"\n", encoding="utf-8")
        return log

    def test_create_that_is_busy_for_a_moment_is_repeated(self) -> None:
        """hdiutil create가 잠깐 바쁘다고 실패하면 남은 조각을 치우고 다시 만들어 백업을 끝낸다."""
        # given
        log = self.refuse_first("create", 2)
        # when
        verified = self.verify(self.downloaded(self.back_up()))
        # then
        self.assertEqual(0, verified.code, verified.data)
        self.assertEqual(3, log.read_text(encoding="utf-8").split().count("create"))

    def test_create_that_stays_busy_fails_without_an_image(self) -> None:
        """hdiutil create가 계속 실패하면 세 번 만에 멈추고 이미지를 남기지 않는다."""
        # given
        self.plan()
        log = self.refuse_first("create", 9)
        # when
        result = self.run_script(*self.backup_command(), environment=self.unlocked)
        # then
        self.assertEqual((1, 3), (result.code, log.read_text(encoding="utf-8").split().count("create")))
        self.assertIn("Resource busy", result.data["error"])
        self.assertEqual([], list(self.backup_dir.iterdir()))

    def test_detach_that_stays_busy_for_a_moment_is_repeated(self) -> None:
        """연결 해제와 강제 해제가 모두 잠깐 거부돼도 기다렸다 다시 끊어 검증을 끝낸다."""
        # given
        copy = self.downloaded(self.back_up())
        self.refuse_first("detach", 2)
        # when
        verified = self.verify(copy)
        # then
        attached = subprocess.run([HDIUTIL, "info"], capture_output=True, text=True, check=True).stdout
        self.assertEqual(0, verified.code, verified.data)
        self.assertNotIn(os.path.realpath(copy), attached)

    def test_interrupted_create_still_detaches_the_image(self) -> None:
        """이미지를 만드는 도중 사용자가 중단해도 연결을 끊고, 다시 시도하지 않는다."""
        # given
        image = str(self.root / "interrupted.dmg")
        with mock.patch.object(data_image, "run_hdiutil", side_effect=KeyboardInterrupt) as run, \
                mock.patch.object(data_image, "detach_image") as detach:
            # when
            with self.assertRaises(KeyboardInterrupt):
                data_image.create_image(str(self.root), image, PASSPHRASE)
        # then
        self.assertEqual(1, run.call_count)
        detach.assert_called_once_with(image)

    def test_attach_that_is_busy_for_a_moment_does_not_ask_for_the_passphrase(self) -> None:
        """이미지를 여는 명령이 잠깐 실패해도 저장된 암호로 다시 열고 암호 창을 띄우지 않는다."""
        # given
        copy = self.downloaded(self.back_up())
        asked = self.dialogs_shown()
        self.refuse_first("attach", 1)
        # when
        verified = self.verify(copy)
        # then
        self.assertEqual((0, asked), (verified.code, self.dialogs_shown()), verified.data)

    def test_detach_that_works_but_reports_a_failure_is_accepted(self) -> None:
        """hdiutil detach가 실제로 연결을 끊고도 실패를 보고하면, 남은 연결이 없으므로 검증이 통과한다."""
        # given
        copy = self.downloaded(self.back_up())
        script = Path(self.unlocked["PATH"].split(os.pathsep)[0]) / "hdiutil"
        script.write_text(f"#!/bin/sh\n{HDIUTIL} \"$@\" || exit 1\n[ \"$1\" != detach ]\n", encoding="utf-8")
        # when
        result = self.verify(copy)
        # then
        attached = subprocess.run([HDIUTIL, "info"], capture_output=True, text=True, check=True).stdout
        self.assertEqual((0, True), (result.code, result.data["verified"]))
        self.assertNotIn(os.path.realpath(copy), attached)

    def test_cancelled_dialog_leaves_no_image(self) -> None:
        """암호 창을 취소하면 백업이 실패하고 이미지도 임시 사본도 남지 않는다."""
        # given
        self.plan()
        dialog = Path(self.unlocked["PATH"].split(os.pathsep)[0]) / "osascript"
        dialog.write_text("#!/bin/sh\necho 'User canceled.' >&2\nexit 1\n", encoding="utf-8")
        # when
        result = self.run_script(
            *self.backup_command(), environment=self.unlocked)
        # then
        self.assertEqual(1, result.code)
        self.assertIn("passphrase", result.data["error"])
        self.assertEqual([], list(self.backup_dir.iterdir()))

    def plan(self) -> dict[str, dict]:
        merged = self.offer_all(self.survey())
        return {item["host"]: item for item in merged.data["items"] if item["kind"] == "old-session-records"}

    def backup_command(self, *hosts: str) -> list[str]:
        items = {item["host"]: item["id"] for item in json.loads((self.out / "plan.json").read_text(encoding="utf-8"))["items"]
                 if item["kind"] == "old-session-records"}
        selected = [value for host in hosts or items for value in ("--select", str(items[host]))]
        return ["backup", "--plan", str(self.out / "plan.json"), "--out", str(self.backup_dir), *selected]

    def test_backup_holds_only_the_selected_records(self) -> None:
        """사용자가 고른 항목의 기록만 백업 이미지에 담는다."""
        # given
        self.plan()
        # when
        result = self.run_script(*self.backup_command("claude"), environment=self.unlocked)
        # then
        records = json.loads((self.backup_dir / "backup.json").read_text(encoding="utf-8"))["records"]
        self.assertEqual((0, ["claude-projects"]), (result.code, [record["root"] for record in records]))

    def test_image_is_detached_even_when_its_devices_cannot_be_listed(self) -> None:
        """연결된 장치 목록을 읽지 못하면 마운트 위치로 연결을 끊고 실패를 알린다."""
        # given
        copy = self.downloaded(self.back_up())
        script = Path(self.unlocked["PATH"].split(os.pathsep)[0]) / "hdiutil"
        script.write_text(f"#!/bin/sh\n[ \"$1\" = info ] && exit 1\nexec {HDIUTIL} \"$@\"\n", encoding="utf-8")
        # when
        result = self.verify(copy)
        # then
        attached = subprocess.run([HDIUTIL, "info"], capture_output=True, text=True, check=True).stdout
        self.assertEqual(1, result.code)
        self.assertNotIn(os.path.realpath(copy), attached)

    def back_up(self) -> Result:
        self.plan()
        result = self.run_script(
            *self.backup_command(), environment=self.unlocked)
        self.assertEqual(0, result.code, result.data)
        return result

    def verify(self, downloaded: Path, environment: dict[str, str] | None = None) -> Result:
        return self.run_script(
            "verify-backup", "--backup", str(self.backup_dir / "backup.json"), "--downloaded", str(downloaded),
            environment=environment or self.unlocked)

    def downloaded(self, backup: Result) -> Path:
        copy = self.root / "downloads" / "copy.dmg"
        copy.parent.mkdir(exist_ok=True)
        shutil.copyfile(backup.data["image"], copy)
        return copy

    def delete_records(self, *hosts: str) -> Result:
        items = self.plan()
        selected = [value for host in hosts for value in ("--select", str(items[host]["id"]))]
        return self.run_script(
            "delete", "--plan", str(self.out / "plan.json"), "--backup", str(self.backup_dir / "backup.json"), *selected,
            environment=self.unlocked)

    def test_backup_then_restore_returns_identical_records(self) -> None:
        """백업을 확인하고 기록을 지운 뒤 되돌리면 모든 기록이 바이트까지 같다."""
        # given
        before = {path: path.read_bytes() for path in (*self.records.values(), self.claude_record)}
        copy = self.downloaded(self.back_up())
        self.assertEqual(0, self.verify(copy).code)
        deleted = self.delete_records("codex", "claude")
        self.assertEqual(0, deleted.code, deleted.data)
        self.assertFalse(any(path.exists() for path in before))
        # when
        restored = self.run_script("restore", "--image", str(copy), "--all", *self.root_options(), environment=self.unlocked)
        # then
        self.assertEqual(0, restored.code, restored.data)
        self.assertEqual(before, {path: path.read_bytes() for path in before})

    def test_failed_verification_blocks_every_deletion(self) -> None:
        """암호가 틀리거나 내려받은 파일이 한 바이트라도 다르면 확인이 실패하고 아무 기록도 지우지 않는다."""
        # given
        copy = self.downloaded(self.back_up())
        damaged = copy.with_name("damaged.dmg")
        content = bytearray(copy.read_bytes())
        content[len(content) // 2] ^= 1
        damaged.write_bytes(content)
        wrong = self.with_passphrase("another-passphrase")
        self.keychain.unlink()
        for name, attempt in {
            "wrong passphrase": lambda: self.verify(copy, wrong),
            "changed byte": lambda: self.verify(damaged),
            "never verified": lambda: None,
        }.items():
            with self.subTest(name):
                # when
                verified = attempt()
                deleted = self.delete_records("codex")
                # then
                self.assertIn(verified.code if verified else 1, (1, 2))
                self.assertEqual(2, deleted.code, deleted.data)
                self.assertTrue(all(path.exists() for path in self.records.values()))

    def test_later_failed_check_withdraws_an_earlier_pass(self) -> None:
        """한 번 확인된 백업도 다시 확인할 때 암호가 틀리거나 hdiutil이 없으면 더는 삭제 근거가 되지 않는다."""
        copy = self.downloaded(self.back_up())
        without_tool = {**self.probe_environment(missing="hdiutil"), "PATH": str(self.root / "empty")}
        for name, environment in {"passphrase": self.with_passphrase("another-passphrase"), "no hdiutil": without_tool}.items():
            with self.subTest(name):
                # given
                verified = self.verify(copy)
                self.assertEqual(0, verified.code, verified.data)
                self.keychain.unlink(missing_ok=True)
                # when
                failed = self.verify(copy, environment)
                deleted = self.delete_records("codex")
                # then
                self.assertNotEqual(0, failed.code)
                self.assertEqual(2, deleted.code)
                self.assertTrue(all(path.exists() for path in self.records.values()))

    def test_session_resumed_after_the_merge_is_not_backed_up(self) -> None:
        """병합한 뒤 다시 시작된 세션의 기록은 백업에 넣지 않고 빠졌다고 알린다."""
        # given
        self.plan()
        self.records["second"].write_bytes(b"resumed")
        # when
        result = self.run_script(
            *self.backup_command(), environment=self.unlocked)
        # then
        self.assertEqual(1, result.code)
        self.assertEqual(2, result.data["record_count"])
        self.assertIn(SESSIONS["second"], repr(result.data["left_out"]))

    def test_restore_ignores_a_link_that_leads_out_of_the_image(self) -> None:
        """이미지 안의 기록이 밖을 가리키는 심볼릭 링크이면 그 내용을 복사하지 않는다."""
        # given
        outside = self.write(self.root / "outside.txt", 50)
        source = self.root / "hostile"
        link = source / "records" / "codex-sessions" / "2026" / "link.jsonl"
        link.parent.mkdir(parents=True)
        link.symlink_to(outside)
        manifest = [{"root": "codex-sessions", "relative": "2026/link.jsonl", "size": 50,
                     "sha256": hashlib.sha256(outside.read_bytes()).hexdigest()}]
        (source / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        image = self.root / "hostile.dmg"
        self.addCleanup(detach_image, str(image))
        subprocess.run([HDIUTIL, "create", "-quiet", "-encryption", "AES-256", "-stdinpass", "-format", "ULFO", "-fs", "APFS",
                        "-srcfolder", str(source), str(image)], input=PASSPHRASE.encode(), check=True)
        # when
        result = self.run_script("restore", "--image", str(image), "--all", *self.root_options(), environment=self.unlocked)
        # then
        self.assertEqual(1, result.code)
        self.assertFalse((self.codex / "sessions" / "2026" / "link.jsonl").exists())

    def test_record_changed_after_the_backup_is_kept(self) -> None:
        """같은 날 폴더의 두 기록 중 백업 뒤에 바뀐 기록만 남기고, 확인된 기록은 지운다."""
        # given
        copy = self.downloaded(self.back_up())
        self.assertEqual(0, self.verify(copy).code)
        changed = self.records["second"]
        changed.write_bytes(b"y" * 9000)
        self.age(self.codex / "sessions")
        # when
        result = self.delete_records("codex")
        # then
        self.assertEqual(1, result.code)
        self.assertEqual({"backup"}, self.checks_of(result.data["skipped"][0]))
        self.assertEqual((False, True), (self.records["first"].exists(), changed.exists()))

    def test_restore_never_overwrites_an_existing_record(self) -> None:
        """이미 있는 기록은 되돌리지 않고 그대로 두며, 없는 기록만 되돌린다."""
        # given
        copy = self.downloaded(self.back_up())
        self.records["first"].write_bytes(b"newer")
        self.records["second"].unlink()
        # when
        restored = self.run_script("restore", "--image", str(copy), "--all", *self.root_options(), environment=self.unlocked)
        # then
        self.assertEqual(1, restored.code)
        self.assertEqual(b"newer", self.records["first"].read_bytes())
        self.assertEqual(9000, self.records["second"].stat().st_size)

    def test_passphrase_reaches_no_argument_output_or_file(self) -> None:
        """암호는 명령 인자, 출력, 스크립트가 남긴 파일 어디에도 나타나지 않는다."""
        # given
        backup = self.back_up()
        # when
        verified = self.verify(self.downloaded(backup))
        # then
        written = b"".join(path.read_bytes() for path in self.out.rglob("*") if path.is_file())
        shown = self.argument_log.read_text() + repr(backup) + repr(verified)
        self.assertNotIn(PASSPHRASE, shown)
        self.assertNotIn(PASSPHRASE.encode(), written)
        self.assertEqual(["backup.json", "session-records"], sorted({p.name.split("-2")[0] for p in self.backup_dir.iterdir()}))


class RecordsWithoutBackupCase(FixtureCase):
    def test_records_are_not_offered_without_the_image_tool(self) -> None:
        """hdiutil이 없는 컴퓨터에서는 다른 호스트가 동의해도 오래된 세션 기록을 제안하지 않는다."""
        # given
        self.write(self.codex / "sessions" / "2026" / "01" / "01" / f"rollout-{SESSIONS['first']}.jsonl")
        self.age(self.codex / "sessions")
        survey = self.survey()
        self.script_environment = {**self.script_environment, "PATH": str(self.root / "empty")}
        # when
        merged = self.offer_all(survey)
        # then
        item = next(entry for entry in merged.data["items"] if entry["kind"] == "old-session-records")
        self.assertEqual("report-only", item["verdict"])
        self.assertIn("backup", self.checks_of(item))

    def test_records_are_not_deleted_without_a_verified_backup(self) -> None:
        """백업 파일 없이 오래된 세션 기록을 고르면 거부하고 아무것도 지우지 않는다."""
        # given
        folder = self.codex / "sessions" / "2026" / "01" / "01"
        record = self.write(folder / f"rollout-{SESSIONS['first']}.jsonl")
        self.age(self.codex / "sessions", days=60)
        merged = self.offer_all(self.survey())
        item = next(entry for entry in merged.data["items"] if entry["kind"] == "old-session-records")
        # when
        result = self.delete(str(item["id"]))
        # then
        self.assertEqual(2, result.code)
        self.assertIn("backup", result.data["error"])
        self.assertTrue(record.exists())


if __name__ == "__main__":
    unittest.main()
