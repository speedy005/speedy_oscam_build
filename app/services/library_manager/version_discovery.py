"""Discover library version evidence inside a target sysroot."""

from dataclasses import dataclass
from pathlib import Path

from .safe_files import (
    open_root,
    read_target_file,
)
from .pkgconfig import parse_pkgconfig
from .header_versions import detect_header_version
from .version_resolution import (
    VersionEvidence,
    VersionSource,
    validate_evidence,
    resolve_library_versions,
)

import os


PKGCONFIG_FILES = {
    "openssl": (
        "openssl.pc",
        "libssl.pc",
        "libcrypto.pc",
    ),
    "libusb": ("libusb-1.0.pc",),
    "pcsc": ("libpcsclite.pc",),
    "curl": ("libcurl.pc",),
    "ccid": ("libccid.pc",),
    "zlib": ("zlib.pc",),
    "libdvbcsa": ("libdvbcsa.pc",),
    "mbedtls": (
        "mbedtls.pc",
        "mbedcrypto.pc",
        "mbedx509.pc",
    ),
}


HEADER_FILES = {
    "openssl": (
        "openssl/opensslv.h",
    ),
    "curl": (
        "curl/curlver.h",
    ),
    "zlib": (
        "zlib.h",
    ),
    "mbedtls": (
        "mbedtls/version.h",
        "mbedtls/build_info.h",
    ),
}


DEFAULT_PKGCONFIG_DIRS = (
    "usr/lib/pkgconfig",
    "lib/pkgconfig",
    "usr/lib64/pkgconfig",
    "lib64/pkgconfig",
    "usr/share/pkgconfig",
)

DEFAULT_INCLUDE_DIRS = (
    "usr/include",
    "include",
)


class VersionDiscoveryError(ValueError):
    """Invalid version discovery request."""


@dataclass(frozen=True)
class DiscoveryIssue:
    family: str
    relative_path: str
    reason: str

    def to_dict(self):
        return {
            "family": self.family,
            "relative_path": self.relative_path,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class VersionDiscoveryReport:
    evidence: tuple[VersionEvidence, ...]
    issues: tuple[DiscoveryIssue, ...]
    inspected_files: int

    def to_dict(self):
        return {
            "evidence": [
                {
                    "family": item.family,
                    "version": item.version,
                    "source": item.source.value,
                    "relative_path": item.relative_path,
                }
                for item in self.evidence
            ],
            "issues": [
                item.to_dict()
                for item in self.issues
            ],
            "inspected_files": self.inspected_files,
        }


def validate_directories(paths):
    if not isinstance(paths, (tuple, list)):
        raise VersionDiscoveryError(
            "Invalid search directories."
        )

    if len(paths) > 32:
        raise VersionDiscoveryError(
            "Too many search directories."
        )

    result = []

    for path in paths:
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
            raise VersionDiscoveryError(
                "Unsafe search directory."
            )

        if path not in result:
            result.append(path)

    return tuple(result)


def discover_version_evidence(
    sysroot,
    *,
    pkgconfig_dirs=DEFAULT_PKGCONFIG_DIRS,
    include_dirs=DEFAULT_INCLUDE_DIRS,
    families=None,
    max_files=1024,
):
    """Collect bounded version metadata without execution."""

    if type(max_files) is not int or max_files <= 0:
        raise VersionDiscoveryError(
            "Invalid file count limit."
        )

    pkgconfig_dirs = validate_directories(
        pkgconfig_dirs
    )

    include_dirs = validate_directories(
        include_dirs
    )

    supported = (
        set(PKGCONFIG_FILES)
        | set(HEADER_FILES)
    )

    if families is None:
        families = supported
    else:
        if not isinstance(families, (tuple, list)):
            raise VersionDiscoveryError(
                "Invalid library families."
            )

        if any(
            not isinstance(item, str)
            for item in families
        ):
            raise VersionDiscoveryError(
                "Invalid library family."
            )

        families = set(families)

        if families - supported:
            raise VersionDiscoveryError(
                "Unsupported library family."
            )

    sysroot = Path(sysroot).absolute()

    root_fd = open_root(sysroot)
    os.close(root_fd)

    evidence = []
    issues = []
    inspected = 0
    attempted = 0

    def inspect(family, relative, source):
        nonlocal inspected, attempted

        attempted += 1

        if attempted > max_files:
            raise VersionDiscoveryError(
                "Version discovery file limit exceeded."
            )

        limit = (
            256 * 1024
            if source == VersionSource.PKGCONFIG
            else 4 * 1024**2
        )

        try:
            snapshot = read_target_file(
                sysroot,
                relative,
                max_bytes=limit,
            )

        except FileNotFoundError:
            return

        except (ValueError, OSError) as exc:
            issues.append(
                DiscoveryIssue(
                    family,
                    relative,
                    str(exc),
                )
            )
            return

        inspected += 1

        try:
            text = snapshot.data.decode("utf-8")

            if source == VersionSource.PKGCONFIG:
                info = parse_pkgconfig(text)
                version = info.version

            else:
                version = detect_header_version(
                    family, text
                )

            if version is None or version == "":
                return

            item = VersionEvidence(
                family=family,
                version=version,
                source=source,
                relative_path=relative,
            )

            validate_evidence(item)
            evidence.append(item)

        except (ValueError, TypeError) as exc:
            issues.append(
                DiscoveryIssue(
                    family,
                    relative,
                    str(exc),
                )
            )

    for family in sorted(families):
        for directory in pkgconfig_dirs:
            for filename in PKGCONFIG_FILES.get(
                family, ()
            ):
                inspect(
                    family,
                    directory + "/" + filename,
                    VersionSource.PKGCONFIG,
                )

        for directory in include_dirs:
            for filename in HEADER_FILES.get(
                family, ()
            ):
                inspect(
                    family,
                    directory + "/" + filename,
                    VersionSource.HEADER,
                )

    return VersionDiscoveryReport(
        evidence=tuple(evidence),
        issues=tuple(issues),
        inspected_files=inspected,
    )


def discover_dependency_versions(
    resolution,
    sysroot,
    **options,
):
    report = discover_version_evidence(
        sysroot,
        **options,
    )

    versions = resolve_library_versions(
        resolution,
        report.evidence,
    )

    return versions, report
