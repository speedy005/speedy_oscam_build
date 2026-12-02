from pathlib import Path
import hashlib
import os
import tarfile

import pytest

from installer.backup_archive import (
    prepare_backup_archive,
)

from installer.restore_preparation import (
    RestorePreparationError,
    prepare_restore,
)

from installer.maintenance_lock import (
    runtime_instance_lock,
)

from installer.installation_transaction import (
    inspect_transaction,
    preparation_transaction,
)


@pytest.fixture
def environment(tmp_path):
    names = (
        "source-program",
        "source-runtime",
        "source-control",
        "archives",
        "target-program",
        "target-runtime",
        "target-control",
        "restore-staging",
    )

    roots = {
        name: tmp_path / name
        for name in names
    }

    for root in roots.values():
        root.mkdir(mode=0o700)

    (
        roots["source-program"] / "VERSION"
    ).write_bytes(b"1.0.0")

    (
        roots["source-runtime"] / "settings.json"
    ).write_bytes(b"backup settings")

    (
        roots["target-program"] / "VERSION"
    ).write_bytes(b"2.0.0")

    (
        roots["target-runtime"] / "settings.json"
    ).write_bytes(b"existing settings")

    with prepare_backup_archive(
        roots["source-program"],
        roots["source-runtime"],
        roots["source-control"],
        roots["archives"],
    ) as archive:

        raw = archive.path.read_bytes()
        digest = archive.sha256
        manifest_digest = archive.manifest_sha256

    source = (
        roots["archives"] / "fixture.tar.gz"
    )

    source.write_bytes(raw)
    source.chmod(0o600)

    return {
        "archive_path": source,
        "program_root": roots["target-program"],
        "runtime_root": roots["target-runtime"],
        "control_root": roots["target-control"],
        "staging_root": roots["restore-staging"],
        "expected_sha256": digest,
        "expected_manifest_sha256": manifest_digest,
    }


def test_verified_restore_snapshot(environment):
    with prepare_restore(**environment) as result:
        assert result.snapshot_path.is_file()

        assert result.snapshot_path != (
            environment["archive_path"]
        )

        assert result.archive.file_count == 2

        assert result.archive.sha256 == (
            environment["expected_sha256"]
        )

        assert result.snapshot_path.read_bytes() == (
            environment["archive_path"].read_bytes()
        )


def test_existing_data_preserved(environment):
    program = (
        environment["program_root"] / "VERSION"
    )

    settings = (
        environment["runtime_root"] / "settings.json"
    )

    before = {
        path: (
            path.read_bytes(),
            path.stat().st_ino,
            path.stat().st_mtime_ns,
        )
        for path in (program, settings)
    }

    with prepare_restore(**environment):
        pass

    for path, expected in before.items():
        assert (
            path.read_bytes(),
            path.stat().st_ino,
            path.stat().st_mtime_ns,
        ) == expected


def test_original_archive_preserved(environment):
    path = environment["archive_path"]

    before = (
        path.read_bytes(),
        path.stat().st_ino,
        path.stat().st_mtime_ns,
    )

    with prepare_restore(**environment):
        pass

    assert (
        path.read_bytes(),
        path.stat().st_ino,
        path.stat().st_mtime_ns,
    ) == before


def test_snapshot_cleanup(environment):
    with prepare_restore(**environment) as result:
        snapshot = result.snapshot_path

    assert not snapshot.exists()

    assert not list(
        environment["staging_root"].iterdir()
    )


def test_snapshot_permissions(environment):
    with prepare_restore(**environment) as result:
        assert (
            result.snapshot_path.stat().st_mode
            & 0o777
        ) == 0o600

        assert (
            result.snapshot_path.parent.stat().st_mode
            & 0o777
        ) == 0o700


def test_restore_transaction(environment):
    control = environment["control_root"]

    with prepare_restore(**environment):
        state = inspect_transaction(control)

        assert state.operation == "restore"
        assert state.state == "preflight_verified"

    assert inspect_transaction(
        control
    ).state == "preparation_complete"


