"""Strict hash-pinned dependency lock validation."""

from dataclasses import dataclass
import hashlib
import re

from installer.python_dependencies import (
    Dependency,
    DependencyPlanningError,
    REQUIREMENT_PATTERN,
    normalize_package_name,
    parse_requirements,
)


MAX_LOCK_BYTES = 512 * 1024
MAX_LOCK_PACKAGES = 512
MAX_PACKAGE_HASHES = 128

HASH_PATTERN = re.compile(
    r"--hash=sha256:([a-fA-F0-9]{64})"
)

RESERVED_PACKAGES = frozenset({
    "pip",
    "setuptools",
    "wheel",
})


class DependencyLockError(ValueError):
    """Invalid or inconsistent dependency lock."""


@dataclass(frozen=True)
class LockedDependency:
    name: str
    version: str
    hashes: tuple[str, ...]

    @property
    def requirement(self):
        return self.name + "==" + self.version


@dataclass(frozen=True)
class DependencyLock:
    packages: tuple[LockedDependency, ...]
    sha256: str


@dataclass(frozen=True)
class LockedDependencyPlan:
    lock: DependencyLock
    requirements_sha256: str
    canonical_document: bytes
    direct_dependencies_verified: bool = True
    dependency_closure_verified: bool = False
    package_contents_verified: bool = False
    installation_authorized: bool = False
    network_authorized: bool = False


def parse_dependency_lock(raw):
    """Accept only exact package pins and SHA256 hashes."""

    if (
        not isinstance(raw, bytes)
        or not 0 < len(raw) <= MAX_LOCK_BYTES
    ):
        raise DependencyLockError(
            "Invalid lock document size."
        )

    try:
        content = raw.decode("ascii")

    except UnicodeError as exc:
        raise DependencyLockError(
            "Invalid lock document encoding."
        ) from exc

    if any(
        (ord(char) < 32 and char not in "\r\n\t")
        or ord(char) == 127
        for char in content
    ):
        raise DependencyLockError(
            "Invalid lock control character."
        )

    packages = {}

    for line in content.splitlines():
        line = line.strip()

        if not line or line.startswith("#"):
            continue

        tokens = line.split()

        if not 2 <= len(tokens) <= MAX_PACKAGE_HASHES + 1:
            raise DependencyLockError(
                "Invalid number of package hashes."
            )

        match = REQUIREMENT_PATTERN.fullmatch(
            tokens[0]
        )

        if match is None:
            raise DependencyLockError(
                "Invalid locked package requirement."
            )

        name = normalize_package_name(
            match.group(1)
        )

        version = match.group(2)

        if name in RESERVED_PACKAGES:
            raise DependencyLockError(
                "Installer tooling must be managed separately."
            )

        if name in packages:
            raise DependencyLockError(
                "Duplicate locked dependency."
            )

        hashes = set()

        for token in tokens[1:]:
            match = HASH_PATTERN.fullmatch(token)

            if match is None:
                raise DependencyLockError(
                    "Invalid package SHA256 hash."
                )

            digest = match.group(1).lower()

            if digest == "0" * 64:
                raise DependencyLockError(
                    "Invalid zero package hash."
                )

            if digest in hashes:
                raise DependencyLockError(
                    "Duplicate package hash."
                )

            hashes.add(digest)

        packages[name] = LockedDependency(
            name=name,
            version=version,
            hashes=tuple(sorted(hashes)),
        )

        if len(packages) > MAX_LOCK_PACKAGES:
            raise DependencyLockError(
                "Too many locked dependencies."
            )

    if not packages:
        raise DependencyLockError(
            "Dependency lock is empty."
        )

    return DependencyLock(
        packages=tuple(
            packages[name]
            for name in sorted(packages)
        ),
        sha256=hashlib.sha256(raw).hexdigest(),
    )


def verify_direct_dependencies(requirements, lock):
    """Check every direct dependency against the lock."""

    if not isinstance(lock, DependencyLock):
        raise DependencyLockError(
            "Invalid dependency lock."
        )

    try:
        expected = parse_requirements(requirements)

    except DependencyPlanningError as exc:
        raise DependencyLockError(
            "Invalid direct dependencies."
        ) from exc

    packages = {
        item.name: item
        for item in lock.packages
    }

    for dependency in expected:
        package = packages.get(dependency.name)

        if package is None:
            raise DependencyLockError(
                "Missing locked dependency: "
                + dependency.name
            )

        if package.version != dependency.version:
            raise DependencyLockError(
                "Locked version mismatch: "
                + dependency.name
            )

    return expected


def plan_locked_dependencies(requirements, lock_document):
    """Validate and normalize lock data without executing pip."""

    lock = parse_dependency_lock(lock_document)

    verify_direct_dependencies(
        requirements,
        lock,
    )

    lines = []

    for package in lock.packages:
        lines.append(
            package.requirement
            + " "
            + " ".join(
                "--hash=sha256:" + digest
                for digest in package.hashes
            )
        )

    canonical = (
        "\n".join(lines) + "\n"
    ).encode("ascii")

    return LockedDependencyPlan(
        lock=lock,
        requirements_sha256=hashlib.sha256(
            requirements
        ).hexdigest(),
        canonical_document=canonical,
    )
