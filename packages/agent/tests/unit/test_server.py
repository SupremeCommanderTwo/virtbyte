"""
The served application: which routes the settings turn on, and what they refuse.
"""

from pathlib import Path
from uuid import uuid4

import pytest

from virtbyte_agent.server import build_app
from virtbyte_agent.settings import AgentSettings


def test_build_app_exposes_the_observation_route() -> None:
    app = build_app(AgentSettings())

    paths = set(app.openapi()["paths"])

    assert "/v1/observation" in paths


def test_guest_actions_are_off_by_default() -> None:
    app = build_app(AgentSettings())

    paths = set(app.openapi()["paths"])

    assert "/v1/commands" not in paths


def test_guest_actions_serve_commands_once_identity_and_journal_are_set(tmp_path: Path) -> None:
    journal_directory = tmp_path / "operations"
    settings = AgentSettings(allow_vm_actions=True, operation_state_dir=journal_directory, node_id=uuid4())

    app = build_app(settings)

    paths = set(app.openapi()["paths"])
    assert "/v1/commands" in paths


def test_guest_actions_without_an_identity_or_a_journal_location_are_refused(tmp_path: Path) -> None:
    no_identity = AgentSettings(allow_vm_actions=True, operation_state_dir=tmp_path / "o")
    no_journal = AgentSettings(allow_vm_actions=True, node_id=uuid4())
    unsafe = tmp_path / "unsafe"
    unsafe.mkdir()
    unsafe.chmod(0o755)
    unsafe_settings = AgentSettings(allow_vm_actions=True, operation_state_dir=unsafe, node_id=uuid4())

    for settings in (no_identity, no_journal, unsafe_settings):
        with pytest.raises(SystemExit):
            build_app(settings)


def test_the_journal_lives_beside_an_enrolled_identity(tmp_path: Path) -> None:
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    (state / "enrollment.json").write_text(f'{{"node_id": "{uuid4()}"}}', encoding="utf-8")

    app = build_app(AgentSettings(allow_vm_actions=True, state_dir=state))

    paths = set(app.openapi()["paths"])
    assert "/v1/commands" in paths
    assert (state / "operations").is_dir()
