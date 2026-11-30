"""Standalone runtime library packaging pipeline."""

from dataclasses import dataclass
from pathlib import Path
import tempfile
import os

from .snapshot_resolver import (
    resolve_elf_snapshots,
)
from .approval_storage import (
    load_approvals,
)
from .library_policy import (
    LibraryPolicyReport,
    evaluate_library_policy,
)
from .library_archive import (
    LibraryArchiveResult,
    create_library_archive,
    validate_name,
)
from .archive_verifier import (
    ArchiveVerificationResult,
    verify_library_archive,
)
from .version_discovery import (
    VersionDiscoveryReport,
    discover_dependency_versions,
)
from .search_paths import DEFAULT_SEARCH_PATHS
from .safe_files import open_root


class LibraryPackagingError(ValueError):
    """Library packaging pipeline failed."""


@dataclass(frozen=True)
class LibraryPackagingResult:
    archive: LibraryArchiveResult
    verification: ArchiveVerificationResult
    policy: LibraryPolicyReport
    dependency_count: int
    interpreter_required: bool
    versions: tuple = ()
    version_discovery: VersionDiscoveryReport | None = None

    @property
    def successful(self):
        return self.verification.valid

    @property
    def review_required(self):
        return self.policy.review_required

    def to_dict(self):
        return {
            "successful": self.successful,
            "archive": self.archive.to_dict(),
            "verification": self.verification.to_dict(),
            "policy": self.policy.to_dict(),
            "dependency_count": self.dependency_count,
            "versions": [
                item.to_dict()
                for item in self.versions
            ],
            "version_discovery": (
                self.version_discovery.to_dict()
                if self.version_discovery is not None
                else None
            ),
            "interpreter_required": (
                self.interpreter_required
            ),
            "review_required": self.review_required,
        }


def package_runtime_libraries(
    binary,
    sysroot,
    destination,
    approval_file,
    *,
    target_binary_path="/usr/bin/oscam",
    default_paths=DEFAULT_SEARCH_PATHS,
    pkgconfig_dirs=None,
    include_dirs=None,
    include_system=False,
    include_compiler_runtime=False,
    require_approved=False,
    max_dependencies=512,
    max_file_bytes=128 * 1024**2,
    max_total_bytes=512 * 1024**2,
):
    """Resolve, approve, package and verify runtime libraries."""

    for option in (
        include_system,
        include_compiler_runtime,
        require_approved,
    ):
        if type(option) is not bool:
            raise LibraryPackagingError(
                "Invalid packaging option."
            )

    for limit in (
        max_dependencies,
        max_file_bytes,
        max_total_bytes,
    ):
        if type(limit) is not int or limit <= 0:
            raise LibraryPackagingError(
                "Invalid packaging limit."
            )

    destination = Path(destination).absolute()

    validate_name(destination.name)

    if destination.suffix != ".zip":
        raise LibraryPackagingError(
            "Expected ZIP destination."
        )

    parent_fd = open_root(destination.parent)

    try:
        if os.path.lexists(destination):
            raise FileExistsError(destination)

        approvals = load_approvals(approval_file)

        resolution = resolve_elf_snapshots(
            binary,
            sysroot,
            target_binary_path=target_binary_path,
            default_paths=default_paths,
            max_dependencies=max_dependencies,
            max_file_bytes=max_file_bytes,
            max_total_bytes=max_total_bytes,
        )

        policy = evaluate_library_policy(
            resolution,
            approvals=approvals,
            include_system=include_system,
            include_compiler_runtime=(
                include_compiler_runtime
            ),
        )

        if require_approved and policy.review_required:
            raise LibraryPackagingError(
                "Library review required: "
                + ", ".join(policy.review_required)
            )

        discovery_options = {}

        if pkgconfig_dirs is not None:
            discovery_options["pkgconfig_dirs"] = (
                pkgconfig_dirs
            )

        if include_dirs is not None:
            discovery_options["include_dirs"] = (
                include_dirs
            )

        versions, version_report = (
            discover_dependency_versions(
                resolution,
                sysroot,
                **discovery_options,
            )
        )

        with tempfile.TemporaryDirectory(
            prefix=".library-package-",
            dir=destination.parent,
        ) as work:

            staged = Path(work) / destination.name

            archive = create_library_archive(
                resolution,
                staged,
                approved_libraries=(
                    policy.approved_libraries
                ),
                policy_report=policy,
                version_report=version_report,
                max_total_bytes=max_total_bytes,
            )

            verification = verify_library_archive(
                staged,
                expected_sha256=archive.sha256,
                max_archive_bytes=(
                    max_total_bytes + 16 * 1024**2
                ),
                max_total_bytes=(
                    max_total_bytes + 8 * 1024**2
                ),
                max_entries=max_dependencies + 2,
            )

            if (
                not verification.valid
                or verification.sha256 != archive.sha256
                or verification.size_bytes
                != archive.size_bytes
                or verification.library_count
                != archive.library_count
                or verification.included_bytes
                != archive.included_bytes
            ):
                raise LibraryPackagingError(
                    "Archive verification mismatch."
                )

            current = os.stat(
                destination.parent,
                follow_symlinks=False,
            )

            opened = os.fstat(parent_fd)

            if (
                current.st_dev,
                current.st_ino,
            ) != (
                opened.st_dev,
                opened.st_ino,
            ):
                raise LibraryPackagingError(
                    "Destination directory changed."
                )

            stage_fd = open_root(staged.parent)

            try:
                os.link(
                    staged.name,
                    destination.name,
                    src_dir_fd=stage_fd,
                    dst_dir_fd=parent_fd,
                    follow_symlinks=False,
                )
            finally:
                os.close(stage_fd)

        return LibraryPackagingResult(
            archive=archive,
            verification=verification,
            policy=policy,
            versions=versions,
            version_discovery=version_report,
            dependency_count=len(
                resolution.libraries
            ),
            interpreter_required=(
                resolution.interpreter is not None
            ),
        )

    finally:
        os.close(parent_fd)


