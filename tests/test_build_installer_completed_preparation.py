import os
import sys
import unittest

from pathlib import Path
from unittest.mock import Mock, patch
from contextlib import ExitStack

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

from installer import execution_integration as execution
from installer import shared_runtime_reservation as runtime
from installer import process_transaction_binding as binding
from installer import process_release_guard as release

class CompletedPreparationTests(unittest.TestCase):

    def setUp(self):
        self.root = Path("/simulated-runtime")
        self.owner = object()
        self.bootstrap = object()
        self.dependency = object()
        self.snapshot = object()
        self.preparation = object()
        self.capability = object()
        self.journal = object()
        self.persisted = object()
        self.completion = object()

        self.evidence = (
            self.root,
            self.owner,
            self.snapshot,
        )

        stack = ExitStack()
        self.addCleanup(stack.close)

        self.identity = stack.enter_context(
            patch.object(
                runtime,
                "_verify_installer_reservation_identity",
            )
        )

        self.journal_guard = stack.enter_context(
            patch.object(
                binding,
                "verify_installer_process_journal",
                return_value=(self.root, self.owner),
            )
        )

        self.completion_guard = stack.enter_context(
            patch.object(
                release,
                "verify_exclusive_installer_completion",
                return_value=self.completion,
            )
        )

        self.interpreter = stack.enter_context(
            patch.object(
                execution,
                "_verify_live_interpreter_integrity",
            )
        )

        self.snapshots = stack.enter_context(
            patch.object(
                execution,
                "_verify_execution_snapshot_binding",
                return_value=self.snapshot,
            )
        )

    def verify(self):
        return execution \
            ._verify_completed_reserved_execution_binding(
                self.bootstrap,
                self.dependency,
                self.root,
                self.owner,
                self.evidence,
                preparation=self.preparation,
                capability=self.capability,
                process_reservation=self.journal,
                persisted=self.persisted,
            )

    def test_original_binding(self):
        self.assertIs(
            self.verify(),
            self.evidence,
        )

        self.assertEqual(
            self.completion_guard.call_count, 2
        )

        self.assertEqual(
            self.interpreter.call_count, 2
        )

        self.assertEqual(
            self.identity.call_count, 3
        )

        self.snapshots.assert_called_once_with(
            self.bootstrap,
            self.dependency,
            self.snapshot,
        )

    def test_original_completion_arguments(self):
        self.verify()

        for call in self.completion_guard.call_args_list:
            self.assertEqual(
                call.args,
                (
                    self.preparation,
                    self.capability,
                    self.journal,
                    self.persisted,
                ),
            )

    def test_wrong_evidence_root(self):
        self.evidence = (
            Path("/foreign"),
            self.owner,
            self.snapshot,
        )

        with self.assertRaises(
            execution.ExecutionIntegrationError
        ):
            self.verify()

        self.journal_guard.assert_not_called()

    def test_wrong_evidence_owner(self):
        self.evidence = (
            self.root,
            object(),
            self.snapshot,
        )

        with self.assertRaises(
            execution.ExecutionIntegrationError
        ):
            self.verify()

    def test_foreign_journal_root(self):
        self.journal_guard.return_value = (
            Path("/foreign"),
            self.owner,
        )

        with self.assertRaises(
            execution.ExecutionIntegrationError
        ):
            self.verify()

        self.completion_guard.assert_not_called()

    def test_foreign_journal_owner(self):
        self.journal_guard.return_value = (
            self.root,
            object(),
        )

        with self.assertRaises(
            execution.ExecutionIntegrationError
        ):
            self.verify()

    def test_completion_guard_failure(self):
        self.completion_guard.side_effect = (
            RuntimeError("Rejected completion")
        )

        with self.assertRaises(RuntimeError):
            self.verify()

        self.interpreter.assert_not_called()

    def test_changed_completion(self):
        self.completion_guard.side_effect = [
            self.completion,
            object(),
        ]

        with self.assertRaises(
            execution.ExecutionIntegrationError
        ):
            self.verify()

    def test_changed_snapshot(self):
        self.snapshots.return_value = object()

        with self.assertRaises(
            execution.ExecutionIntegrationError
        ):
            self.verify()

    def test_interpreter_failure(self):
        self.interpreter.side_effect = (
            RuntimeError("Interpreter changed")
        )

        with self.assertRaises(RuntimeError):
            self.verify()

        self.snapshots.assert_not_called()

    def test_identity_failure(self):
        self.identity.side_effect = (
            RuntimeError("Identity changed")
        )

        with self.assertRaises(RuntimeError):
            self.verify()

    def test_final_completion_failure(self):
        self.completion_guard.side_effect = [
            self.completion,
            RuntimeError("Foreign journal"),
        ]

        with self.assertRaises(RuntimeError):
            self.verify()

    def test_changed_final_journal_owner(self):
        self.journal_guard.side_effect = [
            (self.root, self.owner),
            (self.root, object()),
        ]

        with self.assertRaises(
            execution.ExecutionIntegrationError
        ):
            self.verify()


if __name__ == "__main__":
    unittest.main(verbosity=2)
