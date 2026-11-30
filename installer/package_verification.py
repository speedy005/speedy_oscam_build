"""Combined read-only verification of locked Python packages."""

from dataclasses import dataclass
from pathlib import Path
import sys

from installer.dependency_lock import (
    DependencyLockError,
    plan_locked_dependencies,
)

from installer.wheel_storage import (
    VerifiedWheelStorage,
    WheelStorageError,
    verify_wheel_storage,
)

from installer.wheel_record import (
    VerifiedWheelRecord,
    WheelRecordError,
    verify_wheel_record,
)

from installer.dependency_graph import (
    VerifiedDependencyGraph,
    DependencyGraphError,
    verify_dependency_graph,
)


class PackageVerificationError(ValueError):
    """Combined package verification failed."""


@dataclass(frozen=True)
class VerifiedPackageSet:
    storage: VerifiedWheelStorage
    records: tuple[VerifiedWheelRecord, ...]
    graph: VerifiedDependencyGraph
    canonical_lock: bytes
    python_version: tuple[int, ...]
    platform: str
    package_hashes_verified: bool = True
    wheel_metadata_verified: bool = True
    compatibility_verified: bool = True
    record_contents_verified: bool = True
    dependency_closure_verified: bool = True
    release_authentication_verified: bool = False
    installation_authorized: bool = False
    network_authorized: bool = False


def verify_package_set(
    wheel_root,
    requirements,
    lock_document,
    *,
    progress=None,
):
    """Run the complete static package verification chain."""

    if progress is not None and not callable(progress):
        raise PackageVerificationError(
            "Invalid progress callback."
        )

    if (
        not isinstance(wheel_root, Path)
        or not wheel_root.is_absolute()
        or ".." in wheel_root.parts
    ):
        raise PackageVerificationError(
            "Invalid wheel storage path."
        )

    def emit(stage, current=None, total=None):
        if progress is not None:
            progress(stage, current, total)

    try:
        emit("dependency_lock_verification")

        plan = plan_locked_dependencies(
            requirements,
            lock_document,
        )

        emit("wheel_storage_verification")

        storage = verify_wheel_storage(
            wheel_root,
            requirements,
            lock_document,
        )

        if (
            storage.lock_sha256 != plan.lock.sha256
            or storage.requirements_sha256
                != plan.requirements_sha256
        ):
            raise PackageVerificationError(
                "Dependency document identity mismatch."
            )

        records = []
        total = len(storage.wheels)

        emit("wheel_record_verification", 0, total)

        for index, wheel in enumerate(
            storage.wheels, start=1
        ):
            record = verify_wheel_record(
                wheel_root / wheel.filename,
                wheel,
            )

            if (
                record.filename != wheel.filename
                or record.sha256 != wheel.sha256
                or record.metadata.name
                    != wheel.identity.name
            ):
                raise PackageVerificationError(
                    "Wheel verification identity mismatch."
                )

            records.append(record)

            emit(
                "wheel_record_verification",
                index,
                total,
            )

        records = tuple(records)

        emit("dependency_graph_verification")

        graph = verify_dependency_graph(
            requirements,
            lock_document,
            records,
        )

        if (
            graph.lock_sha256 != storage.lock_sha256
            or graph.requirements_sha256
                != storage.requirements_sha256
        ):
            raise PackageVerificationError(
                "Dependency graph identity mismatch."
            )

        emit("wheel_storage_revalidation")

        final_storage = verify_wheel_storage(
            wheel_root,
            requirements,
            lock_document,
        )

        if final_storage != storage:
            raise PackageVerificationError(
                "Wheel storage changed during verification."
            )

        return VerifiedPackageSet(
            storage=final_storage,
            records=records,
            graph=graph,
            canonical_lock=plan.canonical_document,
            python_version=tuple(sys.version_info[:3]),
            platform=sys.platform,
        )

    except PackageVerificationError:
        raise

    except (
        DependencyLockError,
        WheelStorageError,
        WheelRecordError,
        DependencyGraphError,
        OSError,
    ) as exc:
        raise PackageVerificationError(
            "Combined package verification failed."
        ) from exc
