"""Persistent update preparation storage tests."""

from dataclasses import replace
from pathlib import Path
import hashlib
import json
import os

import pytest

from updater.release_identity import ReleaseIdentity

from updater.update_preparation_storage import (
    MAX_RECORD_BYTES,
    UpdatePreparationRecord,
    UpdatePreparationStorageError,
    encode_record,
    decode_record,
    read_update_preparation,
    publish_update_preparation,
)


@pytest.fixture
def record_fixture(tmp_path):
    control = tmp_path / "control"
    control.mkdir(mode=0o700)

    record = UpdatePreparationRecord(
        transaction_id="a" * 32,
        program_root=str(
            tmp_path / "speedy_oscam_build"
        ),
        runtime_root=str(tmp_path / "runtime"),
        archive_root=str(tmp_path / "archives"),
        installed=ReleaseIdentity(
            version="1.0.0",
            tag="v1.0.0",
            commit_sha="a" * 40,
            manifest_sha256="b" * 64,
        ),
        available=ReleaseIdentity(
            version="1.1.0",
            tag="v1.1.0",
            commit_sha="c" * 40,
            manifest_sha256="d" * 64,
        ),
        channel="stable",
        backup_id=(
            "backup-20261128T120000Z-" + "e" * 32
        ),
        archive_sha256="f" * 64,
        backup_manifest_sha256="a" * 64,
        archive_size=4096,
    )

    return control, record


def record_path(control, record):
    return control / (
        "update-preparation-"
        + record.transaction_id
        + ".json"
    )


def test_canonical_roundtrip(record_fixture):
    _, record = record_fixture

    raw = encode_record(record)

    assert decode_record(raw) == record
    assert encode_record(decode_record(raw)) == raw


def test_missing_record_read_only(record_fixture):
    control, record = record_fixture

    assert read_update_preparation(
        control, record.transaction_id
    ) is None

    assert not list(control.iterdir())


def test_publish_and_readback(record_fixture):
    control, record = record_fixture

    assert publish_update_preparation(
        control, record
    ) == record

    path = record_path(control, record)

    assert path.stat().st_mode & 0o777 == 0o600
    assert path.stat().st_nlink == 1

    assert read_update_preparation(
        control, record.transaction_id
    ) == record

    assert list(control.iterdir()) == [path]


def test_duplicate_publication_rejected(record_fixture):
    control, record = record_fixture

    publish_update_preparation(control, record)

    path = record_path(control, record)
    before = path.read_bytes()

    with pytest.raises(UpdatePreparationStorageError):
        publish_update_preparation(control, record)

    assert path.read_bytes() == before
    assert list(control.iterdir()) == [path]


def test_historical_records_preserved(record_fixture):
    control, record = record_fixture

    second = replace(
        record,
        transaction_id="b" * 32,
    )

    publish_update_preparation(control, record)
    publish_update_preparation(control, second)

    for expected in (record, second):
        assert read_update_preparation(
            control, expected.transaction_id
        ) == expected


@pytest.mark.parametrize(
    "field,value",
    [
        ("transaction_id", "../unsafe"),
        ("transaction_id", "A" * 32),
        ("program_root", "/wrong"),
        ("runtime_root", "relative"),
        ("archive_root", "/"),
        ("backup_id", "../backup"),
        ("archive_sha256", "x" * 64),
        ("archive_sha256", "0" * 64),
        ("backup_manifest_sha256", "a" * 63),
        ("archive_size", 0),
        ("archive_size", True),
        ("schema", True),
        ("schema", 2),
        ("channel", "unknown"),
        ("evidence_only", False),
        ("production_authorized", True),
        ("update_authorized", True),
        ("update_performed", True),
    ],
)
def test_invalid_record_rejected(
    record_fixture, field, value
):
    _, record = record_fixture

    invalid = replace(record, **{field: value})

    with pytest.raises(UpdatePreparationStorageError):
        encode_record(invalid)


def test_overlapping_roots_rejected(record_fixture):
    _, record = record_fixture

    invalid = replace(
        record,
        archive_root=record.runtime_root + "/archives",
    )

    with pytest.raises(UpdatePreparationStorageError):
        encode_record(invalid)


def test_same_release_rejected(record_fixture):
    _, record = record_fixture

    invalid = replace(
        record,
        available=record.installed,
    )

    with pytest.raises(UpdatePreparationStorageError):
        encode_record(invalid)


