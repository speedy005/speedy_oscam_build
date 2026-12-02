"""Protected release exchange planning tests."""

from dataclasses import replace
import hashlib

import pytest

from installer.release_archive import REQUIRED_FILES

from installer.release_manifest import (
    FileRecord,
    ReleaseManifest,
    manifest_bytes,
)

from updater.release_identity import ReleaseIdentity

from updater.update_preparation_storage import (
    UpdatePreparationRecord,
)

from updater.release_exchange_plan import (
    ReleaseExchangePlanError,
    create_release_exchange_plan,
    verify_release_exchange_plan,
    require_release_exchange_authorization,
)


def file_record(path, content):
    return FileRecord(
        path,
        len(content),
        hashlib.sha256(content).hexdigest(),
    )


def documents(old_extra=None, new_extra=None):
    old = {
        path: b"unchanged"
        for path in REQUIRED_FILES
    }

    new = dict(old)

    old["VERSION"] = b"1.0.0\n"
    new["VERSION"] = b"1.1.0\n"

    old["app/changed.py"] = b"old"
    new["app/changed.py"] = b"new content"

    old["app/removed.py"] = b"removed"
    new["app/added.py"] = b"added"

    old.update(old_extra or {})
    new.update(new_extra or {})

    return tuple(
        manifest_bytes(
            ReleaseManifest(
                version,
                tuple(
                    file_record(path, content)
                    for path, content in sorted(
                        entries.items()
                    )
                ),
            )
        )
        for version, entries in (
            ("1.0.0", old),
            ("1.1.0", new),
        )
    )


def make_record(tmp_path, old, new):
    return UpdatePreparationRecord(
        transaction_id="a" * 32,
        program_root=str(
            tmp_path / "speedy_oscam_build"
        ),
        runtime_root=str(tmp_path / "runtime"),
        archive_root=str(tmp_path / "archives"),
        installed=ReleaseIdentity(
            version="1.0.0",
            tag="v1.0.0",
            commit_sha="a" * 40,
            manifest_sha256=hashlib.sha256(
                old
            ).hexdigest(),
        ),
        available=ReleaseIdentity(
            version="1.1.0",
            tag="v1.1.0",
            commit_sha="b" * 40,
            manifest_sha256=hashlib.sha256(
                new
            ).hexdigest(),
        ),
        channel="stable",
        backup_id=(
            "backup-20261128T120000Z-" + "c" * 32
        ),
        archive_sha256="d" * 64,
        backup_manifest_sha256="e" * 64,
        archive_size=4096,
    )


@pytest.fixture
def plan_fixture(tmp_path):
    old, new = documents()

    return make_record(tmp_path, old, new), old, new


def test_complete_exchange_plan(plan_fixture):
    plan = create_release_exchange_plan(*plan_fixture)

    assert plan.added_count == 1
    assert plan.replaced_count == 2
    assert plan.removed_count == 1
    assert plan.unchanged_count == len(REQUIRED_FILES) - 1

    operations = {
        item.path: item
        for item in plan.operations
    }

    assert operations["app/added.py"].action == "add"
    assert operations["app/added.py"].previous is None

    assert operations["app/changed.py"].action == "replace"

    assert operations["app/removed.py"].action == "remove"
    assert operations["app/removed.py"].incoming is None

    assert operations["app/main.py"].action == "keep"

    assert plan.incoming_bytes == (
        len(b"added")
        + len(b"new content")
        + len(b"1.1.0\n")
    )

    assert plan.retired_bytes == (
        len(b"removed")
        + len(b"old")
        + len(b"1.0.0\n")
    )


def test_deterministic_plan(plan_fixture):
    first = create_release_exchange_plan(*plan_fixture)
    second = create_release_exchange_plan(*plan_fixture)

    assert first == second

    paths = [item.path for item in first.operations]

    assert paths == sorted(set(paths))

    assert verify_release_exchange_plan(
        first, *plan_fixture
    ) == first


