"""Strict validation of declared Python package extras."""

import re

from installer.python_dependencies import (
    normalize_package_name,
)


MAX_DECLARED_EXTRAS = 128
MAX_EXTRA_LENGTH = 128

EXTRA_PATTERN = re.compile(
    r"[A-Za-z0-9]+"
    r"(?:[-_.]+[A-Za-z0-9]+)*"
)


class PackageExtraError(ValueError):
    """Invalid or undeclared Python package extra."""


def normalize_extra(value):
    if (
        not isinstance(value, str)
        or not 0 < len(value) <= MAX_EXTRA_LENGTH
        or EXTRA_PATTERN.fullmatch(value) is None
    ):
        raise PackageExtraError(
            "Invalid package extra name."
        )

    return normalize_package_name(value)


def parse_declared_extras(values):
    if not isinstance(values, (tuple, list)):
        raise PackageExtraError(
            "Invalid package extra declarations."
        )

    if len(values) > MAX_DECLARED_EXTRAS:
        raise PackageExtraError(
            "Too many declared package extras."
        )

    declared = set()

    for value in values:
        name = normalize_extra(value)

        if name in declared:
            raise PackageExtraError(
                "Duplicate declared package extra."
            )

        declared.add(name)

    return tuple(sorted(declared))


def require_declared_extra(value, declared):
    name = normalize_extra(value)

    canonical = parse_declared_extras(declared)

    if tuple(declared) != canonical:
        raise PackageExtraError(
            "Noncanonical package extra declarations."
        )

    if name not in canonical:
        raise PackageExtraError(
            "Undeclared package extra: " + name
        )

    return name
