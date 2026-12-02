"""Journal-bound marker isolation and failure tests."""

from dataclasses import replace
import hashlib
import os

import pytest

from app.core.update_guard import (
    UPDATE_PENDING,
    UpdateRecoveryRequired,
    require_update_clear,
)

from updater.isolated_update_environment import (
    isolated_update_environment,
)

from updater.update_recovery_journal import (
    UpdateRecoveryJournal,
    encode_journal,
)

from updater.update_recovery_storage import (
    publish_recovery_journal,
    advance_recovery_journal,
)

from updater.isolated_transaction_marker import (
    IsolatedTransactionMarkerError,
    create_transaction_marker,
    verify_transaction_marker,
    require_transaction_marker_release,
)


@pytest.fixture
def prepared():
    journal = UpdateRecoveryJournal(
        transaction_id="a" * 32,
        journal_sha256="b" * 64,
        preparation_sha256="c" * 64,
        exchange_plan_sha256="d" * 64,
    )

    with isolated_update_environment(
        simulate=True
    ) as environment:
        publish_recovery_journal(
            environment.control_root,
            journal,
            simulate=True,
        )

        yield environment, journal


def create(prepared):
    environment, journal = prepared

    return create_transaction_marker(
        environment, journal, simulate=True
    )


def verify(prepared, evidence, current=None):
    environment, journal = prepared

    return verify_transaction_marker(
        environment,
        journal,
        journal if current is None else current,
        evidence,
    )


def test_bound_marker(prepared):
    environment, journal = prepared
    result = create(prepared)

    marker = environment.runtime_root / UPDATE_PENDING

    assert marker.read_bytes() == encode_journal(journal)

    assert result.transaction_id == journal.transaction_id
    assert result.initial_journal_sha256 == hashlib.sha256(
        encode_journal(journal)
    ).hexdigest()

    assert result.marker_verified is True
    assert result.simulation_only is True
    assert result.production_authorized is False
    assert result.startup_authorized is False
    assert result.release_authorized is False

    assert verify(prepared, result) == result

    directory = os.open(
        environment.runtime_root,
        os.O_RDONLY | os.O_DIRECTORY,
    )

    try:
        with pytest.raises(UpdateRecoveryRequired):
            require_update_clear(directory)

    finally:
        os.close(directory)


def test_marker_remains_bound_after_transitions(prepared):
    environment, initial = prepared
    evidence = create(prepared)

    current = initial

    for target in (
        "startup_blocked",
        "exchange_started",
        "exchange_verified",
        "completed",
    ):
        current = advance_recovery_journal(
            environment.control_root,
            current,
            target,
            simulate=True,
        )

        assert verify(
            prepared, evidence, current
        ) == evidence

        assert (
            environment.runtime_root / UPDATE_PENDING
        ).read_bytes() == encode_journal(initial)

    with pytest.raises(IsolatedTransactionMarkerError):
        require_transaction_marker_release(evidence)


@pytest.mark.parametrize(
    "simulate", [False, None, 1, "true", {}]
)
def test_explicit_simulation(prepared, simulate):
    environment, journal = prepared

    with pytest.raises(IsolatedTransactionMarkerError):
        create_transaction_marker(
            environment, journal, simulate=simulate
        )

    assert not list(environment.runtime_root.iterdir())


@pytest.mark.parametrize(
    "kind",
    ["empty", "regular", "directory",
     "symlink", "dangling", "hardlink", "fifo"],
)
def test_existing_marker_never_overwritten(
    prepared, tmp_path, kind
):
    environment, _ = prepared

    marker = environment.runtime_root / UPDATE_PENDING
    external = (
        environment.runtime_root.parent
        / "external-marker-fixture"
        if kind == "hardlink"
        else tmp_path / "external"
    )
    external.write_bytes(b"protected")

    if kind == "empty":
        marker.touch()

    elif kind == "regular":
        marker.write_bytes(b"existing")

    elif kind == "directory":
        marker.mkdir()

    elif kind == "symlink":
        marker.symlink_to(external)

    elif kind == "dangling":
        marker.symlink_to(tmp_path / "missing")

    elif kind == "hardlink":
        assert external.stat().st_dev == (
            marker.parent.stat().st_dev
        )
        os.link(external, marker)

    elif kind == "fifo":
        os.mkfifo(marker)

    before = marker.lstat()

    with pytest.raises(IsolatedTransactionMarkerError):
        create(prepared)

    after = marker.lstat()

    assert (
        before.st_ino,
        before.st_mode,
        before.st_size,
        before.st_mtime_ns,
        before.st_ctime_ns,
    ) == (
        after.st_ino,
        after.st_mode,
        after.st_size,
        after.st_mtime_ns,
        after.st_ctime_ns,
    )

    assert external.read_bytes() == b"protected"