def inspect_staged_library_result(
    staging_directory,
    variant,
    *,
    max_entries=20000,
    max_total_bytes=512 * 1024**2,
):
    """Inventory a staged library without modifying the toolchain."""
    import hashlib
    import re
    import stat

    from .source_downloader import (
        get_original_library_build_recipe,
    )

    get_original_library_build_recipe(variant)

    for limit in (max_entries, max_total_bytes):
        if type(limit) is not int or limit <= 0:
            raise LibraryPackagingError(
                "Invalid staging inspection limit."
            )

    root = Path(staging_directory)

    if root.is_symlink() or not root.is_dir():
        raise LibraryPackagingError(
            "Invalid staging directory."
        )

    root = root.resolve(strict=True)

    allowed_roots = (
        "usr/include",
        "usr/lib",
        "usr/lib64",
        "usr/share/pkgconfig",
        "usr/bin",
        "usr/sbin",
    )

    entries = []
    seen = set()
    total = 0
    count = 0

    for directory, directories, files in os.walk(
        root, followlinks=False
    ):
        for name in sorted(directories + files):
            count += 1

            if count > max_entries:
                raise LibraryPackagingError(
                    "Too many staging entries."
                )

            candidate = Path(directory) / name
            relative = candidate.relative_to(root)
            relative_name = relative.as_posix()

            if not re.fullmatch(
                r"[A-Za-z0-9_./+-]+",
                relative_name,
            ):
                raise LibraryPackagingError(
                    "Unsupported staging path."
                )

            folded = relative_name.casefold()

            if folded in seen:
                raise LibraryPackagingError(
                    "Conflicting staging paths."
                )

            seen.add(folded)

            info = candidate.lstat()

            if stat.S_ISDIR(info.st_mode):
                if not any(
                    relative_name == prefix
                    or relative_name.startswith(prefix + "/")
                    or prefix.startswith(relative_name + "/")
                    for prefix in allowed_roots
                ):
                    raise LibraryPackagingError(
                        "Unexpected staging directory."
                    )

                continue

            if not any(
                relative_name.startswith(prefix + "/")
                for prefix in allowed_roots
            ):
                raise LibraryPackagingError(
                    "Unexpected staging file."
                )

            if stat.S_ISLNK(info.st_mode):
                target = os.readlink(candidate)

                if (
                    Path(target).is_absolute()
                    or not re.fullmatch(
                        r"[A-Za-z0-9_./+-]+", target
                    )
                ):
                    raise LibraryPackagingError(
                        "Unsafe staging symlink."
                    )

                try:
                    resolved = candidate.resolve(strict=True)
                except (OSError, RuntimeError) as exc:
                    raise LibraryPackagingError(
                        "Invalid staging symlink."
                    ) from exc

                if (
                    not resolved.is_relative_to(root)
                    or not resolved.is_file()
                ):
                    raise LibraryPackagingError(
                        "Staging symlink escapes root."
                    )

                entries.append({
                    "path": relative_name,
                    "type": "symlink",
                    "target": target,
                })

                continue

            if not stat.S_ISREG(info.st_mode):
                raise LibraryPackagingError(
                    "Unsupported staging file type."
                )

            if info.st_mode & 0o7000:
                raise LibraryPackagingError(
                    "Unsafe staging file permissions."
                )

            if info.st_nlink != 1:
                raise LibraryPackagingError(
                    "Hardlinked staging file."
                )

            if total + info.st_size > max_total_bytes:
                raise LibraryPackagingError(
                    "Staging size limit exceeded."
                )

            digest = hashlib.sha256()
            size = 0

            fd = os.open(
                candidate,
                os.O_RDONLY
                | os.O_NOFOLLOW
                | os.O_NONBLOCK,
            )

            with os.fdopen(fd, "rb") as source:
                before = os.fstat(source.fileno())

                if (
                    not stat.S_ISREG(before.st_mode)
                    or before.st_ino != info.st_ino
                    or before.st_dev != info.st_dev
                    or before.st_size != info.st_size
                ):
                    raise LibraryPackagingError(
                        "Staging file changed."
                    )

                while True:
                    chunk = source.read(1024 * 1024)

                    if not chunk:
                        break

                    size += len(chunk)

                    if (
                        size > info.st_size
                        or total + size > max_total_bytes
                    ):
                        raise LibraryPackagingError(
                            "Staging file size changed."
                        )

                    digest.update(chunk)

                after = os.fstat(source.fileno())

                if (
                    size != info.st_size
                    or before.st_mtime_ns != after.st_mtime_ns
                    or before.st_ctime_ns != after.st_ctime_ns
                ):
                    raise LibraryPackagingError(
                        "Staging file changed during inspection."
                    )

            total += size

            entries.append({
                "path": relative_name,
                "type": "file",
                "size_bytes": size,
                "sha256": digest.hexdigest(),
                "mode": stat.S_IMODE(info.st_mode),
            })

    if not entries:
        raise LibraryPackagingError(
            "Empty library staging result."
        )

    entries.sort(key=lambda item: item["path"])

    return {
        "variant": variant,
        "staging_directory": str(root),
        "entries": entries,
        "entry_count": len(entries),
        "total_bytes": total,
        "inventory_completed": True,
        "inspection_only": True,
        "library_identity_verified": False,
        "abi_compatibility_verified": False,
        "archive_created": False,
        "archive_verified": False,
        "integration_authorized": False,
        "installation_authorized": False,
        "execution_authorized": False,
        "build_started": False,
        "checkout_started": False,
    }


