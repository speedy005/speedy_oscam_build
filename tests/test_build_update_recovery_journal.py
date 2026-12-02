"""Simulation-only recovery journal state tests."""

from dataclasses import replace
import hashlib
import json

import pytest

from updater.update_recovery_journal import (
    UpdateRecoveryJournal,
    UpdateRecoveryJournalError,
    TRANSITIONS,
    TERMINAL_STATES,
    MAX_JOURNAL_BYTES,
    validate_journal,
    encode_journal,
    decode_journal,
    transition_journal,
    create_recovery_journal,
    require_recovery_execution,
)

from updater.update_recovery_binding import (
    inspect_completed_update_preparation,
)

from updater.release_exchange_plan import (
    create_release_exchange_plan,
)

from tests.test_build_update_release_exchange_plan import (
    documents,
    make_record,
)

from tests.test_build_update_recovery_binding import (
    prepare,
)


@pytest.fixture
def journal():
    return UpdateRecoveryJournal(
        transaction_id="a" * 32,
        journal_sha256="b" * 64,
        preparation_sha256="c" * 64,
        exchange_plan_sha256="d" * 64,
    )


def advance(journal, *states):
    for state in states:
        journal = transition_journal(
            journal, state, simulate=True
        )

    return journal


PATHS = {
    "prepared": (),
    "startup_blocked": (
        "startup_blocked",
    ),
    "exchange_started": (
        "startup_blocked", "exchange_started",
    ),
    "exchange_verified": (
        "startup_blocked", "exchange_started",
        "exchange_verified",
    ),
    "recovery_required": (
        "startup_blocked", "exchange_started",
        "recovery_required",
    ),
    "rollback_started": (
        "startup_blocked", "exchange_started",
        "recovery_required", "rollback_started",
    ),
    "rollback_verified": (
        "startup_blocked", "exchange_started",
        "recovery_required", "rollback_started",
        "rollback_verified",
    ),
    "completed": (
        "startup_blocked", "exchange_started",
        "exchange_verified", "completed",
    ),
    "rolled_back": (
        "startup_blocked", "exchange_started",
        "recovery_required", "rollback_started",
        "rollback_verified", "rolled_back",
    ),
    "aborted": ("aborted",),
}


@pytest.mark.parametrize("state", tuple(PATHS))
def test_canonical_roundtrip(journal, state):
    current = advance(journal, *PATHS[state])

    assert current.state == state
    assert current.revision == len(PATHS[state])
    assert current.history == (
        "prepared",
    ) + PATHS[state]

    raw = encode_journal(current)

    assert decode_journal(raw) == current
    assert encode_journal(
        decode_journal(raw)
    ) == raw

    assert current.simulation_only is True
    assert current.production_authorized is False
    assert current.exchange_performed is False
    assert current.rollback_performed is False


@pytest.mark.parametrize("source", tuple(PATHS))
@pytest.mark.parametrize("target", tuple(PATHS))
def test_transition_matrix(journal, source, target):
    current = advance(journal, *PATHS[source])

    if target in TRANSITIONS[source]:
        updated = transition_journal(
            current, target, simulate=True
        )

        assert updated.state == target
        assert updated.revision == current.revision + 1
        assert updated.history == (
            current.history + (target,)
        )

        for field in (
            "transaction_id",
            "journal_sha256",
            "preparation_sha256",
            "exchange_plan_sha256",
        ):
            assert getattr(updated, field) == (
                getattr(current, field)
            )

    else:
        with pytest.raises(UpdateRecoveryJournalError):
            transition_journal(
                current, target, simulate=True
            )


@pytest.mark.parametrize(
    "field,value",
    [
        ("schema", True),
        ("schema", 2),
        ("transaction_id", "0" * 32),
        ("transaction_id", "A" * 32),
        ("transaction_id", "../invalid"),
        ("journal_sha256", "0" * 64),
        ("preparation_sha256", "invalid"),
        ("exchange_plan_sha256", "A" * 64),
        ("state", "unknown"),
        ("revision", True),
        ("revision", -1),
        ("revision", 1025),
        ("history", ()),
        ("history", ["prepared"]),
        ("history", ("completed",)),
        ("simulation_only", False),
        ("simulation_only", 1),
        ("evidence_only", False),
        ("backup_reverified", True),
        ("runtime_reserved", True),
        ("startup_block_performed", True),
        ("exchange_performed", True),
        ("rollback_performed", True),
        ("recovery_authorized", True),
        ("startup_authorized", True),
        ("update_authorized", True),
        ("production_authorized", True),
        ("production_authorized", 0),
    ],
)
def test_invalid_fields(journal, field, value):
    changed = replace(journal, **{field: value})

    with pytest.raises(UpdateRecoveryJournalError):
        encode_journal(changed)


