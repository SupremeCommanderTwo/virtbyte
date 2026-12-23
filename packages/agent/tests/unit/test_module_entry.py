"""
``python -m virtbyte_agent`` runs the command line, as the run configs do.
"""

import runpy
import sys

import pytest


def test_the_module_entry_point_runs_the_command_line(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "argv", ["virtbyte_agent", "--help"])

    with pytest.raises(SystemExit) as stopped:
        runpy.run_module("virtbyte_agent", run_name="__main__")

    assert stopped.value.code == 0
    assert "enroll" in capsys.readouterr().out
