"""
CSRF proofs.
"""

import pytest

from virtbyte_backend.security.csrf import CsrfError, CsrfGuard

ORIGIN = "http://localhost:8000"


class Clock:
    def __init__(self) -> None:
        self.seconds = 1_000_000.0

    def __call__(self) -> float:
        return self.seconds


def test_a_fresh_proof_for_the_same_browser_and_origin_is_accepted() -> None:
    guard = CsrfGuard(public_origin=ORIGIN, secret="k")

    token = guard.issue("browser-a")

    guard.verify(binding="browser-a", token=token, origin=ORIGIN)


@pytest.mark.parametrize(
    ("binding", "origin"), [("browser-b", ORIGIN), ("browser-a", "http://evil.example"), ("browser-a", None)]
)
def test_a_proof_is_refused_for_the_wrong_browser_or_origin(binding: str, origin: str | None) -> None:
    guard = CsrfGuard(public_origin=ORIGIN, secret="k")
    token = guard.issue("browser-a")

    with pytest.raises(CsrfError):
        guard.verify(binding=binding, token=token, origin=origin)


@pytest.mark.parametrize("token", [None, "", "garbage", "9999999999.deadbeef", "x.y"])
def test_missing_or_forged_tokens_are_refused(token: str | None) -> None:
    guard = CsrfGuard(public_origin=ORIGIN, secret="k")

    with pytest.raises(CsrfError):
        guard.verify(binding="browser-a", token=token, origin=ORIGIN)


def test_a_proof_expires() -> None:
    clock = Clock()
    guard = CsrfGuard(public_origin=ORIGIN, secret="k", clock=clock)
    token = guard.issue("browser-a")

    clock.seconds += 1801

    with pytest.raises(CsrfError, match="expired"):
        guard.verify(binding="browser-a", token=token, origin=ORIGIN)


def test_a_proof_from_another_secret_is_refused() -> None:
    token = CsrfGuard(public_origin=ORIGIN, secret="one").issue("browser-a")

    with pytest.raises(CsrfError):
        CsrfGuard(public_origin=ORIGIN, secret="two").verify(binding="browser-a", token=token, origin=ORIGIN)


def test_loopback_origin_aliases_are_accepted_only_for_loopback_public_origin() -> None:
    loopback_guard = CsrfGuard(public_origin="http://localhost:3000", secret="k")
    token = loopback_guard.issue("browser-a")

    loopback_guard.verify(binding="browser-a", token=token, origin="http://127.0.0.1:3000")
    loopback_guard.verify(binding="browser-a", token=token, origin="http://[::1]:3000")

    with pytest.raises(CsrfError):
        loopback_guard.verify(binding="browser-a", token=token, origin="http://127.0.0.1:8000")

    with pytest.raises(CsrfError):
        loopback_guard.verify(binding="browser-a", token=token, origin="https://localhost:3000")

    remote_guard = CsrfGuard(public_origin="https://virtbyte.example.com", secret="k")
    remote_token = remote_guard.issue("browser-a")
    remote_guard.verify(binding="browser-a", token=remote_token, origin="https://virtbyte.example.com")

    with pytest.raises(CsrfError):
        remote_guard.verify(binding="browser-a", token=remote_token, origin="http://127.0.0.1")
