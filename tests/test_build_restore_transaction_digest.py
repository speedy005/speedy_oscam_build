"""Shared restore transaction digest regression."""

from dataclasses import replace

import pytest

from installer.backup_manifest import (
    prepare_backup_manifest,
)

from installer.restore_transaction_digest import (
    restore_manifest_digest,
    prepare_restore_transaction_digests,
    RestoreTransactionDigestError,
)


@pytest.fixture
def roots(tmp_path):
    result = tuple(
        tmp_path / name
        for name in (
            "program",
            "runtime",
            "restored-program",
            "restored-runtime",
        )
    )

    for root in result:
        root.mkdir(mode=0o700)

    return result


def test_stable_digest(roots):
    program, runtime, _, _ = roots

    first = prepare_backup_manifest(program, runtime)
    second = prepare_backup_manifest(program, runtime)

    assert restore_manifest_digest(first) == (
        restore_manifest_digest(second)
    )


@pytest.mark.parametrize("name", [
    ".speedy-build-station.lock",
    ".speedy-runtime-state",
    ".speedy-restore-journal.json",
])
def test_control_files_do_not_change_digest(roots, name):
    program, runtime, _, _ = roots

    before = restore_manifest_digest(
        prepare_backup_manifest(program, runtime)
    )

    (runtime / name).write_bytes(b"fixture")

    after = restore_manifest_digest(
        prepare_backup_manifest(program, runtime)
    )

    assert before == after


def test_content_change_detected(roots):
    program, runtime, _, _ = roots

    path = program / "VERSION"
    path.write_text("1.0.0\n")

    before = restore_manifest_digest(
        prepare_backup_manifest(program, runtime)
    )

    path.write_text("2.0.0\n")

    after = restore_manifest_digest(
        prepare_backup_manifest(program, runtime)
    )

    assert before != after


def test_preserved_virtual_environment(roots):
    program, runtime, restored_program, restored_runtime = (
        roots
    )

    (program / ".venv").mkdir()

    (program / "VERSION").write_text("1.0.0\n")
    (restored_program / "VERSION").write_text("2.0.0\n")

    current_digest, restored_digest = (
        prepare_restore_transaction_digests(*roots)
    )

    assert current_digest != restored_digest

    (program / "VERSION").write_text("2.0.0\n")

    assert restore_manifest_digest(
        prepare_backup_manifest(program, runtime)
    ) == restored_digest

    assert (program / ".venv").is_dir()


def test_preserved_git_directory(roots):
    program, runtime, _, _ = roots

    (program / ".git").mkdir()

    current_digest, restored_digest = (
        prepare_restore_transaction_digests(*roots)
    )

    assert current_digest == restored_digest


def test_configuration_backup_included(roots):
    program, runtime, _, _ = roots

    backups = runtime / "backups"
    backups.mkdir()

    path = backups / "settings.tar.gz"
    path.write_bytes(b"original")

    before = restore_manifest_digest(
        prepare_backup_manifest(program, runtime)
    )

    path.write_bytes(b"changed")

    after = restore_manifest_digest(
        prepare_backup_manifest(program, runtime)
    )

    assert before != after


def test_invalid_manifest_type():
    with pytest.raises(RestoreTransactionDigestError):
        restore_manifest_digest(None)


def test_modified_checksum(roots):
    manifest = prepare_backup_manifest(*roots[:2])

    with pytest.raises(RestoreTransactionDigestError):
        restore_manifest_digest(
            replace(manifest, sha256="0" * 64)
        )


@pytest.mark.parametrize("flag", [
    "content_hashes_verified",
    "inventory_revalidated",
])
def test_unverified_manifest(roots, flag):
    manifest = prepare_backup_manifest(*roots[:2])

    with pytest.raises(RestoreTransactionDigestError):
        restore_manifest_digest(
            replace(manifest, **{flag: False})
        )


@pytest.mark.parametrize("exclusion", [
    "program/../outside",
    "program//file",
    "unknown/.venv",
    "runtime/settings.json",
    "program/VERSION",
    "program/invalid\\name",
])
def test_invalid_preserved_exclusion(roots, exclusion):
    manifest = prepare_backup_manifest(*roots[:2])

    with pytest.raises(RestoreTransactionDigestError):
        restore_manifest_digest(
            manifest,
            preserved_exclusions=(exclusion,),
        )


def test_duplicate_exclusions(roots):
    manifest = prepare_backup_manifest(*roots[:2])

    with pytest.raises(RestoreTransactionDigestError):
        restore_manifest_digest(
            manifest,
            preserved_exclusions=(
                "program/.venv",
                "program/.venv",
            ),
        )


def test_preparation_does_not_create_journal(roots):
    program, runtime, _, _ = roots

    prepare_restore_transaction_digests(*roots)

    assert not any(program.iterdir())
    assert not any(runtime.iterdir())


def test_restored_excluded_content_rejected(roots):
    (roots[2] / ".venv").mkdir()

    with pytest.raises(ValueError):
        prepare_restore_transaction_digests(*roots)
