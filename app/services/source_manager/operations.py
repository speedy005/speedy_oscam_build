"""Coordinate explicit managed source checkout operations."""

from __future__ import annotations

from threading import Lock
from contextlib import contextmanager

from app.api.schemas.source import SourceInfo, SourceType
from app.services.source_manager.checkout import (
    SourceCheckoutError,
    checkout_git,
    checkout_svn,
)
from app.services.source_manager.registry import (
    SourceRegistryError,
    get_source,
    record_source_checkout,
    record_source_fast_forward,
    record_source_revision,
)
from app.services.source_manager.locking import (
    SourceLockError,
    managed_checkout_lock,
)
from app.services.source_manager.revisions import (
    apply_git_fast_forward,
    fetch_git_remote,
    switch_git_revision,
)


_CHECKOUT_LOCK = Lock()


def checkout_registered_source(
    source_id: str,
    *,
    url_precheck=None,
    command_runner=None,
) -> SourceInfo:
    """Checkout a registered remote source only when explicitly requested."""
    if url_precheck is not None and not callable(url_precheck):
        raise SourceCheckoutError("Invalid repository URL precheck.")

    if command_runner is not None and not callable(command_runner):
        raise SourceCheckoutError("Invalid repository command runner.")

    if not _CHECKOUT_LOCK.acquire(blocking=False):
        raise SourceCheckoutError(
            "Ein verwalteter Checkout läuft bereits."
        )

    try:
        try:
            with managed_checkout_lock():
                options = {}

                if url_precheck is not None:
                    options["url_precheck"] = url_precheck

                if command_runner is not None:
                    options["command_runner"] = command_runner

                return _checkout_registered_source_locked(
                    source_id,
                    **options,
                )
        except SourceLockError as exc:
            raise SourceCheckoutError(str(exc)) from exc
    finally:
        _CHECKOUT_LOCK.release()


def _checkout_registered_source_locked(
    source_id: str,
    *,
    url_precheck=None,
    command_runner=None,
) -> SourceInfo:
    """Perform checkout while holding the process-local checkout lock."""
    source = get_source(source_id)

    if source.source_type == SourceType.LOCAL:
        raise SourceCheckoutError(
            "Lokale Quellen benötigen keinen verwalteten Checkout."
        )

    if source.checkout_path is not None:
        raise SourceCheckoutError(
            "Für diese Quelle ist bereits ein Checkout registriert."
        )

    if source.source_type not in (
        SourceType.GIT,
        SourceType.SVN,
    ):
        raise SourceCheckoutError("Nicht unterstützter Quellentyp.")

    preferences = None

    if (
        source.source_type == SourceType.GIT
        or url_precheck is not None
    ):
        from app.services.nitro_preferences import snapshot_nitro_preferences

        try:
            preferences = snapshot_nitro_preferences()
        except RuntimeError as exc:
            raise SourceCheckoutError(
                "Invalid stored Nitro checkout preferences."
            ) from exc

    if url_precheck is not None:
        url_precheck(
            source,
            preferences=preferences,
        )

    checkout_options = {}

    if command_runner is not None:
        checkout_options["command_runner"] = command_runner

    if source.source_type == SourceType.GIT:
        if preferences is not None:
            checkout_options["clone_depth"] = (
                preferences.general_values()["GIT_CLONE_DEPTH"]
            )

        destination = checkout_git(
            source,
            **checkout_options,
        )
    else:
        destination = checkout_svn(
            source,
            **checkout_options,
        )

    try:
        registry_options = {}
        if command_runner is not None:
            registry_options["command_runner"] = command_runner

        return record_source_checkout(
            source.id,
            destination,
            **registry_options,
        )
    except SourceRegistryError as exc:
        raise SourceRegistryError(
            f"Checkout wurde unter '{destination}' erstellt, "
            f"aber die Registry konnte nicht aktualisiert werden: {exc}"
        ) from exc



def switch_registered_source_revision(
    source_id: str,
    revision: str,
) -> tuple[str, str]:
    """Switch a registered managed Git source under the checkout locks."""
    if not _CHECKOUT_LOCK.acquire(blocking=False):
        raise SourceCheckoutError(
            "Ein verwalteter Checkout läuft bereits."
        )

    try:
        try:
            with managed_checkout_lock():
                source = get_source(source_id)

                if source.source_type != SourceType.GIT:
                    raise SourceCheckoutError(
                        "Revisionswechsel wird nur für Git unterstützt."
                    )

                kind, name = switch_git_revision(source, revision)
                selected = f"{kind}:{name}"

                try:
                    record_source_revision(source.id, selected)
                except (SourceRegistryError, OSError) as exc:
                    raise SourceRegistryError(
                        "Git wurde erfolgreich auf "
                        f"'{selected}' umgeschaltet, aber die Registry "
                        "konnte nicht aktualisiert werden. "
                        "Git-Zustand und Registry können abweichen: "
                        f"{exc}"
                    ) from exc

                return kind, name
        except SourceLockError as exc:
            raise SourceCheckoutError(str(exc)) from exc
    finally:
        _CHECKOUT_LOCK.release()


