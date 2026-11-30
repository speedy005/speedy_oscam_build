"""Independent local patch import without network access."""

from pathlib import Path
import hashlib

from .download_config import _validate_name
from .download_storage import (
    PatchStorageError,
    StoredPatch,
    store_downloaded_patch,
)
from .download_transport import (
    DownloadResult,
    MAX_DOWNLOAD_BYTES,
)


def import_local_patch(
    patch_dir: Path,
    name: str,
    data: bytes,
    *,
    overwrite: bool = False,
) -> StoredPatch:
    """Validate and store locally supplied patch bytes."""

    _validate_name(name)

    if type(overwrite) is not bool:
        raise PatchStorageError(
            "Invalid overwrite option."
        )

    if (
        not isinstance(data, bytes)
        or len(data) > MAX_DOWNLOAD_BYTES
    ):
        raise PatchStorageError(
            "Invalid patch import data."
        )

    if not data:
        raise PatchStorageError(
            "Empty patch import rejected."
        )

    result = DownloadResult(
        original_url="",
        final_url="",
        data=data,
        sha256=hashlib.sha256(data).hexdigest(),
        redirect_count=0,
    )

    return store_downloaded_patch(
        Path(patch_dir),
        name,
        result,
        overwrite=overwrite,
    )
