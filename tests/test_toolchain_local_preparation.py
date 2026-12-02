"""Offline integration of local staging and metadata."""

import hashlib
import os
import socket
import subprocess
import tarfile

from pathlib import Path

import pytest

from app.services.toolchain_manager import (
    local_preparation,
    local_transaction,
)

from app.services.toolchain_manager.local_archive import (
    LocalArchiveError,
)

from app.services.toolchain_manager.installation_metadata import (
    METADATA_FILENAME,
    read_metadata,
)


@pytest.fixture
def prepared(tmp_path, monkeypatch):
    def blocked(*args, **kwargs):
        pytest.fail("External access forbidden.")

    monkeypatch.setattr(socket, "socket", blocked)
    monkeypatch.setattr(socket, "getaddrinfo", blocked)
    monkeypatch.setattr(subprocess, "Popen", blocked)
    monkeypatch.setattr(os, "system", blocked)
    monkeypatch.setattr(tarfile, "open", blocked)

    root = tmp_path / "toolchains"
    root.mkdir(mode=0o700)

    payload = b"SPEEDY_PREPARATION_SIMULATION"
    archive = tmp_path / "test.tar.xz"
    archive.write_bytes(payload)

    args = {
        "toolchain_id": "test-toolchain",
        "version": "1.2.3",
        "expected_sha256": hashlib.sha256(payload).hexdigest(),
        "expected_size": len(payload),
    }

    def simulated_extract(candidate, staging, **kwargs):
        target = staging / kwargs["toolchain_id"]
        target.mkdir()
        (target / "simulation.txt").write_text("simulation")

        return {
            "toolchain_id": kwargs["toolchain_id"],
            "directory": str(target),
            "filename": candidate.name,
            "sha256": kwargs["expected_sha256"],
            "size_bytes": kwargs["expected_size"],
            "archive_verified": True,
            "extraction_verified": True,
            "installed": False,
            "source": "local_archive",
        }

    monkeypatch.setattr(
        local_transaction,
        "extract_verified_local_archive",
        simulated_extract,
    )

    return archive, root, args


def test_preparation_success(prepared):
    archive, root, args = prepared

    with local_preparation.prepare_local_toolchain(
        archive, root, **args
    ) as result:

        target = Path(result["directory"])
        workspace = Path(result["transaction_workspace"])

        assert result["prepared"] is True
        assert result["metadata_verified"] is True
        assert result["installed"] is False
        assert result["installation_authorized"] is False

        assert local_preparation.operation_active(root)

        metadata = read_metadata(
            target, expected_id=args["toolchain_id"]
        )

        assert metadata == result["metadata"]
        assert metadata.provider == "local_archive"
        assert metadata.version == args["version"]
        assert metadata.sha256 == args["expected_sha256"]

        assert not (root / args["toolchain_id"]).exists()

    assert not workspace.exists()
    assert not local_preparation.operation_active(root)
    assert archive.exists()


def test_consumer_failure(prepared):
    archive, root, args = prepared

    with pytest.raises(RuntimeError, match="simulated"):
        with local_preparation.prepare_local_toolchain(
            archive, root, **args
        ) as result:

            workspace = Path(result["transaction_workspace"])
            raise RuntimeError("simulated")

    assert not workspace.exists()
    assert not local_preparation.operation_active(root)


def test_missing_lock_rejected(prepared, monkeypatch):
    archive, root, args = prepared

    monkeypatch.setattr(
        local_preparation,
        "operation_active",
        lambda root: False,
    )

    with pytest.raises(LocalArchiveError, match="lock"):
        with local_preparation.prepare_local_toolchain(
            archive, root, **args
        ):
            pytest.fail("Missing lock accepted.")


def test_reserved_metadata_rejected(prepared, monkeypatch):
    archive, root, args = prepared

    original = local_transaction.extract_verified_local_archive

    def modified(*a, **kw):
        result = original(*a, **kw)
        target = Path(result["directory"])
        (target / METADATA_FILENAME).write_text("untrusted")
        return result

    monkeypatch.setattr(
        local_transaction,
        "extract_verified_local_archive",
        modified,
    )

    with pytest.raises(LocalArchiveError, match="reserved"):
        with local_preparation.prepare_local_toolchain(
            archive, root, **args
        ):
            pytest.fail("Reserved metadata accepted.")

    assert not list(root.glob(".speedy-local-transaction-*"))


