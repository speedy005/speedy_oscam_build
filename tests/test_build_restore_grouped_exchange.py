"""Grouped exchange planning and nested transaction tests."""

import pytest

from installer.restore_grouped_exchange import (
    prepare_grouped_exchange,
    RestoreGroupedExchangeError,
)

from installer.restore_transaction_flow import (
    _run_isolated_transaction,
)

from pathlib import Path
from tempfile import TemporaryDirectory

from installer.restore_journal import (
    inspect_restore_journal,
)

from installer.restore_completion import (
    verify_restore_completion,
)


@pytest.fixture
def sandbox():
    with TemporaryDirectory(
        prefix="speedy-restore-integration-"
    ) as directory:
        root = Path(directory).resolve()

        for name in (
            "program",
            "runtime",
            "restored-program",
            "restored-runtime",
            "control",
        ):
            (root / name).mkdir(mode=0o700)

        (root / "program/VERSION").write_text(
            "1.0.0\n"
        )

        (root / "runtime/settings.json").write_text(
            "original\n"
        )

        (root / "restored-program/VERSION").write_text(
            "2.0.0\n"
        )

        (root / "restored-runtime/settings.json").write_text(
            "restored\n"
        )

        yield root


def verify(sandbox):
    journal = inspect_restore_journal(
        sandbox / "runtime"
    )

    control = (
        sandbox / "control"
        / journal.transaction_id
    )

    exchanges = tuple(
        (
            control / scope,
            sandbox / scope,
            sandbox / ("restored-" + scope),
            sandbox / (scope + "-rollback"),
        )
        for scope in ("program", "runtime")
    )

    return verify_restore_completion(
        sandbox / "program",
        sandbox / "runtime",
        control,
        exchanges,
        transaction_id=journal.transaction_id,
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


def write(root, relative, content):
    path = root / relative
    path.parent.mkdir(
        parents=True, exist_ok=True
    )
    path.write_text(content)
    return path


def test_empty_plan(roots):
    assert prepare_grouped_exchange(*roots) == ()


def test_nested_create_grouped(roots):
    write(roots[3], "sources/tree/a", "a")
    write(roots[3], "sources/tree/b", "b")

    actions = prepare_grouped_exchange(*roots)

    assert len(actions) == 1
    assert actions[0].scope == "runtime"
    assert actions[0].path == "sources"
    assert actions[0].operation == "create"


def test_nested_replace_grouped(roots):
    write(roots[1], "sources/tree/a", "old")
    write(roots[3], "sources/tree/a", "new")

    actions = prepare_grouped_exchange(*roots)

    assert len(actions) == 1
    assert actions[0].operation == "replace"


def test_nested_remove_grouped(roots):
    write(roots[1], "sources/tree/a", "old")

    actions = prepare_grouped_exchange(*roots)

    assert len(actions) == 1
    assert actions[0].operation == "remove"


def test_unchanged_tree(roots):
    write(roots[1], "sources/tree/a", "same")
    write(roots[3], "sources/tree/a", "same")

    assert prepare_grouped_exchange(*roots) == ()


def test_protected_nested_cache(roots):
    write(roots[0], "app/module.py", "old")
    write(roots[2], "app/module.py", "new")

    cache = roots[0] / "app/__pycache__"
    cache.mkdir()

    with pytest.raises(
        RestoreGroupedExchangeError,
        match="protected",
    ):
        prepare_grouped_exchange(*roots)

    assert cache.is_dir()


def test_configuration_backup_not_excluded(roots):
    write(
        roots[1],
        "backups/config/settings.tar.gz",
        "original",
    )

    write(
        roots[3],
        "backups/config/settings.tar.gz",
        "restored",
    )

    actions = prepare_grouped_exchange(*roots)

    assert len(actions) == 1
    assert actions[0].path == "backups"
    assert actions[0].operation == "replace"


def test_nested_transaction(sandbox):
    write(
        sandbox / "runtime",
        "sources/tree/old",
        "original",
    )

    write(
        sandbox / "restored-runtime",
        "sources/tree/new",
        "restored",
    )

    result = _run_isolated_transaction(sandbox)

    assert result.state == "committed"

    assert not (
        sandbox / "runtime/sources/tree/old"
    ).exists()

    assert (
        sandbox / "runtime/sources/tree/new"
    ).read_text() == "restored"

    assert verify(sandbox).manifest_verified


@pytest.mark.parametrize("scope", [
    "program",
    "runtime",
])
def test_nested_rollback(sandbox, scope):
    original = write(
        sandbox / scope,
        "tree/subdir/file",
        "original",
    )

    write(
        sandbox / ("restored-" + scope),
        "tree/subdir/file",
        "replacement",
    )

    original_inode = original.stat().st_ino

    def fail(phase, completed, total):
        if completed == total:
            raise RuntimeError("Injected interruption")

    with pytest.raises(
        RuntimeError,
        match="Injected interruption",
    ):
        _run_isolated_transaction(
            sandbox, progress=fail
        )

    assert original.read_text() == "original"
    assert original.stat().st_ino == original_inode
    assert verify(sandbox).state == "rolled_back"


def test_nested_symlink(sandbox):
    restored = sandbox / "restored-runtime"

    write(
        restored,
        "sources/tree/file",
        "content",
    )

    (
        restored / "sources/tree/alias"
    ).symlink_to("file")

    _run_isolated_transaction(sandbox)

    alias = (
        sandbox / "runtime/sources/tree/alias"
    )

    assert alias.is_symlink()
    assert alias.read_text() == "content"
    assert verify(sandbox).manifest_verified


def test_directory_mode_preserved(sandbox):
    directory = (
        sandbox / "restored-runtime/profiles"
    )

    directory.mkdir(mode=0o750)

    _run_isolated_transaction(sandbox)

    assert (
        sandbox / "runtime/profiles"
    ).stat().st_mode & 0o777 == 0o750

    assert verify(sandbox).manifest_verified


def test_configuration_backup_transaction(sandbox):
    write(
        sandbox / "runtime",
        "backups/config.tar.gz",
        "old backup",
    )

    write(
        sandbox / "restored-runtime",
        "backups/config.tar.gz",
        "restored backup",
    )

    _run_isolated_transaction(sandbox)

    assert (
        sandbox / "runtime/backups/config.tar.gz"
    ).read_text() == "restored backup"

    assert verify(sandbox).manifest_verified


def test_planning_is_read_only(roots):
    path = write(
        roots[1],
        "sources/tree/file",
        "original",
    )

    before = path.stat()

    prepare_grouped_exchange(*roots)

    after = path.stat()

    assert before.st_ino == after.st_ino
    assert before.st_mtime_ns == after.st_mtime_ns
    assert path.read_text() == "original"


def test_unchanged_protected_tree(roots):
    write(roots[0], "app/module.py", "same")
    write(roots[2], "app/module.py", "same")

    cache = roots[0] / "app/__pycache__"
    cache.mkdir()

    assert prepare_grouped_exchange(*roots) == ()
    assert cache.is_dir()


def test_only_changed_group_exchanged(roots):
    write(roots[1], "sources/tree/file", "same")
    write(roots[3], "sources/tree/file", "same")

    write(roots[1], "profiles/default.json", "old")
    write(roots[3], "profiles/default.json", "new")

    actions = prepare_grouped_exchange(*roots)

    assert len(actions) == 1
    assert actions[0].scope == "runtime"
    assert actions[0].path == "profiles"
    assert actions[0].operation == "replace"
