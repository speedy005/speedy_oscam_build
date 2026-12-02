from dataclasses import replace
import hashlib
import json

import pytest

from installer import installation_transaction as module

from installer.installation_transaction import (
    JOURNAL_NAME,
    InstallationTransactionError,
    TransactionState,
    encode_transaction,
    decode_transaction,
    inspect_transaction,
    preparation_transaction,
)


@pytest.fixture
def control(tmp_path):
    root = tmp_path / "transaction-control"
    root.mkdir(mode=0o700)
    return root


@pytest.fixture
def state():
    return TransactionState(
        transaction_id="a" * 32,
        operation="install",
        state="preparing",
        revision=0,
    )


def test_transaction_roundtrip(state):
    raw = encode_transaction(state)
    assert decode_transaction(raw) == state


def test_transaction_deterministic_encoding(state):
    assert encode_transaction(state) == encode_transaction(state)


def test_no_existing_transaction(control):
    assert inspect_transaction(control) is None


@pytest.mark.parametrize(
    "operation",
    ["install", "update", "backup", "restore"],
)
def test_supported_operations(control, operation):
    with preparation_transaction(
        control, operation
    ) as transaction:
        assert transaction.state.operation == operation
        assert transaction.state.state == "preparing"
        assert transaction.state.revision == 0

        assert inspect_transaction(control) == transaction.state


def test_complete_preparation(control):
    with preparation_transaction(
        control, "install"
    ) as transaction:
        transaction.transition("preflight_verified")
        transaction.transition("preparation_complete")

    result = inspect_transaction(control)

    assert result.state == "preparation_complete"
    assert result.revision == 2


def test_transaction_authorization_disabled(control):
    with preparation_transaction(
        control, "install"
    ) as transaction:
        result = transaction.state

        assert result.preparation_only is True
        assert result.installation_authorized is False
        assert result.network_authorized is False
        assert result.execution_performed is False


def test_journal_private_permissions(control):
    with preparation_transaction(control, "install"):
        journal = control / JOURNAL_NAME

        assert journal.stat().st_mode & 0o777 == 0o600
        assert journal.stat().st_nlink == 1


def test_normal_incomplete_exit_aborts(control):
    with preparation_transaction(control, "install"):
        pass

    result = inspect_transaction(control)

    assert result.state == "aborted"
    assert result.revision == 1


def test_incomplete_preflight_exit_aborts(control):
    with preparation_transaction(
        control, "install"
    ) as transaction:
        transaction.transition("preflight_verified")

    result = inspect_transaction(control)

    assert result.state == "aborted"
    assert result.revision == 2


def test_exception_aborts(control):
    with pytest.raises(RuntimeError, match="fixture"):
        with preparation_transaction(control, "install"):
            raise RuntimeError("fixture")

    assert inspect_transaction(control).state == "aborted"


def test_keyboard_interrupt_aborts(control):
    with pytest.raises(KeyboardInterrupt):
        with preparation_transaction(control, "install"):
            raise KeyboardInterrupt

    assert inspect_transaction(control).state == "aborted"


def test_explicit_abort(control):
    with preparation_transaction(
        control, "update"
    ) as transaction:
        transaction.transition("aborted")

    assert inspect_transaction(control).state == "aborted"


def test_parallel_transaction_rejected(control):
    with preparation_transaction(control, "install"):
        with pytest.raises(InstallationTransactionError):
            with preparation_transaction(control, "update"):
                pytest.fail("Parallel transaction admitted.")


def test_lock_released_after_completion(control):
    with preparation_transaction(
        control, "install"
    ) as first:
        first.transition("preflight_verified")
        first.transition("preparation_complete")

    with preparation_transaction(
        control, "backup"
    ) as second:
        assert (
            first.state.transaction_id
            != second.state.transaction_id
        )


def test_lock_released_after_exception(control):
    with pytest.raises(RuntimeError):
        with preparation_transaction(control, "install"):
            raise RuntimeError("fixture")

    with preparation_transaction(control, "restore"):
        pass


@pytest.mark.parametrize(
    "target",
    [
        "preparing",
        "preparation_complete",
        "installing",
        "installed",
        "committed",
        "unknown",
        None,
        [],
    ],
)
def test_invalid_transition(control, target):
    with preparation_transaction(
        control, "install"
    ) as transaction:
        with pytest.raises(InstallationTransactionError):
            transaction.transition(target)

        assert transaction.state.state == "preparing"


