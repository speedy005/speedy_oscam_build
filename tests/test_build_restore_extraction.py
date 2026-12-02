import os
import shutil
import tarfile

import pytest

from installer import restore_extraction as module

from installer.restore_extraction import (
    RestoreExtractionError,
    prepare_extracted_restore,
)

from installer.backup_archive import (
    prepare_backup_archive,
)

from installer.maintenance_lock import (
    runtime_instance_lock,
)

from installer.installation_transaction import (
    inspect_transaction,
)


@pytest.fixture
def environment(tmp_path):
    roots = {
        name: tmp_path / name
        for name in (
            "source-program",
            "source-runtime",
            "source-control",
            "archives",
            "target-program",
            "target-runtime",
            "target-control",
            "staging",
        )
    }

    for root in roots.values():
        root.mkdir(mode=0o700)

    program = roots["source-program"]
    runtime = roots["source-runtime"]

    (program / "VERSION").write_bytes(b"1.0.0")

    (program / "start.sh").write_bytes(
        b"#!/bin/sh\n"
    )

    (program / "start.sh").chmod(0o755)

    (runtime / "settings.json").write_bytes(
        b"backup settings"
    )

    (runtime / "empty").mkdir(mode=0o750)

    (runtime / "alias").symlink_to(
        "settings.json"
    )

    (runtime / "backups").mkdir()

    (runtime / "backups/config.tar.gz").write_bytes(
        b"configuration backup"
    )

    (roots["target-program"] / "VERSION").write_bytes(
        b"2.0.0"
    )

    (
        roots["target-runtime"] / "settings.json"
    ).write_bytes(b"existing settings")

    with prepare_backup_archive(
        program,
        runtime,
        roots["source-control"],
        roots["archives"],
    ) as result:

        raw = result.path.read_bytes()
        digest = result.sha256
        manifest_digest = result.manifest_sha256

    path = roots["archives"] / "fixture.tar.gz"

    path.write_bytes(raw)
    path.chmod(0o600)

    return {
        "archive_path": path,
        "program_root": roots["target-program"],
        "runtime_root": roots["target-runtime"],
        "control_root": roots["target-control"],
        "staging_root": roots["staging"],
        "expected_sha256": digest,
        "expected_manifest_sha256": manifest_digest,
    }


def test_extracted_program(environment):
    with prepare_extracted_restore(
        **environment
    ) as result:

        assert (
            result.program_root / "VERSION"
        ).read_bytes() == b"1.0.0"

        assert result.extracted_content_verified


def test_extracted_runtime(environment):
    with prepare_extracted_restore(
        **environment
    ) as result:

        assert (
            result.runtime_root / "settings.json"
        ).read_bytes() == b"backup settings"


def test_executable_mode(environment):
    with prepare_extracted_restore(
        **environment
    ) as result:

        assert (
            (result.program_root / "start.sh")
            .stat().st_mode & 0o777
        ) == 0o755


def test_directory_mode(environment):
    with prepare_extracted_restore(
        **environment
    ) as result:

        path = result.runtime_root / "empty"

        assert path.is_dir()
        assert path.stat().st_mode & 0o777 == 0o750


def test_empty_directory(environment):
    with prepare_extracted_restore(
        **environment
    ) as result:

        assert not list(
            (result.runtime_root / "empty").iterdir()
        )


def test_symlink_preserved(environment):
    with prepare_extracted_restore(
        **environment
    ) as result:

        path = result.runtime_root / "alias"

        assert path.is_symlink()

        assert os.readlink(path) == "settings.json"


def test_configuration_backup_preserved(environment):
    with prepare_extracted_restore(
        **environment
    ) as result:

        assert (
            result.runtime_root
            / "backups/config.tar.gz"
        ).read_bytes() == b"configuration backup"


def test_existing_program_unchanged(environment):
    path = environment["program_root"] / "VERSION"

    before = (
        path.read_bytes(),
        path.stat().st_ino,
        path.stat().st_mtime_ns,
    )

    with prepare_extracted_restore(**environment):
        pass

    assert (
        path.read_bytes(),
        path.stat().st_ino,
        path.stat().st_mtime_ns,
    ) == before


def test_existing_runtime_unchanged(environment):
    path = (
        environment["runtime_root"]
        / "settings.json"
    )

    before = (
        path.read_bytes(),
        path.stat().st_ino,
        path.stat().st_mtime_ns,
    )

    with prepare_extracted_restore(**environment):
        pass

    assert (
        path.read_bytes(),
        path.stat().st_ino,
        path.stat().st_mtime_ns,
    ) == before


def test_original_archive_unchanged(environment):
    path = environment["archive_path"]
    before = path.read_bytes()

    with prepare_extracted_restore(**environment):
        pass

    assert path.read_bytes() == before