def test_planning_does_not_create_files(
    tmp_path, plan_fixture
):
    assert not list(tmp_path.iterdir())

    create_release_exchange_plan(*plan_fixture)

    assert not list(tmp_path.iterdir())


def test_non_authorizing_plan(plan_fixture):
    plan = create_release_exchange_plan(*plan_fixture)

    assert plan.planning_only is True
    assert plan.manifests_bound is True

    for field in (
        "installed_files_verified",
        "target_files_verified",
        "backup_reverified",
        "runtime_reserved",
        "release_authentication_verified",
        "exchange_authorized",
        "exchange_performed",
        "network_performed",
        "production_authorized",
    ):
        assert getattr(plan, field) is False


@pytest.mark.parametrize("index", [1, 2])
def test_wrong_manifest_rejected(plan_fixture, index):
    arguments = list(plan_fixture)
    arguments[index] = arguments[3 - index]

    with pytest.raises(ReleaseExchangePlanError):
        create_release_exchange_plan(*arguments)


def test_noncanonical_manifest_rejected(
    tmp_path, plan_fixture
):
    _, old, new = plan_fixture
    new += b"\n"

    record = make_record(tmp_path, old, new)

    with pytest.raises(ReleaseExchangePlanError):
        create_release_exchange_plan(record, old, new)


@pytest.mark.parametrize(
    "old_path,new_path",
    [
        ("app/node", "app/node/child.py"),
        ("app/node/child.py", "app/node"),
        ("app/Feature.py", "app/feature.py"),
        ("app/Feature/old.py", "app/feature/new.py"),
    ],
)
def test_unsafe_path_transition(
    tmp_path, old_path, new_path
):
    old, new = documents(
        {old_path: b"old"},
        {new_path: b"new"},
    )

    record = make_record(tmp_path, old, new)

    with pytest.raises(ReleaseExchangePlanError):
        create_release_exchange_plan(record, old, new)


@pytest.mark.parametrize(
    "field,value",
    [
        ("transaction_id", "b" * 32),
        ("preparation_sha256", "0" * 64),
        ("program_root", "/other/speedy_oscam_build"),
        ("incoming_bytes", 999),
        ("added_count", True),
        ("planning_only", 1),
        ("backup_reverified", True),
        ("runtime_reserved", True),
        ("exchange_authorized", True),
        ("exchange_performed", True),
        ("production_authorized", True),
        ("operations", ()),
    ],
)
def test_modified_plan_rejected(
    plan_fixture, field, value
):
    plan = create_release_exchange_plan(*plan_fixture)

    modified = replace(plan, **{field: value})

    with pytest.raises(ReleaseExchangePlanError):
        verify_release_exchange_plan(
            modified, *plan_fixture
        )


def test_modified_operation_rejected(plan_fixture):
    plan = create_release_exchange_plan(*plan_fixture)

    first = replace(
        plan.operations[0],
        action="remove",
    )

    modified = replace(
        plan,
        operations=(first,) + plan.operations[1:],
    )

    with pytest.raises(ReleaseExchangePlanError):
        verify_release_exchange_plan(
            modified, *plan_fixture
        )


def test_backup_binding_changed(plan_fixture):
    record, old, new = plan_fixture

    plan = create_release_exchange_plan(*plan_fixture)

    changed = replace(
        record,
        archive_sha256="f" * 64,
    )

    with pytest.raises(ReleaseExchangePlanError):
        verify_release_exchange_plan(
            plan, changed, old, new
        )


@pytest.mark.parametrize("authorized", [False, True])
def test_production_exchange_blocked(
    plan_fixture, authorized
):
    plan = create_release_exchange_plan(*plan_fixture)

    plan = replace(
        plan,
        exchange_authorized=authorized,
        production_authorized=authorized,
    )

    with pytest.raises(ReleaseExchangePlanError):
        require_release_exchange_authorization(plan)
