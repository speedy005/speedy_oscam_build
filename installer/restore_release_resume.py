"""Resume an interrupted isolated restore startup release."""

from pathlib import Path

import hashlib
import json
import os
import tempfile

from app.core.runtime_recovery import (
    require_process_evidence_clear,
)

from installer.download_storage import (
    _open_private_directory,
)

from installer.maintenance_lock import (
    runtime_instance_lock,
)

from installer.restore_journal import (
    decode_restore_journal,
    inspect_restore_journal,
    _persist,
)

from installer.restore_release_receipt import (
    _read as read_receipt,
    _canonical,
)

from installer.restore_release_guard import (
    verify_release_guard,
)

from installer.restore_transaction_binding import (
    verify_restore_binding,
    resolve_isolated_restore_exchanges,
)

from installer.restore_transaction_digest import (
    restore_manifest_digest,
)

from installer.backup_manifest import (
    prepare_backup_manifest,
)

from installer.restore_startup_release import (
    release_isolated_restore_startup,
)


class RestoreReleaseResumeError(RuntimeError):
    """Interrupted release cannot safely be resumed."""


def _require(condition, message):
    if not condition:
        raise RestoreReleaseResumeError(message)


def _load_receipt(control, transaction_id):
    directory = _open_private_directory(control)

    try:
        raw = read_receipt(directory)

        _require(
            raw is not None,
            "Release receipt missing.",
        )

        envelope = json.loads(raw)

        _require(
            isinstance(envelope, dict)
            and set(envelope) == {
                "document", "sha256"
            },
            "Invalid release receipt envelope.",
        )

        document = envelope["document"]

        _require(
            isinstance(document, dict)
            and set(document) == {
                "schema",
                "transaction_id",
                "state",
                "binding_sha256",
                "manifest_sha256",
                "journal",
                "release_prepared",
            },
            "Invalid release receipt document.",
        )

        _require(
            _canonical(envelope) + b"\n" == raw
            and hashlib.sha256(
                _canonical(document)
            ).hexdigest() == envelope["sha256"],
            "Release receipt integrity mismatch.",
        )

        _require(
            type(document["schema"]) is int
            and document["schema"] == 1
            and document["transaction_id"]
            == transaction_id
            and document["release_prepared"] is True,
            "Release receipt identity mismatch.",
        )

        journal = decode_restore_journal(
            _canonical(document["journal"]) + b"\n"
        )

        _require(
            journal.transaction_id == transaction_id
            and journal.state == document["state"]
            and journal.state in {
                "committed", "rolled_back"
            },
            "Receipt journal mismatch.",
        )

        _require(
            journal.binding_sha256 is not None
            and journal.binding_sha256
            == document["binding_sha256"],
            "Receipt binding anchor mismatch.",
        )

        expected = (
            journal.current_sha256
            if journal.state == "rolled_back"
            else journal.restored_sha256
        )

        _require(
            document["manifest_sha256"] == expected,
            "Receipt manifest mismatch.",
        )

        _require(
            read_receipt(directory) == raw,
            "Release receipt changed.",
        )

        return journal, document, raw

    finally:
        os.close(directory)


def resume_isolated_restore_release(
    sandbox,
    *,
    transaction_id,
):
    """Reconstruct terminal evidence and retry verified release."""

    try:
        _require(
            isinstance(sandbox, Path)
            and sandbox.is_absolute()
            and sandbox.resolve() == sandbox
            and sandbox.is_dir()
            and sandbox.parent
            == Path(tempfile.gettempdir()).resolve()
            and sandbox.name.startswith(
                "speedy-restore-integration-"
            ),
            "Isolated restore sandbox required.",
        )

        program = sandbox / "program"
        runtime = sandbox / "runtime"

        with runtime_instance_lock(
            runtime, create=True
        ):
            require_process_evidence_clear(runtime)

            directory = _open_private_directory(
                runtime
            )

            try:
                guard_identity = verify_release_guard(
                    directory, transaction_id
                )

                control = (
                    sandbox / "control"
                    / transaction_id
                )

                journal, document, raw = _load_receipt(
                    control, transaction_id
                )

                exchanges = resolve_isolated_restore_exchanges(
                    sandbox,
                    transaction_id,
                    journal.binding_sha256,
                )

                binding = verify_restore_binding(
                    control,
                    transaction_id,
                    exchanges,
                )

                _require(
                    binding == document["binding_sha256"],
                    "Receipt binding mismatch.",
                )

                digest = restore_manifest_digest(
                    prepare_backup_manifest(
                        program, runtime
                    )
                )

                _require(
                    digest == document["manifest_sha256"],
                    "Restore manifest mismatch.",
                )

                existing = inspect_restore_journal(
                    runtime
                )

                _require(
                    existing is None
                    or existing == journal,
                    "Existing restore journal mismatch.",
                )

                require_process_evidence_clear(runtime)

                _require(
                    verify_release_guard(
                        directory, transaction_id
                    ) == guard_identity,
                    "Release guard changed.",
                )

                _require(
                    verify_restore_binding(
                        control,
                        transaction_id,
                        exchanges,
                    ) == binding,
                    "Restore binding changed.",
                )

                _require(
                    _load_receipt(
                        control, transaction_id
                    )[2] == raw,
                    "Release receipt changed.",
                )

                if existing is None:
                    _persist(
                        directory, journal, None
                    )

                _require(
                    inspect_restore_journal(
                        runtime
                    ) == journal,
                    "Journal reconstruction failed.",
                )

                _require(
                    verify_release_guard(
                        directory, transaction_id
                    ) == guard_identity,
                    "Release guard changed.",
                )

            finally:
                os.close(directory)

        # Both persistent markers protect the runtime
        # between these two separately locked operations.
        # The release function repeats all verification.

        return release_isolated_restore_startup(
            sandbox,
            transaction_id=transaction_id,
        )

    except RestoreReleaseResumeError:
        raise

    except (
        OSError,
        ValueError,
        RuntimeError,
        TypeError,
        AttributeError,
        KeyError,
    ) as exc:
        raise RestoreReleaseResumeError(
            "Interrupted restore release cannot be resumed."
        ) from exc
