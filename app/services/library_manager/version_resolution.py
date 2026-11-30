"""Conservative library version evidence resolution."""

from dataclasses import dataclass, asdict
from enum import Enum
import re

from .library_policy import classify_library


class VersionResolutionError(ValueError):
    """Invalid library version evidence."""


class VersionStatus(str, Enum):
    DETECTED = "detected"
    CORROBORATED = "corroborated"
    CONFLICT = "conflict"
    UNKNOWN = "unknown"


class VersionSource(str, Enum):
    PKGCONFIG = "pkgconfig"
    HEADER = "header"
    PACKAGE_METADATA = "package_metadata"
    MANUAL = "manual"


@dataclass(frozen=True)
class VersionEvidence:
    family: str
    version: str
    source: VersionSource
    relative_path: str


@dataclass(frozen=True)
class LibraryVersionResult:
    name: str
    family: str
    version: str | None
    status: VersionStatus
    evidence: tuple[VersionEvidence, ...]

    def to_dict(self):
        result = asdict(self)
        result["status"] = self.status.value

        result["evidence"] = [
            {
                **asdict(item),
                "source": item.source.value,
            }
            for item in self.evidence
        ]

        return result


def validate_evidence(item):
    if not isinstance(item, VersionEvidence):
        raise VersionResolutionError(
            "Invalid version evidence."
        )

    if (
        not isinstance(item.family, str)
        or re.fullmatch(
            r"[A-Za-z0-9_+.-]{1,255}",
            item.family,
        ) is None
        or item.family in (".", "..")
    ):
        raise VersionResolutionError(
            "Invalid library family."
        )

    if (
        not isinstance(item.version, str)
        or re.fullmatch(
            r"[0-9][A-Za-z0-9.+_~-]{0,127}",
            item.version,
        ) is None
    ):
        raise VersionResolutionError(
            "Invalid library version."
        )

    if not isinstance(item.source, VersionSource):
        raise VersionResolutionError(
            "Invalid version source."
        )

    path = item.relative_path

    if (
        not isinstance(path, str)
        or not path
        or len(path) > 4096
        or chr(92) in path
        or any(
            ord(char) < 32 or ord(char) == 127
            for char in path
        )
        or any(
            part in ("", ".", "..")
            for part in path.split("/")
        )
    ):
        raise VersionResolutionError(
            "Unsafe evidence path."
        )

    return item


def resolve_library_version(
    name,
    evidence=(),
    *,
    max_evidence=1024,
):
    if (
        type(max_evidence) is not int
        or max_evidence <= 0
    ):
        raise VersionResolutionError(
            "Invalid evidence limit."
        )

    if not isinstance(evidence, (tuple, list)):
        raise VersionResolutionError(
            "Invalid evidence collection."
        )

    if len(evidence) > max_evidence:
        raise VersionResolutionError(
            "Evidence count limit exceeded."
        )

    _, family = classify_library(name)

    selected = set()

    for item in evidence:
        validate_evidence(item)

        if item.family == family:
            selected.add(item)

    selected = tuple(sorted(
        selected,
        key=lambda item: (
            item.source.value,
            item.relative_path,
            item.version,
        ),
    ))

    versions = {
        item.version
        for item in selected
    }

    sources = {
        item.source
        for item in selected
    }

    if not versions:
        status = VersionStatus.UNKNOWN
        version = None

    elif len(versions) > 1:
        status = VersionStatus.CONFLICT
        version = None

    else:
        version = next(iter(versions))

        status = (
            VersionStatus.CORROBORATED
            if len(sources) > 1
            else VersionStatus.DETECTED
        )

    return LibraryVersionResult(
        name=name,
        family=family,
        version=version,
        status=status,
        evidence=selected,
    )


def resolve_library_versions(
    resolution,
    evidence=(),
):
    from .snapshot_resolver import (
        SnapshotResolution,
    )

    if not isinstance(
        resolution, SnapshotResolution
    ):
        raise VersionResolutionError(
            "Invalid dependency resolution."
        )

    return tuple(
        resolve_library_version(
            item.name,
            evidence,
        )
        for item in sorted(
            resolution.libraries,
            key=lambda item: item.name,
        )
    )
