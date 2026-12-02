"""Offline runtime library policy tests."""

from dataclasses import replace

import pytest

from tests.test_library_snapshot_resolver import (
    synthetic_elf,
)

from app.services.library_manager.snapshot_resolver import (
    resolve_elf_snapshots,
)

from app.services.library_manager.library_policy import (
    LibraryApproval,
    LibraryCategory,
    LibraryDecision,
    LibraryPolicyError,
    classify_library,
    evaluate_library_policy,
    validate_approval,
)


@pytest.fixture
def resolution(tmp_path):
    root = tmp_path / "sysroot"
    directory = root / "lib"
    directory.mkdir(parents=True)

    binary = tmp_path / "oscam"

    names = (
        "libssl.so.3",
        "libcrypto.so.3",
        "libc.so.6",
        "libgcc_s.so.1",
        "libcustom.so.1",
    )

    binary.write_bytes(
        synthetic_elf(needed=names)
    )

    for name in names:
        (directory / name).write_bytes(
            synthetic_elf(soname=name)
        )

    return resolve_elf_snapshots(binary, root)


def approval_for(resolution, name):
    dependency = next(
        item
        for item in resolution.libraries
        if item.name == name
    )

    return LibraryApproval(
        name=name,
        sha256=dependency.snapshot.file.sha256,
        license_expression="TEST-LICENSE",
        evidence="Synthetic test approval only.",
    )


def decision(report, name):
    return next(
        item.decision
        for item in report.entries
        if item.name == name
    )


@pytest.mark.parametrize(
    "name,family",
    [
        ("libssl.so.3", "openssl"),
        ("libcrypto.so.3", "openssl"),
        ("libusb-1.0.so.0", "libusb"),
        ("libpcsclite.so.1", "pcsc"),
        ("libcurl.so.4", "curl"),
        ("libccid.so", "ccid"),
        ("libz.so.1", "zlib"),
        ("libdvbcsa.so.1", "libdvbcsa"),
        ("libmbedtls.so.21", "mbedtls"),
        ("libmbedcrypto.so.16", "mbedtls"),
        ("libmbedx509.so.7", "mbedtls"),
    ],
)
def test_additional_library(name, family):
    assert classify_library(name) == (
        LibraryCategory.ADDITIONAL,
        family,
    )


@pytest.mark.parametrize(
    "name",
    [
        "libc.so.6",
        "libpthread.so.0",
        "libdl.so.2",
        "libm.so.6",
        "librt.so.1",
        "libresolv.so.2",
        "libnss_files.so.2",
        "ld-linux-armhf.so.3",
        "ld-musl-armhf.so.1",
        "ld-uClibc.so.0",
    ],
)
def test_system_library(name):
    assert classify_library(name)[0] == (
        LibraryCategory.SYSTEM
    )


@pytest.mark.parametrize(
    "name",
    [
        "libgcc_s.so.1",
        "libstdc++.so.6",
        "libatomic.so.1",
        "libgomp.so.1",
    ],
)
def test_compiler_runtime(name):
    assert classify_library(name)[0] == (
        LibraryCategory.COMPILER_RUNTIME
    )


@pytest.mark.parametrize(
    "name",
    [
        "libcustom.so.1",
        "libssl_custom.so.3",
        "libunknown.so",
    ],
)
def test_unknown_library(name):
    assert classify_library(name)[0] == (
        LibraryCategory.UNKNOWN
    )


def test_default_policy(resolution):
    report = evaluate_library_policy(resolution)

    assert report.approved_libraries == ()

    assert decision(
        report, "libc.so.6"
    ) == LibraryDecision.SYSTEM_EXCLUDED

    assert decision(
        report, "libgcc_s.so.1"
    ) == LibraryDecision.RUNTIME_EXCLUDED

    assert len(report.review_required) == 3


def test_approved_library(resolution):
    approval = approval_for(
        resolution, "libssl.so.3"
    )

    report = evaluate_library_policy(
        resolution,
        approvals=(approval,),
    )

    assert report.approved_libraries == (
        "libssl.so.3",
    )


