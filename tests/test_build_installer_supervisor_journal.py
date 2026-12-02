import ast
import os
import sys
import unittest

from pathlib import Path
from unittest.mock import patch

if __name__ == "__main__":
    assert sys.prefix == sys.base_prefix

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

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

from test_build_installer_exclusive_journal import (
    JournalTests,
    binding,
    BindingError,
    SharedRuntimeReservationError,
)

from app.core.process_reservation import (
    reserve_process_start,
    reservation_name,
)

from app.core import process_recovery

source = (ROOT / "installer/process_supervisor_execution.py").read_text(encoding="utf-8")

tree = ast.parse(source)

runner = next(
    node for node in tree.body
    if isinstance(node, ast.FunctionDef)
    and node.name == "run_supervised_installer_process"
)

def call_name(node):
    if isinstance(node, ast.Call):
        if isinstance(node.func, ast.Name):
            return node.func.id
    return None

matches = []

for parent in ast.walk(runner):
    for _, nodes in ast.iter_fields(parent):
        if not isinstance(nodes, list):
            continue

        for first, second in zip(nodes, nodes[1:]):
            if (
                isinstance(first, ast.Assign)
                and call_name(first.value)
                    == "reserve_installer_process_journal"
                and isinstance(second, ast.Expr)
                and call_name(second.value)
                    == "verify_exclusive_installer_process_journal"
            ):
                matches.append((first, second))

assert len(matches) == 1

first, second = matches[0]

# Nur die beiden Originalanweisungen aus dem
# Supervisor, niemals dessen kompletter Lebenszyklus.
fragment = ast.Module(
    body=[first, second],
    type_ignores=[],
)

code = compile(
    fragment,
    "<supervisor-journal-fragment>",
    "exec",
)

print("Gepruefter Originalabschnitt:")
print(ast.unparse(fragment))

class SupervisorJournalTests(JournalTests):

    def run_fragment(
        self,
        prep,
        capability,
        reserve=None,
        verify=None,
    ):
        scope = {
            "preparation": prep,
            "capability": capability,
            "build_id": "a" * 32,
            "reserve_installer_process_journal": (
                reserve
                if reserve is not None
                else binding.reserve_installer_process_journal
            ),
            "verify_exclusive_installer_process_journal": (
                verify
                if verify is not None
                else binding.verify_exclusive_installer_process_journal
            ),
        }

        exec(code, scope)

        return scope["reservation"]

    def test_supervisor_accepts_original(self):
        with self.active() as state:
            root, owner, prep = state

            with self.assertRaises(
                SharedRuntimeReservationError
            ):
                with binding.bind_installer_process_transaction(
                    prep
                ) as cap:

                    record = self.run_fragment(
                        prep, cap
                    )

                    self.assertEqual(
                        binding.verify_exclusive_installer_process_journal(
                            prep, cap, record
                        ),
                        (root, owner),
                    )

                    self.assertTrue(
                        (
                            root
                            / reservation_name(record.build_id)
                        ).is_file()
                    )

    def test_supervisor_rejects_foreign_journal(self):
        with self.active() as state:
            root, owner, prep = state

            saved = {}

            def reserve_with_foreign(*args):
                record = (
                    binding.reserve_installer_process_journal(
                        *args
                    )
                )

                reserve_process_start(
                    root, "b" * 32
                )

                saved.update({
                    p.name: p.read_bytes()
                    for p in root.iterdir()
                })

                return record

            with self.assertRaises(BindingError):
                with binding.bind_installer_process_transaction(
                    prep
                ) as cap:

                    self.run_fragment(
                        prep,
                        cap,
                        reserve=reserve_with_foreign,
                    )

                    self.fail(
                        "Foreign evidence accepted"
                    )

            self.assertEqual(
                {
                    p.name: p.read_bytes()
                    for p in root.iterdir()
                },
                saved,
            )

    def test_supervisor_rejects_missing_journal(self):
        with self.active() as state:
            root, owner, prep = state

            def reserve_then_remove(*args):
                record = (
                    binding.reserve_installer_process_journal(
                        *args
                    )
                )

                path = root / reservation_name(
                    record.build_id
                )

                path.unlink()

                return record

            with self.assertRaises(BindingError):
                with binding.bind_installer_process_transaction(
                    prep
                ) as cap:

                    self.run_fragment(
                        prep,
                        cap,
                        reserve=reserve_then_remove,
                    )

                    self.fail(
                        "Missing journal accepted"
                    )

            self.assertFalse(
                (
                    root
                    / reservation_name("a" * 32)
                ).exists()
            )

    def test_supervisor_stops_on_reservation_failure(self):
        with self.active() as state:
            root, owner, prep = state

            calls = []

            def failed_reservation(*args):
                raise BindingError(
                    "Simulated reservation failure"
                )

            def unexpected_verification(*args):
                calls.append(args)
                self.fail(
                    "Verification after failed reservation"
                )

            with self.assertRaises(BindingError):
                with binding.bind_installer_process_transaction(
                    prep
                ) as cap:

                    self.run_fragment(
                        prep,
                        cap,
                        reserve=failed_reservation,
                        verify=unexpected_verification,
                    )

            self.assertEqual(calls, [])
            owner.verify(root)

    def test_supervisor_stops_on_inspection_failure(self):
        with self.active() as state:
            root, owner, prep = state

            saved = {}

            def reserve_and_snapshot(*args):
                record = (
                    binding.reserve_installer_process_journal(
                        *args
                    )
                )

                saved.update({
                    p.name: p.read_bytes()
                    for p in root.iterdir()
                })

                return record

            report = process_recovery.ProcessRecoveryReport(
                status="inspection_unavailable"
            )

            with patch.object(
                process_recovery,
                "inspect_process_recovery",
                return_value=report,
            ):
                with self.assertRaises(BindingError):
                    with binding.bind_installer_process_transaction(
                        prep
                    ) as cap:

                        self.run_fragment(
                            prep,
                            cap,
                            reserve=reserve_and_snapshot,
                        )

                        self.fail(
                            "Unavailable inspection accepted"
                        )

            self.assertEqual(
                {
                    p.name: p.read_bytes()
                    for p in root.iterdir()
                },
                saved,
            )

if __name__ == "__main__":
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(
        SupervisorJournalTests
    )

    result = unittest.TextTestRunner(
        verbosity=2
    ).run(suite)

    raise SystemExit(
        0 if result.wasSuccessful() else 1
    )