def test_metadata_write_failure(prepared, monkeypatch):
    archive, root, args = prepared

    def failed_write(*a, **kw):
        raise OSError("simulated write failure")

    monkeypatch.setattr(
        local_preparation,
        "write_metadata",
        failed_write,
    )

    with pytest.raises(OSError, match="simulated"):
        with local_preparation.prepare_local_toolchain(
            archive, root, **args
        ):
            pytest.fail("Failed metadata write accepted.")

    assert not list(root.glob(".speedy-local-transaction-*"))


def test_metadata_readback_failure(prepared, monkeypatch):
    archive, root, args = prepared

    monkeypatch.setattr(
        local_preparation,
        "read_metadata",
        lambda *a, **kw: None,
    )

    with pytest.raises(LocalArchiveError, match="verification"):
        with local_preparation.prepare_local_toolchain(
            archive, root, **args
        ):
            pytest.fail("Invalid metadata accepted.")

    assert not list(root.glob(".speedy-local-transaction-*"))


def test_existing_installation_untouched(prepared):
    archive, root, args = prepared

    existing = root / args["toolchain_id"]
    existing.mkdir()

    marker = existing / "existing.txt"
    marker.write_text("original")

    with local_preparation.prepare_local_toolchain(
        archive, root, **args
    ):
        assert marker.read_text() == "original"

    assert marker.read_text() == "original"
    assert not (existing / METADATA_FILENAME).exists()


from app.services.toolchain_manager.local_activation import (
    plan_local_activation,
)


def test_new_activation_plan(prepared):
    archive, root, args = prepared

    with local_preparation.prepare_local_toolchain(
        archive, root, **args
    ) as result:
        plan = plan_local_activation(root, result)

        assert plan.backup_required is False
        assert plan.destination_identity is None
        assert plan.installation_authorized is False
        assert not plan.destination.exists()


def test_existing_activation_requires_backup(prepared):
    archive, root, args = prepared

    target = root / args["toolchain_id"]
    target.mkdir()
    marker = target / "original.txt"
    marker.write_text("original")

    with local_preparation.prepare_local_toolchain(
        archive, root, **args
    ) as result:
        plan = plan_local_activation(root, result)

        assert plan.backup_required is True
        assert plan.destination_identity is not None
        assert plan.installation_authorized is False
        assert marker.read_text() == "original"

    assert marker.read_text() == "original"


def test_activation_without_lock_rejected(prepared):
    archive, root, args = prepared

    with pytest.raises(LocalArchiveError, match="lock"):
        plan_local_activation(root, {})


@pytest.mark.parametrize("kind", ["file", "symlink"])
def test_unsafe_activation_destination(prepared, kind):
    archive, root, args = prepared

    target = root / args["toolchain_id"]

    if kind == "file":
        target.write_text("original")
    else:
        target.symlink_to(archive)

    with local_preparation.prepare_local_toolchain(
        archive, root, **args
    ) as result:
        with pytest.raises(
            LocalArchiveError, match="destination"
        ):
            plan_local_activation(root, result)


def test_modified_metadata_rejected(prepared):
    archive, root, args = prepared

    with local_preparation.prepare_local_toolchain(
        archive, root, **args
    ) as result:
        with pytest.raises(
            LocalArchiveError, match="identity"
        ):
            plan_local_activation(
                root,
                {**result, "sha256": "0" * 64},
            )


def test_expired_preparation_rejected(prepared):
    archive, root, args = prepared

    with local_preparation.prepare_local_toolchain(
        archive, root, **args
    ) as result:
        saved = dict(result)

    with pytest.raises(LocalArchiveError):
        plan_local_activation(root, saved)


def test_forged_authorization_rejected(prepared):
    archive, root, args = prepared

    with local_preparation.prepare_local_toolchain(
        archive, root, **args
    ) as result:
        with pytest.raises(LocalArchiveError):
            plan_local_activation(
                root,
                {**result, "installation_authorized": True},
            )



from dataclasses import replace

from app.services.toolchain_manager.local_activation import (
    revalidate_local_activation,
)


def test_activation_revalidation_success(prepared):
    archive, root, args = prepared

    with local_preparation.prepare_local_toolchain(
        archive, root, **args
    ) as result:

        plan = plan_local_activation(root, result)

        verified = revalidate_local_activation(
            root, result, plan
        )

        assert verified == plan
        assert verified.installation_authorized is False
        assert not verified.destination.exists()


def test_destination_appeared_after_planning(prepared):
    archive, root, args = prepared

    with local_preparation.prepare_local_toolchain(
        archive, root, **args
    ) as result:

        plan = plan_local_activation(root, result)

        plan.destination.mkdir()
        marker = plan.destination / "original.txt"
        marker.write_text("preserve")

        with pytest.raises(LocalArchiveError, match="changed"):
            revalidate_local_activation(
                root, result, plan
            )

        assert marker.read_text() == "preserve"


