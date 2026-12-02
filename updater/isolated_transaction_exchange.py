"""Release exchange inside a registered isolated transaction."""

from dataclasses import asdict, dataclass
import hashlib
import json
import os
import tempfile

from installer.release_manifest import (
    parse_manifest,
    verify_manifest,
)

from updater.isolated_update_environment import (
    verify_isolated_environment,
)

from updater.isolated_transaction_marker import (
    verify_transaction_marker,
)

from updater.isolated_release_exchange import (
    _copy_verified,
    _verify_program_inventory,
    _snapshot_protected_tree,
    _prune_retired_directories,
)

from updater.update_target_release import (
    verify_update_target,
    reverify_update_target,
)

from updater.update_preparation_storage import encode_record


class TransactionExchangeError(ValueError):
    """The isolated transaction exchange was refused."""


class TransactionExchangeRolledBack(TransactionExchangeError):
    """Exchange failed, but previous inventory was restored."""


@dataclass(frozen=True)
class TransactionExchangeResult:
    transaction_id: str
    previous_version: str
    current_version: str
    verified_files: int
    verified_bytes: int
    exchange_completed: bool = True
    marker_verified: bool = True
    protected_inventory_verified: bool = True
    simulation_only: bool = True
    backup_reverified: bool = False
    runtime_reserved: bool = False
    rollback_verified: bool = False
    production_authorized: bool = False
    startup_authorized: bool = False
    release_authorized: bool = False


def _require(condition, message):
    if not condition:
        raise TransactionExchangeError(message)


def _plan_digest(plan):
    raw = (
        json.dumps(
            asdict(plan),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
            allow_nan=False,
        ).encode("ascii")
        + b"\n"
    )

    return hashlib.sha256(raw).hexdigest()


def exchange_transaction_release(
    environment,
    initial,
    current,
    marker,
    plan,
    record,
    installed_document,
    available_document,
    release,
    *,
    simulate=False,
    reservation=None,
):
    """Exchange only the program tree of a live simulation."""

    _require(
        simulate is True,
        "Explicit exchange simulation required.",
    )

    try:
        def checkpoint():
            verify_isolated_environment(environment)

            if reservation is not None:
                from updater.isolated_transaction_reservation import (
                    IsolatedTransactionReservation,
                )

                _require(
                    type(reservation) is IsolatedTransactionReservation,
                    "Invalid transaction reservation.",
                )

                reservation.verify_marked(environment, current)

            verify_transaction_marker(
                environment, initial, current, marker
            )

            _require(
                current.state == "exchange_started",
                "Exchange-started journal required.",
            )

        checkpoint()

        target = verify_update_target(
            plan,
            record,
            installed_document,
            available_document,
            release,
        )

        _require(
            initial.transaction_id == record.transaction_id
            and initial.preparation_sha256
                == hashlib.sha256(
                    encode_record(record)
                ).hexdigest()
            and initial.exchange_plan_sha256
                == _plan_digest(plan),
            "Exchange journal binding mismatch.",
        )

        program = environment.program_root
        incoming = environment.incoming_root

        for root in (
            release.root,
            *(
                type(program)(value)
                for value in (
                    record.program_root,
                    record.runtime_root,
                    record.archive_root,
                )
            ),
        ):
            _require(
                root != environment.root
                and root not in environment.root.parents
                and environment.root not in root.parents,
                "Exchange source overlaps simulation.",
            )

        return _exchange_verified_program_tree(
            program,
            incoming,
            (
                environment.runtime_root,
                environment.neighbor_root,
                environment.control_root,
            ),
            target,
            plan,
            record,
            installed_document,
            available_document,
            release,
            checkpoint,
            runtime_reserved=reservation is not None,
        )

    except TransactionExchangeError:
        raise

    except (OSError, ValueError, TypeError, RuntimeError) as exc:
        raise TransactionExchangeError(
            "Isolated transaction exchange failed."
        ) from exc


