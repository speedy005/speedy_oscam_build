"""Independent local patch API."""

from fastapi import APIRouter, HTTPException, Request
from starlette.concurrency import run_in_threadpool

from app.services.patch_manager.local_import import (
    import_local_patch,
)
from app.services.patch_manager.download_transport import (
    MAX_DOWNLOAD_BYTES,
)

from app.core import config
from pydantic import BaseModel, ConfigDict, Field

from app.services.patch_manager.selection import (
    prepare_patch_selection,
    MAX_SELECTED_PATCHES,
)
from app.services.patch_manager.service import PatchManagerError
from app.services.patch_manager.catalog import (
    inspect_local_patch,
    list_local_patches,
)
from app.services.patch_manager.download_config import (
    _validate_name,
)


router = APIRouter(
    prefix="/api/patches",
    tags=["Patches"],
)


@router.get("")
def patches_list():
    root = config.PATCH_DIR

    if not root.exists() and not root.is_symlink():
        return {
            "total": 0,
            "valid": 0,
            "invalid": 0,
            "placeholders": 0,
            "patches": [],
        }

    try:
        return list_local_patches(root)

    except (ValueError, OSError, PatchManagerError) as exc:
        raise HTTPException(
            status_code=503,
            detail="Patch catalog unavailable.",
        ) from exc



import re

from app.services.patch_manager.backup import (
    PatchBackupError,
)
from app.services.patch_manager.backup_catalog import (
    list_patch_backups,
    inspect_patch_backup,
)
from app.services.patch_manager.transaction import (
    PatchTransactionError,
)


@router.get("/backups")
def patches_backups():
    try:
        return list_patch_backups(
            config.BACKUP_DIR / "patches"
        )
    except (
        ValueError,
        OSError,
        PatchBackupError,
        PatchTransactionError,
        PatchManagerError,
    ) as exc:
        raise HTTPException(
            status_code=503,
            detail=str(exc)[:2048],
        ) from exc


@router.get("/backups/{backup_id}")
def patches_backup_detail(backup_id: str):
    if not re.fullmatch(
        r"[0-9a-f]{64}", backup_id
    ):
        raise HTTPException(
            status_code=400,
            detail="Invalid backup ID.",
        )

    root = config.BACKUP_DIR / "patches"
    target = root / backup_id

    if root.is_symlink():
        raise HTTPException(
            status_code=503,
            detail="Invalid backup directory.",
        )

    if not target.exists() and not target.is_symlink():
        raise HTTPException(
            status_code=404,
            detail="Backup not found.",
        )

    try:
        return inspect_patch_backup(
            root, backup_id
        )
    except (
        ValueError,
        OSError,
        PatchBackupError,
        PatchTransactionError,
        PatchManagerError,
    ) as exc:
        raise HTTPException(
            status_code=422,
            detail=str(exc)[:2048],
        ) from exc


@router.get("/{name}")
def patch_detail(name: str):
    try:
        _validate_name(name)

    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail="Invalid patch filename.",
        ) from exc

    root = config.PATCH_DIR
    path = root / name

    if not path.exists() and not path.is_symlink():
        raise HTTPException(
            status_code=404,
            detail="Patch not found.",
        )

    try:
        return inspect_local_patch(root, name)

    except (ValueError, OSError, PatchManagerError) as exc:
        raise HTTPException(
            status_code=422,
            detail="Patch cannot be safely inspected.",
        ) from exc


@router.post("/import/{name}", status_code=201)
async def patch_import(name: str, request: Request):
    """Import a patch without replacing existing files."""

    try:
        _validate_name(name)
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail="Invalid patch filename.",
        ) from exc

    content_type = request.headers.get(
        "content-type", ""
    ).split(";")[0].strip().lower()

    if content_type != "application/octet-stream":
        raise HTTPException(
            status_code=415,
            detail="Expected application/octet-stream.",
        )

    data = bytearray()

    async for chunk in request.stream():
        if len(data) + len(chunk) > MAX_DOWNLOAD_BYTES:
            raise HTTPException(
                status_code=413,
                detail="Patch exceeds size limit.",
            )

        data.extend(chunk)

    try:
        result = await run_in_threadpool(
            import_local_patch,
            config.PATCH_DIR,
            name,
            bytes(data),
        )

    except (ValueError, OSError, PatchManagerError) as exc:
        status = (
            409
            if str(exc) == "Patch already exists."
            else 422
        )

        raise HTTPException(
            status_code=status,
            detail=str(exc)[:2048],
        ) from exc

    return {
        "name": result.name,
        "size_bytes": result.size_bytes,
        "sha256": result.sha256,
        "replaced": result.replaced,
        "binary_section_count": (
            result.binary_section_count
        ),
        "normalization_count": (
            result.normalization_count
        ),
    }


class SelectedPatch(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        strict=True,
    )

    name: str = Field(
        min_length=7,
        max_length=256,
    )

    sha256: str = Field(
        pattern=r"^[0-9a-f]{64}$"
    )


class PatchSelectionRequest(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        strict=True,
    )

    patches: list[SelectedPatch] = Field(
        min_length=1,
        max_length=MAX_SELECTED_PATCHES,
    )


@router.post("/selection")
def patch_selection(payload: PatchSelectionRequest):
    """Validate patch order without changing source files."""

    try:
        return prepare_patch_selection(
            config.PATCH_DIR,
            [
                item.model_dump()
                for item in payload.patches
            ],
        )

    except (ValueError, OSError, PatchManagerError) as exc:
        raise HTTPException(
            status_code=422,
            detail=str(exc)[:2048],
        ) from exc
