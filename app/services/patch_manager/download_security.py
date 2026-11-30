"""Compatibility interface for shared download security."""

from app.services.download_engine.network import (
    DownloadSecurityError,
    DownloadTarget,
    prepare_download_target,
    validate_public_address,
)

__all__ = [
    "DownloadSecurityError",
    "DownloadTarget",
    "prepare_download_target",
    "validate_public_address",
]