@pytest.mark.parametrize(
    "operation",
    [None, "", "unknown", [], {}, True],
)
def test_invalid_operation(control, operation):
    with pytest.raises(InstallationTransactionError):
        with preparation_transaction(control, operation):
            pytest.fail("Invalid operation admitted.")


def test_expired_transaction_rejected(control):
    with preparation_transaction(
        control, "install"
    ) as transaction:
        pass

    with pytest.raises(InstallationTransactionError):
        transaction.transition("preflight_verified")


@pytest.mark.parametrize(
    "terminal",
    ["aborted", "preparation_complete"],
)
def test_terminal_state_cannot_transition(control, terminal):
    with preparation_transaction(
        control, "install"
    ) as transaction:
        if terminal == "preparation_complete":
            transaction.transition("preflight_verified")

        transaction.transition(terminal)

        with pytest.raises(InstallationTransactionError):
            transaction.transition("preparing")


@pytest.mark.parametrize(
    "phase,revision",
    [
        ("preparing", 0),
        ("preflight_verified", 1),
    ],
)
def test_interrupted_transaction_blocks_new_operation(
    control, state, phase, revision
):
    journal = control / JOURNAL_NAME

    raw = encode_transaction(
        replace(
            state,
            state=phase,
            revision=revision,
        )
    )

    journal.write_bytes(raw)
    journal.chmod(0o600)

    with pytest.raises(
        InstallationTransactionError,
        match="requires recovery",
    ):
        with preparation_transaction(control, "update"):
            pytest.fail("Interrupted transaction overwritten.")

    assert journal.read_bytes() == raw


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"invalid",
        b"{}",
        b"[]",
        b'{"document":{},"document":{}}',
        b"\xff",
    ],
)
def test_invalid_journal_document(raw):
    with pytest.raises(InstallationTransactionError):
        decode_transaction(raw)


def test_modified_checksum(state):
    document = json.loads(encode_transaction(state))
    document["sha256"] = "0" * 64

    with pytest.raises(InstallationTransactionError):
        decode_transaction(
            json.dumps(document).encode("ascii")
        )


def test_noncanonical_journal(state):
    raw = encode_transaction(state)

    with pytest.raises(InstallationTransactionError):
        decode_transaction(raw + b"\n")


@pytest.mark.parametrize(
    "field,value",
    [
        ("transaction_id", "invalid"),
        ("operation", "unknown"),
        ("state", "installed"),
        ("revision", -1),
        ("revision", True),
        ("revision", 2),
        ("preparation_only", False),
        ("installation_authorized", True),
        ("network_authorized", True),
        ("execution_performed", True),
    ],
)
def test_invalid_state_fields(state, field, value):
    with pytest.raises(InstallationTransactionError):
        encode_transaction(
            replace(state, **{field: value})
        )


def test_corrupted_journal_blocks_operation(control):
    journal = control / JOURNAL_NAME

    journal.write_bytes(b"corrupted")
    journal.chmod(0o600)

    with pytest.raises(InstallationTransactionError):
        with preparation_transaction(control, "install"):
            pytest.fail("Corrupted journal accepted.")

    assert journal.read_bytes() == b"corrupted"


def test_journal_symlink_rejected(control, tmp_path):
    external = tmp_path / "external"
    external.write_bytes(b"preserve")

    (control / JOURNAL_NAME).symlink_to(external)

    with pytest.raises(InstallationTransactionError):
        inspect_transaction(control)

    assert external.read_bytes() == b"preserve"


def test_journal_hardlink_rejected(control, state):
    journal = control / JOURNAL_NAME

    journal.write_bytes(encode_transaction(state))
    journal.chmod(0o600)

    (control / "alias").hardlink_to(journal)

    with pytest.raises(InstallationTransactionError):
        inspect_transaction(control)


def test_unsafe_journal_permissions(control, state):
    journal = control / JOURNAL_NAME

    journal.write_bytes(encode_transaction(state))
    journal.chmod(0o644)

    with pytest.raises(InstallationTransactionError):
        inspect_transaction(control)


