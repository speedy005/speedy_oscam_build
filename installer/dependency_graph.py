"""Static verification of the complete locked dependency graph."""

from collections import deque
from dataclasses import dataclass

from installer.dependency_lock import (
    DependencyLockError,
    plan_locked_dependencies,
)

from installer.python_dependencies import (
    normalize_package_name,
    parse_requirements,
)

from installer.wheel_record import (
    VerifiedWheelRecord,
)


from installer.package_extras import (
    PackageExtraError,
    parse_declared_extras,
    require_declared_extra,
)


MAX_DEPENDENCY_EDGES = 16384
MAX_EXTRAS_PER_PACKAGE = 128
MAX_GRAPH_STATES = 16384


class DependencyGraphError(ValueError):
    """Incomplete or inconsistent dependency graph."""


@dataclass(frozen=True, order=True)
class DependencyEdge:
    source: str
    target: str
    requirement: str


@dataclass(frozen=True)
class VerifiedDependencyGraph:
    direct_packages: tuple[str, ...]
    indirect_packages: tuple[str, ...]
    packages: tuple[str, ...]
    edges: tuple[DependencyEdge, ...]
    active_extras: tuple[
        tuple[str, tuple[str, ...]], ...
    ]
    lock_sha256: str
    requirements_sha256: str
    dependency_closure_verified: bool = True
    installation_authorized: bool = False
    network_authorized: bool = False


def _packaging():
    try:
        from packaging.requirements import Requirement
        from packaging.markers import default_environment
        from packaging.version import Version

    except ImportError as exc:
        raise DependencyGraphError(
            "Packaging support unavailable."
        ) from exc

    return Requirement, default_environment, Version