def _exchange_verified_program_tree(
    program,
    incoming,
    protected_roots,
    target,
    plan,
    record,
    installed_document,
    available_document,
    release,
    checkpoint,
    *,
    runtime_reserved,
    managed_layout=None,
    marker_evidence=None,
):
    """Internal exchange engine; caller owns authorization."""

    _require(
        callable(checkpoint),
        "Live exchange checkpoint required.",
    )

    _require(
        type(runtime_reserved) is bool,
        "Invalid runtime reservation evidence.",
    )

    from app.core.installation_layout import (
        InstallationLayout,
        is_managed_production_installation,
        require_production_release_path_clear,
    )

    from updater.isolated_release_exchange import (
        _verify_transaction_marker_identity,
        _verify_transaction_managed_inventory,
        _require_transaction_operation_paths_clear,
    )

    if managed_layout is None:

        _require(
            marker_evidence is None,
            "Managed layout required for marker evidence.",
        )

        _require(
            not is_managed_production_installation(program),
            "Managed installation requires transaction evidence.",
        )

    else:

        _require(
            type(managed_layout) is InstallationLayout
            and managed_layout.program_root == program,
            "Managed exchange layout mismatch.",
        )

        _verify_transaction_marker_identity(
            managed_layout,
            marker_evidence,
        )

    def protected_checkpoint():

        checkpoint()

        if managed_layout is not None:

            _verify_transaction_marker_identity(
                managed_layout,
                marker_evidence,
            )

    def verify_inventory(root, manifest):

        if managed_layout is None:

            return _verify_program_inventory(
                root,
                manifest,
            )

        _require(
            root == managed_layout.program_root,
            "Managed inventory root changed.",
        )

        return _verify_transaction_managed_inventory(
            managed_layout,
            manifest,
            marker_evidence,
        )

    protected_checkpoint()

    for operation in plan.operations:

        require_production_release_path_clear(
            operation.path
        )

    if managed_layout is not None:

        _require_transaction_operation_paths_clear(
            managed_layout,
            marker_evidence,
            plan.operations,
        )

    protected_checkpoint()

    previous = parse_manifest(installed_document)
    available = parse_manifest(available_document)

    _sync_exchange_directory_tree(program)
    verify_inventory(program, previous)

    _require(
        not list(incoming.iterdir()),
        "Incoming directory must be empty.",
    )

    protected = {
        root: _snapshot_protected_tree(root)
        for root in (
            *protected_roots,
            program / ".venv",
            program / "backups",
        )
        if root.exists()
    }

    unchanged = {}

    for operation in plan.operations:
        protected_checkpoint()

        if operation.action == "keep":
            info = (
                program / operation.path
            ).lstat()

            unchanged[operation.path] = (
                info.st_dev,
                info.st_ino,
                info.st_mode,
                info.st_mtime_ns,
            )

        elif operation.action in ("add", "replace"):
            _copy_verified(
                release.root / operation.path,
                incoming / operation.path,
                operation.incoming,
            )

            _sync_exchange_file(
                incoming / operation.path
            )

            _sync_exchange_directory(
                (incoming / operation.path).parent
            )

    reverify_update_target(
        target,
        plan,
        record,
        installed_document,
        available_document,
        release,
    )

    protected_checkpoint()
    _sync_exchange_directory_tree(program)
    verify_inventory(program, previous)

    # Preserve affected files before modifying the program.
    with tempfile.TemporaryDirectory(
        prefix="speedy-exchange-rollback-"
    ) as rollback_directory:
        from pathlib import Path

        rollback_root = Path(rollback_directory)
        protected_checkpoint()

        for operation in plan.operations:
            if operation.action in ("remove", "replace"):
                _copy_verified(
                    program / operation.path,
                    rollback_root / operation.path,
                    operation.previous,
                )

                _sync_exchange_file(
                    rollback_root / operation.path
                )

                _sync_exchange_directory(
                    (rollback_root / operation.path).parent
                )

        protected_checkpoint()
        _sync_exchange_directory_tree(program)
        verify_inventory(program, previous)

        applied = []

        try:
            for operation in plan.operations:
                protected_checkpoint()

                require_production_release_path_clear(
                    operation.path
                )

                destination = program / operation.path
                staged = incoming / operation.path

                if operation.action == "remove":
                    destination.unlink()
                    applied.append(operation)

                    _sync_exchange_directory(
                        destination.parent
                    )

                elif operation.action == "replace":
                    os.replace(staged, destination)
                    applied.append(operation)

                    _sync_exchange_file(destination)

                    _sync_exchange_directory(
                        destination.parent
                    )

                    _sync_exchange_directory(
                        staged.parent
                    )

                elif operation.action == "add":
                    destination.parent.mkdir(
                        parents=True, exist_ok=True
                    )

                    os.link(
                        staged,
                        destination,
                        follow_symlinks=False,
                    )

                    applied.append(operation)
                    staged.unlink()

                    _sync_exchange_file(destination)

                    for directory in (
                        destination.parent,
                        *destination.parent.parents,
                    ):

                        _sync_exchange_directory(
                            directory
                        )

                        if directory == program:
                            break

                    _sync_exchange_directory(
                        staged.parent
                    )

                elif operation.action != "keep":
                    raise TransactionExchangeError(
                        "Unknown exchange operation."
                    )

            protected_checkpoint()

            _prune_retired_directories(
                program, previous, available
            )

            _sync_exchange_directory_tree(program)

            actual = verify_inventory(
                program, available
            )

            for relative, expected in unchanged.items():
                info = (program / relative).lstat()

                _require(
                    (
                        info.st_dev,
                        info.st_ino,
                        info.st_mode,
                        info.st_mtime_ns,
                    ) == expected,
                    "Unchanged release file replaced.",
                )

            for operation in plan.operations:
                if operation.action == "remove":
                    _require(
                        not os.path.lexists(
                            program / operation.path
                        ),
                        "Retired release file remains.",
                    )

            reverify_update_target(
                target,
                plan,
                record,
                installed_document,
                available_document,
                release,
            )

            protected_checkpoint()

            _require(
                verify_inventory(
                    program, available
                ) == actual,
                "Final program inventory changed.",
            )

            for root, expected in protected.items():
                _require(
                    _snapshot_protected_tree(root)
                        == expected,
                    "Protected transaction inventory changed.",
                )

            protected_checkpoint()

        except Exception as failure:
            protected_checkpoint()

            for operation in reversed(applied):
                protected_checkpoint()

                require_production_release_path_clear(
                    operation.path
                )

                destination = program / operation.path

                if operation.action == "add":
                    destination.unlink()

                    _sync_exchange_directory(
                        destination.parent
                    )

                elif operation.action in ("remove", "replace"):
                    destination.parent.mkdir(
                        parents=True, exist_ok=True
                    )

                    saved = rollback_root / operation.path

                    with tempfile.TemporaryDirectory(
                        dir=destination.parent,
                        prefix=".rollback-",
                    ) as staging:
                        restored = Path(staging) / "restored"

                        _copy_verified(
                            saved,
                            restored,
                            operation.previous,
                        )

                        _sync_exchange_file(restored)

                        os.replace(restored, destination)

                        _sync_exchange_file(destination)

                        _sync_exchange_directory(
                            destination.parent
                        )

                        _sync_exchange_directory(
                            restored.parent
                        )

            _prune_retired_directories(
                program, available, previous
            )

            _sync_exchange_directory_tree(program)
            verify_inventory(program, previous)

            for root, expected in protected.items():
                _require(
                    _snapshot_protected_tree(root) == expected,
                    "Protected rollback inventory changed.",
                )

            protected_checkpoint()
            raise TransactionExchangeRolledBack(
                "Previous release restored and verified."
            ) from failure

    protected_checkpoint()

    return TransactionExchangeResult(
        transaction_id=record.transaction_id,
        runtime_reserved=runtime_reserved,
        previous_version=previous.version,
        current_version=actual.version,
        verified_files=len(actual.files),
        verified_bytes=sum(
            entry.size for entry in actual.files
        ),
    )


