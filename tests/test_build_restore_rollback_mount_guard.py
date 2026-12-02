"""Mount protection during restore rollback."""

from pathlib import Path

import pytest

import installer.restore_mount_guard as guard

from installer.restore_exchange import (
    ReversibleExchange,
    RestoreRollbackError,
)

from installer.restore_move_ledger import (
    RestoreMoveLedger,
    _validate_sequence,
)

from installer.restore_rollback_resume import (
    resume_restore_rollback,
    RestoreRollbackResumeError,
)


@pytest.fixture
def roots(tmp_path):
    result = tuple(
        tmp_path / name
        for name in (
            "target",
            "incoming",
            "rollback",
            "control",
        )
    )

    for root in result:
        root.mkdir(mode=0o700)

    return result


def prepare(roots, *, persistent=False):
    target, incoming, rollback, control = roots

    original = target / "sources"
    replacement = incoming / "sources"

    original.mkdir()
    replacement.mkdir()

    (original / "file").write_text("original")
    (replacement / "file").write_text("restored")

    ledger = (
        RestoreMoveLedger(control)
        if persistent else None
    )

    exchange = ReversibleExchange(
        target,
        incoming,
        rollback,
        ledger=ledger,
    )

    exchange.apply("sources", "replace")

    return exchange, ledger


def simulate_mount(monkeypatch, path):
    monkeypatch.setattr(
        guard,
        "read_mountpoints",
        lambda: frozenset({
            Path("/"),
            path,
        }),
    )


@pytest.mark.parametrize("location", [
    "target",
    "target-nested",
    "incoming",
])
def test_normal_rollback_blocks_mount(
    roots, monkeypatch, location
):
    target, incoming, rollback, _ = roots

    exchange, _ = prepare(roots)

    paths = {
        "target": target / "sources",
        "target-nested": target / "sources/file",
        "incoming": incoming / "sources",
    }

    simulate_mount(
        monkeypatch, paths[location]
    )

    with pytest.raises(RestoreRollbackError):
        exchange.rollback()

    assert (
        target / "sources/file"
    ).read_text() == "restored"

    assert (
        rollback / "sources/file"
    ).read_text() == "original"


@pytest.mark.parametrize("location", [
    "target",
    "target-nested",
    "incoming",
])
def test_persistent_rollback_blocks_mount(
    roots, monkeypatch, location
):
    target, incoming, rollback, _ = roots

    _, ledger = prepare(
        roots, persistent=True
    )

    paths = {
        "target": target / "sources",
        "target-nested": target / "sources/file",
        "incoming": incoming / "sources",
    }

    simulate_mount(
        monkeypatch, paths[location]
    )

    with pytest.raises(
        RestoreRollbackResumeError
    ):
        resume_restore_rollback(
            ledger, target, incoming, rollback
        )

    assert (
        target / "sources/file"
    ).read_text() == "restored"

    assert (
        rollback / "sources/file"
    ).read_text() == "original"

    pending, completed = _validate_sequence(
        ledger.records()
    )

    assert completed


def test_persistent_retry_after_mount_removed(
    roots, monkeypatch
):
    target, incoming, rollback, _ = roots

    _, ledger = prepare(
        roots, persistent=True
    )

    with monkeypatch.context() as patch:
        simulate_mount(
            patch,
            target / "sources/file",
        )

        with pytest.raises(
            RestoreRollbackResumeError
        ):
            resume_restore_rollback(
                ledger, target, incoming, rollback
            )

    result = resume_restore_rollback(
        ledger, target, incoming, rollback
    )

    assert result.ledger_clear

    assert (
        target / "sources/file"
    ).read_text() == "original"

    assert (
        incoming / "sources/file"
    ).read_text() == "restored"

    assert not any(rollback.iterdir())


def test_normal_rollback_without_mount(roots):
    target, incoming, rollback, _ = roots

    exchange, _ = prepare(roots)

    exchange.rollback()

    assert (
        target / "sources/file"
    ).read_text() == "original"

    assert not any(rollback.iterdir())


def test_persistent_rollback_without_mount(roots):
    target, incoming, rollback, _ = roots

    _, ledger = prepare(
        roots, persistent=True
    )

    result = resume_restore_rollback(
        ledger, target, incoming, rollback
    )

    assert result.ledger_clear

    assert (
        target / "sources/file"
    ).read_text() == "original"

    assert not any(rollback.iterdir())


def test_unavailable_mount_information(
    roots, monkeypatch
):
    target, incoming, rollback, _ = roots

    _, ledger = prepare(
        roots, persistent=True
    )

    def unavailable():
        raise guard.RestoreMountGuardError(
            "Mount information unavailable."
        )

    monkeypatch.setattr(
        guard,
        "read_mountpoints",
        unavailable,
    )

    with pytest.raises(
        RestoreRollbackResumeError
    ):
        resume_restore_rollback(
            ledger, target, incoming, rollback
        )

    assert (
        target / "sources/file"
    ).read_text() == "restored"

    assert (
        rollback / "sources/file"
    ).read_text() == "original"