def archive_staged_library_result(
    staging_directory,
    archive_path,
    variant,
    *,
    confirmed=False,
):
    """Create and verify a local library result archive."""
    import hashlib
    import io
    import os
    import stat
    import tarfile
    import tempfile
    from pathlib import Path

    if confirmed is not True:
        raise LibraryPackagingError(
            "Archive creation requires confirmation."
        )

    inventory = inspect_staged_library_result(
        staging_directory,
        variant,
    )

    root = Path(inventory["staging_directory"])
    destination = Path(archive_path)

    if not destination.name.endswith(".tar.xz"):
        raise LibraryPackagingError(
            "Expected tar.xz archive."
        )

    if (
        destination.parent.is_symlink()
        or not destination.parent.is_dir()
    ):
        raise LibraryPackagingError(
            "Invalid archive directory."
        )

    destination = (
        destination.parent.resolve(strict=True)
        / destination.name
    )

    if destination.is_relative_to(root):
        raise LibraryPackagingError(
            "Archive must be outside staging."
        )

    if destination.exists() or destination.is_symlink():
        raise LibraryPackagingError(
            "Archive destination already exists."
        )

    entries = inventory["entries"]

    with tempfile.TemporaryDirectory(
        prefix=".speedy-library-",
        dir=destination.parent,
    ) as temporary:
        temporary_archive = (
            Path(temporary) / "result.tar.xz"
        )

        with tarfile.open(
            temporary_archive, "w:xz"
        ) as archive:
            for entry in entries:
                candidate = root / entry["path"]

                if not candidate.parent.resolve(
                    strict=True
                ).is_relative_to(root):
                    raise LibraryPackagingError(
                        "Staging parent escaped root."
                    )

                member = tarfile.TarInfo(entry["path"])

                member.uid = 0
                member.gid = 0
                member.uname = ""
                member.gname = ""
                member.mtime = 0

                if entry["type"] == "symlink":
                    if (
                        not candidate.is_symlink()
                        or os.readlink(candidate)
                        != entry["target"]
                    ):
                        raise LibraryPackagingError(
                            "Staging symlink changed."
                        )

                    member.type = tarfile.SYMTYPE
                    member.linkname = entry["target"]
                    member.mode = 0o777

                    archive.addfile(member)
                    continue

                fd = os.open(
                    candidate,
                    os.O_RDONLY
                    | os.O_NOFOLLOW
                    | os.O_NONBLOCK,
                )

                with os.fdopen(fd, "rb") as source:
                    info = os.fstat(source.fileno())

                    if (
                        not stat.S_ISREG(info.st_mode)
                        or info.st_nlink != 1
                        or info.st_size
                        != entry["size_bytes"]
                        or stat.S_IMODE(info.st_mode)
                        != entry["mode"]
                    ):
                        raise LibraryPackagingError(
                            "Staging file changed."
                        )

                    member.size = entry["size_bytes"]
                    member.mode = entry["mode"]

                    archive.addfile(member, source)

        # Das Archiv wird erneut gelesen, ohne es zu entpacken.

        with tarfile.open(
            temporary_archive, "r:xz"
        ) as archive:
            for expected in entries:
                member = archive.next()

                if (
                    member is None
                    or member.name != expected["path"]
                ):
                    raise LibraryPackagingError(
                        "Archive member mismatch."
                    )

                if expected["type"] == "symlink":
                    if (
                        not member.issym()
                        or member.linkname
                        != expected["target"]
                    ):
                        raise LibraryPackagingError(
                            "Archive symlink mismatch."
                        )

                    continue

                if (
                    not member.isfile()
                    or member.size != expected["size_bytes"]
                    or member.mode != expected["mode"]
                ):
                    raise LibraryPackagingError(
                        "Archive file metadata mismatch."
                    )

                digest = hashlib.sha256()

                with archive.extractfile(member) as source:
                    while True:
                        chunk = source.read(1024 * 1024)

                        if not chunk:
                            break

                        digest.update(chunk)

                if digest.hexdigest() != expected["sha256"]:
                    raise LibraryPackagingError(
                        "Archive file checksum mismatch."
                    )

            if archive.next() is not None:
                raise LibraryPackagingError(
                    "Unexpected archive member."
                )

        current = inspect_staged_library_result(
            root,
            variant,
        )

        if current["entries"] != entries:
            raise LibraryPackagingError(
                "Staging changed during archive creation."
            )

        digest = hashlib.sha256()

        with temporary_archive.open("rb") as source:
            while True:
                chunk = source.read(1024 * 1024)

                if not chunk:
                    break

                digest.update(chunk)

        archive_size = temporary_archive.stat().st_size

        # Exklusive Veroeffentlichung ohne Ueberschreiben.
        os.link(temporary_archive, destination)

    return {
        **inventory,
        "archive_path": str(destination),
        "archive_sha256": digest.hexdigest(),
        "archive_size_bytes": archive_size,
        "archive_created": True,
        "archive_verified": True,
        "archive_contents_verified": True,
        "inspection_only": False,
        "library_identity_verified": False,
        "abi_compatibility_verified": False,
        "integration_authorized": False,
        "installation_authorized": False,
        "execution_authorized": False,
        "build_started": False,
        "checkout_started": False,
    }


