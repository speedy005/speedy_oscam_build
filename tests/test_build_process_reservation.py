"""Offline persistent process reservation tests."""

from dataclasses import replace, asdict

import json
import os
import stat
import pytest

from app.core import process_reservation as reservation
from app.core.instance_lock import runtime_instance_lock


BUILD_ID = "a" * 32
OTHER_ID = "b" * 32


@pytest.fixture
def root(tmp_path):
    with runtime_instance_lock(
        tmp_path / "runtime"
    ) as directory:
        yield directory


def reserve(root, build_id=BUILD_ID):
    return reservation.reserve_process_start(
        root, build_id
    )


def path_for(root, build_id=BUILD_ID):
    return root / reservation.reservation_name(
        build_id
    )


def load(root, build_id=BUILD_ID):
    return reservation.load_reservation(
        root, build_id
    )


def test_missing_reservation(root):
    assert load(root) is None


def test_persistent_reservation(root):
    record = reserve(root)

    assert record.schema == 1
    assert record.status == "reserved"
    assert record.build_id == BUILD_ID
    assert record.owner_pid == os.getpid()
    assert len(record.token) == 64
    assert load(root) == record


def test_private_permissions(root):
    reserve(root)

    assert stat.S_IMODE(
        path_for(root).stat().st_mode
    ) == 0o600


def test_duplicate_reservation_is_blocked(root):
    original = reserve(root)

    with pytest.raises(
        reservation.ProcessReservationError
    ):
        reserve(root)

    assert load(root) == original


def test_independent_build_reservations(root):
    first = reserve(root)
    second = reserve(root, OTHER_ID)

    assert first.token != second.token
    assert load(root) == first
    assert load(root, OTHER_ID) == second


@pytest.mark.parametrize(
    "build_id",
    [
        "",
        "../escape",
        "A" * 32,
        "a" * 31,
        "a" * 33,
        None,
        True,
        123,
    ],
)
def test_invalid_build_ids(root, build_id):
    with pytest.raises(
        reservation.ProcessReservationError
    ):
        reserve(root, build_id)


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"broken json",
        b"{}",
        b"[]",
        b"x" * 5000,
        b'{"schema":1,"schema":1}',
    ],
)
def test_corrupt_reservation_blocks_start(
    root, content
):
    path = path_for(root)
    path.write_bytes(content)
    path.chmod(0o600)

    with pytest.raises(
        reservation.ProcessReservationError
    ):
        load(root)

    with pytest.raises(
        reservation.ProcessReservationError
    ):
        reserve(root)

    assert path.read_bytes() == content


def test_symlink_reservation(root, tmp_path):
    target = tmp_path / "external"
    target.write_text("untouched")

    path_for(root).symlink_to(target)

    with pytest.raises(
        reservation.ProcessReservationError
    ):
        load(root)

    with pytest.raises(
        reservation.ProcessReservationError
    ):
        reserve(root)

    assert target.read_text() == "untouched"


def test_hardlink_reservation(root, tmp_path):
    target = tmp_path / "external"
    target.write_text("untouched")
    target.chmod(0o600)

    os.link(target, path_for(root))

    with pytest.raises(
        reservation.ProcessReservationError
    ):
        load(root)


def test_fifo_reservation(root):
    os.mkfifo(path_for(root), 0o600)

    with pytest.raises(
        reservation.ProcessReservationError
    ):
        load(root)


def test_directory_reservation(root):
    path_for(root).mkdir()

    with pytest.raises(
        reservation.ProcessReservationError
    ):
        load(root)


def test_unsafe_permissions(root):
    reserve(root)
    path_for(root).chmod(0o666)

    with pytest.raises(
        reservation.ProcessReservationError
    ):
        load(root)


@pytest.mark.parametrize(
    "changes",
    [
        {"schema": True},
        {"schema": 2},
        {"status": "completed"},
        {"token": "invalid"},
        {"owner_pid": True},
        {"owner_pid": 0},
        {"owner_start_ticks": -1},
        {"owner_start_ticks": True},
        {"boot_id": "invalid"},
        {"pid_namespace": "invalid"},
    ],
)
def test_invalid_record_fields(root, changes):
    record = reservation.make_reservation(
        BUILD_ID
    )

    invalid = replace(record, **changes)

    with pytest.raises(
        reservation.ProcessReservationError
    ):
        reservation.validate_record(invalid)


def test_mismatched_build_id(root):
    record = reservation.make_reservation(
        OTHER_ID
    )

    path = path_for(root)
    path.write_text(json.dumps(asdict(record)))
    path.chmod(0o600)

    with pytest.raises(
        reservation.ProcessReservationError
    ):
        load(root)


def test_file_sync_failure_blocks_retry(
    root, monkeypatch
):
    def fail(descriptor):
        raise OSError("Simulated fsync failure")

    monkeypatch.setattr(
        reservation.os, "fsync", fail
    )

    with pytest.raises(
        reservation.ProcessReservationError
    ):
        reserve(root)

    assert path_for(root).exists()

    with pytest.raises(
        reservation.ProcessReservationError
    ):
        reserve(root)


def test_directory_sync_failure_blocks_retry(
    root, monkeypatch
):
    original = os.fsync

    def sync(descriptor):
        if stat.S_ISDIR(
            os.fstat(descriptor).st_mode
        ):
            raise OSError(
                "Simulated directory sync failure"
            )

        original(descriptor)

    monkeypatch.setattr(
        reservation.os, "fsync", sync
    )

    with pytest.raises(
        reservation.ProcessReservationError
    ):
        reserve(root)

    assert path_for(root).exists()

    with pytest.raises(
        reservation.ProcessReservationError
    ):
        reserve(root)


def test_partial_write_blocks_retry(
    root, monkeypatch
):
    original = os.write
    calls = 0

    def write(descriptor, content):
        nonlocal calls
        calls += 1

        if calls == 1:
            return original(
                descriptor, content[:5]
            )

        raise OSError("Simulated write failure")

    monkeypatch.setattr(
        reservation.os, "write", write
    )

    with pytest.raises(
        reservation.ProcessReservationError
    ):
        reserve(root)

    assert path_for(root).exists()

    with pytest.raises(
        reservation.ProcessReservationError
    ):
        load(root)

    with pytest.raises(
        reservation.ProcessReservationError
    ):
        reserve(root)


def test_sync_order(root, monkeypatch):
    original = os.fsync
    calls = []

    def sync(descriptor):
        mode = os.fstat(descriptor).st_mode

        calls.append(
            "directory"
            if stat.S_ISDIR(mode)
            else "file"
        )

        original(descriptor)

    monkeypatch.setattr(
        reservation.os, "fsync", sync
    )

    reserve(root)

    assert calls == ["file", "directory"]


def test_reservation_survives_lock_release(tmp_path):
    root = tmp_path / "runtime"

    with runtime_instance_lock(root):
        record = reserve(root)

    with runtime_instance_lock(root):
        assert load(root) == record


def test_inspection_does_not_modify_record(root):
    reserve(root)
    path = path_for(root)

    before = path.stat()
    content = path.read_bytes()

    load(root)

    after = path.stat()

    assert path.read_bytes() == content
    assert before.st_ino == after.st_ino
    assert before.st_mtime_ns == after.st_mtime_ns
