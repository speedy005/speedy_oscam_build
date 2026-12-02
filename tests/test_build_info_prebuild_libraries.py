"""Offline prebuild library metadata tests."""

import pytest

from app.services.build_info.prebuild_libraries import (
    collect_prebuild_libraries,
)

from app.services.build_info.automatic import (
    collect_build_metadata,
)


@pytest.fixture
def sysroot(tmp_path):
    root = tmp_path / "sysroot"

    (root / "usr/lib/pkgconfig").mkdir(
        parents=True
    )

    return root


def write_pc(root, name, version):
    path = (
        root / "usr/lib/pkgconfig" / name
    )

    path.write_text(
        "Name: Synthetic library\n"
        "Description: Offline test\n"
        f"Version: {version}\n"
        "Libs: -ltest\n",
        encoding="utf-8",
    )


def record(result, family):
    return next(
        item
        for item in result["records"]
        if item["family"] == family
    )


@pytest.mark.parametrize(
    "family,filename,version",
    [
        ("openssl", "openssl.pc", "3.6.5"),
        ("libusb", "libusb-1.0.pc", "1.0.29"),
        ("pcsc", "libpcsclite.pc", "2.3.3"),
        ("curl", "libcurl.pc", "8.17.0"),
        ("ccid", "libccid.pc", "1.6.2"),
        ("zlib", "zlib.pc", "1.3.1"),
        ("libdvbcsa", "libdvbcsa.pc", "1.1.0"),
        ("mbedtls", "mbedtls.pc", "3.6.5"),
    ],
)
def test_detected_version(
    sysroot, family, filename, version
):
    write_pc(sysroot, filename, version)

    result = collect_prebuild_libraries(sysroot)

    item = record(result, family)

    assert item["version"] == version
    assert item["status"] == "detected"
    assert item["linked"] is None


def test_unknown_versions(sysroot):
    result = collect_prebuild_libraries(sysroot)

    assert len(result["records"]) == 8

    assert all(
        item["status"] == "unknown"
        for item in result["records"]
    )


def test_conflicting_versions(sysroot):
    write_pc(sysroot, "openssl.pc", "3.6.5")
    write_pc(sysroot, "libssl.pc", "3.5.5")

    result = collect_prebuild_libraries(sysroot)

    item = record(result, "openssl")

    assert item["status"] == "conflict"
    assert item["version"] is None

    assert item["candidate_versions"] == [
        "3.5.5", "3.6.5"
    ]


def test_matching_versions(sysroot):
    write_pc(sysroot, "openssl.pc", "3.6.5")
    write_pc(sysroot, "libssl.pc", "3.6.5")

    result = collect_prebuild_libraries(sysroot)

    assert record(result, "openssl")[
        "version"
    ] == "3.6.5"


def test_header_version(sysroot):
    header = (
        sysroot
        / "usr/include/openssl/opensslv.h"
    )

    header.parent.mkdir(parents=True)

    header.write_text(
        "#define OPENSSL_VERSION_MAJOR 3\n"
        "#define OPENSSL_VERSION_MINOR 6\n"
        "#define OPENSSL_VERSION_PATCH 5\n"
        '#define OPENSSL_VERSION_STR "3.6.5"\n',
        encoding="utf-8",
    )

    result = collect_prebuild_libraries(sysroot)

    assert record(result, "openssl")[
        "version"
    ] == "3.6.5"


def test_incomplete_metadata(sysroot):
    write_pc(sysroot, "openssl.pc", "3.6.5")

    (
        sysroot / "usr/lib/pkgconfig/libssl.pc"
    ).write_bytes(b"\xff\xfe\xff")

    result = collect_prebuild_libraries(sysroot)

    item = record(result, "openssl")

    assert item["status"] == "incomplete"
    assert item["version"] is None


def test_no_linkage_claims(sysroot):
    write_pc(sysroot, "openssl.pc", "3.6.5")

    result = collect_prebuild_libraries(sysroot)

    assert result["scope"] == (
        "prebuild_sysroot_metadata"
    )

    assert all(
        item["linked"] is None
        for item in result["records"]
    )

    assert all(
        "(Sysroot-Metadaten)" in row
        for row in result["libraries"]
    )


def test_explicit_multiarch_path(sysroot):
    directory = (
        sysroot
        / "usr/lib/arm-linux-gnueabihf/pkgconfig"
    )

    directory.mkdir(parents=True)

    (directory / "openssl.pc").write_text(
        "Name: OpenSSL\n"
        "Description: Offline test\n"
        "Version: 3.6.5\n",
        encoding="utf-8",
    )

    result = collect_prebuild_libraries(
        sysroot,
        pkgconfig_dirs=(
            "usr/lib/arm-linux-gnueabihf/pkgconfig",
        ),
    )

    assert record(result, "openssl")[
        "version"
    ] == "3.6.5"


def test_build_metadata_integration(sysroot):
    write_pc(sysroot, "openssl.pc", "3.6.5")

    result = collect_prebuild_libraries(sysroot)

    metadata = collect_build_metadata(
        toolchain_id="test-arm",
        command=[
            "make",
            "all",
            "EXTRA_CC_OPTS=-O2",
        ],
        config_text="",
        libraries=result["libraries"],
    )

    assert metadata.compiler_option == "-O2"

    assert (
        "OpenSSL: 3.6.5 (Sysroot-Metadaten)"
        in metadata.libraries
    )


def test_deterministic_results(sysroot):
    write_pc(sysroot, "openssl.pc", "3.6.5")

    assert (
        collect_prebuild_libraries(sysroot)
        == collect_prebuild_libraries(sysroot)
    )


def test_missing_sysroot(tmp_path):
    with pytest.raises((ValueError, OSError)):
        collect_prebuild_libraries(
            tmp_path / "missing"
        )
