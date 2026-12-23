"""
Publication safety of production PKI and application secrets.
"""

import os
from pathlib import Path

import pki_bootstrap
import pytest
from cryptography import x509
from pki_bootstrap import BootstrapOptions, bootstrap

FILES = [
    "node-ca.key",
    "node-ca.crt",
    "issuer.key",
    "issuer.crt",
    "backend.key",
    "backend.crt",
    "enrollment.key",
    "enrollment.crt",
    "agent-client-ca.crt",
    "metrics.token",
    "enrollment.pin",
    ".env",
]


@pytest.mark.parametrize("filename", FILES)
def test_conflict_leaves_all_files_untouched(tmp_path: Path, filename: str) -> None:
    out = tmp_path / "pki"
    out.mkdir(mode=0o700)
    target = out / filename
    target.write_bytes(b"keep")
    target.chmod(0o640)
    with pytest.raises(FileExistsError):
        bootstrap(out, BootstrapOptions(enrollment_hosts=[], secrets_out=out / ".env"))
    assert list(out.iterdir()) == [target]
    assert target.read_bytes() == b"keep"
    assert target.stat().st_mode & 0o777 == 0o640
    assert out.stat().st_mode & 0o777 == 0o700


def test_private_outputs_and_forced_rotation(tmp_path: Path) -> None:
    out = tmp_path / "pki"
    secret = tmp_path / ".env"
    mask = os.umask(0o022)
    try:
        first = bootstrap(out, BootstrapOptions(enrollment_hosts=[], secrets_out=secret))
        second = bootstrap(out, BootstrapOptions(enrollment_hosts=[], secrets_out=secret, force=True))
    finally:
        os.umask(mask)
    assert first != second
    for target in [*out.glob("*.key"), out / "metrics.token", secret]:
        assert target.stat().st_mode & 0o777 == 0o600


def test_reject_aliased_secret(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        bootstrap(tmp_path, BootstrapOptions(enrollment_hosts=[], secrets_out=tmp_path / "backend.key", force=True))
    assert not list(tmp_path.iterdir())


def test_staging_failure_never_publishes_secrets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import tempfile
    from typing import Any

    create = tempfile.NamedTemporaryFile

    def interrupt(*args: Any, **kwargs: Any) -> Any:
        if list(tmp_path.iterdir()):
            raise OSError("interrupted")
        handle = create(*args, **kwargs)
        assert os.fstat(handle.fileno()).st_mode & 0o777 == 0o600
        return handle

    monkeypatch.setattr(tempfile, "NamedTemporaryFile", interrupt)
    with pytest.raises(OSError, match="interrupted"):
        bootstrap(tmp_path, BootstrapOptions(enrollment_hosts=[]))
    assert not list(tmp_path.iterdir())


def test_bootstrap_cli_supports_custom_sans_and_rejects_parent_secret(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "pki"
    secrets_file = tmp_path / "app.env"
    code = pki_bootstrap.main(
        [
            "--out",
            str(out),
            "--enrollment-host",
            "10.10.0.5",
            "--enrollment-host",
            "enroll.virtbyte.local",
            "--enrollment-host",
            "localhost",
            "--enrollment-host",
            " ",
            "--secrets-out",
            str(secrets_file),
        ]
    )
    assert code == 0
    printed = capsys.readouterr().out
    assert "Enrollment pin:" in printed
    cert = x509.load_pem_x509_certificate((out / "enrollment.crt").read_bytes())
    san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    san_values = {str(entry.value) for entry in san}
    assert {"127.0.0.1", "localhost", "10.10.0.5", "enroll.virtbyte.local"} <= san_values
    assert "VIRTBYTE_CSRF_SECRET=" in secrets_file.read_text(encoding="utf-8")

    with pytest.raises(ValueError, match="secrets path is a PKI directory"):
        bootstrap(out, BootstrapOptions(enrollment_hosts=[], secrets_out=tmp_path, force=True))
