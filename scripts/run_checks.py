"""Run the Python and Node checks with the same isolation locally and in CI."""

import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
HOST_CLIS = {"claude", "codex", "orca"}


def clean_path(path: str, scratch: Path) -> str:
    directories = []
    for index, entry in enumerate(path.split(os.pathsep)):
        directory = Path(os.path.abspath(entry))
        if any((directory / name).is_file() for name in HOST_CLIS):
            filtered = scratch / str(index)
            filtered.mkdir()
            for tool in directory.iterdir():
                if tool.name not in HOST_CLIS:
                    (filtered / tool.name).symlink_to(tool)
            directory = filtered
        directories.append(str(directory))
    return os.pathsep.join(directories)


def main() -> int:
    with TemporaryDirectory(prefix="hei5enbug-checks-") as scratch:
        environment = {name: value for name, value in os.environ.items() if not name.startswith("GIT_CONFIG")}
        environment.update(
            PATH=clean_path(os.environ.get("PATH", os.defpath), Path(scratch)),
            GIT_CONFIG_GLOBAL=os.devnull,
            GIT_CONFIG_NOSYSTEM="1",
        )
        python = subprocess.run([sys.executable, "-m", "pytest"], cwd=ROOT, env=environment)
        if python.returncode:
            return python.returncode

        node_tests = sorted(path for path in ROOT.glob("skills/**/tests/*.mjs") if path.is_file())
        if node_tests:
            node = subprocess.run(["node", "--test", *node_tests], cwd=ROOT, env=environment)
            return node.returncode
        return 0


if __name__ == "__main__":
    sys.exit(main())
