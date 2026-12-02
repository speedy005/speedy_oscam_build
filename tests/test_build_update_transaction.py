"""Exclusive update preparation transaction regression."""

from dataclasses import replace
from pathlib import Path

import pytest

from app.core.instance_lock import runtime_instance_lock

from installer.installation_transaction import (
    preparation_transaction,
)

from updater.update_transaction import (
    UpdateTransactionError,
    inspect_update_transaction,
    prepare_update_transaction,
    require_update_execution,
)


@pytest.fixture
def roots(tmp_path):
    paths = tuple(
        tmp_path / name
        for name in (
            "speedy_oscam_build",
            "runtime",
            "control",
        )
    )

    for path in paths:
        path.mkdir(mode=0o700)

    (paths[0] / "VERSION").write_bytes(b"1.0.0\n")
    (paths[1] / "settings.json").write_bytes(b"{}\n")

    # Initialize the lock only inside the pytest runtime.
    with runtime_instance_lock(paths[1], create=True):
        pass

    return paths


def prepare(roots):
    return prepare_update_transaction(
        *roots,
        confirmed=True,
    )


def test_initial_status(roots):
    assert inspect_update_transaction(roots[2]) is None


def test_success(roots):
    with prepare(roots) as evidence:
        state = inspect_update_transaction(roots[2])

        assert state.operation == "update"
        assert state.state == "preflight_verified"
        assert state.transaction_id == evidence.transaction_id
        assert state.revision == 1

        assert evidence.preparation_only is True
        assert evidence.runtime_idle_verified is True

        for field in (
            "backup_verified",
            "rollback_verified",
            "release_authentication_verified",
            "network_performed",
            "download_performed",
            "update_authorized",
            "update_performed",
            "production_authorized",
        ):
            assert getattr(evidence, field) is False

    final = inspect_update_transaction(roots[2])

    assert final.state == "preparation_complete"
    assert final.revision == 2
    assert final.transaction_id == evidence.transaction_id

    assert (
        roots[0] / "VERSION"
    ).read_bytes() == b"1.0.0\n"

    assert (
        roots[1] / "settings.json"
    ).read_bytes() == b"{}\n"


@pytest.mark.parametrize(
    "confirmed", [False, None, 1, "yes"]
)
def test_confirmation(roots, confirmed):
    with pytest.raises(UpdateTransactionError):
        with prepare_update_transaction(
            *roots, confirmed=confirmed
        ):
            pytest.fail("Unexpected transaction")

    assert inspect_update_transaction(roots[2]) is None


def test_parallel_update_blocked(roots):
    with prepare(roots):
        before = inspect_update_transaction(roots[2])

        with pytest.raises(UpdateTransactionError):
            with prepare(roots):
                pytest.fail("Parallel update accepted")

        assert inspect_update_transaction(
            roots[2]
        ) == before


def test_existing_runtime_lock_blocks_update(roots):
    with runtime_instance_lock(roots[1], create=False):
        with pytest.raises(UpdateTransactionError):
            with prepare(roots):
                pytest.fail("Busy runtime accepted")

    assert inspect_update_transaction(
        roots[2]
    ).state == "aborted"


def test_runtime_locked_during_preparation(roots):
    with prepare(roots):
        with pytest.raises(Exception):
            with runtime_instance_lock(
                roots[1], create=False
            ):
                pytest.fail("Runtime lock acquired")


def test_other_transaction_blocks_update(roots):
    with preparation_transaction(
        roots[2], "install"
    ):
        with pytest.raises(UpdateTransactionError):
            with prepare(roots):
                pytest.fail("Concurrent installation accepted")


def test_abort_on_exception(roots):
    with pytest.raises(UpdateTransactionError):
        with prepare(roots):
            raise RuntimeError("Injected failure")

    state = inspect_update_transaction(roots[2])

    assert state.state == "aborted"
    assert state.revision == 2


def test_retry_after_abort(roots):
    with pytest.raises(UpdateTransactionError):
        with prepare(roots):
            raise RuntimeError("Injected failure")

    previous = inspect_update_transaction(roots[2])

    with prepare(roots) as evidence:
        assert evidence.transaction_id != (
            previous.transaction_id
        )

    assert inspect_update_transaction(
        roots[2]
    ).state == "preparation_complete"


@pytest.mark.parametrize("index", [0, 1, 2])
def test_missing_directory(roots, index):
    invalid = list(roots)
    invalid[index] = roots[index] / "missing"

    with pytest.raises(UpdateTransactionError):
        with prepare(invalid):
            pytest.fail("Missing directory accepted")


@pytest.mark.parametrize("index", [1, 2])
def test_nonprivate_directory(roots, index):
    roots[index].chmod(0o755)

    with pytest.raises(UpdateTransactionError):
        with prepare(roots):
            pytest.fail("Nonprivate directory accepted")


@pytest.mark.parametrize(
    "pair", [(0, 1), (0, 2), (1, 2)]
)
def test_overlapping_directories(roots, pair):
    invalid = list(roots)
    invalid[pair[1]] = invalid[pair[0]]

    with pytest.raises(UpdateTransactionError):
        with prepare(invalid):
            pytest.fail("Overlapping directories accepted")


def test_relative_directory(roots):
    with pytest.raises(UpdateTransactionError):
        with prepare(
            (Path("speedy_oscam_build"), *roots[1:])
        ):
            pytest.fail("Relative directory accepted")


def test_wrong_program_name(roots):
    other = roots[0].parent / "other-program"
    other.mkdir(mode=0o700)

    with pytest.raises(UpdateTransactionError):
        with prepare((other, *roots[1:])):
            pytest.fail("Unmanaged directory accepted")


def test_symlink_directory(roots):
    link = roots[1].parent / "runtime-link"
    link.symlink_to(roots[1], target_is_directory=True)

    with pytest.raises(UpdateTransactionError):
        with prepare((roots[0], link, roots[2])):
            pytest.fail("Symlink directory accepted")


def test_production_execution_blocked(roots):
    with prepare(roots) as evidence:
        with pytest.raises(UpdateTransactionError):
            require_update_execution(evidence)

        forged = replace(
            evidence,
            backup_verified=True,
            rollback_verified=True,
            release_authentication_verified=True,
            update_authorized=True,
            production_authorized=True,
        )

        with pytest.raises(
            UpdateTransactionError,
            match="Production update execution unavailable",
        ):
            require_update_execution(forged)


def test_corrupted_journal_blocks_update(roots):
    from installer.installation_transaction import (
        JOURNAL_NAME,
    )

    with prepare(roots):
        pass

    journal = roots[2] / JOURNAL_NAME
    journal.write_bytes(b"corrupted journal\n")

    with pytest.raises(UpdateTransactionError):
        inspect_update_transaction(roots[2])

    with pytest.raises(UpdateTransactionError):
        with prepare(roots):
            pytest.fail("Corrupted journal accepted")

    assert journal.read_bytes() == b"corrupted journal\n"


def test_missing_runtime_lock_blocks_update(roots):
    from app.core.instance_lock import LOCK_FILENAME

    lock = roots[1] / LOCK_FILENAME

    assert lock.is_file()
    lock.unlink()

    with pytest.raises(UpdateTransactionError):
        with prepare(roots):
            pytest.fail("Missing runtime lock accepted")

    assert not lock.exists()

    state = inspect_update_transaction(roots[2])

    assert state.state == "aborted"
    assert state.revision == 1

    assert (
        roots[0] / "VERSION"
    ).read_bytes() == b"1.0.0\n"

    assert (
        roots[1] / "settings.json"
    ).read_bytes() == b"{}\n"
