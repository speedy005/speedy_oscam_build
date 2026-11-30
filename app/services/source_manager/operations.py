"""Coordinate explicit managed source checkout operations."""

from __future__ import annotations

from threading import Lock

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


def checkout_registered_source(source_id: str) -> SourceInfo:
    """Checkout a registered remote source only when explicitly requested."""
    if not _CHECKOUT_LOCK.acquire(blocking=False):
        raise SourceCheckoutError(
            "Ein verwalteter Checkout läuft bereits."
        )

    try:
        try:
            with managed_checkout_lock():
                return _checkout_registered_source_locked(source_id)
        except SourceLockError as exc:
            raise SourceCheckoutError(str(exc)) from exc
    finally:
        _CHECKOUT_LOCK.release()


def _checkout_registered_source_locked(source_id: str) -> SourceInfo:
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

    if source.source_type == SourceType.GIT:
        destination = checkout_git(source)
    elif source.source_type == SourceType.SVN:
        destination = checkout_svn(source)
    else:
        raise SourceCheckoutError("Nicht unterstützter Quellentyp.")

    try:
        return record_source_checkout(source.id, destination)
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


def fetch_registered_source(source_id: str) -> dict[str, object]:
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

                return fetch_git_remote(source)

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
