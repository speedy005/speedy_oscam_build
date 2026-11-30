"""Transactional publication of Speedy005 branding."""

from dataclasses import dataclass
from pathlib import Path
import json
import os
import re
import stat

from .settings import BuildInfoError
from .metadata import validate_text
from .service import (
    prepare_branding,
    C_FILE,
    HTML_FILE,
)
from .backup_storage import (
    save_bundle,
    load_bundle,
    bundle_id,
)

from app.services.patch_manager.transaction import (
    PatchTransactionError,
    _validate_workspace_path,
    stage_patch_workspace,
    validate_staged_workspace,
)
from app.services.patch_manager.workspace_scope import (
    workspace_operation_scope,
    exchange_scoped_workspace,
    WorkspaceExchangePublishedError,
    WorkspaceExchangeUncertainError,
)
from app.services.patch_manager.integrity import (
    snapshot_workspace,
    assert_workspace_unchanged,
    compare_snapshots,
)
from app.services.patch_manager.finalization import (
    _read_source,
    _write_source,
)


STATE_FILE = ".speedy-branding.json"
MAX_STATE_BYTES = 4096


@dataclass(frozen=True)
class BrandingTransactionReport:
    successful: bool
    published: bool
    changed_files: tuple[str, ...]
    backup_id: str | None
    variant: str
    imported_rows: tuple[tuple[str, str], ...]


def _unique_object(pairs):
    result = {}

    for key, value in pairs:
        if key in result:
            raise BuildInfoError("Duplicate state key")

        result[key] = value

    return result


def read_branding_state(workspace):
    path = Path(workspace) / STATE_FILE

    try:
        fd = os.open(
            path,
            os.O_RDONLY
            | os.O_NOFOLLOW
            | os.O_NONBLOCK
            | os.O_CLOEXEC,
        )
    except FileNotFoundError:
        return None

    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())

        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or info.st_size > MAX_STATE_BYTES
        ):
            raise BuildInfoError("Unsafe branding state")

        data = stream.read(MAX_STATE_BYTES + 1)

    if len(data) > MAX_STATE_BYTES:
        raise BuildInfoError("Branding state too large")

    try:
        state = json.loads(
            data.decode("utf-8"),
            object_pairs_hook=_unique_object,
        )
    except (ValueError, UnicodeError) as exc:
        raise BuildInfoError(
            "Invalid branding state"
        ) from exc

    if (
        not isinstance(state, dict)
        or set(state) != {
            "version",
            "source_id",
            "revision",
            "backup_id",
        }
        or type(state["version"]) is not int
        or state["version"] != 1
    ):
        raise BuildInfoError("Invalid state structure")

    for name in ("source_id", "revision"):
        validate_text(state[name], name, 256)

        if not state[name].strip():
            raise BuildInfoError("Invalid state identity")

    if (
        not isinstance(state["backup_id"], str)
        or re.fullmatch(
            r"[0-9a-f]{64}", state["backup_id"]
        ) is None
    ):
        raise BuildInfoError("Invalid state backup ID")

    return state


