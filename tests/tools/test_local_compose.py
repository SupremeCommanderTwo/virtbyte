"""
The local Docker stack only sets settings that exist, so a renamed setting cannot be silently ignored.
"""

import re
from pathlib import Path

from virtbyte_agent.settings import AgentSettings
from virtbyte_backend.settings import BackendSettings

COMPOSE = Path(__file__).resolve().parents[2] / "deploy" / "compose.local.yaml"
SETTING = re.compile(r"^\s+(VIRTBYTE_[A-Z_]+):", re.MULTILINE)
AGENT_SERVICE = "\n  agent:\n"


def settings_set(text: str, prefix: str) -> set[str]:
    """
    Return the field names a block of the compose file sets, without the environment prefix.

    :param text: part of the compose file.
    :param prefix: the settings class's environment prefix.
    """
    return {name.removeprefix(prefix).lower() for name in SETTING.findall(text)}


def test_the_backend_services_set_only_backend_settings() -> None:
    backend_part = COMPOSE.read_text(encoding="utf-8").split(AGENT_SERVICE)[0]

    unknown = settings_set(backend_part, "VIRTBYTE_") - set(BackendSettings.model_fields)

    assert unknown == set()


def test_the_agent_service_sets_only_agent_settings() -> None:
    agent_part = COMPOSE.read_text(encoding="utf-8").split(AGENT_SERVICE)[1]

    unknown = settings_set(agent_part, "VIRTBYTE_AGENT_") - set(AgentSettings.model_fields)

    assert unknown == set()


def test_the_check_sees_a_misspelled_setting() -> None:
    text = "    environment:\n      VIRTBYTE_HTTP_HOSTT: 127.0.0.1\n"

    unknown = settings_set(text, "VIRTBYTE_") - set(BackendSettings.model_fields)

    assert unknown == {"http_hostt"}