def test_destination_disappeared_after_planning(prepared):
    archive, root, args = prepared

    destination = root / args["toolchain_id"]
    destination.mkdir()

    with local_preparation.prepare_local_toolchain(
        archive, root, **args
    ) as result:

        plan = plan_local_activation(root, result)
        assert plan.backup_required is True

        destination.rmdir()

        with pytest.raises(LocalArchiveError, match="changed"):
            revalidate_local_activation(
                root, result, plan
            )


def test_destination_replaced_after_planning(prepared):
    archive, root, args = prepared

    destination = root / args["toolchain_id"]
    destination.mkdir()

    with local_preparation.prepare_local_toolchain(
        archive, root, **args
    ) as result:

        plan = plan_local_activation(root, result)

        original = root / "original-simulation"
        destination.rename(original)
        destination.mkdir()

        with pytest.raises(LocalArchiveError, match="changed"):
            revalidate_local_activation(
                root, result, plan
            )

        assert original.is_dir()
        assert destination.is_dir()


def test_changed_metadata_after_planning(prepared):
    archive, root, args = prepared

    with local_preparation.prepare_local_toolchain(
        archive, root, **args
    ) as result:

        plan = plan_local_activation(root, result)

        metadata_path = (
            plan.staged_directory / METADATA_FILENAME
        )

        metadata_path.unlink()

        with pytest.raises(LocalArchiveError):
            revalidate_local_activation(
                root, result, plan
            )


def test_forged_activation_plan(prepared):
    archive, root, args = prepared

    with local_preparation.prepare_local_toolchain(
        archive, root, **args
    ) as result:

        plan = plan_local_activation(root, result)

        forged = replace(
            plan,
            installation_authorized=True,
        )

        with pytest.raises(
            LocalArchiveError, match="authorization"
        ):
            revalidate_local_activation(
                root, result, forged
            )


def test_revalidation_after_lock_release(prepared):
    archive, root, args = prepared

    with local_preparation.prepare_local_toolchain(
        archive, root, **args
    ) as result:

        plan = plan_local_activation(root, result)

    with pytest.raises(LocalArchiveError, match="lock"):
        revalidate_local_activation(
            root, result, plan
        )


def test_backup_requirement_cannot_be_removed(prepared):
    archive, root, args = prepared

    destination = root / args["toolchain_id"]
    destination.mkdir()

    with local_preparation.prepare_local_toolchain(
        archive, root, **args
    ) as result:

        plan = plan_local_activation(root, result)

        forged = replace(
            plan,
            backup_required=False,
        )

        with pytest.raises(LocalArchiveError, match="changed"):
            revalidate_local_activation(
                root, result, forged
            )



def test_activation_tree_digest(prepared):
    archive, root, args = prepared

    with local_preparation.prepare_local_toolchain(
        archive, root, **args
    ) as result:

        plan = plan_local_activation(root, result)

        assert len(plan.staged_tree_sha256) == 64
        assert plan.destination_tree_sha256 is None
        assert plan.installation_authorized is False


def test_staged_file_content_changed(prepared):
    archive, root, args = prepared

    with local_preparation.prepare_local_toolchain(
        archive, root, **args
    ) as result:

        plan = plan_local_activation(root, result)

        marker = plan.staged_directory / "simulation.txt"
        marker.write_text("modified")

        with pytest.raises(LocalArchiveError, match="changed"):
            revalidate_local_activation(root, result, plan)


def test_existing_file_content_changed(prepared):
    archive, root, args = prepared

    destination = root / args["toolchain_id"]
    destination.mkdir()

    marker = destination / "original.txt"
    marker.write_text("original")

    with local_preparation.prepare_local_toolchain(
        archive, root, **args
    ) as result:

        plan = plan_local_activation(root, result)

        assert len(plan.destination_tree_sha256) == 64

        marker.write_text("modified")

        with pytest.raises(LocalArchiveError, match="changed"):
            revalidate_local_activation(root, result, plan)

        assert marker.read_text() == "modified"


def test_staged_file_added(prepared):
    archive, root, args = prepared

    with local_preparation.prepare_local_toolchain(
        archive, root, **args
    ) as result:

        plan = plan_local_activation(root, result)

        (plan.staged_directory / "unexpected.txt").write_text(
            "unexpected"
        )

        with pytest.raises(LocalArchiveError, match="changed"):
            revalidate_local_activation(root, result, plan)


