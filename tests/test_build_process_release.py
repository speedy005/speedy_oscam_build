"""Offline release tests with real persistent journals."""

import json
from unittest.mock import Mock

import pytest

import importlib.util
import sys
from pathlib import Path

_fixture_path = Path(__file__).with_name(
    "test_build_process_completion_record.py"
)

_fixture_name = "_speedy_completion_record_fixtures"

_spec = importlib.util.spec_from_file_location(
    _fixture_name, _fixture_path
)

_fixture_module = importlib.util.module_from_spec(
    _spec
)

sys.modules[_fixture_name] = _fixture_module

_spec.loader.exec_module(_fixture_module)

records = _fixture_module.records
BUILD_ID = _fixture_module.BUILD_ID


from app.core import process_release as release
from app.core.process_archive import (
    archive_completed_process,
    archive_name,
)
from app.core.process_reservation import (
    reservation_name,
)
from app.core.process_registration import (
    registration_name,
)
from app.core.process_completion_record import (
    completion_name,
    persist_completion,
)
from app.core.process_recovery import (
    inspect_process_recovery,
)


def journal_paths(root):
    return [
        root / completion_name(BUILD_ID),
        root / registration_name(BUILD_ID),
        root / reservation_name(BUILD_ID),
    ]


def complete(records, code=0):
    return persist_completion(
        *records,
        status="child_reaped",
        returncode=code,
    )


def snapshot(root):
    return {
        path.name: path.read_bytes()
        for path in root.iterdir()
    }


@pytest.mark.parametrize(
    "code", [0, 1, 7, 125, 255, -9, -15]
)
def test_release_confirmed_journals(records, code):
    root, reservation, registration = records

    completion = complete(records, code)

    name = release.release_completed_process(
        root, BUILD_ID
    )

    assert name == archive_name(
        BUILD_ID, reservation.token
    )

    assert all(
        not path.exists()
        for path in journal_paths(root)
    )

    data = json.loads(
        (root / name).read_text()
    )

    assert data["reservation"]["token"] == reservation.token
    assert data["registration"]["pid"] == registration.pid
    assert data["completion"]["returncode"] == completion.returncode
    assert data["descendants_verified"] is False

    report = inspect_process_recovery(root)

    assert report.status == "no_evidence"
    assert not report.entries


def test_pending_journals_preserved(records):
    root = records[0]
    before = snapshot(root)

    with pytest.raises(release.ProcessReleaseError):
        release.release_completed_process(
            root, BUILD_ID
        )

    assert snapshot(root) == before


def test_unresolved_journals_preserved(records):
    root = records[0]

    persist_completion(
        *records, status="unresolved"
    )

    before = snapshot(root)

    with pytest.raises(release.ProcessReleaseError):
        release.release_completed_process(
            root, BUILD_ID
        )

    assert snapshot(root) == before


@pytest.mark.parametrize("index", [0, 1, 2])
def test_missing_journal_blocks_release(records, index):
    root = records[0]

    complete(records)
    journal_paths(root)[index].unlink()

    before = snapshot(root)

    with pytest.raises(release.ProcessReleaseError):
        release.release_completed_process(
            root, BUILD_ID
        )

    assert snapshot(root) == before


@pytest.mark.parametrize("index", [0, 1, 2])
def test_corrupt_journal_blocks_release(records, index):
    root = records[0]

    complete(records)

    journal_paths(root)[index].write_bytes(
        b"invalid journal"
    )

    before = snapshot(root)

    with pytest.raises(release.ProcessReleaseError):
        release.release_completed_process(
            root, BUILD_ID
        )

    assert snapshot(root) == before


def test_existing_verified_archive_reused(records):
    root = records[0]

    complete(records)

    name = archive_completed_process(
        root, BUILD_ID
    )

    path = root / name
    before = path.stat()

    assert release.release_completed_process(
        root, BUILD_ID
    ) == name

    assert path.stat().st_ino == before.st_ino
    assert path.stat().st_mtime_ns == before.st_mtime_ns


