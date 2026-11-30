"""Compiler capability probes migrated from S3.

This module only defines probe specifications. It never executes compilers.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class CompilerCapabilityProbe:
    name: str
    source: str
    flags: tuple[str, ...]


_C11_SOURCE = "_Thread_local int x; int main(){x = 42; ; return 0;}"

_NEON_SOURCE = "#include <arm_neon.h>\\nint main(){return 0;}"

_ALTIVEC_SOURCE = "#include <altivec.h>\\nint main(){return 0;}"


def get_compiler_capability_probe(
    capability: str,
    *,
    architecture: str = "",
    toolchain_type: str = "",
) -> CompilerCapabilityProbe | None:
    """Return the S3-equivalent probe, or None if unsupported.

    The caller must explicitly authorize any later compiler execution.
    """
    if capability == "c11":
        return CompilerCapabilityProbe(
            name="c11",
            source=_C11_SOURCE,
            flags=("-std=c11", "-x", "c"),
        )

    if capability == "neon":
        if "android" in toolchain_type.lower():
            return None

        flags = (
            ("-x", "c")
            if "aarch64" in architecture.lower()
            else ("-mfpu=neon", "-x", "c")
        )

        return CompilerCapabilityProbe(
            name="neon",
            source=_NEON_SOURCE,
            flags=flags,
        )

    if capability == "altivec":
        return CompilerCapabilityProbe(
            name="altivec",
            source=_ALTIVEC_SOURCE,
            flags=("-maltivec", "-x", "c"),
        )

    return None
