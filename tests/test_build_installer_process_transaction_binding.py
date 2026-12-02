"""Offline installer process transaction binding tests."""

import os
import threading

from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from app.core.instance_lock import LOCK_FILENAME

from installer import transaction_integration as transaction
from installer import process_transaction_binding as binding

from installer.shared_runtime_reservation import (
    shared_runtime_reservation,
    SharedRuntimeReservationError,
)

from app.core.process_reservation import reserve_process_start


@pytest.fixture
def active(tmp_path, monkeypatch):
    root = tmp_path / "runtime"
    root.mkdir(mode=0o700)

    lock = root / LOCK_FILENAME
    lock.touch(mode=0o600)
    lock.chmod(0o600)

    preparation = object()
    key = id(preparation)

    with shared_runtime_reservation(root) as owner:

        def verify_preparation(candidate):
            assert candidate is preparation
            owner.verify(root)
            return preparation

        def get_reservation(candidate):
            verify_preparation(candidate)
            return root, owner

        entry = (
            preparation,
            (os.getpid(), threading.get_ident()),
            lambda: verify_preparation(preparation),
            lambda: (root, owner),
        )

        monkeypatch.setitem(
            transaction._LIVE_PREPARATIONS,
            key,
            entry,
        )

        monkeypatch.setattr(
            transaction,
            "verify_live_preparation",
            verify_preparation,
        )

        monkeypatch.setattr(
            transaction,
            "_require_live_runtime_reservation",
            get_reservation,
        )

        state = SimpleNamespace(
            root=root,
            owner=owner,
            preparation=preparation,
            key=key,
            entry=entry,
        )

        assert key not in binding._bindings

        try:
            yield state
        finally:
            assert key not in binding._bindings


def test_valid_binding(active):
    with binding.bind_installer_process_transaction(
        active.preparation
    ) as capability:

        assert type(capability) is binding.InstallerProcessBinding

        assert binding.verify_installer_process_binding(
            active.preparation, capability
        ) == (active.root, active.owner)

        assert active.key in binding._bindings

    assert active.key not in binding._bindings
    active.owner.verify(active.root)


@pytest.mark.parametrize(
    "candidate", [None, True, object()]
)
def test_invalid_capability_type(active, candidate):
    with binding.bind_installer_process_transaction(
        active.preparation
    ):
        with pytest.raises(
            binding.InstallerProcessBindingError,
            match="Exact installer process binding required",
        ):
            binding.verify_installer_process_binding(
                active.preparation, candidate
            )


def test_constructed_capability(active):
    with binding.bind_installer_process_transaction(
        active.preparation
    ):
        foreign = binding.InstallerProcessBinding()

        with pytest.raises(
            binding.InstallerProcessBindingError,
            match="Original active process binding required",
        ):
            binding.verify_installer_process_binding(
                active.preparation, foreign
            )


def test_foreign_preparation(active):
    with binding.bind_installer_process_transaction(
        active.preparation
    ) as capability:

        with pytest.raises(
            binding.InstallerProcessBindingError,
            match="Original active process binding required",
        ):
            binding.verify_installer_process_binding(
                object(), capability
            )


def test_expired_binding(active):
    with binding.bind_installer_process_transaction(
        active.preparation
    ) as capability:
        pass

    with pytest.raises(
        binding.InstallerProcessBindingError,
        match="Original active process binding required",
    ):
        binding.verify_installer_process_binding(
            active.preparation, capability
        )


def test_previous_binding_cannot_be_reused(active):
    with binding.bind_installer_process_transaction(
        active.preparation
    ) as previous:
        pass

    with binding.bind_installer_process_transaction(
        active.preparation
    ) as current:

        assert previous is not current

        with pytest.raises(
            binding.InstallerProcessBindingError
        ):
            binding.verify_installer_process_binding(
                active.preparation, previous
            )


def test_duplicate_binding(active):
    with binding.bind_installer_process_transaction(
        active.preparation
    ) as capability:

        with pytest.raises(
            binding.InstallerProcessBindingError,
            match="Installer process binding already active",
        ):
            with binding.bind_installer_process_transaction(
                active.preparation
            ):
                pytest.fail("Duplicate binding accepted")

        assert binding.verify_installer_process_binding(
            active.preparation, capability
        ) == (active.root, active.owner)


def test_foreign_thread(active):
    with binding.bind_installer_process_transaction(
        active.preparation
    ) as capability:

        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(
                binding.verify_installer_process_binding,
                active.preparation,
                capability,
            )

            with pytest.raises(
                binding.InstallerProcessBindingError,
                match="Foreign installer process binding",
            ):
                future.result(timeout=5)


def test_foreign_process(active, monkeypatch):
    with binding.bind_installer_process_transaction(
        active.preparation
    ) as capability:

        pid = os.getpid()

        with monkeypatch.context() as patch:
            patch.setattr(
                binding.os, "getpid", lambda: pid + 1
            )

            with pytest.raises(
                binding.InstallerProcessBindingError,
                match="Foreign installer process binding",
            ):
                binding.verify_installer_process_binding(
                    active.preparation, capability
                )


@pytest.mark.parametrize(
    "kind", ["missing", "replacement", "equal_copy"]
)
def test_preparation_registration_changed(
    active, monkeypatch, kind
):
    with binding.bind_installer_process_transaction(
        active.preparation
    ) as capability:

        with monkeypatch.context() as patch:
            registry = transaction._LIVE_PREPARATIONS

            if kind == "missing":
                patch.delitem(registry, active.key)
            elif kind == "replacement":
                patch.setitem(
                    registry, active.key, (object(),)
                )
            else:
                replacement = tuple(list(active.entry))
                assert replacement == active.entry
                assert replacement is not active.entry

                patch.setitem(
                    registry, active.key, replacement
                )

            with pytest.raises(
                binding.InstallerProcessBindingError,
                match="Preparation registration changed",
            ):
                binding.verify_installer_process_binding(
                    active.preparation, capability
                )


