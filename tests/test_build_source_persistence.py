import json

from app.api.schemas.build import BuildCreate
from app.api.routes import builds
from app.services.build_engine.monitor import BuildLogMonitor


def test_source_id_survives_monitor_restart(tmp_path):
    monitor = BuildLogMonitor(log_dir=tmp_path)
    created = monitor.create_session(
        name="WithSource",
        toolchain="test-toolchain",
        source_id="oscam-main",
    )

    build_id = created["build_id"]
    metadata = json.loads(
        (tmp_path / "builds" / build_id / "build.json").read_text(
            encoding="utf-8"
        )
    )

    assert created["source_id"] == "oscam-main"
    assert metadata["source_id"] == "oscam-main"

    restored = BuildLogMonitor(log_dir=tmp_path)
    assert restored.get_session(build_id)["source_id"] == "oscam-main"


def test_legacy_session_without_source_id_loads(tmp_path):
    monitor = BuildLogMonitor(log_dir=tmp_path)
    created = monitor.create_session(name="Legacy")

    build_id = created["build_id"]
    metadata_path = tmp_path / "builds" / build_id / "build.json"

    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    metadata.pop("source_id")
    metadata_path.write_text(
        json.dumps(metadata),
        encoding="utf-8",
    )

    restored = BuildLogMonitor(log_dir=tmp_path)
    assert restored.get_session(build_id)["source_id"] is None


def test_build_api_passes_source_id_to_monitor(monkeypatch, tmp_path):
    monitor = BuildLogMonitor(log_dir=tmp_path)

    monkeypatch.setattr(builds, "monitor", monitor)
    monkeypatch.setattr(
        builds,
        "resolve_build_source",
        lambda source_id: tmp_path,
    )

    created = builds.builds_create(
        BuildCreate(name="API-Test", source_id="oscam-main")
    )

    assert created["source_id"] == "oscam-main"

    restored = BuildLogMonitor(log_dir=tmp_path)
    assert restored.get_session(created["build_id"])["source_id"] == "oscam-main"