def require_transaction_exchange_authorization(evidence):
    """Production exchange remains unavailable."""

    raise TransactionExchangeError(
        "Production transaction exchange unavailable."
    )


def restore_interrupted_release(
    environment,
    restored_program,
    installed_document,
    available_document,
    plan,
    binding,
    service,
    source_control_root,
    source_reservation,
    recovery_reservation,
    *,
    simulate=False,
    release_startup_marker=False,
):
    """Restore an interrupted release inside a reserved simulation."""

    import os
    import stat
    import tempfile

    from pathlib import Path

    from updater.update_recovery_backup import (
        verify_interrupted_update_backup,
    )

    from updater.update_recovery_journal import (
        create_recovery_journal,
    )

    from updater.update_recovery_storage import (
        read_recovery_journal,
        advance_recovery_journal,
    )

    from updater.release_exchange_plan import (
        create_release_exchange_plan,
    )

    _require(
        simulate is True,
        "Explicit rollback simulation required.",
    )

    _require(
        type(release_startup_marker) is bool,
        "Invalid rollback marker release option.",
    )

    verify_isolated_environment(environment)

    program = environment.program_root
    restored_program = Path(restored_program)

    _require(
        restored_program.resolve(strict=True)
            == restored_program
        and restored_program.name == "program"
        and restored_program.parent.parent == Path(tempfile.gettempdir()).resolve()
        and restored_program.parent.name.startswith(
            "speedy-restore-integration-"
        ),
        "Invalid restored program location.",
    )

    current = read_recovery_journal(
        environment.control_root
    )

    evidence = verify_interrupted_update_backup(
        source_control_root,
        environment.control_root,
        service,
        source_reservation,
        simulate=True,
    )

    _require(
        binding.transaction_id == evidence.transaction_id
        and binding.preparation_sha256
            == evidence.preparation_sha256,
        "Recovery binding mismatch.",
    )

    expected_plan = create_release_exchange_plan(
        binding.record,
        installed_document,
        available_document,
    )

    _require(
        expected_plan == plan,
        "Recovery exchange plan mismatch.",
    )

    initial = create_recovery_journal(
        source_control_root,
        binding,
        plan,
        installed_document,
        available_document,
        simulate=True,
    )

    _require(
        current.transaction_id == initial.transaction_id
        and current.journal_sha256
            == initial.journal_sha256
        and current.preparation_sha256
            == initial.preparation_sha256
        and current.exchange_plan_sha256
            == initial.exchange_plan_sha256,
        "Recovery journal binding mismatch.",
    )

    previous = parse_manifest(installed_document)
    available = parse_manifest(available_document)

    def checkpoint():
        verify_isolated_environment(environment)
        source_reservation.verify(service.runtime_root)
        recovery_reservation.verify_marked(
            environment,
            current,
        )

    def advance(target):
        nonlocal current

        checkpoint()

        current = advance_recovery_journal(
            environment.control_root,
            current,
            target,
            simulate=True,
        )

        checkpoint()

    from installer.backup_manifest import (
        prepare_backup_manifest,
    )

    from installer.backup_archive_verification import (
        verify_backup_archive,
    )

    import json

    restored_runtime = (
        restored_program.parent / "runtime"
    )

    archive_path = (
        evidence.backup.directory
        / "speedy-oscam-backup.tar.gz"
    )

    def read_archive_baseline():
        checkpoint()

        result = verify_backup_archive(
            archive_path,
            expected_sha256=evidence.backup.sha256,
            expected_manifest_sha256=(
                evidence.backup.manifest_sha256
            ),
            include_manifest=True,
        )

        _require(
            result[0].external_digest_verified is True,
            "External recovery archive digest not verified.",
        )

        checkpoint()

        return result

    archive_baseline, archive_document = (
        read_archive_baseline()
    )

    def reverify_archive_baseline():
        _require(
            read_archive_baseline()
                == (archive_baseline, archive_document),
            "Recovery archive baseline changed.",
        )

    def verify_exact_backup_contents(inventory):
        _require(
            inventory.content_hashes_verified is True
            and inventory.inventory_revalidated is True,
            "Unverified recovery inventory.",
        )

        expected = json.loads(
            archive_document
        )

        actual = json.loads(
            inventory.document
        )

        expected_excluded = expected.pop("excluded")
        actual_excluded = actual.pop("excluded")

        if actual != expected:
            expected_entries = {
                (entry["scope"], entry["path"]): entry
                for entry in expected["entries"]
            }

            actual_entries = {
                (entry["scope"], entry["path"]): entry
                for entry in actual["entries"]
            }

            missing = sorted(
                expected_entries.keys()
                - actual_entries.keys()
            )

            unexpected = sorted(
                actual_entries.keys()
                - expected_entries.keys()
            )

            changed = sorted(
                key
                for key in (
                    expected_entries.keys()
                    & actual_entries.keys()
                )
                if expected_entries[key]
                    != actual_entries[key]
            )

            raise TransactionExchangeError(
                "Backup content mismatch: "
                f"missing={missing!r}; "
                f"unexpected={unexpected!r}; "
                f"changed={changed!r}"
            )

        return inventory

    def verify_restored_backup_inventory():
        checkpoint()

        _require(
            restored_runtime.resolve(strict=True)
                == restored_runtime
            and restored_runtime.is_dir()
            and not restored_runtime.is_symlink(),
            "Invalid restored runtime location.",
        )

        inventory = prepare_backup_manifest(
            restored_program,
            restored_runtime,
        )

        verify_exact_backup_contents(inventory)

        checkpoint()

        return inventory

    checkpoint()

    restored_inventory = (
        verify_restored_backup_inventory()
    )

    _verify_program_inventory(
        restored_program,
        previous,
    )

    def protected_snapshot(root):
        # Optional directories may legitimately be absent.
        # Preserve their absence as part of the inventory.
        if root.is_symlink():
            raise TransactionExchangeError(
                "Unsafe protected recovery directory."
            )

        if not root.exists():
            _require(
                root in (
                    program / ".venv",
                    program / "backups",
                ),
                "Required protected directory missing.",
            )
            return (False, None)

        return (
            True,
            _snapshot_protected_tree(root),
        )

    protected = {
        root: protected_snapshot(root)
        for root in (
            environment.runtime_root,
            environment.neighbor_root,
            program / ".venv",
            program / "backups",
        )
    }

    # Validate all destination paths before changing files.
    for operation in plan.operations:
        destination = program / operation.path

        _require(
            destination.is_relative_to(program)
            and destination.resolve() == destination,
            "Unsafe rollback destination.",
        )

        if destination.exists():
            info = destination.lstat()

            _require(
                stat.S_ISREG(info.st_mode)
                and info.st_nlink == 1,
                "Unsafe rollback file.",
            )

    if current.state == "rolled_back":
        # Terminal recovery is verification-only.
        checkpoint()

        _require(
            current.history[-2:] == (
                "rollback_verified",
                "rolled_back",
            ),
            "Invalid terminal rollback history.",
        )

        _verify_program_inventory(
            program,
            previous,
        )

        terminal_inventory = prepare_backup_manifest(
            environment.program_root,
            environment.runtime_root,
        )

        verify_exact_backup_contents(
            terminal_inventory
        )

        _require(
            terminal_inventory.entries
                == restored_inventory.entries,
            "Terminal rollback inventory mismatch.",
        )

        _require(
            verify_restored_backup_inventory()
                == restored_inventory,
            "Restored backup inventory changed.",
        )

        reverify_archive_baseline()

        verify_interrupted_update_backup(
            source_control_root,
            environment.control_root,
            service,
            source_reservation,
            simulate=True,
        )

        for root, expected in protected.items():
            _require(
                protected_snapshot(root) == expected,
                "Protected terminal inventory changed.",
            )

        checkpoint()

        if release_startup_marker:
            recovery_reservation._release_verified_rollback_marker(
                environment,
                current,
            )

            recovery_reservation.verify(environment)

            source_reservation.verify(
                service.runtime_root
            )

        return current

    if current.state in (
        "startup_blocked",
        "exchange_started",
        "exchange_verified",
        "rollback_verified",
    ):
        advance("recovery_required")

    if current.state == "recovery_required":
        advance("rollback_started")

    _require(
        current.state == "rollback_started",
        "Invalid rollback state.",
    )

    try:
        for operation in plan.operations:
            checkpoint()

            destination = program / operation.path

            if operation.action == "keep":
                continue

            if operation.action == "add":
                if destination.exists():
                    destination.unlink()

            elif operation.action in (
                "remove",
                "replace",
            ):
                destination.parent.mkdir(
                    parents=True,
                    exist_ok=True,
                )

                # Keep interrupted staging files outside
                # the installed program inventory.
                checkpoint()

                _require(
                    environment.incoming_root.stat().st_dev
                        == destination.parent.stat().st_dev,
                    "Rollback requires atomic same-filesystem exchange.",
                )

                with tempfile.TemporaryDirectory(
                    dir=environment.incoming_root,
                    prefix=".recovery-",
                ) as staging:

                    staged = Path(staging) / "restored"

                    _copy_verified(
                        restored_program / operation.path,
                        staged,
                        operation.previous,
                    )

                    with staged.open("rb") as stream:
                        os.fsync(stream.fileno())

                    checkpoint()

                    os.replace(staged, destination)

                    fd = os.open(
                        staging,
                        os.O_RDONLY
                        | os.O_DIRECTORY
                        | os.O_NOFOLLOW,
                    )

                    try:
                        os.fsync(fd)
                    finally:
                        os.close(fd)

            else:
                raise TransactionExchangeError(
                    "Unknown rollback operation."
                )

            if destination.parent.is_dir():
                fd = os.open(
                    destination.parent,
                    os.O_RDONLY
                    | os.O_DIRECTORY
                    | os.O_NOFOLLOW,
                )

                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)

        checkpoint()

        _prune_retired_directories(
            program,
            available,
            previous,
        )

        # Persist the restored directory structure before
        # recording successful rollback completion.
        directories = [
            program,
            environment.incoming_root,
        ]

        for operation in plan.operations:
            parent = (program / operation.path).parent

            while parent != program:
                _require(
                    parent.is_relative_to(program),
                    "Unsafe rollback directory.",
                )

                if parent.exists():
                    directories.append(parent)

                parent = parent.parent

        for directory in sorted(
            set(directories),
            key=lambda item: (-len(item.parts), str(item)),
        ):
            checkpoint()

            fd = os.open(
                directory,
                os.O_RDONLY
                | os.O_DIRECTORY
                | os.O_NOFOLLOW,
            )

            try:
                os.fsync(fd)
            finally:
                os.close(fd)

        checkpoint()

        _verify_program_inventory(
            program,
            previous,
        )

        for root, expected in protected.items():
            _require(
                protected_snapshot(root)
                    == expected,
                "Protected recovery inventory changed.",
            )

        checkpoint()

        verify_interrupted_update_backup(
            source_control_root,
            environment.control_root,
            service,
            source_reservation,
            simulate=True,
        )

        _require(
            verify_restored_backup_inventory()
                == restored_inventory,
            "Restored backup inventory changed.",
        )

        final_inventory = prepare_backup_manifest(
            environment.program_root,
            environment.runtime_root,
        )

        _require(
            final_inventory.content_hashes_verified is True
            and final_inventory.inventory_revalidated is True
            and final_inventory.entries
                == restored_inventory.entries
            and final_inventory.file_count
                == restored_inventory.file_count
            and final_inventory.directory_count
                == restored_inventory.directory_count
            and final_inventory.symlink_count
                == restored_inventory.symlink_count
            and final_inventory.total_bytes
                == restored_inventory.total_bytes,
            "Final rollback inventory differs from backup.",
        )

        verify_exact_backup_contents(
            final_inventory
        )

        reverify_archive_baseline()

        checkpoint()

        advance("rollback_verified")
        advance("rolled_back")

        if release_startup_marker:
            checkpoint()

            reverify_archive_baseline()

            verified_final = prepare_backup_manifest(
                environment.program_root,
                environment.runtime_root,
            )

            verify_exact_backup_contents(
                verified_final
            )

            _verify_program_inventory(
                program,
                previous,
            )

            checkpoint()

            recovery_reservation._release_verified_rollback_marker(
                environment,
                current,
            )

            recovery_reservation.verify(
                environment
            )

            source_reservation.verify(
                service.runtime_root
            )

        return current

    except Exception:
        if current.state in (
            "rollback_started",
            "rollback_verified",
        ):
            try:
                advance("recovery_required")
            except Exception:
                pass

        raise

