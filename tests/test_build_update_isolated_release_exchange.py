"""Real disposable release file exchange tests."""

from dataclasses import replace
from pathlib import Path

import pytest

from tests.test_build_update_target_release import (
    target_fixture,
)

from updater.isolated_release_exchange import (
    IsolatedReleaseExchangeError,
    rehearse_release_exchange,
    require_production_exchange,
)


def run_exchange(fixture, **overrides):
    plan, record, old, new, release = fixture

    arguments = {
        "plan": plan,
        "record": record,
        "installed_document": old,
        "available_document": new,
        "release": release,
        "previous_source": (
            Path(record.program_root).parent / "old"
        ),
        "confirmed": True,
    }

    arguments.update(overrides)

    return rehearse_release_exchange(**arguments)


def test_real_isolated_exchange(target_fixture):
    result = run_exchange(target_fixture)

    assert result.previous_version == "1.0.0"
    assert result.current_version == "1.1.0"
    assert result.added_count == 1
    assert result.replaced_count == 2
    assert result.removed_count == 1

    assert result.isolated_exchange_completed is True
    assert result.target_manifest_verified is True
    assert result.protected_test_data_preserved is True

    for field in (
        "production_exchange_performed",
        "backup_reverified",
        "rollback_verified",
        "runtime_reserved",
        "release_authentication_verified",
        "network_performed",
        "update_authorized",
        "production_authorized",
    ):
        assert getattr(result, field) is False


def test_source_trees_unchanged(target_fixture):
    _, record, _, _, release = target_fixture

    old = Path(record.program_root).parent / "old"

    def snapshot(root):
        return {
            path.relative_to(root): (
                path.read_bytes(),
                path.stat().st_ino,
                path.stat().st_mode,
                path.stat().st_mtime_ns,
            )
            for path in root.rglob("*")
            if path.is_file()
        }

    before_old = snapshot(old)
    before_new = snapshot(release.root)

    run_exchange(target_fixture)

    assert snapshot(old) == before_old
    assert snapshot(release.root) == before_new

    assert not Path(record.program_root).exists()
    assert not Path(record.runtime_root).exists()
    assert not Path(record.archive_root).exists()


@pytest.mark.parametrize(
    "confirmation", [False, None, 1, "yes"]
)
def test_confirmation_required(
    target_fixture, confirmation
):
    with pytest.raises(IsolatedReleaseExchangeError):
        run_exchange(
            target_fixture,
            confirmed=confirmation,
        )


@pytest.mark.parametrize(
    "relative",
    [
        "VERSION",
        "app/changed.py",
        "app/removed.py",
        "app/main.py",
    ],
)
def test_modified_previous_source(
    target_fixture, relative
):
    _, record, _, _, _ = target_fixture

    old = Path(record.program_root).parent / "old"

    (old / relative).write_bytes(b"modified")

    with pytest.raises(IsolatedReleaseExchangeError):
        run_exchange(target_fixture)


@pytest.mark.parametrize(
    "relative",
    [
        "VERSION",
        "app/added.py",
        "app/changed.py",
        "app/main.py",
    ],
)
def test_modified_target_source(
    target_fixture, relative
):
    release = target_fixture[-1]

    (release.root / relative).write_bytes(b"modified")

    with pytest.raises(IsolatedReleaseExchangeError):
        run_exchange(target_fixture)


def test_target_cannot_be_previous_source(
    target_fixture
):
    with pytest.raises(IsolatedReleaseExchangeError):
        run_exchange(
            target_fixture,
            previous_source=target_fixture[-1].root,
        )


def test_symlink_previous_source(
    target_fixture
):
    _, record, _, _, _ = target_fixture

    root = Path(record.program_root).parent
    alias = root / "old-alias"

    alias.symlink_to(
        root / "old",
        target_is_directory=True,
    )

    with pytest.raises(IsolatedReleaseExchangeError):
        run_exchange(
            target_fixture,
            previous_source=alias,
        )


def test_modified_exchange_plan(target_fixture):
    plan = target_fixture[0]

    changed = replace(
        plan,
        exchange_authorized=True,
    )

    with pytest.raises(IsolatedReleaseExchangeError):
        run_exchange(
            target_fixture,
            plan=changed,
        )


def test_repeatable_rehearsal(target_fixture):
    first = run_exchange(target_fixture)
    second = run_exchange(target_fixture)

    assert first == second


@pytest.mark.parametrize("authorized", [False, True])
def test_production_exchange_blocked(
    target_fixture, authorized
):
    result = run_exchange(target_fixture)

    changed = replace(
        result,
        production_authorized=authorized,
        update_authorized=authorized,
    )

    with pytest.raises(IsolatedReleaseExchangeError):
        require_production_exchange(changed)



def test_complete_protected_inventory(target_fixture):
    result = run_exchange(target_fixture)

    assert result.protected_inventory_verified is True
    assert result.retired_files_absent is True
    assert result.unchanged_file_identity_verified is True
    assert result.complete_program_inventory_verified is True
    assert result.release_permissions_verified is False


