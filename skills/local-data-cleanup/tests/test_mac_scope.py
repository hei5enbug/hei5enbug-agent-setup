#!/usr/bin/env python3
"""맥 전체 범위(--scope mac) 조사가 다시 만들 수 있는 항목만 제안하고, 고른 것만 지우는지 검사한다."""

from __future__ import annotations

import subprocess
import sys
import unittest
from pathlib import Path

from data_fixture import SCRIPT_DIR, FixtureCase, Result

sys.path.insert(0, str(SCRIPT_DIR))

from data_measure import least_size, measure, total_size  # noqa: E402

CACHEDIR_TAG = "Signature: 8a477f597d28d172789f06886806bc55\n# This file is a cache directory tag created by cargo.\n"
TRIPLE = "aarch64-apple-darwin"
CLONE_SIZES = (16 << 10, 1 << 20)
WATCHED_COMMANDS = ("xcrun", "docker", "go", "cargo", "rustup", "npm", "brew", "tmutil")


class MacCase(FixtureCase):
    def mac_survey(self, *extra: str, environment: dict[str, str] | None = None) -> Result:
        return self.run_script(
            "survey", "--scope", "mac", "--min-size", "0", *extra, "--out", str(self.out / "survey.json"),
            environment=environment,
        )

    def mac_plan(self) -> Result:
        return self.run_script(
            "merge", "--survey", str(self.out / "survey.json"), "--self-host", "claude", "--out", str(self.out / "plan.json"),
        )

    def cargo_project(self, name: str, *, tag: bool = True, ignored: bool = True) -> Path:
        project = self.home / "code" / name
        project.mkdir(parents=True)
        (project / "Cargo.toml").write_text("[package]\nname = \"demo\"\n", encoding="utf-8")
        (project / ".gitignore").write_text("target/\n" if ignored else "\n", encoding="utf-8")
        target = project / "target"
        self.write(target / "debug" / "demo.bin")
        self.write(target / "release" / "demo.bin")
        self.write(target / "release" / "bundle" / "demo.dmg")
        self.write(target / "cargo-timings" / "timing.html")
        self.write(target / "out" / "arch" / "release" / "bundle" / "deep.dmg")
        self.write(target / "out" / "arch" / "demo.bin")
        if tag:
            (target / "CACHEDIR.TAG").write_text(CACHEDIR_TAG, encoding="utf-8")
        self.git(project, "init", "-q")
        self.git(project, "add", "-A")
        self.git(project, "-c", "maintenance.auto=false", "commit", "-q", "-m", "demo")
        self.age(project)
        return target

    def offered(self, plan: Result) -> dict[str, dict]:
        return {item["display"]: item for item in plan.data["items"] if item["verdict"] == "offer"}


class CargoCase(MacCase):
    def test_tagged_ignored_target_is_deleted_except_bundles_and_timings(self) -> None:
        """Cargo 표시가 있고 Git이 무시하는 target만 제안하고, 지운 뒤에도 bundle과 cargo-timings는 남는다."""
        # given
        target = self.cargo_project("demo-a")
        self.cargo_project("demo-untagged", tag=False)
        self.cargo_project("demo-tracked", ignored=False)
        # when
        self.assertEqual(0, self.mac_survey().code)
        plan = self.mac_plan()
        offered = self.offered(plan)
        self.assertEqual({"<home>/code/demo-a/target"}, set(offered))
        result = self.delete(str(offered["<home>/code/demo-a/target"]["id"]))
        # then
        self.assertEqual(0, result.code, result.data)
        self.assertEqual(
            ["CACHEDIR.TAG", "cargo-timings/timing.html", "out/arch/release/bundle/deep.dmg", "release/bundle/demo.dmg"],
            [name for name in self.tree(target) if (target / name).is_file()],
        )
        self.assertTrue((self.home / "code" / "demo-tracked" / "target" / "debug" / "demo.bin").exists())

    def test_target_opened_after_the_survey_is_skipped(self) -> None:
        """조사한 뒤에 프로세스가 연 target은 삭제 단계에서 건너뛴다."""
        # given
        target = self.cargo_project("demo-a")
        self.mac_survey()
        offered = self.offered(self.mac_plan())
        opened = self.probe_environment(open_paths=(target / "debug" / "demo.bin",))
        # when
        number = str(offered["<home>/code/demo-a/target"]["id"])
        result = self.run_script("delete", "--plan", str(self.out / "plan.json"), "--select", number, environment=opened)
        # then
        self.assertEqual(1, result.code)
        self.assertEqual({"open"}, self.checks_of(result.data["skipped"][0]))
        self.assertTrue((target / "debug" / "demo.bin").exists())