def _sync_exchange_directory(directory):
    """Synchronize a directory without following its final symlink."""

    import os
    import stat

    fd = os.open(
        directory,
        os.O_RDONLY
        | os.O_DIRECTORY
        | os.O_NOFOLLOW
        | os.O_CLOEXEC,
    )

    try:

        before = os.fstat(fd)

        _require(
            stat.S_ISDIR(before.st_mode),
            "Exchange directory required.",
        )

        current = os.stat(
            directory,
            follow_symlinks=False,
        )

        _require(
            (before.st_dev, before.st_ino)
            == (current.st_dev, current.st_ino),
            "Exchange directory identity changed.",
        )

        os.fsync(fd)

        current = os.stat(
            directory,
            follow_symlinks=False,
        )

        _require(
            (before.st_dev, before.st_ino)
            == (current.st_dev, current.st_ino),
            "Exchange directory changed during sync.",
        )

    finally:

        os.close(fd)


def _sync_exchange_file(path):
    """Synchronize a regular staged exchange file."""

    import os
    import stat

    fd = os.open(
        path,
        os.O_RDONLY
        | os.O_NOFOLLOW
        | os.O_NONBLOCK
        | os.O_CLOEXEC,
    )

    try:

        before = os.fstat(fd)

        _require(
            stat.S_ISREG(before.st_mode)
            and before.st_nlink == 1,
            "Private regular exchange file required.",
        )

        def identity(info):

            return (
                info.st_dev,
                info.st_ino,
                info.st_mode,
                info.st_nlink,
                info.st_size,
                info.st_mtime_ns,
                info.st_ctime_ns,
            )

        _require(
            identity(before) == identity(
                os.stat(path, follow_symlinks=False)
            ),
            "Exchange file identity changed.",
        )

        os.fsync(fd)

        _require(
            identity(before) == identity(os.fstat(fd))
            and identity(before) == identity(
                os.stat(path, follow_symlinks=False)
            ),
            "Exchange file changed during sync.",
        )

    finally:

        os.close(fd)