def _write_state(workspace, state):
    path = Path(workspace) / STATE_FILE

    if path.exists():
        path.unlink()

    if state is None:
        return

    data = json.dumps(
        state,
        sort_keys=True,
        ensure_ascii=True,
    ).encode("utf-8")

    if len(data) > MAX_STATE_BYTES:
        raise BuildInfoError("Branding state too large")

    fd = os.open(
        path,
        os.O_WRONLY
        | os.O_CREAT
        | os.O_EXCL
        | os.O_NOFOLLOW
        | os.O_CLOEXEC,
        0o600,
    )

    with os.fdopen(fd, "wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def _restore_permissions(staged, snapshot):
    files = [
        entry for entry in snapshot.entries
        if entry.kind == "file"
    ]

    directories = sorted(
        (
            entry for entry in snapshot.entries
            if entry.kind == "directory"
        ),
        key=lambda entry: len(
            Path(entry.path).parts
        ),
        reverse=True,
    )

    for entry in files + directories:
        os.chmod(
            staged / entry.path,
            entry.mode,
            follow_symlinks=False,
        )


def apply_branding_transaction(
    workspace,
    backup_dir,
    *,
    source_id,
    revision,
    settings,
    metadata,
    publish=False,
    enable_c=True,
    enable_html=True,
    include_commit=True,
    date_prefix="am ",
    color="#0048ff",
):
    if type(publish) is not bool:
        raise BuildInfoError("Invalid publication option")

    for name, value in (
        ("source_id", source_id),
        ("revision", revision),
    ):
        validate_text(value, name, 256)

        if not value.strip():
            raise BuildInfoError("Invalid source identity")

    root = _validate_workspace_path(Path(workspace))
    backups = _validate_workspace_path(Path(backup_dir))

    if (
        root == backups
        or root.is_relative_to(backups)
        or backups.is_relative_to(root)
    ):
        raise BuildInfoError("Overlapping backup directory")

    published = False
    identifier = None

    try:
        with workspace_operation_scope(root):
            before = snapshot_workspace(root)

            state = read_branding_state(root)
            backup = None

            if state is not None:
                if (
                    state["source_id"] != source_id
                    or state["revision"] != revision
                ):
                    raise BuildInfoError(
                        "Branding state identity mismatch"
                    )

                backup = load_bundle(
                    backups,
                    state["backup_id"],
                    source_id=source_id,
                    revision=revision,
                )

            with stage_patch_workspace(root) as staged:
                current = {}

                for name in (C_FILE, HTML_FILE):
                    path = staged / name

                    if path.exists():
                        current[name] = _read_source(path)

                plan = prepare_branding(
                    current,
                    source_id=source_id,
                    revision=revision,
                    settings=settings,
                    metadata=metadata,
                    backup=backup,
                    enable_c=enable_c,
                    enable_html=enable_html,
                    include_commit=include_commit,
                    date_prefix=date_prefix,
                    color=color,
                )

                new_state = None

                if plan.backup is not None:
                    identifier = bundle_id(plan.backup)

                    new_state = {
                        "version": 1,
                        "source_id": source_id,
                        "revision": revision,
                        "backup_id": identifier,
                    }

                state_changed = state != new_state

                for name in plan.changed_files:
                    _write_source(
                        staged / name,
                        current[name],
                        plan.files[name],
                    )

                if state_changed:
                    _write_state(staged, new_state)

                # Preserve original permissions for existing
                # entries, excluding the managed state file.
                permission_entries = tuple(
                    entry for entry in before.entries
                    if entry.path != STATE_FILE
                )

                from app.services.patch_manager.integrity import (
                    WorkspaceSnapshot,
                )

                _restore_permissions(
                    staged,
                    WorkspaceSnapshot(permission_entries),
                )

                validate_staged_workspace(staged)

                changes = compare_snapshots(
                    before,
                    snapshot_workspace(staged),
                )

                allowed = set(plan.changed_files)

                if state_changed:
                    allowed.add(STATE_FILE)

                actual = {
                    path
                    for paths in changes.values()
                    for path in paths
                }

                if not actual.issubset(allowed):
                    raise BuildInfoError(
                        "Unexpected workspace changes"
                    )

                assert_workspace_unchanged(
                    before,
                    snapshot_workspace(root),
                )

                if publish and actual:
                    if plan.backup is not None:
                        saved = save_bundle(
                            backups,
                            plan.backup,
                        )

                        if saved != identifier:
                            raise BuildInfoError(
                                "Backup ID mismatch"
                            )

                    assert_workspace_unchanged(
                        before,
                        snapshot_workspace(root),
                    )

                    exchange_scoped_workspace(root, staged)
                    published = True

                return BrandingTransactionReport(
                    successful=True,
                    published=published,
                    changed_files=plan.changed_files,
                    backup_id=identifier,
                    variant=plan.variant,
                    imported_rows=plan.imported_rows,
                )

    except WorkspaceExchangePublishedError as exc:
        raise BuildInfoError(
            "Branding published, but exchange reported an error. "
            f"Backup ID: {identifier}"
        ) from exc

    except WorkspaceExchangeUncertainError as exc:
        raise BuildInfoError(
            "Branding workspace state is uncertain. "
            f"Backup ID: {identifier}"
        ) from exc

    except (OSError, PatchTransactionError) as exc:
        if published:
            raise BuildInfoError(
                "Branding published, but cleanup failed"
            ) from exc

        raise BuildInfoError(
            f"Branding transaction failed: {exc}"
        ) from exc
