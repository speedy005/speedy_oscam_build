"""Integration tests for passive S3 compiler capability reporting."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.services.toolchain_manager import checker


class CompilerCapabilityIntegrationTests(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.catalog = [{
            "id": "test_arm",
            "compiler": "arm-linux-gnueabihf-",
            "sysroot": "sysroot",
        }]

        catalog_patch = patch.object(
            checker, "list_toolchains", return_value=self.catalog
        )
        directory_patch = patch.object(
            checker, "TOOLCHAIN_DIR", self.root
        )

        catalog_patch.start()
        directory_patch.start()

        self.addCleanup(catalog_patch.stop)
        self.addCleanup(directory_patch.stop)

    def assert_capabilities_not_tested(self, result):
        capabilities = result["compiler_capabilities"]

        self.assertEqual(
            set(capabilities),
            {"c11", "neon", "altivec"},
        )

        for capability in capabilities.values():
            self.assertEqual(capability["status"], "not_tested")
            self.assertTrue(capability["probe_available"])

    def test_not_installed(self):
        result = checker.check_toolchain("test_arm")
        self.assertEqual(result["status"], "not_installed")
        self.assert_capabilities_not_tested(result)

    def test_incomplete_without_bin(self):
        (self.root / "test_arm").mkdir()

        result = checker.check_toolchain("test_arm")

        self.assertEqual(result["status"], "incomplete")
        self.assert_capabilities_not_tested(result)

    def test_installed_with_mock_compiler(self):
        root = self.root / "test_arm"
        bin_dir = root / "bin"
        bin_dir.mkdir(parents=True)
        (root / "sysroot").mkdir()

        gcc = bin_dir / "arm-linux-gnueabihf-gcc"
        gcc.write_text("mock compiler", encoding="utf-8")
        gcc.chmod(0o755)

        result = checker.check_toolchain("test_arm")

        self.assertEqual(result["status"], "ready")
        self.assertTrue(result["compiler_found"])
        self.assert_capabilities_not_tested(result)


if __name__ == "__main__":
    unittest.main()
