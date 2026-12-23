"""
Fixtures shared by the agent tests.
"""

import pytest


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    Keep the developer's agent identity variables out of every test.
    """
    for name in ("STATE_DIR", "TLS_CERT", "TLS_KEY", "TLS_CLIENT_CA"):
        monkeypatch.delenv(f"VIRTBYTE_AGENT_{name}", raising=False)
