"""A fresh install must be able to start: everything imported has to be declared."""

import ast
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PACKAGES = {"qfluentwidgets": "pyside6-fluent-widgets", "faster_whisper": "faster-whisper",
            "ctranslate2": "faster-whisper",  # the engine inside faster-whisper
            "jwt": "pyjwt"}
OPTIONAL = {"nvidia"}  # requirements-gpu.txt; the app runs without it


def _names(lines) -> set:
    return {re.split(r"[<>=\[ ]", line)[0].lower() for line in lines}


def _declared() -> set:
    block = re.search(r"^dependencies = \[(.*?)^\]", (ROOT / "pyproject.toml").read_text("utf-8"),
                      re.S | re.M)[1]
    return _names(re.findall(r'"([^"]+)"', block))


def test_every_import_is_declared():
    imported = set()
    for path in (ROOT / "larkyn").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text("utf-8"))):
            if isinstance(node, ast.Import):
                imported |= {alias.name.split(".")[0] for alias in node.names}
            elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
                imported.add(node.module.split(".")[0])
    third_party = imported - set(sys.stdlib_module_names) - {"larkyn"} - OPTIONAL
    missing = {m for m in third_party if PACKAGES.get(m, m).lower() not in _declared()}
    assert not missing


def test_requirements_file_matches_the_package():
    lines = (ROOT / "requirements.txt").read_text("utf-8").splitlines()
    listed = _names(line for line in lines if line and not line.startswith("#"))
    assert listed - {"pytest"} == _declared()