def fetch_registered_source(source_id: str, *, command_runner=None) -> dict[str, object]:
    """Fetch a registered Git source under the managed checkout locks.

    This operation must only be called after an explicit user action.
    It does not switch the checked-out revision.
    """
    if not _CHECKOUT_LOCK.acquire(blocking=False):
        raise SourceCheckoutError(
            "Ein verwalteter Checkout oder Git-Vorgang läuft bereits."
        )

    try:
        try:
            with managed_checkout_lock():
                source = get_source(source_id)

                if source.source_type != SourceType.GIT:
                    raise SourceCheckoutError(
                        "Remote-Abruf wird nur für Git-Quellen unterstützt."
                    )

                return fetch_git_remote(
                    source,
                    **({"command_runner": command_runner} if command_runner is not None else {}),
                )

        except SourceLockError as exc:
            raise SourceCheckoutError(str(exc)) from exc
    finally:
        _CHECKOUT_LOCK.release()


def fast_forward_registered_source(source_id: str) -> dict[str, object]:
    """Apply an explicitly requested Git fast-forward under checkout locks.

    This function is not connected to an API route or GUI action.
    """
    if not _CHECKOUT_LOCK.acquire(blocking=False):
        raise SourceCheckoutError(
            "Ein verwalteter Checkout oder Git-Vorgang läuft bereits."
        )

    try:
        try:
            with managed_checkout_lock():
                source = get_source(source_id)

                if source.source_type != SourceType.GIT:
                    raise SourceCheckoutError(
                        "Fast-Forward wird nur für Git-Quellen unterstützt."
                    )

                result = apply_git_fast_forward(source)

                try:
                    updated = record_source_fast_forward(
                        source.id,
                        str(result["previous_commit"]),
                        str(result["head_commit"]),
                    )
                except (SourceRegistryError, OSError) as exc:
                    raise SourceRegistryError(
                        "Git-Fast-Forward wurde ausgeführt, aber die "
                        "Registry konnte nicht aktualisiert werden. "
                        "Git-HEAD und gespeicherter Commit können "
                        f"abweichen: {exc}"
                    ) from exc

                return {
                    **result,
                    "commit_hash": updated.commit_hash,
                    "revision": updated.revision,
                    "registry_updated": True,
                }

        except SourceLockError as exc:
            raise SourceCheckoutError(str(exc)) from exc
    finally:
        _CHECKOUT_LOCK.release()


def recover_registered_source_commit(source_id: str) -> dict[str, object]:
    """Explicitly reconcile a Git registry commit under checkout locks.

    No Git checkout, reset, merge, fetch, or build is performed.
    """
    from app.services.source_manager.revisions import (
        inspect_git_registry_recovery,
    )
    from app.services.source_manager.registry import (
        record_source_registry_recovery,
    )

    if not _CHECKOUT_LOCK.acquire(blocking=False):
        raise SourceCheckoutError(
            "Ein verwalteter Checkout oder Git-Vorgang läuft bereits."
        )

    try:
        try:
            with managed_checkout_lock():
                source = get_source(source_id)

                if source.source_type != SourceType.GIT:
                    raise SourceCheckoutError(
                        "Registry-Reparatur ist nur für Git-Quellen erlaubt."
                    )

                safety = inspect_git_registry_recovery(source)

                updated = record_source_registry_recovery(
                    source.id,
                    str(safety["previous_commit"]),
                    str(safety["head_commit"]),
                )

                return {
                    "source_id": source.id,
                    "previous_commit": safety["previous_commit"],
                    "head_commit": updated.commit_hash,
                    "revision": updated.revision,
                    "registry_updated": True,
                    "status": "registry_commit_recovered",
                }

        except SourceLockError as exc:
            raise SourceCheckoutError(str(exc)) from exc
    finally:
        _CHECKOUT_LOCK.release()


def auto_update_registered_source(
    source_id: str,
    *,
    preferences,
) -> dict[str, object]:
    """Refresh a registered source under both checkout locks."""
    from app.services.nitro_preferences import NitroPreferenceSnapshot

    # Preserve the existing no-operation behaviour without
    # acquiring locks for disabled or legacy preferences.
    if preferences is None:
        return {
            "source_id": source_id,
            "status": "skipped",
            "reason": "legacy_preferences",
            "updated": False,
        }

    if type(preferences) is not NitroPreferenceSnapshot:
        raise SourceCheckoutError(
            "Invalid Nitro repository update preferences."
        )

    setting = preferences.general_values()["NO_REPO_AUTOUPDATE"]

    if type(setting) is not int or setting not in (0, 1):
        raise SourceCheckoutError(
            "Invalid NO_REPO_AUTOUPDATE setting."
        )

    if setting == 1:
        return {
            "source_id": source_id,
            "status": "skipped",
            "reason": "disabled",
            "updated": False,
        }

    with source_update_workspace_lock():
        return _auto_update_registered_source_locked(
            source_id,
            preferences=preferences,
        )


