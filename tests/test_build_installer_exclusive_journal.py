"""Independent installer journal regression tests.

Uses only Python standard-library test facilities.
Run as a standalone script with isolated system Python.
No actual installer processes are started.
"""

import os
import sys
import json
import tempfile
import threading
import unittest

from pathlib import Path
from contextlib import contextmanager
from dataclasses import replace
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor

if __name__ == "__main__":
    assert sys.prefix == sys.base_prefix
    sys.path.insert(
        0, str(Path(__file__).resolve().parents[1])
    )

    def audit_guard(event, args):
        if (
            event.startswith("socket.")
            or event.startswith("os.exec")
            or event.startswith("os.spawn")
            or event.startswith("os.posix_spawn")
            or event in {
                "subprocess.Popen",
                "os.system",
                "os.fork",
                "os.forkpty",
            }
        ):
            raise RuntimeError(
                "Forbidden operation: " + event
            )

    sys.addaudithook(audit_guard)

from app.core.instance_lock import LOCK_FILENAME

from app.core import process_recovery

from app.core.process_reservation import (
    reserve_process_start,
    reservation_name,
    load_reservation,
)

from installer import transaction_integration as transaction
from installer import process_transaction_binding as binding

from installer.shared_runtime_reservation import (
    shared_runtime_reservation,
    SharedRuntimeReservationError,
)

BindingError = binding.InstallerProcessBindingError


