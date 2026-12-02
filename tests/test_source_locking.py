import subprocess
import sys

import pytest

from app.services.source_manager.locking import (
    SourceLockError,
    managed_checkout_lock,
)


def test_managed_checkout_lock_rejects_second_process(tmp_path):
    source_dir = tmp_path / "managed"

    child_code = """
import sys
from pathlib import Path
from app.services.source_manager.locking import (
    SourceLockError,
    managed_checkout_lock,
)

try:
    with managed_checkout_lock(source_dir=Path(sys.argv[1])):
        print("ACQUIRED")
except SourceLockError:
    print("BUSY")
"""

    def run_child():
        return subprocess.run(
            [sys.executable, "-c", child_code, str(source_dir)],
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
        )

    with managed_checkout_lock(source_dir=source_dir):
        blocked = run_child()
        assert blocked.stdout.strip() == "BUSY"

    released = run_child()
    assert released.stdout.strip() == "ACQUIRED"


def test_managed_checkout_lock_rejects_second_acquisition(tmp_path):
    source_dir = tmp_path / "managed"

    with managed_checkout_lock(source_dir=source_dir):
        with pytest.raises(SourceLockError, match="läuft bereits"):
            with managed_checkout_lock(source_dir=source_dir):
                pass

    with managed_checkout_lock(source_dir=source_dir):
        assert (source_dir / ".checkout.lock").is_file()