def test_conflicting_archive_blocks_release(records):
    root, reservation, _ = records

    complete(records)

    path = root / archive_name(
        BUILD_ID, reservation.token
    )

    path.write_bytes(b"conflicting archive")
    path.chmod(0o600)

    before = snapshot(root)

    with pytest.raises(release.ProcessReleaseError):
        release.release_completed_process(
            root, BUILD_ID
        )

    assert snapshot(root) == before


def test_archive_failure_preserves_journals(
    records, monkeypatch
):
    root = records[0]

    complete(records)

    before = snapshot(root)

    monkeypatch.setattr(
        release,
        "archive_completed_process",
        Mock(side_effect=OSError("Archive failure")),
    )

    with pytest.raises(release.ProcessReleaseError):
        release.release_completed_process(
            root, BUILD_ID
        )

    assert snapshot(root) == before


def test_wrong_archive_identity_blocks_release(
    records, monkeypatch
):
    root = records[0]

    complete(records)

    before = snapshot(root)

    monkeypatch.setattr(
        release,
        "archive_completed_process",
        Mock(return_value="wrong-archive.json"),
    )

    with pytest.raises(release.ProcessReleaseError):
        release.release_completed_process(
            root, BUILD_ID
        )

    assert snapshot(root) == before


@pytest.mark.parametrize("failure_index", [0, 1, 2])
def test_interrupted_release_preserves_archive(
    records, monkeypatch, failure_index
):
    root, reservation, _ = records

    complete(records)

    original_unlink = release.os.unlink
    calls = []

    def interrupted_unlink(name, *, dir_fd):
        calls.append(name)

        if len(calls) - 1 == failure_index:
            raise OSError("Simulated interruption")

        return original_unlink(
            name, dir_fd=dir_fd
        )

    with monkeypatch.context() as patch:
        patch.setattr(
            release.os, "unlink",
            interrupted_unlink,
        )

        with pytest.raises(release.ProcessReleaseError):
            release.release_completed_process(
                root, BUILD_ID
            )

    path = root / archive_name(
        BUILD_ID, reservation.token
    )

    assert path.exists()

    data = json.loads(path.read_text())

    assert data["completion"]["returncode"] == 0

    remaining = journal_paths(root)

    for index, journal in enumerate(remaining):
        assert journal.exists() == (
            index >= failure_index
        )

    assert inspect_process_recovery(
        root
    ).status != "no_evidence"


def test_unrelated_files_preserved(records):
    root = records[0]

    complete(records)

    unrelated = root / "settings.json"
    unrelated.write_bytes(b"unchanged")

    release.release_completed_process(
        root, BUILD_ID
    )

    assert unrelated.read_bytes() == b"unchanged"


def test_repeated_release_does_not_delete_archive(records):
    root = records[0]

    complete(records)

    name = release.release_completed_process(
        root, BUILD_ID
    )

    before = (root / name).read_bytes()

    with pytest.raises(release.ProcessReleaseError):
        release.release_completed_process(
            root, BUILD_ID
        )

    assert (root / name).read_bytes() == before


def test_repeated_build_reservation_after_release(records):
    from app.core.process_reservation import (
        reserve_process_start,
        load_reservation,
    )

    root, first, registration = records

    complete(records)

    name = release.release_completed_process(
        root, BUILD_ID
    )

    archive = root / name
    original = archive.read_bytes()

    assert load_reservation(root, BUILD_ID) is None

    second = reserve_process_start(root, BUILD_ID)

    assert second.build_id == first.build_id
    assert second.token != first.token
    assert load_reservation(root, BUILD_ID) == second
    assert archive.read_bytes() == original


def test_unresolved_release_blocks_same_build_retry(records):
    from app.core.process_reservation import (
        reserve_process_start,
        ProcessReservationError,
    )

    root = records[0]

    persist_completion(
        *records, status="unresolved"
    )

    before = snapshot(root)

    with pytest.raises(release.ProcessReleaseError):
        release.release_completed_process(
            root, BUILD_ID
        )

    with pytest.raises(ProcessReservationError):
        reserve_process_start(root, BUILD_ID)

    assert snapshot(root) == before