def test_unsafe_control_directory(control):
    control.chmod(0o755)

    with pytest.raises(InstallationTransactionError):
        with preparation_transaction(control, "install"):
            pytest.fail("Unsafe control directory accepted.")


def test_journal_size_limit(control):
    journal = control / JOURNAL_NAME

    journal.write_bytes(
        b"x" * (module.MAX_JOURNAL_BYTES + 1)
    )

    journal.chmod(0o600)

    with pytest.raises(InstallationTransactionError):
        inspect_transaction(control)


def test_changed_journal_rejected(control):
    with pytest.raises(InstallationTransactionError):
        with preparation_transaction(
            control, "install"
        ) as transaction:
            journal = control / JOURNAL_NAME

            journal.write_bytes(
                encode_transaction(
                    replace(
                        transaction.state,
                        transaction_id="b" * 32,
                    )
                )
            )

            transaction.transition("preflight_verified")


def test_no_temporary_journal_files(control):
    with preparation_transaction(
        control, "install"
    ) as transaction:
        transaction.transition("preflight_verified")
        transaction.transition("preparation_complete")

    assert not list(
        control.glob(".transaction-*.tmp")
    )


def test_runtime_data_preserved(control, tmp_path):
    runtime = tmp_path / "runtime"
    runtime.mkdir()

    marker = runtime / "settings.json"
    marker.write_bytes(b"preserve")

    with preparation_transaction(
        control, "backup"
    ) as transaction:
        transaction.transition("preflight_verified")
        transaction.transition("preparation_complete")

    assert marker.read_bytes() == b"preserve"


def test_no_execution_or_network(control, monkeypatch):
    import subprocess
    import socket
    import os

    def forbidden(*args, **kwargs):
        pytest.fail("Execution or network prohibited.")

    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(os, "system", forbidden)

    with preparation_transaction(
        control, "install"
    ) as transaction:
        transaction.transition("preflight_verified")
        transaction.transition("preparation_complete")




@pytest.mark.parametrize(
    "state,revision",
    (
        ("execution_started", 2),
        ("execution_verified", 3),
        ("recovery_required", 3),
        ("recovery_required", 4),
    ),
)
def test_persistent_execution_state_roundtrip(state, revision):
    from installer.installation_transaction import (
        TransactionState,
        encode_transaction,
        decode_transaction,
        TERMINAL_STATES,
    )

    value = TransactionState(
        transaction_id="a" * 32,
        operation="install",
        state=state,
        revision=revision,
    )

    raw = encode_transaction(value)

    assert decode_transaction(raw) == value
    assert encode_transaction(
        decode_transaction(raw)
    ) == raw

    assert state not in TERMINAL_STATES

    assert value.preparation_only is True
    assert value.installation_authorized is False
    assert value.network_authorized is False
    assert value.execution_performed is False


@pytest.mark.parametrize(
    "state,revision,operation",
    (
        ("execution_started", 1, "install"),
        ("execution_started", 3, "install"),
        ("execution_verified", 2, "install"),
        ("execution_verified", 4, "install"),
        ("recovery_required", 2, "install"),
        ("recovery_required", 5, "install"),
        ("execution_started", 2, "update"),
        ("execution_started", 2, "backup"),
        ("execution_started", 2, "restore"),
        ("execution_verified", 3, "update"),
        ("recovery_required", 3, "restore"),
    ),
)
def test_persistent_execution_invalid_state(
    state,
    revision,
    operation,
):
    from installer.installation_transaction import (
        TransactionState,
        InstallationTransactionError,
        encode_transaction,
    )

    value = TransactionState(
        transaction_id="b" * 32,
        operation=operation,
        state=state,
        revision=revision,
    )

    with pytest.raises(InstallationTransactionError):
        encode_transaction(value)


