"""
Timing reservations bound the browser ISO relay's configured bandwidth.
"""

from types import SimpleNamespace

import pytest

from virtbyte_backend.services import browser_media
from virtbyte_backend.services.browser_media import Pacer


def test_shared_pacer_reserves_future_transmission_time(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    Concurrent callers share the aggregate byte budget without allocating a queue.
    """
    clock = SimpleNamespace(now=100.0)
    monkeypatch.setattr(browser_media, "time", SimpleNamespace(monotonic=lambda: clock.now))
    rate = 4 * (1 << 20)
    pacer = Pacer(rate)

    assert pacer.reserve(1 << 20) == pytest.approx(0.25)
    assert pacer.reserve(1 << 20) == pytest.approx(0.50)
    clock.now += 0.25
    assert pacer.reserve(1 << 20) == pytest.approx(0.50)
    clock.now += 10.0
    assert pacer.reserve(1 << 20) == pytest.approx(0.25)