def test_temporary_cleanup(environment):
    with prepare_extracted_restore(
        **environment
    ) as result:

        root = result.staging_root

        assert root.is_dir()

    assert not root.exists()

    assert not list(
        environment["staging_root"].iterdir()
    )


def test_transaction_completed(environment):
    with prepare_extracted_restore(**environment):
        assert inspect_transaction(
            environment["control_root"]
        ).state == "preflight_verified"

    assert inspect_transaction(
        environment["control_root"]
    ).state == "preparation_complete"


@pytest.mark.parametrize(
    "error",
    [RuntimeError, KeyboardInterrupt],
)
def test_exception_cleanup(environment, error):
    with pytest.raises(error):
        with prepare_extracted_restore(**environment):
            raise error("fixture")

    assert not list(
        environment["staging_root"].iterdir()
    )

    assert inspect_transaction(
        environment["control_root"]
    ).state == "aborted"


@pytest.mark.parametrize(
    "action",
    [
        "modify",
        "delete",
        "add",
        "chmod",
        "symlink",
        "excluded",
    ],
)
def test_extracted_changes_rejected(
    environment, action
):
    with pytest.raises(RestoreExtractionError):
        with prepare_extracted_restore(
            **environment
        ) as result:

            path = result.program_root / "VERSION"

            if action == "modify":
                path.write_bytes(b"changed")

            elif action == "delete":
                path.unlink()

            elif action == "add":
                (
                    result.runtime_root / "unexpected"
                ).write_bytes(b"unexpected")

            elif action == "chmod":
                path.chmod(0o777)

            elif action == "symlink":
                path.unlink()
                path.symlink_to("start.sh")

            elif action == "excluded":
                (
                    result.program_root / ".venv"
                ).mkdir()

    assert inspect_transaction(
        environment["control_root"]
    ).state == "aborted"

    assert not list(
        environment["staging_root"].iterdir()
    )


def test_insufficient_space(environment, monkeypatch):
    monkeypatch.setattr(
        module.shutil,
        "disk_usage",
        lambda path: shutil._ntuple_diskusage(
            100, 100, 0
        ),
    )

    with pytest.raises(
        RestoreExtractionError,
        match="Insufficient",
    ):
        with prepare_extracted_restore(**environment):
            pytest.fail("Insufficient space admitted.")

    assert not list(
        environment["staging_root"].iterdir()
    )


def test_running_application_blocks_restore(environment):
    with runtime_instance_lock(
        environment["runtime_root"]
    ):
        with pytest.raises(Exception):
            with prepare_extracted_restore(
                **environment
            ):
                pytest.fail("Runtime bypassed.")


def test_restore_holds_runtime_lock(environment):
    with prepare_extracted_restore(**environment):
        with pytest.raises(Exception):
            with runtime_instance_lock(
                environment["runtime_root"]
            ):
                pytest.fail("Runtime admitted.")


def test_runtime_lock_released(environment):
    with prepare_extracted_restore(**environment):
        pass

    with runtime_instance_lock(
        environment["runtime_root"]
    ):
        pass


def test_invalid_archive_checksum(environment):
    environment["expected_sha256"] = "0" * 64

    with pytest.raises(RestoreExtractionError):
        with prepare_extracted_restore(**environment):
            pytest.fail("Invalid archive admitted.")


def test_progress_reporting(environment):
    events = []

    with prepare_extracted_restore(
        **environment,
        progress=lambda *event: events.append(event),
    ) as result:

        total = (
            result.file_count
            + result.directory_count
            + result.symlink_count
        )

    assert (
        "restore_extraction", 0, total
    ) in events

    assert (
        "restore_extraction", total, total
    ) in events


def test_no_unrestricted_tar_extraction(
    environment, monkeypatch
):
    def forbidden(*args, **kwargs):
        pytest.fail("Unrestricted extraction prohibited.")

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

    with prepare_extracted_restore(**environment):
        pass


def test_private_staging_permissions(environment):
    with prepare_extracted_restore(
        **environment
    ) as result:

        for root in (
            result.staging_root,
            result.program_root,
            result.runtime_root,
        ):
            assert root.stat().st_mode & 0o777 == 0o700


def test_authorizations_disabled(environment):
    with prepare_extracted_restore(
        **environment
    ) as result:

        assert result.extraction_performed is True
        assert result.extracted_content_verified is True
        assert result.runtime_lock_acquired is True
        assert result.transaction_lock_acquired is True
        assert result.temporary_only is True
        assert result.production_modified is False
        assert result.restore_authorized is False
        assert result.rollback_performed is False
        assert result.network_authorized is False
        assert result.execution_performed is False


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

    with prepare_extracted_restore(**environment):
        pass
