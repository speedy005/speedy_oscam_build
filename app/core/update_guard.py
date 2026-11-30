"""Fail-closed startup guard for interrupted updates."""

import os


UPDATE_PENDING = ".speedy-update-pending"


class UpdateRecoveryRequired(RuntimeError):
    """An interrupted update requires recovery before startup."""


def require_update_clear(directory_fd):
    """Reject unresolved update markers and transaction anchors."""

    for marker in (
        UPDATE_PENDING,
        UPDATE_RELEASE_PENDING,
        UPDATE_TRANSACTION_ANCHOR,
        UPDATE_STARTUP_RECEIPT,
        UPDATE_TERMINAL_AUTHORIZATION,
    ):

        try:

            os.stat(
                marker,
                dir_fd=directory_fd,
                follow_symlinks=False,
            )

        except FileNotFoundError:

            continue

        except OSError as exc:

            raise UpdateRecoveryRequired(
                "Update recovery state unavailable."
            ) from exc

        raise UpdateRecoveryRequired(
            "Interrupted update requires recovery."
        )

UPDATE_RELEASE_PENDING = ".speedy-update-release-pending"

UPDATE_TRANSACTION_ANCHOR = '.speedy-update-transaction-anchor'


def require_update_markers_clear(directory_fd):
    """Check temporary update markers only; not startup authorization."""

    for marker in (
        UPDATE_PENDING,
        UPDATE_RELEASE_PENDING,
    ):

        try:

            os.stat(
                marker,
                dir_fd=directory_fd,
                follow_symlinks=False,
            )

        except FileNotFoundError:

            continue

        except OSError as exc:

            raise UpdateRecoveryRequired(
                "Update recovery state unavailable."
            ) from exc

        raise UpdateRecoveryRequired(
            "Interrupted update requires recovery."
        )

UPDATE_STARTUP_RECEIPT = ".speedy-update-startup-receipt"

UPDATE_TERMINAL_AUTHORIZATION = ".speedy-update-terminal-authorization"

def _require_production_runtime_clear(runtime):
    """Verify runtime controls through a protected directory descriptor."""

    import os
    import stat

    if not runtime.is_absolute() or runtime.resolve() != runtime:
        raise UpdateRecoveryRequired(
            "Canonical runtime directory required."
        )

    flags = (
        os.O_RDONLY
        | os.O_DIRECTORY
        | os.O_NOFOLLOW
        | os.O_CLOEXEC
    )

    directory = os.open("/", flags)

    try:

        for component in runtime.parts[1:]:

            child = os.open(
                component,
                flags,
                dir_fd=directory,
            )

            os.close(directory)
            directory = child

        def identity(info):

            return (
                info.st_dev,
                info.st_ino,
                info.st_uid,
                info.st_mode,
            )

        before = os.fstat(directory)

        if (
            not stat.S_ISDIR(before.st_mode)
            or before.st_uid != os.geteuid()
            or before.st_mode & 0o022
        ):

            raise UpdateRecoveryRequired(
                "Unsafe production runtime directory."
            )

        if identity(before) != identity(
            runtime.stat(follow_symlinks=False)
        ):

            raise UpdateRecoveryRequired(
                "Production runtime directory changed."
            )

        require_update_clear(directory)

        if identity(before) != identity(
            os.fstat(directory)
        ) or identity(before) != identity(
            runtime.stat(follow_symlinks=False)
        ):

            raise UpdateRecoveryRequired(
                "Production runtime directory changed."
            )

        require_update_clear(directory)

    finally:

        os.close(directory)


def require_production_update_clear(layout):
    """Fail closed unless persistent production authorization is verified."""

    from app.core.installation_layout import (
        InstallationLayout,
        inspect_production_installation_binding,
    )

    from updater.update_recovery_storage import (
        read_production_state,
    )

    if type(layout) is not InstallationLayout:

        raise UpdateRecoveryRequired(
            "Verified production installation layout required."
        )

    try:

        _require_production_runtime_clear(
            layout.runtime_root
        )

        binding = inspect_production_installation_binding(
            layout
        )

        record = read_production_state(layout)

        if record["state"] != "ready":

            raise UpdateRecoveryRequired(
                "Persistent production state blocks startup: "
                + record["state"]
            )

        if record["production_authorized"] is not True:

            raise UpdateRecoveryRequired(
                "Persistent production authorization unavailable."
            )

        if inspect_production_installation_binding(
            layout
        ) != binding:

            raise UpdateRecoveryRequired(
                "Production installation binding changed."
            )

        if read_production_state(layout) != record:

            raise UpdateRecoveryRequired(
                "Persistent production state changed."
            )

        _require_production_runtime_clear(
            layout.runtime_root
        )

        raise UpdateRecoveryRequired(
            "Production authorization verifier unavailable."
        )

    except UpdateRecoveryRequired:

        raise

    except Exception as exc:

        raise UpdateRecoveryRequired(
            "Persistent production startup evidence unavailable."
        ) from exc


def require_verified_local_startup(layout):
    """Require current local readiness and full installation integrity.

    The caller must hold the production runtime instance lock.
    This function does not modify persistent authorization evidence.
    """

    from app.core.installation_layout import (
        InstallationLayout,
        _trusted_production_home,
        inspect_production_installation_binding,
        inspect_production_installation_marker,
    )
    from installer.foundation import installer_control_root
    from installer.installation_receipt import (
        InstallationReceipt,
        LOCAL_INTEGRITY_SCHEMA_VERSION,
        read_installation_receipt,
    )
    from updater.update_recovery_storage import (
        read_production_state,
        verify_local_readiness_state,
    )

    try:
        if type(layout) is not InstallationLayout:
            raise ValueError("Verified installation layout required.")

        _require_production_runtime_clear(layout.runtime_root)

        binding = inspect_production_installation_binding(layout)
        marker = inspect_production_installation_marker(layout)

        control = installer_control_root(
            _trusted_production_home()
        )

        receipt = read_installation_receipt(control)

        if (
            type(receipt) is not InstallationReceipt
            or receipt.schema != LOCAL_INTEGRITY_SCHEMA_VERSION
            or receipt.program_root != str(layout.program_root)
            or receipt.evidence_only is not True
            or receipt.installation_complete is not False
            or receipt.startup_authorized is not False
            or receipt.production_authorized is not False
        ):
            raise ValueError("Verified local receipt required.")

        state = read_production_state(layout)

        if (
            type(state) is not dict
            or type(state.get("schema")) is not int
            or state.get("schema") != 2
            or state.get("state") != "ready"
            or state.get("revision") != 1
            or state.get("transaction_id") is not None
            or state.get("installation_id") != layout.installation_id
            or state.get("evidence_sha256") != receipt.integrity_sha256
            or state.get("production_authorized") is not False
        ):
            raise ValueError("Verified local readiness required.")

        expected = verify_local_readiness_state(
            layout, control, receipt
        )

        if expected != state:
            raise ValueError("Local readiness evidence mismatch.")

        if read_production_state(layout) != state:
            raise ValueError("Production state changed.")

        if read_installation_receipt(control) != receipt:
            raise ValueError("Installation receipt changed.")

        if inspect_production_installation_binding(layout) != binding:
            raise ValueError("Production binding changed.")

        if inspect_production_installation_marker(layout) != marker:
            raise ValueError("Installation marker changed.")

        _require_production_runtime_clear(layout.runtime_root)

    except UpdateRecoveryRequired:
        raise

    except (OSError, ValueError, RuntimeError, TypeError,
            AttributeError, KeyError) as exc:
        raise UpdateRecoveryRequired(
            "Verified local startup required."
        ) from exc
