"""
The shipped agent environment file only uses settings that exist.
"""

import re
from pathlib import Path

from virtbyte_agent.settings import AgentSettings

EXAMPLE = Path(__file__).parents[4] / "deploy" / "examples" / "agent.env"
OPTIONAL = re.compile(r"^# (VIRTBYTE_AGENT_[A-Z_]+=[^\s<#]+)[^\n]*$", re.MULTILINE)


def test_the_agent_example_loads_as_shipped() -> None:
    settings = AgentSettings(_env_file=EXAMPLE)

    assert settings.libvirt_uri == "qemu:///system"
    assert not settings.allow_vm_actions and not settings.allow_console


def test_every_opt_in_in_the_example_is_a_real_setting(tmp_path: Path) -> None:
    text = OPTIONAL.sub(r"\1", EXAMPLE.read_text())
    path = tmp_path / "agent.env"
    path.write_text(text)

    settings = AgentSettings(_env_file=path)

    assert settings.allow_vm_actions and settings.allow_provisioning
    assert settings.allow_force_stop and settings.allow_vm_deletion
    assert settings.allow_retained_cleanup and settings.allow_console
    assert settings.allow_snapshots
    assert not settings.require_kvm
