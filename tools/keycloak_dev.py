#!/usr/bin/env python3
"""
Create a private, one-time local Keycloak realm under ``.local/docker/``; never replaces credentials.
"""

import json
import os
import secrets
from pathlib import Path
from typing import Final

__all__ = ["build_realm", "main"]

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_HTTP_PORT: Final[str] = "8080"


def build_realm(origin: str, passwords: dict[str, str]) -> dict[str, object]:
    """
    Return the Keycloak realm JSON document with PKCE S256 enabled for ``origin``.

    :param origin: browser origin where Virtbyte is served.
    :param passwords: generated development user passwords keyed by username.
    :return: The Keycloak realm JSON document with PKCE S256 enabled for ``origin``.
    """
    return {
        "realm": "virtbyte",
        "enabled": True,
        "sslRequired": "none",
        "registrationAllowed": False,
        "resetPasswordAllowed": False,
        "clients": [
            {
                "clientId": "virtbyte",
                "enabled": True,
                "protocol": "openid-connect",
                "publicClient": True,
                "standardFlowEnabled": True,
                "directAccessGrantsEnabled": False,
                "implicitFlowEnabled": False,
                "redirectUris": [f"{origin}/auth/callback"],
                "webOrigins": [origin],
                "attributes": {"pkce.code.challenge.method": "S256"},
            }
        ],
        "users": [
            {
                "username": name,
                "enabled": True,
                "firstName": name.title(),
                "lastName": "Development",
                "email": f"{name}@virtbyte.invalid",
                "emailVerified": True,
                "credentials": [{"type": "password", "value": password, "temporary": False}],
            }
            for name, password in passwords.items()
        ],
    }


def main() -> None:
    """
    Write ``virtbyte-realm.json`` and ``keycloak-credentials.json`` into ``.local/docker/``.
    """
    state = ROOT / ".local/docker"
    env_path = state / "compose.env"
    if not env_path.is_file():
        raise SystemExit("Run tools/docker.sh init first.")

    settings = dict(
        line.split("=", 1)
        for line in env_path.read_text(encoding="utf-8").splitlines()
        if "=" in line and not line.startswith("#")
    )
    target = state / "keycloak"
    if target.exists():
        raise SystemExit("Keycloak import already exists; manage existing users through Keycloak.")

    os.umask(0o077)
    target.mkdir(mode=0o700)
    origin = f"http://localhost:{int(settings.get('HTTP_PORT', DEFAULT_HTTP_PORT))}"

    passwords = {name: secrets.token_urlsafe(24) for name in ("operator", "viewer")}
    realm = build_realm(origin, passwords)
    (target / "virtbyte-realm.json").write_text(json.dumps(realm, indent=2) + "\n", encoding="utf-8")
    (state / "keycloak-credentials.json").write_text(json.dumps(passwords, indent=2) + "\n", encoding="utf-8")

    print("Created private development realm and credentials under .local/docker/.")
    print("Users have no Virtbyte authority until granted explicitly through the backend CLI.")


if __name__ == "__main__":
    main()
