import os
import sys
import tempfile
import unittest

from pathlib import Path
from contextlib import ExitStack, contextmanager, nullcontext
from types import SimpleNamespace
from unittest.mock import Mock, patch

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

from installer import transaction_integration as tx
from installer import execution_integration as execution
from installer import shared_runtime_reservation as runtime

Error = tx.TransactionIntegrationError


class LifecycleTests(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)

        self.root = Path(self.temp.name).resolve()

        self.paths = tuple(
            self.root / name
            for name in (
                "program",
                "bootstrap-source",
                "dependency-source",
                "transaction-control",
                "bootstrap-control",
                "dependency-control",
            )
        )

        self.runtime_root = self.root / "runtime"

        self.owner = object()

        self.bootstrap = SimpleNamespace(
            root=self.root / "private-bootstrap",
        )

        self.dependencies = SimpleNamespace(
            root=self.root / "private-dependencies",
        )

        self.preflight = SimpleNamespace(
            program_root=self.paths[0],
            shared_environment_verified=True,
            dependency_snapshot_verified=True,
            combined_destinations_verified=True,
            combined_entry_points_verified=True,
            bootstrap_authorized=False,
            installation_authorized=False,
            network_authorized=False,
            execution_performed=False,
        )

        self.transaction = Mock()

        self.transaction.state = SimpleNamespace(
            state="preflight_verified",
        )

        self.binding = (
            self.runtime_root,
            self.owner,
            object(),
        )

        self.capability = object()
        self.journal = object()
        self.persisted = object()

        self.stack = ExitStack()
        self.addCleanup(self.stack.close)

        self.install_patch(
            runtime,
            "shared_runtime_reservation",
            side_effect=lambda *a, **k:
                nullcontext(self.owner),
        )

        self.install_patch(
            tx,
            "preparation_transaction",
            side_effect=lambda *a, **k:
                nullcontext(self.transaction),
        )

        self.install_patch(
            tx,
            "prepare_bootstrap_session",
            side_effect=lambda *a, **k:
                nullcontext(self.bootstrap),
        )

        self.install_patch(
            tx,
            "prepare_installation_session",
            side_effect=lambda *a, **k:
                nullcontext(self.dependencies),
        )

        self.install_patch(
            tx,
            "verify_installation_preflight",
            return_value=self.preflight,
        )

        self.stack.enter_context(
            patch.object(
                tx,
                "InstallationPreflight",
                SimpleNamespace,
            )
        )

        self.install_patch(
            execution,
            "_capture_reserved_execution_binding",
            return_value=self.binding,
        )

        self.normal = self.install_patch(
            execution,
            "_verify_reserved_execution_binding",
            return_value=self.binding,
        )

        self.completed = self.install_patch(
            execution,
            "_verify_completed_reserved_execution_binding",
            return_value=self.binding,
        )

        for name in (
            "_verify_execution_runtime_reservation",
            "_require_execution_attempt_complete",
            "_discard_live_execution_result",
            "_discard_live_execution_attempt",
        ):
            self.install_patch(execution, name)

        self.assert_empty()

    def install_patch(self, module, name, **kwargs):
        return self.stack.enter_context(
            patch.object(module, name, **kwargs)
        )

    def context(self, protected=True):
        return tx.prepare_verified_transaction(
            *self.paths,
            b"SIMULATED_LOCK_DOCUMENT",
            runtime_root=(
                self.runtime_root
                if protected else None
            ),
        )

    def verify(self, preparation):
        return tx.verify_live_completed_preparation(
            preparation,
            self.capability,
            self.journal,
            self.persisted,
        )

    def assert_empty(self):
        self.assertFalse(tx._LIVE_PREPARATIONS)
        self.assertFalse(tx._LIVE_COMPLETION_VERIFIERS)
        self.assertFalse(tx._LIVE_STATE_ADVANCERS)

    def test_registration_lifecycle(self):
        with self.context() as preparation:
            key = id(preparation)

            entry = tx._LIVE_PREPARATIONS[key]

            completion_entry = (
                tx._LIVE_COMPLETION_VERIFIERS[key]
            )

            self.assertIs(entry[0], preparation)
            self.assertIs(completion_entry[0], entry)
            self.assertTrue(callable(completion_entry[1]))

        self.assert_empty()

    def test_original_completion_arguments(self):
        with self.context() as preparation:
            self.assertIs(
                self.verify(preparation),
                preparation,
            )

            self.completed.assert_called_once_with(
                self.bootstrap,
                self.dependencies,
                self.runtime_root,
                self.owner,
                self.binding,
                preparation=preparation,
                capability=self.capability,
                process_reservation=self.journal,
                persisted=self.persisted,
            )

        self.assert_empty()

    def test_transaction_identity_checked_twice(self):
        with self.context() as preparation:
            before = (
                self.transaction.verify_identity.call_count
            )

            self.verify(preparation)

            self.assertEqual(
                self.transaction.verify_identity.call_count,
                before + 2,
            )

        self.assert_empty()

    def test_normal_guard_not_used_for_completion(self):
        with self.context() as preparation:
            before = self.normal.call_count

            self.verify(preparation)

            self.assertEqual(
                self.normal.call_count,
                before,
            )

        self.assert_empty()

    def test_consumer_failure_cleanup(self):
        with self.assertRaisesRegex(
            RuntimeError,
            "Consumer failure",
        ):
            with self.context():
                raise RuntimeError("Consumer failure")

        self.assert_empty()

    def test_completion_failure_cleanup(self):
        self.completed.side_effect = Error(
            "Completion rejected"
        )

        with self.assertRaisesRegex(
            Error,
            "Completion rejected",
        ):
            with self.context() as preparation:
                self.verify(preparation)

        self.assert_empty()

    def test_changed_binding_cleanup(self):
        self.completed.return_value = object()

        with self.assertRaisesRegex(
            Error,
            "Original preparation binding required",
        ):
            with self.context() as preparation:
                self.verify(preparation)

        self.assert_empty()

    def test_expired_preparation_rejected(self):
        with self.context() as preparation:
            self.verify(preparation)

        self.assert_empty()

        with self.assertRaises(Error):
            self.verify(preparation)

    def test_unprotected_mode(self):
        with self.context(
            protected=False
        ) as preparation:

            self.assert_empty()

            with self.assertRaises(Error):
                self.verify(preparation)

        self.completed.assert_not_called()
        self.assert_empty()

    def test_initial_verification_failure_cleanup(self):
        calls = 0

        def verify_normal(*args, **kwargs):
            nonlocal calls
            calls += 1

            if calls == 2:
                raise Error("Initial verification failed")

            return self.binding

        self.normal.side_effect = verify_normal

        with self.assertRaisesRegex(
            Error,
            "Initial verification failed",
        ):
            with self.context():
                self.fail("Preparation must not be yielded")

        self.assert_empty()

    def test_cleanup_failure_still_removes_registries(self):
        execution._discard_live_execution_result.side_effect = (
            RuntimeError("Cleanup failure")
        )

        with self.assertRaisesRegex(
            RuntimeError,
            "Cleanup failure",
        ):
            with self.context():
                pass

        self.assert_empty()

        execution._discard_live_execution_attempt \
            .assert_called_once()


if __name__ == "__main__":
    unittest.main(verbosity=2)
