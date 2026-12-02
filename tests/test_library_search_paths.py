"""Offline tests for target library search paths."""

from types import SimpleNamespace

import pytest

from app.services.library_manager.search_paths import (
    LibrarySearchPathError,
    normalize_target_path,
    expand_search_path,
    parse_search_paths,
    effective_search_paths,
    interpreter_relative_path,
)


@pytest.mark.parametrize(
    "value,expected",
    [
        ("/lib", "lib"),
        ("/usr/lib", "usr/lib"),
        ("/usr//lib", "usr/lib"),
        ("/usr/./lib", "usr/lib"),
        ("/usr/bin/../lib", "usr/lib"),
        ("/", "."),
    ],
)
def test_normalize(value, expected):
    assert normalize_target_path(value) == expected


@pytest.mark.parametrize(
    "value",
    [
        "/../../etc",
        "../lib",
        "/lib/../../etc",
        "",
        None,
        "$LIB",
        "lib" + chr(92) + "test",
        "lib" + chr(0),
    ],
)
def test_unsafe_path(value):
    with pytest.raises(LibrarySearchPathError):
        normalize_target_path(value)


@pytest.mark.parametrize(
    "value,expected",
    [
        ("$ORIGIN", "usr/bin"),
        ("$ORIGIN/../lib", "usr/lib"),
        ("${ORIGIN}/../lib", "usr/lib"),
        ("/opt/lib", "opt/lib"),
        ("$ORIGIN/plugins", "usr/bin/plugins"),
    ],
)
def test_origin(value, expected):
    assert expand_search_path(
        value, "/usr/bin/oscam"
    ) == expected


@pytest.mark.parametrize(
    "value",
    [
        "",
        "lib",
        "./lib",
        "$LIB",
        "$PLATFORM",
        "$ORIGIN_EXTRA",
        "$ORIGIN/../../../etc",
    ],
)
def test_unsafe_search_path(value):
    with pytest.raises(LibrarySearchPathError):
        expand_search_path(
            value, "/usr/bin/oscam"
        )


def test_origin_at_target_root():
    assert expand_search_path(
        "$ORIGIN/lib", "/oscam"
    ) == "lib"


def test_relative_object_rejected():
    with pytest.raises(LibrarySearchPathError):
        expand_search_path(
            "$ORIGIN", "usr/bin/oscam"
        )


def test_multiple_paths():
    assert parse_search_paths(
        "/lib:/usr/lib:$ORIGIN/../lib",
        "/opt/bin/oscam",
    ) == (
        "lib", "usr/lib", "opt/lib"
    )


def test_duplicate_paths():
    assert parse_search_paths(
        "/lib:/lib:/usr/lib",
        "/usr/bin/oscam",
    ) == ("lib", "usr/lib")


def test_missing_search_path():
    assert parse_search_paths(
        None, "/usr/bin/oscam"
    ) == ()


@pytest.mark.parametrize(
    "value",
    [":/lib", "/lib:", "/lib::/usr/lib"],
)
def test_empty_path_component(value):
    with pytest.raises(LibrarySearchPathError):
        parse_search_paths(
            value, "/usr/bin/oscam"
        )


def test_path_limit():
    with pytest.raises(LibrarySearchPathError):
        parse_search_paths(
            "/lib:/usr/lib",
            "/usr/bin/oscam",
            max_paths=1,
        )


def test_runpath_overrides_rpath():
    metadata = SimpleNamespace(
        rpath="/old/lib",
        runpath="/new/lib",
    )

    assert effective_search_paths(
        metadata, "/usr/bin/oscam"
    ) == (
        "new/lib", "lib", "usr/lib"
    )


def test_rpath_used_without_runpath():
    metadata = SimpleNamespace(
        rpath="/opt/lib",
        runpath=None,
    )

    assert effective_search_paths(
        metadata, "/usr/bin/oscam"
    ) == (
        "opt/lib", "lib", "usr/lib"
    )


def test_default_paths():
    metadata = SimpleNamespace(
        rpath=None,
        runpath=None,
    )

    assert effective_search_paths(
        metadata, "/usr/bin/oscam"
    ) == ("lib", "usr/lib")


def test_custom_default_paths():
    metadata = SimpleNamespace(
        rpath=None,
        runpath=None,
    )

    assert effective_search_paths(
        metadata,
        "/usr/bin/oscam",
        default_paths=("lib64", "usr/lib64"),
    ) == ("lib64", "usr/lib64")


def test_interpreter():
    assert interpreter_relative_path(
        "/lib/ld-linux-armhf.so.3"
    ) == "lib/ld-linux-armhf.so.3"


def test_missing_interpreter():
    assert interpreter_relative_path(None) is None


@pytest.mark.parametrize(
    "value",
    [
        "lib/ld.so",
        "/../../ld.so",
        "/",
        "/lib/",
        "",
        "$ORIGIN/ld.so",
    ],
)
def test_unsafe_interpreter(value):
    with pytest.raises(LibrarySearchPathError):
        interpreter_relative_path(value)
