"""Offline library version resolution tests."""

from dataclasses import replace

import pytest

from tests.test_library_policy import resolution

from app.services.library_manager.version_resolution import (
    VersionEvidence,
    VersionSource,
    VersionStatus,
    VersionResolutionError,
    resolve_library_version,
    resolve_library_versions,
)


@pytest.fixture
def evidence():
    return VersionEvidence(
        family="openssl",
        version="3.6.5",
        source=VersionSource.PKGCONFIG,
        relative_path="usr/lib/pkgconfig/openssl.pc",
    )


def test_unknown_version():
    result = resolve_library_version("libssl.so.3")

    assert result.version is None
    assert result.status == VersionStatus.UNKNOWN


def test_detected_version(evidence):
    result = resolve_library_version(
        "libssl.so.3", (evidence,)
    )

    assert result.version == "3.6.5"
    assert result.status == VersionStatus.DETECTED


def test_crypto_family(evidence):
    result = resolve_library_version(
        "libcrypto.so.3", (evidence,)
    )

    assert result.family == "openssl"
    assert result.version == "3.6.5"


def test_unrelated_evidence(evidence):
    result = resolve_library_version(
        "libusb-1.0.so.0", (evidence,)
    )

    assert result.version is None


def test_corroborated_version(evidence):
    header = replace(
        evidence,
        source=VersionSource.HEADER,
        relative_path="usr/include/openssl/opensslv.h",
    )

    result = resolve_library_version(
        "libssl.so.3",
        (evidence, header),
    )

    assert result.status == VersionStatus.CORROBORATED
    assert result.version == "3.6.5"


def test_conflicting_versions(evidence):
    header = replace(
        evidence,
        version="3.5.5",
        source=VersionSource.HEADER,
        relative_path="usr/include/openssl/opensslv.h",
    )

    result = resolve_library_version(
        "libssl.so.3",
        (evidence, header),
    )

    assert result.status == VersionStatus.CONFLICT
    assert result.version is None
    assert len(result.evidence) == 2


def test_duplicate_evidence(evidence):
    result = resolve_library_version(
        "libssl.so.3",
        (evidence, evidence),
    )

    assert len(result.evidence) == 1
    assert result.status == VersionStatus.DETECTED


def test_same_source_not_corroborated(evidence):
    second = replace(
        evidence,
        relative_path="usr/lib/pkgconfig/libssl.pc",
    )

    result = resolve_library_version(
        "libssl.so.3",
        (evidence, second),
    )

    assert result.status == VersionStatus.DETECTED


def test_deterministic_order(evidence):
    second = replace(
        evidence,
        source=VersionSource.HEADER,
    )

    first = resolve_library_version(
        "libssl.so.3", (evidence, second)
    )

    other = resolve_library_version(
        "libssl.so.3", (second, evidence)
    )

    assert first == other


@pytest.mark.parametrize(
    "version",
    ["", None, "unknown", "3.6 5", "3/6/5"],
)
def test_invalid_version(evidence, version):
    with pytest.raises(VersionResolutionError):
        resolve_library_version(
            "libssl.so.3",
            (replace(evidence, version=version),),
        )


@pytest.mark.parametrize(
    "version",
    ["1.0.2u", "3.6.5", "1.2.3-rc1", "2.25"],
)
def test_valid_version(evidence, version):
    result = resolve_library_version(
        "libssl.so.3",
        (replace(evidence, version=version),),
    )

    assert result.version == version


@pytest.mark.parametrize(
    "path",
    [
        "",
        None,
        "/usr/lib/openssl.pc",
        "../openssl.pc",
        "usr/../openssl.pc",
        "usr//openssl.pc",
        "usr" + chr(92) + "openssl.pc",
    ],
)
def test_unsafe_evidence_path(evidence, path):
    with pytest.raises(VersionResolutionError):
        resolve_library_version(
            "libssl.so.3",
            (
                replace(
                    evidence,
                    relative_path=path,
                ),
            ),
        )


def test_invalid_source(evidence):
    with pytest.raises(VersionResolutionError):
        resolve_library_version(
            "libssl.so.3",
            (
                replace(
                    evidence,
                    source="invalid",
                ),
            ),
        )


def test_invalid_family(evidence):
    with pytest.raises(VersionResolutionError):
        resolve_library_version(
            "libssl.so.3",
            (
                replace(
                    evidence,
                    family="../openssl",
                ),
            ),
        )


def test_invalid_evidence():
    with pytest.raises(VersionResolutionError):
        resolve_library_version(
            "libssl.so.3", (None,)
        )


def test_invalid_collection():
    with pytest.raises(VersionResolutionError):
        resolve_library_version(
            "libssl.so.3", "invalid"
        )


def test_evidence_limit(evidence):
    with pytest.raises(VersionResolutionError):
        resolve_library_version(
            "libssl.so.3",
            (evidence, evidence),
            max_evidence=1,
        )


@pytest.mark.parametrize(
    "limit", [0, -1, True, None, "100"]
)
def test_invalid_limit(limit):
    with pytest.raises(VersionResolutionError):
        resolve_library_version(
            "libssl.so.3",
            max_evidence=limit,
        )


def test_dependency_integration(
    resolution, evidence
):
    results = resolve_library_versions(
        resolution, (evidence,)
    )

    index = {
        item.name: item
        for item in results
    }

    assert len(results) == 5
    assert index["libssl.so.3"].version == "3.6.5"
    assert index["libcrypto.so.3"].version == "3.6.5"
    assert index["libc.so.6"].version is None


def test_serialization(evidence):
    result = resolve_library_version(
        "libssl.so.3", (evidence,)
    ).to_dict()

    assert result["status"] == "detected"
    assert result["version"] == "3.6.5"
    assert result["evidence"][0]["source"] == "pkgconfig"


def test_invalid_resolution():
    with pytest.raises(VersionResolutionError):
        resolve_library_versions(None)
