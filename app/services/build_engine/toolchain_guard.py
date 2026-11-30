"""Protect build execution against toolchain maintenance."""

from functools import wraps
from pathlib import Path

from app.core import config
from app.services.toolchain_manager.build_access import (
    toolchain_build_access,
)


def protected_toolchain_build(function):
    """Hold shared toolchain access throughout build execution."""

    @wraps(function)
    def wrapped(self, build_id, *args, **kwargs):
        session = self.monitor.get_session(build_id)

        if session["status"] != "running":
            raise ValueError("Build session is not running.")

        toolchain_id = session.get("toolchain")

        if toolchain_id == "native":
            return function(self, build_id, *args, **kwargs)

        if not isinstance(toolchain_id, str) or not toolchain_id:
            raise ValueError("Build toolchain is missing.")

        root = Path(config.TOOLCHAIN_DIR)

        with toolchain_build_access(root):
            current = self.monitor.get_session(build_id)

            if current["status"] != "running":
                raise ValueError("Build session is not running.")

            if current.get("toolchain") != toolchain_id:
                raise ValueError("Build toolchain changed.")

            return function(self, build_id, *args, **kwargs)

    return wrapped
