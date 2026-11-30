"""Coordinated restore using verified filesystem-local staging."""

from dataclasses import dataclass
from pathlib import Path
import tempfile

from installer.restore_local_staging import (
    create_isolated_restore_staging,
)
from installer.restore_staging_transfer import (
    transfer_isolated_restore_staging,
)
from installer.restore_transaction_flow import (
    _run_isolated_transaction,
)
from installer.restore_journal import (
    inspect_restore_journal,
)
from installer.restore_startup_release import (
    release_isolated_restore_startup,
)


class RestoreCoordinatedIntegrationError(RuntimeError):
    """Coordinated isolated restore failed."""


@dataclass(frozen=True)
class RestoreCoordinatedResult:
    transaction: object
    staging: object
    transfer: object
    production_authorized: bool = False


def run_coordinated_isolated_restore(
    sandbox,
    *,
    progress=None,
):
    """Transfer prepared content and execute the existing transaction."""

    if not (
        isinstance(sandbox, Path)
        and sandbox.is_absolute()
        and sandbox.resolve(strict=True) == sandbox
        and sandbox.parent
        == Path(tempfile.gettempdir()).resolve()
        and sandbox.name.startswith(
            "speedy-restore-integration-"
        )
    ):
        raise RestoreCoordinatedIntegrationError(
            "Dedicated integration fixture required."
        )

    if progress is not None and not callable(progress):
        raise RestoreCoordinatedIntegrationError(
            "Invalid progress callback."
        )

    if inspect_restore_journal(
        sandbox / "runtime"
    ) is not None:
        raise RestoreCoordinatedIntegrationError(
            "Existing restore journal retained."
        )

    if any((sandbox / "control").iterdir()):
        raise RestoreCoordinatedIntegrationError(
            "Existing transaction evidence retained."
        )

    staging = create_isolated_restore_staging(
        sandbox
    )

    transfer = transfer_isolated_restore_staging(
        sandbox,
        staging,
        sandbox / "restored-program",
        sandbox / "restored-runtime",
        progress=progress,
    )

    transaction = _run_isolated_transaction(
        sandbox,
        staging=staging,
        expected_staging_sha256=transfer.manifest_sha256,
        progress=progress,
    )

    return RestoreCoordinatedResult(
        transaction=transaction,
        staging=staging,
        transfer=transfer,
    )


def release_coordinated_isolated_restore(
    sandbox, *, transaction_id
):
    """Release using persistent transaction evidence."""

    return release_isolated_restore_startup(
        sandbox,
        transaction_id=transaction_id,
    )
