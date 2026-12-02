import hashlib
import subprocess
from pathlib import Path

import pytest

from installer import release_authentication as module
from installer.release_authentication import (
    AuthenticatedMetadata,
    ReleaseAuthenticationError,
    authenticate_metadata,
    public_key_fingerprint,
)


METADATA = b'{"version":"1.0.0","schema":1}'


@pytest.fixture(scope="module")
def signed_metadata(tmp_path_factory):
    root = tmp_path_factory.mktemp(
        "speedy-test-signing"
    )

    executable = module._openssl_executable()

    private = root / "test-private.pem"
    public = root / "test-public.der"
    document = root / "metadata.json"
    signature = root / "metadata.sig"

    def run(*args):
        subprocess.run(
            [executable, *args],
            check=True,
            timeout=10,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    # Disposable test key only. Never used for releases.
    run(
        "genpkey",
        "-algorithm", "ED25519",
        "-out", str(private),
    )

    try:
        private.chmod(0o600)

        run(
            "pkey",
            "-in", str(private),
            "-pubout",
            "-outform", "DER",
            "-out", str(public),
        )

        document.write_bytes(METADATA)

        run(
            "pkeyutl",
            "-sign",
            "-inkey", str(private),
            "-rawin",
            "-in", str(document),
            "-out", str(signature),
        )

        key = public.read_bytes()
        signed = signature.read_bytes()

        yield (
            METADATA,
            signed,
            key,
            hashlib.sha256(key).hexdigest(),
        )

    finally:
        private.unlink(missing_ok=True)


def verify(signed_metadata, **kwargs):
    metadata, signature, public_key, fingerprint = (
        signed_metadata
    )

    values = {
        "metadata": metadata,
        "signature": signature,
        "public_key": public_key,
        "trusted_fingerprint": fingerprint,
    }

    values.update(kwargs)

    return authenticate_metadata(**values)


def test_real_ed25519_verification(signed_metadata):
    result = verify(signed_metadata)

    assert isinstance(result, AuthenticatedMetadata)
    assert result.content == METADATA
    assert result.sha256 == (
        hashlib.sha256(METADATA).hexdigest()
    )
    assert result.key_fingerprint == signed_metadata[3]


def test_public_key_fingerprint(signed_metadata):
    assert public_key_fingerprint(
        signed_metadata[2]
    ) == signed_metadata[3]


def test_uppercase_fingerprint(signed_metadata):
    result = verify(
        signed_metadata,
        trusted_fingerprint=(
            signed_metadata[3].upper()
        ),
    )

    assert result.key_fingerprint == signed_metadata[3]


def test_modified_metadata_rejected(signed_metadata):
    with pytest.raises(ReleaseAuthenticationError):
        verify(
            signed_metadata,
            metadata=METADATA.replace(
                b"1.0.0", b"2.0.0"
            ),
        )


def test_added_whitespace_rejected(signed_metadata):
    with pytest.raises(ReleaseAuthenticationError):
        verify(
            signed_metadata,
            metadata=METADATA + b" ",
        )


def test_modified_signature_rejected(signed_metadata):
    signature = signed_metadata[1]

    modified = (
        bytes([signature[0] ^ 1])
        + signature[1:]
    )

    with pytest.raises(ReleaseAuthenticationError):
        verify(
            signed_metadata,
            signature=modified,
        )


def test_untrusted_key_rejected(signed_metadata):
    with pytest.raises(
        ReleaseAuthenticationError,
        match="Untrusted release signing key",
    ):
        verify(
            signed_metadata,
            trusted_fingerprint="0" * 64,
        )


@pytest.mark.parametrize(
    "metadata",
    [
        b"",
        None,
        "metadata",
        b"x" * (module.MAX_METADATA_BYTES + 1),
    ],
)
def test_invalid_metadata(signed_metadata, metadata):
    with pytest.raises(ReleaseAuthenticationError):
        verify(
            signed_metadata,
            metadata=metadata,
        )


@pytest.mark.parametrize(
    "signature",
    [
        b"",
        b"x" * 63,
        b"x" * 65,
        None,
        "signature",
    ],
)
def test_invalid_signature(signed_metadata, signature):
    with pytest.raises(ReleaseAuthenticationError):
        verify(
            signed_metadata,
            signature=signature,
        )


@pytest.mark.parametrize(
    "key",
    [
        b"",
        b"x" * 44,
        b"x" * 43,
        None,
        "public key",
    ],
)
def test_invalid_public_key(signed_metadata, key):
    with pytest.raises(ReleaseAuthenticationError):
        verify(
            signed_metadata,
            public_key=key,
        )


@pytest.mark.parametrize(
    "fingerprint",
    ["", "invalid", None, "z" * 64],
)
def test_invalid_fingerprint(
    signed_metadata, fingerprint
):
    with pytest.raises(ReleaseAuthenticationError):
        verify(
            signed_metadata,
            trusted_fingerprint=fingerprint,
        )


def test_missing_openssl(signed_metadata, monkeypatch):
    monkeypatch.setattr(
        module.shutil,
        "which",
        lambda *args, **kwargs: None,
    )

    with pytest.raises(
        ReleaseAuthenticationError,
        match="OpenSSL is unavailable",
    ):
        verify(signed_metadata)


def test_crypto_timeout(signed_metadata, monkeypatch):
    def fail(*args, **kwargs):
        raise subprocess.TimeoutExpired(
            cmd="openssl",
            timeout=10,
        )

    monkeypatch.setattr(
        module.subprocess, "run", fail
    )

    with pytest.raises(ReleaseAuthenticationError):
        verify(signed_metadata)


def test_crypto_execution_failure(
    signed_metadata, monkeypatch
):
    def fail(*args, **kwargs):
        raise OSError("Simulated execution failure")

    monkeypatch.setattr(
        module.subprocess, "run", fail
    )

    with pytest.raises(ReleaseAuthenticationError):
        verify(signed_metadata)


def test_untrusted_key_rejected_before_execution(
    signed_metadata, monkeypatch
):
    def forbidden(*args, **kwargs):
        pytest.fail(
            "Cryptographic execution started too early."
        )

    monkeypatch.setattr(
        module.subprocess, "run", forbidden
    )

    with pytest.raises(ReleaseAuthenticationError):
        verify(
            signed_metadata,
            trusted_fingerprint="0" * 64,
        )


def test_private_temporary_files_and_cleanup(
    signed_metadata, monkeypatch
):
    original = subprocess.run
    workspaces = []

    def run(args, **kwargs):
        root = Path(kwargs["cwd"])
        workspaces.append(root)

        assert root.stat().st_mode & 0o777 == 0o700

        assert len(list(root.iterdir())) == 3

        for path in root.iterdir():
            assert path.stat().st_mode & 0o777 == 0o600

        assert kwargs.get("shell", False) is False

        return original(args, **kwargs)

    monkeypatch.setattr(
        module.subprocess, "run", run
    )

    verify(signed_metadata)

    assert len(workspaces) == 1
    assert not workspaces[0].exists()


def test_cleanup_after_invalid_signature(
    signed_metadata, monkeypatch
):
    original = subprocess.run
    workspaces = []

    def run(args, **kwargs):
        workspaces.append(Path(kwargs["cwd"]))
        return original(args, **kwargs)

    monkeypatch.setattr(
        module.subprocess, "run", run
    )

    with pytest.raises(ReleaseAuthenticationError):
        verify(
            signed_metadata,
            signature=b"x" * 64,
        )

    assert len(workspaces) == 1
    assert not workspaces[0].exists()


def test_authenticated_digest_matches_release_expectation(
    signed_metadata
):
    from installer.release_archive import _validate_digest

    result = verify(signed_metadata)

    assert _validate_digest(result.sha256) == (
        hashlib.sha256(METADATA).hexdigest()
    )
