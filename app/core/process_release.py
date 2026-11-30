"""Controlled release of archived process journals.

Requires the runtime instance lock, closed task admission,
an idle task registry and successful runner shutdown.

Never use this module for automatic crash recovery.
"""

import os

from app.core.process_archive import (
    archive_completed_process,
    archive_name,
    _collect_evidence,
    _encode_evidence,
    _verify_archive,
)
from app.core.process_reservation import (
    open_root,
    reservation_name,
)
from app.core.process_registration import (
    registration_name,
)
from app.core.process_completion_record import (
    completion_name,
)


class ProcessReleaseError(RuntimeError):
    """Process journal release could not be confirmed."""


def release_completed_process(
    root, build_id, *, expected_records=None
):
    """Archive and release a confirmed direct child record.

    An interrupted release leaves the runtime unclean.
    Remaining journals must not be automatically discarded.
    """

    try:
        directory = open_root(root)

        try:
            records = _collect_evidence(
                directory, build_id
            )

            if expected_records is not None:
                if (
                    type(expected_records) is not tuple
                    or len(expected_records) != 3
                    or records != expected_records
                ):
                    raise ProcessReleaseError(
                        "Bound release evidence mismatch."
                    )

            expected_name = archive_name(
                build_id, records[0].token
            )

            expected_content = _encode_evidence(records)

            if expected_records is None:
                name = archive_completed_process(
                    root, build_id
                )
            else:
                name = archive_completed_process(
                    root,
                    build_id,
                    expected_records=expected_records,
                )

            if name != expected_name:
                raise ProcessReleaseError(
                    "Archive identity mismatch."
                )

            _verify_archive(
                directory,
                expected_name,
                expected_content,
            )

            os.fsync(directory)

            if _collect_evidence(
                directory, build_id
            ) != records:
                raise ProcessReleaseError(
                    "Journal evidence changed."
                )

            names = (
                completion_name(build_id),
                registration_name(build_id),
                reservation_name(build_id),
            )

            for journal in names:
                os.unlink(
                    journal, dir_fd=directory
                )

                os.fsync(directory)

            _verify_archive(
                directory,
                expected_name,
                expected_content,
            )

            os.fsync(directory)

            for journal in names:
                try:
                    os.stat(
                        journal,
                        dir_fd=directory,
                        follow_symlinks=False,
                    )
                except FileNotFoundError:
                    continue

                raise ProcessReleaseError(
                    "Process journal still present."
                )

            return expected_name

        finally:
            os.close(directory)

    except ProcessReleaseError:
        raise
    except Exception as exc:
        raise ProcessReleaseError(
            "Controlled process release incomplete."
        ) from exc
