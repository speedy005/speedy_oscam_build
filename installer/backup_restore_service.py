"""Shared backup service and isolated restore integration."""

from dataclasses import dataclass
from pathlib import Path
import os
import shutil
import tempfile

from installer.backup_catalog import (
    create_verified_backup,
    inspect_published_backup,
    list_published_backups,
)

from installer.backup_archive_verification import (
    verify_backup_archive,
)

from installer.restore_archive_integration import (
    run_isolated_archive_restore,
)

from installer.download_storage import (
    _open_private_directory,
)

from installer.restore_prepared_diagnosis import (
    _directory_identity,
)


@dataclass(frozen=True)
class BackupRestoreService:
    program_root: Path
    runtime_root: Path
    control_root: Path
    archive_root: Path

    def create(self, *, reason="manual", progress=None, reservation=None):
        return create_verified_backup(
            self.program_root,
            self.runtime_root,
            self.control_root,
            self.archive_root,
            reason=reason,
            progress=progress,
            **(
                {"reservation": reservation}
                if reservation is not None
                else {}
            ),
        )

    def catalog(self):
        return list_published_backups(
            self.archive_root
        )

    def verify(self, backup_id):
        return inspect_published_backup(
            self.archive_root, backup_id
        )

    def restore_isolated(
        self,
        backup_id,
        sandbox,
        *,
        confirmed=False,
        progress=None,
    ):
        """Restore a verified backup into a dedicated test fixture."""

        if confirmed is not True:
            raise ValueError(
                "Explicit restore confirmation required."
            )

        if (
            not isinstance(sandbox, Path)
            or not sandbox.is_absolute()
            or sandbox.resolve(strict=True) != sandbox
            or sandbox.parent
                != Path(tempfile.gettempdir()).resolve()
            or not sandbox.name.startswith(
                "speedy-restore-integration-"
            )
        ):
            raise ValueError(
                "Dedicated isolated sandbox required."
            )

        if progress is not None and not callable(progress):
            raise ValueError("Invalid progress callback.")

        for root in (
            self.program_root,
            self.runtime_root,
            self.control_root,
            self.archive_root,
        ):
            if (
                root == sandbox
                or root in sandbox.parents
                or sandbox in root.parents
            ):
                raise ValueError(
                    "Restore sandbox overlaps backup service."
                )

        identity = _directory_identity(sandbox)

        entry = self.verify(backup_id)

        source = (
            entry.directory
            / "speedy-oscam-backup.tar.gz"
        )

        if _directory_identity(sandbox) != identity:
            raise ValueError("Restore sandbox changed.")

        fd, name = tempfile.mkstemp(
            prefix=".verified-restore-",
            suffix=".tar.gz",
            dir=sandbox,
        )

        snapshot = Path(name)

        try:
            with os.fdopen(fd, "wb") as output:
                os.fchmod(output.fileno(), 0o600)

                with source.open("rb") as reader:
                    shutil.copyfileobj(
                        reader, output, 1024 * 1024
                    )

                output.flush()
                os.fsync(output.fileno())

            verify_backup_archive(
                snapshot,
                expected_sha256=entry.sha256,
                expected_manifest_sha256=(
                    entry.manifest_sha256
                ),
            )

            if self.verify(backup_id) != entry:
                raise ValueError(
                    "Published backup changed."
                )

            if _directory_identity(sandbox) != identity:
                raise ValueError("Restore sandbox changed.")

            directory = _open_private_directory(
                sandbox
            )

            try:
                os.fsync(directory)
            finally:
                os.close(directory)

            return run_isolated_archive_restore(
                sandbox,
                snapshot,
                expected_sha256=entry.sha256,
                expected_manifest_sha256=(
                    entry.manifest_sha256
                ),
                progress=progress,
            )

        finally:
            # Remove only the temporary archive copy.
            # Persistent backups and transaction evidence remain.
            if _directory_identity(sandbox) == identity:
                snapshot.unlink(missing_ok=True)
