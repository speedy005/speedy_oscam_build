import pytest
from fastapi import HTTPException

from app.api.schemas.build import BuildCreate
from app.api.routes import builds
from app.services.build_engine.source_resolver import BuildSourceError


def test_build_create_without_source_remains_compatible(monkeypatch):
    created = []

    def create_session(**kwargs):
        created.append(kwargs)
        return {"id": "build-1", "status": "running", **kwargs}

    monkeypatch.setattr(builds.monitor, "create_session", create_session)

    def unexpected_resolver(_):
        raise AssertionError("Resolver darf nicht aufgerufen werden.")

    monkeypatch.setattr(builds, "resolve_build_source", unexpected_resolver)

    result = builds.builds_create(BuildCreate(name="Legacy"))

    assert result["id"] == "build-1"
    assert created == [{"name": "Legacy", "toolchain": None}]


def test_build_create_validates_source_before_session(monkeypatch, tmp_path):
    calls = []

    def resolve(source_id):
        calls.append(("resolve", source_id))
        return tmp_path

    def create_session(**kwargs):
        calls.append(("create", kwargs))
        return {"id": "build-2", "status": "running", **kwargs}

    monkeypatch.setattr(builds, "resolve_build_source", resolve)
    monkeypatch.setattr(builds.monitor, "create_session", create_session)

    result = builds.builds_create(
        BuildCreate(name="WithSource", source_id="oscam-main")
    )

    assert result["id"] == "build-2"
    assert calls == [
        ("resolve", "oscam-main"),
        ("create", {"name": "WithSource", "toolchain": None, "source_id": "oscam-main"}),
    ]


def test_invalid_source_prevents_session_creation(monkeypatch):
    def reject(_):
        raise BuildSourceError("Quelle ist nicht bereit.")

    def unexpected_create(**kwargs):
        raise AssertionError("Keine Session bei ungültiger Quelle.")

    monkeypatch.setattr(builds, "resolve_build_source", reject)
    monkeypatch.setattr(builds.monitor, "create_session", unexpected_create)

    with pytest.raises(HTTPException) as exc:
        builds.builds_create(
            BuildCreate(name="InvalidSource", source_id="missing")
        )

    assert exc.value.status_code == 409
    assert "nicht bereit" in exc.value.detail