@pytest.mark.parametrize("verified", (False, True))
@pytest.mark.parametrize("exceptional_exit", (False, True))
def test_persistent_execution_incomplete_exit(
    tmp_path,
    verified,
    exceptional_exit,
):
    from contextlib import nullcontext

    from installer.installation_transaction import (
        preparation_transaction,
        inspect_transaction,
        InstallationTransactionError,
        JOURNAL_NAME,
    )

    control = tmp_path.resolve() / "execution-control"
    control.mkdir(mode=0o700)

    class InjectedFailure(RuntimeError):
        pass

    expectation = (
        pytest.raises(InjectedFailure)
        if exceptional_exit
        else nullcontext()
    )

    with expectation:
        with preparation_transaction(
            control,
            "install",
        ) as transaction:

            transaction.transition("preflight_verified")

            started = transaction.transition(
                "execution_started"
            )

            assert started.revision == 2
            assert inspect_transaction(control) == started

            for forbidden in (
                "aborted",
                "preparation_complete",
                "preparing",
                "preflight_verified",
            ):
                with pytest.raises(
                    InstallationTransactionError
                ):
                    transaction.transition(forbidden)

                assert inspect_transaction(control) == started

            if verified:
                checked = transaction.transition(
                    "execution_verified"
                )

                assert checked.revision == 3
                assert inspect_transaction(control) == checked

                for forbidden in (
                    "aborted",
                    "preparation_complete",
                    "execution_started",
                ):
                    with pytest.raises(
                        InstallationTransactionError
                    ):
                        transaction.transition(forbidden)

                    assert inspect_transaction(
                        control
                    ) == checked

            if exceptional_exit:
                raise InjectedFailure(
                    "Injected incomplete execution."
                )

    recovered = inspect_transaction(control)

    assert recovered.state == "recovery_required"
    assert recovered.transaction_id == started.transaction_id
    assert recovered.revision == (4 if verified else 3)

    assert recovered.preparation_only is True
    assert recovered.installation_authorized is False
    assert recovered.network_authorized is False
    assert recovered.execution_performed is False

    journal_before = (
        control / JOURNAL_NAME
    ).read_bytes()

    for operation in (
        "install",
        "update",
        "backup",
        "restore",
    ):
        with pytest.raises(
            InstallationTransactionError,
            match="Interrupted transaction requires recovery",
        ):
            with preparation_transaction(
                control,
                operation,
            ):
                pytest.fail(
                    "Recovery-blocked transaction entered."
                )

        assert inspect_transaction(control) == recovered

        assert (
            control / JOURNAL_NAME
        ).read_bytes() == journal_before

    print(
        "PASSED: Recovery preserved; "
        f"verified={verified}; "
        f"exceptional_exit={exceptional_exit}; "
        "all four new operations blocked."
    )


def test_persistent_execution_recovery_idempotent_exit(tmp_path):
    from installer.installation_transaction import (
        preparation_transaction,
        inspect_transaction,
        InstallationTransactionError,
        JOURNAL_NAME,
    )

    control = tmp_path.resolve() / "execution-control"
    control.mkdir(mode=0o700)

    with preparation_transaction(
        control,
        "install",
    ) as transaction:

        transaction.transition("preflight_verified")
        transaction.transition("execution_started")

        recovery = transaction.transition(
            "recovery_required"
        )

        before = (
            control / JOURNAL_NAME
        ).read_bytes()

        for forbidden in (
            "aborted",
            "preparation_complete",
            "execution_started",
            "execution_verified",
            "recovery_required",
        ):
            with pytest.raises(
                InstallationTransactionError
            ):
                transaction.transition(forbidden)

    assert inspect_transaction(control) == recovery

    assert (
        control / JOURNAL_NAME
    ).read_bytes() == before

    print("PASSED: Existing recovery journal preserved.")




