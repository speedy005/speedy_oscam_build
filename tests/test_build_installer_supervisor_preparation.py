import ast
import os
import sys
import unittest

from pathlib import Path
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]

if __name__ == "__main__":
    assert sys.prefix == sys.base_prefix

sys.path.insert(0, str(ROOT))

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

from installer.process_supervisor_execution import (
    InstallerSupervisorExecutionError,
)

from installer.transaction_integration import (
    TransactionIntegrationError,
)

tree = ast.parse(
    (
        ROOT / "installer/process_supervisor_execution.py"
    ).read_text(encoding="utf-8")
)

fragments = []

for node in ast.walk(tree):
    if not isinstance(node, ast.If):
        continue

    test = node.test

    if not isinstance(test, ast.Compare):
        continue

    call = test.left

    if (
        isinstance(call, ast.Call)
        and isinstance(call.func, ast.Name)
        and call.func.id ==
            "verify_live_completed_preparation"
    ):
        assert not call.keywords

        assert tuple(
            arg.id for arg in call.args
        ) == (
            "preparation",
            "capability",
            "reservation",
            "persisted",
        )

        fragments.append(node)

fragments.sort(key=lambda node: node.lineno)

assert len(fragments) == 2

compiled = []

for fragment in fragments:
    print("\nOriginalabschnitt:")
    print(ast.unparse(fragment))

    compiled.append(
        compile(
            ast.Module(
                body=[fragment],
                type_ignores=[],
            ),
            "<supervisor-preparation>",
            "exec",
        )
    )


class SupervisorPreparationTests(unittest.TestCase):

    def setUp(self):
        self.preparation = object()

        self.guard = Mock(
            return_value=self.preparation
        )

        self.scope = {
            "preparation": self.preparation,
            "capability": object(),
            "reservation": object(),
            "persisted": object(),
            "verify_live_completed_preparation":
                self.guard,
            "InstallerSupervisorExecutionError":
                InstallerSupervisorExecutionError,
        }

    def run_fragment(self, index):
        exec(compiled[index], self.scope)

    def test_first_accepts_original(self):
        self.run_fragment(0)
        self.guard.assert_called_once()

    def test_second_accepts_original(self):
        self.run_fragment(1)
        self.guard.assert_called_once()

    def test_original_arguments(self):
        self.run_fragment(0)
        self.run_fragment(1)

        self.assertEqual(
            self.guard.call_count, 2
        )

        for call in self.guard.call_args_list:
            self.assertEqual(
                call.args,
                (
                    self.preparation,
                    self.scope["capability"],
                    self.scope["reservation"],
                    self.scope["persisted"],
                ),
            )

    def test_first_rejects_foreign_preparation(self):
        self.guard.return_value = object()

        with self.assertRaisesRegex(
            InstallerSupervisorExecutionError,
            "Original runtime preparation required",
        ):
            self.run_fragment(0)

    def test_second_rejects_foreign_preparation(self):
        self.guard.return_value = object()

        with self.assertRaisesRegex(
            InstallerSupervisorExecutionError,
            "Runtime probe preparation changed",
        ):
            self.run_fragment(1)

    def test_first_propagates_failure(self):
        self.guard.side_effect = (
            TransactionIntegrationError(
                "Invalid completion binding"
            )
        )

        with self.assertRaises(
            TransactionIntegrationError
        ):
            self.run_fragment(0)

    def test_second_propagates_failure(self):
        self.guard.side_effect = (
            TransactionIntegrationError(
                "Invalid completion binding"
            )
        )

        with self.assertRaises(
            TransactionIntegrationError
        ):
            self.run_fragment(1)

    def test_changed_binding_stops_sequence(self):
        self.guard.side_effect = [
            self.preparation,
            object(),
        ]

        publish = Mock()

        with self.assertRaises(
            InstallerSupervisorExecutionError
        ):
            self.run_fragment(0)
            self.run_fragment(1)
            publish()

        publish.assert_not_called()


if __name__ == "__main__":
    unittest.main(verbosity=2)
