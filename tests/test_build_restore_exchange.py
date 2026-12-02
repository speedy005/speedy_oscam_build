"""Reversible exchange tests using isolated fixtures."""

import errno
import os

import pytest

import installer.restore_exchange as exchange

from installer.restore_exchange import (
    ReversibleExchange,
    RestoreExchangeError,
    RestoreRollbackError,
)


@pytest.fixture
def roots(tmp_path):
    result = tuple(
        tmp_path / name
        for name in (
            "target", "incoming", "rollback"
        )
    )

    for root in result:
        root.mkdir(mode=0o700)

    return result


def write(root, name, content=b"fixture"):
    path = root / name
    path.write_bytes(content)
    return path


def test_create_and_rollback(roots):
    target, incoming, rollback = roots
    source = write(incoming, "new")

    inode = source.stat().st_ino

    with ReversibleExchange(*roots) as transaction:
        transaction.apply("new", "create")

        assert (target / "new").read_bytes() == b"fixture"
        assert not source.exists()
        assert len(transaction.pending_moves) == 1

    assert not (target / "new").exists()
    assert source.stat().st_ino == inode
    assert not list(rollback.iterdir())


def test_replace_and_rollback(roots):
    target, incoming, rollback = roots

    original = write(target, "file", b"old")
    restored = write(incoming, "file", b"new")

    inode = original.stat().st_ino

    with ReversibleExchange(*roots) as transaction:
        transaction.apply("file", "replace")

        assert original.read_bytes() == b"new"
        assert (rollback / "file").read_bytes() == b"old"
        assert not restored.exists()

    assert original.read_bytes() == b"old"
    assert original.stat().st_ino == inode
    assert restored.read_bytes() == b"new"


def test_remove_and_rollback(roots):
    target, incoming, rollback = roots
    original = write(target, "obsolete")

    with ReversibleExchange(*roots) as transaction:
        transaction.apply("obsolete", "remove")

        assert not original.exists()
        assert (rollback / "obsolete").exists()

    assert original.exists()
    assert not list(rollback.iterdir())


@pytest.mark.parametrize("kind", [
    "file", "directory", "symlink",
])
def test_entry_types(roots, kind):
    target, incoming, rollback = roots

    path = incoming / "entry"

    if kind == "file":
        path.write_bytes(b"new")

    elif kind == "directory":
        path.mkdir()
        write(path, "child")

    else:
        path.symlink_to("missing")

    with ReversibleExchange(*roots) as transaction:
        transaction.apply("entry", "create")

        assert os.path.lexists(target / "entry")
        assert not os.path.lexists(path)

    assert os.path.lexists(path)


def test_directory_replacement(roots):
    target, incoming, rollback = roots

    old = target / "directory"
    old.mkdir()
    write(old, "old")

    new = incoming / "directory"
    new.mkdir()
    write(new, "new")

    with ReversibleExchange(*roots) as transaction:
        transaction.apply("directory", "replace")

        assert (old / "new").exists()
        assert not (old / "old").exists()

    assert (old / "old").exists()
    assert (new / "new").exists()


def test_multiple_operations(roots):
    target, incoming, rollback = roots

    write(target, "replace", b"old")
    write(incoming, "replace", b"new")
    write(target, "remove")
    write(incoming, "create")

    with ReversibleExchange(*roots) as transaction:
        transaction.apply("replace", "replace")
        transaction.apply("remove", "remove")
        transaction.apply("create", "create")

        assert len(transaction.pending_moves) == 4

    assert (target / "replace").read_bytes() == b"old"
    assert (incoming / "replace").read_bytes() == b"new"
    assert (target / "remove").exists()
    assert (incoming / "create").exists()
    assert not list(rollback.iterdir())


@pytest.mark.parametrize("failure_at", [1, 2, 3, 4])
def test_rename_failure(roots, monkeypatch, failure_at):
    target, incoming, rollback = roots

    write(target, "one", b"old-one")
    write(incoming, "one", b"new-one")
    write(target, "two", b"old-two")
    write(incoming, "two", b"new-two")

    real_rename = os.rename
    calls = 0

    def failing_rename(source, destination):
        nonlocal calls
        calls += 1

        if calls == failure_at:
            raise OSError(errno.EIO, "Simulated failure")

        return real_rename(source, destination)

    monkeypatch.setattr(
        exchange.os, "rename", failing_rename
    )

    with pytest.raises(OSError):
        with ReversibleExchange(*roots) as transaction:
            transaction.apply("one", "replace")
            transaction.apply("two", "replace")

    assert (target / "one").read_bytes() == b"old-one"
    assert (target / "two").read_bytes() == b"old-two"
    assert (incoming / "one").read_bytes() == b"new-one"
    assert (incoming / "two").read_bytes() == b"new-two"
    assert not list(rollback.iterdir())


