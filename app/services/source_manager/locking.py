"""Process-wide and cross-process coordination for managed checkouts."""

from __future__ import annotations

import fcntl
import os
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from app.core.config import SOURCE_DIR


class SourceLockError(Exception):
    """A managed source checkout lock cannot be acquired."""


@contextmanager
def managed_checkout_lock(
    *,
    source_dir: Path | None = None,
) -> Iterator[None]:
    """Hold a non-blocking, cross-process checkout lock on Linux."""
    if source_dir is None:
        source_dir = SOURCE_DIR

    root = Path(source_dir).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)

    lock_path = root / ".checkout.lock"

    try:
        descriptor = os.open(
            lock_path,
            os.O_CREAT | os.O_RDWR | os.O_CLOEXEC | os.O_NOFOLLOW,
            0o600,
        )
    except OSError as exc:
        raise SourceLockError(
            f"Checkout-Sperrdatei kann nicht geöffnet werden: {exc}"
        ) from exc

    try:
        try:
            fcntl.flock(
                descriptor,
                fcntl.LOCK_EX | fcntl.LOCK_NB,
            )
        except BlockingIOError as exc:
            raise SourceLockError(
                "Ein verwalteter Checkout läuft bereits."
            ) from exc
        except OSError as exc:
            raise SourceLockError(
                f"Checkout-Sperre kann nicht gesetzt werden: {exc}"
            ) from exc

        try:
            yield
        finally:
            fcntl.flock(descriptor, fcntl.LOCK_UN)
    finally:
        os.close(descriptor)
