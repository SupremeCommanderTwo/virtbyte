"""
Configuration fails closed.
"""

import pytest
from pydantic import ValidationError

from virtbyte_backend.settings import BackendSettings, is_loopback_host

OIDC = {"auth_mode": "oidc", "oidc_client_id": "virtbyte"}


@pytest.mark.parametrize(
    "settings",
    [
        pytest.param({"auth_mode": "oidc"}, id="no-issuer-or-client"),
        pytest.param({**OIDC}, id="no-issuer"),
        pytest.param({**OIDC, "oidc_issuer": "http://idp.example.com/realm"}, id="http-remote"),
        pytest.param({"public_origin": "https://virtbyte.example.com"}, id="reachable-origin-without-oidc"),
        pytest.param(
            {**OIDC, "oidc_issuer": "https://idp.example.com", "public_origin": "http://virtbyte.example.com"},
            id="reachable-origin-without-tls",
        ),
        pytest.param({"http_host": "0.0.0.0"}, id="bind-everywhere-without-oidc"),
        pytest.param({"public_origin": "http://localhost:8000/path"}, id="origin-path"),
        pytest.param({"public_origin": "ftp://localhost"}, id="origin-scheme"),
        pytest.param({"backup_encryption_key": "   "}, id="blank-backup-encryption-key"),
    ],
)
def test_unsafe_or_partial_settings_are_refused(settings: dict[str, str]) -> None:
    with pytest.raises(ValidationError):
        BackendSettings.model_validate(settings)


@pytest.mark.parametrize("issuer", ["https://idp.example.com/realm", "http://localhost:18080/realm"])
def test_https_or_loopback_issuers_are_accepted(issuer: str) -> None:
    settings = BackendSettings.model_validate({**OIDC, "oidc_issuer": issuer})

    assert settings.oidc_issuer == issuer


def test_cookies_are_secure_only_on_https_origins() -> None:
    assert BackendSettings(public_origin="https://localhost:3443").cookie_secure
    assert not BackendSettings(public_origin="http://localhost:8000").cookie_secure


def test_loopback_detection() -> None:
    assert is_loopback_host("localhost")
    assert not is_loopback_host("example.com")
    assert not is_loopback_host(None)


def test_a_reachable_deployment_needs_oidc_and_an_https_origin() -> None:
    settings = BackendSettings.model_validate(
        {
            **OIDC,
            "oidc_issuer": "https://idp.example.com",
            "public_origin": "https://virtbyte.example.com",
            "http_host": "0.0.0.0",
        }
    )

    assert settings.cookie_secure and settings.http_host == "0.0.0.0"


def test_backup_encryption_key_is_accepted() -> None:
    settings = BackendSettings(backup_encryption_key="custom-s3-envelope-key")

    assert settings.backup_encryption_key == "custom-s3-envelope-key"