def test_exception_cleans_binding(active):
    with pytest.raises(
        RuntimeError, match="simulated interruption"
    ):
        with binding.bind_installer_process_transaction(
            active.preparation
        ):
            raise RuntimeError("simulated interruption")

    assert active.key not in binding._bindings
    active.owner.verify(active.root)


def test_identity_failure_cleans_binding(
    active, monkeypatch
):
    def fail(*args):
        raise SharedRuntimeReservationError(
            "simulated identity failure"
        )

    with monkeypatch.context() as patch:
        patch.setattr(
            binding,
            "_verify_installer_reservation_identity",
            fail,
        )

        with pytest.raises(
            SharedRuntimeReservationError,
            match="simulated identity failure",
        ):
            with binding.bind_installer_process_transaction(
                active.preparation
            ):
                pytest.fail("Invalid binding accepted")

    assert active.key not in binding._bindings


def test_lock_replacement(active):
    lock = active.root / LOCK_FILENAME
    saved = active.root / "original-lock"

    with binding.bind_installer_process_transaction(
        active.preparation
    ) as capability:

        lock.rename(saved)

        try:
            lock.touch(mode=0o600)
            lock.chmod(0o600)

            with pytest.raises(
                SharedRuntimeReservationError
            ):
                binding.verify_installer_process_binding(
                    active.preparation, capability
                )

        finally:
            lock.unlink()
            saved.rename(lock)


def test_borrowed_owner_refused(active):
    with binding.bind_installer_process_transaction(
        active.preparation
    ) as capability:

        with active.owner.borrow(active.root):
            with pytest.raises(
                SharedRuntimeReservationError
            ):
                binding.verify_installer_process_binding(
                    active.preparation, capability
                )


def test_registration_change_during_verification(
    active, monkeypatch
):
    original = binding._verify_installer_reservation_identity

    with binding.bind_installer_process_transaction(
        active.preparation
    ) as capability:

        def changed(owner, root):
            original(owner, root)

            transaction._LIVE_PREPARATIONS[
                active.key
            ] = tuple(list(active.entry))

        try:
            with monkeypatch.context() as patch:
                patch.setattr(
                    binding,
                    "_verify_installer_reservation_identity",
                    changed,
                )

                with pytest.raises(
                    binding.InstallerProcessBindingError,
                    match="Installer process binding changed",
                ):
                    binding.verify_installer_process_binding(
                        active.preparation, capability
                    )
        finally:
            transaction._LIVE_PREPARATIONS[
                active.key
            ] = active.entry


def test_open_journal_prevents_normal_context_exit(active):
    before = set(active.root.iterdir())

    try:
        with pytest.raises(
            SharedRuntimeReservationError
        ):
            with binding.bind_installer_process_transaction(
                active.preparation
            ) as capability:

                reserve_process_start(
                    active.root, "a" * 32
                )

                assert binding.verify_installer_process_binding(
                    active.preparation, capability
                ) == (active.root, active.owner)

                with pytest.raises(
                    SharedRuntimeReservationError
                ):
                    active.owner.verify(active.root)

        assert active.key not in binding._bindings

        # The binding must not remove unresolved evidence.
        assert set(active.root.iterdir()) > before

    finally:
        # Cleanup of synthetic test evidence only.
        # No production journal is accessed.
        for path in set(active.root.iterdir()) - before:
            assert path.is_file()
            assert not path.is_symlink()
            path.unlink()

    active.owner.verify(active.root)


@pytest.fixture
def journal_cleanup(active):
    """Remove synthetic evidence only from the temporary runtime."""

    before = set(active.root.iterdir())

    yield

    for path in set(active.root.iterdir()) - before:
        assert path.parent == active.root
        assert path.is_file()
        assert not path.is_symlink()
        path.unlink()

    active.owner.verify(active.root)


def test_token_binding_success(active, journal_cleanup):
    from app.core.process_reservation import load_reservation

    with pytest.raises(SharedRuntimeReservationError):
        with binding.bind_installer_process_transaction(
            active.preparation
        ) as capability:

            reservation = binding.reserve_installer_process_journal(
                active.preparation, capability, "a" * 32
            )

            assert reservation.build_id == "a" * 32
            assert len(reservation.token) == 64

            assert load_reservation(
                active.root, reservation.build_id
            ) == reservation

            assert binding.verify_installer_process_journal(
                active.preparation, capability, reservation
            ) == (active.root, active.owner)

            assert binding._journal_bindings[
                capability
            ] is reservation

    assert not binding._journal_bindings


@pytest.mark.parametrize("build_id", ["a" * 32, "b" * 32])
def test_token_binding_duplicate(
    active, journal_cleanup, build_id
):
    with pytest.raises(SharedRuntimeReservationError):
        with binding.bind_installer_process_transaction(
            active.preparation
        ) as capability:

            reservation = binding.reserve_installer_process_journal(
                active.preparation, capability, "a" * 32
            )

            before = {
                p.name: p.read_bytes()
                for p in active.root.iterdir()
            }

            with pytest.raises(
                binding.InstallerProcessBindingError,
                match="Installer process journal already assigned",
            ):
                binding.reserve_installer_process_journal(
                    active.preparation, capability, build_id
                )

            assert binding.verify_installer_process_journal(
                active.preparation, capability, reservation
            ) == (active.root, active.owner)

            assert {
                p.name: p.read_bytes()
                for p in active.root.iterdir()
            } == before


