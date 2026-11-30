"""Protect managed build execution with a workspace scope."""

from functools import wraps

from app.services.patch_manager.workspace_scope import (
    workspace_operation_scope,
)

from .config_recovery_guard import (
    require_build_recovery_clear,
)


def protected_workspace_build(function):
    """Hold the workspace lock throughout managed execution."""

    @wraps(function)
    def wrapped(self, build_id, *args, **kwargs):
        session = self.monitor.get_session(build_id)

        if session["status"] != "running":
            raise ValueError("Build session is not running.")

        require_build_recovery_clear(build_id)

        if not session.get("workspace_path"):
            raise ValueError(
                "Build workspace has not been prepared."
            )

        workspace = self.workspaces.validate_workspace(
            build_id
        )

        with workspace_operation_scope(workspace):
            current = self.monitor.get_session(build_id)

            if current["status"] != "running":
                raise ValueError(
                    "Build session is not running."
                )

            for field in (
                "workspace_path",
                "toolchain",
                "source_id",
                "source_commit",
                "source_commit_full",
                "source_sha256",
            ):
                if current.get(field) != session.get(field):
                    raise ValueError(
                        "Build session changed during "
                        "workspace lock acquisition."
                    )

            verified = self.workspaces.validate_workspace(
                build_id
            )

            if verified != workspace:
                raise ValueError(
                    "Build workspace changed."
                )

            require_build_recovery_clear(build_id)

            return function(
                self, build_id, *args, **kwargs
            )

    return wrapped