class ToolCacheCase(MacCase):
    def toolchain(self, name: str) -> Path:
        folder = self.home / ".rustup" / "toolchains" / name
        self.write(folder / "bin" / "rustc")
        self.write(self.home / ".rustup" / "update-hashes" / name, 20)
        self.age(folder)
        self.age(self.home / ".rustup" / "update-hashes")
        return folder

    def test_only_unreferenced_toolchains_are_candidates(self) -> None:
        """기본값, override, rust-toolchain.toml이 가리키는 버전과 stable은 빼고 나머지 Rust 버전만 후보가 된다."""
        # given
        for channel in ("stable", "1.60.0", "1.70.0", "1.80.0", "1.90.0", "1.96.0", "nightly-2026-01-01"):
            self.toolchain(f"{channel}-{TRIPLE}")
        self.write(self.home / ".rustup" / "toolchains" / "my-local-build" / "bin" / "rustc")
        (self.home / ".rustup" / "settings.toml").write_text(
            f'version = "12"\ndefault_toolchain = "1.90.0-{TRIPLE}"\n\n[overrides]\n"/work/demo" = "1.80.0-{TRIPLE}"\n',
            encoding="utf-8",
        )
        project = self.home / "code" / "pinned"
        project.mkdir(parents=True)
        (project / "rust-toolchain.toml").write_text('[toolchain]\nchannel = "1.96.0"\n', encoding="utf-8")
        hidden = self.home / ".worktrees" / "pinned"
        hidden.mkdir(parents=True)
        (hidden / "rust-toolchain").write_text("1.60.0\n", encoding="utf-8")
        # when
        result = self.mac_survey()
        # then
        found = {item["display"].rsplit("/", 1)[1] for item in result.data["items"] if item["kind"] == "unused-rust-toolchain"}
        self.assertEqual({f"1.70.0-{TRIPLE}", f"nightly-2026-01-01-{TRIPLE}"}, found)

    def test_module_and_package_caches_are_candidates(self) -> None:
        """Go 모듈 캐시와 npm 다운로드 캐시는 후보이고, npm의 다른 폴더는 후보가 아니다."""
        # given
        self.write(self.home / "go" / "pkg" / "mod" / "cache" / "download" / "demo.zip")
        self.write(self.home / "go" / "pkg" / "mod" / "example.com" / "demo@v1.0.0" / "auth.json")
        self.write(self.home / ".npm" / "_cacache" / "content" / "demo")
        self.write(self.home / ".npm" / "_npx" / "demo" / "package.json")
        self.age(self.home / "go")
        self.age(self.home / ".npm")
        # when
        result = self.mac_survey()
        # then
        candidates = {item["display"] for item in result.data["items"] if item["verdict"] == "candidate"}
        self.assertEqual({"<home>/go/pkg/mod", "<home>/.npm/_cacache"}, candidates)

    def test_older_ide_version_keeps_history(self) -> None:
        """이전 IDE 버전에서는 정해진 캐시만 지우고 LocalHistory와 AI 기록, 최신 버전은 그대로 둔다."""
        # given
        base = self.home / "Library" / "Caches" / "JetBrains"
        for version in ("DemoIdea2025.3", "DemoIdea2026.1"):
            for name in ("caches", "jcef_cache", "LocalHistory", "aia"):
                self.write(base / version / name / "data.db")
        self.age(base)
        # when
        self.mac_survey()
        offered = self.offered(self.mac_plan())
        result = self.delete(*(str(item["id"]) for item in offered.values()))
        # then
        self.assertEqual(["<home>/Library/Caches/JetBrains/DemoIdea2025.3"], list(offered))
        self.assertEqual(0, result.code, result.data)
        self.assertEqual(["LocalHistory", "aia"], sorted(p.name for p in (base / "DemoIdea2025.3").iterdir()))
        self.assertEqual(4, len(list((base / "DemoIdea2026.1").iterdir())))


