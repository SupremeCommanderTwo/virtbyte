"""
The state directory must be private, real and exclusive.
"""

import os
from pathlib import Path

import pytest

from virtbyte_agent.security.state import StateError, load_identity, locked_state, write_private


def test_a_new_directory_is_created_private(tmp_path: Path) -> None:
    target = tmp_path / "state"

    with locked_state(target):
        pass

    assert oct(target.stat().st_mode & 0o777) == "0o700"


@pytest.mark.parametrize("mode", [0o755, 0o770, 0o777, 0o500])
def test_a_directory_with_the_wrong_mode_is_refused(tmp_path: Path, mode: int) -> None:
    target = tmp_path / "state"
    target.mkdir()
    target.chmod(mode)

    with pytest.raises(StateError, match="0700"), locked_state(target):
        pass


def test_a_symlinked_directory_is_refused(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir(mode=0o700)
    link = tmp_path / "link"
    link.symlink_to(real)

    with pytest.raises(StateError, match="real directory"), locked_state(link):
        pass


def test_a_second_writer_is_locked_out(tmp_path: Path) -> None:
    target = tmp_path / "state"

    with locked_state(target), pytest.raises(StateError, match="another enrollment"), locked_state(target):
        pass


def test_the_lock_is_released_afterwards(tmp_path: Path) -> None:
    target = tmp_path / "state"
    with locked_state(target):
        pass

    with locked_state(target):
        pass


def test_files_are_written_private_and_atomically(tmp_path: Path) -> None:
    target = tmp_path / "secret"

    write_private(target, b"one")
    write_private(target, b"two")

    assert target.read_bytes() == b"two"
    assert oct(target.stat().st_mode & 0o777) == "0o600"
    assert not (tmp_path / "secret.tmp").exists()


def test_a_directory_without_a_manifest_is_not_enrolled(tmp_path: Path) -> None:
    assert load_identity(tmp_path) is None


def test_the_identity_is_read_from_the_manifest(tmp_path: Path) -> None:
    tmp_path.chmod(0o700)
    (tmp_path / "enrollment.json").write_text('{"node_id": "n1"}')

    identity = load_identity(tmp_path)

    assert identity is not None
    assert identity.node_id == "n1"
    assert identity.key == tmp_path / "key.pem"
    assert os.access(tmp_path, os.R_OK)


def test_a_corrupt_manifest_is_refused(tmp_path: Path) -> None:
    tmp_path.chmod(0o700)
    (tmp_path / "enrollment.json").write_text("{not json")

    with pytest.raises(StateError, match="unreadable"):
        load_identity(tmp_path)
