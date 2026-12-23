"""
The agent's configuration.
"""

import pytest

from virtbyte_agent.settings import AgentSettings


def test_settings_read_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VIRTBYTE_AGENT_PORT", "9000")

    settings = AgentSettings()

    assert settings.port == 9000
    assert settings.libvirt_uri == "qemu:///system"
