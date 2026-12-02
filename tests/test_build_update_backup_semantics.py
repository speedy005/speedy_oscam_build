"""Semantic recovery backup verification regression."""

from dataclasses import replace

import pytest

from installer.shared_runtime_reservation import (
    shared_runtime_reservation,
)

from updater.update_backup_semantics import (
    BackupSemanticError,
    verify_backup_semantics,
    reverify_backup_semantics,
    require_semantic_backup_authorization,
)

from tests.test_build_update_recovery_backup import (
    completed,
    locked_fixture,
    real_backup_fixture,
    assert_locked,
)


@pytest.fixture
def semantic_fixture(completed, locked_fixture):
    control, binding, service, _ = completed

    return {
        "control_root": control,
        "binding": binding,
        "service": service,
        "installed_document": (
            locked_fixture[1]["installed_document"]
        ),
    }


def verify(fixture, reservation):
    return verify_backup_semantics(
        **fixture,
        reservation=reservation,
    )


def test_real_semantic_backup(semantic_fixture):
    service = semantic_fixture["service"]

    before = service.catalog()

    with shared_runtime_reservation(
        service.runtime_root
    ) as reservation:
        result = verify(semantic_fixture, reservation)

        assert result.backup_reverified is True
        assert result.current_inventory_verified is True
        assert result.installed_release_verified is True
        assert result.runtime_reserved is True
        assert result.evidence_only is True
        assert result.verified_release_files > 0
        assert result.verified_backup_files > 0
        assert result.verified_backup_bytes > 0

        assert result.rollback_verified is False
        assert result.exchange_authorized is False
        assert result.production_authorized is False

        assert_locked(service.runtime_root)

        assert reverify_backup_semantics(
            **semantic_fixture,
            reservation=reservation,
            evidence=result,
        ) == result

    assert service.catalog() == before


@pytest.mark.parametrize(
    "scope,relative",
    [
        ("program", "VERSION"),
        ("program", "app/rollback_fixture.py"),
        ("runtime", "settings.json"),
        ("runtime", "patches/custom.patch"),
        ("runtime", "profiles/default.json"),
        ("runtime", "binaries/oscam"),
        ("runtime", "logs/build.log"),
    ],
)
@pytest.mark.parametrize(
    "mutation", ["modified", "removed", "permissions"]
)
def test_stale_backup_rejected(
    semantic_fixture, scope, relative, mutation
):
    service = semantic_fixture["service"]

    root = (
        service.program_root
        if scope == "program"
        else service.runtime_root
    )

    path = root / relative

    if mutation == "modified":
        original = path.read_bytes()
        path.write_bytes(
            bytes(value ^ 1 for value in original)
        )

    elif mutation == "removed":
        path.unlink()

    else:
        mode = path.stat().st_mode & 0o777
        path.chmod(mode ^ 0o100)

    with shared_runtime_reservation(
        service.runtime_root
    ) as reservation:
        with pytest.raises(BackupSemanticError):
            verify(semantic_fixture, reservation)

        assert_locked(service.runtime_root)


@pytest.mark.parametrize(
    "scope", ["program", "runtime"]
)
@pytest.mark.parametrize(
    "kind", ["file", "directory", "symlink"]
)
def test_new_inventory_entry_rejected(
    semantic_fixture, scope, kind
):
    service = semantic_fixture["service"]

    root = (
        service.program_root
        if scope == "program"
        else service.runtime_root
    )

    path = root / "new-fixture"

    if kind == "file":
        path.write_bytes(b"new")

    elif kind == "directory":
        path.mkdir()

    else:
        target = (
            "VERSION"
            if scope == "program"
            else "settings.json"
        )
        path.symlink_to(target)

    with shared_runtime_reservation(
        service.runtime_root
    ) as reservation:
        with pytest.raises(BackupSemanticError):
            verify(semantic_fixture, reservation)


def test_invalid_release_document(semantic_fixture):
    service = semantic_fixture["service"]

    semantic_fixture["installed_document"] = b"{}"

    with shared_runtime_reservation(
        service.runtime_root
    ) as reservation:
        with pytest.raises(BackupSemanticError):
            verify(semantic_fixture, reservation)


def test_missing_reservation(semantic_fixture):
    with pytest.raises(BackupSemanticError):
        verify(semantic_fixture, None)


def test_expired_reservation(semantic_fixture):
    service = semantic_fixture["service"]

    with shared_runtime_reservation(
        service.runtime_root
    ) as reservation:
        verify(semantic_fixture, reservation)

    with pytest.raises(BackupSemanticError):
        verify(semantic_fixture, reservation)


def test_foreign_reservation(
    semantic_fixture, tmp_path
):
    from app.core.instance_lock import runtime_instance_lock

    foreign = tmp_path / "foreign-runtime"
    foreign.mkdir(mode=0o700)

    with runtime_instance_lock(
        foreign, create=True
    ):
        pass

    with shared_runtime_reservation(
        foreign
    ) as reservation:
        with pytest.raises(BackupSemanticError):
            verify(semantic_fixture, reservation)


def test_inventory_change_between_checks(
    semantic_fixture, monkeypatch
):
    import updater.update_backup_semantics as module

    service = semantic_fixture["service"]
    original = module.prepare_backup_manifest
    calls = []

    def changed(*args, **kwargs):
        result = original(*args, **kwargs)
        calls.append(True)

        if len(calls) == 1:
            (
                service.runtime_root / "settings.json"
            ).write_bytes(b"changed between checks")

        return result

    monkeypatch.setattr(
        module,
        "prepare_backup_manifest",
        changed,
    )

    with shared_runtime_reservation(
        service.runtime_root
    ) as reservation:
        with pytest.raises(BackupSemanticError):
            verify(semantic_fixture, reservation)

    assert len(calls) == 2


def test_release_file_mismatch(
    semantic_fixture, monkeypatch
):
    import updater.update_backup_semantics as module

    service = semantic_fixture["service"]
    original = module.prepare_backup_manifest

    def changed(*args, **kwargs):
        result = original(*args, **kwargs)

        entries = tuple(
            replace(entry, sha256="f" * 64)
            if entry.scope == "program"
            and entry.relative_path == "VERSION"
            else entry
            for entry in result.entries
        )

        return replace(result, entries=entries)

    monkeypatch.setattr(
        module,
        "prepare_backup_manifest",
        changed,
    )

    with shared_runtime_reservation(
        service.runtime_root
    ) as reservation:
        with pytest.raises(
            BackupSemanticError,
            match="Installed release file differs",
        ):
            verify(semantic_fixture, reservation)


@pytest.mark.parametrize(
    "field",
    [
        "rollback_verified",
        "release_authentication_verified",
        "exchange_authorized",
        "recovery_authorized",
        "startup_authorized",
        "production_authorized",
    ],
)
def test_forged_authorization(
    semantic_fixture, field
):
    service = semantic_fixture["service"]

    with shared_runtime_reservation(
        service.runtime_root
    ) as reservation:
        result = verify(semantic_fixture, reservation)

        forged = replace(result, **{field: True})

        with pytest.raises(BackupSemanticError):
            reverify_backup_semantics(
                **semantic_fixture,
                reservation=reservation,
                evidence=forged,
            )


def test_production_always_blocked(semantic_fixture):
    service = semantic_fixture["service"]

    with shared_runtime_reservation(
        service.runtime_root
    ) as reservation:
        result = verify(semantic_fixture, reservation)

        for value in (result, None, True, {}):
            with pytest.raises(BackupSemanticError):
                require_semantic_backup_authorization(
                    value
                )