def _sync_exchange_directory_tree(root, *, files=()):
    """Synchronize explicitly selected files, then directories."""

    import os
    import stat

    def identity(directory):

        info = directory.lstat()

        _require(
            stat.S_ISDIR(info.st_mode),
            "Real exchange directory required.",
        )

        return (
            info.st_dev,
            info.st_ino,
            info.st_mode,
            info.st_uid,
            info.st_gid,
        )

    def collect():

        result = {}

        def visit(directory):

            result[directory] = identity(directory)

            with os.scandir(directory) as entries:

                children = sorted(
                    (
                        directory / entry.name
                        for entry in entries
                        if entry.is_dir(
                            follow_symlinks=False
                        )
                    ),
                    key=str,
                )

            for child in children:

                visit(child)

            _require(
                identity(directory)
                == result[directory],
                "Exchange directory identity changed.",
            )

        visit(root)

        return result


    from pathlib import Path

    _require(
        isinstance(root, Path)
        and root.is_absolute()
        and root.resolve(strict=True) == root,
        "Canonical exchange root required.",
    )

    _require(
        type(files) is tuple,
        "Immutable exchange file inventory required.",
    )

    def file_identity(path):

        info = path.lstat()

        _require(
            stat.S_ISREG(info.st_mode)
            and info.st_nlink == 1,
            "Private regular exchange file required.",
        )

        return (
            info.st_dev,
            info.st_ino,
            info.st_mode,
            info.st_uid,
            info.st_gid,
            info.st_nlink,
            info.st_size,
            info.st_mtime_ns,
            info.st_ctime_ns,
        )

    selected = {}

    for relative in files:

        _require(
            type(relative) is str
            and bool(relative)
            and not relative.startswith("/")
            and all(
                part not in ("", ".", "..")
                for part in relative.split("/")
            ),
            "Invalid exchange file path.",
        )

        candidate = root / relative

        _require(
            candidate.is_relative_to(root)
            and candidate.resolve(strict=True) == candidate,
            "Unsafe exchange file path.",
        )

        _require(
            candidate not in selected,
            "Duplicate exchange file path.",
        )

        selected[candidate] = file_identity(candidate)

    before = collect()

    for candidate in sorted(selected, key=str):

        _require(
            candidate.resolve(strict=True) == candidate
            and file_identity(candidate) == selected[candidate],
            "Exchange file changed before tree sync.",
        )

        _sync_exchange_file(candidate)

        _require(
            candidate.resolve(strict=True) == candidate
            and file_identity(candidate) == selected[candidate],
            "Exchange file changed after tree sync.",
        )


    ordered = sorted(
        before,
        key=lambda item: (
            -len(item.parts),
            str(item),
        ),
    )

    for directory in ordered:

        _require(
            identity(directory)
            == before[directory],
            "Exchange directory changed before sync.",
        )

        _sync_exchange_directory(directory)

        _require(
            identity(directory)
            == before[directory],
            "Exchange directory changed after sync.",
        )

    _require(
        collect() == before,
        "Exchange directory inventory changed.",
    )

    for candidate, expected in selected.items():

        _require(
            candidate.resolve(strict=True) == candidate
            and file_identity(candidate) == expected,
            "Exchange file changed during tree sync.",
        )


