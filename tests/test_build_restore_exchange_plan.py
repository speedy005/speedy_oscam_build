"""Regression tests for non-destructive restore planning."""

import pytest

from installer.restore_exchange_plan import (
    RestoreExchangePlanError,
    plan_restore_exchange,
)


@pytest.fixture
def roots(tmp_path):
    result = tuple(
        tmp_path / name
        for name in (
            "program",
            "runtime",
            "restored-program",
            "restored-runtime",
        )
    )

    for root in result:
        root.mkdir(mode=0o700)

    return result


def write(root, name, content=b"fixture"):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def action(result, scope, path):
    return next(
        item for item in result.actions
        if item.scope == scope and item.path == path
    )


def test_empty(roots):
    result = plan_restore_exchange(*roots)
    assert result.actions == ()


@pytest.mark.parametrize("scope,index", [
    ("program", 0),
    ("runtime", 1),
])
@pytest.mark.parametrize("operation", [
    "create", "replace", "remove", "unchanged",
])
def test_file_operations(roots, scope, index, operation):
    if operation != "create":
        write(roots[index], "file", b"old")

    if operation != "remove":
        write(
            roots[index + 2],
            "file",
            b"old" if operation == "unchanged" else b"new",
        )

    result = plan_restore_exchange(*roots)

    assert action(
        result, scope, "file"
    ).operation == operation

    assert getattr(result, operation + "_count") == 1


def test_permission_change(roots):
    write(roots[0], "script").chmod(0o600)
    write(roots[2], "script").chmod(0o700)

    result = plan_restore_exchange(*roots)

    assert action(
        result, "program", "script"
    ).operation == "replace"


def test_directory_creation(roots):
    (roots[2] / "empty").mkdir()

    result = plan_restore_exchange(*roots)

    assert action(
        result, "program", "empty"
    ).restored_kind == "directory"


def test_directory_removal(roots):
    (roots[0] / "empty").mkdir()

    result = plan_restore_exchange(*roots)

    assert result.remove_count == 1


def test_file_to_directory(roots):
    write(roots[0], "entry")
    (roots[2] / "entry").mkdir()

    result = plan_restore_exchange(*roots)

    item = action(result, "program", "entry")

    assert item.previous_kind == "file"
    assert item.restored_kind == "directory"
    assert item.operation == "replace"


def test_directory_to_file(roots):
    (roots[0] / "entry").mkdir()
    write(roots[2], "entry")

    result = plan_restore_exchange(*roots)

    item = action(result, "program", "entry")

    assert item.previous_kind == "directory"
    assert item.restored_kind == "file"


def test_symlink_change(roots):
    for root in (roots[0], roots[2]):
        write(root, "one")
        write(root, "two")

    (roots[0] / "link").symlink_to("one")
    (roots[2] / "link").symlink_to("two")

    result = plan_restore_exchange(*roots)

    assert action(
        result, "program", "link"
    ).operation == "replace"


@pytest.mark.parametrize("index,name", [
    (0, ".venv/bin/python"),
    (0, ".git/config"),
    (0, "full-backup-archives/backup.tar.gz"),
    (1, "full-backup-archives/backup.tar.gz"),
    (1, ".speedy-build-station.lock"),
    (1, ".speedy-runtime-state"),
])
def test_preserved_entries(roots, index, name):
    path = write(roots[index], name)
    before = path.stat().st_ino

    result = plan_restore_exchange(*roots)

    assert not result.actions
    assert path.read_bytes() == b"fixture"
    assert path.stat().st_ino == before


@pytest.mark.parametrize("index,name", [
    (2, ".venv/bin/python"),
    (2, ".git/config"),
    (2, "full-backup-archives/backup.tar.gz"),
    (3, ".speedy-build-station.lock"),
    (3, ".speedy-runtime-state"),
    (3, "full-backup-archives/backup.tar.gz"),
])
def test_excluded_restore_rejected(roots, index, name):
    write(roots[index], name)

    with pytest.raises(RestoreExchangePlanError):
        plan_restore_exchange(*roots)


@pytest.mark.parametrize("replacement", [
    "missing", "file",
])
def test_nested_preserved_conflict(roots, replacement):
    path = write(
        roots[0],
        "app/__pycache__/fixture.pyc",
    )

    if replacement == "file":
        write(roots[2], "app")

    with pytest.raises(
        RestoreExchangePlanError,
        match="preserved data",
    ):
        plan_restore_exchange(*roots)

    assert path.read_bytes() == b"fixture"


def test_retained_directory(roots):
    path = write(
        roots[0],
        "app/__pycache__/fixture.pyc",
    )

    write(roots[0], "app/main.py", b"old")
    write(roots[2], "app/main.py", b"new")

    result = plan_restore_exchange(*roots)

    assert result.replace_count == 1
    assert path.read_bytes() == b"fixture"


def test_configuration_backups_included(roots):
    write(roots[1], "backups/config.json", b"old")
    write(roots[3], "backups/config.json", b"new")

    result = plan_restore_exchange(*roots)

    assert action(
        result, "runtime", "backups/config.json"
    ).operation == "replace"


def test_overlapping_roots(roots):
    with pytest.raises(
        RestoreExchangePlanError,
        match="overlap",
    ):
        plan_restore_exchange(
            roots[0], roots[1], roots[0], roots[3]
        )


def test_deterministic(roots):
    write(roots[0], "z")
    write(roots[2], "a")

    assert (
        plan_restore_exchange(*roots)
        == plan_restore_exchange(*roots)
    )


def test_no_modification(roots):
    old = write(roots[0], "file", b"old")
    new = write(roots[2], "file", b"new")

    before = (old.stat(), new.stat())

    plan_restore_exchange(*roots)

    assert old.read_bytes() == b"old"
    assert new.read_bytes() == b"new"

    assert old.stat().st_ino == before[0].st_ino
    assert new.stat().st_ino == before[1].st_ino


def test_authorization_flags(roots):
    result = plan_restore_exchange(*roots)

    assert result.preparation_only is True
    assert result.restore_authorized is False
    assert result.rollback_performed is False
    assert result.production_modified is False
