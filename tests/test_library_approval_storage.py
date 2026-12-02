"""Offline persistent library approval tests."""

from dataclasses import replace
import json
import os

import pytest

from app.services.library_manager.library_policy import (
    LibraryApproval,
    evaluate_library_policy,
)

from app.services.library_manager.approval_storage import (
    ApprovalStorageError,
    encode_approvals,
    decode_approvals,
    load_approvals,
    save_approvals,
    MAX_STORAGE_BYTES,
    MAX_APPROVALS,
)

from tests.test_library_policy import (
    resolution,
    approval_for,
)


@pytest.fixture
def approval():
    return LibraryApproval(
        name="libssl.so.3",
        sha256="a" * 64,
        license_expression="TEST-LICENSE",
        evidence="Synthetic approval only.",
    )


@pytest.fixture
def storage(tmp_path):
    return tmp_path / "library_approvals.json"


def test_missing_storage(storage):
    assert load_approvals(storage) == ()


def test_save_and_load(storage, approval):
    assert save_approvals(
        storage, (approval,)
    ) == (approval,)

    assert load_approvals(storage) == (
        approval,
    )


def test_empty_storage(storage):
    save_approvals(storage, ())

    assert load_approvals(storage) == ()


def test_replace_storage(storage, approval):
    save_approvals(storage, (approval,))

    updated = replace(
        approval,
        sha256="b" * 64,
    )

    save_approvals(storage, (updated,))

    assert load_approvals(storage) == (
        updated,
    )


def test_revoke_approval(storage, approval):
    save_approvals(storage, (approval,))
    save_approvals(storage, ())

    assert load_approvals(storage) == ()


def test_deterministic_order(approval):
    second = replace(
        approval,
        name="libcrypto.so.3",
    )

    assert encode_approvals(
        (approval, second)
    ) == encode_approvals(
        (second, approval)
    )


def test_duplicate_approval(approval):
    with pytest.raises(ApprovalStorageError):
        encode_approvals(
            (approval, approval)
        )


def test_casefold_duplicate(approval):
    second = replace(
        approval,
        name=approval.name.upper(),
    )

    with pytest.raises(ApprovalStorageError):
        encode_approvals(
            (approval, second)
        )


def test_invalid_approval(approval):
    invalid = replace(
        approval,
        sha256="invalid",
    )

    with pytest.raises(ValueError):
        encode_approvals((invalid,))


def test_invalid_collection():
    with pytest.raises(ApprovalStorageError):
        encode_approvals("invalid")


def test_invalid_json(storage):
    storage.write_bytes(b"invalid JSON")

    with pytest.raises(ApprovalStorageError):
        load_approvals(storage)


def test_duplicate_json_key():
    data = (
        b'{"schema_version":1,'
        b'"schema_version":1,"approvals":[]}'
    )

    with pytest.raises(ApprovalStorageError):
        decode_approvals(data)


@pytest.mark.parametrize(
    "version", [0, 2, True, None, "1"]
)
def test_invalid_schema(version):
    data = json.dumps({
        "schema_version": version,
        "approvals": [],
    }).encode()

    with pytest.raises(ApprovalStorageError):
        decode_approvals(data)


def test_unknown_document_field():
    data = json.dumps({
        "schema_version": 1,
        "approvals": [],
        "unknown": True,
    }).encode()

    with pytest.raises(ApprovalStorageError):
        decode_approvals(data)


def test_invalid_record():
    data = json.dumps({
        "schema_version": 1,
        "approvals": [{"name": "libssl.so.3"}],
    }).encode()

    with pytest.raises(ApprovalStorageError):
        decode_approvals(data)


def test_size_limit(storage):
    storage.write_bytes(
        b"x" * (MAX_STORAGE_BYTES + 1)
    )

    with pytest.raises(ApprovalStorageError):
        load_approvals(storage)


def test_approval_count_limit(approval):
    with pytest.raises(ApprovalStorageError):
        encode_approvals(
            (approval,) * (MAX_APPROVALS + 1)
        )


def test_symlink_read(storage):
    target = storage.parent / "target.json"
    target.write_bytes(b"original")

    storage.symlink_to(target)

    with pytest.raises(OSError):
        load_approvals(storage)


def test_symlink_write(storage, approval):
    target = storage.parent / "target.json"
    target.write_bytes(b"original")

    storage.symlink_to(target)

    with pytest.raises(ApprovalStorageError):
        save_approvals(storage, (approval,))

    assert target.read_bytes() == b"original"


def test_hardlink_read(storage, approval):
    save_approvals(storage, (approval,))

    os.link(
        storage,
        storage.parent / "hardlink.json",
    )

    with pytest.raises(ApprovalStorageError):
        load_approvals(storage)


def test_hardlink_write(storage, approval):
    save_approvals(storage, (approval,))

    os.link(
        storage,
        storage.parent / "hardlink.json",
    )

    with pytest.raises(ApprovalStorageError):
        save_approvals(storage, ())


def test_symlink_parent(storage, approval):
    link = storage.parent / "linked"
    link.symlink_to(storage.parent)

    with pytest.raises(OSError):
        save_approvals(
            link / storage.name,
            (approval,),
        )


def test_failed_save_preserves_old_data(
    storage, approval, monkeypatch
):
    save_approvals(storage, (approval,))

    original = storage.read_bytes()

    def fail(*args, **kwargs):
        raise OSError("Simulated publication failure")

    monkeypatch.setattr(os, "replace", fail)

    with pytest.raises(OSError):
        save_approvals(storage, ())

    assert storage.read_bytes() == original

    assert not list(
        storage.parent.glob(
            ".library-approvals-*.tmp"
        )
    )


def test_invalid_save_preserves_old_data(
    storage, approval
):
    save_approvals(storage, (approval,))

    original = storage.read_bytes()

    with pytest.raises(ValueError):
        save_approvals(
            storage,
            (replace(approval, sha256="bad"),),
        )

    assert storage.read_bytes() == original


def test_policy_integration(storage, resolution):
    approval = approval_for(
        resolution, "libssl.so.3"
    )

    save_approvals(storage, (approval,))

    report = evaluate_library_policy(
        resolution,
        approvals=load_approvals(storage),
    )

    assert report.approved_libraries == (
        "libssl.so.3",
    )


def test_stale_persistent_approval(
    storage, resolution
):
    approval = replace(
        approval_for(
            resolution, "libssl.so.3"
        ),
        sha256="0" * 64,
    )

    save_approvals(storage, (approval,))

    report = evaluate_library_policy(
        resolution,
        approvals=load_approvals(storage),
    )

    assert report.approved_libraries == ()

    assert "libssl.so.3" in report.review_required