def prepare_library_update_backup(
    toolchain_root,
    backup_root,
    toolchain_id,
    staging_directory,
    archive_path,
    variant,
    *,
    confirmed=False,
):
    """Prepare a local library archive and verified rollback backup."""
    from pathlib import Path

    from ..toolchain_manager.backup_storage import (
        create_toolchain_backup,
        validate_id,
    )
    from ..toolchain_manager.backup_manifest import (
        verify_backup_integrity,
    )
    from ..toolchain_manager.backup_integrity import (
        snapshot_tree,
        snapshot_digest,
    )
    from ..toolchain_manager.operation_scope import (
        toolchain_operation,
    )

    if confirmed is not True:
        raise LibraryPackagingError(
            "Explicit backup confirmation required."
        )

    validate_id(toolchain_id)

    if toolchain_id.casefold() == "native":
        raise LibraryPackagingError(
            "Native toolchain is protected."
        )

    root = Path(toolchain_root)

    if root.is_symlink() or not root.is_dir():
        raise LibraryPackagingError(
            "Invalid toolchain root."
        )

    root = root.resolve(strict=True)

    installed = root / toolchain_id

    if installed.is_symlink() or not installed.is_dir():
        raise LibraryPackagingError(
            "Installed toolchain unavailable."
        )

    staging = Path(staging_directory)

    if staging.is_symlink() or not staging.is_dir():
        raise LibraryPackagingError(
            "Invalid staging directory."
        )

    staging = staging.resolve(strict=True)

    destination = Path(archive_path)
    destination = (
        destination.parent.resolve(strict=True)
        / destination.name
    )

    backups = Path(backup_root).resolve(strict=False)

    for candidate in (staging, destination, backups):
        if candidate.is_relative_to(root):
            raise LibraryPackagingError(
                "Update workspace inside toolchain root."
            )

    if (
        root.is_relative_to(staging)
        or root.is_relative_to(backups)
        or staging.is_relative_to(backups)
        or backups.is_relative_to(staging)
        or destination.is_relative_to(backups)
    ):
        raise LibraryPackagingError(
            "Overlapping update workspaces."
        )

    with toolchain_operation(root):
        archive = archive_staged_library_result(
            staging,
            destination,
            variant,
            confirmed=True,
        )

        if (
            archive["archive_verified"] is not True
            or archive["archive_contents_verified"] is not True
        ):
            raise LibraryPackagingError(
                "Library archive verification failed."
            )

        backup = create_toolchain_backup(
            root,
            backups,
            toolchain_id,
        )

        if backup.toolchain_id != toolchain_id:
            raise LibraryPackagingError(
                "Backup toolchain identity mismatch."
            )

        verification = verify_backup_integrity(
            backups,
            backup.backup_id,
        )

        current_digest = snapshot_digest(
            snapshot_tree(installed)
        )

        if verification["tree_sha256"] != current_digest:
            raise LibraryPackagingError(
                "Toolchain changed after backup."
            )

        return {
            "toolchain_id": toolchain_id,
            "variant": variant,
            "archive_path": archive["archive_path"],
            "archive_sha256": archive["archive_sha256"],
            "archive_size_bytes": archive["archive_size_bytes"],
            "archive_verified": True,
            "backup_id": backup.backup_id,
            "backup_root": str(backups),
            "backup_tree_sha256": current_digest,
            "backup_integrity_verified": True,
            "rollback_backup_available": True,
            "preparation_only": True,
            "library_identity_verified": False,
            "abi_compatibility_verified": False,
            "integration_authorized": False,
            "installation_authorized": False,
            "execution_authorized": False,
            "update_applied": False,
            "build_started": False,
            "checkout_started": False,
        }