class JournalTests(unittest.TestCase):

    @contextmanager
    def active(self):
        with tempfile.TemporaryDirectory(
            prefix="speedy-journal-test-"
        ) as directory:

            root = Path(directory).resolve()

            lock = root / LOCK_FILENAME
            lock.touch(mode=0o600)
            lock.chmod(0o600)

            preparation = object()
            key = id(preparation)

            with shared_runtime_reservation(root) as owner:

                def verify(candidate):
                    self.assertIs(candidate, preparation)
                    owner.verify(root)
                    return preparation

                def reservation(candidate):
                    verify(candidate)
                    return root, owner

                entry = (
                    preparation,
                    (os.getpid(), threading.get_ident()),
                    lambda: verify(preparation),
                    lambda: (root, owner),
                )

                with (
                    patch.dict(
                        transaction._LIVE_PREPARATIONS,
                        {key: entry},
                    ),
                    patch.object(
                        transaction,
                        "verify_live_preparation",
                        verify,
                    ),
                    patch.object(
                        transaction,
                        "_require_live_runtime_reservation",
                        reservation,
                    ),
                ):
                    before = set(root.iterdir())

                    try:
                        yield root, owner, preparation
                    finally:
                        self.assertNotIn(
                            key, binding._bindings
                        )

                        self.assertFalse(
                            binding._journal_bindings
                        )

                        # Nur synthetische Testjournale.
                        for path in set(root.iterdir()) - before:
                            self.assertEqual(path.parent, root)
                            self.assertTrue(path.is_file())
                            self.assertFalse(path.is_symlink())
                            path.unlink()

                        owner.verify(root)

    @contextmanager
    def journal(self):
        with self.active() as state:
            root, owner, preparation = state

            with self.assertRaises(
                SharedRuntimeReservationError
            ):
                with binding.bind_installer_process_transaction(
                    preparation
                ) as capability:

                    record = (
                        binding.reserve_installer_process_journal(
                            preparation,
                            capability,
                            "a" * 32,
                        )
                    )

                    path = root / reservation_name(
                        record.build_id
                    )

                    yield (
                        root,
                        owner,
                        preparation,
                        capability,
                        record,
                        path,
                    )

            # Offene Journale duerfen nicht
            # automatisch entfernt werden.
            self.assertTrue(path.is_file())

    def test_original_journal(self):
        with self.journal() as state:
            root, owner, prep, cap, record, path = state

            before = path.read_bytes()

            self.assertEqual(
                binding.verify_installer_process_journal(
                    prep, cap, record
                ),
                (root, owner),
            )

            self.assertEqual(
                load_reservation(root, record.build_id),
                record,
            )

            self.assertEqual(path.read_bytes(), before)

    def test_normal_verification_stays_blocked(self):
        with self.journal() as state:
            root, owner, prep, cap, record, path = state

            with self.assertRaises(
                SharedRuntimeReservationError
            ):
                owner.verify(root)

            self.assertEqual(
                binding.verify_installer_process_journal(
                    prep, cap, record
                ),
                (root, owner),
            )

    def test_copied_reservation_rejected(self):
        with self.journal() as state:
            root, owner, prep, cap, record, path = state

            candidate = replace(record)

            self.assertEqual(candidate, record)
            self.assertIsNot(candidate, record)

            with self.assertRaises(BindingError):
                binding.verify_installer_process_journal(
                    prep, cap, candidate
                )

    def test_foreign_token_rejected(self):
        with self.journal() as state:
            root, owner, prep, cap, record, path = state

            token = (
                "b" * 64
                if record.token != "b" * 64
                else "c" * 64
            )

            candidate = replace(record, token=token)

            with self.assertRaises(BindingError):
                binding.verify_installer_process_journal(
                    prep, cap, candidate
                )

    def test_foreign_capability_rejected(self):
        with self.journal() as state:
            root, owner, prep, cap, record, path = state

            foreign = binding.InstallerProcessBinding()

            with self.assertRaises(BindingError):
                binding.verify_installer_process_journal(
                    prep, foreign, record
                )

    def test_foreign_preparation_rejected(self):
        with self.journal() as state:
            root, owner, prep, cap, record, path = state

            with self.assertRaises(BindingError):
                binding.verify_installer_process_journal(
                    object(), cap, record
                )

    def test_duplicate_reservation_rejected(self):
        with self.journal() as state:
            root, owner, prep, cap, record, path = state

            before = {
                p.name: p.read_bytes()
                for p in root.iterdir()
            }

            for build_id in ("a" * 32, "b" * 32):
                with self.subTest(build_id=build_id):
                    with self.assertRaises(BindingError):
                        binding.reserve_installer_process_journal(
                            prep, cap, build_id
                        )

            self.assertEqual(
                {
                    p.name: p.read_bytes()
                    for p in root.iterdir()
                },
                before,
            )

    def test_modified_disk_journal_rejected(self):
        with self.journal() as state:
            root, owner, prep, cap, record, path = state

            original = path.read_bytes()

            for field in ("token", "owner_pid"):
                with self.subTest(field=field):
                    changed = json.loads(original)

                    if field == "token":
                        changed[field] = (
                            "b" * 64
                            if record.token != "b" * 64
                            else "c" * 64
                        )
                    else:
                        changed[field] += 1

                    path.write_text(
                        json.dumps(changed) + "\n"
                    )

                    modified = path.read_bytes()

                    try:
                        with self.assertRaises(BindingError):
                            binding.verify_installer_process_journal(
                                prep, cap, record
                            )

                        self.assertEqual(
                            path.read_bytes(), modified
                        )
                    finally:
                        path.write_bytes(original)

    def test_missing_journal_rejected(self):
        with self.journal() as state:
            root, owner, prep, cap, record, path = state

            original = path.read_bytes()
            path.unlink()

            try:
                with self.assertRaises(BindingError):
                    binding.verify_installer_process_journal(
                        prep, cap, record
                    )

                self.assertFalse(path.exists())
            finally:
                path.write_bytes(original)
                path.chmod(0o600)

    def test_foreign_thread_rejected(self):
        with self.journal() as state:
            root, owner, prep, cap, record, path = state

            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(
                    binding.verify_installer_process_journal,
                    prep, cap, record,
                )

                with self.assertRaises(BindingError):
                    future.result(timeout=5)

    def test_expired_binding_rejected(self):
        with self.journal() as state:
            root, owner, prep, cap, record, path = state

        with self.assertRaises(BindingError):
            binding.verify_installer_process_journal(
                prep, cap, record
            )

    def test_read_failure_preserves_journal(self):
        from app.core import process_reservation

        with self.journal() as state:
            root, owner, prep, cap, record, path = state

            before = path.read_bytes()

            with patch.object(
                process_reservation,
                "load_reservation",
                side_effect=OSError("Simulated read failure"),
            ):
                with self.assertRaises(OSError):
                    binding.verify_installer_process_journal(
                        prep, cap, record
                    )

            self.assertEqual(path.read_bytes(), before)

            self.assertEqual(
                binding.verify_installer_process_journal(
                    prep, cap, record
                ),
                (root, owner),
            )

