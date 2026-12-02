"""Offline extended sysroot packaging tests."""

import json
import zipfile

import pytest

from tests.test_library_build_integration import (
    environment,
    package,
)


@pytest.mark.parametrize(
    "directory",
    [
        "lib",
        "usr/lib",
        "lib64",
        "usr/lib64",
        "lib32",
        "usr/lib32",
    ],
)
def test_library_search_directory(
    environment, directory
):
    original = (
        environment.root
        / "lib/libssl.so.3"
    )

    destination = (
        environment.root
        / directory
        / "libssl.so.3"
    )

    destination.parent.mkdir(
        parents=True, exist_ok=True
    )

    if original != destination:
        original.rename(destination)

    result = package(environment)

    assert result["status"] == "review_required"

    assert directory in (
        result["library_search_paths"]
    )

    assert environment.archive.exists()


@pytest.mark.parametrize(
    "directory",
    [
        "lib/pkgconfig",
        "usr/lib/pkgconfig",
        "lib64/pkgconfig",
        "usr/lib64/pkgconfig",
        "lib32/pkgconfig",
        "usr/lib32/pkgconfig",
        "usr/share/pkgconfig",
    ],
)
def test_pkgconfig_search_directory(
    environment, directory
):
    metadata = (
        environment.root
        / directory
        / "openssl.pc"
    )

    metadata.parent.mkdir(
        parents=True, exist_ok=True
    )

    metadata.write_text(
        "prefix=/usr\n"
        "Name: OpenSSL\n"
        "Description: Synthetic test metadata\n"
        "Version: 3.6.5\n"
        "Libs: -lssl -lcrypto\n",
        encoding="utf-8",
    )

    result = package(environment)

    assert result["status"] == "review_required"

    assert directory in (
        result["pkgconfig_search_paths"]
    )

    with zipfile.ZipFile(
        environment.archive
    ) as archive:
        manifest = json.loads(
            archive.read("manifest.json")
        )

    record = next(
        item
        for item in manifest["libraries"]
        if item["name"] == "libssl.so.3"
    )

    assert record["version_info"][
        "version"
    ] == "3.6.5"


@pytest.mark.parametrize(
    "directory",
    [
        "include",
        "usr/include",
    ],
)
def test_include_search_directory(
    environment, directory
):
    header = (
        environment.root
        / directory
        / "openssl/opensslv.h"
    )

    header.parent.mkdir(
        parents=True, exist_ok=True
    )

    header.write_text(
        "#define OPENSSL_VERSION_MAJOR 3\n"
        "#define OPENSSL_VERSION_MINOR 6\n"
        "#define OPENSSL_VERSION_PATCH 5\n"
        '#define OPENSSL_VERSION_STR "3.6.5"\n',
        encoding="utf-8",
    )

    result = package(environment)

    assert result["status"] == "review_required"

    assert directory in (
        result["include_search_paths"]
    )

    with zipfile.ZipFile(
        environment.archive
    ) as archive:
        manifest = json.loads(
            archive.read("manifest.json")
        )

    record = manifest["libraries"][0]

    assert record["version_info"][
        "version"
    ] == "3.6.5"


def test_search_order_preserved(environment):
    (environment.root / "usr/lib").mkdir(
        parents=True
    )

    (environment.root / "lib64").mkdir()

    result = package(environment)

    paths = result["library_search_paths"]

    assert paths[:2] == ["lib", "usr/lib"]
    assert len(paths) == len(set(paths))


def test_search_paths_persisted(environment):
    result = package(environment)

    saved = json.loads(
        environment.report.read_text()
    )

    for key in (
        "library_search_paths",
        "pkgconfig_search_paths",
        "include_search_paths",
    ):
        assert saved[key] == result[key]


def test_no_host_search_paths(environment):
    result = package(environment)

    for key in (
        "library_search_paths",
        "pkgconfig_search_paths",
        "include_search_paths",
    ):
        for directory in result[key]:
            assert not directory.startswith("/")
            assert ".." not in directory.split("/")