def compare_staged_library_result(
    sysroot_directory,
    staging_directory,
    variant,
    *,
    host,
    libc=None,
):
    """Compare staged shared libraries against installed target files."""
    import hashlib
    import os
    import re
    import stat
    from pathlib import Path

    from .source_downloader import (
        prepare_library_build_commands,
    )
    from .elf_abi import compare_library_update_abi
    from .elf_dynamic import parse_elf_dynamic
    from .catalog import get_library

    plan = prepare_library_build_commands(
        variant,
        host=host,
        libc=libc,
    )

    definition = get_library(plan["library_id"])

    if definition is None:
        raise LibraryPackagingError(
            "Unknown library family."
        )

    root = Path(sysroot_directory)

    if root.is_symlink() or not root.is_dir():
        raise LibraryPackagingError(
            "Invalid target sysroot."
        )

    root = root.resolve(strict=True)

    inventory = inspect_staged_library_result(
        staging_directory,
        variant,
    )

    staging = Path(inventory["staging_directory"])

    if (
        staging.is_relative_to(root)
        or root.is_relative_to(staging)
    ):
        raise LibraryPackagingError(
            "Overlapping library comparison roots."
        )

    def read_library(base, relative):
        candidate = base / relative

        if not candidate.parent.resolve(
            strict=True
        ).is_relative_to(base):
            raise LibraryPackagingError(
                "Library parent escapes root."
            )

        fd = os.open(
            candidate,
            os.O_RDONLY
            | os.O_NOFOLLOW
            | os.O_NONBLOCK,
        )

        with os.fdopen(fd, "rb") as source:
            before = os.fstat(source.fileno())

            if (
                not stat.S_ISREG(before.st_mode)
                or not 0 < before.st_size <= 128 * 1024**2
            ):
                raise LibraryPackagingError(
                    "Invalid ELF library file."
                )

            data = source.read(before.st_size + 1)
            after = os.fstat(source.fileno())

            if (
                len(data) != before.st_size
                or before.st_size != after.st_size
                or before.st_mtime_ns != after.st_mtime_ns
                or before.st_ctime_ns != after.st_ctime_ns
            ):
                raise LibraryPackagingError(
                    "Library changed during inspection."
                )

        return data

    names = tuple(definition.linker_names)

    def belongs_to_family(name):
        return any(
            re.fullmatch(
                r"lib" + re.escape(linker)
                + r"\.so(?:\.[A-Za-z0-9_.+-]+)?",
                name,
            )
            for linker in names
        )

    comparisons = []
    issues = []
    observed_sonames = set()

    for entry in inventory["entries"]:
        if entry["type"] != "file":
            continue

        relative = entry["path"]
        name = Path(relative).name

        if not re.search(r"\.so(?:\.|$)", name):
            continue

        if not belongs_to_family(name):
            issues.append({
                "path": relative,
                "reason": "unexpected_library_family",
            })
            continue

        candidate_data = read_library(
            staging, relative
        )

        if hashlib.sha256(
            candidate_data
        ).hexdigest() != entry["sha256"]:
            raise LibraryPackagingError(
                "Staged library checksum changed."
            )

        try:
            dynamic = parse_elf_dynamic(candidate_data)
        except ValueError:
            issues.append({
                "path": relative,
                "reason": "invalid_candidate_elf",
            })
            continue

        soname = dynamic.soname

        if not soname or not belongs_to_family(soname):
            issues.append({
                "path": relative,
                "reason": "unexpected_or_missing_soname",
            })
            continue

        observed_sonames.add(soname)

        installed = (
            root / Path(relative).parent / soname
        )

        if not installed.exists():
            issues.append({
                "path": relative,
                "reason": "installed_soname_not_found",
            })
            continue

        resolved = installed.resolve(strict=True)

        if not resolved.is_relative_to(root):
            raise LibraryPackagingError(
                "Installed library escapes sysroot."
            )

        installed_data = read_library(
            root,
            resolved.relative_to(root),
        )

        comparison = compare_library_update_abi(
            installed_data,
            candidate_data,
        )

        comparisons.append({
            "candidate_path": relative,
            "installed_path": str(
                resolved.relative_to(root)
            ),
            "soname": soname,
            "installed_sha256": hashlib.sha256(
                installed_data
            ).hexdigest(),
            "candidate_sha256": entry["sha256"],
            "comparison": comparison,
        })

        if comparison["status"] != "static_match":
            issues.append({
                "path": relative,
                "reason": comparison["status"],
            })

    for soname in plan.get("expected_sonames", []):
        if soname not in observed_sonames:
            issues.append({
                "soname": soname,
                "reason": "expected_soname_missing",
            })

    if not comparisons:
        issues.append({
            "reason": "no_comparable_shared_libraries",
        })

    return {
        "variant": variant,
        "library_id": plan["library_id"],
        "sysroot": str(root),
        "staging_directory": str(staging),
        "comparisons": comparisons,
        "issues": issues,
        "comparison_count": len(comparisons),
        "observed_sonames": sorted(observed_sonames),
        "static_checks_passed": bool(comparisons)
        and not issues,
        "library_identity_verified": False,
        "symbol_compatibility_verified": False,
        "abi_compatibility_verified": False,
        "integration_authorized": False,
        "installation_authorized": False,
        "execution_authorized": False,
        "update_applied": False,
        "build_started": False,
        "checkout_started": False,
    }


