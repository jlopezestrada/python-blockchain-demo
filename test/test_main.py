"""``main.py`` is only a launcher. The commands are tested in ``test_cli.py``."""

import ast
import os
import runpy
import subprocess
import sys
from pathlib import Path

import main
import pytest

from blockchain_demo import cli

ROOT = Path(main.__file__).resolve().parent
SCRIPT = ROOT / "main.py"


def start(*arguments, cwd=ROOT, **environment):
    return subprocess.run(
        [sys.executable, *arguments],
        cwd=cwd,
        env={**os.environ, **environment},
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )


def test_it_runs_the_command_line():
    assert main.main is cli.main


def test_the_exit_code_reaches_the_shell(tmp_path):
    good = start(SCRIPT, "--difficulty", "1", cwd=tmp_path, PYTHONIOENCODING="utf-8")
    assert (good.returncode, good.stderr) == (0, "")
    assert "BLOCKCHAIN LEDGER EXPORT" in good.stdout
    bad = start(SCRIPT, "validate", "nothing.jsonl", cwd=tmp_path)
    assert (bad.returncode, bad.stdout) == (1, "")
    assert bad.stderr == "Error: there is no file nothing.jsonl\n"
    assert start(SCRIPT, "--difficulty", "9").returncode == 2


def test_the_package_runs_as_a_module():
    result = start("-m", "blockchain_demo", "--difficulty", "0", PYTHONPATH=str(ROOT / "src"))
    assert result.returncode == 0
    assert "  python -m blockchain_demo --difficulty 3  " in result.stdout


def test_the_sources_come_before_an_installed_copy(tmp_path):
    (tmp_path / "blockchain_demo.py").write_text("raise RuntimeError('the wrong one')")
    result = start(SCRIPT, "--version", PYTHONPATH=str(tmp_path))
    assert (result.returncode, result.stdout) == (0, "1.0.0\n")


@pytest.mark.parametrize("version", [(2, 7), (3, 8), (3, 10)])
def test_an_old_python_gets_a_clear_message(monkeypatch, version):
    monkeypatch.setattr(sys, "version_info", (*version, 1, "final", 0))
    with pytest.raises(SystemExit) as error:
        runpy.run_path(str(SCRIPT))
    assert error.value.code == (
        "This demo needs Python 3.11 or newer; you have {}.{}".format(*version)
    )


def test_an_old_python_can_read_it():
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"), feature_version=(3, 4))
    modern = ast.JoinedStr, ast.AnnAssign, ast.NamedExpr, ast.Match, ast.AsyncFunctionDef
    assert not [node for node in ast.walk(tree) if isinstance(node, modern)]
    # Nothing but the version of Python is looked at before the check.
    assert [type(node) for node in tree.body[:3]] == [ast.Expr, ast.Import, ast.If]
    assert [name.name for name in tree.body[1].names] == ["sys"]
