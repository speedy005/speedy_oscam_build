"""Offline tests for persistent completion evidence."""

import json
import os
from dataclasses import asdict, replace

import pytest

from app.core.process_reservation import reserve_process_start
from app.core.process_registration import (
    ProcessRegistration,
    registration_name,
)
from app.core.process_completion_record import (
    CompletionRecordError,
    completion_name,
    load_completion,
    persist_completion,
    validate_completion,
)

BUILD_ID = "a" * 32


@pytest.fixture
def records(tmp_path):
    reservation = reserve_process_start(tmp_path, BUILD_ID)

    pid = (
        123456
        if reservation.owner_pid != 123456
        else 123457
    )

    registration = ProcessRegistration(
        schema=1,
        build_id=BUILD_ID,
        token=reservation.token,
        pid=pid,
        process_group=pid,
        session_id=pid,
        start_ticks=reservation.owner_start_ticks + 1,
        boot_id=reservation.boot_id,
        pid_namespace=reservation.pid_namespace,
        status="registered",
    )

    path = tmp_path / registration_name(BUILD_ID)
    path.write_text(json.dumps(asdict(registration)))
    path.chmod(0o600)

    return tmp_path, reservation, registration


def persist(records, **kwargs):
    return persist_completion(*records, **kwargs)


def test_missing_completion(records):
    assert load_completion(records[0], BUILD_ID) is None


@pytest.mark.parametrize("code", [0, 1, 125, 255, -9, -15])
def test_confirmed_child(records, code):
    record = persist(
        records, status="child_reaped", returncode=code
    )
    assert load_completion(records[0], BUILD_ID) == record
    assert record.returncode == code
    assert record.descendants_verified is False


def test_unresolved_child(records):
    record = persist(records, status="unresolved")
    assert record.returncode is None
    assert load_completion(records[0], BUILD_ID) == record


def test_unresolved_without_registration(tmp_path):
    reservation = reserve_process_start(tmp_path, BUILD_ID)
    record = persist_completion(
        tmp_path, reservation, None, status="unresolved"
    )
    assert record.pid is None
    assert load_completion(tmp_path, BUILD_ID) == record


def test_reaped_without_registration(tmp_path):
    reservation = reserve_process_start(tmp_path, BUILD_ID)

    with pytest.raises(CompletionRecordError):
        persist_completion(
            tmp_path, reservation, None,
            status="child_reaped", returncode=0,
        )


@pytest.mark.parametrize("code", [
    None, True, False, "0", 0.0, 256, -65,
])
def test_invalid_returncode(records, code):
    with pytest.raises(CompletionRecordError):
        persist(
            records, status="child_reaped", returncode=code
        )


def test_unresolved_with_returncode(records):
    with pytest.raises(CompletionRecordError):
        persist(records, status="unresolved", returncode=0)


def test_invalid_status(records):
    with pytest.raises(CompletionRecordError):
        persist(records, status="clean")


def test_no_overwrite(records):
    original = persist(records, status="unresolved")

    with pytest.raises(CompletionRecordError):
        persist(
            records, status="child_reaped", returncode=0
        )

    assert load_completion(records[0], BUILD_ID) == original


def test_private_permissions(records):
    persist(records, status="unresolved")
    path = records[0] / completion_name(BUILD_ID)
    assert path.stat().st_mode & 0o777 == 0o600


def test_changed_registration(records):
    root, reservation, registration = records

    with pytest.raises(CompletionRecordError):
        persist_completion(
            root, reservation,
            replace(
                registration,
                start_ticks=registration.start_ticks + 1,
            ),
            status="unresolved",
        )


@pytest.mark.parametrize("field,value", [
    ("schema", True),
    ("token", "0" * 64),
    ("build_id", "b" * 32),
    ("pid", 0),
    ("start_ticks", -1),
    ("descendants_verified", True),
    ("descendants_verified", 0),
])
def test_invalid_fields(records, field, value):
    record = persist(records, status="unresolved")

    with pytest.raises(CompletionRecordError):
        validate_completion(
            replace(record, **{field: value}),
            records[1], records[2],
        )


@pytest.mark.parametrize("content", [
    b"",
    b"invalid json",
    b"{}",
    b'{"schema":1,"schema":1}',
    b"x" * 4097,
])
def test_corrupt_completion(records, content):
    path = records[0] / completion_name(BUILD_ID)
    path.write_bytes(content)
    path.chmod(0o600)

    with pytest.raises(CompletionRecordError):
        load_completion(records[0], BUILD_ID)


def test_symlink_completion(records):
    target = records[0] / "target"
    target.write_text("unchanged")

    path = records[0] / completion_name(BUILD_ID)
    path.symlink_to(target)

    with pytest.raises(CompletionRecordError):
        load_completion(records[0], BUILD_ID)

    with pytest.raises(CompletionRecordError):
        persist(records, status="unresolved")

    assert target.read_text() == "unchanged"


def test_hardlink_completion(records):
    persist(records, status="unresolved")
    path = records[0] / completion_name(BUILD_ID)
    os.link(path, records[0] / "alias")

    with pytest.raises(CompletionRecordError):
        load_completion(records[0], BUILD_ID)


def test_fifo_completion(records):
    os.mkfifo(records[0] / completion_name(BUILD_ID))

    with pytest.raises(CompletionRecordError):
        load_completion(records[0], BUILD_ID)


def test_unsafe_permissions(records):
    persist(records, status="unresolved")
    path = records[0] / completion_name(BUILD_ID)
    path.chmod(0o644)

    with pytest.raises(CompletionRecordError):
        load_completion(records[0], BUILD_ID)


def test_orphan_completion(tmp_path):
    path = tmp_path / completion_name(BUILD_ID)
    path.write_text("{}")

    with pytest.raises(CompletionRecordError):
        load_completion(tmp_path, BUILD_ID)


def test_fsync_failure(records, monkeypatch):
    def fail(fd):
        raise OSError("simulated sync failure")

    monkeypatch.setattr(os, "fsync", fail)

    with pytest.raises(CompletionRecordError):
        persist(records, status="unresolved")

    assert (
        records[0] / completion_name(BUILD_ID)
    ).exists()
