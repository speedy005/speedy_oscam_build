"""Shared download response types."""

from dataclasses import dataclass
from typing import Callable, Iterable, Mapping


class DownloadTransportError(ValueError):
    """Download transport failed validation."""


# Compatibility name for migrated transport code.
PatchDownloadError = DownloadTransportError


@dataclass(frozen=True)
class DownloadResponse:
    status: int
    headers: Mapping[str, str]
    chunks: Iterable[bytes]
    close: Callable[[], None] | None = None
