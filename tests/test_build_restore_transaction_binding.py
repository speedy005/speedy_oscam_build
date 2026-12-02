"""Persistent restore transaction binding tests."""

import os

import pytest

from installer.restore_transaction_binding import (
    BINDING_NAME,
    RestoreTransactionBindingError,
    create_restore_binding,
    verify_restore_binding,
)


TRANSACTION_ID = "a" * 32


@pytest.fixture
def layout(tmp_path):
    control = tmp_path / TRANSACTION_ID
    control.mkdir(mode=0o700)

    exchanges = []

    for scope in ("program", "runtime"):
        roots = (
            control / scope,
            tmp_path / scope,
            tmp_path / (scope + "-incoming"),
            tmp_path / (scope + "-rollback"),
        )

        for root in roots:
            root.mkdir(mode=0o700)

        exchanges.append(roots)

    return control, TRANSACTION_ID, tuple(exchanges)


def test_create_and_verify(layout):
    digest = create_restore_binding(*layout)

    assert len(digest) == 64
    assert verify_restore_binding(*layout) == digest


def test_private_binding_file(layout):
    create_restore_binding(*layout)

    path = layout[0] / BINDING_NAME

    assert path.stat().st_mode & 0o777 == 0o600
    assert path.stat().st_nlink == 1
    assert path.stat().st_uid == os.geteuid()


def test_missing_binding(layout):
    with pytest.raises(
        RestoreTransactionBindingError
    ):
        verify_restore_binding(*layout)


def test_existing_binding_not_overwritten(layout):
    create_restore_binding(*layout)

    path = layout[0] / BINDING_NAME
    original = path.read_bytes()

    with pytest.raises(
        RestoreTransactionBindingError
    ):
        create_restore_binding(*layout)

    assert path.read_bytes() == original


@pytest.mark.parametrize("scope", [0, 1])
@pytest.mark.parametrize("role", [0, 1, 2, 3])
def test_replaced_directory_rejected(
    layout, scope, role
):
    create_restore_binding(*layout)

    path = layout[2][scope][role]

    path.rename(
        path.with_name(path.name + "-original")
    )

    path.mkdir(mode=0o700)

    with pytest.raises(
        RestoreTransactionBindingError,
        match="mismatch",
    ):
        verify_restore_binding(*layout)


def test_wrong_transaction_identifier(layout):
    create_restore_binding(*layout)

    control, _, exchanges = layout

    with pytest.raises(
        RestoreTransactionBindingError
    ):
        verify_restore_binding(
            control, "b" * 32, exchanges
        )


def test_tampered_binding(layout):
    create_restore_binding(*layout)

    path = layout[0] / BINDING_NAME
    path.write_bytes(b"invalid\n")

    with pytest.raises(
        RestoreTransactionBindingError
    ):
        verify_restore_binding(*layout)


def test_symlink_binding_rejected(layout):
    create_restore_binding(*layout)

    path = layout[0] / BINDING_NAME
    original = path.with_name("original.json")

    path.rename(original)
    path.symlink_to(original)

    with pytest.raises(
        RestoreTransactionBindingError
    ):
        verify_restore_binding(*layout)


def test_hardlink_binding_rejected(layout):
    create_restore_binding(*layout)

    path = layout[0] / BINDING_NAME

    os.link(
        path, path.with_name("duplicate.json")
    )

    with pytest.raises(
        RestoreTransactionBindingError
    ):
        verify_restore_binding(*layout)


def test_changed_permissions_rejected(layout):
    create_restore_binding(*layout)

    layout[2][0][1].chmod(0o755)

    with pytest.raises(
        RestoreTransactionBindingError
    ):
        verify_restore_binding(*layout)


def test_binding_permissions_rejected(layout):
    create_restore_binding(*layout)

    (layout[0] / BINDING_NAME).chmod(0o644)

    with pytest.raises(
        RestoreTransactionBindingError
    ):
        verify_restore_binding(*layout)


def test_exchange_order_independent(layout):
    digest = create_restore_binding(*layout)

    control, identifier, exchanges = layout

    assert verify_restore_binding(
        control,
        identifier,
        tuple(reversed(exchanges)),
    ) == digest


def test_overlapping_directories_rejected(layout):
    control, identifier, exchanges = layout

    with pytest.raises(
        RestoreTransactionBindingError
    ):
        create_restore_binding(
            control,
            identifier,
            (exchanges[0], exchanges[0]),
        )

    assert not (control / BINDING_NAME).exists()


def test_directory_content_can_change(layout):
    digest = create_restore_binding(*layout)

    target = layout[2][0][1]

    (target / "VERSION").write_text("restored")

    assert verify_restore_binding(*layout) == digest


def test_verification_preserves_binding(layout):
    create_restore_binding(*layout)

    path = layout[0] / BINDING_NAME

    before = path.stat()
    raw = path.read_bytes()

    verify_restore_binding(*layout)

    after = path.stat()

    assert path.read_bytes() == raw
    assert before.st_ino == after.st_ino
    assert before.st_mtime_ns == after.st_mtime_ns