def test_authorizations_disabled(environment):
    with prepare_restore(**environment) as result:
        assert result.runtime_lock_acquired is True
        assert result.transaction_lock_acquired is True
        assert result.archive_snapshot_verified is True
        assert result.preparation_only is True
        assert result.recreate_virtual_environment is True
        assert result.process_evidence_verified is False
        assert result.extraction_performed is False
        assert result.program_modified is False
        assert result.runtime_modified is False
        assert result.restore_authorized is False
        assert result.network_authorized is False
        assert result.execution_performed is False


def test_running_application_blocks_restore(environment):
    with runtime_instance_lock(
        environment["runtime_root"]
    ):
        with pytest.raises(Exception):
            with prepare_restore(**environment):
                pytest.fail("Running application bypassed.")

    assert inspect_transaction(
        environment["control_root"]
    ) is None


def test_restore_blocks_application(environment):
    with prepare_restore(**environment):
        with pytest.raises(Exception):
            with runtime_instance_lock(
                environment["runtime_root"]
            ):
                pytest.fail("Runtime admitted.")


@pytest.mark.parametrize(
    "operation",
    ["install", "update", "backup", "restore"],
)
def test_busy_transaction(environment, operation):
    with preparation_transaction(
        environment["control_root"],
        operation,
    ):
        with pytest.raises(Exception):
            with prepare_restore(**environment):
                pytest.fail("Busy transaction bypassed.")


@pytest.mark.parametrize(
    "raw",
    [b"active-v1", b"active-v1\n", b"unknown", b""],
)
def test_unsafe_runtime(environment, raw):
    state = (
        environment["runtime_root"]
        / ".speedy-runtime-state"
    )

    state.write_bytes(raw)
    state.chmod(0o600)

    with pytest.raises(RestorePreparationError):
        with prepare_restore(**environment):
            pytest.fail("Unsafe runtime admitted.")

    assert state.read_bytes() == raw


def test_runtime_state_change(environment):
    with pytest.raises(RestorePreparationError):
        with prepare_restore(**environment):
            state = (
                environment["runtime_root"]
                / ".speedy-runtime-state"
            )

            state.write_bytes(b"active-v1\n")
            state.chmod(0o600)

    assert inspect_transaction(
        environment["control_root"]
    ).state == "aborted"


@pytest.mark.parametrize(
    "field",
    [
        "expected_sha256",
        "expected_manifest_sha256",
    ],
)
def test_wrong_checksum(environment, field):
    environment[field] = "0" * 64

    with pytest.raises(RestorePreparationError):
        with prepare_restore(**environment):
            pytest.fail("Invalid checksum admitted.")

    assert not list(
        environment["staging_root"].iterdir()
    )


@pytest.mark.parametrize(
    "digest",
    [None, "", "abc", "A" * 64, True, 123],
)
def test_invalid_expected_digest(environment, digest):
    environment["expected_sha256"] = digest

    with pytest.raises(RestorePreparationError):
        with prepare_restore(**environment):
            pytest.fail("Invalid digest admitted.")


def test_corrupted_archive_with_matching_digest(
    environment,
):
    path = environment["archive_path"]

    raw = bytearray(path.read_bytes())
    raw[-8] ^= 0xFF

    path.write_bytes(raw)

    environment["expected_sha256"] = (
        hashlib.sha256(raw).hexdigest()
    )

    with pytest.raises(RestorePreparationError):
        with prepare_restore(**environment):
            pytest.fail("Corrupted archive admitted.")


def test_snapshot_modified(environment):
    with pytest.raises(RestorePreparationError):
        with prepare_restore(**environment) as result:
            with result.snapshot_path.open("ab") as stream:
                stream.write(b"unexpected")

    assert not list(
        environment["staging_root"].iterdir()
    )


def test_snapshot_deleted(environment):
    with pytest.raises(RestorePreparationError):
        with prepare_restore(**environment) as result:
            result.snapshot_path.unlink()


def test_snapshot_replaced_by_symlink(environment):
    with pytest.raises(RestorePreparationError):
        with prepare_restore(**environment) as result:
            result.snapshot_path.unlink()

            result.snapshot_path.symlink_to(
                environment["archive_path"]
            )