def test_invalid_release_identity(record_fixture):
    _, record = record_fixture

    invalid = replace(
        record,
        available=replace(
            record.available,
            repository="other/repository",
        ),
    )

    with pytest.raises(UpdatePreparationStorageError):
        encode_record(invalid)


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"{}",
        b"invalid",
        b"x" * (MAX_RECORD_BYTES + 1),
        bytearray(b"{}"),
    ],
)
def test_invalid_document_rejected(raw):
    with pytest.raises(UpdatePreparationStorageError):
        decode_record(raw)


def test_noncanonical_document_rejected(record_fixture):
    _, record = record_fixture

    with pytest.raises(UpdatePreparationStorageError):
        decode_record(encode_record(record) + b"\n")


def test_checksum_mismatch_rejected(record_fixture):
    _, record = record_fixture

    envelope = json.loads(encode_record(record))
    envelope["record"]["archive_size"] += 1

    with pytest.raises(UpdatePreparationStorageError):
        decode_record(json.dumps(envelope).encode())


def test_recomputed_authorization_rejected(record_fixture):
    _, record = record_fixture

    envelope = json.loads(encode_record(record))
    envelope["record"]["production_authorized"] = True

    def canonical(value):
        return (
            json.dumps(
                value,
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=True,
            ).encode("ascii")
            + b"\n"
        )

    envelope["sha256"] = hashlib.sha256(
        canonical(envelope["record"])
    ).hexdigest()

    with pytest.raises(UpdatePreparationStorageError):
        decode_record(canonical(envelope))


def test_duplicate_json_key_rejected(record_fixture):
    _, record = record_fixture

    raw = encode_record(record)

    duplicate = raw.replace(
        b'"schema":1',
        b'"schema":1,"schema":1',
    )

    with pytest.raises(UpdatePreparationStorageError):
        decode_record(duplicate)


def test_corrupted_file_rejected(record_fixture):
    control, record = record_fixture

    publish_update_preparation(control, record)

    with record_path(control, record).open("ab") as stream:
        stream.write(b"corrupted")

    with pytest.raises(UpdatePreparationStorageError):
        read_update_preparation(
            control, record.transaction_id
        )


def test_wrong_transaction_filename(record_fixture):
    control, record = record_fixture

    publish_update_preparation(control, record)

    wrong = replace(
        record,
        transaction_id="b" * 32,
    )

    record_path(control, record).rename(
        record_path(control, wrong)
    )

    with pytest.raises(UpdatePreparationStorageError):
        read_update_preparation(
            control, wrong.transaction_id
        )


def test_unsafe_permissions_rejected(record_fixture):
    control, record = record_fixture

    publish_update_preparation(control, record)

    record_path(control, record).chmod(0o644)

    with pytest.raises(UpdatePreparationStorageError):
        read_update_preparation(
            control, record.transaction_id
        )


def test_symlink_rejected(record_fixture):
    control, record = record_fixture

    target = control / "target"
    target.write_bytes(encode_record(record))
    target.chmod(0o600)

    path = record_path(control, record)
    path.symlink_to(target)

    with pytest.raises(UpdatePreparationStorageError):
        read_update_preparation(
            control, record.transaction_id
        )

    with pytest.raises(UpdatePreparationStorageError):
        publish_update_preparation(control, record)

    assert target.read_bytes() == encode_record(record)


def test_hardlink_rejected(record_fixture):
    control, record = record_fixture

    publish_update_preparation(control, record)

    os.link(
        record_path(control, record),
        control / "hardlink",
    )

    with pytest.raises(UpdatePreparationStorageError):
        read_update_preparation(
            control, record.transaction_id
        )


def test_fifo_rejected(record_fixture):
    control, record = record_fixture

    os.mkfifo(
        record_path(control, record),
        mode=0o600,
    )

    with pytest.raises(UpdatePreparationStorageError):
        read_update_preparation(
            control, record.transaction_id
        )


def test_nonprivate_control_rejected(record_fixture):
    control, record = record_fixture

    control.chmod(0o755)

    with pytest.raises(UpdatePreparationStorageError):
        publish_update_preparation(control, record)

    assert not list(control.iterdir())


def test_symlink_control_rejected(record_fixture):
    control, record = record_fixture

    alias = control.parent / "alias"
    alias.symlink_to(control, target_is_directory=True)

    with pytest.raises(UpdatePreparationStorageError):
        publish_update_preparation(alias, record)

    assert not list(control.iterdir())


def test_journal_unchanged(record_fixture):
    control, record = record_fixture

    journal = control / ".installation-transaction.json"
    journal.write_bytes(b"existing journal")
    before = journal.read_bytes()

    publish_update_preparation(control, record)

    assert journal.read_bytes() == before
