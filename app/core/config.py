from pathlib import Path
import os

from app.core.installation_layout import (
    default_runtime_root,
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]

API_HOST = os.getenv("OSCAM_API_HOST", "127.0.0.1")
API_PORT = int(os.getenv("OSCAM_API_PORT", "8765"))

# Alle veränderlichen Laufzeitdaten außerhalb des Quellcode-Projekts.
DATA_DIR = Path(
    os.getenv(
        "OSCAM_DATA_DIR",
        default_runtime_root(),
    )
).expanduser().resolve()

LOG_DIR = Path(
    os.getenv("OSCAM_LOG_DIR", DATA_DIR / "logs")
).expanduser().resolve()

ARTIFACT_DIR = Path(
    os.getenv("OSCAM_ARTIFACT_DIR", DATA_DIR / "support" / "binaries")
).expanduser().resolve()

SOURCE_DIR = DATA_DIR / "sources"
WORKSPACE_DIR = DATA_DIR / "workspaces"

# Independent local repository configuration.
SOURCE_CONFIG_DIR = Path(
    os.getenv("OSCAM_SOURCE_CONFIG_DIR", DATA_DIR / "source-config")
).expanduser().resolve()

TOOLCHAIN_DIR = DATA_DIR / "toolchains"
PROFILE_DIR = DATA_DIR / "profiles"
PATCH_DIR = DATA_DIR / "patches"
LIBRARY_DIR = DATA_DIR / "libraries"
BACKUP_DIR = DATA_DIR / "backups"

API_TITLE = "Speedy OSCam Build API"
API_VERSION = "0.1.0"

RUNTIME_DIRS = (
    DATA_DIR,
    LOG_DIR,
    ARTIFACT_DIR,
    SOURCE_DIR,
    WORKSPACE_DIR,
    SOURCE_CONFIG_DIR,
    TOOLCHAIN_DIR,
    PROFILE_DIR,
    PATCH_DIR,
    LIBRARY_DIR,
    BACKUP_DIR,
    BACKUP_DIR / "patches",
)


def ensure_runtime_dirs() -> None:
    """Create independent application data directories."""
    for directory in RUNTIME_DIRS:
        directory.mkdir(parents=True, exist_ok=True)


# Explicit target sysroot for native library packaging.
# Never default to the host filesystem.
NATIVE_LIBRARY_SYSROOT = os.getenv(
    "OSCAM_NATIVE_LIBRARY_SYSROOT", ""
)