def exchange_marked_test_release(
    sandbox,
    control_root,
    transaction_control_root,
    service,
    reservation,
    current,
    plan,
    installed_document,
    available_document,
    release,
    *,
    confirmed=False,
    managed=False,
):
    """Exchange a marked temporary installation only."""

    from pathlib import Path
    from tempfile import gettempdir, TemporaryDirectory

    from installer.backup_restore_service import (
        BackupRestoreService,
    )

    from installer.shared_runtime_reservation import (
        inspect_marked_runtime_reservation,
        advance_marked_runtime_reservation,
    )

    from updater.update_recovery_binding import (
        verify_marked_update_binding,
        _binding_directory_identity,
    )

    from updater.update_recovery_backup import (
        verify_marked_recovery_backup,
    )

    from updater.update_recovery_journal import (
        IDENTITY_SCHEMA_VERSION,
        has_reconstructed_recovery_history,
    )

    _require(
        confirmed is True,
        "Explicit test exchange confirmation required.",
    )

    _require(
        type(service) is BackupRestoreService,
        "Shared backup service required.",
    )

    _require(
        type(sandbox) is type(Path())
        and sandbox.is_absolute()
        and sandbox.resolve(strict=True) == sandbox
        and sandbox.parent == Path(gettempdir()).resolve()
        and sandbox.name.startswith(
            "speedy-marked-exchange-"
        ),
        "Temporary marked exchange root required.",
    )

    program = service.program_root

    from app.core.installation_layout import (
        InstallationLayout,
        is_managed_production_installation,
    )

    from updater.isolated_release_exchange import (
        _capture_transaction_marker,
        _verify_transaction_marker_identity,
        _verify_transaction_managed_inventory,
        _require_transaction_operation_paths_clear,
    )

    _require(
        type(managed) is bool,
        "Invalid managed exchange option.",
    )

    _require(
        managed
        or not is_managed_production_installation(program),
        "Managed installation requires managed exchange.",
    )

    managed_layout = None
    marker_evidence = None

    roots = (
        program,
        service.runtime_root,
        service.archive_root,
        service.control_root,
        control_root,
        transaction_control_root,
        release.root,
    )

    for root in roots:

        _require(
            root != sandbox
            and sandbox in root.parents,
            "Exchange root outside test installation.",
        )

    identities = tuple(
        _binding_directory_identity(root)
        for root in (sandbox, *roots)
    )

    before = inspect_marked_runtime_reservation(
        reservation
    )

    binding, journal, marker_identity = before

    _require(
        journal == current
        and journal.state == "startup_blocked"
        and journal.schema == IDENTITY_SCHEMA_VERSION
        and not has_reconstructed_recovery_history(
            journal
        ),
        "Fresh marked exchange required.",
    )

    record = binding.record

    _require(
        Path(record.program_root) == program
        and Path(record.runtime_root)
            == service.runtime_root
        and Path(record.archive_root)
            == service.archive_root,
        "Marked installation binding mismatch.",
    )

    _require(
        journal.transaction_id == record.transaction_id
        and journal.preparation_sha256
            == hashlib.sha256(
                encode_record(record)
            ).hexdigest()
        and journal.exchange_plan_sha256
            == _plan_digest(plan),
        "Marked exchange plan binding mismatch.",
    )

    backup = verify_marked_recovery_backup(
        control_root,
        transaction_control_root,
        service,
        reservation,
    )

    _require(
        backup.backup_reverified is True
        and backup.runtime_reserved is True,
        "Verified marked backup required.",
    )

    target = verify_update_target(
        plan,
        record,
        installed_document,
        available_document,
        release,
    )

    if managed:

        managed_layout = InstallationLayout(
            program,
            service.runtime_root,
        )

        marker_evidence = _capture_transaction_marker(
            managed_layout,
            confirmed=True,
        )

        _require_transaction_operation_paths_clear(
            managed_layout,
            marker_evidence,
            plan.operations,
        )

    def verify_inventory(root, manifest):

        if managed_layout is None:

            return _verify_program_inventory(
                root,
                manifest,
            )

        _require(
            root == managed_layout.program_root,
            "Managed inventory root changed.",
        )

        return _verify_transaction_managed_inventory(
            managed_layout,
            manifest,
            marker_evidence,
        )

    def checkpoint():

        if managed_layout is not None:

            _verify_transaction_marker_identity(
                managed_layout,
                marker_evidence,
            )

        _require(
            tuple(
                _binding_directory_identity(root)
                for root in (sandbox, *roots)
            ) == identities,
            "Marked exchange directory changed.",
        )

        expected = (
            binding,
            journal,
            marker_identity,
        )

        _require(
            inspect_marked_runtime_reservation(
                reservation
            ) == expected,
            "Marked exchange reservation changed.",
        )

        _require(
            verify_marked_update_binding(
                control_root,
                transaction_control_root,
                reservation,
            ) == expected,
            "Persistent exchange binding changed.",
        )

        if managed_layout is not None:

            _verify_transaction_marker_identity(
                managed_layout,
                marker_evidence,
            )

    checkpoint()

    verify_inventory(
        program,
        parse_manifest(installed_document),
    )

    with TemporaryDirectory(
        prefix="incoming-",
        dir=sandbox,
    ) as directory:

        incoming = Path(directory)

        incoming_identity = (
            _binding_directory_identity(incoming)
        )

        _require(
            incoming.stat().st_dev
            == program.stat().st_dev,
            "Exchange staging filesystem mismatch.",
        )

        def exchange_checkpoint():

            checkpoint()

            _require(
                journal.state == "exchange_started",
                "Exchange-started journal required.",
            )

            _require(
                _binding_directory_identity(incoming)
                == incoming_identity,
                "Exchange staging directory changed.",
            )

        journal = advance_marked_runtime_reservation(
            reservation,
            journal,
            "exchange_started",
            confirmed=True,
        )

        exchange_checkpoint()

        result = _exchange_verified_program_tree(
            program,
            incoming,
            (
                service.runtime_root,
                service.archive_root,
                service.control_root,
                control_root,
                transaction_control_root,
            ),
            target,
            plan,
            record,
            installed_document,
            available_document,
            release,
            exchange_checkpoint,
            runtime_reserved=True,
            managed_layout=managed_layout,
            marker_evidence=marker_evidence,
        )

        exchange_checkpoint()

        _require(
            result.exchange_completed is True
            and result.protected_inventory_verified
                is True
            and result.production_authorized is False,
            "Invalid marked exchange result.",
        )

        actual = verify_inventory(
            program,
            parse_manifest(available_document),
        )

        _require(
            actual.version == result.current_version,
            "Installed release verification mismatch.",
        )

        _require(
            verify_marked_recovery_backup(
                control_root,
                transaction_control_root,
                service,
                reservation,
            ) == backup,
            "Marked exchange backup changed.",
        )

        exchange_checkpoint()

        journal = advance_marked_runtime_reservation(
            reservation,
            journal,
            "exchange_verified",
            confirmed=True,
        )

        checkpoint()

    checkpoint()

    return result, journal

