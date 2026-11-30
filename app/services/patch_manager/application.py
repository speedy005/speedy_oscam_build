"""Sequential patch application in isolated workspaces."""

from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Callable, Iterable
import subprocess
import re

from .backup import snapshot_digest

from .service import (
    PatchInfo,
    PatchExecutionPlan,
    PatchManagerError,
    prepare_patch,
    describe_patch_plan,
)

from .transaction import (
    PatchTransactionError,
    stage_patch_workspace,
    validate_staged_workspace,
)


from .integrity import (
    snapshot_workspace,
    assert_workspace_unchanged,
)


from .workspace_lock import lock_workspace
from .workspace_exchange import exchange_workspaces
from .marker import AppliedPatch, read_patch_marker
from .finalization import finalize_staged_patches


def _verify_staged_backup_snapshot(original, staged):
    """Verify copied contents and safe staging permissions."""

    expected = {
        entry.path: entry
        for entry in original.entries
    }

    actual = {
        entry.path: entry
        for entry in staged.entries
    }

    error = (
        "Staged workspace does not match "
        "its verified backup."
    )

    if expected.keys() != actual.keys():
        raise PatchTransactionError(error)

    for path, before in expected.items():
        after = actual[path]

        if (
            before.kind != after.kind
            or before.size != after.size
            or before.sha256 != after.sha256
        ):
            raise PatchTransactionError(error)

        if before.kind == "file":
            expected_mode = (
                0o600 | (before.mode & 0o111)
            )

            if after.mode != expected_mode:
                raise PatchTransactionError(error)

        elif before.kind == "directory":
            if after.mode & 0o7000:
                raise PatchTransactionError(error)

        else:
            raise PatchTransactionError(error)


DEFAULT_TIMEOUT = 30.0
MAX_OUTPUT_CHARS = 16384


@dataclass(frozen=True)
class PatchProcessResult:
    returncode: int
    stdout: bytes = b""
    stderr: bytes = b""


@dataclass(frozen=True)
class PatchApplicationEntry:
    name: str
    status: str
    phase: str
    plan: dict[str, object] | None = None
    stdout: str = ""
    stderr: str = ""
    error: str | None = None


@dataclass(frozen=True)
class PatchApplicationReport:
    entries: tuple[PatchApplicationEntry, ...]
    successful: bool
    rolled_back: bool
    published: bool = False
    publication_error: str | None = None
    finalization_error: str | None = None
    finalized: bool = False
    webif_enabled: bool = False
    webif_changed: bool = False

    @property
    def applied(self) -> int:
        return sum(
            entry.status == "applied"
            for entry in self.entries
        )

    @property
    def failed(self) -> int:
        return sum(
            entry.status == "failed"
            for entry in self.entries
        )

    @property
    def skipped(self) -> int:
        return sum(
            entry.status == "skipped"
            for entry in self.entries
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "successful": self.successful,
            "rolled_back": self.rolled_back,
            "published": self.published,
            "publication_error": self.publication_error,
            "finalization_error": self.finalization_error,
            "finalized": self.finalized,
            "webif_enabled": self.webif_enabled,
            "webif_changed": self.webif_changed,
            "applied": self.applied,
            "failed": self.failed,
            "skipped": self.skipped,
            "entries": [
                asdict(entry)
                for entry in self.entries
            ],
        }


PatchRunner = Callable[
    [PatchExecutionPlan, bool, float],
    PatchProcessResult,
]


def _output_text(data: bytes) -> str:
    return data[:MAX_OUTPUT_CHARS].decode(
        "utf-8", errors="replace"
    )


