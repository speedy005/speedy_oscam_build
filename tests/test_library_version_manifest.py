"""Offline version manifest integration tests."""

import json
import zipfile

import pytest

from tests.test_library_packaging_service import (
    environment,
    package,
)

from tests.test_library_version_discovery import (
    write,
    pc,
    openssl_header,
)

from tests.test_library_archive_verifier import (
    change_manifest,
)

from app.services.library_manager.archive_verifier import (
    ArchiveVerificationError,
    verify_library_archive,
)


def add_metadata(environment, version="3.6.5"):
    write(
        environment[1],
        "usr/lib/pkgconfig/openssl.pc",
        pc(version),
    )


def read_manifest(environment):
    with zipfile.ZipFile(environment[2]) as archive:
        return json.loads(
            archive.read("manifest.json")
        )


def record(manifest, name="libssl.so.3"):
    return next(
        item
        for item in manifest["libraries"]
        if item["name"] == name
    )["version_info"]


def test_automatic_version_discovery(environment):
    add_metadata(environment)

    result = package(environment)

    versions = {
        item.name: item
        for item in result.versions
    }

    assert versions["libssl.so.3"].version == "3.6.5"


def test_version_in_manifest(environment):
    add_metadata(environment)
    package(environment)

    manifest = read_manifest(environment)

    assert manifest["versions_documented"] is True
    assert record(manifest)["version"] == "3.6.5"


def test_crypto_version(environment):
    add_metadata(environment)
    package(environment)

    assert record(
        read_manifest(environment),
        "libcrypto.so.3",
    )["version"] == "3.6.5"


def test_unknown_version(environment):
    package(environment)

    item = record(read_manifest(environment))

    assert item["version"] is None
    assert item["status"] == "unknown"


def test_corroborated_version(environment):
    add_metadata(environment)

    write(
        environment[1],
        "usr/include/openssl/opensslv.h",
        openssl_header(),
    )

    package(environment)

    item = record(read_manifest(environment))

    assert item["version"] == "3.6.5"
    assert item["status"] == "corroborated"


def test_version_conflict(environment):
    add_metadata(environment, "3.5.5")

    write(
        environment[1],
        "usr/include/openssl/opensslv.h",
        openssl_header(),
    )

    package(environment)

    item = record(read_manifest(environment))

    assert item["version"] is None
    assert item["status"] == "conflict"


def test_evidence_path(environment):
    add_metadata(environment)
    package(environment)

    item = record(read_manifest(environment))

    assert item["evidence"][0]["relative_path"] == (
        "usr/lib/pkgconfig/openssl.pc"
    )


def test_discovery_report(environment):
    add_metadata(environment)
    package(environment)

    report = read_manifest(
        environment
    )["version_discovery"]

    assert report["inspected_files"] == 1
    assert report["issues"] == []


def test_invalid_metadata_report(environment):
    path = write(
        environment[1],
        "usr/lib/pkgconfig/openssl.pc",
        pc(),
    )

    path.write_bytes(bytes((255, 254, 253)))

    package(environment)

    manifest = read_manifest(environment)

    assert record(manifest)["version"] is None

    assert len(
        manifest["version_discovery"]["issues"]
    ) == 1


def test_result_serialization(environment):
    add_metadata(environment)

    result = package(environment).to_dict()

    assert len(result["versions"]) == 4
    assert result["version_discovery"][
        "inspected_files"
    ] == 1


@pytest.mark.parametrize(
    "key,value",
    [
        ("version", "9.9.9"),
        ("status", "corroborated"),
        ("family", "wrong"),
        ("name", "libwrong.so"),
        ("evidence", []),
    ],
)
def test_manipulated_version(
    environment, key, value
):
    add_metadata(environment)
    package(environment)

    def change(manifest):
        record(manifest)[key] = value

    change_manifest(environment[2], change)

    with pytest.raises(ArchiveVerificationError):
        verify_library_archive(environment[2])


def test_manipulated_discovery(environment):
    add_metadata(environment)
    package(environment)

    def change(manifest):
        manifest["version_discovery"][
            "evidence"
        ][0]["version"] = "9.9.9"

    change_manifest(environment[2], change)

    with pytest.raises(ArchiveVerificationError):
        verify_library_archive(environment[2])


def test_missing_version_record(environment):
    package(environment)

    def change(manifest):
        manifest["libraries"][0][
            "version_info"
        ] = None

    change_manifest(environment[2], change)

    with pytest.raises(ArchiveVerificationError):
        verify_library_archive(environment[2])


def test_false_documentation_flag(environment):
    package(environment)

    change_manifest(
        environment[2],
        lambda manifest: manifest.update({
            "versions_documented": False,
        }),
    )

    with pytest.raises(ArchiveVerificationError):
        verify_library_archive(environment[2])


def test_independent_verification(environment):
    add_metadata(environment)

    result = package(environment)

    verified = verify_library_archive(
        environment[2],
        expected_sha256=result.archive.sha256,
    )

    assert verified.valid


def test_legacy_manifest(environment):
    package(environment)

    def change(manifest):
        manifest.pop("versions_documented")
        manifest.pop("version_discovery")

        for item in manifest["libraries"]:
            item.pop("version_info")

    change_manifest(environment[2], change)

    assert verify_library_archive(
        environment[2]
    ).valid
