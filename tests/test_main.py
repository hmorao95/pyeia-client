"""This module tests :mod:`eia_api.__main__` (``python -m eia_api``)."""

from __future__ import annotations  # For postponed evaluation of annotations

import runpy  # For running the package as ``python -m``
import sys  # For the command-line arguments

import pytest  # For monkeypatching, output capture and raises


def test_python_m_runs_the_cli(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """This function checks that ``python -m eia_api`` runs the same CLI as the console script."""
    monkeypatch.setattr(sys, "argv", ["pyeia-client", "--help"])
    with pytest.raises(SystemExit) as excinfo:
        runpy.run_module("eia_api", run_name="__main__")
    assert excinfo.value.code == 0
    assert "--log_level" in capsys.readouterr().err  # Fire prints help on stderr
