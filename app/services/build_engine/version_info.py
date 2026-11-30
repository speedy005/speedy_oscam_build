"""Read OSCam version information without modifying the source."""

import re
import subprocess
from pathlib import Path


def parse_oscam_revision(content: str) -> str | None:
    """Extract a unique CS_VERSION from already-read globals.h text."""
    version_pattern = re.compile(
        r'^\s*#\s*define\s+CS_VERSION\s+"([A-Za-z0-9._+-]{1,80})"\s*$'
    )
    versions = [
        match.group(1)
        for line in content.splitlines()
        if (match := version_pattern.fullmatch(line))
    ]
    return versions[0] if len(versions) == 1 else None


def read_oscam_version(source_path: Path) -> dict[str, str | None]:
    """Read OSCam revision and Git commit from a trusted source checkout."""
    source_path = Path(source_path)

    if not source_path.is_dir():
        raise ValueError("OSCam-Quellverzeichnis fehlt.")

    revision = None
    commit = None

    # Read the version definition without executing source scripts.
    header = source_path / "globals.h"
    if header.is_file() and not header.is_symlink():
        revision = parse_oscam_revision(
            header.read_text(encoding="utf-8", errors="replace")
        )

    if (source_path / ".git").exists():
        try:
            result = subprocess.run(
                ["git", "rev-parse", "--verify", "HEAD"],
                cwd=source_path,
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            if result.returncode == 0 and re.fullmatch(
                r"[0-9a-fA-F]{40,64}", result.stdout.strip()
            ):
                commit = result.stdout.strip()[:8].lower()
        except (OSError, subprocess.TimeoutExpired):
            pass

    # A Git hash is not an OSCam revision number.
    # Leave revision unset until it can be determined without
    # executing source-controlled scripts.
    return {"revision": revision, "commit": commit}
