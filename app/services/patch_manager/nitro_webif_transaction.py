"""Transactional WebIf identification for already patched sources."""

from pathlib import Path

from .finalization import _read_source, _write_source
from .integrity import (
    snapshot_workspace,
    assert_workspace_unchanged,
)
from .marker import read_patch_marker
from .transaction import (
    PatchTransactionError,
    stage_patch_workspace,
    validate_staged_workspace,
)
from .webif import prepare_webif_patch
from .workspace_exchange import exchange_workspaces
from .workspace_lock import lock_workspace
from .backup_storage import _restore_permissions


def apply_existing_patch_webif(
    workspace: Path,
    *,
    enabled: bool,
) -> bool:
    """Add WebIf identification without reapplying patches.

    The caller must own the build reservation.

    Disabled, unpatched and already finalized workspaces
    are not modified.
    """

    if type(enabled) is not bool:
        raise ValueError("Invalid WebIf option.")

    if not enabled:
        return False

    with lock_workspace(workspace) as original:
        marker = read_patch_marker(original)

        if marker is None:
            return False

        before = snapshot_workspace(original)

        config_data = _read_source(original / "config.h")
        oscam_data = _read_source(original / "oscam.c")

        result = prepare_webif_patch(
            config_data,
            oscam_data,
            marker,
        )

        assert_workspace_unchanged(
            before,
            snapshot_workspace(original),
        )

        if not result.changed:
            return False

        with stage_patch_workspace(original) as staged:
            _restore_permissions(original, staged)

            assert_workspace_unchanged(
                before,
                snapshot_workspace(staged),
            )

            _write_source(
                staged / "config.h",
                config_data,
                result.config_data,
            )

            _write_source(
                staged / "oscam.c",
                oscam_data,
                result.oscam_data,
            )

            validate_staged_workspace(staged)

            if read_patch_marker(staged) != marker:
                raise PatchTransactionError(
                    "Patch marker changed during WebIf update."
                )

            verified = prepare_webif_patch(
                _read_source(staged / "config.h"),
                _read_source(staged / "oscam.c"),
                marker,
            )

            if verified.changed:
                raise PatchTransactionError(
                    "WebIf finalization verification failed."
                )

            expected = {
                entry.path: entry
                for entry in before.entries
            }

            actual = {
                entry.path: entry
                for entry in snapshot_workspace(staged).entries
            }

            if expected.keys() != actual.keys():
                raise PatchTransactionError(
                    "Unexpected WebIf workspace entries."
                )

            for name, old in expected.items():
                new = actual[name]

                if name in {"config.h", "oscam.c"}:
                    if (
                        old.kind != new.kind
                        or old.mode != new.mode
                    ):
                        raise PatchTransactionError(
                            "Unexpected WebIf source permissions."
                        )
                elif old != new:
                    raise PatchTransactionError(
                        "Unexpected WebIf workspace modification."
                    )

            assert_workspace_unchanged(
                before,
                snapshot_workspace(original),
            )

            exchange_workspaces(original, staged)

        return True
