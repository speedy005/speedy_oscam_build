"""Independent toolchain update approval validation."""

import hashlib
import json

from dataclasses import asdict, dataclass

from .download_catalog import ToolchainDownload
from .installed_versions import inspect_installed_version
from .update_planner import plan_update, UpdateStatus


class UpdateApprovalError(ValueError):
    pass


@dataclass(frozen=True)
class UpdateApproval:
    toolchain_id: str
    fingerprint: str


def fingerprint(installed, available, plan):
    payload = {
        "installation": asdict(installed),
        "download": asdict(available),
        "plan": plan.to_dict(),
    }

    encoded = json.dumps(
        payload,
        sort_keys=True,
        ensure_ascii=True,
        separators=(",", ":"),
    ).encode("utf-8")

    return hashlib.sha256(encoded).hexdigest()


def create_update_approval(root, available):
    if not isinstance(available, ToolchainDownload):
        raise UpdateApprovalError("Invalid download record.")

    installed = inspect_installed_version(
        root, available.toolchain_id
    )

    plan = plan_update(installed, available)

    if plan.status != UpdateStatus.UPDATE_AVAILABLE:
        raise UpdateApprovalError(
            f"Update not permitted: {plan.status.value}"
        )

    return UpdateApproval(
        toolchain_id=available.toolchain_id,
        fingerprint=fingerprint(
            installed, available, plan
        ),
    )


def validate_update_approval(root, available, approval):
    if not isinstance(approval, UpdateApproval):
        raise UpdateApprovalError("Invalid update approval.")

    if not isinstance(available, ToolchainDownload):
        raise UpdateApprovalError("Invalid download record.")

    if approval.toolchain_id != available.toolchain_id:
        raise UpdateApprovalError("Toolchain ID mismatch.")

    current = create_update_approval(root, available)

    if current != approval:
        raise UpdateApprovalError(
            "Update preview changed. New approval required."
        )

    return current


def validate_batch_approvals(root, catalog, approvals):
    downloads = {}

    for entry in catalog:
        if not isinstance(entry, ToolchainDownload):
            raise UpdateApprovalError("Invalid download record.")

        key = entry.toolchain_id.casefold()

        if key in downloads:
            raise UpdateApprovalError("Duplicate download record.")

        downloads[key] = entry

    validated = []
    seen = set()

    for approval in approvals:
        if not isinstance(approval, UpdateApproval):
            raise UpdateApprovalError("Invalid update approval.")

        key = approval.toolchain_id.casefold()

        if key in seen:
            raise UpdateApprovalError("Duplicate update approval.")

        seen.add(key)

        entry = downloads.get(key)

        if entry is None:
            raise UpdateApprovalError("Download no longer available.")

        validated.append(
            validate_update_approval(root, entry, approval)
        )

    return tuple(validated)


def create_original_update_approval(root, source, remote):
    """Bind an original-package update to its current evidence."""

    from pathlib import Path

    from .download_catalog import (
        load_download_catalog,
        load_toolchain_sources,
        select_original_download,
    )

    from .installation_metadata import (
        read_original_metadata,
    )

    from .update_planner import compare_original_package

    if not isinstance(source, dict):
        raise UpdateApprovalError("Invalid original source.")

    if not isinstance(remote, dict):
        raise UpdateApprovalError("Invalid remote metadata.")

    toolchain_id = source.get("toolchain_id")

    entry = select_original_download(
        toolchain_id,
        size_bytes=remote.get("size_bytes"),
        sources=(source,),
    )

    if remote.get("toolchain_id") != toolchain_id:
        raise UpdateApprovalError("Remote toolchain ID mismatch.")

    matches = [
        item for item in load_toolchain_sources()
        if item["toolchain_id"] == toolchain_id
    ]

    if len(matches) != 1 or matches[0] != source:
        raise UpdateApprovalError("Original source changed.")

    if any(
        item.toolchain_id.casefold() == toolchain_id.casefold()
        for item in load_download_catalog()
    ):
        raise UpdateApprovalError(
            "SHA256 catalog takes precedence."
        )

    installed = read_original_metadata(
        Path(root) / toolchain_id,
        expected_id=toolchain_id,
    )

    if installed is None:
        raise UpdateApprovalError(
            "Original installation metadata missing."
        )

    plan = compare_original_package(
        installed,
        source,
        remote,
    )

    if (
        plan["status"] != "original_update_available"
        or plan["actionable"] is not True
        or plan["checksum_changed"] is not True
    ):
        raise UpdateApprovalError(
            "Original package update not permitted."
        )

    payload = {
        "approval_type": "original_md5",
        "installation": installed,
        "download": asdict(entry),
        "remote": remote,
        "plan": plan,
    }

    encoded = json.dumps(
        payload,
        sort_keys=True,
        ensure_ascii=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")

    return UpdateApproval(
        toolchain_id=toolchain_id,
        fingerprint=hashlib.sha256(encoded).hexdigest(),
    )


def validate_original_update_approval(
    root, source, remote, approval
):
    """Reject stale or mismatched original-package approvals."""

    if not isinstance(approval, UpdateApproval):
        raise UpdateApprovalError("Invalid update approval.")

    current = create_original_update_approval(
        root,
        source,
        remote,
    )

    if current != approval:
        raise UpdateApprovalError(
            "Original update preview changed. "
            "New approval required."
        )

    return current
