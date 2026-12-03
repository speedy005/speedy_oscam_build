"""Verify supported source releases against pinned signature evidence."""

from dataclasses import replace
import hashlib
import hmac
import json

from installer.github_release import parse_release_metadata
from installer.release_authentication import authenticate_metadata
from installer.release_trust import production_trust
from installer.release_verification import verify_manifest_document


# The audited backport consists of the signed 0.1.1 archive plus the
# specific authenticated 0.1.2 files recorded in the packaging checkpoint.
_BASE_COMMIT = "ad1fcf78fbc9bee9d540aee072dadd258d7fc947"
_BASE_MANIFEST = "800d313ac3d87530f18bae9dee1b2f7ea70d8dfcf2fd2a1da0f368bcb9697cfe"
_BACKPORT_MANIFEST = "87b184b4978d83ca53daeb0f8488e794248d1d91e7d655b604c0b5a38703cf9f"


def verify_update_baseline(document, metadata, signature):
    """Return signed source identity and the approved local manifest."""
    trust = production_trust()
    authenticated = authenticate_metadata(
        metadata, signature, trust.public_key, trusted_fingerprint=trust.fingerprint
    )
    version = json.loads(authenticated.content).get("version")
    if version not in ("0.1.1", "0.1.2"):
        raise ValueError("Unsupported update baseline.")
    published = parse_release_metadata(authenticated.content, version)
    expectation = published.expectation
    is_backport = (
        type(document) is bytes
        and published.commit == _BASE_COMMIT
        and expectation.manifest_sha256 == _BASE_MANIFEST
        and hmac.compare_digest(hashlib.sha256(document).hexdigest(), _BACKPORT_MANIFEST)
    )
    if is_backport:
        expectation = replace(expectation, manifest_sha256=_BACKPORT_MANIFEST)
    return published.commit, verify_manifest_document(document, expectation)