def prepare_verified_library_update(
    toolchain_root,
    backup_root,
    toolchain_id,
    sysroot_directory,
    staging_directory,
    archive_path,
    variant,
    *,
    host,
    libc=None,
    confirmed=False,
):
    """Combine static library comparison and rollback preparation."""
    from pathlib import Path

    from ..toolchain_manager.backup_storage import (
        validate_id,
    )
    from ..toolchain_manager.operation_scope import (
        toolchain_operation,
    )

    if confirmed is not True:
        raise LibraryPackagingError(
            "Explicit update preparation confirmation required."
        )

    validate_id(toolchain_id)

    if toolchain_id.casefold() == "native":
        raise LibraryPackagingError(
            "Native toolchain is protected."
        )

    root = Path(toolchain_root)

    if root.is_symlink() or not root.is_dir():
        raise LibraryPackagingError(
            "Invalid toolchain root."
        )

    root = root.resolve(strict=True)

    installed = root / toolchain_id

    if installed.is_symlink() or not installed.is_dir():
        raise LibraryPackagingError(
            "Installed toolchain unavailable."
        )

    sysroot = Path(sysroot_directory)

    if sysroot.is_symlink() or not sysroot.is_dir():
        raise LibraryPackagingError(
            "Invalid target sysroot."
        )

    sysroot = sysroot.resolve(strict=True)

    if not sysroot.is_relative_to(installed):
        raise LibraryPackagingError(
            "Sysroot does not belong to selected toolchain."
        )

    staging = Path(staging_directory)

    if staging.is_symlink() or not staging.is_dir():
        raise LibraryPackagingError(
            "Invalid staging directory."
        )

    staging = staging.resolve(strict=True)

    if (
        staging.is_relative_to(root)
        or root.is_relative_to(staging)
    ):
        raise LibraryPackagingError(
            "Overlapping toolchain and staging roots."
        )

    with toolchain_operation(root):
        initial = inspect_staged_library_result(
            staging,
            variant,
        )

        comparison = compare_staged_library_result(
            sysroot,
            staging,
            variant,
            host=host,
            libc=libc,
        )

        if (
            comparison["static_checks_passed"] is not True
            or comparison["issues"]
            or comparison["comparison_count"] < 1
        ):
            return {
                "toolchain_id": toolchain_id,
                "variant": variant,
                "status": "compatibility_review_required",
                "comparison": comparison,
                "static_checks_passed": False,
                "archive_created": False,
                "backup_created": False,
                "preparation_completed": False,
                "library_identity_verified": False,
                "abi_compatibility_verified": False,
                "integration_authorized": False,
                "installation_authorized": False,
                "execution_authorized": False,
                "update_applied": False,
                "build_started": False,
                "checkout_started": False,
            }

        current = inspect_staged_library_result(
            staging,
            variant,
        )

        if current["entries"] != initial["entries"]:
            raise LibraryPackagingError(
                "Staging changed during compatibility comparison."
            )

    # Backup-Funktion verwaltet ihre eigene Sperre.
    # Keine verschachtelte Prozesssperre erzwingen.

    preparation = prepare_library_update_backup(
        root,
        backup_root,
        toolchain_id,
        staging,
        archive_path,
        variant,
        confirmed=True,
    )

    with toolchain_operation(root):
        final = inspect_staged_library_result(
            staging,
            variant,
        )

        if final["entries"] != initial["entries"]:
            raise LibraryPackagingError(
                "Staging changed during update preparation."
            )

        repeated = compare_staged_library_result(
            sysroot,
            staging,
            variant,
            host=host,
            libc=libc,
        )

        if repeated != comparison:
            raise LibraryPackagingError(
                "Library comparison changed during preparation."
            )

        if (
            preparation["archive_verified"] is not True
            or preparation["backup_integrity_verified"]
            is not True
            or preparation["rollback_backup_available"]
            is not True
        ):
            raise LibraryPackagingError(
                "Incomplete rollback preparation."
            )

        if (
            preparation["toolchain_id"] != toolchain_id
            or preparation["variant"] != variant
        ):
            raise LibraryPackagingError(
                "Update preparation identity mismatch."
            )

    from tempfile import TemporaryDirectory

    with TemporaryDirectory(
        prefix="speedy-library-archive-binding-"
    ) as workspace:
        extracted = inspect_library_update_archive(
            preparation["archive_path"],
            workspace,
            variant,
            expected_sha256=preparation["archive_sha256"],
            expected_size=preparation["archive_size_bytes"],
        )

        def content_entries(entries):
            return [
                dict(item)
                for item in entries
            ]

        if (
            extracted["archive_verified"] is not True
            or extracted["extraction_verified"] is not True
            or extracted["variant"] != variant
            or extracted["archive_sha256"]
            != preparation["archive_sha256"]
            or extracted["archive_size_bytes"]
            != preparation["archive_size_bytes"]
            or content_entries(extracted["entries"])
            != content_entries(initial["entries"])
        ):
            raise LibraryPackagingError(
                "Archive differs from reviewed library result."
            )

    revalidated = revalidate_library_update_transaction(
        root,
        {
            **preparation,
            "status": "prepared_for_review",
            "preparation_completed": True,
            "static_checks_passed": True,
        },
    )

    if (
        revalidated["transaction_evidence_revalidated"]
        is not True
    ):
        raise LibraryPackagingError(
            "Transaction revalidation failed."
        )

    return {
        **preparation,
        "status": "prepared_for_review",
        "comparison": comparison,
        "static_checks_passed": True,
        "archive_created": True,
        "backup_created": True,
        "preparation_completed": True,
        "revalidation_required": True,
        "archive_inventory_matches_reviewed_result": True,
        "archive_permissions_equivalence_verified": False,
        "transaction_evidence_revalidated": True,
        "library_identity_verified": False,
        "symbol_compatibility_verified": False,
        "abi_compatibility_verified": False,
        "integration_authorized": False,
        "installation_authorized": False,
        "execution_authorized": False,
        "update_applied": False,
        "build_started": False,
        "checkout_started": False,
    }


