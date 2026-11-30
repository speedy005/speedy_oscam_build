"""Archive-to-transaction restore integration for isolated tests."""

from dataclasses import dataclass
from pathlib import Path

from installer.restore_shared_lock import (
    isolated_restore_runtime_reservation,
)
from installer.restore_extraction import (
    prepare_extracted_restore,
)
from installer.restore_local_staging import (
    create_isolated_restore_staging,
)
from installer.restore_staging_transfer import (
    transfer_isolated_restore_staging,
)
from installer.restore_transaction_flow import (
    _run_isolated_transaction,
)


class RestoreArchiveIntegrationError(RuntimeError):
    """Archive restore integration could not complete."""


@dataclass(frozen=True)
class RestoreArchiveIntegrationResult:
    transaction: object
    staging: object
    transfer: object
    archive_sha256: str
    archive_manifest_sha256: str
    preparation_completed: bool = True
    shared_runtime_lock: bool = True
    production_authorized: bool = False


def _require(condition, message):
    if not condition:
        raise RestoreArchiveIntegrationError(message)


def run_isolated_archive_restore(
    sandbox,
    archive_path,
    *,
    expected_sha256,
    expected_manifest_sha256=None,
    progress=None,
):
    """Prepare, transfer and restore under one runtime lock."""

    with isolated_restore_runtime_reservation(
        sandbox
    ) as reservation:

        program = sandbox / "program"
        runtime = sandbox / "runtime"
        control = sandbox / "control"

        preparation_control = (
            sandbox / "archive-preparation-control"
        )

        extraction_root = (
            sandbox / "archive-extraction"
        )

        _require(
            isinstance(archive_path, Path)
            and archive_path.is_absolute()
            and archive_path.parent == sandbox
            and archive_path.resolve(strict=True)
            == archive_path
            and archive_path.is_file(),
            "Isolated archive required.",
        )

        _require(
            control.is_dir()
            and control.resolve(strict=True) == control
            and not any(control.iterdir()),
            "Existing transaction evidence retained.",
        )

        _require(
            progress is None or callable(progress),
            "Invalid progress callback.",
        )

        preparation_control.mkdir(mode=0o700)
        extraction_root.mkdir(mode=0o700)

        staging = create_isolated_restore_staging(
            sandbox
        )

        with prepare_extracted_restore(
            archive_path,
            program,
            runtime,
            preparation_control,
            extraction_root,
            expected_sha256=expected_sha256,
            expected_manifest_sha256=(
                expected_manifest_sha256
            ),
            progress=progress,
            reservation=reservation,
        ) as extracted:

            reservation.verify(runtime)

            transfer = transfer_isolated_restore_staging(
                sandbox,
                staging,
                extracted.program_root,
                extracted.runtime_root,
                progress=progress,
            )

            archive_sha256 = extracted.archive_sha256
            manifest_sha256 = extracted.manifest_sha256

        # Extraction and preparation must both finish
        # successfully before any target exchange.

        reservation.verify(runtime)

        _require(
            not any(extraction_root.iterdir()),
            "Temporary extraction remains incomplete.",
        )

        transaction = _run_isolated_transaction(
            sandbox,
            staging=staging,
            expected_staging_sha256=(
                transfer.manifest_sha256
            ),
            progress=progress,
            reservation=reservation,
        )

        return RestoreArchiveIntegrationResult(
            transaction=transaction,
            staging=staging,
            transfer=transfer,
            archive_sha256=archive_sha256,
            archive_manifest_sha256=manifest_sha256,
        )