class ReportCase(MacCase):
    def test_unknown_folder_is_reported_and_cannot_be_deleted(self) -> None:
        """용도를 모르는 큰 폴더는 크기만 보고하고, 번호를 골라도 삭제를 거부한다."""
        # given
        folder = self.home / "experiment"
        self.write(folder / "raw.bin", 3 << 20)
        self.age(folder)
        # when
        self.mac_survey("--large-min", "2M")
        plan = self.mac_plan()
        item = self.item(plan, "<home>/experiment")
        result = self.delete(str(item["id"]))
        # then
        self.assertEqual(("large-folder", "report-only"), (item["kind"], item["verdict"]))
        self.assertGreaterEqual(item["size"], 3 << 20)
        self.assertEqual(2, result.code)
        self.assertTrue((folder / "raw.bin").exists())

    def test_report_names_the_folder_a_person_recognizes(self) -> None:
        """실험 폴더와 휴지통은 한 줄로, 여러 큰 폴더가 든 곳은 각각, Docker는 앱 데이터 중 유일하게 보고한다."""
        # given
        containers = self.home / "Library" / "Containers"
        for path in (
            self.home / "experiment" / "store" / "runs",
            self.home / "code" / "one",
            self.home / "code" / "two",
            self.home / ".local" / "state" / "tool",
            self.home / ".Trash" / "old-a",
            self.home / ".Trash" / "old-b",
            containers / "com.docker.docker" / "Data",
            containers / "com.example.private" / "Data",
        ):
            self.write(path / "raw.bin", 3 << 20)
        # when
        result = self.mac_survey("--large-min", "2M")
        # then
        shown = {item["display"].removeprefix("<home>/") for item in result.data["items"] if item["kind"] == "large-folder"}
        self.assertEqual(
            {"experiment", "code/one", "code/two", ".local/state/tool", ".Trash", "Library/Containers/com.docker.docker"}, shown
        )

    def test_survey_starts_no_tool_that_can_change_state(self) -> None:
        """조사 중에는 시뮬레이터, Docker, 패키지 도구처럼 상태를 바꿀 수 있는 명령을 실행하지 않는다."""
        # given
        self.cargo_project("demo-a")
        self.write(self.home / "go" / "pkg" / "mod" / "cache" / "demo.zip")
        environment = self.probe_environment()
        commands = Path(environment["PATH"].split(":")[0])
        marker = self.root / "started"
        for name in WATCHED_COMMANDS:
            (commands / name).write_text(f"#!/bin/sh\necho {name} >> '{marker}'\n", encoding="utf-8")
            (commands / name).chmod(0o755)
        # when
        result = self.mac_survey(environment=environment)
        # then
        self.assertEqual(0, result.code)
        self.assertFalse(marker.exists())


class CloneSizeCase(FixtureCase):
    def test_clones_of_one_file_count_once(self) -> None:
        """한 파일의 APFS clone 두 개는 크기를 한 번만 세고, 밖에 clone이 남으면 최소 회수량에서 뺀다."""
        for size in CLONE_SIZES:
            with self.subTest(size=size):
                # given
                folder = self.work / f"clones-{size}"
                original = self.write(folder / "a.bin", size)
                copied = subprocess.run(["cp", "-c", str(original), str(folder / "b.bin")], capture_output=True, check=False)
                if sys.platform != "darwin" or copied.returncode != 0:
                    self.skipTest("the file system has no clones")
                # when
                measured = [measure(str(folder))]
                # then
                self.assertLess(total_size(measured), size * 3 // 2)
                self.assertGreaterEqual(total_size(measured), size)
                self.assertLess(least_size(measured), size // 2)


if __name__ == "__main__":
    unittest.main()
