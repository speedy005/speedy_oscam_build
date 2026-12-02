import os
import sys
import threading
import unittest
from unittest.mock import Mock, patch
from types import SimpleNamespace
if __name__ == '__main__':
    assert sys.prefix == sys.base_prefix
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

def audit(event, args):
    if event.startswith(('socket.', 'os.exec', 'os.spawn', 'os.posix_spawn')) or event in {'subprocess.Popen', 'os.system', 'os.fork', 'os.forkpty'}:
        raise RuntimeError('Forbidden operation: ' + event)
if __name__ == '__main__':
    sys.addaudithook(audit)
from installer import transaction_integration as tx
Error = tx.TransactionIntegrationError

class CompletionRegistryTests(unittest.TestCase):

    def setUp(self):
        self.preparation = SimpleNamespace(preflight_bound=True, preparation_only=True, installation_authorized=False, network_authorized=False, execution_performed=False)
        self.capability = object()
        self.reservation = object()
        self.persisted = object()
        self.normal = Mock()
        self.completed = Mock()
        self.key = id(self.preparation)
        self.entry = (self.preparation, (os.getpid(), threading.get_ident()), self.normal, Mock())
        self.completion_entry = (self.entry, self.completed)
        for name, value in (('VerifiedPreparation', SimpleNamespace), ('_LIVE_PREPARATIONS', {self.key: self.entry}), ('_LIVE_COMPLETION_VERIFIERS', {self.key: self.completion_entry})):
            active = patch.object(tx, name, value)
            active.start()
            self.addCleanup(active.stop)

    def verify(self):
        return tx.verify_live_completed_preparation(self.preparation, self.capability, self.reservation, self.persisted)

    def test_original_registration(self):
        self.assertIs(self.verify(), self.preparation)
        self.completed.assert_called_once_with(self.capability, self.reservation, self.persisted)
        self.normal.assert_not_called()

    def test_normal_guard_unchanged(self):
        self.assertIs(tx.verify_live_preparation(self.preparation), self.preparation)
        self.normal.assert_called_once()
        self.completed.assert_not_called()

    def test_missing_preparation(self):
        tx._LIVE_PREPARATIONS.clear()
        with self.assertRaises(Error):
            self.verify()

    def test_missing_completion_registration(self):
        tx._LIVE_COMPLETION_VERIFIERS.clear()
        with self.assertRaises(Error):
            self.verify()

    def test_foreign_registration(self):
        tx._LIVE_COMPLETION_VERIFIERS[self.key] = (object(), self.completed)
        with self.assertRaises(Error):
            self.verify()

    def test_copied_preparation(self):
        self.preparation = SimpleNamespace(**vars(self.preparation))
        with self.assertRaises(Error):
            self.verify()

    def test_foreign_thread(self):
        errors = []

        def worker():
            try:
                self.verify()
            except Exception as exc:
                errors.append(exc)
        thread = threading.Thread(target=worker)
        thread.start()
        thread.join()
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], Error)

    def test_invalid_authorization(self):
        for name in ('installation_authorized', 'network_authorized', 'execution_performed'):
            with self.subTest(name=name):
                setattr(self.preparation, name, True)
                with self.assertRaises(Error):
                    self.verify()
                setattr(self.preparation, name, False)
        self.completed.assert_not_called()

    def test_completion_failure(self):
        self.completed.side_effect = Error('Completion rejected.')
        with self.assertRaises(Error):
            self.verify()

    def test_changed_preparation_registration(self):
        self.completed.side_effect = lambda *args, **kwargs: tx._LIVE_PREPARATIONS.clear()
        with self.assertRaisesRegex(Error, 'Live completion registration changed.'):
            self.verify()

    def test_changed_completion_registration(self):
        self.completed.side_effect = lambda *args, **kwargs: tx._LIVE_COMPLETION_VERIFIERS.clear()
        with self.assertRaisesRegex(Error, 'Live completion registration changed.'):
            self.verify()
if __name__ == '__main__':
    unittest.main(verbosity=2)
