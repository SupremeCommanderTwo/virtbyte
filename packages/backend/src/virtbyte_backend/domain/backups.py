"""
Pure domain helpers for backup retention selection and 5-field cron schedule computation.
"""

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Final, Protocol

__all__ = ["InvalidCronError", "next_cron_run", "select_prunable_backups"]

MAX_SEARCH_MINUTES: Final[int] = 366 * 24 * 60


class InvalidCronError(ValueError):
    """
    The 5-field cron schedule expression is invalid or cannot match any calendar date.
    """


class _BackupItem(Protocol):
    """
    Minimal backup attributes inspected by retention pruning.
    """

    state: str
    created_at: datetime


def select_prunable_backups[T: _BackupItem](backups: Sequence[T], *, retention_count: int) -> list[T]:
    """
    Return the oldest ``READY`` backups exceeding ``retention_count``.

    :param backups: backups belonging to one VM or schedule.
    :param retention_count: minimum number of most-recent ready backups to keep.
    :return: The oldest ``READY`` backups exceeding ``retention_count``.
    """
    if retention_count < 1:
        return []

    ready = sorted((b for b in backups if b.state == "READY"), key=lambda b: b.created_at, reverse=True)
    return ready[retention_count:]


def next_cron_run(expr: str, after: datetime) -> datetime:
    """
    Compute the next UTC timestamp matching a 5-field cron expression strictly after ``after``.

    :param expr: ``minute hour day-of-month month day-of-week`` expression.
    :param after: exclusive lower bound UTC timestamp.
    :raises InvalidCronError: if the expression is malformed or unmatchable within one year.
    :return: The next UTC timestamp matching a 5-field cron expression strictly after ``after``.
    """
    fields = expr.split()
    if len(fields) != 5:
        raise InvalidCronError("cron expression must have exactly 5 whitespace-separated fields")

    minutes = _parse_field(fields[0], 0, 59)
    hours = _parse_field(fields[1], 0, 23)
    days = _parse_field(fields[2], 1, 31)
    months = _parse_field(fields[3], 1, 12)
    weekdays = _parse_field(fields[4], 0, 6, wrap_seven=True)

    candidate = after.astimezone(UTC).replace(second=0, microsecond=0) + timedelta(minutes=1)
    for _ in range(MAX_SEARCH_MINUTES):
        py_dow = (candidate.weekday() + 1) % 7
        matches_date = candidate.day in days and candidate.month in months and py_dow in weekdays
        matches_time = candidate.minute in minutes and candidate.hour in hours
        if matches_date and matches_time:
            return candidate

        candidate += timedelta(minutes=1)

    raise InvalidCronError("cron expression has no valid trigger within the next year")


def _parse_field(token: str, minimum: int, maximum: int, *, wrap_seven: bool = False) -> set[int]:
    """
    Parse a single cron field into allowed integer values.

    :param token: comma-separated cron segment string.
    :param minimum: minimum legal integer.
    :param maximum: maximum legal integer.
    :param wrap_seven: map weekday ``7`` to Sunday ``0``.
    :raises InvalidCronError: if syntax or range is invalid.
    """
    values: set[int] = set()
    for part in token.split(","):
        if "/" in part:
            base, step_raw = part.split("/", 1)
            step = _parse_int(step_raw)
            if step < 1:
                raise InvalidCronError("cron step must be >= 1")

            lo, hi = _parse_range(base, minimum, maximum, wrap_seven=wrap_seven)
            values.update(range(lo, hi + 1, step))
        else:
            lo, hi = _parse_range(part, minimum, maximum, wrap_seven=wrap_seven)
            values.update(range(lo, hi + 1))

    if not values:
        raise InvalidCronError("empty cron field")

    return values


def _parse_range(part: str, minimum: int, maximum: int, *, wrap_seven: bool) -> tuple[int, int]:
    """
    Parse ``*``, ``N`` or ``A-B`` within inclusive bounds.

    :param part: raw range token.
    :param minimum: lower bound.
    :param maximum: upper bound.
    :param wrap_seven: accept ``7`` as alias for ``0``.
    """
    if part == "*":
        return minimum, maximum

    if "-" in part:
        start_s, end_s = part.split("-", 1)
        start, end = _norm(_parse_int(start_s), wrap_seven), _norm(_parse_int(end_s), wrap_seven)
        if not minimum <= start <= end <= maximum:
            raise InvalidCronError(f"cron range {part} out of bounds [{minimum}, {maximum}]")

        return start, end

    value = _norm(_parse_int(part), wrap_seven)
    if not minimum <= value <= maximum:
        raise InvalidCronError(f"cron value {part} out of bounds [{minimum}, {maximum}]")

    return value, value


def _norm(value: int, wrap_seven: bool) -> int:
    """
    Normalize Sunday ``7`` -> ``0`` for day-of-week fields.

    :param value: parsed integer.
    :param wrap_seven: whether to wrap 7 to 0.
    """
    return 0 if wrap_seven and value == 7 else value


def _parse_int(raw: str) -> int:
    """
    Parse a strict base-10 integer or raise ``InvalidCronError``.

    :param raw: numeric token.
    """
    try:
        return int(raw)
    except ValueError as error:
        raise InvalidCronError(f"invalid integer {raw!r} in cron expression") from error
