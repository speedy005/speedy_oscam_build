"""Integrated isolated update transaction orchestration."""

from dataclasses import dataclass

from updater.isolated_update_environment import (
    verify_isolated_environment,
)

from updater.isolated_transaction_reservation import (
    isolated_transaction_reservation,
)

from updater.isolated_transaction_marker import (
    create_transaction_marker,
    verify_transaction_marker,
)

from updater.isolated_transaction_exchange import (
    TransactionExchangeResult,
    TransactionExchangeRolledBack,
    exchange_transaction_release,
    _plan_digest,
)

from updater.isolated_backup_baseline import (
    verify_backup_baseline,
)

from updater.update_preparation_storage import encode_record

from updater.update_recovery_journal import (
    UpdateRecoveryJournal,
    encode_journal,
)

from updater.update_recovery_storage import (
    publish_recovery_journal,
    advance_recovery_journal,
    read_recovery_journal,
)

from updater.update_target_release import (
    verify_update_target,
    reverify_update_target,
)

import hashlib


class TransactionFlowError(ValueError):
    """Integrated isolated transaction failed."""


@dataclass(frozen=True)
class TransactionFlowResult:
    transaction_id: str
    journal: UpdateRecoveryJournal
    exchange: TransactionExchangeResult
    simulation_only: bool = True
    exchange_verified: bool = True
    runtime_reserved_during_exchange: bool = True
    startup_marker_retained: bool = True
    backup_reverified: bool = False
    rollback_verified: bool = False
    transaction_completed: bool = False
    startup_authorized: bool = False
    production_authorized: bool = False


def _require(condition, message):
    if not condition:
        raise TransactionFlowError(message)


def run_isolated_transaction(
    environment,
    initial,
    plan,
    record,
    installed_document,
    available_document,
    release,
    *,
    simulate=False,
    backup_context=None,
    complete=False,
    release_startup_marker=False,
):
    """Run an isolated exchange with optional baseline verification."""

    _require(
        simulate is True,
        "Explicit transaction simulation required.",
    )

    _require(
        type(complete) is bool,
        "Invalid completion option.",
    )

    _require(
        type(release_startup_marker) is bool
        and (not release_startup_marker or complete),
        "Marker release requires transaction completion.",
    )

    _require(
        not complete or backup_context is not None,
        "Verified backup required for completion.",
    )

    try:
        verify_isolated_environment(environment)
        encode_journal(initial)

        _require(
            initial.state == "prepared"
            and initial.revision == 0
            and initial.transaction_id == record.transaction_id
            and initial.preparation_sha256
                == hashlib.sha256(
                    encode_record(record)
                ).hexdigest()
            and initial.exchange_plan_sha256
                == _plan_digest(plan),
            "Initial transaction binding mismatch.",
        )

        target = verify_update_target(
            plan,
            record,
            installed_document,
            available_document,
            release,
        )

        with isolated_transaction_reservation(
            environment, simulate=True
        ) as reservation:

            reservation.verify(environment)

            _require(
                read_recovery_journal(
                    environment.control_root
                ) is None,
                "Existing recovery journal.",
            )

            reverify_update_target(
                target,
                plan,
                record,
                installed_document,
                available_document,
                release,
            )

            baseline = None

            if backup_context is not None:
                _require(
                    type(backup_context) is tuple
                    and len(backup_context) == 5,
                    "Invalid backup context.",
                )

                (
                    control_root,
                    binding,
                    service,
                    source_reservation,
                    semantics,
                ) = backup_context

                baseline = verify_backup_baseline(
                    environment,
                    control_root,
                    binding,
                    service,
                    source_reservation,
                    installed_document,
                    semantics,
                    initial,
                    simulate=True,
                )

                _require(
                    baseline.transaction_id
                        == initial.transaction_id
                    and baseline.preparation_sha256
                        == initial.preparation_sha256
                    and baseline.baseline_verified is True
                    and baseline.backup_reverified is True
                    and baseline.production_authorized is False,
                    "Invalid backup baseline.",
                )

                source_reservation.verify(service.runtime_root)
                reservation.verify(environment)

            current = publish_recovery_journal(
                environment.control_root,
                initial,
                simulate=True,
            )

            reservation.verify(environment)

            marker = create_transaction_marker(
                environment,
                initial,
                simulate=True,
            )

            reservation.bind_marker(
                environment,
                initial,
                current,
                marker,
            )

            def checkpoint():
                reservation.verify_marked(
                    environment, current
                )

                verify_transaction_marker(
                    environment,
                    initial,
                    current,
                    marker,
                )

            def advance(state):
                nonlocal current

                checkpoint()

                current = advance_recovery_journal(
                    environment.control_root,
                    current,
                    state,
                    simulate=True,
                )

                checkpoint()

            try:
                advance("startup_blocked")
                advance("exchange_started")

                if baseline is not None:
                    source_reservation.verify(service.runtime_root)

                exchange = exchange_transaction_release(
                    environment,
                    initial,
                    current,
                    marker,
                    plan,
                    record,
                    installed_document,
                    available_document,
                    release,
                    simulate=True,
                    reservation=reservation,
                )

                _require(
                    type(exchange) is TransactionExchangeResult
                    and exchange.transaction_id
                        == initial.transaction_id
                    and exchange.exchange_completed is True
                    and exchange.marker_verified is True
                    and exchange.protected_inventory_verified is True
                    and exchange.runtime_reserved is True
                    and exchange.simulation_only is True
                    and exchange.production_authorized is False
                    and exchange.startup_authorized is False
                    and exchange.release_authorized is False,
                    "Invalid transaction exchange result.",
                )

                checkpoint()

                reverify_update_target(
                    target,
                    plan,
                    record,
                    installed_document,
                    available_document,
                    release,
                )

                if baseline is not None:
                    source_reservation.verify(service.runtime_root)

                advance("exchange_verified")

                if complete:
                    _require(
                        baseline is not None
                        and baseline.backup_reverified is True,
                        "Verified backup baseline required.",
                    )

                    source_reservation.verify(
                        service.runtime_root
                    )

                    checkpoint()
                    advance("completed")

                if release_startup_marker:
                    source_reservation.verify(
                        service.runtime_root
                    )

                    reservation.release_completed_marker(
                        environment, current
                    )

                result = TransactionFlowResult(
                    transaction_id=initial.transaction_id,
                    journal=current,
                    exchange=exchange,
                    backup_reverified=baseline is not None,
                    startup_marker_retained=not release_startup_marker,
                    transaction_completed=current.state == "completed",
                )

                if release_startup_marker:
                    reservation.verify(environment)
                else:
                    checkpoint()

            except TransactionExchangeRolledBack:
                advance("recovery_required")
                advance("rollback_started")
                advance("rollback_verified")
                advance("rolled_back")
                raise

            except Exception:
                # Record recovery only if ownership and the
                # persistent journal can still be verified.
                # Never remove the marker on failure.
                try:
                    if current.state in (
                        "startup_blocked",
                        "exchange_started",
                        "exchange_verified",
                    ):
                        advance("recovery_required")
                except Exception:
                    pass

                raise

        return result

    except TransactionFlowError:
        raise

    except Exception as exc:
        raise TransactionFlowError(
            "Integrated isolated transaction failed."
        ) from exc


def require_transaction_flow_authorization(evidence):
    """Production execution remains unavailable."""

    raise TransactionFlowError(
        "Production transaction flow unavailable."
    )