@pytest.mark.parametrize(
    "kind",
    ["copy", "token", "build_id", "none", "object"],
)
def test_token_binding_foreign_reservation(
    active, journal_cleanup, kind
):
    from dataclasses import replace

    with pytest.raises(SharedRuntimeReservationError):
        with binding.bind_installer_process_transaction(
            active.preparation
        ) as capability:

            reservation = binding.reserve_installer_process_journal(
                active.preparation, capability, "a" * 32
            )

            candidates = {
                "copy": replace(reservation),
                "token": replace(
                    reservation, token="b" * 64
                ),
                "build_id": replace(
                    reservation, build_id="b" * 32
                ),
                "none": None,
                "object": object(),
            }

            with pytest.raises(
                binding.InstallerProcessBindingError,
                match="Original installer process journal required",
            ):
                binding.verify_installer_process_journal(
                    active.preparation,
                    capability,
                    candidates[kind],
                )

            assert binding.verify_installer_process_journal(
                active.preparation, capability, reservation
            ) == (active.root, active.owner)


@pytest.mark.parametrize("field", ["token", "owner_pid"])
def test_token_binding_disk_evidence_changed(
    active, journal_cleanup, field
):
    import json
    from app.core.process_reservation import reservation_name

    with pytest.raises(SharedRuntimeReservationError):
        with binding.bind_installer_process_transaction(
            active.preparation
        ) as capability:

            reservation = binding.reserve_installer_process_journal(
                active.preparation, capability, "a" * 32
            )

            path = active.root / reservation_name(
                reservation.build_id
            )

            original = path.read_bytes()
            changed = json.loads(original)

            if field == "token":
                changed[field] = (
                    "b" * 64
                    if reservation.token != "b" * 64
                    else "c" * 64
                )
            else:
                changed[field] += 1

            path.write_text(json.dumps(changed) + "\n")

            try:
                with pytest.raises(
                    binding.InstallerProcessBindingError,
                    match="Installer process journal evidence changed",
                ):
                    binding.verify_installer_process_journal(
                        active.preparation,
                        capability,
                        reservation,
                    )

                assert json.loads(
                    path.read_bytes()
                ) == changed

            finally:
                path.write_bytes(original)


def test_token_binding_missing_journal(
    active, journal_cleanup
):
    from app.core.process_reservation import reservation_name

    with pytest.raises(SharedRuntimeReservationError):
        with binding.bind_installer_process_transaction(
            active.preparation
        ) as capability:

            reservation = binding.reserve_installer_process_journal(
                active.preparation, capability, "a" * 32
            )

            path = active.root / reservation_name(
                reservation.build_id
            )

            original = path.read_bytes()
            path.unlink()

            try:
                with pytest.raises(
                    binding.InstallerProcessBindingError,
                    match="Installer process journal evidence changed",
                ):
                    binding.verify_installer_process_journal(
                        active.preparation,
                        capability,
                        reservation,
                    )

                assert not path.exists()

            finally:
                path.write_bytes(original)
                path.chmod(0o600)


def test_token_binding_unassigned(active):
    with binding.bind_installer_process_transaction(
        active.preparation
    ) as capability:

        with pytest.raises(
            binding.InstallerProcessBindingError,
            match="Original installer process journal required",
        ):
            binding.verify_installer_process_journal(
                active.preparation, capability, object()
            )


def test_token_binding_expired(
    active, journal_cleanup
):
    with pytest.raises(SharedRuntimeReservationError):
        with binding.bind_installer_process_transaction(
            active.preparation
        ) as capability:

            reservation = binding.reserve_installer_process_journal(
                active.preparation, capability, "a" * 32
            )

    with pytest.raises(
        binding.InstallerProcessBindingError,
        match="Original active process binding required",
    ):
        binding.verify_installer_process_journal(
            active.preparation, capability, reservation
        )

    assert not binding._journal_bindings


@pytest.mark.parametrize("persist_first", [False, True])
def test_token_binding_interrupted_reservation(
    active, journal_cleanup, monkeypatch, persist_first
):
    from app.core import process_reservation

    original = process_reservation.reserve_process_start
    calls = []

    def interrupted(root, build_id):
        calls.append((root, build_id))

        if persist_first:
            original(root, build_id)

        raise OSError("simulated reservation interruption")

    before = set(active.root.iterdir())

    with pytest.raises(
        OSError, match="simulated reservation interruption"
    ):
        with binding.bind_installer_process_transaction(
            active.preparation
        ) as capability:

            with monkeypatch.context() as patch:
                patch.setattr(
                    process_reservation,
                    "reserve_process_start",
                    interrupted,
                )

                try:
                    binding.reserve_installer_process_journal(
                        active.preparation,
                        capability,
                        "a" * 32,
                    )
                except OSError:
                    assert capability in binding._journal_bindings

                    assert binding._journal_bindings[
                        capability
                    ] is None

                    with pytest.raises(
                        binding.InstallerProcessBindingError,
                        match="Installer process journal already assigned",
                    ):
                        binding.reserve_installer_process_journal(
                            active.preparation,
                            capability,
                            "b" * 32,
                        )

                    assert len(calls) == 1

                    if persist_first:
                        assert set(active.root.iterdir()) > before
                    else:
                        assert set(active.root.iterdir()) == before

                    raise

    assert not binding._journal_bindings

    if persist_first:
        assert set(active.root.iterdir()) > before


