"""Tests for S3-compatible compiler capability probe definitions."""

import unittest

from app.services.toolchain_manager.capabilities import (
    get_compiler_capability_probe,
)


class CompilerCapabilityProbeTests(unittest.TestCase):

    def test_c11(self):
        probe = get_compiler_capability_probe("c11")
        self.assertIsNotNone(probe)
        self.assertEqual(probe.flags, ("-std=c11", "-x", "c"))
        self.assertIn("_Thread_local", probe.source)

    def test_neon_arm32(self):
        probe = get_compiler_capability_probe(
            "neon", architecture="arm-linux-gnueabihf"
        )
        self.assertEqual(probe.flags, ("-mfpu=neon", "-x", "c"))
        self.assertIn("#include <arm_neon.h>", probe.source)
        self.assertIn("\\n", probe.source)

    def test_neon_aarch64(self):
        probe = get_compiler_capability_probe(
            "neon", architecture="aarch64-linux-gnu"
        )
        self.assertEqual(probe.flags, ("-x", "c"))

    def test_neon_android_excluded(self):
        probe = get_compiler_capability_probe(
            "neon",
            architecture="aarch64",
            toolchain_type="android-ndk",
        )
        self.assertIsNone(probe)

    def test_altivec(self):
        probe = get_compiler_capability_probe("altivec")
        self.assertEqual(probe.flags, ("-maltivec", "-x", "c"))
        self.assertIn("#include <altivec.h>", probe.source)
        self.assertIn("\\n", probe.source)

    def test_unknown_capability(self):
        self.assertIsNone(get_compiler_capability_probe("unknown"))

    def test_probe_is_immutable(self):
        probe = get_compiler_capability_probe("c11")
        with self.assertRaises(AttributeError):
            probe.name = "changed"


if __name__ == "__main__":
    unittest.main()
