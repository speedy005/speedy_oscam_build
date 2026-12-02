"""Offline recovery scanner tests."""

import json
from dataclasses import asdict

import pytest

from app.core import process_recovery as recovery
from app.core.process_reservation import (
    reserve_process_start,
    reservation_name,
)
from app.core.process_registration import (
    ProcessRegistration,
    registration_name,
)
from app.core.process_completion_record import (
    persist_completion,
    completion_name,
)

BUILD_ID = "a" * 32


def register(root, reservation):
    pid = reservation.owner_pid + 1

    record = ProcessRegistration(
        schema=1,
        build_id=reservation.build_id,
        token=reservation.token,
        pid=pid,
        process_group=pid,
        session_id=pid,
        start_ticks=reservation.owner_start_ticks + 1,
        boot_id=reservation.boot_id,
        pid_namespace=reservation.pid_namespace,
        status="registered",
    )

    path = root / registration_name(record.build_id)
    path.write_text(json.dumps(asdict(record)))
    path.chmod(0o600)

    return record


def inspect(root):
    report = recovery.inspect_process_recovery(root)
    assert report.recovery_allowed is False
    return report


def test_empty_directory(tmp_path):
    assert inspect(tmp_path).status == "no_evidence"


def test_missing_directory(tmp_path):
    assert inspect(
        tmp_path / "missing"
    ).status == "inspection_unavailable"


def test_unrelated_files(tmp_path):
    (tmp_path / "settings.json").write_text("{}")
    assert inspect(tmp_path).status == "no_evidence"


def test_pending_reservation(tmp_path):
    reserve_process_start(tmp_path, BUILD_ID)
    report = inspect(tmp_path)

    assert report.status == "unresolved"
    assert report.entries[0].status == "reserved_pending"


def test_pending_registration(tmp_path):
    reservation = reserve_process_start(tmp_path, BUILD_ID)
    registration = register(tmp_path, reservation)
    report = inspect(tmp_path)

    assert report.status == "unresolved"
    assert report.entries[0].status == "registered_pending"
    assert report.entries[0].pid == registration.pid


@pytest.mark.parametrize("code", [0, 1, -9])
def test_reaped_child(tmp_path, code):
    reservation = reserve_process_start(tmp_path, BUILD_ID)
    registration = register(tmp_path, reservation)

    persist_completion(
        tmp_path, reservation, registration,
        status="child_reaped", returncode=code,
    )

    report = inspect(tmp_path)

    assert report.status == "children_reaped"
    assert report.entries[0].returncode == code
    assert report.entries[0].descendants_verified is False


def test_unresolved_completion(tmp_path):
    reservation = reserve_process_start(tmp_path, BUILD_ID)

    persist_completion(
        tmp_path, reservation, None,
        status="unresolved",
    )

    report = inspect(tmp_path)
    assert report.status == "unresolved"
    assert report.entries[0].status == "unresolved"


@pytest.mark.parametrize("name_factory", [
    registration_name,
    completion_name,
])
def test_orphan_evidence(tmp_path, name_factory):
    path = tmp_path / name_factory(BUILD_ID)
    path.write_text("{}")

    report = inspect(tmp_path)
    assert report.status == "invalid_evidence"
    assert report.entries[0].status == "orphan_evidence"


@pytest.mark.parametrize("name_factory", [
    reservation_name,
    registration_name,
    completion_name,
])
def test_corrupt_evidence(tmp_path, name_factory):
    reservation = reserve_process_start(tmp_path, BUILD_ID)
    register(tmp_path, reservation)

    path = tmp_path / name_factory(BUILD_ID)
    path.write_text("corrupt")
    path.chmod(0o600)

    report = inspect(tmp_path)
    assert report.status == "invalid_evidence"
    assert report.entries[0].status == "invalid_evidence"


def test_invalid_filename(tmp_path):
    name = ".speedy-process-invalid.json"
    (tmp_path / name).write_text("{}")

    report = inspect(tmp_path)
    assert report.status == "invalid_evidence"
    assert report.invalid_names == (name,)


def test_multiple_builds(tmp_path):
    reserve_process_start(tmp_path, "b" * 32)
    reserve_process_start(tmp_path, BUILD_ID)

    report = inspect(tmp_path)

    assert report.status == "unresolved"
    assert [entry.build_id for entry in report.entries] == [
        BUILD_ID, "b" * 32,
    ]


def test_directory_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(
        recovery, "MAX_DIRECTORY_ENTRIES", 1
    )

    (tmp_path / "one").touch()
    (tmp_path / "two").touch()

    assert inspect(tmp_path).status == "inspection_unavailable"


def test_build_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(
        recovery, "MAX_BUILD_RECORDS", 1
    )

    reserve_process_start(tmp_path, BUILD_ID)
    reserve_process_start(tmp_path, "b" * 32)

    assert inspect(tmp_path).status == "inspection_unavailable"


def test_read_only_inspection(tmp_path):
    reserve_process_start(tmp_path, BUILD_ID)

    def snapshot():
        return {
            path.name: (
                path.read_bytes(),
                path.stat().st_mtime_ns,
                path.stat().st_ino,
            )
            for path in tmp_path.iterdir()
        }

    before = snapshot()
    inspect(tmp_path)
    assert snapshot() == before


def test_changed_directory(tmp_path, monkeypatch):
    reserve_process_start(tmp_path, BUILD_ID)

    original = recovery._inspect_build

    def changed(*args):
        result = original(*args)
        (tmp_path / ".speedy-process-invalid").touch()
        return result

    monkeypatch.setattr(
        recovery, "_inspect_build", changed
    )

    assert inspect(tmp_path).status == "inspection_incomplete"
