import os
import sys
import unittest

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from contextlib import ExitStack

assert sys.prefix == sys.base_prefix

sys.path.insert(0, os.getcwd())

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

sys.addaudithook(audit)

from installer import process_release_guard as guard
from app.core import process_recovery as recovery

Error = guard.InstallerProcessReleaseError


class CompletionTests(unittest.TestCase):

    def setUp(self):
        self.preparation = object()
        self.capability = object()
        self.persisted = object()
        self.owner = object()
        self.root = Path("/simulated-runtime")

        self.reservation = SimpleNamespace(
            build_id="a" * 32
        )

        self.completion = SimpleNamespace(
            pid=12345,
            returncode=0,
            status="child_reaped",
        )

        self.entry = recovery.ProcessRecoveryEntry(
            build_id=self.reservation.build_id,
            status="child_reaped",
            pid=self.completion.pid,
            returncode=0,
        )

        self.report = recovery.ProcessRecoveryReport(
            status="children_reaped",
            entries=(self.entry,),
        )

        self.stack = ExitStack()
        self.addCleanup(self.stack.close)

        self.journal = self.stack.enter_context(
            patch.object(
                guard,
                "verify_installer_process_journal",
                return_value=(self.root, self.owner),
            )
        )

        self.release = self.stack.enter_context(
            patch.object(
                guard,
                "verify_installer_release_prerequisites",
                return_value=self.completion,
            )
        )

        self.inspect = self.stack.enter_context(
            patch.object(
                recovery,
                "inspect_process_recovery",
                return_value=self.report,
            )
        )

    def verify(self):
        return guard.verify_exclusive_installer_completion(
            self.preparation,
            self.capability,
            self.reservation,
            self.persisted,
        )

    def test_original_completion(self):
        self.assertIs(
            self.verify(),
            self.completion,
        )
        self.assertEqual(self.inspect.call_count, 2)
        self.assertEqual(self.release.call_count, 3)

        self.release.assert_called_with(
            self.preparation,
            self.capability,
            self.reservation,
            self.persisted,
        )

    def test_foreign_journal(self):
        foreign = replace(
            self.entry,
            build_id="b" * 32,
        )

        self.inspect.return_value = replace(
            self.report,
            entries=(self.entry, foreign),
        )

        with self.assertRaises(Error):
            self.verify()

    def test_missing_journal(self):
        self.inspect.return_value = (
            recovery.ProcessRecoveryReport(
                status="no_evidence"
            )
        )

        with self.assertRaises(Error):
            self.verify()

    def test_invalid_names(self):
        self.inspect.return_value = replace(
            self.report,
            invalid_names=(".speedy-process-invalid",),
        )

        with self.assertRaises(Error):
            self.verify()

    def test_wrong_pid(self):
        self.inspect.return_value = replace(
            self.report,
            entries=(
                replace(self.entry, pid=99999),
            ),
        )

        with self.assertRaises(Error):
            self.verify()

    def test_nonzero_returncode(self):
        self.completion.returncode = 1

        with self.assertRaises(Error):
            self.verify()

    def test_boolean_returncode(self):
        self.completion.returncode = False

        with self.assertRaises(Error):
            self.verify()

    def test_wrong_completion_phase(self):
        self.completion.status = "registered_pending"

        with self.assertRaises(Error):
            self.verify()

    def test_unavailable_inspection(self):
        self.inspect.return_value = (
            recovery.ProcessRecoveryReport(
                status="inspection_unavailable"
            )
        )

        with self.assertRaises(Error):
            self.verify()

    def test_changed_inspection(self):
        self.inspect.side_effect = [
            self.report,
            recovery.ProcessRecoveryReport(
                status="inspection_incomplete"
            ),
        ]

        with self.assertRaises(Error):
            self.verify()

    def test_changed_completion(self):
        self.release.side_effect = [
            self.completion,
            SimpleNamespace(
                pid=99999,
                returncode=0,
                status="child_reaped",
            ),
        ]

        with self.assertRaises(Error):
            self.verify()

    def test_changed_owner(self):
        self.journal.side_effect = [
            (self.root, self.owner),
            (self.root, object()),
        ]

        with self.assertRaises(Error):
            self.verify()

    def test_completion_guard_failure(self):
        self.release.side_effect = Error(
            "Simulated completion guard failure."
        )

        with self.assertRaises(Error):
            self.verify()

        self.inspect.assert_not_called()

    def test_recovery_authorization_rejected(self):
        self.inspect.return_value = replace(
            self.report,
            recovery_allowed=True,
        )

        with self.assertRaises(Error):
            self.verify()


if __name__ == "__main__":
    unittest.main(verbosity=2)
