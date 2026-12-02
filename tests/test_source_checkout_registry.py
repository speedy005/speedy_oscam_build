from pathlib import Path

import pytest

from app.api.schemas.source import SourceCreate, SourceType
from app.services.source_manager import registry


@pytest.fixture
def isolated_registry(tmp_path, monkeypatch):
    monkeypatch.setattr(registry, "REGISTRY_FILE", tmp_path / "sources.json")
    monkeypatch.setattr(
        "app.services.source_manager.checkout.SOURCE_DIR",
        tmp_path / "managed",
    )
    return tmp_path


def test_record_source_checkout_success(isolated_registry, monkeypatch):
    from app.services.source_manager import checkout

    monkeypatch.setattr(checkout, "managed_checkout_path",
                        lambda source: isolated_registry / "managed" / source.id)

    source = registry.register_source(
        SourceCreate(
            name="oscam-git",
            source_type=SourceType.GIT,
            url="https://example.org/oscam.git",
        )
    )

    destination = isolated_registry / "managed" / source.id
    destination.mkdir(parents=True)

    monkeypatch.setattr(
        "app.services.source_manager.revisions.get_git_head_commit",
        lambda path: "a" * 40,
    )

    updated = registry.record_source_checkout(source.id, destination)
    assert updated.commit_hash == "a" * 40
    assert registry.get_source(source.id).commit_hash == "a" * 40

    assert updated.checkout_path == str(destination.resolve())
    assert updated.status == "ready"
    assert registry.get_source(source.id).checkout_path == str(destination.resolve())
    assert registry.get_source(source.id).status == "ready"


def test_record_source_checkout_rejects_duplicate(isolated_registry, monkeypatch):
    from app.services.source_manager import checkout

    monkeypatch.setattr(checkout, "managed_checkout_path",
                        lambda source: isolated_registry / "managed" / source.id)

    source = registry.register_source(
        SourceCreate(
            name="oscam-svn",
            source_type=SourceType.SVN,
            url="https://example.org/oscam/trunk",
        )
    )

    destination = isolated_registry / "managed" / source.id
    destination.mkdir(parents=True)

    registry.record_source_checkout(source.id, destination)

    with pytest.raises(registry.SourceRegistryError, match="bereits"):
        registry.record_source_checkout(source.id, destination)


def test_record_source_checkout_rejects_missing_directory(
    isolated_registry, monkeypatch
):
    from app.services.source_manager import checkout

    monkeypatch.setattr(checkout, "managed_checkout_path",
                        lambda source: isolated_registry / "managed" / source.id)

    source = registry.register_source(
        SourceCreate(
            name="oscam-missing",
            source_type=SourceType.GIT,
            url="https://example.org/oscam.git",
        )
    )

    destination = isolated_registry / "managed" / source.id

    with pytest.raises(registry.SourceRegistryError, match="nicht vorhanden"):
        registry.record_source_checkout(source.id, destination)

    assert registry.get_source(source.id).status == "registered"
    assert registry.get_source(source.id).checkout_path is None


def test_record_source_revision_persists_without_changing_other_fields(
    tmp_path, monkeypatch
):
    from app.services.source_manager import registry
    from app.api.schemas.source import SourceCreate, SourceType

    registry_file = tmp_path / "sources.json"
    monkeypatch.setattr(registry, "REGISTRY_FILE", registry_file)

    source = registry.register_source(
        SourceCreate(
            name="Revision_Persistence",
            source_type=SourceType.GIT,
            url="https://example.org/oscam.git",
        )
    )

    from app.services.source_manager import checkout as checkout_module

    managed_dir = tmp_path / "managed"
    monkeypatch.setattr(checkout_module, "SOURCE_DIR", managed_dir)

    checkout = checkout_module.managed_checkout_path(source, source_dir=managed_dir)
    checkout.mkdir(parents=True)

    monkeypatch.setattr(
        "app.services.source_manager.revisions.get_git_head_commit",
        lambda path: "a" * 40,
    )

    ready = registry.record_source_checkout(source.id, checkout)
    assert ready.commit_hash == "a" * 40

    monkeypatch.setattr(
        "app.services.source_manager.revisions.get_git_head_commit",
        lambda path: "b" * 40,
    )

    updated = registry.record_source_revision(
        source.id,
        "branch:development",
    )

    assert updated.revision == "branch:development"
    assert updated.commit_hash == "b" * 40
    assert updated.id == ready.id
    assert updated.name == ready.name
    assert updated.url == ready.url
    assert updated.checkout_path == ready.checkout_path
    assert updated.status == "ready"

    # Erneut von der Festplatte lesen, nicht nur das Rückgabeobjekt prüfen.
    persisted = registry.get_source(source.id)

    assert persisted.revision == "branch:development"
    assert persisted.checkout_path == ready.checkout_path
    assert persisted.status == "ready"
    assert registry_file.is_file()