class ExclusiveJournalTests(JournalTests):

    def verify(self, prep, cap, record):
        return binding.verify_exclusive_installer_process_journal(
            prep, cap, record
        )

    def snapshot(self, root):
        return {
            p.name: p.read_bytes()
            for p in root.iterdir()
        }

    def test_exclusive_original_accepted(self):
        with self.journal() as state:
            root, owner, prep, cap, record, path = state

            before = self.snapshot(root)

            self.assertEqual(
                self.verify(prep, cap, record),
                (root, owner),
            )

            self.assertEqual(
                self.snapshot(root), before
            )

    def test_exclusive_foreign_rejected(self):
        with self.journal() as state:
            root, owner, prep, cap, record, path = state

            reserve_process_start(root, "b" * 32)

            before = self.snapshot(root)

            with self.assertRaises(BindingError):
                self.verify(prep, cap, record)

            self.assertEqual(
                self.snapshot(root), before
            )

    def test_exclusive_corrupted_foreign_rejected(self):
        with self.journal() as state:
            root, owner, prep, cap, record, path = state

            foreign = reserve_process_start(
                root, "b" * 32
            )

            foreign_path = root / reservation_name(
                foreign.build_id
            )

            foreign_path.write_bytes(b"INVALID\n")

            before = self.snapshot(root)

            with self.assertRaises(BindingError):
                self.verify(prep, cap, record)

            self.assertEqual(
                self.snapshot(root), before
            )

    def test_exclusive_invalid_name_rejected(self):
        with self.journal() as state:
            root, owner, prep, cap, record, path = state

            invalid = root / ".speedy-process-invalid.json"
            invalid.write_bytes(b"INVALID\n")
            invalid.chmod(0o600)

            before = self.snapshot(root)

            with self.assertRaises(BindingError):
                self.verify(prep, cap, record)

            self.assertEqual(
                self.snapshot(root), before
            )

    def test_exclusive_missing_journal_rejected(self):
        with self.journal() as state:
            root, owner, prep, cap, record, path = state

            original = path.read_bytes()
            path.unlink()

            try:
                with self.assertRaises(BindingError):
                    self.verify(prep, cap, record)

                self.assertFalse(path.exists())
            finally:
                path.write_bytes(original)
                path.chmod(0o600)

    def test_exclusive_copied_record_rejected(self):
        with self.journal() as state:
            root, owner, prep, cap, record, path = state

            with self.assertRaises(BindingError):
                self.verify(prep, cap, replace(record))

    def test_exclusive_unavailable_inspection(self):
        with self.journal() as state:
            root, owner, prep, cap, record, path = state

            report = process_recovery.ProcessRecoveryReport(
                status="inspection_unavailable"
            )

            with patch.object(
                process_recovery,
                "inspect_process_recovery",
                return_value=report,
            ):
                with self.assertRaises(BindingError):
                    self.verify(prep, cap, record)

    def test_exclusive_changed_inspection(self):
        with self.journal() as state:
            root, owner, prep, cap, record, path = state

            original = (
                process_recovery.inspect_process_recovery(root)
            )

            changed = replace(
                original,
                status="inspection_incomplete",
            )

            with patch.object(
                process_recovery,
                "inspect_process_recovery",
                side_effect=[original, changed],
            ):
                with self.assertRaises(BindingError):
                    self.verify(prep, cap, record)

    def test_exclusive_wrong_phase_rejected(self):
        with self.journal() as state:
            root, owner, prep, cap, record, path = state

            original = (
                process_recovery.inspect_process_recovery(root)
            )

            changed = replace(
                original,
                entries=(
                    replace(
                        original.entries[0],
                        status="registered_pending",
                    ),
                ),
            )

            with patch.object(
                process_recovery,
                "inspect_process_recovery",
                return_value=changed,
            ):
                with self.assertRaises(BindingError):
                    self.verify(prep, cap, record)

    def test_exclusive_normal_guard_preserved(self):
        with self.journal() as state:
            root, owner, prep, cap, record, path = state

            self.assertEqual(
                self.verify(prep, cap, record),
                (root, owner),
            )

            with self.assertRaises(
                SharedRuntimeReservationError
            ):
                owner.verify(root)

if __name__ == "__main__":
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(
        ExclusiveJournalTests
    )

    result = unittest.TextTestRunner(
        verbosity=2
    ).run(suite)

    raise SystemExit(
        0 if result.wasSuccessful() else 1
    )
