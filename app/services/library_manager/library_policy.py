"""Conservative runtime library packaging policy."""

from dataclasses import dataclass, asdict
from enum import Enum
import re

from .snapshot_resolver import SnapshotResolution
from .library_archive import validate_name


class LibraryPolicyError(ValueError):
    """Invalid library policy or approval."""


class LibraryCategory(str, Enum):
    ADDITIONAL = "additional"
    SYSTEM = "system"
    COMPILER_RUNTIME = "compiler_runtime"
    UNKNOWN = "unknown"


class LibraryDecision(str, Enum):
    APPROVED = "approved"
    REVIEW_REQUIRED = "review_required"
    SYSTEM_EXCLUDED = "system_excluded"
    RUNTIME_EXCLUDED = "runtime_excluded"
    STALE_APPROVAL = "stale_approval"


ADDITIONAL_LIBRARIES = {
    "libssl": "openssl",
    "libcrypto": "openssl",
    "libusb-1.0": "libusb",
    "libpcsclite": "pcsc",
    "libcurl": "curl",
    "libccid": "ccid",
    "libz": "zlib",
    "libdvbcsa": "libdvbcsa",
    "libmbedtls": "mbedtls",
    "libmbedcrypto": "mbedtls",
    "libmbedx509": "mbedtls",
}

SYSTEM_LIBRARIES = {
    "libc",
    "libpthread",
    "libdl",
    "libm",
    "librt",
    "libresolv",
    "libutil",
    "libnsl",
    "libanl",
    "libcrypt",
    "libthread_db",
    "libBrokenLocale",
}

COMPILER_LIBRARIES = {
    "libgcc_s",
    "libstdc++",
    "libatomic",
    "libgomp",
    "libquadmath",
    "libssp",
}


@dataclass(frozen=True)
class LibraryApproval:
    name: str
    sha256: str
    license_expression: str
    evidence: str


@dataclass(frozen=True)
class LibraryPolicyEntry:
    name: str
    family: str
    category: LibraryCategory
    decision: LibraryDecision
    sha256: str
    license_expression: str | None = None
    evidence: str | None = None

    def to_dict(self):
        result = asdict(self)
        result["category"] = self.category.value
        result["decision"] = self.decision.value
        return result


@dataclass(frozen=True)
class LibraryPolicyReport:
    entries: tuple[LibraryPolicyEntry, ...]

    @property
    def approved_libraries(self):
        return tuple(
            item.name
            for item in self.entries
            if item.decision == LibraryDecision.APPROVED
        )

    @property
    def review_required(self):
        return tuple(
            item.name
            for item in self.entries
            if item.decision in (
                LibraryDecision.REVIEW_REQUIRED,
                LibraryDecision.STALE_APPROVAL,
            )
        )

    def to_dict(self):
        return {
            "entries": [
                item.to_dict()
                for item in self.entries
            ],
            "approved_libraries": (
                self.approved_libraries
            ),
            "review_required": (
                self.review_required
            ),
        }


def classify_library(name):
    validate_name(name)

    match = re.fullmatch(
        r"(.+)[.]so(?:[.][0-9]+)*",
        name,
    )

    if match is None:
        return LibraryCategory.UNKNOWN, name

    base = match.group(1)

    if base in ADDITIONAL_LIBRARIES:
        return (
            LibraryCategory.ADDITIONAL,
            ADDITIONAL_LIBRARIES[base],
        )

    if base in SYSTEM_LIBRARIES:
        return LibraryCategory.SYSTEM, base

    if (
        base.startswith("ld-linux")
        or base.startswith("ld-musl")
        or base.startswith("libnss_")
        or base in ("ld", "ld-uClibc")
    ):
        return LibraryCategory.SYSTEM, base

    if base in COMPILER_LIBRARIES:
        return LibraryCategory.COMPILER_RUNTIME, base

    return LibraryCategory.UNKNOWN, base


def validate_text(value, limit):
    if (
        not isinstance(value, str)
        or not value.strip()
        or len(value) > limit
        or any(
            ord(char) < 32 or ord(char) == 127
            for char in value
        )
    ):
        raise LibraryPolicyError(
            "Invalid approval text."
        )


def validate_approval(approval):
    if not isinstance(approval, LibraryApproval):
        raise LibraryPolicyError(
            "Invalid library approval."
        )

    validate_name(approval.name)

    if (
        not isinstance(approval.sha256, str)
        or re.fullmatch(
            r"[0-9a-f]{64}", approval.sha256
        ) is None
    ):
        raise LibraryPolicyError(
            "Invalid approval SHA256."
        )

    validate_text(
        approval.license_expression, 256
    )

    validate_text(
        approval.evidence, 4096
    )

    return approval


def evaluate_library_policy(
    resolution,
    *,
    approvals=(),
    include_system=False,
    include_compiler_runtime=False,
):
    if not isinstance(
        resolution, SnapshotResolution
    ):
        raise LibraryPolicyError(
            "Invalid dependency resolution."
        )

    if (
        type(include_system) is not bool
        or type(include_compiler_runtime) is not bool
    ):
        raise LibraryPolicyError(
            "Invalid policy option."
        )

    if not isinstance(approvals, (tuple, list)):
        raise LibraryPolicyError(
            "Invalid approval list."
        )

    index = {}

    for approval in approvals:
        validate_approval(approval)

        if approval.name in index:
            raise LibraryPolicyError(
                "Duplicate library approval."
            )

        index[approval.name] = approval

    entries = []
    seen = set()

    for dependency in resolution.libraries:
        name = dependency.name

        if name.casefold() in seen:
            raise LibraryPolicyError(
                "Duplicate dependency name."
            )

        seen.add(name.casefold())

        snapshot = dependency.snapshot

        if not snapshot.compatible:
            raise LibraryPolicyError(
                "Unverified dependency ABI."
            )

        digest = snapshot.file.sha256

        category, family = classify_library(name)
        approval = index.get(name)

        license_expression = None
        evidence = None

        if (
            category == LibraryCategory.SYSTEM
            and not include_system
        ):
            decision = LibraryDecision.SYSTEM_EXCLUDED

        elif (
            category == LibraryCategory.COMPILER_RUNTIME
            and not include_compiler_runtime
        ):
            decision = LibraryDecision.RUNTIME_EXCLUDED

        elif approval is None:
            decision = LibraryDecision.REVIEW_REQUIRED

        elif approval.sha256 != digest:
            decision = LibraryDecision.STALE_APPROVAL

        else:
            decision = LibraryDecision.APPROVED
            license_expression = approval.license_expression
            evidence = approval.evidence

        entries.append(
            LibraryPolicyEntry(
                name=name,
                family=family,
                category=category,
                decision=decision,
                sha256=digest,
                license_expression=license_expression,
                evidence=evidence,
            )
        )

    return LibraryPolicyReport(
        entries=tuple(
            sorted(entries, key=lambda item: item.name)
        )
    )
