"""One version everywhere a user can read it: the package, the installed command and the plugin."""
import json
import tomllib
from pathlib import Path

import cbe

ROOT = Path(__file__).parents[1]


def test_the_plugin_the_package_and_the_command_say_the_same_version():
    package = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    plugin = json.loads((ROOT / "plugin/.claude-plugin/plugin.json").read_text(encoding="utf-8"))["version"]
    assert plugin == package
    assert cbe.__version__ in (package, "source")  # "source": a checkout that is not installed
