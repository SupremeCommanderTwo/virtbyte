"""
Ordered refusal rules: a list of conditions and the reason each one gives.

A judgement with many ways to say no reads best as data. Each rule is one line, the order
of the lines is the order of the checks, and the first rule that applies is the answer.
"""

from collections.abc import Callable, Iterable
from dataclasses import dataclass

__all__ = ["Refusal", "first_refusal"]


@dataclass(frozen=True, slots=True)
class Refusal[T]:
    """
    One way to say no: when the condition holds, ``why`` is the reason.
    """

    when: Callable[[T], object]
    why: str | Callable[[T], str]

    def reason(self, subject: T) -> str | None:
        """
        Return the reason if this rule refuses the subject.

        :param subject: what is being judged.
        :return: The reason if this rule refuses the subject.
        """
        if not self.when(subject):
            return None

        return self.why if isinstance(self.why, str) else self.why(subject)


def first_refusal[T](rules: Iterable[Refusal[T]], subject: T) -> str | None:
    """
    Return the reason of the first rule that refuses the subject, or ``None`` if none does.

    :param rules: the rules, in the order they are checked.
    :param subject: what is being judged.
    :return: The reason of the first rule that refuses the subject, or ``None`` if none does.
    """
    return next((reason for rule in rules if (reason := rule.reason(subject)) is not None), None)
