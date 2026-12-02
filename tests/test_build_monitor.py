import json

import pytest

from app.services.build_engine.monitor import BuildLogMonitor


def test_create_independent_build_sessions(tmp_path):
    monitor = BuildLogMonitor(tmp_path)

    first = monitor.create_session("OSCam ARM", "arm")
    second = monitor.create_session("OSCam ARM64", "aarch64")

    assert first["build_id"] != second["build_id"]
    assert len(monitor.list_sessions()) == 2
    assert first["status"] == "running"


def test_phase_detection(tmp_path):
    monitor = BuildLogMonitor(tmp_path)
    build = monitor.create_session("Phase Test")

    result = monitor.append_output(
        build["build_id"],
        "Compiling module module-cccam.c\n",
    )

    assert result["phase"] == "BUILD"


def test_error_and_warning_detection(tmp_path):
    monitor = BuildLogMonitor(tmp_path)
    build = monitor.create_session("Diagnostic Test")

    result = monitor.append_output(
        build["build_id"],
        "warning: test warning\n"
        "module.c:10: error: test error\n",
    )

    assert result["warning_count"] == 1
    assert result["error_count"] == 1

    finished = monitor.finish(build["build_id"], success=True)
    assert finished["status"] == "failed"


def test_logs_and_metadata_are_saved(tmp_path):
    monitor = BuildLogMonitor(tmp_path)
    build = monitor.create_session("Persistence Test")

    monitor.append_output(build["build_id"], "Compiling OSCam\n")
    monitor.finish(build["build_id"], success=True)

    log = monitor.read_log(build["build_id"])
    metadata = json.loads(
        (tmp_path / "builds" / build["build_id"] / "build.json").read_text()
    )

    assert "Compiling OSCam" in log
    assert metadata["status"] == "success"
    assert metadata["phase"] == "COMPLETE"


def test_finished_build_rejects_more_output(tmp_path):
    monitor = BuildLogMonitor(tmp_path)
    build = monitor.create_session("Finished Test")
    monitor.finish(build["build_id"], success=True)

    with pytest.raises(ValueError):
        monitor.append_output(build["build_id"], "Late output\n")


def test_completed_build_is_restored_after_restart(tmp_path):
    first_monitor = BuildLogMonitor(tmp_path)
    build = first_monitor.create_session("Persistent Success", "arm")
    first_monitor.append_output(build["build_id"], "Build completed\\n")
    first_monitor.finish(build["build_id"], success=True)

    restarted_monitor = BuildLogMonitor(tmp_path)
    restored = restarted_monitor.get_session(build["build_id"])

    assert restored["status"] == "success"
    assert restored["phase"] == "COMPLETE"
    assert "Build completed" in restarted_monitor.read_log(build["build_id"])


def test_running_build_is_marked_interrupted_after_restart(tmp_path):
    first_monitor = BuildLogMonitor(tmp_path)
    build = first_monitor.create_session("Interrupted Build", "aarch64")
    first_monitor.append_output(build["build_id"], "Compiling module\\n")

    restarted_monitor = BuildLogMonitor(tmp_path)
    restored = restarted_monitor.get_session(build["build_id"])

    assert restored["status"] == "interrupted"
    assert restored["finished_at"] is not None
    assert restored["duration_seconds"] is not None
    assert "Compiling module" in restarted_monitor.read_log(build["build_id"])


def test_invalid_metadata_is_ignored(tmp_path):
    builds_dir = tmp_path / "builds"
    invalid_dir = builds_dir / "not-a-valid-build-id"
    invalid_dir.mkdir(parents=True)
    (invalid_dir / "build.json").write_text("{}", encoding="utf-8")
    (invalid_dir / "build.log").write_text("", encoding="utf-8")

    monitor = BuildLogMonitor(tmp_path)

    assert monitor.list_sessions() == []


def test_cancelled_build_survives_monitor_restart(tmp_path):
    """Cancelled builds must remain visible after a monitor restart."""
    from app.services.build_engine.monitor import BuildLogMonitor

    log_dir = tmp_path / "build-logs"
    monitor = BuildLogMonitor(log_dir)

    created = monitor.create_session(
        name="Cancelled OSCam build",
        toolchain="vuplus4k_arm",
    )
    build_id = created["build_id"]

    cancelled = monitor.finish(
        build_id,
        success=False,
        cancelled=True,
        message="Build cancelled by user.",
    )

    assert cancelled["status"] == "cancelled"

    restarted_monitor = BuildLogMonitor(log_dir)
    restored = restarted_monitor.get_session(build_id)

    assert restored["status"] == "cancelled"
    assert restored["finished_at"] == cancelled["finished_at"]
    assert restored["last_message"] == cancelled["last_message"]
    assert any(
        item["build_id"] == build_id
        for item in restarted_monitor.list_sessions()
    )
