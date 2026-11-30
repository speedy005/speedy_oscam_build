"""Automatic library packaging after OSCam publication."""

from datetime import datetime, timezone
from pathlib import Path
import re
import tempfile

from .target_layout import (
    discover_native_sysroot,
    multiarch_directories,
)

from app.services.library_manager.elf_snapshot import (
    inspect_elf_snapshot,
)

from app.core import config
from app.services.build_engine.monitor import (
    _atomic_json_write,
)
from app.services.library_manager.sysroot import (
    discover_sysroot,
)
from app.services.library_manager.packaging_service import (
    package_runtime_libraries,
)
from app.services.library_manager.safe_files import (
    open_root,
)

import os




def package_published_build(
    monitor,
    build_id,
    published,
):
    """Package libraries and persist a separate build report."""

    if (
        not isinstance(build_id, str)
        or re.fullmatch(
            r"[a-f0-9]{32}", build_id
        ) is None
    ):
        raise ValueError("Invalid build ID.")

    session = monitor.get_session(build_id)

    if session["status"] != "success":
        raise ValueError(
            "Library packaging requires a successful build."
        )

    published = Path(published).absolute()
    toolchain_id = session["toolchain"]

    report = {
        "schema_version": 1,
        "build_id": build_id,
        "binary_name": published.name,
        "toolchain_id": toolchain_id,
        "created_at": datetime.now(
            timezone.utc
        ).isoformat(),
        "status": "pending",
        "archive": None,
        "error": None,
    }

    report_path = (
        monitor.log_dir
        / "library_packaging"
        / f"{build_id}.json"
    )

    _atomic_json_write(report_path, report)

    try:
        if (
            not isinstance(toolchain_id, str)
            or re.fullmatch(
                r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}",
                toolchain_id,
            ) is None
            or ".." in toolchain_id
        ):
            raise ValueError(
                "Invalid toolchain ID."
            )

        snapshot = inspect_elf_snapshot(
            published.parent,
            published.name,
            role="binary",
            max_bytes=128 * 1024**2,
        )

        independent = (
            not snapshot.dynamic.needed
            and snapshot.dynamic.interpreter is None
        )

        report["dependency_free"] = independent

        if not independent:
            if toolchain_id == "native":
                layout = discover_native_sysroot()

            else:
                layout = discover_sysroot(
                    config.TOOLCHAIN_DIR / toolchain_id
                )

        library_fd = open_root(
            config.LIBRARY_DIR
        )
        os.close(library_fd)

        destination = (
            published.parent
            / f"oscam-{build_id}-libraries.zip"
        )

        approval_file = (
            config.LIBRARY_DIR
            / "library_approvals.json"
        )

        if independent:
            # No target runtime files are required.
            # Never substitute the host filesystem.
            with tempfile.TemporaryDirectory(
                prefix="oscam-empty-sysroot-"
            ) as empty_root:
                result = package_runtime_libraries(
                    published,
                    Path(empty_root),
                    destination,
                    approval_file,
                    default_paths=(),
                )

            report["sysroot_detection"] = (
                "not_required"
            )

        else:
            def relative_directories(paths):
                return tuple(
                    path.relative_to(
                        layout.sysroot
                    ).as_posix()
                    for path in paths
                )

            library_dirs = relative_directories(
                layout.library_dirs
            )

            pkgconfig_dirs = relative_directories(
                layout.pkgconfig_dirs
            )

            include_dirs = relative_directories(
                layout.include_dirs
            )

            (
                multiarch_libs,
                multiarch_pc,
                multiarch_includes,
            ) = multiarch_directories(
                layout.sysroot,
                snapshot.elf,
            )

            library_dirs += multiarch_libs
            pkgconfig_dirs += multiarch_pc
            include_dirs += multiarch_includes

            pkgconfig_dirs = tuple(
                dict.fromkeys(pkgconfig_dirs)
            )

            include_dirs = tuple(
                dict.fromkeys(include_dirs)
            )

            report["multiarch_library_paths"] = (
                list(multiarch_libs)
            )

            # Preserve the existing default order.
            search_paths = tuple(
                dict.fromkeys(
                    ("lib", "usr/lib")
                    + library_dirs
                )
            )

            report["library_search_paths"] = (
                list(search_paths)
            )

            report["pkgconfig_search_paths"] = (
                list(pkgconfig_dirs)
            )

            report["include_search_paths"] = (
                list(include_dirs)
            )

            result = package_runtime_libraries(
                published,
                layout.sysroot,
                destination,
                approval_file,
                default_paths=search_paths,
                pkgconfig_dirs=pkgconfig_dirs,
                include_dirs=include_dirs,
            )

            report["sysroot_detection"] = (
                layout.detection
            )

        if not result.successful:
            raise ValueError(
                "Library package verification failed."
            )

        report["archive"] = result.archive.to_dict()
        report["packaging"] = result.to_dict()

        report["status"] = (
            "review_required"
            if result.review_required
            else "completed"
        )

    except Exception as exc:
        report["status"] = "failed"
        report["error"] = (
            type(exc).__name__
            + ": "
            + str(exc)
        )

    report["finished_at"] = datetime.now(
        timezone.utc
    ).isoformat()

    _atomic_json_write(report_path, report)

    return report