def test_verified_execution_live_state_progression(tmp_path):
    from dataclasses import replace

    from installer.installation_transaction import (
        preparation_transaction,
        inspect_transaction,
        InstallationTransactionError,
    )

    control = tmp_path.resolve() / "execution-control"
    control.mkdir(mode=0o700)

    with preparation_transaction(
        control,
        "install",
    ) as transaction:

        initial = transaction.state

        with pytest.raises(InstallationTransactionError):
            transaction.verify_identity(control, initial)

        prepared = transaction.transition(
            "preflight_verified"
        )

        assert transaction.verify_identity(
            control,
            prepared,
        ) is prepared

        for target in (
            "execution_verified",
            "recovery_required",
            "aborted",
            "preparation_complete",
        ):
            with pytest.raises(InstallationTransactionError):
                transaction.transition_verified(
                    control,
                    prepared,
                    target,
                )

            assert inspect_transaction(control) == prepared

        started = transaction.transition_verified(
            control,
            prepared,
            "execution_started",
        )

        assert started.revision == 2
        assert started.transaction_id == prepared.transaction_id
        assert inspect_transaction(control) == started

        assert transaction.verify_identity(
            control,
            started,
        ) is started

        for stale in (
            initial,
            prepared,
            replace(started, revision=1),
            replace(started, transaction_id="f" * 32),
            replace(started, operation="update"),
            replace(started, execution_performed=True),
            replace(started, installation_authorized=True),
        ):
            with pytest.raises(InstallationTransactionError):
                transaction.verify_identity(
                    control,
                    stale,
                )

        with pytest.raises(InstallationTransactionError):
            transaction.transition_verified(
                control,
                prepared,
                "execution_started",
            )

        assert inspect_transaction(control) == started

        verified = transaction.transition_verified(
            control,
            started,
            "execution_verified",
        )

        assert verified.revision == 3
        assert verified.transaction_id == prepared.transaction_id
        assert inspect_transaction(control) == verified

        assert transaction.verify_identity(
            control,
            verified,
        ) is verified

        with pytest.raises(InstallationTransactionError):
            transaction.verify_identity(
                control,
                started,
            )

        with pytest.raises(InstallationTransactionError):
            transaction.transition_verified(
                control,
                verified,
                "preparation_complete",
            )

        assert verified.preparation_only is True
        assert verified.installation_authorized is False
        assert verified.network_authorized is False
        assert verified.execution_performed is False

        print("PASSED: Original identity preserved across transitions.")
        print("PASSED: Stale states and altered evidence rejected.")
        print("PASSED: Invalid execution transitions rejected.")

    recovered = inspect_transaction(control)

    assert recovered.state == "recovery_required"
    assert recovered.revision == 4
    assert recovered.transaction_id == prepared.transaction_id

    for state in (prepared, started, verified, recovered):
        with pytest.raises(InstallationTransactionError):
            transaction.verify_identity(
                control,
                state,
            )

    print("PASSED: Expired transaction rejected.")
    print("PASSED: Persistent recovery state preserved.")


@pytest.mark.parametrize(
    "target_state",
    (
        "preflight_verified",
        "execution_started",
        "execution_verified",
    ),
)
def test_verified_execution_live_journal_tampering(
    tmp_path,
    target_state,
):
    from dataclasses import replace

    from installer.installation_transaction import (
        preparation_transaction,
        inspect_transaction,
        encode_transaction,
        InstallationTransactionError,
        JOURNAL_NAME,
    )

    control = tmp_path.resolve() / "execution-control"
    control.mkdir(mode=0o700)

    with preparation_transaction(
        control,
        "install",
    ) as transaction:

        expected = transaction.transition(
            "preflight_verified"
        )

        if target_state in {
            "execution_started",
            "execution_verified",
        }:
            expected = transaction.transition_verified(
                control,
                expected,
                "execution_started",
            )

        if target_state == "execution_verified":
            expected = transaction.transition_verified(
                control,
                expected,
                "execution_verified",
            )

        journal = control / JOURNAL_NAME

        original = journal.read_bytes()

        foreign_id = (
            "e" * 32
            if expected.transaction_id != "e" * 32
            else "d" * 32
        )

        altered = replace(
            expected,
            transaction_id=foreign_id,
        )

        try:
            journal.write_bytes(
                encode_transaction(altered)
            )

            with pytest.raises(
                InstallationTransactionError,
                match="Persistent transaction state changed",
            ):
                transaction.verify_identity(
                    control,
                    expected,
                )

            target = {
                "preflight_verified": "execution_started",
                "execution_started": "execution_verified",
                "execution_verified": "preparation_complete",
            }[target_state]

            with pytest.raises(InstallationTransactionError):
                transaction.transition_verified(
                    control,
                    expected,
                    target,
                )

            assert journal.read_bytes() == encode_transaction(
                altered
            )

            assert transaction.state == expected

        finally:
            journal.write_bytes(original)

        assert transaction.verify_identity(
            control,
            expected,
        ) is expected

        print(
            "PASSED: Valid-checksum foreign journal rejected:",
            target_state,
        )

    completed = inspect_transaction(control)

    assert completed.state == (
        "aborted"
        if target_state == "preflight_verified"
        else "recovery_required"
    )


