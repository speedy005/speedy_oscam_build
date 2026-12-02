"""Verify persistent policy information in library ZIPs."""

from dataclasses import replace
import json
import zipfile

import pytest

from tests.test_library_packaging_service import (
    environment,
    package,
)

from tests.test_library_archive_verifier import (
    change_manifest,
)

from app.services.library_manager.archive_verifier import (
    ArchiveVerificationError,
    verify_library_archive,
)

from app.services.library_manager.approval_storage import (
    save_approvals,
)

from app.services.library_manager.library_archive import (
    LibraryArchiveError,
    create_library_archive,
)

from app.services.library_manager.library_policy import (
    evaluate_library_policy,
)

from app.services.library_manager.snapshot_resolver import (
    resolve_elf_snapshots,
)


def manifest_for(environment):
    with zipfile.ZipFile(environment[2]) as archive:
        return json.loads(
            archive.read("manifest.json")
        )


def record(manifest, name):
    return next(
        item
        for item in manifest["libraries"]
        if item["name"] == name
    )


def test_policy_documented(environment):
    package(environment)

    manifest = manifest_for(environment)

    assert manifest["policy_documented"] is True


def test_approved_license(environment):
    package(environment)

    item = record(
        manifest_for(environment),
        "libssl.so.3",
    )

    assert item["policy"]["decision"] == "approved"
    assert (
        item["policy"]["license_expression"]
        == "TEST-LICENSE"
    )


def test_approval_evidence(environment):
    package(environment)

    item = record(
        manifest_for(environment),
        "libssl.so.3",
    )

    assert (
        item["policy"]["evidence"]
        == "Synthetic test approval."
    )


def test_system_exclusion(environment):
    package(environment)

    item = record(
        manifest_for(environment),
        "libc.so.6",
    )

    assert (
        item["policy"]["decision"]
        == "system_excluded"
    )

    assert not item["included"]


def test_runtime_exclusion(environment):
    package(environment)

    item = record(
        manifest_for(environment),
        "libgcc_s.so.1",
    )

    assert (
        item["policy"]["decision"]
        == "runtime_excluded"
    )


def test_missing_approval(environment):
    save_approvals(environment[3], ())

    package(environment)

    item = record(
        manifest_for(environment),
        "libssl.so.3",
    )

    assert (
        item["policy"]["decision"]
        == "review_required"
    )

    assert item["policy"]["evidence"] is None


def test_stale_approval(environment):
    approval = replace(
        environment[4][0],
        sha256="0" * 64,
    )

    save_approvals(
        environment[3], (approval,)
    )

    package(environment)

    item = record(
        manifest_for(environment),
        "libssl.so.3",
    )

    assert (
        item["policy"]["decision"]
        == "stale_approval"
    )


def test_policy_sha256_binding(environment):
    package(environment)

    manifest = manifest_for(environment)

    for item in manifest["libraries"]:
        assert (
            item["sha256"]
            == item["policy"]["sha256"]
        )


def test_independent_verification(environment):
    result = package(environment)

    verification = verify_library_archive(
        environment[2],
        expected_sha256=result.archive.sha256,
    )

    assert verification.valid


@pytest.mark.parametrize(
    "key,value",
    [
        ("name", "libwrong.so"),
        ("sha256", "0" * 64),
        ("category", "system"),
        ("family", "wrong"),
        ("decision", "review_required"),
        ("decision", "invalid"),
        ("license_expression", ""),
        ("evidence", ""),
    ],
)
def test_manipulated_policy(
    environment, key, value
):
    package(environment)

    def change(manifest):
        item = record(
            manifest, "libssl.so.3"
        )

        item["policy"][key] = value

    change_manifest(environment[2], change)

    with pytest.raises(ArchiveVerificationError):
        verify_library_archive(environment[2])


def test_missing_policy_record(environment):
    package(environment)

    def change(manifest):
        record(
            manifest, "libssl.so.3"
        )["policy"] = None

    change_manifest(environment[2], change)

    with pytest.raises(ArchiveVerificationError):
        verify_library_archive(environment[2])


def test_false_documentation_flag(environment):
    package(environment)

    change_manifest(
        environment[2],
        lambda manifest: manifest.update(
            {"policy_documented": False}
        ),
    )

    with pytest.raises(ArchiveVerificationError):
        verify_library_archive(environment[2])


def test_policy_approval_mismatch(environment):
    resolution = resolve_elf_snapshots(
        environment[0], environment[1]
    )

    policy = evaluate_library_policy(
        resolution,
        approvals=environment[4],
    )

    with pytest.raises(
        LibraryArchiveError,
        match="Policy approval mismatch",
    ):
        create_library_archive(
            resolution,
            environment[2],
            approved_libraries=(),
            policy_report=policy,
        )


def test_policy_digest_mismatch(environment):
    resolution = resolve_elf_snapshots(
        environment[0], environment[1]
    )

    policy = evaluate_library_policy(
        resolution,
        approvals=environment[4],
    )

    changed = replace(
        policy,
        entries=tuple(
            replace(item, sha256="0" * 64)
            if item.name == "libssl.so.3"
            else item
            for item in policy.entries
        ),
    )

    with pytest.raises(
        LibraryArchiveError,
        match="Policy SHA256 mismatch",
    ):
        create_library_archive(
            resolution,
            environment[2],
            approved_libraries=(
                changed.approved_libraries
            ),
            policy_report=changed,
        )


def test_legacy_manifest_compatibility(environment):
    resolution = resolve_elf_snapshots(
        environment[0], environment[1]
    )

    create_library_archive(
        resolution,
        environment[2],
    )

    def change(manifest):
        manifest.pop("policy_documented")

        for item in manifest["libraries"]:
            item.pop("policy")

    change_manifest(environment[2], change)

    assert verify_library_archive(
        environment[2]
    ).valid
