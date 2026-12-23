"""
Every domain error has exactly one HTTP answer, or is handled before it reaches HTTP.
"""

import inspect
from types import ModuleType

import pytest

from virtbyte_backend import errors
from virtbyte_backend.errors import (
    backups,
    clusters,
    common,
    compute,
    enrollment,
    extensions,
    handlers,
    identity,
    images,
    libraries,
    management,
    networking,
    nodes,
    projects,
    snapshots,
    storage,
    templates,
)

AREAS = [
    backups,
    clusters,
    common,
    compute,
    enrollment,
    extensions,
    identity,
    images,
    libraries,
    management,
    networking,
    nodes,
    projects,
    snapshots,
    storage,
    templates,
]

# Raised and caught inside services or workers, or turned into another error, so they never become an answer.
HANDLED_BEFORE_HTTP = {
    "DuplicateError",
    "IdentityError",
    "ImageRejectedError",
    "LoginCapacityError",
    "UploadInterruptedError",
}


def test_no_error_is_answered_by_two_areas() -> None:
    keys = [error for area in AREAS for error in area.ERRORS]

    assert len(keys) == len(set(keys)) == len(handlers.ERRORS)


def test_every_error_is_answered_or_handled_before_http() -> None:
    defined = [
        member
        for name in errors.__all__
        if inspect.isclass(member := getattr(errors, name)) and issubclass(member, Exception)
    ]

    unanswered = {error.__name__ for error in defined if not any(issubclass(error, key) for key in handlers.ERRORS)}

    assert unanswered == HANDLED_BEFORE_HTTP


@pytest.mark.parametrize("area", AREAS, ids=lambda area: area.__name__.rsplit(".", 1)[-1])
def test_an_area_answers_only_the_errors_it_defines_or_imports(area: ModuleType) -> None:
    for error in area.ERRORS:
        assert getattr(area, error.__name__) is error