def test_staged_file_removed(prepared):
    archive, root, args = prepared

    with local_preparation.prepare_local_toolchain(
        archive, root, **args
    ) as result:

        plan = plan_local_activation(root, result)

        (plan.staged_directory / "simulation.txt").unlink()

        with pytest.raises(LocalArchiveError, match="changed"):
            revalidate_local_activation(root, result, plan)


def test_forged_tree_digest(prepared):
    archive, root, args = prepared

    with local_preparation.prepare_local_toolchain(
        archive, root, **args
    ) as result:

        plan = plan_local_activation(root, result)

        forged = replace(
            plan,
            staged_tree_sha256="0" * 64,
        )

        with pytest.raises(LocalArchiveError, match="changed"):
            revalidate_local_activation(root, result, forged)



from app.services.toolchain_manager import local_backup


def test_backup_not_required(prepared, tmp_path):
    archive, root, args = prepared

    with local_preparation.prepare_local_toolchain(
        archive, root, **args
    ) as result:

        plan = plan_local_activation(root, result)

        backup_root = tmp_path / "backups"

        binding = local_backup.prepare_local_backup(
            root, backup_root, result, plan
        )

        assert binding.backup_required is False
        assert binding.backup_id is None
        assert binding.installation_authorized is False
        assert not backup_root.exists()


def test_existing_toolchain_backup_binding(prepared, tmp_path):
    archive, root, args = prepared

    destination = root / args["toolchain_id"]
    destination.mkdir()

    marker = destination / "original.txt"
    marker.write_text("original")

    backup_root = tmp_path / "backups"

    with local_preparation.prepare_local_toolchain(
        archive, root, **args
    ) as result:

        plan = plan_local_activation(root, result)

        binding = local_backup.prepare_local_backup(
            root, backup_root, result, plan
        )

        assert binding.backup_required is True
        assert binding.backup_id is not None
        assert binding.tree_sha256 == plan.destination_tree_sha256
        assert binding.installation_authorized is False

        saved = backup_root / binding.backup_id / "original.txt"

        assert saved.read_text() == "original"
        assert marker.read_text() == "original"

    assert marker.read_text() == "original"


def test_backup_digest_mismatch(prepared, tmp_path, monkeypatch):
    archive, root, args = prepared

    destination = root / args["toolchain_id"]
    destination.mkdir()

    marker = destination / "original.txt"
    marker.write_text("original")

    original_verify = local_backup.verify_backup_integrity

    def wrong_digest(*args, **kwargs):
        result = original_verify(*args, **kwargs)
        return {**result, "tree_sha256": "0" * 64}

    monkeypatch.setattr(
        local_backup,
        "verify_backup_integrity",
        wrong_digest,
    )

    with local_preparation.prepare_local_toolchain(
        archive, root, **args
    ) as result:

        plan = plan_local_activation(root, result)

        with pytest.raises(LocalArchiveError, match="binding"):
            local_backup.prepare_local_backup(
                root, tmp_path / "backups", result, plan
            )

        assert marker.read_text() == "original"


def test_backup_overlap_rejected(prepared):
    archive, root, args = prepared

    destination = root / args["toolchain_id"]
    destination.mkdir()

    with local_preparation.prepare_local_toolchain(
        archive, root, **args
    ) as result:

        plan = plan_local_activation(root, result)

        with pytest.raises(LocalArchiveError, match="Overlapping"):
            local_backup.prepare_local_backup(
                root, root / "backups", result, plan
            )


def test_backup_after_lock_release_rejected(prepared, tmp_path):
    archive, root, args = prepared

    with local_preparation.prepare_local_toolchain(
        archive, root, **args
    ) as result:

        plan = plan_local_activation(root, result)

    with pytest.raises(LocalArchiveError, match="lock"):
        local_backup.prepare_local_backup(
            root, tmp_path / "backups", result, plan
        )


def test_backup_changed_installation_rejected(prepared, tmp_path):
    archive, root, args = prepared

    destination = root / args["toolchain_id"]
    destination.mkdir()

    marker = destination / "original.txt"
    marker.write_text("original")

    with local_preparation.prepare_local_toolchain(
        archive, root, **args
    ) as result:

        plan = plan_local_activation(root, result)

        marker.write_text("changed")

        with pytest.raises(LocalArchiveError, match="changed"):
            local_backup.prepare_local_backup(
                root, tmp_path / "backups", result, plan
            )

        assert marker.read_text() == "changed"
        assert not (tmp_path / "backups").exists()
