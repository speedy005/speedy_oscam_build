"""Offline target library version discovery tests."""

import pytest

from tests.test_library_policy import resolution

from app.services.library_manager.version_discovery import (
    VersionDiscoveryError,
    discover_version_evidence,
    discover_dependency_versions,
)

from app.services.library_manager.version_resolution import (
    VersionSource,
    VersionStatus,
    resolve_library_version,
)


@pytest.fixture
def root(tmp_path):
    path = tmp_path / "sysroot"
    path.mkdir()
    return path


def write(root, relative, text):
    path = root / relative
    path.parent.mkdir(
        parents=True, exist_ok=True
    )
    path.write_text(text, encoding="utf-8")
    return path


def pc(version="3.6.5"):
    return chr(10).join((
        "prefix=/usr",
        "libdir=${prefix}/lib",
        "includedir=${prefix}/include",
        "Name: Test Library",
        "Description: Synthetic test metadata",
        "Version: " + version,
        "Libs: -L${libdir} -lssl",
        "Cflags: -I${includedir}",
        "",
    ))


def openssl_header():
    return chr(10).join((
        "#define OPENSSL_VERSION_MAJOR 3",
        "#define OPENSSL_VERSION_MINOR 6",
        "#define OPENSSL_VERSION_PATCH 5",
        '#define OPENSSL_VERSION_STR "3.6.5"',
        '#define OPENSSL_FULL_VERSION_STR "3.6.5"',
        '#define OPENSSL_VERSION_TEXT "OpenSSL 3.6.5"',
        "",
    ))


def test_empty_sysroot(root):
    report = discover_version_evidence(root)

    assert report.evidence == ()
    assert report.issues == ()
    assert report.inspected_files == 0


def test_pkgconfig_version(root):
    write(
        root,
        "usr/lib/pkgconfig/openssl.pc",
        pc(),
    )

    report = discover_version_evidence(root)

    assert len(report.evidence) == 1

    item = report.evidence[0]

    assert item.family == "openssl"
    assert item.version == "3.6.5"
    assert item.source == VersionSource.PKGCONFIG


def test_header_version(root):
    write(
        root,
        "usr/include/openssl/opensslv.h",
        openssl_header(),
    )

    report = discover_version_evidence(root)

    assert len(report.evidence) == 1
    assert report.evidence[0].version == "3.6.5"

    assert (
        report.evidence[0].source
        == VersionSource.HEADER
    )


def test_corroborated_version(root):
    write(
        root,
        "usr/lib/pkgconfig/openssl.pc",
        pc(),
    )

    write(
        root,
        "usr/include/openssl/opensslv.h",
        openssl_header(),
    )

    report = discover_version_evidence(root)

    result = resolve_library_version(
        "libssl.so.3",
        report.evidence,
    )

    assert result.version == "3.6.5"
    assert result.status == VersionStatus.CORROBORATED


def test_conflicting_versions(root):
    write(
        root,
        "usr/lib/pkgconfig/openssl.pc",
        pc("3.5.5"),
    )

    write(
        root,
        "usr/include/openssl/opensslv.h",
        openssl_header(),
    )

    report = discover_version_evidence(root)

    result = resolve_library_version(
        "libssl.so.3",
        report.evidence,
    )

    assert result.version is None
    assert result.status == VersionStatus.CONFLICT


@pytest.mark.parametrize(
    "filename,family",
    [
        ("libssl.pc", "openssl"),
        ("libcrypto.pc", "openssl"),
        ("libusb-1.0.pc", "libusb"),
        ("libpcsclite.pc", "pcsc"),
        ("libcurl.pc", "curl"),
        ("libccid.pc", "ccid"),
        ("zlib.pc", "zlib"),
        ("libdvbcsa.pc", "libdvbcsa"),
        ("mbedtls.pc", "mbedtls"),
        ("mbedcrypto.pc", "mbedtls"),
        ("mbedx509.pc", "mbedtls"),
    ],
)
def test_library_families(
    root, filename, family
):
    write(
        root,
        "usr/lib/pkgconfig/" + filename,
        pc("1.2.3"),
    )

    report = discover_version_evidence(root)

    assert len(report.evidence) == 1
    assert report.evidence[0].family == family
    assert report.evidence[0].version == "1.2.3"


