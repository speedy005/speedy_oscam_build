import hashlib

import pytest

from installer import release_trust as module

from installer.release_authentication import (
    ED25519_PREFIX,
)

from installer.signed_release import (
    SignedReleaseError,
)


def test_production_trust_disabled(monkeypatch):
    import installer.release_trust as trust_config
    monkeypatch.setattr(
        trust_config, "PRODUCTION_PUBLIC_KEY", None
    )
    monkeypatch.setattr(
        trust_config, "PRODUCTION_KEY_FINGERPRINT", None
    )

    assert module.PRODUCTION_PUBLIC_KEY is None
    assert module.PRODUCTION_KEY_FINGERPRINT is None

    with pytest.raises(SignedReleaseError):
        module.production_trust()


def test_environment_cannot_enable_trust(monkeypatch):
    import installer.release_trust as trust_config
    monkeypatch.setattr(
        trust_config, "PRODUCTION_PUBLIC_KEY", None
    )
    monkeypatch.setattr(
        trust_config, "PRODUCTION_KEY_FINGERPRINT", None
    )

    monkeypatch.setenv(
        "SPEEDY_RELEASE_PUBLIC_KEY",
        "a" * 88,
    )

    monkeypatch.setenv(
        "SPEEDY_RELEASE_KEY_FINGERPRINT",
        "a" * 64,
    )

    with pytest.raises(SignedReleaseError):
        module.production_trust()


def test_configured_trust(monkeypatch):
    key = ED25519_PREFIX + b"a" * 32
    fingerprint = hashlib.sha256(key).hexdigest()

    monkeypatch.setattr(
        module,
        "PRODUCTION_PUBLIC_KEY",
        key,
    )

    monkeypatch.setattr(
        module,
        "PRODUCTION_KEY_FINGERPRINT",
        fingerprint,
    )

    result = module.production_trust()

    assert result.public_key == key
    assert result.fingerprint == fingerprint


@pytest.mark.parametrize(
    "key,fingerprint",
    [
        (None, "a" * 64),
        (b"invalid", None),
        (b"invalid", "a" * 64),
        (ED25519_PREFIX + b"a" * 32, "0" * 64),
        (ED25519_PREFIX + b"a" * 32, "invalid"),
    ],
)
def test_invalid_production_trust(
    monkeypatch, key, fingerprint
):
    monkeypatch.setattr(
        module,
        "PRODUCTION_PUBLIC_KEY",
        key,
    )

    monkeypatch.setattr(
        module,
        "PRODUCTION_KEY_FINGERPRINT",
        fingerprint,
    )

    with pytest.raises(SignedReleaseError):
        module.production_trust()


def test_pinned_production_trust(monkeypatch):
    import hashlib
    import installer.release_trust as module

    expected = (
        "dbb033249e67f55622cf7927d9e20fc50"
        "f5752ed6a1821ea1725c693e9e6a84c"
    )

    trust = module.production_trust()

    assert len(trust.public_key) == 44
    assert trust.fingerprint == expected
    assert hashlib.sha256(
        trust.public_key
    ).hexdigest() == expected

    monkeypatch.setenv(
        "PRODUCTION_PUBLIC_KEY", "invalid"
    )
    monkeypatch.setenv(
        "PRODUCTION_KEY_FINGERPRINT", "invalid"
    )

    assert module.production_trust() == trust
