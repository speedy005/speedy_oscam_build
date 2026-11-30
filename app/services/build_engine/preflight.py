"""Read-only validation before preparing an OSCam build."""

from dataclasses import dataclass

from app.services.build_engine.source_resolver import (
    BuildSourceError,
    resolve_build_source,
)
from app.services.toolchain_manager.checker import check_toolchain


@dataclass(frozen=True)
class BuildPreflightResult:
    ready: bool
    source_id: str | None
    toolchain_id: str | None
    errors: tuple[str, ...]


def check_build_preflight(
    source_id: str | None,
    toolchain_id: str | None,
) -> BuildPreflightResult:
    """Validate source and toolchain without executing build commands."""
    errors: list[str] = []

    if not source_id:
        errors.append("Keine OSCam-Quelle ausgewählt.")
    else:
        try:
            resolve_build_source(source_id)
        except (BuildSourceError, OSError, RuntimeError) as exc:
            errors.append(f"Quelle nicht bereit: {exc}")

    if not toolchain_id:
        errors.append("Keine Toolchain ausgewählt.")
    else:
        try:
            result = check_toolchain(toolchain_id)
            if result.get("status") != "ready":
                errors.append(
                    "Toolchain nicht bereit: "
                    + str(result.get("status", "unknown"))
                )
        except (ValueError, FileNotFoundError, OSError) as exc:
            errors.append(f"Toolchain-Prüfung fehlgeschlagen: {exc}")

    return BuildPreflightResult(
        ready=not errors,
        source_id=source_id,
        toolchain_id=toolchain_id,
        errors=tuple(errors),
    )