def revalidate_library_update_transaction(
    toolchain_root,
    preparation,
):
    """Revalidate prepared archive and rollback evidence."""
    import hashlib
    import os
    import re
    import stat
    from pathlib import Path

    from ..toolchain_manager.backup_storage import validate_id
    from ..toolchain_manager.backup_manifest import (
        verify_backup_integrity,
    )
    from ..toolchain_manager.backup_integrity import (
        snapshot_tree,
        snapshot_digest,
    )
    from ..toolchain_manager.operation_scope import (
        toolchain_operation,
    )
    from .source_downloader import (
        get_original_library_build_recipe,
    )

    if type(preparation) is not dict:
        raise LibraryPackagingError(
            "Invalid update preparation."
        )

    if preparation.get("status") != "prepared_for_review":
        raise LibraryPackagingError(
            "Update preparation incomplete."
        )

    for key in (
        "preparation_completed",
        "archive_verified",
        "backup_integrity_verified",
        "rollback_backup_available",
        "static_checks_passed",
    ):
        if preparation.get(key) is not True:
            raise LibraryPackagingError(
                "Missing preparation evidence: " + key
            )

    for key in (
        "integration_authorized",
        "installation_authorized",
        "execution_authorized",
        "update_applied",
    ):
        if preparation.get(key) is not False:
            raise LibraryPackagingError(
                "Unexpected authorization: " + key
            )

    toolchain_id = preparation["toolchain_id"]
    validate_id(toolchain_id)

    if toolchain_id.casefold() == "native":
        raise LibraryPackagingError(
            "Native toolchain is protected."
        )

    variant = preparation["variant"]
    get_original_library_build_recipe(variant)

    for key in (
        "archive_sha256",
        "backup_tree_sha256",
    ):
        value = preparation.get(key)

        if (
            type(value) is not str
            or not re.fullmatch(r"[0-9a-f]{64}", value)
        ):
            raise LibraryPackagingError(
                "Invalid transaction checksum."
            )

    expected_size = preparation.get("archive_size_bytes")

    if (
        type(expected_size) is not int
        or not 0 < expected_size <= 1024**3
    ):
        raise LibraryPackagingError(
            "Invalid archive size."
        )

    root = Path(toolchain_root)

    if root.is_symlink() or not root.is_dir():
        raise LibraryPackagingError(
            "Invalid toolchain root."
        )

    root = root.resolve(strict=True)

    archive = Path(preparation["archive_path"])
    backups = Path(preparation["backup_root"])

    if (
        not archive.is_absolute()
        or not backups.is_absolute()
        or archive.is_symlink()
        or backups.is_symlink()
        or not archive.is_file()
        or not backups.is_dir()
    ):
        raise LibraryPackagingError(
            "Invalid transaction paths."
        )

    archive = archive.resolve(strict=True)
    backups = backups.resolve(strict=True)

    if (
        archive.is_relative_to(root)
        or backups.is_relative_to(root)
        or root.is_relative_to(backups)
        or archive.is_relative_to(backups)
    ):
        raise LibraryPackagingError(
            "Overlapping transaction paths."
        )

    with toolchain_operation(root):
        installed = root / toolchain_id

        if installed.is_symlink() or not installed.is_dir():
            raise LibraryPackagingError(
                "Installed toolchain unavailable."
            )

        digest = hashlib.sha256()
        size = 0

        fd = os.open(
            archive,
            os.O_RDONLY
            | os.O_NOFOLLOW
            | os.O_NONBLOCK,
        )

        with os.fdopen(fd, "rb") as source:
            before = os.fstat(source.fileno())

            if (
                not stat.S_ISREG(before.st_mode)
                or before.st_size != expected_size
            ):
                raise LibraryPackagingError(
                    "Archive size changed."
                )

            while True:
                chunk = source.read(1024 * 1024)

                if not chunk:
                    break

                size += len(chunk)

                if size > expected_size:
                    raise LibraryPackagingError(
                        "Archive grew during verification."
                    )

                digest.update(chunk)

            after = os.fstat(source.fileno())

            if (
                size != expected_size
                or before.st_mtime_ns != after.st_mtime_ns
                or before.st_ctime_ns != after.st_ctime_ns
                or digest.hexdigest()
                != preparation["archive_sha256"]
            ):
                raise LibraryPackagingError(
                    "Archive integrity changed."
                )

        verification = verify_backup_integrity(
            backups,
            preparation["backup_id"],
        )

        expected_tree = preparation["backup_tree_sha256"]

        if verification["tree_sha256"] != expected_tree:
            raise LibraryPackagingError(
                "Rollback backup changed."
            )

        current_tree = snapshot_digest(
            snapshot_tree(installed)
        )

        if current_tree != expected_tree:
            raise LibraryPackagingError(
                "Installed toolchain changed."
            )

    return {
        "toolchain_id": toolchain_id,
        "variant": variant,
        "status": "transaction_review_required",
        "archive_sha256": digest.hexdigest(),
        "backup_id": preparation["backup_id"],
        "backup_tree_sha256": current_tree,
        "archive_integrity_revalidated": True,
        "backup_integrity_revalidated": True,
        "installed_tree_revalidated": True,
        "transaction_evidence_revalidated": True,
        "revalidation_required_before_activation": True,
        "library_identity_verified": False,
        "symbol_compatibility_verified": False,
        "abi_compatibility_verified": False,
        "transaction_committed": False,
        "integration_authorized": False,
        "installation_authorized": False,
        "execution_authorized": False,
        "update_applied": False,
        "build_started": False,
        "checkout_started": False,
    }


def inspect_library_update_archive(
    archive_path,
    workspace_root,
    variant,
    *,
    expected_sha256,
    expected_size,
):
    """Reuse the independent toolchain archive transaction."""
    from pathlib import Path

    from ..toolchain_manager.local_transaction import (
        stage_local_toolchain_transaction,
    )

    from .source_downloader import (
        get_original_library_build_recipe,
    )

    get_original_library_build_recipe(variant)

    with stage_local_toolchain_transaction(
        archive_path,
        workspace_root,
        toolchain_id="library-result",
        expected_sha256=expected_sha256,
        expected_size=expected_size,
        strip_components=0,
    ) as transaction:

        directory = Path(transaction["directory"])

        inventory = inspect_staged_library_result(
            directory,
            variant,
        )

        return {
            "variant": variant,
            "archive_sha256": transaction["sha256"],
            "archive_size_bytes": transaction["size_bytes"],
            "entries": inventory["entries"],
            "entry_count": inventory["entry_count"],
            "total_bytes": inventory["total_bytes"],
            "archive_verified": True,
            "extraction_verified": True,
            "inventory_completed": True,
            "shared_transaction_used": True,
            "temporary_extraction_retained": False,
            "library_identity_verified": False,
            "abi_compatibility_verified": False,
            "integration_authorized": False,
            "installation_authorized": False,
            "execution_authorized": False,
            "transaction_committed": False,
            "update_applied": False,
            "build_started": False,
            "checkout_started": False,
        }