def apply_patch_sequence(
    workspace: Path,
    patches: Iterable[PatchInfo],
    *,
    runner: PatchRunner,
    timeout_seconds: float = DEFAULT_TIMEOUT,
    publish: bool = False,
    webif: bool = False,
    expected_snapshot_sha256: str | None = None,
) -> PatchApplicationReport:
    """Apply patches to a staged copy.

    Publish only after successful validation and
    an unchanged original workspace.
    """

    if expected_snapshot_sha256 is not None and (
        not isinstance(expected_snapshot_sha256, str)
        or re.fullmatch(
            r"[0-9a-f]{64}", expected_snapshot_sha256
        ) is None
    ):
        raise PatchTransactionError(
            "Invalid expected workspace checksum."
        )

    if type(webif) is not bool:
        raise PatchManagerError(
            "Invalid WebIf option."
        )

    if type(publish) is not bool:
        raise PatchManagerError(
            "Invalid publication flag."
        )

    if (
        isinstance(timeout_seconds, bool)
        or not isinstance(
            timeout_seconds, (int, float)
        )
        or not 0 < timeout_seconds <= 600
    ):
        raise PatchManagerError(
            "Invalid patch execution timeout."
        )

    selected = tuple(patches)

    names = [
        patch.name.casefold()
        for patch in selected
    ]

    if len(names) != len(set(names)):
        raise PatchManagerError(
            "Duplicate selected patch."
        )

    if not selected:
        return PatchApplicationReport(
            entries=(),
            successful=True,
            rolled_back=False,
        )

    reports = []
    stopped = False
    published = False
    publication_error = None
    finalization_error = None
    finalized = False
    webif_changed = False
    applied_patches = []

    with lock_workspace(workspace) as original:
        if read_patch_marker(original) is not None:
            raise PatchTransactionError(
                "Workspace is already patched. Restore required."
            )

        original_snapshot = snapshot_workspace(
            original
        )

        if expected_snapshot_sha256 is not None:
            if snapshot_digest(original_snapshot) != expected_snapshot_sha256:
                raise PatchTransactionError(
                    "Workspace no longer matches its verified backup."
                )

        with stage_patch_workspace(original) as staged:
            if expected_snapshot_sha256 is not None:
                _verify_staged_backup_snapshot(
                    original_snapshot,
                    snapshot_workspace(staged),
                )

            for patch in selected:

                if stopped:
                    reports.append(
                        PatchApplicationEntry(
                            name=patch.name,
                            status="skipped",
                            phase="not_started",
                            error="Previous patch failed.",
                        )
                    )
                    continue

                phase = "prepare"
                metadata = None
                stdout = ""
                stderr = ""

                try:
                    plan = prepare_patch(
                        patch, staged
                    )

                    metadata = describe_patch_plan(
                        plan
                    )

                    applied_patch = AppliedPatch(
                        plan.name,
                        plan.original_sha256,
                    )

                    phase = "check"

                    before_check = snapshot_workspace(
                        staged
                    )

                    checked = runner(
                        plan, True, timeout_seconds
                    )

                    stdout = _output_text(
                        checked.stdout
                    )

                    stderr = _output_text(
                        checked.stderr
                    )

                    if checked.returncode != 0:
                        raise PatchManagerError(
                            "Patch dry-run rejected."
                        )

                    validate_staged_workspace(
                        staged
                    )

                    after_check = snapshot_workspace(
                        staged
                    )

                    assert_workspace_unchanged(
                        before_check,
                        after_check,
                    )

                    phase = "apply"

                    applied = runner(
                        plan, False, timeout_seconds
                    )

                    stdout = _output_text(
                        applied.stdout
                    )

                    stderr = _output_text(
                        applied.stderr
                    )

                    if applied.returncode != 0:
                        raise PatchManagerError(
                            "Patch application failed."
                        )

                    phase = "validate"

                    validate_staged_workspace(
                        staged
                    )

                    applied_patches.append(applied_patch)

                    reports.append(
                        PatchApplicationEntry(
                            name=patch.name,
                            status="applied",
                            phase="complete",
                            plan=metadata,
                            stdout=stdout,
                            stderr=stderr,
                        )
                    )

                except (
                    PatchManagerError,
                    PatchTransactionError,
                    OSError,
                    subprocess.TimeoutExpired,
                ) as exc:
                    reports.append(
                        PatchApplicationEntry(
                            name=patch.name,
                            status="failed",
                            phase=phase,
                            plan=metadata,
                            stdout=stdout,
                            stderr=stderr,
                            error=str(exc)[:MAX_OUTPUT_CHARS],
                        )
                    )

                    stopped = True

            if not stopped:
                try:
                    finalization = finalize_staged_patches(
                        staged,
                        tuple(applied_patches),
                        webif=webif,
                    )

                    finalized = True
                    webif_changed = finalization.webif_changed

                except (
                    PatchTransactionError,
                    OSError,
                ) as exc:
                    stopped = True
                    finalization_error = str(exc)[
                        :MAX_OUTPUT_CHARS
                    ]

            if not stopped and publish:
                try:
                    validate_staged_workspace(
                        staged
                    )

                    current_snapshot = snapshot_workspace(
                        original
                    )

                    assert_workspace_unchanged(
                        original_snapshot,
                        current_snapshot,
                    )

                    exchange_workspaces(
                        original,
                        staged,
                    )

                    published = True

                except (
                    PatchTransactionError,
                    OSError,
                ) as exc:
                    stopped = True
                    publication_error = str(exc)[
                        :MAX_OUTPUT_CHARS
                    ]

    return PatchApplicationReport(
        entries=tuple(reports),
        successful=not stopped,
        rolled_back=stopped,
        published=published,
        publication_error=publication_error,
        finalization_error=finalization_error,
        finalized=finalized,
        webif_enabled=webif,
        webif_changed=webif_changed,
    )
