"""Private staging transaction for local toolchain archives."""

import os
import stat

from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

from .local_archive import LocalArchiveError
from .local_extraction import extract_verified_local_archive


@contextmanager
def stage_local_toolchain_transaction(
    archive_path,
    workspace_root,
    *,
    toolchain_id,
    expected_sha256,
    expected_size,
    strip_components=0,
):
    """Prepare a temporary toolchain without activating it."""

    root = Path(workspace_root)

    if root.is_symlink() or not root.is_dir():
        raise LocalArchiveError("Invalid workspace root.")

    root = root.resolve(strict=True)
    info = root.stat()

    if (
        info.st_uid != os.getuid()
        or stat.S_IMODE(info.st_mode) & 0o022
    ):
        raise LocalArchiveError("Unsafe workspace permissions.")

    with TemporaryDirectory(
        prefix=".speedy-local-transaction-",
        dir=root,
    ) as directory:

        workspace = Path(directory)
        workspace.chmod(0o700)

        staging = workspace / "staging"
        staging.mkdir(mode=0o700)

        result = extract_verified_local_archive(
            archive_path,
            staging,
            toolchain_id=toolchain_id,
            expected_sha256=expected_sha256,
            expected_size=expected_size,
            strip_components=strip_components,
        )

        target = staging / toolchain_id

        if (
            not isinstance(result, dict)
            or result.get("toolchain_id") != toolchain_id
            or result.get("directory") != str(target)
            or result.get("archive_verified") is not True
            or result.get("extraction_verified") is not True
            or result.get("installed") is not False
            or result.get("sha256") != expected_sha256.lower()
            or result.get("size_bytes") != expected_size
            or target.is_symlink()
            or not target.is_dir()
            or not any(target.iterdir())
        ):
            raise LocalArchiveError(
                "Invalid staged transaction result."
            )

        yield {
            **result,
            "transaction_workspace": str(workspace),
            "transaction_staged": True,
            "installation_authorized": False,
        }


from .operation_scope import toolchain_operation


@contextmanager
def stage_locked_local_toolchain(
    archive_path,
    toolchain_root,
    *,
    toolchain_id,
    expected_sha256,
    expected_size,
    strip_components=0,
):
    """Stage local archive under the shared operation lock."""

    root = Path(toolchain_root)

    if root.is_symlink() or not root.is_dir():
        raise LocalArchiveError("Invalid toolchain root.")

    root = root.resolve(strict=True)

    with toolchain_operation(root):
        with stage_local_toolchain_transaction(
            archive_path,
            root,
            toolchain_id=toolchain_id,
            expected_sha256=expected_sha256,
            expected_size=expected_size,
            strip_components=strip_components,
        ) as result:
            yield result
