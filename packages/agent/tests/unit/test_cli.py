"""
The agent command line: serving needs an identity, and enrollment fails cleanly.
"""

from io import StringIO
from pathlib import Path

import pytest

from virtbyte_agent.cli import main


def test_serving_without_any_identity_is_refused() -> None:
    with pytest.raises(SystemExit, match="mTLS is mandatory"):
        main(["serve"])


def test_serving_from_a_directory_without_enrollment_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tmp_path.chmod(0o700)
    monkeypatch.setenv("VIRTBYTE_AGENT_STATE_DIR", str(tmp_path))

    with pytest.raises(SystemExit, match="no completed enrollment"):
        main([])


def test_a_state_directory_cannot_be_mixed_with_manual_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VIRTBYTE_AGENT_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("VIRTBYTE_AGENT_TLS_CERT", str(tmp_path / "c"))

    with pytest.raises(SystemExit, match="do not combine"):
        main([])


def test_enroll_with_a_malformed_pin_fails_cleanly(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("sys.stdin", StringIO("token\n"))

    status = main(
        ["enroll", "--endpoint", "https://127.0.0.1:1", "--server-pin", "nope", "--state-dir", str(tmp_path / "s")]
    )

    assert status == 1
    assert "sha256" in capsys.readouterr().err