def test_stale_approval(resolution):
    approval = replace(
        approval_for(
            resolution, "libssl.so.3"
        ),
        sha256="0" * 64,
    )

    report = evaluate_library_policy(
        resolution,
        approvals=(approval,),
    )

    assert decision(
        report, "libssl.so.3"
    ) == LibraryDecision.STALE_APPROVAL

    assert report.approved_libraries == ()


def test_system_exclusion_overrides_approval(
    resolution
):
    approval = approval_for(
        resolution, "libc.so.6"
    )

    report = evaluate_library_policy(
        resolution,
        approvals=(approval,),
    )

    assert report.approved_libraries == ()


def test_system_requires_approval(resolution):
    report = evaluate_library_policy(
        resolution,
        include_system=True,
    )

    assert decision(
        report, "libc.so.6"
    ) == LibraryDecision.REVIEW_REQUIRED


def test_explicit_system_approval(resolution):
    approval = approval_for(
        resolution, "libc.so.6"
    )

    report = evaluate_library_policy(
        resolution,
        approvals=(approval,),
        include_system=True,
    )

    assert report.approved_libraries == (
        "libc.so.6",
    )


def test_runtime_requires_approval(resolution):
    report = evaluate_library_policy(
        resolution,
        include_compiler_runtime=True,
    )

    assert decision(
        report, "libgcc_s.so.1"
    ) == LibraryDecision.REVIEW_REQUIRED


def test_explicit_runtime_approval(resolution):
    approval = approval_for(
        resolution, "libgcc_s.so.1"
    )

    report = evaluate_library_policy(
        resolution,
        approvals=(approval,),
        include_compiler_runtime=True,
    )

    assert report.approved_libraries == (
        "libgcc_s.so.1",
    )


def test_unknown_library_approval(resolution):
    approval = approval_for(
        resolution, "libcustom.so.1"
    )

    report = evaluate_library_policy(
        resolution,
        approvals=(approval,),
    )

    assert report.approved_libraries == (
        "libcustom.so.1",
    )


def test_duplicate_approval(resolution):
    approval = approval_for(
        resolution, "libssl.so.3"
    )

    with pytest.raises(LibraryPolicyError):
        evaluate_library_policy(
            resolution,
            approvals=(approval, approval),
        )


@pytest.mark.parametrize(
    "digest",
    ["", "invalid", "0" * 63, None],
)
def test_invalid_digest(resolution, digest):
    approval = replace(
        approval_for(
            resolution, "libssl.so.3"
        ),
        sha256=digest,
    )

    with pytest.raises(LibraryPolicyError):
        validate_approval(approval)


@pytest.mark.parametrize(
    "value",
    ["", " ", None, "invalid" + chr(10)],
)
def test_invalid_license(resolution, value):
    approval = replace(
        approval_for(
            resolution, "libssl.so.3"
        ),
        license_expression=value,
    )

    with pytest.raises(LibraryPolicyError):
        validate_approval(approval)


def test_missing_evidence(resolution):
    approval = replace(
        approval_for(
            resolution, "libssl.so.3"
        ),
        evidence="",
    )

    with pytest.raises(LibraryPolicyError):
        validate_approval(approval)


@pytest.mark.parametrize(
    "value", [None, 0, 1, "true"]
)
def test_invalid_policy_option(resolution, value):
    with pytest.raises(LibraryPolicyError):
        evaluate_library_policy(
            resolution,
            include_system=value,
        )


def test_serialization(resolution):
    approval = approval_for(
        resolution, "libssl.so.3"
    )

    report = evaluate_library_policy(
        resolution,
        approvals=(approval,),
    ).to_dict()

    assert report["approved_libraries"] == (
        "libssl.so.3",
    )

    entry = next(
        item for item in report["entries"]
        if item["name"] == "libssl.so.3"
    )

    assert entry["category"] == "additional"
    assert entry["decision"] == "approved"
    assert entry["evidence"] == approval.evidence


def test_invalid_resolution():
    with pytest.raises(LibraryPolicyError):
        evaluate_library_policy(None)


def test_invalid_approval_list(resolution):
    with pytest.raises(LibraryPolicyError):
        evaluate_library_policy(
            resolution, approvals="invalid"
        )