def test_custom_multiarch_directory(root):
    directory = (
        "usr/lib/arm-linux-gnueabihf/pkgconfig"
    )

    write(
        root,
        directory + "/openssl.pc",
        pc(),
    )

    report = discover_version_evidence(
        root,
        pkgconfig_dirs=(directory,),
    )

    assert len(report.evidence) == 1


def test_family_filter(root):
    write(
        root,
        "usr/lib/pkgconfig/openssl.pc",
        pc(),
    )

    write(
        root,
        "usr/lib/pkgconfig/zlib.pc",
        pc("1.3.1"),
    )

    report = discover_version_evidence(
        root,
        families=("zlib",),
    )

    assert len(report.evidence) == 1
    assert report.evidence[0].family == "zlib"


def test_invalid_metadata(root):
    path = write(
        root,
        "usr/lib/pkgconfig/openssl.pc",
        pc(),
    )

    path.write_bytes(bytes((255, 254, 253)))

    report = discover_version_evidence(root)

    assert report.evidence == ()
    assert len(report.issues) == 1


def test_oversized_metadata(root):
    write(
        root,
        "usr/lib/pkgconfig/openssl.pc",
        "x" * (256 * 1024 + 1),
    )

    report = discover_version_evidence(root)

    assert report.evidence == ()
    assert len(report.issues) == 1


def test_symlink_inside_sysroot(root):
    target = write(
        root,
        "usr/lib/pkgconfig/real.pc",
        pc(),
    )

    link = target.parent / "openssl.pc"
    link.symlink_to("real.pc")

    report = discover_version_evidence(root)

    assert len(report.evidence) == 1


def test_symlink_escape(root):
    outside = root.parent / "outside.pc"
    outside.write_text(pc(), encoding="utf-8")

    directory = root / "usr/lib/pkgconfig"
    directory.mkdir(parents=True)

    link = directory / "openssl.pc"

    link.symlink_to(
        "../../../../outside.pc"
    )

    report = discover_version_evidence(root)

    assert report.evidence == ()
    assert len(report.issues) == 1


def test_no_host_fallback(root):
    write(
        root.parent,
        "usr/lib/pkgconfig/openssl.pc",
        pc(),
    )

    report = discover_version_evidence(root)

    assert report.evidence == ()


@pytest.mark.parametrize(
    "directory",
    [
        "/usr/lib/pkgconfig",
        "../pkgconfig",
        "usr/../pkgconfig",
        "",
        "usr//pkgconfig",
        "usr" + chr(92) + "pkgconfig",
    ],
)
def test_unsafe_directory(root, directory):
    with pytest.raises(VersionDiscoveryError):
        discover_version_evidence(
            root,
            pkgconfig_dirs=(directory,),
        )


def test_unknown_family(root):
    with pytest.raises(VersionDiscoveryError):
        discover_version_evidence(
            root,
            families=("unknown",),
        )


def test_file_count_limit(root):
    with pytest.raises(
        VersionDiscoveryError,
        match="file limit",
    ):
        discover_version_evidence(
            root,
            max_files=1,
        )


@pytest.mark.parametrize(
    "limit", [0, -1, True, None, "100"]
)
def test_invalid_limit(root, limit):
    with pytest.raises(VersionDiscoveryError):
        discover_version_evidence(
            root,
            max_files=limit,
        )


def test_duplicate_directories(root):
    directory = "usr/lib/pkgconfig"

    write(
        root,
        directory + "/openssl.pc",
        pc(),
    )

    report = discover_version_evidence(
        root,
        pkgconfig_dirs=(
            directory,
            directory,
        ),
    )

    assert len(report.evidence) == 1
    assert report.inspected_files == 1


def test_dependency_integration(root, resolution):
    write(
        root,
        "usr/lib/pkgconfig/openssl.pc",
        pc(),
    )

    versions, report = discover_dependency_versions(
        resolution,
        root,
    )

    index = {
        item.name: item
        for item in versions
    }

    assert index["libssl.so.3"].version == "3.6.5"
    assert index["libcrypto.so.3"].version == "3.6.5"
    assert index["libc.so.6"].version is None
    assert report.inspected_files == 1


def test_serialization(root):
    write(
        root,
        "usr/lib/pkgconfig/openssl.pc",
        pc(),
    )

    report = discover_version_evidence(
        root
    ).to_dict()

    assert report["inspected_files"] == 1
    assert report["issues"] == []

    assert (
        report["evidence"][0]["source"]
        == "pkgconfig"
    )
