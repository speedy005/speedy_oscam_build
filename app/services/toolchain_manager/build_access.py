"""Shared toolchain access for running builds."""

from contextlib import contextmanager
from pathlib import Path

from .process_lock import toolchain_process_lock
from .operation_scope import root_identity, operation_active


class ToolchainBuildAccessError(RuntimeError):
    """A build cannot safely access its toolchain."""


@contextmanager
def toolchain_build_access(root):
    """Prevent maintenance while a build uses toolchains."""

    root = Path(root).absolute()

    if operation_active(root):
        raise ToolchainBuildAccessError(
            "Build access during maintenance is not permitted."
        )

    identity = root_identity(root)

    with toolchain_process_lock(root, shared=True):
        if root_identity(root) != identity:
            raise ToolchainBuildAccessError(
                "Toolchain root changed."
            )

        yield root
