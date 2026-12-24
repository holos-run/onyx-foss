"""Tests for deployment/holos/schema_version.py, whose output names the shared
data of a preview."""

import importlib.util
import re
from pathlib import Path
from types import ModuleType

import pytest

_SCRIPT = Path(__file__).resolve().parents[4] / "deployment/holos/schema_version.py"


def _script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("schema_version", _SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _migration(directory: Path, revision: str, down: str, body: str = "") -> None:
    (directory / f"{revision}_x.py").write_text(
        f'revision: str = "{revision}"\ndown_revision = {down}\n{body}'
    )


def test_the_repositorys_version_fits_the_label() -> None:
    script = _script()
    version = script.schema_version(script.VERSIONS)
    assert re.fullmatch(r"[0-9a-f]+\.[0-9a-f]{16}", version)


def test_an_edit_of_an_old_migration_changes_the_version(tmp_path: Path) -> None:
    script = _script()
    _migration(tmp_path, "aaa", "None")
    _migration(tmp_path, "bbb", '"aaa"')
    before = script.schema_version(tmp_path)
    _migration(tmp_path, "aaa", "None", "x = 1\n")
    after = script.schema_version(tmp_path)

    assert before.startswith("bbb.") and after.startswith("bbb.")
    assert before != after


def test_a_merge_follows_both(tmp_path: Path) -> None:
    script = _script()
    _migration(tmp_path, "aaa", "None")
    _migration(tmp_path, "bbb", '"aaa"')
    _migration(tmp_path, "ccc", '"aaa"')
    with pytest.raises(SystemExit, match="2 newest migrations, not one: bbb, ccc"):
        script.schema_version(tmp_path)
    _migration(tmp_path, "ddd", '("bbb", "ccc")')
    assert script.schema_version(tmp_path).startswith("ddd.")
