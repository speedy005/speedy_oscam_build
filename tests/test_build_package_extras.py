import pytest

from installer import package_extras as module

from installer.package_extras import (
    PackageExtraError,
    normalize_extra,
    parse_declared_extras,
    require_declared_extra,
)


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("feature", "feature"),
        ("Feature", "feature"),
        ("my_feature", "my-feature"),
        ("my.feature", "my-feature"),
        ("my--feature", "my-feature"),
        ("My_Feature", "my-feature"),
        ("feature2", "feature2"),
        ("2feature", "2feature"),
    ],
)
def test_normalization(raw, expected):
    assert normalize_extra(raw) == expected


@pytest.mark.parametrize(
    "value",
    [
        "",
        None,
        123,
        b"feature",
        " feature",
        "feature ",
        "-feature",
        "feature-",
        "_feature",
        "feature.",
        "two words",
        "feature/other",
        "feature[other]",
        "feature\n",
        "feature\t",
        "feature\x00",
        "ä",
        "a" * 129,
    ],
)
def test_invalid_extra(value):
    with pytest.raises(PackageExtraError):
        normalize_extra(value)


def test_empty_declarations():
    assert parse_declared_extras(()) == ()


def test_sorted_declarations():
    assert parse_declared_extras(
        ["second", "first"]
    ) == ("first", "second")


@pytest.mark.parametrize(
    "values",
    [
        ("feature", "feature"),
        ("Feature", "feature"),
        ("my_feature", "my-feature"),
        ("my.feature", "my_feature"),
    ],
)
def test_duplicate_declarations(values):
    with pytest.raises(
        PackageExtraError,
        match="Duplicate",
    ):
        parse_declared_extras(values)


@pytest.mark.parametrize(
    "value",
    [None, "feature", {}, set(), 123],
)
def test_invalid_declaration_container(value):
    with pytest.raises(PackageExtraError):
        parse_declared_extras(value)


def test_declaration_limit(monkeypatch):
    monkeypatch.setattr(
        module,
        "MAX_DECLARED_EXTRAS",
        1,
    )

    with pytest.raises(PackageExtraError):
        parse_declared_extras(
            ("first", "second")
        )


def test_declared_extra():
    assert require_declared_extra(
        "Feature",
        ("feature",),
    ) == "feature"


def test_undeclared_extra():
    with pytest.raises(
        PackageExtraError,
        match="Undeclared",
    ):
        require_declared_extra(
            "missing",
            ("feature",),
        )


def test_noncanonical_declarations():
    with pytest.raises(
        PackageExtraError,
        match="Noncanonical",
    ):
        require_declared_extra(
            "feature",
            ("Feature",),
        )


def test_no_execution_or_network(monkeypatch):
    import subprocess
    import socket

    def forbidden(*args, **kwargs):
        pytest.fail("Execution or network prohibited.")

    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)

    require_declared_extra(
        "feature",
        ("feature",),
    )
