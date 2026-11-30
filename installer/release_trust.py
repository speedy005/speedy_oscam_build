"""Pinned production trust configuration."""

from installer.signed_release import (
    ReleaseTrust,
    SignedReleaseError,
    validate_trust,
)


# Provision only during controlled production release setup.
# Never load replacement trust keys from GitHub or environment.
PRODUCTION_PUBLIC_KEY = bytes.fromhex("302a300506032b6570032100fdabdbfae1ef28d5104b6628bac38f1b9bd6a3d1017d3ca1a3469cfa8f6b1144")
PRODUCTION_KEY_FINGERPRINT = 'dbb033249e67f55622cf7927d9e20fc50f5752ed6a1821ea1725c693e9e6a84c'


def production_trust():
    """Fail closed until the production key is provisioned."""

    if (
        PRODUCTION_PUBLIC_KEY is None
        or PRODUCTION_KEY_FINGERPRINT is None
    ):
        raise SignedReleaseError(
            "Production release trust is not configured."
        )

    return validate_trust(
        ReleaseTrust(
            public_key=PRODUCTION_PUBLIC_KEY,
            fingerprint=PRODUCTION_KEY_FINGERPRINT,
        )
    )
