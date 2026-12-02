import ast
import os
import sys
import unittest

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from dataclasses import replace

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

from installer.process_release_guard import (
    InstallerProcessReleaseError,
)

from app.core.process_completion_record import (
    ProcessCompletionRecord,
)

source = (
    ROOT / "installer/process_supervisor_execution.py"
).read_text(encoding="utf-8")

tree = ast.parse(source)

runner = next(
    node for node in tree.body
    if isinstance(node, ast.FunctionDef)
    and node.name == "run_supervised_installer_process"
)

def is_guard_assignment(node, name):
    return (
        isinstance(node, ast.Assign)
        and len(node.targets) == 1
        and isinstance(node.targets[0], ast.Name)
        and node.targets[0].id == name
        and isinstance(node.value, ast.Call)
        and isinstance(node.value.func, ast.Name)
        and node.value.func.id ==
            "verify_exclusive_installer_completion"
    )

def extract_fragment(name):
    matches = []

    for parent in ast.walk(runner):
        for _, nodes in ast.iter_fields(parent):
            if not isinstance(nodes, list):
                continue

            for first, second in zip(
                nodes, nodes[1:]
            ):
                if (
                    is_guard_assignment(first, name)
                    and isinstance(second, ast.If)
                ):
                    matches.append(
                        (first, second)
                    )

    assert len(matches) == 1

    fragment = ast.Module(
        body=list(matches[0]),
        type_ignores=[],
    )

    print("\nOriginalabschnitt:", name)
    print(ast.unparse(fragment))

    return compile(
        fragment,
        "<supervisor-completion-" + name + ">",
        "exec",
    )

FIRST = extract_fragment("completion")
SECOND = extract_fragment("verified_completion")

class SupervisorCompletionTests(unittest.TestCase):

    def setUp(self):
        self.record = ProcessCompletionRecord(
            schema=1,
            build_id="a" * 32,
            token="b" * 64,
            pid=12345,
            start_ticks=100,
            status="child_reaped",
            returncode=0,
        )

        self.guard = Mock(
            return_value=self.record
        )

        self.scope = {
            "preparation": object(),
            "capability": object(),
            "reservation": object(),
            "persisted": object(),
            "registration": SimpleNamespace(
                pid=self.record.pid
            ),
            "completion": self.record,
            "verify_exclusive_installer_completion":
                self.guard,
            "InstallerSupervisorExecutionError":
                InstallerSupervisorExecutionError,
        }

    def first(self):
        exec(FIRST, self.scope)

    def second(self):
        exec(SECOND, self.scope)

    def test_first_accepts_original(self):
        self.first()

        self.assertIs(
            self.scope["completion"],
            self.record,
        )

    def test_first_forwards_original_arguments(self):
        self.first()

        self.guard.assert_called_once_with(
            self.scope["preparation"],
            self.scope["capability"],
            self.scope["reservation"],
            self.scope["persisted"],
        )

    def test_first_rejects_wrong_pid(self):
        self.guard.return_value = replace(
            self.record,
            pid=99999,
        )

        with self.assertRaises(
            InstallerSupervisorExecutionError
        ):
            self.first()

    def test_first_rejects_nonzero_returncode(self):
        self.guard.return_value = replace(
            self.record,
            returncode=1,
        )

        with self.assertRaises(
            InstallerSupervisorExecutionError
        ):
            self.first()

    def test_first_rejects_boolean_returncode(self):
        self.guard.return_value = replace(
            self.record,
            returncode=False,
        )

        with self.assertRaises(
            InstallerSupervisorExecutionError
        ):
            self.first()

    def test_first_propagates_guard_failure(self):
        self.guard.side_effect = (
            InstallerProcessReleaseError(
                "Simulated completion failure."
            )
        )

        with self.assertRaises(
            InstallerProcessReleaseError
        ):
            self.first()

    def test_second_accepts_original(self):
        self.second()

        self.assertIs(
            self.scope["verified_completion"],
            self.record,
        )

    def test_second_forwards_original_arguments(self):
        self.second()

        self.guard.assert_called_once_with(
            self.scope["preparation"],
            self.scope["capability"],
            self.scope["reservation"],
            self.scope["persisted"],
        )

    def test_second_rejects_changed_pid(self):
        self.guard.return_value = replace(
            self.record,
            pid=99999,
        )

        with self.assertRaises(
            InstallerSupervisorExecutionError
        ):
            self.second()

    def test_second_rejects_changed_token(self):
        self.guard.return_value = replace(
            self.record,
            token="c" * 64,
        )

        with self.assertRaises(
            InstallerSupervisorExecutionError
        ):
            self.second()

    def test_second_rejects_changed_start_ticks(self):
        self.guard.return_value = replace(
            self.record,
            start_ticks=101,
        )

        with self.assertRaises(
            InstallerSupervisorExecutionError
        ):
            self.second()

    def test_second_propagates_guard_failure(self):
        self.guard.side_effect = (
            InstallerProcessReleaseError(
                "Simulated inspection failure."
            )
        )

        with self.assertRaises(
            InstallerProcessReleaseError
        ):
            self.second()

    def test_both_checks_accept_same_completion(self):
        self.first()
        self.second()

        self.assertEqual(
            self.guard.call_count,
            2,
        )

    def test_changed_completion_stops_sequence(self):
        self.guard.side_effect = [
            self.record,
            replace(
                self.record,
                start_ticks=999,
            ),
        ]

        archive = Mock()

        with self.assertRaises(
            InstallerSupervisorExecutionError
        ):
            self.first()
            self.second()
            archive()

        archive.assert_not_called()


if __name__ == "__main__":
    unittest.main(verbosity=2)