def test_protected_inventory_detects_content_change(tmp_path):
    from updater.isolated_release_exchange import (
        _snapshot_protected_tree,
    )

    path = tmp_path / "fixture"
    path.write_bytes(b"original")

    before = _snapshot_protected_tree(tmp_path)

    path.write_bytes(b"modified")

    assert _snapshot_protected_tree(tmp_path) != before


def test_protected_inventory_detects_added_file(tmp_path):
    from updater.isolated_release_exchange import (
        _snapshot_protected_tree,
    )

    before = _snapshot_protected_tree(tmp_path)

    (tmp_path / "unexpected").write_bytes(b"x")

    assert _snapshot_protected_tree(tmp_path) != before


def test_protected_inventory_detects_removed_file(tmp_path):
    from updater.isolated_release_exchange import (
        _snapshot_protected_tree,
    )

    path = tmp_path / "fixture"
    path.write_bytes(b"x")

    before = _snapshot_protected_tree(tmp_path)

    path.unlink()

    assert _snapshot_protected_tree(tmp_path) != before


def test_protected_inventory_detects_permission_change(tmp_path):
    from updater.isolated_release_exchange import (
        _snapshot_protected_tree,
    )

    path = tmp_path / "fixture"
    path.write_bytes(b"x")
    path.chmod(0o600)

    before = _snapshot_protected_tree(tmp_path)

    path.chmod(0o644)

    assert _snapshot_protected_tree(tmp_path) != before


@pytest.mark.parametrize(
    "kind", ["symlink", "hardlink", "fifo"]
)
def test_unsafe_protected_inventory(tmp_path, kind):
    import os

    from updater.isolated_release_exchange import (
        _snapshot_protected_tree,
    )

    target = tmp_path / "target"
    target.write_bytes(b"x")

    path = tmp_path / "unsafe"

    if kind == "symlink":
        path.symlink_to(target)
    elif kind == "hardlink":
        path.hardlink_to(target)
    else:
        os.mkfifo(path)

    with pytest.raises(IsolatedReleaseExchangeError):
        _snapshot_protected_tree(tmp_path)


@pytest.mark.parametrize(
    "relative",
    [
        ".venv/fixture",
        "backups/fixture",
        "../runtime/settings.json",
        "../patch-manager-fixture/fixture.py",
    ],
)
def test_protected_mutation_aborts_exchange(
    target_fixture, monkeypatch, relative
):
    import updater.isolated_release_exchange as exchange

    original = exchange._verify_program_inventory

    def mutate(program, manifest):
        result = original(program, manifest)

        (program / relative).write_bytes(b"modified")

        return result

    monkeypatch.setattr(
        exchange,
        "_verify_program_inventory",
        mutate,
    )

    with pytest.raises(IsolatedReleaseExchangeError):
        run_exchange(target_fixture)


@pytest.mark.parametrize(
    "relative",
    ["unexpected.py", "app/unexpected.py"],
)
def test_unexpected_program_file_aborts(
    target_fixture, monkeypatch, relative
):
    import updater.isolated_release_exchange as exchange

    original = exchange._verify_program_inventory

    def mutate(program, manifest):
        (program / relative).write_bytes(b"unexpected")

        return original(program, manifest)

    monkeypatch.setattr(
        exchange,
        "_verify_program_inventory",
        mutate,
    )

    with pytest.raises(IsolatedReleaseExchangeError):
        run_exchange(target_fixture)


def test_unexpected_empty_directory_aborts(
    target_fixture, monkeypatch
):
    import updater.isolated_release_exchange as exchange

    original = exchange._verify_program_inventory

    def mutate(program, manifest):
        (program / "unexpected").mkdir()

        return original(program, manifest)

    monkeypatch.setattr(
        exchange,
        "_verify_program_inventory",
        mutate,
    )

    with pytest.raises(IsolatedReleaseExchangeError):
        run_exchange(target_fixture)


def test_retired_empty_directories_removed(tmp_path):
    from types import SimpleNamespace

    from updater.isolated_release_exchange import (
        _prune_retired_directories,
    )

    retired = tmp_path / "old" / "nested"
    retired.mkdir(parents=True)

    preserved = tmp_path / "app"
    preserved.mkdir()

    previous = SimpleNamespace(
        files=(
            SimpleNamespace(path="old/nested/file.py"),
            SimpleNamespace(path="app/main.py"),
        )
    )

    available = SimpleNamespace(
        files=(
            SimpleNamespace(path="app/main.py"),
        )
    )

    _prune_retired_directories(
        tmp_path, previous, available
    )

    assert not (tmp_path / "old").exists()
    assert preserved.is_dir()


def test_nonempty_retired_directory_not_deleted(tmp_path):
    from types import SimpleNamespace

    from updater.isolated_release_exchange import (
        _prune_retired_directories,
    )

    retired = tmp_path / "old"
    retired.mkdir()

    protected = retired / "unexpected"
    protected.write_bytes(b"preserve")

    previous = SimpleNamespace(
        files=(
            SimpleNamespace(path="old/file.py"),
        )
    )

    available = SimpleNamespace(files=())

    with pytest.raises(OSError):
        _prune_retired_directories(
            tmp_path, previous, available
        )

    assert protected.read_bytes() == b"preserve"
