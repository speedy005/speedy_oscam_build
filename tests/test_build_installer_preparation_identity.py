import os
import sys
import tempfile
import threading
import unittest

from pathlib import Path

if __name__ == "__main__":
    assert sys.prefix == sys.base_prefix

sys.path.insert(
    0, str(Path(__file__).resolve().parents[1])
)

def audit(event, args):
    if event.startswith((
        "socket.",
        "os.exec",
        "os.spawn",
        "os.posix_spawn",
    )) or event in {
        "subprocess.Popen",
        "os.system",
        "os.fork",
        "os.forkpty",
    }:
        raise RuntimeError(
            "Forbidden operation: " + event
        )

if __name__ == "__main__":
    sys.addaudithook(audit)

from app.core.instance_lock import LOCK_FILENAME

from app.core.process_reservation import (
    reserve_process_start,
    reservation_name,
)

from installer.shared_runtime_reservation import (
    SharedRuntimeReservation,
    SharedRuntimeReservationError,
    shared_runtime_reservation,
    _verify_installer_reservation_identity,
)

class PreparationIdentityTests(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)

        self.root = Path(
            self.temp.name
        ).resolve()

        self.root.chmod(0o700)

        lock = self.root / LOCK_FILENAME
        lock.touch(mode=0o600)

    def verify(self, owner):
        return _verify_installer_reservation_identity(
            owner,
            self.root,
        )

    def test_clean_identity(self):
        with shared_runtime_reservation(
            self.root
        ) as owner:
            self.verify(owner)
            owner.verify(self.root)

    def test_unregistered_identity(self):
        owner = SharedRuntimeReservation()

        with self.assertRaises(
            SharedRuntimeReservationError
        ):
            self.verify(owner)

    def test_expired_identity(self):
        with shared_runtime_reservation(
            self.root
        ) as owner:
            self.verify(owner)

        with self.assertRaises(
            SharedRuntimeReservationError
        ):
            self.verify(owner)

    def test_wrong_root(self):
        with shared_runtime_reservation(
            self.root
        ) as owner:

            with self.assertRaises(
                SharedRuntimeReservationError
            ):
                _verify_installer_reservation_identity(
                    owner,
                    self.root / "foreign",
                )

    def test_foreign_thread(self):
        errors = []

        with shared_runtime_reservation(
            self.root
        ) as owner:

            def worker():
                try:
                    self.verify(owner)
                except Exception as exc:
                    errors.append(exc)

            thread = threading.Thread(
                target=worker
            )

            thread.start()
            thread.join()

            self.assertEqual(len(errors), 1)

            self.assertIsInstance(
                errors[0],
                SharedRuntimeReservationError,
            )

    def test_borrowed_reservation(self):
        with shared_runtime_reservation(
            self.root
        ) as owner:

            with owner.borrow(self.root):

                with self.assertRaises(
                    SharedRuntimeReservationError
                ):
                    self.verify(owner)

    def test_own_journal_identity_only(self):
        with shared_runtime_reservation(
            self.root
        ) as owner:

            record = reserve_process_start(
                self.root,
                "a" * 32,
            )

            path = self.root / reservation_name(
                record.build_id
            )

            original = path.read_bytes()

            try:
                self.verify(owner)

                with self.assertRaises(
                    SharedRuntimeReservationError
                ):
                    owner.verify(self.root)

                self.assertEqual(
                    path.read_bytes(),
                    original,
                )

            finally:
                path.unlink()

            owner.verify(self.root)

    def test_identity_is_not_exclusive_evidence(self):
        with shared_runtime_reservation(
            self.root
        ) as owner:

            paths = []

            try:
                for build_id in (
                    "a" * 32,
                    "b" * 32,
                ):
                    record = reserve_process_start(
                        self.root,
                        build_id,
                    )

                    paths.append(
                        self.root / reservation_name(
                            record.build_id
                        )
                    )

                original = [
                    path.read_bytes()
                    for path in paths
                ]

                self.verify(owner)

                with self.assertRaises(
                    SharedRuntimeReservationError
                ):
                    owner.verify(self.root)

                self.assertEqual(
                    [
                        path.read_bytes()
                        for path in paths
                    ],
                    original,
                )

            finally:
                for path in paths:
                    path.unlink()

            owner.verify(self.root)


if __name__ == "__main__":
    unittest.main(verbosity=2)
