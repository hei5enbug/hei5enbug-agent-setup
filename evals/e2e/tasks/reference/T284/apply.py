import shutil
import sys
from pathlib import Path

repo = Path(sys.argv[1])
files = Path(__file__).with_name("files")
shutil.copytree(files, repo, dirs_exist_ok=True)
