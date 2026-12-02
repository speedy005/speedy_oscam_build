import pytest

from app.services.toolchain_manager.versions import (
    VersionRelation,
    compare_versions,
    parse_version,
)


@pytest.mark.parametrize(
    "installed,available,expected",
    [
        ("1.0", "2.0", VersionRelation.OLDER),
        ("13.2.0", "14.2.0", VersionRelation.OLDER),
        ("1.9", "1.10", VersionRelation.OLDER),
        ("2.0", "1.9", VersionRelation.NEWER),
        ("14.2", "13.2", VersionRelation.NEWER),
        ("1", "1.0.0", VersionRelation.EQUAL),
        ("1.0", "1.0", VersionRelation.EQUAL),
        ("v1.2", "1.2.0", VersionRelation.EQUAL),
        ("V2.0", "2", VersionRelation.EQUAL),
        ("2026.9", "2026.11", VersionRelation.OLDER),
        ("1.0.1", "1.0.0", VersionRelation.NEWER),
        ("1.0.0", "1.0.1", VersionRelation.OLDER),
        ("01.02", "1.2", VersionRelation.EQUAL),
        ("0", "0.0", VersionRelation.EQUAL),
        (None, "1.0", VersionRelation.UNKNOWN),
        ("1.0", None, VersionRelation.UNKNOWN),
        ("unknown", "1.0", VersionRelation.UNKNOWN),
        ("1.0-rc1", "1.0", VersionRelation.UNKNOWN),
        ("1.0-beta", "1.0", VersionRelation.UNKNOWN),
        ("1.0+custom", "1.0", VersionRelation.UNKNOWN),
    ],
)
def test_compare_versions(installed, available, expected):
    assert compare_versions(installed, available) == expected


@pytest.mark.parametrize(
    "value",
    [
        None,
        True,
        False,
        1,
        1.5,
        [],
        {},
        "",
        " ",
        " 1.0",
        "1.0 ",
        "1..0",
        ".1",
        "1.",
        "-1",
        "+1",
        "v",
        "1/2",
        "../1",
        "1;echo",
        "1\n2",
        "1\x002",
        "1.0-rc1",
        "1.0+build",
        "1234567890",
        "1.2.3.4.5.6.7.8.9",
        "9" * 129,
    ],
)
def test_invalid_version(value):
    assert parse_version(value) is None


@pytest.mark.parametrize(
    "value,expected",
    [
        ("1", (1,)),
        ("1.2", (1, 2)),
        ("1.2.0", (1, 2)),
        ("0.0.0", (0,)),
        ("v13.2.0", (13, 2)),
        ("2026.11.24", (2026, 11, 24)),
        ("1.2.3.4", (1, 2, 3, 4)),
    ],
)
def test_parse_version(value, expected):
    assert parse_version(value) == expected