@contextmanager
def source_update_workspace_lock():
    """Hold both checkout locks until workspace assignment completes."""
    if not _CHECKOUT_LOCK.acquire(blocking=False):
        raise SourceCheckoutError(
            "Ein verwalteter Checkout oder Git-Vorgang läuft bereits."
        )

    try:
        try:
            with managed_checkout_lock():
                yield
        except SourceLockError as exc:
            raise SourceCheckoutError(str(exc)) from exc
    finally:
        _CHECKOUT_LOCK.release()


def _auto_update_registered_source_locked(
    source_id: str,
    *,
    preferences,
    command_runner=None,
) -> dict[str, object]:
    """Refresh a source while both checkout locks are held."""

    if command_runner is not None and not callable(command_runner):
        raise SourceCheckoutError('Invalid repository command runner.')
    runner_options = (
        {'command_runner': command_runner}
        if command_runner is not None else {}
    )

    from app.services.nitro_preferences import NitroPreferenceSnapshot
    from .revisions import preview_git_update

    def skipped(reason):
        return {
            "source_id": source_id,
            "status": "skipped",
            "reason": reason,
            "updated": False,
        }

    if preferences is None:
        return skipped("legacy_preferences")

    if type(preferences) is not NitroPreferenceSnapshot:
        raise SourceCheckoutError(
            "Invalid Nitro repository update preferences."
        )

    setting = preferences.general_values()["NO_REPO_AUTOUPDATE"]

    if type(setting) is not int or setting not in (0, 1):
        raise SourceCheckoutError(
            "Invalid NO_REPO_AUTOUPDATE setting."
        )

    if setting == 1:
        return skipped("disabled")

    source = get_source(source_id)

    if source.source_type != SourceType.GIT:
        return skipped("unsupported_source_type")

    if source.checkout_path is None:
        return skipped("checkout_missing")

    # Conservative policy: never automatically move
    # an explicitly selected branch, tag or commit.
    if source.revision is not None:
        return skipped("explicit_revision")

    before = preview_git_update(source, **runner_options)

    if before["update_status"] in (
        "detached_head",
        "no_origin_tracking",
        "update_blocked",
    ):
        return skipped(before["update_status"])

    if before["update_status"] not in (
        "up_to_date",
        "fast_forward_available",
    ):
        raise SourceCheckoutError(
            "Unknown Git update state."
        )

    fetched = fetch_git_remote(source, **runner_options)

    if (
        fetched.get("status") != "fetched"
        or fetched.get("checkout_unchanged") is not True
        or fetched.get("head_commit")
        != before["head_commit"]
    ):
        raise SourceCheckoutError(
            "Git fetch verification failed."
        )

    preview = preview_git_update(source, **runner_options)

    if (
        preview["head_commit"] != before["head_commit"]
        or preview["branch"] != before["branch"]
        or preview["tracking_branch"]
        != before["tracking_branch"]
    ):
        raise SourceCheckoutError(
            "Git checkout changed during automatic update."
        )

    status = preview["update_status"]

    if status == "up_to_date":
        return {
            "source_id": source_id,
            "status": "up_to_date",
            "updated": False,
            "head_commit": preview["head_commit"],
        }

    if status in (
        "detached_head",
        "no_origin_tracking",
        "update_blocked",
    ):
        return skipped(status)

    if (
        status != "fast_forward_available"
        or preview["ahead"] != 0
        or type(preview["behind"]) is not int
        or preview["behind"] <= 0
    ):
        raise SourceCheckoutError(
            "Automatic fast-forward is not safe."
        )

    result = apply_git_fast_forward(source, **runner_options)

    if (
        result.get("status") != "fast_forward_applied"
        or result.get("previous_commit")
        != preview["head_commit"]
        or result.get("head_commit")
        != preview["remote_commit"]
    ):
        raise SourceCheckoutError(
            "Fast-forward evidence mismatch; "
            "manual recovery required."
        )

    try:
        updated = record_source_fast_forward(source.id, str(result['previous_commit']), str(result['head_commit']), **runner_options)
    except (SourceRegistryError, OSError) as exc:
        raise SourceRegistryError(
            "Automatic Git fast-forward completed, "
            "but registry recording failed. "
            "Manual recovery required."
        ) from exc

    return {
        **result,
        "commit_hash": updated.commit_hash,
        "revision": updated.revision,
        "registry_updated": True,
        "updated": True,
    }
