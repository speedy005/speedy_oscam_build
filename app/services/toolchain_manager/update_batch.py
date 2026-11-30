"""Independent batch updates for approved toolchains."""

from pathlib import Path

from . import installer
from .download_catalog import load_download_catalog
from .verified_downloader import select_download
from .operation_scope import toolchain_operation
from .update_guard import validate_batch_approvals
from .update_executor import execute_toolchain_update


class ToolchainBatchError(ValueError):
    """Invalid or unsafe batch update request."""


def execute_batch_updates(
    approvals,
    backup_root,
    *,
    confirmed=False,
    original_contexts=None,
    stop_on_error=True,
    max_total_download_bytes=32 * 1024 * 1024 * 1024,
):
    """Execute approved updates sequentially."""

    if confirmed is not True:
        raise ToolchainBatchError(
            "Explicit batch confirmation required."
        )

    if type(stop_on_error) is not bool:
        raise ToolchainBatchError(
            "Invalid stop_on_error option."
        )

    if (
        type(max_total_download_bytes) is not int
        or max_total_download_bytes <= 0
    ):
        raise ToolchainBatchError(
            "Invalid total download limit."
        )

    approvals = tuple(approvals)

    if not approvals:
        raise ToolchainBatchError(
            "No updates selected."
        )

    root = Path(installer.TOOLCHAIN_DIR)

    with toolchain_operation(root):
        catalog = tuple(load_download_catalog())

        contexts = (
            {} if original_contexts is None
            else original_contexts
        )

        if not isinstance(contexts, dict):
            raise ToolchainBatchError("Invalid original contexts.")

        if not contexts:
            validate_batch_approvals(
                root,
                catalog,
                approvals,
            )

            entries = []

            for approval in approvals:
                if approval.toolchain_id.casefold() == "native":
                    raise ToolchainBatchError(
                        "Native toolchain is protected."
                    )

                entries.append(
                    select_download(
                        approval.toolchain_id,
                        catalog,
                    )
                )

        else:
            from .update_guard import (
                UpdateApproval,
                validate_update_approval,
                validate_original_update_approval,
            )
            from .download_catalog import select_original_download

            entries = []
            seen = set()
            used = set()

            for approval in approvals:
                if not isinstance(approval, UpdateApproval):
                    raise ToolchainBatchError("Invalid approval.")

                tid = approval.toolchain_id
                key = tid.casefold()

                if key == "native" or key in seen:
                    raise ToolchainBatchError(
                        "Invalid or duplicate toolchain."
                    )

                seen.add(key)

                if tid in contexts:
                    source, remote = contexts[tid]

                    if (
                        source.get("toolchain_id") != tid
                        or remote.get("toolchain_id") != tid
                    ):
                        raise ToolchainBatchError(
                            "Original context ID mismatch."
                        )

                    entry = select_original_download(
                        tid,
                        size_bytes=remote.get("size_bytes"),
                        sources=(source,),
                    )

                    validate_original_update_approval(
                        root, source, remote, approval
                    )

                    used.add(tid)

                else:
                    entry = select_download(tid, catalog)

                    validate_update_approval(
                        root, entry, approval
                    )

                entries.append(entry)

            if used != set(contexts):
                raise ToolchainBatchError(
                    "Unused original update context."
                )

        total_bytes = sum(
            entry.size_bytes for entry in entries
        )

        if total_bytes > max_total_download_bytes:
            raise ToolchainBatchError(
                "Batch exceeds total download limit."
            )

        results = []
        stopped = False

        for approval, entry in zip(approvals, entries):
            toolchain_id = approval.toolchain_id

            if stopped:
                results.append({
                    "toolchain_id": toolchain_id,
                    "status": "skipped",
                    "reason": "previous_update_failed",
                })
                continue

            try:
                result = execute_toolchain_update(
                    toolchain_id,
                    approval,
                    backup_root,
                    confirmed=True,
                    max_download_bytes=entry.size_bytes,
                    **(
                        {
                            "original_source": contexts[toolchain_id][0],
                            "original_remote": contexts[toolchain_id][1],
                        }
                        if toolchain_id in contexts
                        else {}
                    ),
                )

                if result.get("updated") is not True:
                    raise ToolchainBatchError(
                        "Update did not confirm success."
                    )

                results.append({
                    "toolchain_id": toolchain_id,
                    "status": "updated",
                    "result": result,
                })

            except Exception as exc:
                results.append({
                    "toolchain_id": toolchain_id,
                    "status": "failed",
                    "error": str(exc),
                    "error_type": type(exc).__name__,
                })

                if stop_on_error:
                    stopped = True

        updated = sum(
            item["status"] == "updated"
            for item in results
        )

        failed = sum(
            item["status"] == "failed"
            for item in results
        )

        skipped = sum(
            item["status"] == "skipped"
            for item in results
        )

        return {
            "successful": failed == 0 and skipped == 0,
            "total": len(approvals),
            "updated": updated,
            "failed": failed,
            "skipped": skipped,
            "planned_download_bytes": total_bytes,
            "stop_on_error": stop_on_error,
            "results": results,
        }