def test_source_changed_during_copy(environment):
    def progress(stage, completed, total):
        if stage == "restore_snapshot" and completed == 0:
            with environment["archive_path"].open(
                "ab"
            ) as stream:
                stream.write(b"unexpected")

    with pytest.raises(RestorePreparationError):
        with prepare_restore(
            **environment,
            progress=progress,
        ):
            pytest.fail("Changed source admitted.")


@pytest.mark.parametrize(
    "mode",
    [0o644, 0o666, 0o777],
)
def test_unsafe_source_permissions(environment, mode):
    environment["archive_path"].chmod(mode)

    with pytest.raises(RestorePreparationError):
        with prepare_restore(**environment):
            pytest.fail("Unsafe archive admitted.")


def test_source_hardlink(environment):
    source = environment["archive_path"]

    source.with_name(
        "alias.tar.gz"
    ).hardlink_to(source)

    with pytest.raises(RestorePreparationError):
        with prepare_restore(**environment):
            pytest.fail("Hardlinked archive admitted.")


def test_source_symlink(environment):
    source = environment["archive_path"]

    alias = source.with_name("alias.tar.gz")
    alias.symlink_to(source)

    environment["archive_path"] = alias

    with pytest.raises(RestorePreparationError):
        with prepare_restore(**environment):
            pytest.fail("Symlink archive admitted.")


@pytest.mark.parametrize(
    "field",
    ["program_root", "runtime_root", "control_root"],
)
def test_overlapping_staging(environment, field):
    environment["staging_root"] = environment[field]

    with pytest.raises(RestorePreparationError):
        with prepare_restore(**environment):
            pytest.fail("Overlapping staging admitted.")


@pytest.mark.parametrize(
    "field",
    ["program_root", "runtime_root", "control_root"],
)
def test_nested_staging(environment, field):
    nested = environment[field] / "staging"
    nested.mkdir(mode=0o700)

    environment["staging_root"] = nested

    with pytest.raises(RestorePreparationError):
        with prepare_restore(**environment):
            pytest.fail("Nested staging admitted.")


def test_missing_staging(environment):
    missing = (
        environment["staging_root"]
        / "missing"
    )

    environment["staging_root"] = missing

    with pytest.raises(RestorePreparationError):
        with prepare_restore(**environment):
            pytest.fail("Missing staging admitted.")

    assert not missing.exists()


def test_unsafe_staging_permissions(environment):
    environment["staging_root"].chmod(0o755)

    with pytest.raises(RestorePreparationError):
        with prepare_restore(**environment):
            pytest.fail("Unsafe staging admitted.")


@pytest.mark.parametrize(
    "error",
    [RuntimeError, KeyboardInterrupt],
)
def test_exception_cleanup(environment, error):
    with pytest.raises(error):
        with prepare_restore(**environment):
            raise error("fixture")

    assert not list(
        environment["staging_root"].iterdir()
    )

    assert inspect_transaction(
        environment["control_root"]
    ).state == "aborted"

    with runtime_instance_lock(
        environment["runtime_root"]
    ):
        pass


def test_progress_reporting(environment):
    events = []

    with prepare_restore(
        **environment,
        progress=lambda *event: events.append(event),
    ):
        pass

    stages = {
        event[0]
        for event in events
    }

    assert "restore_snapshot" in stages
    assert "backup_archive_verification" in stages


@pytest.mark.parametrize(
    "callback",
    [True, 1, "invalid", [], {}],
)
def test_invalid_callback(environment, callback):
    with pytest.raises(RestorePreparationError):
        with prepare_restore(
            **environment,
            progress=callback,
        ):
            pytest.fail("Invalid callback admitted.")


def test_no_filesystem_extraction(
    environment, monkeypatch
):
    def forbidden(*args, **kwargs):
        pytest.fail("Filesystem extraction prohibited.")

    monkeypatch.setattr(
        tarfile.TarFile,
        "extract",
        forbidden,
    )

    monkeypatch.setattr(
        tarfile.TarFile,
        "extractall",
        forbidden,
    )

    with prepare_restore(**environment):
        pass


def test_no_execution_or_network(
    environment, monkeypatch
):
    import subprocess
    import socket

    def forbidden(*args, **kwargs):
        pytest.fail("Execution or network prohibited.")

    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(os, "system", forbidden)

    with prepare_restore(**environment):
        pass
