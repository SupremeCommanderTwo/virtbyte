"""
Refusal rules: the first rule that applies gives the reason.
"""

from virtbyte_backend.domain.rules import Refusal, first_refusal

RULES = (
    Refusal[int](lambda n: n < 0, "negative"),
    Refusal[int](lambda n: n > 100, lambda n: f"{n} is too big"),
    Refusal[int](lambda n: n < 0 or n > 50, "outside the usual range"),
)


def test_a_subject_no_rule_refuses_is_accepted() -> None:
    assert first_refusal(RULES, 10) is None


def test_the_first_matching_rule_gives_the_reason() -> None:
    assert first_refusal(RULES, -1) == "negative"


def test_a_reason_can_describe_the_subject() -> None:
    assert first_refusal(RULES, 101) == "101 is too big"


def test_later_rules_apply_when_earlier_ones_do_not() -> None:
    assert first_refusal(RULES, 60) == "outside the usual range"


def test_no_rules_accept_everything() -> None:
    assert first_refusal((), 5) is None
