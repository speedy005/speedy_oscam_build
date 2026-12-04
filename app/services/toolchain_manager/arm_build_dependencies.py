"""Provision the build libraries of an approved Linux ARM toolchain in staging."""

from pathlib import Path
import os
import re
import shutil
import subprocess
import tarfile

from app.services.download_engine.providers import ProviderPolicy
from app.services.download_engine.service import download_verified_archive


_OPENSSL_VERSION = "3.5.10"
_OPENSSL_NAME = f"openssl-{_OPENSSL_VERSION}.tar.gz"
_OPENSSL_URL = f"https://github.com/openssl/openssl/releases/download/openssl-{_OPENSSL_VERSION}/{_OPENSSL_NAME}"
_OPENSSL_SHA256 = "809c73022dfbda5dc7c6c6908cb838d59cbbace61c02f4e6b5cbf0b3c456ca03"
_OPENSSL_SIZE = 53337293
_OPENSSL_PROVIDER = ProviderPolicy(
    provider="openssl-release",
    initial_hosts=("github.com",),
    redirect_hosts=("release-assets.githubusercontent.com", "objects.githubusercontent.com"),
)
_ARM_TARGET = re.compile(r"(arm[a-z0-9]*|aarch64)(?:-[a-zA-Z0-9_]+)*-linux(?:-[a-zA-Z0-9_]+)+-")


def _require_within(path, root):
    resolved = path.resolve(strict=True)
    if not resolved.is_relative_to(root):
        raise ValueError("ARM toolchain build dependency escapes its staging directory.")
    return resolved


def provision_arm_build_dependencies(root, work, item, *, resolver, transport):
    """Build and verify OpenSSL and libatomic before the caller activates staging."""
    prefix = item.get("compiler", "").strip()
    match = _ARM_TARGET.fullmatch(prefix)
    if match is None:
        return
    flags = (item.get("default_use", "") + " " + item.get("extra_use", "")).split()
    if not {"USE_LIBCRYPTO", "USE_SSL"}.intersection(flags):
        return

    root = root.resolve(strict=True)
    compiler = root / "bin" / (prefix + "gcc")
    _require_within(compiler, root)
    sysroot = _require_within(root / item["sysroot"].strip(), root)
    includes = _require_within(sysroot / "usr/include", sysroot)
    libraries = _require_within(sysroot / "usr/lib", sysroot)

    workspace = work / "arm-build-dependencies"
    workspace.mkdir(mode=0o700)
    env = {
        "PATH": "/usr/bin:/bin", "HOME": str(workspace), "LANG": "C.UTF-8",
        "SOURCE_DATE_EPOCH": "1796256000", "ZERO_AR_DATE": "1",
    }

    def run(*command, cwd=workspace):
        log = workspace / "build.log"
        with log.open("ab") as stream:
            result = subprocess.run(
                command, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=stream, timeout=900, check=False,
            )
            stream.write(result.stdout)
        if result.returncode:
            # Keep diagnostics in the exception even when installer staging is removed.
            with log.open("rb") as stream:
                stream.seek(max(0, log.stat().st_size - 4000))
                tail = stream.read().decode(errors="replace").strip()
            raise ValueError(f"ARM build dependency failed ({command[0]}): {tail}")
        return result.stdout.decode(errors="replace").strip()

    if run(str(compiler), "-dumpmachine") != prefix[:-1]:
        raise ValueError("Unexpected ARM compiler target.")
    if _require_within(Path(run(str(compiler), "-print-sysroot")), root) != sysroot:
        raise ValueError("Unexpected ARM compiler sysroot.")
    atomic = _require_within(Path(run(str(compiler), "-print-file-name=libatomic.a")), root)
    if not atomic.is_file():
        raise ValueError("Missing GCC libatomic archive.")

    download = download_verified_archive(
        _OPENSSL_URL, workspace, _OPENSSL_NAME, expected_size=_OPENSSL_SIZE,
        expected_sha256=_OPENSSL_SHA256, resolver=resolver, transport=transport,
        provider_policy=_OPENSSL_PROVIDER,
    )
    if download.archive.sha256 != _OPENSSL_SHA256:
        raise ValueError("OpenSSL source integrity check failed.")
    with tarfile.open(workspace / _OPENSSL_NAME, "r:gz") as archive:
        archive.extractall(workspace, filter="data")

    source = workspace / f"openssl-{_OPENSSL_VERSION}"
    destination = workspace / "installed"
    platform = "linux-aarch64" if match[1] == "aarch64" else "linux-armv4"
    run(
        "/usr/bin/perl", "./Configure", platform,
        f"--cross-compile-prefix={compiler.with_name(prefix)}",
        "--prefix=/usr", "--libdir=lib", "no-shared", "no-tests", "no-docs", cwd=source,
    )
    run("/usr/bin/make", f"-j{min(os.cpu_count() or 1, 16)}", "build_libs", cwd=source)
    run("/usr/bin/make", f"DESTDIR={destination}", "install_dev", cwd=source)

    # Refuse to replace any files supplied by the compiler archive.
    with (libraries / "libcrypto.a").open("xb") as output:
        with (destination / "usr/lib/libcrypto.a").open("rb") as incoming:
            shutil.copyfileobj(incoming, output)
    if atomic != libraries / "libatomic.a":
        with (libraries / "libatomic.a").open("xb") as output, atomic.open("rb") as incoming:
            shutil.copyfileobj(incoming, output)
    shutil.copytree(destination / "usr/include/openssl", includes / "openssl")
    with (libraries / "libcrypto.so").open("x", encoding="ascii") as output:
        output.write("GROUP ( libcrypto.a libatomic.a )\n")

    probe = workspace / "probe.c"
    probe.write_text(
        "#include <openssl/aes.h>\n#include <openssl/crypto.h>\n"
        "int main(void) { return OpenSSL_version_num() == 0; }\n",
        encoding="ascii",
    )
    run(str(compiler), str(probe), "-o", str(workspace / "probe"), "-lcrypto", "-pthread", "-ldl")