def test_verified_execution_foreign_control_rejected(tmp_path):
    from installer.installation_transaction import (
        preparation_transaction,
        InstallationTransactionError,
        JOURNAL_NAME,
    )

    control = tmp_path.resolve() / "execution-control"
    foreign = tmp_path.resolve() / "foreign-control"

    control.mkdir(mode=0o700)
    foreign.mkdir(mode=0o700)

    with preparation_transaction(
        control,
        "install",
    ) as transaction:

        prepared = transaction.transition(
            "preflight_verified"
        )

        started = transaction.transition_verified(
            control,
            prepared,
            "execution_started",
        )

        foreign_journal = foreign / JOURNAL_NAME

        foreign_journal.write_bytes(
            (control / JOURNAL_NAME).read_bytes()
        )

        foreign_journal.chmod(0o600)

        with pytest.raises(
            InstallationTransactionError,
            match="Transaction control identity mismatch",
        ):
            transaction.verify_identity(
                foreign,
                started,
            )

        with pytest.raises(InstallationTransactionError):
            transaction.transition_verified(
                foreign,
                started,
                "execution_verified",
            )

        assert transaction.verify_identity(
            control,
            started,
        ) is started

        print("PASSED: Foreign control with identical journal rejected.")


@pytest.mark.parametrize(
    "operation",
    ("backup", "restore", "update"),
)
def test_verified_execution_noninstall_transition_rejected(
    tmp_path,
    operation,
):
    from installer.installation_transaction import (
        preparation_transaction,
        inspect_transaction,
        InstallationTransactionError,
    )

    control = tmp_path.resolve() / "execution-control"
    control.mkdir(mode=0o700)

    with preparation_transaction(
        control,
        operation,
    ) as transaction:

        prepared = transaction.transition(
            "preflight_verified"
        )

        with pytest.raises(
            InstallationTransactionError,
            match="Invalid verified execution transition",
        ):
            transaction.transition_verified(
                control,
                prepared,
                "execution_started",
            )

        assert inspect_transaction(control) == prepared

        transaction.transition(
            "preparation_complete"
        )

    assert inspect_transaction(
        control
    ).state == "preparation_complete"

    print("PASSED: Non-install execution rejected:", operation)


def test_verified_execution_recovery_state_not_live(tmp_path):
    from installer.installation_transaction import (
        preparation_transaction,
        inspect_transaction,
        InstallationTransactionError,
    )

    control = tmp_path.resolve() / "execution-control"
    control.mkdir(mode=0o700)

    with preparation_transaction(
        control,
        "install",
    ) as transaction:

        prepared = transaction.transition(
            "preflight_verified"
        )

        transaction.transition_verified(
            control,
            prepared,
            "execution_started",
        )

        recovery = transaction.transition(
            "recovery_required"
        )

        with pytest.raises(InstallationTransactionError):
            transaction.verify_identity(
                control,
                recovery,
            )

        with pytest.raises(InstallationTransactionError):
            transaction.transition_verified(
                control,
                recovery,
                "execution_verified",
            )

        assert inspect_transaction(control) == recovery

    assert inspect_transaction(control) == recovery

    print("PASSED: Recovery-required state cannot become live.")




