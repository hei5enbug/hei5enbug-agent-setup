#!/usr/bin/env python3
"""워크트리 백업 스크립트가 변경 내용의 기준 반영 여부를 읽기 전용으로 진단하고, 백업을 검증해 복원 가능성을 보장하는지 검사한다."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "worktree_backup.py"
GIT_ENV = {
    **os.environ,
    "GIT_AUTHOR_NAME": "demo", "GIT_AUTHOR_EMAIL": "demo@example.com",
    "GIT_COMMITTER_NAME": "demo", "GIT_COMMITTER_EMAIL": "demo@example.com",
    "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull, "GIT_OPTIONAL_LOCKS": "0",
}


def sh(path: Path, *args: str) -> str:
    done = subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True, text=True, env=GIT_ENV)
    return done.stdout


def write(path: Path, name: str, text: str) -> None:
    (path / name).write_text(text, encoding="utf-8")


def commit(path: Path, name: str, text: str) -> None:
    write(path, name, text)
    sh(path, "add", name)
    sh(path, "commit", "-q", "-m", f"change {name}")


def run(*args: str) -> tuple[int, dict | None, str]:
    done = subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True, check=False)
    try:
        data = json.loads(done.stdout)
    except ValueError:
        data = None
    return done.returncode, data, done.stdout


def make_repo(root: Path, name: str) -> Path:
    """Create a repository whose `base` branch is one commit ahead of the checked-out `main`."""
    path = root / name
    path.mkdir()
    sh(path, "init", "-q", "-b", "main")
    write(path, ".gitignore", "ignored.log\n")
    write(path, "a.txt", "one\n")
    write(path, "b.txt", "one\n")
    sh(path, "add", ".")
    sh(path, "commit", "-q", "-m", "first")
    commit(path, "a.txt", "two\n")
    commit(path, "b.txt", "two\n")
    write(path, "extra.txt", "extra\n")
    sh(path, "add", "extra.txt")
    sh(path, "commit", "-q", "-m", "extra")
    sh(path, "branch", "base")
    sh(path, "reset", "-q", "--hard", "HEAD~3")
    return path


def dirty_like_base(path: Path) -> None:
    write(path, "a.txt", "two\n")
    write(path, "b.txt", "two\n")
    sh(path, "add", "b.txt")
    write(path, "extra.txt", "extra\n")


def dirty_unique(path: Path) -> None:
    commit(path, "c.txt", "unique commit\n")
    write(path, "b.txt", "staged unique\n")
    sh(path, "add", "b.txt")
    write(path, "a.txt", "unstaged unique\n")
    write(path, "new.txt", "new untracked\n")
    write(path, "ignored.log", "ignored content\n")


class Rig(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()

    def diagnose(self, path: Path, base: str = "base") -> dict:
        code, data, out = run("diagnose", "--path", str(path), "--base", base)
        self.assertEqual(code, 0, out)
        return data

    def make_backup(self, path: Path) -> Path:
        code, data, out = run("backup", "--path", str(path), "--dest", str(self.root / "backups"))
        self.assertEqual(code, 0, out)
        self.assertTrue(data["ok"], out)
        return Path(data["backup"])

    def verify(self, path: Path, folder: Path) -> dict:
        code, data, out = run("verify", "--path", str(path), "--backup", str(folder))
        self.assertEqual(code, 0, out)
        return data


class DiagnoseTest(Rig):
    def test_기준에_이미_있는_변경과_추적되지_않은_파일은_represented로_분류한다(self) -> None:
        """tracked patch와 untracked 파일이 기준에 있는 내용과 같으면 전체 판정이 represented다."""
        # Given
        path = make_repo(self.root, "demo-a")
        dirty_like_base(path)
        # When
        result = self.diagnose(path)
        # Then
        self.assertEqual(result["verdict"], "represented")
        self.assertEqual(result["categories"], {
            "staged": "represented", "unstaged": "represented", "untracked": "represented", "commits": "none"})

    def test_고유한_변경과_커밋이_있으면_unique로_분류한다(self) -> None:
        """기준에 없는 staged, unstaged, untracked 변경과 커밋은 모두 unique다."""
        # Given
        path = make_repo(self.root, "demo-b")
        dirty_unique(path)
        # When
        result = self.diagnose(path)
        # Then
        self.assertEqual(result["verdict"], "unique")
        self.assertEqual(result["categories"], {
            "staged": "unique", "unstaged": "unique", "untracked": "unique", "commits": "unique"})

    def test_변경이_없으면_모든_범주가_none이고_represented다(self) -> None:
        """깨끗한 워크트리는 모든 범주가 none이며 전체 판정은 represented다."""
        # Given
        path = make_repo(self.root, "demo-a")
        # When
        result = self.diagnose(path)
        # Then
        self.assertEqual(result["verdict"], "represented")
        self.assertEqual(set(result["categories"].values()), {"none"})

    def test_기준에_같은_패치가_있는_커밋은_represented로_본다(self) -> None:
        """git cherry가 같은 패치로 보고하는 커밋은 기준에 반영된 것으로 본다."""
        # Given
        path = make_repo(self.root, "demo-a")
        sh(path, "cherry-pick", "base~1")
        # When
        result = self.diagnose(path)
        # Then
        self.assertEqual(result["categories"]["commits"], "represented")

    def test_기준_ref가_없으면_unreadable이고_git_원문을_출력하지_않는다(self) -> None:
        """기준 ref를 읽지 못하면 unreadable과 짧은 이유만 보고한다."""
        # Given
        path = make_repo(self.root, "demo-c")
        dirty_unique(path)
        # When
        code, data, out = run("diagnose", "--path", str(path), "--base", "missing-ref")
        # Then
        self.assertEqual(code, 0)
        self.assertEqual(data["verdict"], "unreadable")
        self.assertTrue(data["reason"])
        for raw in ("fatal", "error:", "unknown revision", "missing-ref", str(path)):
            self.assertNotIn(raw, out)

    def test_진단은_상태_인덱스_참조를_바꾸지_않는다(self) -> None:
        """diagnose 전후로 status, 인덱스 바이트, refs, config가 그대로다."""
        # Given
        path = make_repo(self.root, "demo-b")
        dirty_unique(path)
        index = Path(sh(path, "rev-parse", "--absolute-git-dir").strip()) / "index"

        def snapshot() -> tuple:
            return (sh(path, "status", "--porcelain=v2"), index.read_bytes(), sh(path, "for-each-ref"),
                    (path / ".git" / "config").read_bytes(), sorted(p.name for p in (path / ".git").iterdir()))

        before = snapshot()
        # When
        self.diagnose(path)
        # Then
        self.assertEqual(snapshot(), before)


class BackupTest(Rig):
    def setUp(self) -> None:
        super().setUp()
        self.path = make_repo(self.root, "demo-b")
        dirty_unique(self.path)

    def test_백업은_매니페스트와_다섯_개의_산출물을_만든다(self) -> None:
        """백업 폴더에 manifest.json, files.tar, index, index-objects.pack, commits.bundle이 있고 무시된 파일도 목록에 있다."""
        # Given
        path = self.path
        # When
        folder = self.make_backup(path)
        # Then
        self.assertEqual(sorted(p.name for p in folder.iterdir()),
                         ["commits.bundle", "files.tar", "index", "index-objects.pack", "manifest.json"])
        manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["head"], sh(self.path, "rev-parse", "HEAD").strip())
        self.assertEqual(manifest["branch"], "main")
        paths = {entry["path"] for entry in manifest["inventory"]}
        self.assertTrue({"ignored.log", "new.txt", "a.txt", ".gitignore"} <= paths)
        self.assertFalse(any(p == ".git" or p.startswith(".git/") for p in paths))

    @unittest.skipIf(os.geteuid() == 0, "root reads every folder")
    def test_읽을_수_없는_폴더가_있으면_백업과_검증이_실패한다(self) -> None:
        """무시된 폴더를 읽을 수 없으면 백업은 만들지 않고, 백업 뒤 읽을 수 없게 된 폴더는 검증을 실패시킨다."""
        # Given
        hidden = self.path / "cache" / "secret"
        hidden.mkdir(parents=True)
        (hidden / "unique.txt").write_text("only here\n", encoding="utf-8")
        (self.path / ".git" / "info" / "exclude").write_text("cache/\n", encoding="utf-8")
        folder = self.make_backup(self.path)
        hidden.chmod(0)
        self.addCleanup(hidden.chmod, 0o755)

        # When
        code, data, out = run("backup", "--path", str(self.path), "--dest", str(self.root / "backups"))
        result = self.verify(self.path, folder)

        # Then
        self.assertEqual(code, 0, out)
        self.assertFalse(data["ok"])
        self.assertFalse(result["ok"])
        self.assertTrue(any(item.startswith("source_unchanged") for item in result["failures"]))

    def test_백업_후_검증이_통과한다(self) -> None:
        """변경 없는 소스에서는 verify가 ok를 반환한다."""
        # Given
        folder = self.make_backup(self.path)
        # When
        result = self.verify(self.path, folder)
        # Then
        self.assertEqual(result, {"ok": True})

    def test_복원하면_staged와_unstaged_상태가_분리되어_유지된다(self) -> None:
        """번들, tar, 인덱스 복사본으로 복원해도 staged는 b.txt, unstaged는 a.txt로 따로 남는다."""
        # Given
        folder = self.make_backup(self.path)
        manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
        restored = self.root / "restored"
        sh(self.root, "init", "-q", str(restored))
        sh(restored, "fetch", "-q", str(folder / "commits.bundle"), "HEAD:refs/bundle/head")
        sh(restored, "update-ref", "--no-deref", "HEAD", manifest["head"])
        # When
        with tarfile.open(folder / "files.tar") as tar:
            tar.extractall(restored, filter="fully_trusted")
        shutil.copyfile(folder / "index", restored / ".git" / "index")
        sh(restored, "update-index", "-q", "--refresh")
        # Then
        self.assertEqual(sh(restored, "diff", "--cached", "--name-status").split(), ["M", "b.txt"])
        self.assertEqual(sh(restored, "diff", "--name-status").split(), ["M", "a.txt"])
        self.assertEqual(sh(restored, "ls-files", "--others", "--exclude-standard").split(), ["new.txt"])

    def test_백업은_소스를_바꾸지_않는다(self) -> None:
        """backup 전후로 소스의 인덱스 바이트와 파일이 그대로다."""
        # Given
        index = Path(sh(self.path, "rev-parse", "--absolute-git-dir").strip()) / "index"
        before = (index.read_bytes(), (self.path / "a.txt").read_bytes())
        # When
        self.make_backup(self.path)
        # Then
        self.assertEqual((index.read_bytes(), (self.path / "a.txt").read_bytes()), before)

    def test_워크트리_안쪽_목적지는_거부한다(self) -> None:
        """백업 폴더가 워크트리 안에 생기면 자기 자신을 포함하므로 거부한다."""
        # Given
        inside = self.path / "inside"
        # When
        code, data, _ = run("backup", "--path", str(self.path), "--dest", str(inside))
        # Then
        self.assertEqual(code, 0)
        self.assertFalse(data["ok"])
        self.assertFalse((self.path / "inside").exists())


class RealisticWorktreeTest(Rig):
    def make_realistic(self) -> tuple[Path, str]:
        """Create a repository on its own default branch, then a `demo` branch with a file staged and edited again."""
        path = self.root / "demo-d"
        path.mkdir()
        sh(path, "init", "-q")
        default = sh(path, "symbolic-ref", "--short", "HEAD").strip()
        write(path, "a.txt", "a\n")
        sh(path, "add", ".")
        sh(path, "commit", "-q", "-m", "base")
        sh(path, "checkout", "-q", "-b", "demo")
        with (path / "a.txt").open("a", encoding="utf-8") as handle:
            handle.write("b\n")
        sh(path, "add", "a.txt")
        with (path / "a.txt").open("a", encoding="utf-8") as handle:
            handle.write("c\n")
        write(path, "n.txt", "new\n")
        write(path, ".gitignore", "x.log\n")
        write(path, "x.log", "log\n")
        return path, default

    def test_한_파일의_staged와_unstaged_변경이_있어도_백업_검증이_통과한다(self) -> None:
        """같은 파일에 staged와 unstaged 변경, untracked와 ignored 파일이 있어도 백업 직후 verify가 ok다."""
        # Given
        path, _ = self.make_realistic()
        folder = self.make_backup(path)
        # When
        result = self.verify(path, folder)
        # Then
        self.assertEqual(result, {"ok": True})

    def test_실제_기본_브랜치_이름을_기준으로_진단한다(self) -> None:
        """기본 브랜치 이름을 가정하지 않고 읽어 온 이름을 기준으로 diagnose하면 변경을 unique로 본다."""
        # Given
        path, default = self.make_realistic()
        # When
        result = self.diagnose(path, default)
        # Then
        self.assertEqual(result["categories"], {
            "staged": "unique", "unstaged": "unique", "untracked": "unique", "commits": "none"})

    def test_백업은_스테이징된_blob을_복원_저장소에서_읽을_수_있게_보존한다(self) -> None:
        """번들에 없는 staged blob도 백업에 담겨, 복원한 저장소에서 staged diff를 읽을 수 있다."""
        # Given
        path, _ = self.make_realistic()
        folder = self.make_backup(path)
        manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
        restored = self.root / "restored"
        sh(self.root, "init", "-q", str(restored))
        sh(restored, "fetch", "-q", str(folder / "commits.bundle"), "HEAD:refs/bundle/head")
        sh(restored, "update-ref", "--no-deref", "HEAD", manifest["head"])
        with (folder / "index-objects.pack").open("rb") as pack:
            subprocess.run(["git", "-C", str(restored), "index-pack", "--stdin"], stdin=pack, check=True,
                           capture_output=True, env=GIT_ENV)
        shutil.copyfile(folder / "index", restored / ".git" / "index")
        # When
        staged = sh(restored, "diff", "--cached", "--name-status")
        # Then
        self.assertEqual(staged.split(), ["M", "a.txt"])


class VerifyFailureTest(Rig):
    def setUp(self) -> None:
        super().setUp()
        self.path = make_repo(self.root, "demo-b")
        dirty_unique(self.path)
        self.folder = self.make_backup(self.path)

    def assert_failed(self, result: dict, check: str) -> None:
        self.assertFalse(result["ok"], result)
        self.assertTrue(any(failure.startswith(check) for failure in result["failures"]), result)

    def test_tar의_한_바이트가_바뀌면_실패한다(self) -> None:
        """files.tar 안 파일 내용 한 바이트가 뒤집히면 tar_integrity가 실패한다."""
        # Given
        tar_path = self.folder / "files.tar"
        data = bytearray(tar_path.read_bytes())
        offset = data.find(b"unstaged unique\n")
        data[offset] ^= 0x01
        tar_path.write_bytes(bytes(data))
        # When
        result = self.verify(self.path, self.folder)
        # Then
        self.assert_failed(result, "tar_integrity")

    def test_번들에_HEAD_커밋이_없으면_실패한다(self) -> None:
        """HEAD보다 앞선 커밋만 담은 번들은 bundle_head가 실패한다."""
        # Given
        scratch = self.root / "scratch"
        sh(self.root, "clone", "-q", str(self.path), str(scratch))
        sh(scratch, "branch", "old", "HEAD~1")
        (self.folder / "commits.bundle").unlink()
        sh(scratch, "bundle", "create", str(self.folder / "commits.bundle"), "old")
        # When
        result = self.verify(self.path, self.folder)
        # Then
        self.assert_failed(result, "bundle_head")

    def test_인덱스_복사본이_바뀌면_실패한다(self) -> None:
        """index 복사본이 바뀌면 index_copy가 실패한다."""
        # Given
        with (self.folder / "index").open("ab") as handle:
            handle.write(b"x")
        # When
        result = self.verify(self.path, self.folder)
        # Then
        self.assert_failed(result, "index_copy")

    def test_백업_뒤_소스_파일이_수정되면_실패한다(self) -> None:
        """백업 뒤 소스 파일을 고치면 source_unchanged가 실패한다."""
        # Given
        write(self.path, "a.txt", "edited after backup\n")
        # When
        result = self.verify(self.path, self.folder)
        # Then
        self.assert_failed(result, "source_unchanged")

    def test_백업_뒤_소스_인덱스가_바뀌면_실패한다(self) -> None:
        """백업 뒤 추가로 stage하면 인덱스 해시가 달라져 source_unchanged가 실패한다."""
        # Given
        sh(self.path, "add", "a.txt")
        # When
        result = self.verify(self.path, self.folder)
        # Then
        self.assert_failed(result, "source_unchanged")

    def test_무시된_파일이_tar에_없으면_실패한다(self) -> None:
        """tar에서 무시된 파일이 빠지면 tar_coverage가 실패한다."""
        # Given
        tar_path = self.folder / "files.tar"
        kept = self.root / "kept.tar"
        with tarfile.open(tar_path) as old, tarfile.open(kept, "w") as new:
            for member in old:
                if member.name != "ignored.log":
                    new.addfile(member, old.extractfile(member) if member.isreg() else None)
        shutil.copyfile(kept, tar_path)
        # When
        result = self.verify(self.path, self.folder)
        # Then
        self.assert_failed(result, "tar_coverage")

    def test_스테이징_객체_팩이_바뀌면_실패한다(self) -> None:
        """index-objects.pack이 손상되면 index_objects가 실패한다."""
        # Given
        with (self.folder / "index-objects.pack").open("ab") as handle:
            handle.write(b"x")
        # When
        result = self.verify(self.path, self.folder)
        # Then
        self.assert_failed(result, "index_objects")

    def test_매니페스트가_없으면_실패하고_소스를_바꾸지_않는다(self) -> None:
        """manifest.json이 없으면 manifest 실패로 보고하고 소스는 그대로다."""
        # Given
        (self.folder / "manifest.json").unlink()
        # When
        result = self.verify(self.path, self.folder)
        # Then
        self.assert_failed(result, "manifest")
        self.assertEqual((self.path / "a.txt").read_text(encoding="utf-8"), "unstaged unique\n")


if __name__ == "__main__":
    unittest.main()