def rollback_marked_test_program(
    sandbox,
    control_root,
    transaction_control_root,
    service,
    reservation,
    restored_sandbox,
    plan,
    installed_document,
    available_document,
    *,
    confirmed=False,
    managed_layout=None,
    marker_evidence=None,
):
    """Restore program files under controlled test recovery."""

    from app.core.installation_layout import (
        InstallationLayout,
        require_production_release_path_clear,
    )

    from updater.isolated_release_exchange import (
        _verify_transaction_marker_identity,
        _verify_transaction_managed_inventory,
        _require_transaction_operation_paths_clear,
        _capture_transaction_marker,
    )

    import os
    import stat
    import tempfile

    from pathlib import Path

    from installer.shared_runtime_reservation import (
        inspect_controlled_recovery,
        advance_controlled_recovery,
    )

    from updater.update_recovery_backup import (
        verify_marked_recovery_backup,
        verify_marked_restored_backup,
    )

    from updater.update_recovery_binding import (
        _binding_directory_identity,
    )

    from updater.release_exchange_plan import (
        create_release_exchange_plan,
    )

    from updater.update_recovery_journal import (
        create_recovery_journal,
    )

    from installer.backup_archive_verification import (
        verify_backup_archive,
    )

    from installer.backup_manifest import (
        verify_restored_backup_manifest,
    )

    _require(
        confirmed is True,
        "Explicit rollback confirmation required.",
    )

    _require(
        isinstance(sandbox, Path)
        and sandbox.resolve(strict=True) == sandbox
        and sandbox.parent == Path(tempfile.gettempdir()).resolve()
        and sandbox.name.startswith(
            "speedy-controlled-recovery-"
        ),
        "Dedicated rollback test sandbox required.",
    )

    program = service.program_root
    runtime = service.runtime_root

    managed = managed_layout is not None

    _require(
        managed == (marker_evidence is not None),
        "Incomplete managed rollback evidence.",
    )

    if managed:

        _require(
            type(managed_layout) is InstallationLayout
            and managed_layout.program_root == program
            and managed_layout.runtime_root == runtime,
            "Managed rollback layout mismatch.",
        )

    roots = (
        program,
        runtime,
        service.archive_root,
        service.control_root,
        control_root,
        transaction_control_root,
    )

    for root in roots:

        _require(
            root != sandbox
            and root.is_relative_to(sandbox)
            and root.resolve(strict=True) == root,
            "Rollback root outside test sandbox.",
        )

    identities = {
        root: _binding_directory_identity(root)
        for root in (sandbox, *roots)
    }

    binding, current, marker_identity = (
        inspect_controlled_recovery(reservation)
    )

    _require(
        current.state in (
            "recovery_required",
            "rollback_started",
        ),
        "Invalid rollback execution state.",
    )

    _require(
        Path(binding.record.program_root) == program
        and Path(binding.record.runtime_root) == runtime,
        "Rollback installation binding mismatch.",
    )

    _require(
        create_release_exchange_plan(
            binding.record,
            installed_document,
            available_document,
        ) == plan,
        "Rollback plan mismatch.",
    )

    initial = create_recovery_journal(
        control_root,
        binding,
        plan,
        installed_document,
        available_document,
        simulate=True,
    )

    _require(
        initial.transaction_id == current.transaction_id
        and initial.preparation_sha256
            == current.preparation_sha256
        and initial.journal_sha256
            == current.journal_sha256
        and initial.exchange_plan_sha256
            == current.exchange_plan_sha256,
        "Persistent rollback plan binding mismatch.",
    )

    def checkpoint():

        if managed:

            _verify_transaction_marker_identity(
                managed_layout,
                marker_evidence,
            )

        _require(
            inspect_controlled_recovery(
                reservation
            ) == (
                binding,
                current,
                marker_identity,
            ),
            "Controlled rollback binding changed.",
        )

        for root, identity in identities.items():

            _require(
                _binding_directory_identity(root)
                == identity,
                "Protected directory identity changed.",
            )

    checkpoint()

    backup, restored = verify_marked_restored_backup(
        control_root,
        transaction_control_root,
        service,
        reservation,
        restored_sandbox,
    )

    restored_program = restored_sandbox / "program"

    previous = parse_manifest(installed_document)
    available = parse_manifest(available_document)

    if managed:

        restored_layout = InstallationLayout(
            restored_program,
            restored_sandbox / "runtime",
        )

        restored_marker = (
            restored_program / ".speedy-managed-installation"
        )

        if restored_marker.exists() or restored_marker.is_symlink():

            restored_evidence = _capture_transaction_marker(
                restored_layout,
                confirmed=True,
            )

            _verify_transaction_managed_inventory(
                restored_layout,
                previous,
                restored_evidence,
            )

        else:

            _verify_program_inventory(
                restored_program,
                previous,
            )

        _require_transaction_operation_paths_clear(
            managed_layout,
            marker_evidence,
            plan.operations,
        )

    else:

        _verify_program_inventory(
            restored_program,
            previous,
        )

    checkpoint()

    entry = backup.backup

    archive_path = (
        entry.directory
        / "speedy-oscam-backup.tar.gz"
    )

    archive, document = verify_backup_archive(
        archive_path,
        expected_sha256=entry.sha256,
        expected_manifest_sha256=entry.manifest_sha256,
        include_manifest=True,
    )

    _require(
        archive.external_digest_verified is True,
        "Original backup digest not verified.",
    )

    protected_roots = (
        runtime,
        service.archive_root,
        service.control_root,
        control_root,
    )

    def snapshot(root):

        _require(
            not root.is_symlink(),
            "Unsafe protected rollback directory.",
        )

        if not root.exists():

            _require(
                root in (
                    program / ".venv",
                    program / "backups",
                ),
                "Protected rollback directory missing.",
            )

            return None

        return _snapshot_protected_tree(root)

    protected = {
        root: snapshot(root)
        for root in (
            *protected_roots,
            program / ".venv",
            program / "backups",
        )
    }

    def validate_destination(operation):

        if managed:

            _verify_transaction_marker_identity(
                managed_layout,
                marker_evidence,
            )

            require_production_release_path_clear(
                operation.path,
            )

        destination = program / operation.path

        _require(
            destination != program
            and destination.is_relative_to(program)
            and destination.resolve() == destination
            and not destination.is_symlink(),
            "Unsafe rollback destination.",
        )

        for parent in destination.parents:

            if parent == program:
                break

            if parent.exists():

                _require(
                    parent.is_dir()
                    and not parent.is_symlink(),
                    "Unsafe rollback parent directory.",
                )

        if destination.exists():

            info = destination.lstat()

            _require(
                stat.S_ISREG(info.st_mode)
                and info.st_nlink == 1,
                "Unsafe rollback destination file.",
            )

        return destination

    for operation in plan.operations:

        validate_destination(operation)

    checkpoint()

    if current.state == "recovery_required":

        current = advance_controlled_recovery(
            reservation,
            current,
            "rollback_started",
            confirmed=True,
        )

    checkpoint()

    try:

        with tempfile.TemporaryDirectory(
            prefix=".controlled-rollback-",
            dir=sandbox,
        ) as staging_directory:

            staging = Path(staging_directory)

            _require(
                staging.stat().st_dev
                == program.stat().st_dev,
                "Rollback requires same filesystem.",
            )

            for operation in plan.operations:

                checkpoint()

                destination = validate_destination(
                    operation
                )

                if operation.action == "keep":

                    continue

                if operation.action == "add":

                    if destination.exists():

                        destination.unlink()

                        _sync_exchange_directory(
                            destination.parent
                        )

                elif operation.action in (
                    "remove",
                    "replace",
                ):

                    staged = staging / "restored"

                    _copy_verified(
                        restored_program / operation.path,
                        staged,
                        operation.previous,
                    )

                    _sync_exchange_file(staged)

                    _sync_exchange_directory(staging)

                    checkpoint()

                    destination = validate_destination(
                        operation
                    )

                    destination.parent.mkdir(
                        parents=True,
                        exist_ok=True,
                    )

                    _require(
                        validate_destination(operation)
                        == destination,
                        "Rollback destination changed.",
                    )

                    os.replace(staged, destination)

                    _sync_exchange_file(destination)

                    _sync_exchange_directory(
                        destination.parent
                    )

                    _sync_exchange_directory(staging)

                else:

                    raise TransactionExchangeError(
                        "Unknown rollback operation."
                    )

            checkpoint()

            _prune_retired_directories(
                program,
                available,
                previous,
            )

            _sync_exchange_directory_tree(program)

            checkpoint()

        _sync_exchange_directory(sandbox)

        if managed:

            _verify_transaction_managed_inventory(
                managed_layout,
                previous,
                marker_evidence,
            )

        else:

            _verify_program_inventory(
                program,
                previous,
            )

        checkpoint()

        final_inventory = (
            verify_restored_backup_manifest(
                program,
                runtime,
                document,
                entry.manifest_sha256,
            )
        )

        _require(
            final_inventory.entries == restored.entries
            and final_inventory.content_hashes_verified is True
            and final_inventory.inventory_revalidated is True,
            "Final rollback inventory mismatch.",
        )

        for root, expected in protected.items():

            _require(
                snapshot(root) == expected,
                "Protected rollback inventory changed.",
            )

        _require(
            verify_marked_recovery_backup(
                control_root,
                transaction_control_root,
                service,
                reservation,
            ) == backup,
            "Original backup changed during rollback.",
        )

        _require(
            verify_marked_restored_backup(
                control_root,
                transaction_control_root,
                service,
                reservation,
                restored_sandbox,
            ) == (backup, restored),
            "Restored backup source changed.",
        )

        _require(
            verify_backup_archive(
                archive_path,
                expected_sha256=entry.sha256,
                expected_manifest_sha256=entry.manifest_sha256,
                include_manifest=True,
            ) == (archive, document),
            "Original archive baseline changed.",
        )

        checkpoint()

        _require(
            verify_restored_backup_manifest(
                program,
                runtime,
                document,
                entry.manifest_sha256,
            ) == final_inventory,
            "Final rollback inventory changed.",
        )

        checkpoint()

        # Terminal transitions deliberately remain disabled.

        return final_inventory, current

    except Exception:

        try:

            checkpoint()

            if current.state == "rollback_started":

                current = advance_controlled_recovery(
                    reservation,
                    current,
                    "recovery_required",
                    confirmed=True,
                )

        except Exception:

            pass

        raise
