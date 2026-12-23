"""
The shipped example environment files only use settings that exist.
"""

import re
from pathlib import Path

import pytest

from virtbyte_backend.settings import BackendSettings

EXAMPLES = Path(__file__).parents[4] / "deploy" / "examples"
OPTIONAL = re.compile(r"^# (VIRTBYTE_[A-Z_]+=.*)$", re.MULTILINE)


def settings_from(text: str, tmp_path: Path) -> BackendSettings:
    path = tmp_path / "backend.env"
    path.write_text(text)
    return BackendSettings(_env_file=path)


def test_the_backend_example_loads_as_shipped(tmp_path: Path) -> None:
    settings = settings_from((EXAMPLES / "backend.env").read_text(), tmp_path)

    assert settings.auth_mode == "oidc" and settings.cookie_secure
    assert settings.collector_configured and not settings.enrollment_configured


def test_the_backend_example_loads_with_every_optional_line_enabled(tmp_path: Path) -> None:
    text = OPTIONAL.sub(r"\1", (EXAMPLES / "backend.env").read_text())

    settings = settings_from(text, tmp_path)

    assert settings.enrollment_configured and settings.image_dir is not None
    assert settings.metrics_token_file is not None


def test_a_misspelled_setting_in_the_example_would_be_refused(tmp_path: Path) -> None:
    text = (EXAMPLES / "backend.env").read_text() + "VIRTBYTE_HTTP_HOSTT=0.0.0.0\n"

    with pytest.raises(ValueError, match="Extra inputs"):
        settings_from(text, tmp_path)
