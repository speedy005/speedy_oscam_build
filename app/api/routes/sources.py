from app.services.source_manager.operations import switch_registered_source_revision
from app.services.source_manager.operations import recover_registered_source_commit
from app.services.source_manager.revisions import inspect_git_registry_recovery
from app.api.schemas.source import SourceRevisionSwitchRequest
from pathlib import Path
from fastapi import APIRouter, HTTPException, Response, status

from app.api.schemas.source import SourceCreate, SourceInfo
from app.services.source_manager.checkout import SourceCheckoutError
from app.services.source_manager.nitro_checkout_runtime import (
    CheckoutRuntimeUnavailable,
    checkout_with_runtime,
)
from app.services.source_manager.operations import (
    checkout_registered_source,
    fast_forward_registered_source,
    fetch_registered_source,
)
from app.services.source_manager.revisions import get_git_head_commit, list_git_revisions, preview_git_update
from app.services.source_manager.catalog import get_source_options
from app.services.source_manager.registry import (
    SourceRegistryError,
    get_source,
    list_sources,
    register_source,
    remove_source,
)

router = APIRouter(prefix="/api/sources", tags=["Sources"])


@router.get("", response_model=list[SourceInfo])
def sources_list():
    try:
        return list_sources()
    except SourceRegistryError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.post(
    "",
    response_model=SourceInfo,
    status_code=status.HTTP_201_CREATED,
)
def sources_register(data: SourceCreate):
    try:
        return register_source(data)
    except SourceRegistryError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/options")
def sources_options():
    """Return safe, statically configured OSCam repository choices."""
    return get_source_options()


@router.get("/{source_id}", response_model=SourceInfo)
def sources_detail(source_id: str):
    try:
        return get_source(source_id)
    except SourceRegistryError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.delete("/{source_id}", status_code=status.HTTP_204_NO_CONTENT)
def sources_remove(source_id: str):
    try:
        remove_source(source_id)
    except SourceRegistryError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    return Response(status_code=status.HTTP_204_NO_CONTENT)



@router.get("/{source_id}/revisions")
def sources_revisions(source_id: str) -> dict[str, list[str] | str]:
    """List local Git revisions and the currently checked-out commit."""
    try:
        source = get_source(source_id)
    except SourceRegistryError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    try:
        revisions = list_git_revisions(source)

        if source.checkout_path is None:
            raise SourceCheckoutError(
                "Für diese Quelle existiert noch kein Checkout."
            )

        revisions["head_commit"] = get_git_head_commit(
            Path(source.checkout_path)
        )
        return revisions
    except SourceCheckoutError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/{source_id}/update-preview")
def sources_update_preview(source_id: str) -> dict[str, object]:
    """Preview locally known Git updates without contacting the remote."""
    try:
        source = get_source(source_id)
    except SourceRegistryError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    try:
        return preview_git_update(source)
    except SourceCheckoutError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc






@router.get("/{source_id}/recovery-preview")
def sources_recovery_preview(source_id: str) -> dict[str, object]:
    """Read-only preview of a possible Git registry commit recovery."""
    try:
        source = get_source(source_id)
    except SourceRegistryError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    try:
        return inspect_git_registry_recovery(source)
    except SourceCheckoutError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

@router.post("/{source_id}/recover-commit")
def sources_recover_commit(source_id: str) -> dict[str, object]:
    """Explicitly reconcile a verified Git HEAD with its registry commit."""
    try:
        return recover_registered_source_commit(source_id)
    except SourceCheckoutError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except SourceRegistryError as exc:
        message = str(exc)
        status_code = (
            404 if "wurde nicht gefunden" in message else 503
        )
        raise HTTPException(
            status_code=status_code,
            detail=message,
        ) from exc

@router.post("/{source_id}/fast-forward")
def sources_fast_forward(source_id: str) -> dict[str, object]:
    """Apply an explicitly requested Git fast-forward."""
    try:
        return fast_forward_registered_source(source_id)
    except SourceCheckoutError as exc:
        raise HTTPException(
            status_code=409,
            detail=str(exc),
        ) from exc
    except SourceRegistryError as exc:
        message = str(exc)
        status_code = (
            404 if "wurde nicht gefunden" in message else 503
        )
        raise HTTPException(
            status_code=status_code,
            detail=message,
        ) from exc


@router.post("/{source_id}/fetch")
def sources_fetch(source_id: str) -> dict[str, object]:
    """Fetch Git remote references only after an explicit POST request."""
    from app.api.routes.builds import get_bound_runtime
    from app.services.source_manager.nitro_checkout_runtime import fetch_with_runtime

    try:
        return fetch_with_runtime(
            get_bound_runtime(),
            source_id,
            fetch_operation=fetch_registered_source,
        )
    except CheckoutRuntimeUnavailable as exc:
        raise HTTPException(
            status_code=503, detail=str(exc)
        ) from exc
    except SourceRegistryError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except SourceCheckoutError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/{source_id}/checkout", response_model=SourceInfo)
def sources_checkout(source_id: str):
    """Explicitly create a managed Git or SVN checkout."""
    from app.api.routes.builds import get_bound_runtime

    try:
        return checkout_with_runtime(
            get_bound_runtime(),
            source_id,
            checkout_operation=checkout_registered_source,
        )
    except CheckoutRuntimeUnavailable as exc:
        raise HTTPException(
            status_code=503,
            detail=str(exc),
        ) from exc
    except SourceCheckoutError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except SourceRegistryError as exc:
        if "wurde nicht gefunden" in str(exc):
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        raise HTTPException(status_code=503, detail=str(exc)) from exc



@router.post("/{source_id}/revision", response_model=SourceInfo)
def switch_source_revision(
    source_id: str,
    request: SourceRevisionSwitchRequest,
) -> SourceInfo:
    """Switch a managed Git source to an existing branch or tag."""
    try:
        switch_registered_source_revision(
            source_id,
            request.revision,
        )
        return get_source(source_id)
    except SourceCheckoutError as exc:
        raise HTTPException(
            status_code=409,
            detail=str(exc),
        ) from exc
    except SourceRegistryError as exc:
        message = str(exc)
        status = (
            404 if "wurde nicht gefunden" in message else 503
        )
        raise HTTPException(
            status_code=status,
            detail=message,
        ) from exc
