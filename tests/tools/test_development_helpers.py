"""
Development tooling produces private local fixtures and preserves existing credentials.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import db_check
import keycloak_dev
import pytest
from db_check import database_url_from_env
from dev_fixtures import ensure_local_runtime_dirs
from export_openapi import export
from keycloak_dev import build_realm
from pydantic import TypeAdapter


def test_database_url_escapes_password_and_uses_configured_port(tmp_path: Path) -> None:
    settings = tmp_path / "compose.env"
    settings.write_text("# local settings\nPOSTGRES_PORT=5544\nPOSTGRES_PASSWORD=a:b@c\n")
    assert database_url_from_env(settings) == "postgresql+asyncpg://virtbyte:a%3Ab%40c@127.0.0.1:5544/virtbyte"


@pytest.mark.parametrize("port", [0, 65536])
def test_database_url_rejects_out_of_range_port(tmp_path: Path, port: int) -> None:
    settings = tmp_path / "compose.env"
    settings.write_text(f"POSTGRES_PORT={port}\nPOSTGRES_PASSWORD=fixture\n")
    with pytest.raises(RuntimeError, match="invalid POSTGRES_PORT"):
        database_url_from_env(settings)


def test_keycloak_realm_requires_pkce_and_does_not_grant_password_flow() -> None:
    realm = build_realm("http://localhost:3000", {"viewer": "fixture"})
    clients = TypeAdapter(list[dict[str, object]]).validate_python(realm["clients"])
    users = TypeAdapter(list[dict[str, object]]).validate_python(realm["users"])
    assert clients[0]["redirectUris"] == ["http://localhost:3000/auth/callback"]
    assert clients[0]["attributes"] == {"pkce.code.challenge.method": "S256"}
    assert clients[0]["directAccessGrantsEnabled"] is False
    assert users[0]["username"] == "viewer"
    assert users[0]["credentials"] == [{"type": "password", "value": "fixture", "temporary": False}]


def test_local_runtime_dirs_reuse_the_existing_certificate(tmp_path: Path) -> None:
    pki = tmp_path / "pki"
    state = tmp_path / "state"
    pin = ensure_local_runtime_dirs(pki_dir=pki, agent_state_dir=state, refresh_pki=False)
    assert len(pin) == 32
    assert ensure_local_runtime_dirs(pki_dir=pki, agent_state_dir=state, refresh_pki=False) == pin
    for directory in (state, state / "operations", state / "backups", state / "ova"):
        assert directory.is_dir()
        assert directory.stat().st_mode & 0o777 == 0o700


def test_openapi_export_contains_public_cursor_parameters(tmp_path: Path) -> None:
    output = tmp_path / "openapi.json"
    export(output)
    document = json.loads(output.read_text())
    params = document["paths"]["/api/v1/nodes"]["get"]["parameters"]
    assert {param["name"] for param in params} == {"cluster_id", "limit", "after"}
    assert "NodePage" in document["components"]["schemas"]


def test_db_check_main_uses_compose_env_when_database_url_unset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    compose_dir = tmp_path / ".local" / "docker"
    compose_dir.mkdir(parents=True)
    (compose_dir / "compose.env").write_text("POSTGRES_PORT=5544\nPOSTGRES_PASSWORD=secret\n", encoding="utf-8")

    monkeypatch.setattr(db_check, "ROOT", tmp_path)
    monkeypatch.delenv("VIRTBYTE_TEST_DATABASE_URL", raising=False)
    recorded: dict[str, object] = {}

    def fake_run(cmd: list[str], *, cwd: Path, env: dict[str, str], check: bool) -> None:
        recorded["cmd"] = cmd
        recorded["cwd"] = cwd
        recorded["db_url"] = env["VIRTBYTE_TEST_DATABASE_URL"]
        recorded["check"] = check

    monkeypatch.setattr(subprocess, "run", fake_run)
    db_check.main()

    assert recorded["cmd"] == [sys.executable, "-m", "pytest", *db_check.SUITES, "-v"]
    assert recorded["cwd"] == tmp_path
    assert recorded["db_url"] == "postgresql+asyncpg://virtbyte:secret@127.0.0.1:5544/virtbyte"
    assert recorded["check"] is True


def test_keycloak_dev_main_lifecycle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(keycloak_dev, "ROOT", tmp_path)
    with pytest.raises(SystemExit, match=r"Run tools/docker\.sh init first\."):
        keycloak_dev.main()

    docker_dir = tmp_path / ".local" / "docker"
    docker_dir.mkdir(parents=True)
    (docker_dir / "compose.env").write_text("HTTP_PORT=9090\n", encoding="utf-8")

    old_umask = os.umask(0o022)
    try:
        keycloak_dev.main()
    finally:
        os.umask(old_umask)

    realm = json.loads((docker_dir / "keycloak" / "virtbyte-realm.json").read_text(encoding="utf-8"))
    creds = json.loads((docker_dir / "keycloak-credentials.json").read_text(encoding="utf-8"))
    assert realm["clients"][0]["webOrigins"] == ["http://localhost:9090"]
    assert set(creds) == {"operator", "viewer"}

    with pytest.raises(SystemExit, match="Keycloak import already exists"):
        keycloak_dev.main()