@pytest.mark.parametrize(
    "phase,revision",
    (
        ("preflight_verified", 1),
        ("execution_started", 2),
        ("execution_verified", 3),
    ),
)
def test_actual_persistent_execution_process_crash(
    tmp_path,
    phase,
    revision,
):
    import hashlib
    import json
    import signal
    import subprocess
    import sys

    from installer.installation_transaction import (
        JOURNAL_NAME,
        inspect_transaction,
    )

    control = tmp_path / "control"
    control.mkdir(mode=0o700)

    child = r"""
import hashlib
import json
import os
import signal
import sys
from pathlib import Path

from installer.installation_transaction import (
    JOURNAL_NAME,
    inspect_transaction,
    preparation_transaction,
)

control = Path(sys.argv[1])
target = sys.argv[2]

with preparation_transaction(
    control,
    "install",
) as transaction:

    transaction.transition("preflight_verified")

    current = transaction.state

    transaction.verify_identity(
        control,
        current,
    )

    if target in (
        "execution_started",
        "execution_verified",
    ):
        current = transaction.transition_verified(
            control,
            current,
            "execution_started",
        )

    if target == "execution_verified":
        current = transaction.transition_verified(
            control,
            current,
            "execution_verified",
        )

    assert current.state == target

    assert inspect_transaction(control) == current

    assert current.installation_authorized is False
    assert current.network_authorized is False
    assert current.execution_performed is False

    raw = (control / JOURNAL_NAME).read_bytes()

    print(
        json.dumps({
            "transaction_id": current.transaction_id,
            "state": current.state,
            "revision": current.revision,
            "journal_sha256": hashlib.sha256(raw).hexdigest(),
        }),
        flush=True,
    )

    # Actual abrupt process termination.
    # No context-manager exit or finally cleanup.
    os.kill(os.getpid(), signal.SIGKILL)

    raise AssertionError("SIGKILL did not terminate process.")
"""

    compile(child, "<persistent-crash-child>", "exec")

    crashed = subprocess.run(
        [
            sys.executable,
            "-B",
            "-u",
            "-c",
            child,
            str(control),
            phase,
        ],
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert crashed.returncode == -signal.SIGKILL, (
        crashed.returncode,
        crashed.stdout,
        crashed.stderr,
    )

    evidence = json.loads(
        crashed.stdout.strip().splitlines()[-1]
    )

    assert evidence["state"] == phase
    assert evidence["revision"] == revision

    print(
        "PASSED: Actual SIGKILL confirmed:",
        phase,
        "exit",
        crashed.returncode,
    )

    journal = control / JOURNAL_NAME
    original_bytes = journal.read_bytes()

    assert hashlib.sha256(
        original_bytes
    ).hexdigest() == evidence["journal_sha256"]

    persisted = inspect_transaction(control)

    assert persisted.state == phase
    assert persisted.revision == revision

    assert (
        persisted.transaction_id
        == evidence["transaction_id"]
    )

    assert persisted.preparation_only is True
    assert persisted.installation_authorized is False
    assert persisted.network_authorized is False
    assert persisted.execution_performed is False

    print("PASSED: Persistent journal survived process death.")
    print("PASSED: Original transaction identity preserved.")

    reader = r"""
import hashlib
import json
import sys
from pathlib import Path

from installer.installation_transaction import (
    JOURNAL_NAME,
    InstallationTransactionError,
    inspect_transaction,
    preparation_transaction,
)

control = Path(sys.argv[1])
expected = json.loads(sys.argv[2])

journal = control / JOURNAL_NAME
original_bytes = journal.read_bytes()

assert hashlib.sha256(
    original_bytes
).hexdigest() == expected["journal_sha256"]

current = inspect_transaction(control)

assert current.state == expected["state"]
assert current.revision == expected["revision"]
assert current.transaction_id == expected["transaction_id"]

assert current.preparation_only is True
assert current.installation_authorized is False
assert current.network_authorized is False
assert current.execution_performed is False

print(
    "PASSED: Independent process readback:",
    current.state,
    current.revision,
    flush=True,
)

for operation in (
    "install",
    "update",
    "backup",
    "restore",
):
    try:
        with preparation_transaction(
            control,
            operation,
        ):
            raise AssertionError(
                "Interrupted transaction reopened."
            )

    except InstallationTransactionError as exc:
        assert (
            "Interrupted transaction requires recovery"
            in str(exc)
        ), str(exc)

    else:
        raise AssertionError(
            "Expected recovery rejection."
        )

    assert journal.read_bytes() == original_bytes
    assert inspect_transaction(control) == current

    print(
        "PASSED: Independent restart blocked:",
        operation,
        flush=True,
    )

print("PASSED: Original journal bytes preserved.", flush=True)
"""

    compile(reader, "<persistent-crash-reader>", "exec")

    checked = subprocess.run(
        [
            sys.executable,
            "-B",
            "-u",
            "-c",
            reader,
            str(control),
            json.dumps(evidence),
        ],
        capture_output=True,
        text=True,
        timeout=60,
    )

    print(checked.stdout)

    assert checked.returncode == 0, (
        checked.stdout,
        checked.stderr,
    )

    assert journal.read_bytes() == original_bytes

    assert inspect_transaction(control) == persisted

    print("PASSED: All four transaction types blocked.")
    print("PASSED: No recovery evidence overwritten.")
    print("PASSED: Production authorization unchanged.")