def prepare_library_integration_tree(
    toolchain_directory,
    sysroot_directory,
    staging_directory,
    workspace_directory,
    variant,
    *,
    confirmed=False,
):
    """Prepare an isolated replacement tree without activating it."""
    import os
    import shutil
    import hashlib
    import tempfile
    from pathlib import Path

    from ..toolchain_manager.backup_storage import (
        validate_tree,
    )
    from ..toolchain_manager.backup_integrity import (
        snapshot_tree,
        snapshot_digest,
    )

    if confirmed is not True:
        raise LibraryPackagingError(
            "Explicit integration preparation required."
        )

    def checked_directory(value):
        candidate = Path(value)

        if candidate.is_symlink() or not candidate.is_dir():
            raise LibraryPackagingError(
                "Invalid integration directory."
            )

        return candidate.resolve(strict=True)

    installed = checked_directory(toolchain_directory)
    sysroot = checked_directory(sysroot_directory)
    staging = checked_directory(staging_directory)
    workspace = checked_directory(workspace_directory)

    if not sysroot.is_relative_to(installed):
        raise LibraryPackagingError(
            "Sysroot outside toolchain."
        )

    roots = (installed, staging, workspace)

    for index, first in enumerate(roots):
        for second in roots[index + 1:]:
            if (
                first.is_relative_to(second)
                or second.is_relative_to(first)
            ):
                raise LibraryPackagingError(
                    "Overlapping integration directories."
                )

    if any(workspace.iterdir()):
        raise LibraryPackagingError(
            "Integration workspace must be empty."
        )

    inventory = inspect_staged_library_result(
        staging,
        variant,
    )

    validate_tree(installed)

    original_digest = snapshot_digest(
        snapshot_tree(installed)
    )

    relative_sysroot = sysroot.relative_to(installed)

    temporary = Path(tempfile.mkdtemp(
        prefix=".speedy-library-integration-",
        dir=workspace,
    ))

    replacement = temporary / "toolchain"

    try:
        shutil.copytree(
            installed,
            replacement,
            symlinks=True,
        )

        if snapshot_digest(
            snapshot_tree(replacement)
        ) != original_digest:
            raise LibraryPackagingError(
                "Toolchain copy differs from original."
            )

        target_root = replacement / relative_sysroot

        if (
            target_root.is_symlink()
            or not target_root.is_dir()
        ):
            raise LibraryPackagingError(
                "Invalid replacement sysroot."
            )

        for entry in inventory["entries"]:
            relative = Path(entry["path"])
            parent = target_root

            for component in relative.parts[:-1]:
                parent = parent / component

                if parent.is_symlink():
                    raise LibraryPackagingError(
                        "Symlink in destination parent."
                    )

                if parent.exists():
                    if not parent.is_dir():
                        raise LibraryPackagingError(
                            "Destination parent conflict."
                        )
                else:
                    parent.mkdir(mode=0o755)

            destination = parent / relative.name

            if destination.is_symlink():
                destination.unlink()
            elif destination.exists():
                if not destination.is_file():
                    raise LibraryPackagingError(
                        "Destination file conflict."
                    )

                destination.unlink()

            source = staging / relative

            if entry["type"] == "symlink":
                if (
                    not source.is_symlink()
                    or os.readlink(source)
                    != entry["target"]
                ):
                    raise LibraryPackagingError(
                        "Staging symlink changed."
                    )

                destination.symlink_to(entry["target"])
                continue

            digest = hashlib.sha256()
            size = 0

            fd = os.open(
                source,
                os.O_RDONLY
                | os.O_NOFOLLOW
                | os.O_NONBLOCK,
            )

            with os.fdopen(fd, "rb") as reader:
                import stat

                info = os.fstat(reader.fileno())

                if (
                    not stat.S_ISREG(info.st_mode)
                    or info.st_size != entry["size_bytes"]
                ):
                    raise LibraryPackagingError(
                        "Staging file changed."
                    )

                with destination.open("xb") as writer:
                    while True:
                        chunk = reader.read(1024 * 1024)

                        if not chunk:
                            break

                        size += len(chunk)

                        if size > entry["size_bytes"]:
                            raise LibraryPackagingError(
                                "Staging file grew."
                            )

                        digest.update(chunk)
                        writer.write(chunk)

            if (
                size != entry["size_bytes"]
                or digest.hexdigest() != entry["sha256"]
            ):
                raise LibraryPackagingError(
                    "Integration checksum mismatch."
                )

            destination.chmod(entry["mode"] & 0o777)

        validate_tree(replacement)

        for entry in inventory["entries"]:
            candidate = target_root / entry["path"]

            if entry["type"] == "symlink":
                resolved = candidate.resolve(strict=True)

                if (
                    not resolved.is_relative_to(target_root)
                    or not resolved.is_file()
                ):
                    raise LibraryPackagingError(
                        "Invalid integrated symlink."
                    )

        if snapshot_digest(
            snapshot_tree(installed)
        ) != original_digest:
            raise LibraryPackagingError(
                "Original toolchain changed."
            )

        current = inspect_staged_library_result(
            staging,
            variant,
        )

        if current["entries"] != inventory["entries"]:
            raise LibraryPackagingError(
                "Staging changed during integration."
            )

        replacement_digest = snapshot_digest(
            snapshot_tree(replacement)
        )

        return {
            "variant": variant,
            "replacement_directory": str(replacement),
            "replacement_sysroot": str(target_root),
            "workspace_directory": str(temporary),
            "original_tree_sha256": original_digest,
            "replacement_tree_sha256": replacement_digest,
            "integrated_entry_count": inventory["entry_count"],
            "replacement_tree_prepared": True,
            "original_tree_unchanged": True,
            "preparation_only": True,
            "library_identity_verified": False,
            "abi_compatibility_verified": False,
            "integration_authorized": False,
            "installation_authorized": False,
            "execution_authorized": False,
            "transaction_committed": False,
            "update_applied": False,
            "build_started": False,
            "checkout_started": False,
        }

    except BaseException:
        shutil.rmtree(temporary)
        raise
