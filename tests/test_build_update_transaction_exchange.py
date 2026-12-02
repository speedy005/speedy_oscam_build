"""Exchange inside a persistent isolated simulation."""

from dataclasses import replace
from pathlib import Path
import hashlib
import shutil

import pytest

from app.core.update_guard import UPDATE_PENDING

from updater.isolated_update_environment import (
    isolated_update_environment,
)

from updater.isolated_transaction_marker import (
    create_transaction_marker,
    verify_transaction_marker,
)

from updater.update_recovery_journal import (
    UpdateRecoveryJournal,
)

from updater.update_recovery_storage import (
    publish_recovery_journal,
    advance_recovery_journal,
    read_recovery_journal,
)

from updater.update_preparation_storage import encode_record

from updater.isolated_transaction_exchange import (
    TransactionExchangeError,
    _plan_digest,
    exchange_transaction_release,
    require_transaction_exchange_authorization,
)

from tests.test_build_update_target_release import (
    target_fixture,
)


@pytest.fixture
def transaction(target_fixture):
    plan, record, old, new, release = target_fixture

    with isolated_update_environment(
        simulate=True
    ) as environment:
        previous = Path(record.program_root).parent / "old"

        shutil.copytree(
            previous,
            environment.program_root,
            dirs_exist_ok=True,
        )

        for root in (
            environment.program_root / ".venv",
            environment.program_root / "backups",
        ):
            root.mkdir()
            (root / "fixture").write_bytes(b"protected")

        for root in (
            environment.runtime_root,
            environment.neighbor_root,
        ):
            (root / "fixture").write_bytes(b"protected")

        initial = UpdateRecoveryJournal(
            transaction_id=record.transaction_id,
            journal_sha256="b" * 64,
            preparation_sha256=hashlib.sha256(
                encode_record(record)
            ).hexdigest(),
            exchange_plan_sha256=_plan_digest(plan),
        )

        publish_recovery_journal(
            environment.control_root,
            initial,
            simulate=True,
        )

        marker = create_transaction_marker(
            environment,
            initial,
            simulate=True,
        )

        current = initial

        for state in (
            "startup_blocked",
            "exchange_started",
        ):
            current = advance_recovery_journal(
                environment.control_root,
                current,
                state,
                simulate=True,
            )

        yield {
            "environment": environment,
            "initial": initial,
            "current": current,
            "marker": marker,
            "plan": plan,
            "record": record,
            "installed_document": old,
            "available_document": new,
            "release": release,
            "simulate": True,
        }


def test_transaction_exchange(transaction):
    environment = transaction["environment"]

    result = exchange_transaction_release(
        **transaction
    )

    assert result.exchange_completed is True
    assert result.marker_verified is True
    assert result.protected_inventory_verified is True
    assert result.production_authorized is False
    assert result.runtime_reserved is False
    assert result.backup_reverified is False
    assert result.release_authorized is False

    program = environment.program_root

    assert (program / "app/changed.py").read_bytes() == b"new"
    assert (program / "app/added.py").read_bytes() == b"add"
    assert not (program / "app/removed.py").exists()

    for root in (
        program / ".venv",
        program / "backups",
        environment.runtime_root,
        environment.neighbor_root,
    ):
        assert (root / "fixture").read_bytes() == b"protected"

    assert (
        environment.runtime_root / UPDATE_PENDING
    ).is_file()

    assert read_recovery_journal(
        environment.control_root
    ) == transaction["current"]

    verify_transaction_marker(
        environment,
        transaction["initial"],
        transaction["current"],
        transaction["marker"],
    )


@pytest.mark.parametrize(
    "value", [False, None, 1, "true", {}]
)
def test_explicit_simulation(transaction, value):
    transaction["simulate"] = value

    with pytest.raises(TransactionExchangeError):
        exchange_transaction_release(**transaction)


def test_missing_marker(transaction):
    environment = transaction["environment"]

    (environment.runtime_root / UPDATE_PENDING).unlink()

    with pytest.raises(TransactionExchangeError):
        exchange_transaction_release(**transaction)

    assert (
        environment.program_root / "app/changed.py"
    ).read_bytes() == b"old"


def test_modified_marker(transaction):
    environment = transaction["environment"]

    (environment.runtime_root / UPDATE_PENDING).write_bytes(
        b"modified"
    )

    with pytest.raises(TransactionExchangeError):
        exchange_transaction_release(**transaction)


def test_stale_journal(transaction):
    transaction["current"] = transaction["initial"]

    with pytest.raises(TransactionExchangeError):
        exchange_transaction_release(**transaction)


def test_modified_plan(transaction):
    transaction["plan"] = replace(
        transaction["plan"],
        transaction_id="f" * 32,
    )

    with pytest.raises(TransactionExchangeError):
        exchange_transaction_release(**transaction)


def test_copied_environment(transaction):
    transaction["environment"] = replace(
        transaction["environment"]
    )

    with pytest.raises(TransactionExchangeError):
        exchange_transaction_release(**transaction)


def test_nonempty_incoming(transaction):
    environment = transaction["environment"]

    fixture = environment.incoming_root / "unexpected"
    fixture.write_bytes(b"protected")

    with pytest.raises(TransactionExchangeError):
        exchange_transaction_release(**transaction)

    assert fixture.read_bytes() == b"protected"


def test_modified_previous_release(transaction):
    environment = transaction["environment"]

    (environment.program_root / "app/changed.py").write_bytes(
        b"modified"
    )

    with pytest.raises(TransactionExchangeError):
        exchange_transaction_release(**transaction)


def test_repeated_exchange_rejected(transaction):
    exchange_transaction_release(**transaction)

    with pytest.raises(TransactionExchangeError):
        exchange_transaction_release(**transaction)


def test_production_always_blocked(transaction):
    result = exchange_transaction_release(**transaction)

    for value in (result, None, True, {}):
        with pytest.raises(TransactionExchangeError):
            require_transaction_exchange_authorization(
                value
            )
