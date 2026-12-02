"""Offline integration of installer ownership and persistent journals."""

import json

from dataclasses import asdict
from types import SimpleNamespace

import pytest

from app.core.instance_lock import LOCK_FILENAME
from app.core.process_reservation import reserve_process_start
from app.core.process_registration import (
    ProcessRegistration,
    registration_name,
)
from app.core.process_completion_record import persist_completion
from app.core.process_supervisor_persistence import PersistedSupervisor
from app.core.process_release import release_completed_process
from app.core.process_archive import archive_name

from installer.shared_runtime_reservation import (
    shared_runtime_reservation,
    _verify_installer_reservation_identity,
    SharedRuntimeReservationError,
)
from installer.process_completion_guard import (
    verify_installer_process_completion,
    InstallerProcessCompletionError,
)


@pytest.mark.parametrize("code", [0, 1, -9, -15])
def test_persistent_installer_journal_binding(tmp_path, code):
    root = tmp_path / "runtime"
    root.mkdir(mode=0o700)

    lock = root / LOCK_FILENAME
    lock.touch(mode=0o600)
    lock.chmod(0o600)

    build_id = "a" * 32

    with shared_runtime_reservation(root) as owner:
        owner.verify(root)

        reservation = reserve_process_start(root, build_id)

        pid = (
            123456
            if reservation.owner_pid != 123456
            else 123457
        )

        registration = ProcessRegistration(
            schema=1,
            build_id=build_id,
            token=reservation.token,
            pid=pid,
            process_group=pid,
            session_id=pid,
            start_ticks=reservation.owner_start_ticks + 1,
            boot_id=reservation.boot_id,
            pid_namespace=reservation.pid_namespace,
            status="registered",
        )

        path = root / registration_name(build_id)
        path.write_text(json.dumps(asdict(registration)))
        path.chmod(0o600)

        completion = persist_completion(
            root,
            reservation,
            registration,
            status="child_reaped",
            returncode=code,
        )

        finalized = SimpleNamespace(
            report=SimpleNamespace(
                supervisor_pid=pid,
                returncode=code,
                reaped_children=(),
                no_children_remaining=True,
                stop_reason=None,
            ),
            confirmed_exit=SimpleNamespace(
                pid=pid,
                returncode=code,
            ),
            publication_allowed=True,
        )

        persisted = PersistedSupervisor(
            finalized=finalized,
            completion=completion,
        )

        _verify_installer_reservation_identity(owner, root)

        with pytest.raises(SharedRuntimeReservationError):
            owner.verify(root)

        before = {
            item.name: item.read_bytes()
            for item in root.iterdir()
        }

        if code == 0:
            assert verify_installer_process_completion(
                root, reservation, persisted
            ) == completion
        else:
            with pytest.raises(InstallerProcessCompletionError):
                verify_installer_process_completion(
                    root, reservation, persisted
                )

        assert {
            item.name: item.read_bytes()
            for item in root.iterdir()
        } == before

        # Test-only cleanup using the existing release API.
        # This is not an installer production authorization.
        name = release_completed_process(root, build_id)

        assert name == archive_name(
            build_id, reservation.token
        )

        archive = json.loads((root / name).read_text())

        assert archive["completion"]["returncode"] == code
        assert archive["completion"]["token"] == reservation.token

        owner.verify(root)

        assert set(item.name for item in root.iterdir()) == {
            LOCK_FILENAME,
            name,
        }
