"""Resolve registered OSCam sources for build preparation.

This module performs no checkout, revision switch, or build execution.
"""

from pathlib import Path

from app.api.schemas.source import SourceType
from app.services.source_manager.checkout import (
    SourceCheckoutError,
    managed_checkout_path,
)
from app.services.source_manager.registry import (
    SourceRegistryError,
    get_source,
)


class BuildSourceError(Exception):
    """A registered source cannot safely be used for a build."""


def resolve_build_source(source_id: str) -> Path:
    """Return a validated source directory without modifying it."""
    try:
        source = get_source(source_id)
    except SourceRegistryError as exc:
        raise BuildSourceError(str(exc)) from exc

    if source.source_type == SourceType.LOCAL:
        if not source.local_path:
            raise BuildSourceError("Lokaler Quellpfad fehlt.")

        path = Path(source.local_path).expanduser().resolve()

        if not path.is_dir():
            raise BuildSourceError("Lokales Quellverzeichnis existiert nicht.")

        if not (
            (path / ".git").exists()
            or (path / ".svn").exists()
            or (path / "Makefile").is_file()
            or (path / "config.sh").is_file()
        ):
            raise BuildSourceError(
                "Das Verzeichnis sieht nicht wie ein OSCam-Quellbaum aus."
            )

        return path

    if source.source_type not in {SourceType.GIT, SourceType.SVN}:
        raise BuildSourceError("Nicht unterstützter Quellentyp.")

    if source.status != "ready" or not source.checkout_path:
        raise BuildSourceError(
            "Die Quelle besitzt keinen fertigen Managed Checkout."
        )

    try:
        expected = managed_checkout_path(source)
        actual = Path(source.checkout_path).expanduser().resolve()
    except (SourceCheckoutError, OSError, RuntimeError) as exc:
        raise BuildSourceError(
            f"Ungültiger Managed-Checkout-Pfad: {exc}"
        ) from exc

    if actual != expected or not actual.is_dir():
        raise BuildSourceError(
            "Der registrierte Managed Checkout ist ungültig oder fehlt."
        )

    return actual