@pytest.mark.parametrize(
    "kind", ["missing", "modified", "replacement",
             "permissions", "symlink", "hardlink", "fifo"]
)
def test_marker_manipulation(
    prepared, tmp_path, kind
):
    environment, journal = prepared
    evidence = create(prepared)

    marker = environment.runtime_root / UPDATE_PENDING

    if kind == "missing":
        marker.unlink()

    elif kind == "modified":
        marker.write_bytes(b"modified")

    elif kind == "replacement":
        retired = marker.with_name("retired")
        marker.rename(retired)
        marker.write_bytes(encode_journal(journal))
        marker.chmod(0o600)

    elif kind == "permissions":
        marker.chmod(0o644)

    elif kind == "symlink":
        external = tmp_path / "external"
        external.write_bytes(encode_journal(journal))
        marker.unlink()
        marker.symlink_to(external)

    elif kind == "hardlink":
        alias = (
            environment.runtime_root.parent
            / "external-marker-alias"
        )
        assert marker.stat().st_dev == (
            alias.parent.stat().st_dev
        )
        os.link(marker, alias)

    elif kind == "fifo":
        marker.unlink()
        os.mkfifo(marker)

    with pytest.raises(IsolatedTransactionMarkerError):
        verify(prepared, evidence)


@pytest.mark.parametrize(
    "field,value",
    [
        ("transaction_id", "f" * 32),
        ("initial_journal_sha256", "f" * 64),
        ("marker_identity", ()),
        ("environment_identity", ()),
        ("simulation_only", False),
        ("marker_verified", False),
        ("marker_verified", 1),
        ("production_authorized", True),
        ("startup_authorized", True),
        ("release_authorized", True),
    ],
)
def test_modified_evidence(prepared, field, value):
    evidence = create(prepared)

    with pytest.raises(IsolatedTransactionMarkerError):
        verify(
            prepared,
            replace(evidence, **{field: value}),
        )


def test_foreign_journal(prepared):
    environment, journal = prepared

    foreign = replace(
        journal, transaction_id="f" * 32
    )

    with pytest.raises(IsolatedTransactionMarkerError):
        create_transaction_marker(
            environment, foreign, simulate=True
        )

    assert not list(environment.runtime_root.iterdir())


def test_stale_journal(prepared):
    environment, initial = prepared
    evidence = create(prepared)

    current = advance_recovery_journal(
        environment.control_root,
        initial,
        "startup_blocked",
        simulate=True,
    )

    with pytest.raises(IsolatedTransactionMarkerError):
        verify(prepared, evidence)

    assert verify(prepared, evidence, current) == evidence


def test_foreign_environment(prepared):
    _, journal = prepared
    evidence = create(prepared)

    with isolated_update_environment(
        simulate=True
    ) as foreign:
        publish_recovery_journal(
            foreign.control_root,
            journal,
            simulate=True,
        )

        other = (foreign, journal)
        create(other)

        with pytest.raises(IsolatedTransactionMarkerError):
            verify(other, evidence)


def test_missing_persistent_journal():
    journal = UpdateRecoveryJournal(
        transaction_id="a" * 32,
        journal_sha256="b" * 64,
        preparation_sha256="c" * 64,
        exchange_plan_sha256="d" * 64,
    )

    with isolated_update_environment(
        simulate=True
    ) as environment:
        with pytest.raises(IsolatedTransactionMarkerError):
            create((environment, journal))

        assert not list(environment.runtime_root.iterdir())


def test_release_always_blocked(prepared):
    evidence = create(prepared)

    for value in (evidence, None, True, {}):
        with pytest.raises(IsolatedTransactionMarkerError):
            require_transaction_marker_release(value)
