from pathlib import Path

import pytest

from app.api.schemas.source import SourceInfo, SourceType
from app.services.build_engine import source_resolver


def test_local_source_resolves_without_modification(tmp_path, monkeypatch):
    source_dir = tmp_path / "local"
    source_dir.mkdir()
    (source_dir / "Makefile").write_text("all:\\n", encoding="utf-8")

    source = SourceInfo(
        id="local-test",
        name="local-test",
        source_type=SourceType.LOCAL,
        local_path=str(source_dir),
    )
    monkeypatch.setattr(source_resolver, "get_source", lambda _: source)

    assert source_resolver.resolve_build_source(source.id) == source_dir
    assert (source_dir / "Makefile").read_text(encoding="utf-8") == "all:\\n"


def test_missing_local_source_is_rejected(tmp_path, monkeypatch):
    source = SourceInfo(
        id="missing-local",
        name="missing-local",
        source_type=SourceType.LOCAL,
        local_path=str(tmp_path / "missing"),
    )
    monkeypatch.setattr(source_resolver, "get_source", lambda _: source)

    with pytest.raises(source_resolver.BuildSourceError):
        source_resolver.resolve_build_source(source.id)


def test_local_directory_without_source_markers_is_rejected(
    tmp_path, monkeypatch
):
    source_dir = tmp_path / "empty"
    source_dir.mkdir()

    source = SourceInfo(
        id="empty-local",
        name="empty-local",
        source_type=SourceType.LOCAL,
        local_path=str(source_dir),
    )
    monkeypatch.setattr(source_resolver, "get_source", lambda _: source)

    with pytest.raises(source_resolver.BuildSourceError):
        source_resolver.resolve_build_source(source.id)


@pytest.mark.parametrize("source_type", [SourceType.GIT, SourceType.SVN])
def test_ready_managed_checkout_resolves(
    tmp_path, monkeypatch, source_type
):
    from app.services.source_manager import checkout

    managed_dir = tmp_path / "managed"
    monkeypatch.setattr(checkout, "SOURCE_DIR", managed_dir)

    destination = managed_dir / "managed-test"
    destination.mkdir(parents=True)

    source = SourceInfo(
        id="managed-test",
        name="managed-test",
        source_type=source_type,
        checkout_path=str(destination),
        status="ready",
    )
    monkeypatch.setattr(source_resolver, "get_source", lambda _: source)

    assert source_resolver.resolve_build_source(source.id) == destination


def test_unready_checkout_is_rejected(tmp_path, monkeypatch):
    source = SourceInfo(
        id="unready",
        name="unready",
        source_type=SourceType.GIT,
        checkout_path=str(tmp_path / "unready"),
        status="registered",
    )
    monkeypatch.setattr(source_resolver, "get_source", lambda _: source)

    with pytest.raises(source_resolver.BuildSourceError):
        source_resolver.resolve_build_source(source.id)


def test_managed_checkout_outside_source_root_is_rejected(
    tmp_path, monkeypatch
):
    from app.services.source_manager import checkout

    monkeypatch.setattr(checkout, "SOURCE_DIR", tmp_path / "managed")

    outside = tmp_path / "outside"
    outside.mkdir()

    source = SourceInfo(
        id="managed-test",
        name="managed-test",
        source_type=SourceType.GIT,
        checkout_path=str(outside),
        status="ready",
    )
    monkeypatch.setattr(source_resolver, "get_source", lambda _: source)

    with pytest.raises(source_resolver.BuildSourceError):
        source_resolver.resolve_build_source(source.id)


def test_unknown_source_is_rejected(monkeypatch):
    from app.services.source_manager.registry import SourceRegistryError

    def missing(_):
        raise SourceRegistryError("Quelle wurde nicht gefunden.")

    monkeypatch.setattr(source_resolver, "get_source", missing)

    with pytest.raises(source_resolver.BuildSourceError):
        source_resolver.resolve_build_source("unknown")