def test_token_binding_read_failure(
    active, journal_cleanup, monkeypatch
):
    from app.core import process_reservation

    with pytest.raises(SharedRuntimeReservationError):
        with binding.bind_installer_process_transaction(
            active.preparation
        ) as capability:

            reservation = binding.reserve_installer_process_journal(
                active.preparation, capability, "a" * 32
            )

            before = {
                p.name: p.read_bytes()
                for p in active.root.iterdir()
            }

            def unavailable(*args):
                raise OSError("simulated read failure")

            with monkeypatch.context() as patch:
                patch.setattr(
                    process_reservation,
                    "load_reservation",
                    unavailable,
                )

                with pytest.raises(
                    OSError, match="simulated read failure"
                ):
                    binding.verify_installer_process_journal(
                        active.preparation,
                        capability,
                        reservation,
                    )

            assert {
                p.name: p.read_bytes()
                for p in active.root.iterdir()
            } == before

            binding.verify_installer_process_journal(
                active.preparation, capability, reservation
            )


@pytest.fixture
def completed_installer_journal(active, journal_cleanup):
    """Persistent synthetic completion under the original binding."""

    import json
    from dataclasses import asdict
    from app.core.process_registration import (
        ProcessRegistration,
        registration_name,
    )
    from app.core.process_completion_record import (
        persist_completion,
    )
    from app.core.process_supervisor_persistence import (
        PersistedSupervisor,
    )

    def create(capability, code=0):
        reservation = binding.reserve_installer_process_journal(
            active.preparation, capability, "a" * 32
        )

        pid = (
            123456
            if reservation.owner_pid != 123456
            else 123457
        )

        registration = ProcessRegistration(
            schema=1,
            build_id=reservation.build_id,
            token=reservation.token,
            pid=pid,
            process_group=pid,
            session_id=pid,
            start_ticks=reservation.owner_start_ticks + 1,
            boot_id=reservation.boot_id,
            pid_namespace=reservation.pid_namespace,
            status="registered",
        )

        path = active.root / registration_name(
            reservation.build_id
        )

        path.write_text(json.dumps(asdict(registration)))
        path.chmod(0o600)

        completion = persist_completion(
            active.root,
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

        return reservation, persisted

    return create


def _release_snapshot(root):
    return {
        path.name: path.read_bytes()
        for path in root.iterdir()
    }


def test_release_prerequisites_success(
    active, completed_installer_journal
):
    from installer.process_release_guard import (
        verify_installer_release_prerequisites,
    )

    with pytest.raises(SharedRuntimeReservationError):
        with binding.bind_installer_process_transaction(
            active.preparation
        ) as capability:

            reservation, persisted = (
                completed_installer_journal(capability)
            )

            before = _release_snapshot(active.root)

            assert verify_installer_release_prerequisites(
                active.preparation,
                capability,
                reservation,
                persisted,
            ) == persisted.completion

            assert _release_snapshot(active.root) == before

            with pytest.raises(SharedRuntimeReservationError):
                active.owner.verify(active.root)


@pytest.mark.parametrize("code", [1, 7, -9, -15])
def test_release_prerequisites_failed_process(
    active, completed_installer_journal, code
):
    from installer.process_release_guard import (
        verify_installer_release_prerequisites,
    )
    from installer.process_completion_guard import (
        InstallerProcessCompletionError,
    )

    with pytest.raises(SharedRuntimeReservationError):
        with binding.bind_installer_process_transaction(
            active.preparation
        ) as capability:

            reservation, persisted = (
                completed_installer_journal(capability, code)
            )

            before = _release_snapshot(active.root)

            with pytest.raises(InstallerProcessCompletionError):
                verify_installer_release_prerequisites(
                    active.preparation,
                    capability,
                    reservation,
                    persisted,
                )

            assert _release_snapshot(active.root) == before


@pytest.mark.parametrize(
    "kind",
    ["preparation", "capability", "reservation", "token"],
)
def test_release_prerequisites_foreign_binding(
    active, completed_installer_journal, kind
):
    from dataclasses import replace
    from installer.process_release_guard import (
        verify_installer_release_prerequisites,
    )

    with pytest.raises(SharedRuntimeReservationError):
        with binding.bind_installer_process_transaction(
            active.preparation
        ) as capability:

            reservation, persisted = (
                completed_installer_journal(capability)
            )

            before = _release_snapshot(active.root)

            args = [
                active.preparation,
                capability,
                reservation,
                persisted,
            ]

            if kind == "preparation":
                args[0] = object()
            elif kind == "capability":
                args[1] = binding.InstallerProcessBinding()
            elif kind == "reservation":
                args[2] = replace(reservation)
            else:
                args[2] = replace(
                    reservation, token="b" * 64
                )

            with pytest.raises(
                binding.InstallerProcessBindingError
            ):
                verify_installer_release_prerequisites(*args)

            assert _release_snapshot(active.root) == before


@pytest.mark.parametrize(
    "kind", ["reservation", "registration", "completion"]
)
def test_release_prerequisites_missing_evidence(
    active, completed_installer_journal, kind
):
    from app.core.process_reservation import reservation_name
    from app.core.process_registration import registration_name
    from app.core.process_completion_record import completion_name

    from installer.process_release_guard import (
        verify_installer_release_prerequisites,
    )
    from installer.process_completion_guard import (
        InstallerProcessCompletionError,
    )

    names = {
        "reservation": reservation_name,
        "registration": registration_name,
        "completion": completion_name,
    }

    with pytest.raises(SharedRuntimeReservationError):
        with binding.bind_installer_process_transaction(
            active.preparation
        ) as capability:

            reservation, persisted = (
                completed_installer_journal(capability)
            )

            path = active.root / names[kind](
                reservation.build_id
            )

            original = path.read_bytes()
            path.unlink()

            before = _release_snapshot(active.root)

            try:
                with pytest.raises((
                    binding.InstallerProcessBindingError,
                    InstallerProcessCompletionError,
                )):
                    verify_installer_release_prerequisites(
                        active.preparation,
                        capability,
                        reservation,
                        persisted,
                    )

                assert _release_snapshot(active.root) == before
                assert not path.exists()

            finally:
                path.write_bytes(original)
                path.chmod(0o600)


@pytest.mark.parametrize(
    "call_number,kind",
    [
        (2, "root"),
        (2, "owner"),
        (3, "root"),
        (3, "owner"),
    ],
)
def test_release_prerequisites_ownership_changed(
    active,
    completed_installer_journal,
    monkeypatch,
    call_number,
    kind,
):
    from installer import process_release_guard as guard

    original = guard.verify_installer_process_journal
    calls = []

    with pytest.raises(SharedRuntimeReservationError):
        with binding.bind_installer_process_transaction(
            active.preparation
        ) as capability:

            reservation, persisted = (
                completed_installer_journal(capability)
            )

            before = _release_snapshot(active.root)

            def changed(*args):
                root, owner = original(*args)
                calls.append((root, owner))

                if len(calls) == call_number:
                    if kind == "root":
                        return root.parent, owner

                    return root, object()

                return root, owner

            monkeypatch.setattr(
                guard,
                "verify_installer_process_journal",
                changed,
            )

            with pytest.raises(
                guard.InstallerProcessReleaseError,
                match="Installer release ownership changed",
            ):
                guard.verify_installer_release_prerequisites(
                    active.preparation,
                    capability,
                    reservation,
                    persisted,
                )

            assert len(calls) == call_number
            assert _release_snapshot(active.root) == before


def test_release_prerequisites_completion_changed(
    active, completed_installer_journal, monkeypatch
):
    from dataclasses import replace
    from installer import process_release_guard as guard

    original = guard.verify_installer_process_completion
    calls = []

    with pytest.raises(SharedRuntimeReservationError):
        with binding.bind_installer_process_transaction(
            active.preparation
        ) as capability:

            reservation, persisted = (
                completed_installer_journal(capability)
            )

            before = _release_snapshot(active.root)

            def changed(*args):
                result = original(*args)
                calls.append(result)

                if len(calls) == 2:
                    return replace(result, returncode=1)

                return result

            monkeypatch.setattr(
                guard,
                "verify_installer_process_completion",
                changed,
            )

            with pytest.raises(
                guard.InstallerProcessReleaseError,
                match="Installer release completion changed",
            ):
                guard.verify_installer_release_prerequisites(
                    active.preparation,
                    capability,
                    reservation,
                    persisted,
                )

            assert len(calls) == 2
            assert _release_snapshot(active.root) == before


@pytest.mark.parametrize("failure_step", [1, 2, 3, 4, 5])
def test_release_prerequisites_interrupted(
    active,
    completed_installer_journal,
    monkeypatch,
    failure_step,
):
    from installer import process_release_guard as guard

    journal_check = guard.verify_installer_process_journal
    completion_check = guard.verify_installer_process_completion

    calls = []

    def wrap(name, original):
        def checked(*args):
            calls.append(name)

            if len(calls) == failure_step:
                raise OSError("simulated verification interruption")

            return original(*args)

        return checked

    with pytest.raises(SharedRuntimeReservationError):
        with binding.bind_installer_process_transaction(
            active.preparation
        ) as capability:

            reservation, persisted = (
                completed_installer_journal(capability)
            )

            before = _release_snapshot(active.root)

            monkeypatch.setattr(
                guard,
                "verify_installer_process_journal",
                wrap("journal", journal_check),
            )

            monkeypatch.setattr(
                guard,
                "verify_installer_process_completion",
                wrap("completion", completion_check),
            )

            with pytest.raises(
                OSError,
                match="simulated verification interruption",
            ):
                guard.verify_installer_release_prerequisites(
                    active.preparation,
                    capability,
                    reservation,
                    persisted,
                )

            expected = [
                "journal",
                "completion",
                "journal",
                "completion",
                "journal",
            ]

            assert calls == expected[:failure_step]
            assert _release_snapshot(active.root) == before


def _bound_archive_records(root, build_id):
    import os

    from app.core.process_archive import _collect_evidence
    from app.core.process_reservation import open_root

    directory = open_root(root)

    try:
        return _collect_evidence(directory, build_id)
    finally:
        os.close(directory)


def test_bound_archive_success(
    active, completed_installer_journal
):
    import json
    from dataclasses import asdict

    from app.core.process_archive import (
        archive_completed_process,
        archive_name,
    )

    with pytest.raises(SharedRuntimeReservationError):
        with binding.bind_installer_process_transaction(
            active.preparation
        ) as capability:

            reservation, persisted = (
                completed_installer_journal(capability)
            )

            records = _bound_archive_records(
                active.root, reservation.build_id
            )

            assert records[0] == reservation
            assert records[2] == persisted.completion

            before = _release_snapshot(active.root)

            name = archive_completed_process(
                active.root,
                reservation.build_id,
                expected_records=records,
            )

            assert name == archive_name(
                reservation.build_id,
                reservation.token,
            )

            after = _release_snapshot(active.root)

            assert set(after) == set(before) | {name}

            for key, value in before.items():
                assert after[key] == value

            content = json.loads(after[name])

            assert content["reservation"] == asdict(records[0])
            assert content["registration"] == asdict(records[1])
            assert content["completion"] == asdict(records[2])
            assert content["descendants_verified"] is False

            assert archive_completed_process(
                active.root,
                reservation.build_id,
                expected_records=records,
            ) == name

            assert _release_snapshot(active.root) == after


def test_bound_release_success(
    active, completed_installer_journal
):
    import json
    from dataclasses import asdict

    from app.core.process_release import (
        release_completed_process,
    )

    from app.core.process_reservation import reservation_name
    from app.core.process_registration import registration_name
    from app.core.process_completion_record import completion_name

    from installer.process_release_guard import (
        verify_installer_release_prerequisites,
    )

    with binding.bind_installer_process_transaction(
        active.preparation
    ) as capability:

        reservation, persisted = (
            completed_installer_journal(capability)
        )

        completion = verify_installer_release_prerequisites(
            active.preparation,
            capability,
            reservation,
            persisted,
        )

        records = _bound_archive_records(
            active.root, reservation.build_id
        )

        assert records[0] == reservation
        assert records[2] == completion

        before = _release_snapshot(active.root)

        name = release_completed_process(
            active.root,
            reservation.build_id,
            expected_records=records,
        )

        removed = {
            reservation_name(reservation.build_id),
            registration_name(reservation.build_id),
            completion_name(reservation.build_id),
        }

        after = _release_snapshot(active.root)

        assert set(after) == (set(before) - removed) | {name}

        for key in set(before) - removed:
            assert after[key] == before[key]

        content = json.loads(after[name])

        assert content["reservation"] == asdict(records[0])
        assert content["registration"] == asdict(records[1])
        assert content["completion"] == asdict(records[2])

        active.owner.verify(active.root)


@pytest.mark.parametrize("operation", ["archive", "release"])
@pytest.mark.parametrize(
    "kind",
    [
        "reservation",
        "registration",
        "completion",
        "list",
        "empty",
        "short",
        "long",
        "object",
    ],
)
def test_bound_archive_rejects_foreign_evidence(
    active,
    completed_installer_journal,
    operation,
    kind,
):
    from dataclasses import replace

    from app.core.process_archive import (
        archive_completed_process,
        ProcessArchiveError,
    )

    from app.core.process_release import (
        release_completed_process,
        ProcessReleaseError,
    )

    functions = {
        "archive": (
            archive_completed_process,
            ProcessArchiveError,
        ),
        "release": (
            release_completed_process,
            ProcessReleaseError,
        ),
    }

    function, error = functions[operation]

    with pytest.raises(SharedRuntimeReservationError):
        with binding.bind_installer_process_transaction(
            active.preparation
        ) as capability:

            reservation, persisted = (
                completed_installer_journal(capability)
            )

            records = _bound_archive_records(
                active.root, reservation.build_id
            )

            candidates = {
                "reservation": (
                    replace(
                        records[0],
                        owner_pid=records[0].owner_pid + 1,
                    ),
                    records[1],
                    records[2],
                ),
                "registration": (
                    records[0],
                    replace(
                        records[1],
                        start_ticks=records[1].start_ticks + 1,
                    ),
                    records[2],
                ),
                "completion": (
                    records[0],
                    records[1],
                    replace(records[2], returncode=1),
                ),
                "list": list(records),
                "empty": (),
                "short": records[:2],
                "long": records + (object(),),
                "object": object(),
            }

            before = _release_snapshot(active.root)

            with pytest.raises(
                error,
                match="Bound .* evidence mismatch",
            ):
                function(
                    active.root,
                    reservation.build_id,
                    expected_records=candidates[kind],
                )

            assert _release_snapshot(active.root) == before


def test_bound_release_forwards_original_evidence(
    active,
    completed_installer_journal,
    monkeypatch,
):
    from app.core import process_release as release

    original = release.archive_completed_process
    calls = []

    with binding.bind_installer_process_transaction(
        active.preparation
    ) as capability:

        reservation, persisted = (
            completed_installer_journal(capability)
        )

        records = _bound_archive_records(
            active.root, reservation.build_id
        )

        def checked(root, build_id, *, expected_records=None):
            assert root == active.root
            assert build_id == reservation.build_id
            assert expected_records is records

            calls.append(expected_records)

            return original(
                root,
                build_id,
                expected_records=expected_records,
            )

        monkeypatch.setattr(
            release,
            "archive_completed_process",
            checked,
        )

        release.release_completed_process(
            active.root,
            reservation.build_id,
            expected_records=records,
        )

        assert len(calls) == 1
        assert calls[0] is records

        active.owner.verify(active.root)


def test_bound_release_archive_interruption(
    active,
    completed_installer_journal,
    monkeypatch,
):
    from app.core import process_release as release

    calls = []

    with pytest.raises(SharedRuntimeReservationError):
        with binding.bind_installer_process_transaction(
            active.preparation
        ) as capability:

            reservation, persisted = (
                completed_installer_journal(capability)
            )

            records = _bound_archive_records(
                active.root, reservation.build_id
            )

            before = _release_snapshot(active.root)

            def interrupted(
                root, build_id, *, expected_records=None
            ):
                assert expected_records is records

                calls.append(expected_records)

                raise OSError(
                    "simulated archive interruption"
                )

            monkeypatch.setattr(
                release,
                "archive_completed_process",
                interrupted,
            )

            with pytest.raises(release.ProcessReleaseError):
                release.release_completed_process(
                    active.root,
                    reservation.build_id,
                    expected_records=records,
                )

            assert len(calls) == 1
            assert _release_snapshot(active.root) == before


@pytest.mark.parametrize("failure_index", [0, 1, 2])
def test_bound_release_unlink_interruption(
    active,
    completed_installer_journal,
    monkeypatch,
    failure_index,
):
    import json
    from dataclasses import asdict

    from app.core import process_release as release
    from app.core.process_archive import archive_name
    from app.core.process_reservation import reservation_name
    from app.core.process_registration import registration_name
    from app.core.process_completion_record import completion_name

    with pytest.raises(SharedRuntimeReservationError):
        with binding.bind_installer_process_transaction(
            active.preparation
        ) as capability:

            reservation, persisted = (
                completed_installer_journal(capability)
            )

            records = _bound_archive_records(
                active.root, reservation.build_id
            )

            names = (
                completion_name(reservation.build_id),
                registration_name(reservation.build_id),
                reservation_name(reservation.build_id),
            )

            before = _release_snapshot(active.root)

            original_unlink = release.os.unlink
            calls = []

            def interrupted(path, *args, **kwargs):
                if path in names:
                    calls.append(path)

                    if len(calls) == failure_index + 1:
                        raise OSError(
                            "simulated unlink interruption"
                        )

                return original_unlink(
                    path, *args, **kwargs
                )

            with monkeypatch.context() as patch:
                patch.setattr(
                    release.os,
                    "unlink",
                    interrupted,
                )

                with pytest.raises(release.ProcessReleaseError):
                    release.release_completed_process(
                        active.root,
                        reservation.build_id,
                        expected_records=records,
                    )

            assert calls == list(
                names[:failure_index + 1]
            )

            name = archive_name(
                reservation.build_id,
                reservation.token,
            )

            after = _release_snapshot(active.root)

            assert set(after) == (
                set(before) - set(names[:failure_index])
            ) | {name}

            for key in set(before) - set(names[:failure_index]):
                assert after[key] == before[key]

            content = json.loads(after[name])

            assert content["reservation"] == asdict(records[0])
            assert content["registration"] == asdict(records[1])
            assert content["completion"] == asdict(records[2])

            with pytest.raises(SharedRuntimeReservationError):
                active.owner.verify(active.root)


@pytest.fixture
def registered_installer_supervisor(active, journal_cleanup):
    import json
    from dataclasses import asdict

    from app.core.process_registration import (
        ProcessRegistration,
        registration_name,
    )

    from app.core.process_supervisor_start import (
        ProtectedSupervisorStart,
    )

    def create(capability):
        reservation = binding.reserve_installer_process_journal(
            active.preparation, capability, "a" * 32
        )

        pid = (
            123456
            if reservation.owner_pid != 123456
            else 123457
        )

        registration = ProcessRegistration(
            schema=1,
            build_id=reservation.build_id,
            token=reservation.token,
            pid=pid,
            process_group=pid,
            session_id=pid,
            start_ticks=reservation.owner_start_ticks + 1,
            boot_id=reservation.boot_id,
            pid_namespace=reservation.pid_namespace,
            status="registered",
        )

        path = active.root / registration_name(
            reservation.build_id
        )

        path.write_text(json.dumps(asdict(registration)))
        path.chmod(0o600)

        supervisor = ProtectedSupervisorStart()

        supervisor._state = "registered"

        supervisor.registered = SimpleNamespace(
            registration=registration,
        )

        supervisor.process = SimpleNamespace(
            pid=pid,
            returncode=None,
        )

        supervisor.handle = SimpleNamespace(
            closed=False,
        )

        return reservation, supervisor, registration

    return create


def test_installer_supervisor_registration_success(
    active, registered_installer_supervisor
):
    from installer.process_supervisor_guard import (
        verify_installer_supervisor_registration,
    )

    with pytest.raises(SharedRuntimeReservationError):
        with binding.bind_installer_process_transaction(
            active.preparation
        ) as capability:

            reservation, supervisor, registration = (
                registered_installer_supervisor(capability)
            )

            before = _release_snapshot(active.root)

            result = verify_installer_supervisor_registration(
                active.preparation,
                capability,
                reservation,
                supervisor,
            )

            assert result is registration
            assert supervisor.state == "registered"
            assert _release_snapshot(active.root) == before


@pytest.mark.parametrize(
    "kind",
    [
        "foreign_supervisor",
        "new",
        "released",
        "completed",
        "failed",
        "closed",
        "missing_registration",
        "missing_process",
        "missing_handle",
        "closed_handle",
        "exited_process",
        "wrong_pid",
        "boolean_pid",
        "wrong_token",
        "wrong_build_id",
        "invalid_registration_pid",
        "changed_start_ticks",
    ],
)
def test_installer_supervisor_registration_rejected(
    active, registered_installer_supervisor, kind
):
    from dataclasses import replace

    from installer.process_supervisor_guard import (
        verify_installer_supervisor_registration,
        InstallerSupervisorGuardError,
    )

    with pytest.raises(SharedRuntimeReservationError):
        with binding.bind_installer_process_transaction(
            active.preparation
        ) as capability:

            reservation, supervisor, registration = (
                registered_installer_supervisor(capability)
            )

            if kind == "foreign_supervisor":
                supervisor = SimpleNamespace()

            elif kind in {
                "new", "released", "completed",
                "failed", "closed",
            }:
                supervisor._state = kind

            elif kind == "missing_registration":
                supervisor.registered = None

            elif kind == "missing_process":
                supervisor.process = None

            elif kind == "missing_handle":
                supervisor.handle = None

            elif kind == "closed_handle":
                supervisor.handle.closed = True

            elif kind == "exited_process":
                supervisor.process.returncode = 0

            elif kind == "wrong_pid":
                supervisor.process.pid += 1

            elif kind == "boolean_pid":
                supervisor.process.pid = True

            elif kind == "wrong_token":
                supervisor.registered.registration = replace(
                    registration, token="b" * 64
                )

            elif kind == "wrong_build_id":
                supervisor.registered.registration = replace(
                    registration, build_id="b" * 32
                )

            elif kind == "invalid_registration_pid":
                supervisor.registered.registration = replace(
                    registration, pid=0
                )

            elif kind == "changed_start_ticks":
                supervisor.registered.registration = replace(
                    registration,
                    start_ticks=registration.start_ticks + 1,
                )

            before = _release_snapshot(active.root)

            with pytest.raises(InstallerSupervisorGuardError):
                verify_installer_supervisor_registration(
                    active.preparation,
                    capability,
                    reservation,
                    supervisor,
                )

            assert _release_snapshot(active.root) == before


@pytest.mark.parametrize(
    "kind",
    [
        "root",
        "owner",
        "state",
        "registered",
        "registration",
        "process",
        "handle",
        "handle_closed",
        "returncode",
        "pid",
    ],
)
def test_installer_supervisor_registration_changed(
    active,
    registered_installer_supervisor,
    monkeypatch,
    kind,
):
    from dataclasses import replace

    from installer import process_supervisor_guard as guard

    original = guard.verify_installer_process_journal
    calls = []

    with pytest.raises(SharedRuntimeReservationError):
        with binding.bind_installer_process_transaction(
            active.preparation
        ) as capability:

            reservation, supervisor, registration = (
                registered_installer_supervisor(capability)
            )

            before = _release_snapshot(active.root)

            def changed(*args):
                root, owner = original(*args)
                calls.append((root, owner))

                if len(calls) == 2:

                    if kind == "root":
                        return root.parent, owner

                    if kind == "owner":
                        return root, object()

                    if kind == "state":
                        supervisor._state = "released"

                    elif kind == "registered":
                        supervisor.registered = SimpleNamespace(
                            registration=registration
                        )

                    elif kind == "registration":
                        supervisor.registered.registration = (
                            replace(registration)
                        )

                    elif kind == "process":
                        supervisor.process = SimpleNamespace(
                            pid=registration.pid,
                            returncode=None,
                        )

                    elif kind == "handle":
                        supervisor.handle = SimpleNamespace(
                            closed=False
                        )

                    elif kind == "handle_closed":
                        supervisor.handle.closed = True

                    elif kind == "returncode":
                        supervisor.process.returncode = 0

                    elif kind == "pid":
                        supervisor.process.pid += 1

                return root, owner

            monkeypatch.setattr(
                guard,
                "verify_installer_process_journal",
                changed,
            )

            with pytest.raises(
                guard.InstallerSupervisorGuardError,
                match="Supervisor registration changed",
            ):
                guard.verify_installer_supervisor_registration(
                    active.preparation,
                    capability,
                    reservation,
                    supervisor,
                )

            assert len(calls) == 2
            assert _release_snapshot(active.root) == before


@pytest.mark.parametrize("call_number", [1, 2])
def test_installer_supervisor_persistent_registration_changed(
    active,
    registered_installer_supervisor,
    monkeypatch,
    call_number,
):
    from dataclasses import replace
    from installer import process_supervisor_guard as guard

    original = guard.load_registration
    calls = []

    with pytest.raises(SharedRuntimeReservationError):
        with binding.bind_installer_process_transaction(
            active.preparation
        ) as capability:

            reservation, supervisor, registration = (
                registered_installer_supervisor(capability)
            )

            before = _release_snapshot(active.root)

            def changed(*args):
                result = original(*args)
                calls.append(result)

                if len(calls) == call_number:
                    return replace(
                        result,
                        start_ticks=result.start_ticks + 1,
                    )

                return result

            monkeypatch.setattr(
                guard, "load_registration", changed
            )

            with pytest.raises(
                guard.InstallerSupervisorGuardError,
                match="Persistent .*registration",
            ):
                guard.verify_installer_supervisor_registration(
                    active.preparation,
                    capability,
                    reservation,
                    supervisor,
                )

            assert len(calls) == call_number
            assert _release_snapshot(active.root) == before


@pytest.mark.parametrize(
    "kind",
    ["preparation", "capability", "reservation"],
)
def test_installer_supervisor_foreign_binding(
    active, registered_installer_supervisor, kind
):
    from dataclasses import replace

    from installer.process_supervisor_guard import (
        verify_installer_supervisor_registration,
        InstallerSupervisorGuardError,
    )

    with pytest.raises(SharedRuntimeReservationError):
        with binding.bind_installer_process_transaction(
            active.preparation
        ) as capability:

            reservation, supervisor, registration = (
                registered_installer_supervisor(capability)
            )

            before = _release_snapshot(active.root)

            args = [
                active.preparation,
                capability,
                reservation,
                supervisor,
            ]

            if kind == "preparation":
                args[0] = object()

            elif kind == "capability":
                args[1] = binding.InstallerProcessBinding()

            elif kind == "reservation":
                args[2] = replace(reservation)

            with pytest.raises(InstallerSupervisorGuardError):
                verify_installer_supervisor_registration(*args)

            assert _release_snapshot(active.root) == before
