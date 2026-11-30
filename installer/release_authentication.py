"""Ed25519 authentication of standalone release metadata."""

from dataclasses import dataclass
from pathlib import Path
import hashlib
import hmac
import os
import shutil
import subprocess
import tempfile

from installer.github_release import MAX_METADATA_BYTES
from installer.release_archive import _validate_digest


SIGNATURE_BYTES = 64
PUBLIC_KEY_BYTES = 44
CRYPTO_TIMEOUT = 10

# DER SubjectPublicKeyInfo prefix for an Ed25519 public key.
ED25519_PREFIX = bytes.fromhex(
    "302a300506032b6570032100"
)


class ReleaseAuthenticationError(ValueError):
    """Release metadata authentication failed."""


@dataclass(frozen=True)
class AuthenticatedMetadata:
    content: bytes
    sha256: str
    key_fingerprint: str
    signature: bytes = b""


def public_key_fingerprint(public_key):
    if (
        not isinstance(public_key, bytes)
        or len(public_key) != PUBLIC_KEY_BYTES
        or not public_key.startswith(ED25519_PREFIX)
    ):
        raise ReleaseAuthenticationError(
            "Invalid Ed25519 public key."
        )

    return hashlib.sha256(public_key).hexdigest()


def _validate_inputs(
    metadata,
    signature,
    public_key,
    trusted_fingerprint,
):
    if (
        not isinstance(metadata, bytes)
        or not 0 < len(metadata) <= MAX_METADATA_BYTES
    ):
        raise ReleaseAuthenticationError(
            "Invalid signed metadata size."
        )

    if (
        not isinstance(signature, bytes)
        or len(signature) != SIGNATURE_BYTES
    ):
        raise ReleaseAuthenticationError(
            "Invalid Ed25519 signature."
        )

    fingerprint = public_key_fingerprint(public_key)

    try:
        trusted = _validate_digest(trusted_fingerprint)

    except ValueError as exc:
        raise ReleaseAuthenticationError(
            "Trusted key fingerprint required."
        ) from exc

    if not hmac.compare_digest(fingerprint, trusted):
        raise ReleaseAuthenticationError(
            "Untrusted release signing key."
        )

    return fingerprint


def _openssl_executable():
    executable = shutil.which(
        "openssl",
        path="/usr/bin:/bin",
    )

    if executable is None:
        raise ReleaseAuthenticationError(
            "OpenSSL is unavailable."
        )

    return executable


def _write_private(path, content):
    with path.open("xb") as stream:
        os.fchmod(stream.fileno(), 0o600)
        stream.write(content)


def authenticate_metadata(
    metadata,
    signature,
    public_key,
    *,
    trusted_fingerprint,
):
    """Authenticate exact metadata bytes using a pinned key."""

    fingerprint = _validate_inputs(
        metadata,
        signature,
        public_key,
        trusted_fingerprint,
    )

    executable = _openssl_executable()

    try:
        with tempfile.TemporaryDirectory(
            prefix=".speedy-authentication-",
            dir="/tmp",
        ) as temporary:

            root = Path(temporary)

            document = root / "metadata.json"
            signature_file = root / "metadata.sig"
            key_file = root / "public-key.der"

            _write_private(document, metadata)
            _write_private(signature_file, signature)
            _write_private(key_file, public_key)

            result = subprocess.run(
                [
                    executable,
                    "pkeyutl",
                    "-verify",
                    "-pubin",
                    "-keyform", "DER",
                    "-inkey", str(key_file),
                    "-rawin",
                    "-in", str(document),
                    "-sigfile", str(signature_file),
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=CRYPTO_TIMEOUT,
                check=False,
                cwd=root,
                env={
                    "PATH": "/usr/bin:/bin",
                    "LANG": "C",
                    "LC_ALL": "C",
                    "OPENSSL_CONF": "/dev/null",
                },
            )

            if result.returncode != 0:
                raise ReleaseAuthenticationError(
                    "Release signature verification failed."
                )

    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ReleaseAuthenticationError(
            "Cryptographic verification unavailable."
        ) from exc

    return AuthenticatedMetadata(
        content=metadata,
        sha256=hashlib.sha256(metadata).hexdigest(),
        key_fingerprint=fingerprint,
        signature=signature,
    )


def reauthenticate_production_metadata(evidence):
    """Reverify original signed metadata against pinned production trust.

    Successful verification does not authorize installation,
    execution, startup or updates.
    """

    from installer.release_trust import production_trust

    if type(evidence) is not AuthenticatedMetadata:
        raise ReleaseAuthenticationError(
            "Exact authenticated metadata required."
        )

    if type(evidence.signature) is not bytes:
        raise ReleaseAuthenticationError(
            "Original signature required."
        )

    if len(evidence.signature) != SIGNATURE_BYTES:
        raise ReleaseAuthenticationError(
            "Original signature required."
        )

    trust = production_trust()

    verified = authenticate_metadata(
        evidence.content,
        evidence.signature,
        trust.public_key,
        trusted_fingerprint=trust.fingerprint,
    )

    if verified != evidence:
        raise ReleaseAuthenticationError(
            "Authenticated metadata evidence mismatch."
        )

    return verified
