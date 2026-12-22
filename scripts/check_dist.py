"""Check what the built wheel and sdist contain. Usage: python scripts/check_dist.py DIST_DIR"""

import sys
import tarfile
from pathlib import Path
from zipfile import ZipFile

LOCAL_PATHS = (b"/Users/", b"/home/")
SDIST_FILES = ("README.md", "LICENSE", "pyproject.toml", "PKG-INFO", ".gitignore")
SDIST_DIRS = ("src/cbe/", "src/cbe_install/", "plugin/skills/codebase-explorer/", "plugin/agents/")

dist = Path(sys.argv[1])
[wheel], [sdist] = dist.glob("*.whl"), dist.glob("*.tar.gz")
with ZipFile(wheel) as archive:
    names = archive.namelist()
    assert all(name.startswith(("cbe/", "cbe_install/", "codebase_explorer-")) for name in names), names
    assert any("LICENSE" in name for name in names)
    assert not any("__pycache__" in name for name in names)
    assert not any(name.startswith("cbe/eval/") for name in names), "benchmark adapters belong in evaluation/"
    for name in names:
        assert not any(path in archive.read(name) for path in LOCAL_PATHS), name
with tarfile.open(sdist) as archive:
    members = [member for member in archive if member.isfile()]
    for member in members:
        relative = member.name.split("/", 1)[1]
        assert relative in SDIST_FILES or relative.startswith(SDIST_DIRS), relative
        assert not relative.startswith("src/cbe/eval/"), relative
        assert not any(path in archive.extractfile(member).read() for path in LOCAL_PATHS), relative
print(f"{wheel.name}: {len(names)} files, {sdist.name}: {len(members)} files, ok")