@pytest.mark.parametrize(
    "history",
    [
        ("prepared", "completed"),
        ("prepared", "exchange_started"),
        ("prepared", "rollback_verified"),
        ("prepared", "aborted", "startup_blocked"),
        ("prepared", "startup_blocked", "prepared"),
        ("prepared", "unknown"),
    ],
)
def test_invalid_history(journal, history):
    changed = replace(
        journal,
        history=history,
        state=history[-1],
        revision=len(history) - 1,
    )

    with pytest.raises(UpdateRecoveryJournalError):
        validate_journal(changed)


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"invalid",
        b"{}",
        b"[]",
        b"\xff",
        b"x" * (MAX_JOURNAL_BYTES + 1),
        b'{"journal":{},"journal":{},"sha256":""}',
    ],
)
def test_invalid_document(raw):
    with pytest.raises(UpdateRecoveryJournalError):
        decode_journal(raw)


def test_noncanonical_document(journal):
    raw = encode_journal(journal)

    with pytest.raises(UpdateRecoveryJournalError):
        decode_journal(raw + b"\n")


def test_checksum_mismatch(journal):
    raw = encode_journal(journal)
    envelope = json.loads(raw)
    envelope["sha256"] = "0" * 64

    with pytest.raises(UpdateRecoveryJournalError):
        decode_journal(
            json.dumps(envelope).encode("ascii")
        )


def test_recomputed_invalid_history(journal):
    envelope = json.loads(encode_journal(journal))

    payload = envelope["journal"]
    payload["state"] = "completed"
    payload["revision"] = 1
    payload["history"] = [
        "prepared", "completed",
    ]

    def canonical(value):
        return (
            json.dumps(
                value,
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=True,
                allow_nan=False,
            ).encode("ascii") + b"\n"
        )

    envelope["sha256"] = hashlib.sha256(
        canonical(payload)
    ).hexdigest()

    with pytest.raises(UpdateRecoveryJournalError):
        decode_journal(canonical(envelope))


def test_rollback_retry(journal):
    current = advance(
        journal,
        "startup_blocked",
        "exchange_started",
        "recovery_required",
        "rollback_started",
        "recovery_required",
        "rollback_started",
        "rollback_verified",
        "rolled_back",
    )

    assert current.revision == 8
    assert current.state == "rolled_back"
    assert current.rollback_performed is False


@pytest.mark.parametrize("simulate", [False, None, 1])
def test_explicit_simulation(journal, simulate):
    with pytest.raises(UpdateRecoveryJournalError):
        transition_journal(
            journal,
            "startup_blocked",
            simulate=simulate,
        )


@pytest.fixture
def bound_fixture(tmp_path):
    old, new = documents()

    record = make_record(tmp_path, old, new)

    control = tmp_path / "recovery-control"
    control.mkdir(mode=0o700)

    control, record = prepare((control, record))

    binding = inspect_completed_update_preparation(
        control
    )

    plan = create_release_exchange_plan(
        record, old, new
    )

    return control, binding, plan, old, new


def test_create_bound_journal(bound_fixture):
    control, binding, plan, old, new = bound_fixture

    before = {
        path.name: path.read_bytes()
        for path in control.iterdir()
    }

    result = create_recovery_journal(
        control, binding, plan, old, new,
        simulate=True,
    )

    assert result.state == "prepared"
    assert result.transaction_id == binding.transaction_id
    assert result.preparation_sha256 == (
        binding.preparation_sha256
    )
    assert result.journal_sha256 == (
        binding.journal_sha256
    )
    assert result.production_authorized is False

    assert {
        path.name: path.read_bytes()
        for path in control.iterdir()
    } == before


def test_modified_plan(bound_fixture):
    control, binding, plan, old, new = bound_fixture

    changed = replace(
        plan, transaction_id="0" * 32
    )

    with pytest.raises(UpdateRecoveryJournalError):
        create_recovery_journal(
            control, binding, changed, old, new,
            simulate=True,
        )


def test_stale_binding(bound_fixture):
    control, binding, plan, old, new = bound_fixture

    prepare((control, binding.record))

    with pytest.raises(UpdateRecoveryJournalError):
        create_recovery_journal(
            control, binding, plan, old, new,
            simulate=True,
        )


def test_creation_requires_simulation(bound_fixture):
    with pytest.raises(UpdateRecoveryJournalError):
        create_recovery_journal(*bound_fixture)


@pytest.mark.parametrize("state", tuple(PATHS))
def test_production_execution_blocked(journal, state):
    current = advance(journal, *PATHS[state])

    with pytest.raises(UpdateRecoveryJournalError):
        require_recovery_execution(current)


def test_terminal_states():
    assert TERMINAL_STATES == {
        "completed", "rolled_back", "aborted",
    }

    for state in TERMINAL_STATES:
        assert not TRANSITIONS[state]
