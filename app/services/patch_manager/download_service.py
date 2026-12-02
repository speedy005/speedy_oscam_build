"""Orchestration of S3-compatible patch downloads."""

from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Callable, Iterable

from .download_config import (
    parse_download_config,
)

from .download_security import (
    DownloadTarget,
    DownloadSecurityError,
)

from .download_transport import (
    DownloadResponse,
    PatchDownloadError,
    download_patch,
)

from .download_storage import (
    PatchStorageError,
    store_downloaded_patch,
)


@dataclass(frozen=True)
class PatchDownloadReport:
    name: str
    index: int
    status: str
    size_bytes: int = 0
    sha256: str | None = None
    replaced: bool = False
    placeholder: bool = False
    redirect_count: int = 0
    binary_section_count: int = 0
    normalization_count: int = 0
    error: str | None = None


@dataclass(frozen=True)
class DownloadBatchReport:
    entries: tuple[PatchDownloadReport, ...]

    @property
    def total(self) -> int:
        return len(self.entries)

    @property
    def succeeded(self) -> int:
        return sum(
            entry.status == "success"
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

    @property
    def successful(self) -> bool:
        return self.failed == 0

    def to_dict(self) -> dict[str, object]:
        """Return a JSON-compatible batch report."""

        return {
            "total": self.total,
            "succeeded": self.succeeded,
            "failed": self.failed,
            "skipped": self.skipped,
            "successful": self.successful,
            "entries": [
                asdict(entry)
                for entry in self.entries
            ],
        }


def download_configured_patches(
    config_text: str,
    patch_dir: Path,
    *,
    resolver: Callable[
        [str, int], Iterable[str]
    ],
    transport: Callable[
        [DownloadTarget], DownloadResponse
    ],
    allow_http: bool = False,
    stop_on_error: bool = False,
) -> DownloadBatchReport:
    """Download and store patches in Nitro configuration order."""

    entries = parse_download_config(config_text)

    reports = []
    stopped = False

    for entry in entries:
        if stopped:
            reports.append(
                PatchDownloadReport(
                    name=entry.name,
                    index=entry.index,
                    status="skipped",
                    error="Previous download failed.",
                )
            )
            continue

        try:
            result = download_patch(
                entry.url,
                resolver=resolver,
                transport=transport,
                allow_http=allow_http,
            )

            stored = store_downloaded_patch(
                patch_dir,
                entry.name,
                result,
            )

            reports.append(
                PatchDownloadReport(
                    name=entry.name,
                    index=entry.index,
                    status="success",
                    size_bytes=stored.size_bytes,
                    sha256=stored.sha256,
                    replaced=stored.replaced,
                    placeholder=stored.placeholder,
                    redirect_count=result.redirect_count,
                    binary_section_count=(
                        stored.binary_section_count
                    ),
                    normalization_count=(
                        stored.normalization_count
                    ),
                )
            )

        except (
            DownloadSecurityError,
            PatchDownloadError,
            PatchStorageError,
        ) as exc:
            reports.append(
                PatchDownloadReport(
                    name=entry.name,
                    index=entry.index,
                    status="failed",
                    error=str(exc),
                )
            )

            if stop_on_error:
                stopped = True

    return DownloadBatchReport(
        entries=tuple(reports)
    )