@pytest.mark.parametrize("failure_at", [1, 2, 3, 4])
def test_sync_failure(roots, monkeypatch, failure_at):
    target, incoming, rollback = roots

    write(target, "file", b"old")
    write(incoming, "file", b"new")

    real_sync = exchange._sync_directory
    calls = 0

    def failing_sync(path):
        nonlocal calls
        calls += 1

        if calls == failure_at:
            raise OSError(errno.EIO, "Simulated fsync failure")

        return real_sync(path)

    monkeypatch.setattr(
        exchange, "_sync_directory", failing_sync
    )

    with pytest.raises(OSError):
        with ReversibleExchange(*roots) as transaction:
            transaction.apply("file", "replace")

    assert (target / "file").read_bytes() == b"old"
    assert (incoming / "file").read_bytes() == b"new"


def test_rollback_failure_retains_original(
    roots, monkeypatch
):
    target, incoming, rollback = roots

    write(target, "file", b"old")
    write(incoming, "file", b"new")

    transaction = ReversibleExchange(*roots)
    transaction.apply("file", "replace")

    def fail(*args):
        raise OSError(errno.EIO, "Rollback failure")

    monkeypatch.setattr(exchange.os, "rename", fail)

    with pytest.raises(RestoreRollbackError):
        transaction.rollback()

    assert (rollback / "file").read_bytes() == b"old"
    assert transaction.pending_moves


@pytest.mark.parametrize("name", [
    "",
    ".",
    "..",
    "../outside",
    "/absolute",
    "a/b",
    "a\\b",
    "bad\nname",
])
def test_unsafe_names(roots, name):
    transaction = ReversibleExchange(*roots)

    with pytest.raises(RestoreExchangeError):
        transaction.apply(name, "create")


@pytest.mark.parametrize("name", [
    ".speedy-build-station.lock",
    ".speedy-runtime-state",
    ".speedy-restore-journal.json",
    ".venv",
    ".git",
    "full-backup-archives",
])
def test_protected_entries(roots, name):
    target, incoming, rollback = roots
    path = write(target, name)
    inode = path.stat().st_ino

    with pytest.raises(
        RestoreExchangeError,
        match="Protected",
    ):
        with ReversibleExchange(*roots) as transaction:
            transaction.apply(name, "remove")

    assert path.stat().st_ino == inode
    assert path.read_bytes() == b"fixture"


def test_existing_destination(roots):
    target, incoming, rollback = roots

    write(target, "file", b"old")
    write(incoming, "file", b"new")

    with pytest.raises(RestoreExchangeError):
        with ReversibleExchange(*roots) as transaction:
            transaction.apply("file", "create")

    assert (target / "file").read_bytes() == b"old"


def test_nonempty_rollback_rejected(roots):
    write(roots[2], "existing")

    with pytest.raises(RestoreExchangeError):
        ReversibleExchange(*roots)


def test_overlapping_roots(roots):
    with pytest.raises(RestoreExchangeError):
        ReversibleExchange(
            roots[0], roots[0], roots[2]
        )


def test_exception_inside_context(roots):
    target, incoming, rollback = roots
    write(target, "file", b"old")
    write(incoming, "file", b"new")

    with pytest.raises(RuntimeError):
        with ReversibleExchange(*roots) as transaction:
            transaction.apply("file", "replace")
            raise RuntimeError("Simulated verification failure")

    assert (target / "file").read_bytes() == b"old"
    assert (incoming / "file").read_bytes() == b"new"


def test_root_identity_preserved(roots):
    before = tuple(
        root.stat().st_ino for root in roots
    )

    write(roots[1], "file")

    with ReversibleExchange(*roots) as transaction:
        transaction.apply("file", "create")

    assert tuple(
        root.stat().st_ino for root in roots
    ) == before


def test_no_production_commit(roots):
    transaction = ReversibleExchange(*roots)

    assert not hasattr(transaction, "commit")
