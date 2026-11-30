"""Read-only catalog of bundled toolchain build templates."""

from pathlib import Path
import re

from app.core.config import PROJECT_ROOT


TEMPLATE_DIR = (
    PROJECT_ROOT / "app" / "resources" / "toolchain_build_templates"
)

TEMPLATE_METHODS = {
    "CTNG": "crosstool-NG",
    "OESDK": "OpenEmbedded SDK",
    "ANDK": "Android NDK",
    "FREETZ": "Freetz",
}

_ASSIGNMENT = re.compile(
    r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)$"
)

_TEMPLATE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")


def _read_template(path: Path) -> dict:
    """Inspect a template as data, never as executable shell code."""
    if not path.is_file() or path.is_symlink():
        raise ValueError("Ungültige Template-Datei.")

    settings = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        match = _ASSIGNMENT.match(line)
        if not match:
            continue

        key, value = match.groups()
        settings[key] = value

    method_prefixes = {
        "CTNG": "CT_",
        "OESDK": "OESDK_",
        "ANDK": "ANDK_",
        "FREETZ": "FREETZ_",
    }

    methods = [
        method
        for method, prefix in method_prefixes.items()
        if any(key.startswith(prefix) for key in settings)
    ]

    if len(methods) != 1:
        raise ValueError(
            f"Template {path.name!r} hat keine eindeutige Build-Methode."
        )

    method = methods[0]

    return {
        "id": path.name,
        "method": method,
        "method_name": TEMPLATE_METHODS[method],
        "settings_count": len(settings),
        "settings": settings,
    }


def list_build_templates() -> list[dict]:
    """Return all bundled templates in stable order."""
    if not TEMPLATE_DIR.is_dir():
        raise FileNotFoundError(
            f"Template-Verzeichnis fehlt: {TEMPLATE_DIR}"
        )

    templates = []
    for path in sorted(TEMPLATE_DIR.iterdir()):
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"Ungültiger Template-Eintrag: {path.name}")

        if not _TEMPLATE_NAME.fullmatch(path.name):
            raise ValueError(f"Ungültiger Template-Name: {path.name}")

        templates.append(_read_template(path))

    return templates


def get_build_template(template_id: str) -> dict:
    """Return a named template without allowing path traversal."""
    if not _TEMPLATE_NAME.fullmatch(template_id):
        raise ValueError("Ungültige Template-ID.")

    path = TEMPLATE_DIR / template_id

    if not path.is_file() or path.is_symlink():
        raise FileNotFoundError(
            f"Toolchain-Build-Template nicht gefunden: {template_id}"
        )

    return _read_template(path)