def verify_dependency_graph(
    requirements,
    lock_document,
    wheel_records,
):
    """Verify the dependency closure for the current interpreter."""

    Requirement, default_environment, Version = (
        _packaging()
    )

    try:
        plan = plan_locked_dependencies(
            requirements,
            lock_document,
        )

        direct = parse_requirements(requirements)

    except DependencyLockError as exc:
        raise DependencyGraphError(
            "Invalid dependency lock."
        ) from exc

    if not isinstance(wheel_records, tuple):
        raise DependencyGraphError(
            "Immutable wheel records required."
        )

    locked = {
        package.name: package
        for package in plan.lock.packages
    }

    if len(wheel_records) != len(locked):
        raise DependencyGraphError(
            "Wheel record count mismatch."
        )

    records = {}

    for record in wheel_records:
        if not isinstance(record, VerifiedWheelRecord):
            raise DependencyGraphError(
                "Verified wheel record required."
            )

        if (
            record.record_contents_verified is not True
            or record.metadata.metadata_verified is not True
            or record.metadata.compatibility_verified is not True
        ):
            raise DependencyGraphError(
                "Incomplete wheel verification."
            )

        name = record.metadata.name

        if name != normalize_package_name(name):
            raise DependencyGraphError(
                "Noncanonical package identity."
            )

        package = locked.get(name)

        if package is None:
            raise DependencyGraphError(
                "Unexpected wheel record."
            )

        if name in records:
            raise DependencyGraphError(
                "Duplicate wheel record."
            )

        try:
            version_matches = (
                Version(record.metadata.version)
                == Version(package.version)
            )

        except ValueError as exc:
            raise DependencyGraphError(
                "Invalid wheel version."
            ) from exc

        if not version_matches:
            raise DependencyGraphError(
                "Wheel version mismatch."
            )

        if record.sha256 not in package.hashes:
            raise DependencyGraphError(
                "Wheel digest not present in lock."
            )

        try:
            declared = parse_declared_extras(
                record.metadata.provides_extra
            )
        except PackageExtraError as exc:
            raise DependencyGraphError(
                "Invalid package extra declarations."
            ) from exc

        if record.metadata.provides_extra != declared:
            raise DependencyGraphError(
                "Noncanonical package extra declarations."
            )

        records[name] = record

    if set(records) != set(locked):
        raise DependencyGraphError(
            "Incomplete wheel record set."
        )

    environment = default_environment()

    parsed = {}
    declared_edges = 0

    for name, record in records.items():
        dependencies = []

        for raw in record.metadata.requires_dist:
            declared_edges += 1

            if declared_edges > MAX_DEPENDENCY_EDGES:
                raise DependencyGraphError(
                    "Dependency edge limit exceeded."
                )

            try:
                requirement = Requirement(raw)

            except ValueError as exc:
                raise DependencyGraphError(
                    "Invalid dependency declaration."
                ) from exc

            if requirement.url is not None:
                raise DependencyGraphError(
                    "Direct URL dependency prohibited."
                )

            dependencies.append(requirement)

        parsed[name] = tuple(dependencies)

    direct_names = {
        dependency.name
        for dependency in direct
    }

    queue = deque(
        (name, "")
        for name in sorted(direct_names)
    )

    scheduled = set(queue)
    processed = set()
    reachable = set()
    edges = set()
    extras = {}

    def schedule(name, extra=""):
        state = (name, extra)

        if state in scheduled:
            return

        if len(scheduled) >= MAX_GRAPH_STATES:
            raise DependencyGraphError(
                "Dependency state limit exceeded."
            )

        scheduled.add(state)
        queue.append(state)

    while queue:
        name, extra = queue.popleft()

        state = (name, extra)

        if state in processed:
            continue

        processed.add(state)
        reachable.add(name)

        package_extras = extras.setdefault(
            name, set()
        )

        if extra:
            package_extras.add(extra)

            if len(package_extras) > MAX_EXTRAS_PER_PACKAGE:
                raise DependencyGraphError(
                    "Package extras limit exceeded."
                )

        marker_environment = dict(environment)
        marker_environment["extra"] = extra

        for requirement in parsed[name]:
            if requirement.marker is not None:
                try:
                    active = requirement.marker.evaluate(
                        environment=marker_environment
                    )

                except (ValueError, KeyError) as exc:
                    raise DependencyGraphError(
                        "Dependency marker evaluation failed."
                    ) from exc

                if not active:
                    continue

            target = normalize_package_name(
                requirement.name
            )

            package = locked.get(target)

            if package is None:
                raise DependencyGraphError(
                    "Missing required dependency: "
                    + target
                )

            if not requirement.specifier.contains(
                package.version,
                prereleases=False,
            ):
                raise DependencyGraphError(
                    "Dependency version conflict: "
                    + target
                )

            edges.add(
                DependencyEdge(
                    source=name,
                    target=target,
                    requirement=str(requirement),
                )
            )

            if len(edges) > MAX_DEPENDENCY_EDGES:
                raise DependencyGraphError(
                    "Active dependency edge limit exceeded."
                )

            schedule(target)

            for requested_extra in sorted(
                requirement.extras
            ):
                try:
                    extra_name = require_declared_extra(
                        requested_extra,
                        records[target].metadata.provides_extra,
                    )

                except PackageExtraError as exc:
                    raise DependencyGraphError(
                        "Invalid or undeclared extra: "
                        + target
                        + "["
                        + requested_extra
                        + "]"
                    ) from exc

                schedule(target, extra_name)

    unused = set(locked) - reachable

    if unused:
        raise DependencyGraphError(
            "Unreachable locked dependencies: "
            + ", ".join(sorted(unused))
        )

    return VerifiedDependencyGraph(
        direct_packages=tuple(
            sorted(direct_names)
        ),
        indirect_packages=tuple(
            sorted(reachable - direct_names)
        ),
        packages=tuple(
            sorted(reachable)
        ),
        edges=tuple(sorted(edges)),
        active_extras=tuple(
            (name, tuple(sorted(values)))
            for name, values in sorted(extras.items())
            if values
        ),
        lock_sha256=plan.lock.sha256,
        requirements_sha256=plan.requirements_sha256,
    )
