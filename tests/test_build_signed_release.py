import hashlib
import json
import subprocess

import pytest

from installer import signed_release as module
from installer import release_authentication as crypto
from installer.github_release import (
    ARCHIVE_NAME,
    MANIFEST_NAME,
    METADATA_NAME,
    GITHUB_API_URL,
    ReleaseAsset,
    _asset_url,
    parse_github_release,
)
from installer.signed_release import (
    SIGNATURE_NAME,
    ReleaseTrust,
    SignedReleaseError,
    prepare_signed_release,
    validate_trust,
    parse_signature_asset,
    download_signature,
)
import io
import tarfile
from email.message import Message

from installer import github_download as transport
from installer import release_archive as policy
from installer.release_manifest import (
    create_manifest,
    manifest_bytes,
)

VERSION = "1.0.0"
COMMIT = "a" * 40
REPOSITORY = "speedy005/speedy_oscam_build"

def digest(content):
    return hashlib.sha256(content).hexdigest()


class Response(io.BytesIO):
    def __init__(self, url, content):
        super().__init__(content)

        self.url = url
        self.headers = Message()
        self.headers["Content-Length"] = str(len(content))
        self.read_sizes = []

    def getcode(self):
        return 200

    def geturl(self):
        return self.url

    def read(self, size=-1):
        self.read_sizes.append(size)
        return super().read(size)


class Opener:
    def __init__(self, documents):
        self.documents = documents
        self.requests = []
        self.responses = []

    def open(self, request, timeout):
        url = request.full_url
        self.requests.append(url)

        if url not in self.documents:
            pytest.fail("Unexpected simulated request.")

        response = Response(
            url, self.documents[url]
        )

        self.responses.append(response)

        return response


@pytest.fixture(autouse=True)
def prohibit_network(monkeypatch):
    def forbidden():
        pytest.fail("Real network access prohibited.")

    monkeypatch.setattr(
        transport, "_create_opener", forbidden
    )


@pytest.fixture
def release(tmp_path):
    source = tmp_path / "source"
    source.mkdir()

    for name in policy.REQUIRED_FILES:
        path = source / name
        path.parent.mkdir(
            parents=True, exist_ok=True
        )

        path.write_bytes(
            b"1.0.0" + bytes([10])
            if name == "VERSION"
            else b"release content"
        )

    manifest = manifest_bytes(
        create_manifest(source)
    )

    buffer = io.BytesIO()

    with tarfile.open(
        fileobj=buffer, mode="w:gz"
    ) as archive:
        archive.add(
            source,
            arcname=policy.RELEASE_ROOT,
        )

    archive_bytes = buffer.getvalue()

    metadata = encode({
        "schema": 1,
        "repository": REPOSITORY,
        "version": VERSION,
        "commit": COMMIT,
        "archive_sha256": digest(archive_bytes),
        "manifest_sha256": digest(manifest),
    })

    assets = {
        ARCHIVE_NAME: archive_bytes,
        MANIFEST_NAME: manifest,
        METADATA_NAME: metadata,
    }

    documents = {
        _asset_url("v" + VERSION, name): content
        for name, content in assets.items()
    }

    documents[GITHUB_API_URL] = encode({
        "id": 123,
        "url": (
            "https://api.github.com/repos/"
            + REPOSITORY
            + "/releases/123"
        ),
        "tag_name": "v" + VERSION,
        "draft": False,
        "prerelease": False,
        "assets": [
            {
                "name": name,
                "state": "uploaded",
                "size": len(content),
                "browser_download_url": _asset_url(
                    "v" + VERSION, name
                ),
            }
            for name, content in assets.items()
        ],
    })

    control = tmp_path / "control"
    control.mkdir(mode=0o700)
    control.chmod(0o700)

    return control, documents, digest(metadata)


def encode(data):
    return json.dumps(data).encode("utf-8")


@pytest.fixture
def signed_release(release, tmp_path):
    control, documents, _ = release

    root = tmp_path / "test-signing"
    root.mkdir(mode=0o700)

    private = root / "private.pem"
    public = root / "public.der"
    metadata = root / "metadata.json"
    signature = root / "metadata.sig"

    executable = crypto._openssl_executable()

    def run(*args):
        subprocess.run(
            [executable, *args],
            check=True,
            timeout=10,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    metadata.write_bytes(
        documents[_asset_url(
            "v" + VERSION, METADATA_NAME
        )]
    )

    try:
        run(
            "genpkey",
            "-algorithm", "ED25519",
            "-out", str(private),
        )

        private.chmod(0o600)

        run(
            "pkey",
            "-in", str(private),
            "-pubout",
            "-outform", "DER",
            "-out", str(public),
        )

        run(
            "pkeyutl",
            "-sign",
            "-inkey", str(private),
            "-rawin",
            "-in", str(metadata),
            "-out", str(signature),
        )

        key = public.read_bytes()
        signed = signature.read_bytes()

    finally:
        private.unlink(missing_ok=True)

    url = _asset_url(
        "v" + VERSION, SIGNATURE_NAME
    )

    documents[url] = signed

    api = json.loads(
        documents[GITHUB_API_URL]
    )

    api["assets"].append({
        "name": SIGNATURE_NAME,
        "state": "uploaded",
        "size": len(signed),
        "browser_download_url": url,
    })

    documents[GITHUB_API_URL] = encode(api)

    trust = ReleaseTrust(
        public_key=key,
        fingerprint=hashlib.sha256(
            key
        ).hexdigest(),
    )

    return control, documents, trust


def prepare(signed_release, **kwargs):
    control, documents, trust = signed_release

    options = {
        "trust": trust,
        "opener": Opener(documents),
    }

    options.update(kwargs)

    return prepare_signed_release(
        control, **options
    )


def signature_url():
    return _asset_url(
        "v" + VERSION, SIGNATURE_NAME
    )


def archive_url():
    return _asset_url(
        "v" + VERSION, ARCHIVE_NAME
    )


def test_complete_signed_preparation(signed_release):
    control, _, trust = signed_release

    with prepare(signed_release) as result:
        assert result.prepared.release.version == VERSION

        assert result.prepared.metadata.commit == COMMIT

        assert result.authentication.key_fingerprint == (
            trust.fingerprint
        )

        assert result.prepared.verified.root.is_dir()

        assert result.installation_authorized is False
        assert result.prepared.installation_authorized is False

    assert list(control.iterdir()) == []


def test_signature_checked_before_archive(signed_release):
    _, documents, _ = signed_release

    opener = Opener(documents)
    events = []

    with prepare(
        signed_release,
        opener=opener,
        progress=lambda *args: events.append(args),
    ):
        pass

    assert opener.requests.index(
        signature_url()
    ) < opener.requests.index(archive_url())

    stages = [event[0] for event in events]

    assert stages.index(
        "signature_verified"
    ) < stages.index("archive_download")

    assert stages[-1] == "signed_release_verified"


def test_invalid_signature_stops_download(signed_release):
    control, documents, _ = signed_release

    documents[signature_url()] = b"x" * 64

    opener = Opener(documents)

    with pytest.raises(SignedReleaseError):
        with prepare(signed_release, opener=opener):
            pytest.fail("Invalid signature accepted.")

    assert archive_url() not in opener.requests

    assert _asset_url(
        "v" + VERSION, MANIFEST_NAME
    ) not in opener.requests

    assert list(control.iterdir()) == []


def test_modified_metadata_rejected(signed_release):
    _, documents, _ = signed_release

    url = _asset_url(
        "v" + VERSION, METADATA_NAME
    )

    documents[url] = documents[url].replace(
        b"a" * 40, b"b" * 40
    )

    opener = Opener(documents)

    with pytest.raises(SignedReleaseError):
        with prepare(signed_release, opener=opener):
            pytest.fail("Modified metadata accepted.")

    assert archive_url() not in opener.requests


def test_untrusted_key_before_network(signed_release):
    _, documents, trust = signed_release

    invalid = ReleaseTrust(
        public_key=trust.public_key,
        fingerprint="0" * 64,
    )

    opener = Opener(documents)

    with pytest.raises(SignedReleaseError):
        with prepare(
            signed_release,
            trust=invalid,
            opener=opener,
        ):
            pytest.fail("Untrusted key accepted.")

    assert opener.requests == []


@pytest.mark.parametrize(
    "trust", [None, {}, "invalid"]
)
def test_missing_trust(signed_release, trust):
    _, documents, _ = signed_release
    opener = Opener(documents)

    with pytest.raises(SignedReleaseError):
        with prepare(
            signed_release,
            trust=trust,
            opener=opener,
        ):
            pytest.fail("Missing trust accepted.")

    assert opener.requests == []


def test_uppercase_trust_fingerprint(signed_release):
    _, _, trust = signed_release

    result = validate_trust(
        ReleaseTrust(
            trust.public_key,
            trust.fingerprint.upper(),
        )
    )

    assert result == trust


@pytest.mark.parametrize(
    "change",
    [
        "missing",
        "duplicate",
        "unavailable",
        "wrong_size",
        "boolean_size",
        "wrong_url",
    ],
)
def test_invalid_signature_asset(
    signed_release, change
):
    _, documents, _ = signed_release

    api = json.loads(
        documents[GITHUB_API_URL]
    )

    asset = api["assets"][-1]

    if change == "missing":
        api["assets"].pop()

    elif change == "duplicate":
        api["assets"].append(asset.copy())

    elif change == "unavailable":
        asset["state"] = "new"

    elif change == "wrong_size":
        asset["size"] = 63

    elif change == "boolean_size":
        asset["size"] = True

    elif change == "wrong_url":
        asset["browser_download_url"] = (
            "https://example.com/signature"
        )

    documents[GITHUB_API_URL] = encode(api)

    opener = Opener(documents)

    with pytest.raises(SignedReleaseError):
        with prepare(signed_release, opener=opener):
            pytest.fail("Invalid signature asset accepted.")

    assert opener.requests == [GITHUB_API_URL]


@pytest.mark.parametrize(
    "installed", ["1.0.0", "2.0.0", "1.0.1"]
)
def test_non_newer_release_rejected(
    signed_release, installed
):
    _, documents, _ = signed_release
    opener = Opener(documents)

    with pytest.raises(
        SignedReleaseError,
        match="not newer",
    ):
        with prepare(
            signed_release,
            installed_version=installed,
            opener=opener,
        ):
            pytest.fail("Non-newer release accepted.")

    assert opener.requests == [GITHUB_API_URL]


def test_newer_release_accepted(signed_release):
    with prepare(
        signed_release,
        installed_version="0.1.0",
        expected_version=VERSION,
        expected_commit=COMMIT,
    ) as result:
        assert result.prepared.release.version == VERSION


@pytest.mark.parametrize(
    "field,value",
    [
        ("expected_version", "2.0.0"),
        ("expected_version", "invalid"),
        ("expected_commit", "b" * 40),
        ("expected_commit", "master"),
        ("installed_version", "invalid"),
        ("progress", "invalid"),
    ],
)
def test_invalid_expectations(
    signed_release, field, value
):
    _, documents, _ = signed_release
    opener = Opener(documents)

    with pytest.raises(SignedReleaseError):
        with prepare(
            signed_release,
            opener=opener,
            **{field: value},
        ):
            pytest.fail("Invalid expectation accepted.")

    assert archive_url() not in opener.requests


def test_truncated_signature(signed_release):
    _, documents, _ = signed_release

    documents[signature_url()] = (
        documents[signature_url()][:-1]
    )

    with pytest.raises(SignedReleaseError):
        with prepare(signed_release):
            pytest.fail("Truncated signature accepted.")


def test_release_identity_mismatch(signed_release):
    _, documents, _ = signed_release

    raw = documents[GITHUB_API_URL]
    release = parse_github_release(raw)

    from dataclasses import replace

    with pytest.raises(SignedReleaseError):
        parse_signature_asset(
            raw,
            replace(release, release_id=999),
        )


def test_direct_signature_wrong_url(signed_release):
    _, documents, _ = signed_release

    opener = Opener(documents)

    asset = ReleaseAsset(
        SIGNATURE_NAME,
        "https://example.com/signature",
        64,
    )

    with pytest.raises(SignedReleaseError):
        download_signature(
            asset, VERSION, opener=opener
        )

    assert opener.requests == []


def test_metadata_changed_between_requests(
    signed_release
):
    control, documents, _ = signed_release

    url = _asset_url(
        "v" + VERSION, METADATA_NAME
    )

    class ChangedOpener(Opener):
        def open(self, request, timeout):
            if (
                request.full_url == url
                and url in self.requests
            ):
                self.documents[url] = (
                    self.documents[url].replace(
                        b"a" * 40, b"b" * 40
                    )
                )

            return super().open(request, timeout)

    opener = ChangedOpener(documents)

    with pytest.raises(SignedReleaseError):
        with prepare(signed_release, opener=opener):
            pytest.fail("Changed metadata accepted.")

    assert archive_url() not in opener.requests
    assert list(control.iterdir()) == []


def test_release_changed_between_requests(
    signed_release
):
    control, documents, _ = signed_release

    class ChangedOpener(Opener):
        def open(self, request, timeout):
            if (
                request.full_url == GITHUB_API_URL
                and GITHUB_API_URL in self.requests
            ):
                api = json.loads(
                    self.documents[GITHUB_API_URL]
                )

                api["id"] = 999

                api["url"] = api["url"].rsplit(
                    "/", 1
                )[0] + "/999"

                self.documents[GITHUB_API_URL] = (
                    encode(api)
                )

            return super().open(request, timeout)

    with pytest.raises(SignedReleaseError):
        with prepare(
            signed_release,
            opener=ChangedOpener(documents),
        ):
            pytest.fail("Changed release accepted.")

    assert list(control.iterdir()) == []


def test_archive_corruption_after_authentication(
    signed_release
):
    control, documents, _ = signed_release

    original = documents[archive_url()]

    documents[archive_url()] = (
        bytes([original[0] ^ 1]) + original[1:]
    )

    with pytest.raises(SignedReleaseError):
        with prepare(signed_release):
            pytest.fail("Corrupted archive accepted.")

    assert list(control.iterdir()) == []


def test_consumer_failure_cleanup(signed_release):
    control, _, _ = signed_release

    with pytest.raises(
        RuntimeError, match="consumer failure"
    ):
        with prepare(signed_release):
            raise RuntimeError("consumer failure")

    assert list(control.iterdir()) == []


def test_existing_installation_preserved(
    signed_release, tmp_path
):
    installed = tmp_path / "speedy_oscam_build"
    installed.mkdir()

    marker = installed / "VERSION"
    marker.write_bytes(b"existing installation")

    with prepare(signed_release):
        pass

    assert marker.read_bytes() == (
        b"existing installation"
    )



# Common secure release entry point integration tests.

from installer import secure_release as secure
from installer.github_tag import (
    API_ROOT,
    tag_reference_url,
)
from installer.release_trust import (
    production_trust,
)


@pytest.fixture
def secure_fixture(signed_release, monkeypatch):
    control, documents, trust = signed_release

    monkeypatch.setattr(
        secure,
        "production_trust",
        lambda: trust,
    )

    url = tag_reference_url(VERSION)

    documents[url] = encode({
        "ref": "refs/tags/v" + VERSION,
        "url": url,
        "object": {
            "type": "commit",
            "sha": COMMIT,
            "url": (
                API_ROOT
                + "/git/commits/"
                + COMMIT
            ),
        },
    })

    return control, documents, trust


def secure_prepare(fixture, **kwargs):
    control, documents, _ = fixture

    options = {
        "opener": Opener(documents),
    }

    options.update(kwargs)

    return secure.prepare_secure_release(
        control,
        **options,
    )


def test_secure_complete_preparation(secure_fixture):
    control, _, trust = secure_fixture

    with secure_prepare(secure_fixture) as result:
        assert result.tag.commit == COMMIT

        assert result.signed.authentication.key_fingerprint == (
            trust.fingerprint
        )

        assert result.signed.prepared.verified.root.is_dir()

        assert result.installation_authorized is False

    assert list(control.iterdir()) == []


def test_secure_tag_checked_twice(secure_fixture):
    _, documents, _ = secure_fixture
    opener = Opener(documents)

    with secure_prepare(
        secure_fixture,
        opener=opener,
    ):
        pass

    url = tag_reference_url(VERSION)

    assert opener.requests.count(url) == 2

    assert opener.requests.index(url) < (
        opener.requests.index(archive_url())
    )

    assert opener.requests[-1] == url


def test_secure_progress_order(secure_fixture):
    events = []

    with secure_prepare(
        secure_fixture,
        progress=lambda *args: events.append(args),
    ):
        pass

    stages = [event[0] for event in events]

    assert stages.index("signature_verified") < (
        stages.index("github_tag_verification")
    )

    assert stages.index("github_tag_verified") < (
        stages.index("archive_download")
    )

    assert stages.index("signed_release_verified") < (
        stages.index("github_tag_revalidation")
    )

    assert stages[-1] == "secure_release_verified"


def test_secure_missing_production_trust(
    secure_fixture, monkeypatch
):
    import installer.release_trust as trust_config
    monkeypatch.setattr(
        trust_config, "PRODUCTION_PUBLIC_KEY", None
    )
    monkeypatch.setattr(
        trust_config, "PRODUCTION_KEY_FINGERPRINT", None
    )

    control, documents, _ = secure_fixture

    monkeypatch.setattr(
        secure,
        "production_trust",
        production_trust,
    )

    opener = Opener(documents)

    with pytest.raises(secure.SecureReleaseError):
        with secure_prepare(
            secure_fixture,
            opener=opener,
        ):
            pytest.fail("Missing trust accepted.")

    assert opener.requests == []
    assert list(control.iterdir()) == []


def test_secure_unsafe_directory(secure_fixture):
    control, documents, _ = secure_fixture
    control.chmod(0o755)

    opener = Opener(documents)

    with pytest.raises(secure.SecureReleaseError):
        with secure_prepare(
            secure_fixture,
            opener=opener,
        ):
            pytest.fail("Unsafe directory accepted.")

    assert opener.requests == []


def test_secure_wrong_tag_commit(secure_fixture):
    control, documents, _ = secure_fixture

    url = tag_reference_url(VERSION)

    document = json.loads(documents[url])

    document["object"]["sha"] = "b" * 40

    document["object"]["url"] = (
        API_ROOT + "/git/commits/" + "b" * 40
    )

    documents[url] = encode(document)

    opener = Opener(documents)

    with pytest.raises(secure.SecureReleaseError):
        with secure_prepare(
            secure_fixture,
            opener=opener,
        ):
            pytest.fail("Wrong tag accepted.")

    assert archive_url() not in opener.requests
    assert list(control.iterdir()) == []


def test_secure_changed_tag_after_download(
    secure_fixture
):
    control, documents, _ = secure_fixture
    url = tag_reference_url(VERSION)

    class ChangedOpener(Opener):
        def open(self, request, timeout):
            if (
                request.full_url == url
                and url in self.requests
            ):
                document = json.loads(
                    self.documents[url]
                )

                document["object"]["sha"] = (
                    "b" * 40
                )

                document["object"]["url"] = (
                    API_ROOT
                    + "/git/commits/"
                    + "b" * 40
                )

                self.documents[url] = encode(
                    document
                )

            return super().open(
                request, timeout
            )

    opener = ChangedOpener(documents)

    with pytest.raises(secure.SecureReleaseError):
        with secure_prepare(
            secure_fixture,
            opener=opener,
        ):
            pytest.fail("Changed tag accepted.")

    assert archive_url() in opener.requests
    assert list(control.iterdir()) == []


def test_secure_invalid_signature(secure_fixture):
    control, documents, _ = secure_fixture

    documents[signature_url()] = b"x" * 64

    opener = Opener(documents)

    with pytest.raises(secure.SecureReleaseError):
        with secure_prepare(
            secure_fixture,
            opener=opener,
        ):
            pytest.fail("Invalid signature accepted.")

    assert tag_reference_url(VERSION) not in (
        opener.requests
    )

    assert archive_url() not in opener.requests
    assert list(control.iterdir()) == []


def test_secure_corrupted_archive(secure_fixture):
    control, documents, _ = secure_fixture

    content = documents[archive_url()]

    documents[archive_url()] = (
        bytes([content[0] ^ 1]) + content[1:]
    )

    with pytest.raises(secure.SecureReleaseError):
        with secure_prepare(secure_fixture):
            pytest.fail("Corrupted archive accepted.")

    assert list(control.iterdir()) == []


@pytest.mark.parametrize(
    "installed",
    ["1.0.0", "2.0.0", "1.0.1"],
)
def test_secure_downgrade_protection(
    secure_fixture, installed
):
    _, documents, _ = secure_fixture
    opener = Opener(documents)

    with pytest.raises(secure.SecureReleaseError):
        with secure_prepare(
            secure_fixture,
            installed_version=installed,
            opener=opener,
        ):
            pytest.fail("Non-newer release accepted.")

    assert archive_url() not in opener.requests


def test_secure_newer_version(secure_fixture):
    with secure_prepare(
        secure_fixture,
        installed_version="0.1.0",
        expected_version=VERSION,
        expected_commit=COMMIT,
    ) as result:
        assert result.tag.version == VERSION


def test_secure_invalid_progress(secure_fixture):
    _, documents, _ = secure_fixture
    opener = Opener(documents)

    with pytest.raises(secure.SecureReleaseError):
        with secure_prepare(
            secure_fixture,
            progress="invalid",
            opener=opener,
        ):
            pytest.fail("Invalid callback accepted.")

    assert opener.requests == []


def test_secure_consumer_failure(secure_fixture):
    control, _, _ = secure_fixture

    with pytest.raises(
        RuntimeError, match="consumer failure"
    ):
        with secure_prepare(secure_fixture):
            raise RuntimeError("consumer failure")

    assert list(control.iterdir()) == []


def test_secure_existing_data_preserved(
    secure_fixture, tmp_path
):
    runtime = tmp_path / "runtime"
    runtime.mkdir()

    settings = runtime / "settings.json"
    settings.write_bytes(b'{"preserve":true}')

    with secure_prepare(secure_fixture):
        pass

    assert settings.read_bytes() == (
        b'{"preserve":true}'
    )


def test_secure_no_caller_trust_override(
    secure_fixture
):
    control, documents, trust = secure_fixture
    opener = Opener(documents)

    with pytest.raises(TypeError):
        secure.prepare_secure_release(
            control,
            trust=trust,
            opener=opener,
        )

    assert opener.requests == []


def test_invalid_identity_callback(signed_release):
    _, documents, _ = signed_release
    opener = Opener(documents)

    with pytest.raises(SignedReleaseError):
        with prepare(
            signed_release,
            identity_check="invalid",
            opener=opener,
        ):
            pytest.fail("Invalid callback accepted.")

    assert opener.requests == []


def test_independent_authenticated_release_identity(signed_release):
    from dataclasses import replace
    from unittest.mock import patch
    from types import SimpleNamespace

    from installer.signed_release import (
        SignedReleaseError,
        verify_authenticated_release_identity,
    )

    with prepare(signed_release) as evidence:

        prepared = evidence.prepared
        metadata = prepared.metadata
        verified = prepared.verified
        expectation = verified.expectation

        with pytest.raises(SignedReleaseError):
            verify_authenticated_release_identity(evidence)

        print("PASSED: Foreign key rejected by production trust.")

        candidates = [
            item for item in signed_release
            if hasattr(item, "public_key")
            and hasattr(item, "fingerprint")
        ]

        assert len(candidates) == 1, (
            "Unique fixture trust required."
        )

        trust = candidates[0]

        assert (
            trust.fingerprint
            == evidence.authentication.key_fingerprint
        )

        print("PASSED: Actual fixture trust identified.")

        with patch(
            "installer.release_trust.production_trust",
            return_value=trust,
        ):

            assert (
                verify_authenticated_release_identity(evidence)
                == metadata
            )

            print("PASSED: Independent authenticated identity.")

            invalid = (
                (
                    "Release authorization",
                    replace(
                        evidence,
                        installation_authorized=True,
                    ),
                ),
                (
                    "Preparation authorization",
                    replace(
                        evidence,
                        prepared=replace(
                            prepared,
                            installation_authorized=True,
                        ),
                    ),
                ),
                (
                    "Foreign commit",
                    replace(
                        evidence,
                        prepared=replace(
                            prepared,
                            metadata=replace(
                                metadata,
                                commit=(
                                    "a" * 40
                                    if metadata.commit != "a" * 40
                                    else "b" * 40
                                ),
                            ),
                        ),
                    ),
                ),
                (
                    "Foreign archive digest",
                    replace(
                        evidence,
                        prepared=replace(
                            prepared,
                            verified=replace(
                                verified,
                                expectation=replace(
                                    expectation,
                                    archive_sha256="0" * 64,
                                ),
                            ),
                        ),
                    ),
                ),
                (
                    "Foreign manifest digest",
                    replace(
                        evidence,
                        prepared=replace(
                            prepared,
                            verified=replace(
                                verified,
                                expectation=replace(
                                    expectation,
                                    manifest_sha256="0" * 64,
                                ),
                            ),
                        ),
                    ),
                ),
                (
                    "Foreign release version",
                    replace(
                        evidence,
                        prepared=replace(
                            prepared,
                            release=replace(
                                prepared.release,
                                version="99.0.0",
                            ),
                        ),
                    ),
                ),
                (
                    "Foreign manifest version",
                    replace(
                        evidence,
                        prepared=replace(
                            prepared,
                            verified=replace(
                                verified,
                                manifest=replace(
                                    verified.manifest,
                                    version="99.0.0",
                                ),
                            ),
                        ),
                    ),
                ),
                (
                    "Missing original signature",
                    replace(
                        evidence,
                        authentication=replace(
                            evidence.authentication,
                            signature=b"",
                        ),
                    ),
                ),
                (
                    "Manipulated signed metadata",
                    replace(
                        evidence,
                        authentication=replace(
                            evidence.authentication,
                            content=(
                                evidence.authentication.content
                                + b" "
                            ),
                        ),
                    ),
                ),
                (
                    "Unsupported evidence",
                    SimpleNamespace(prepared=prepared),
                ),
            )

            for name, candidate in invalid:
                with pytest.raises(SignedReleaseError):
                    verify_authenticated_release_identity(
                        candidate
                    )

                print("PASSED: Rejected", name)

            assert (
                verify_authenticated_release_identity(evidence)
                == metadata
            )

            print("PASSED: Original evidence remains valid.")


def test_authenticated_release_inventory_integrity(signed_release):
    from dataclasses import replace
    from unittest.mock import patch
    import hashlib

    from installer.signed_release import (
        SignedReleaseError,
        verify_authenticated_release_inventory,
    )

    from installer.release_manifest import manifest_bytes

    _, _, trust = signed_release

    with prepare(signed_release) as evidence:

        prepared = evidence.prepared
        verified = prepared.verified
        manifest = verified.manifest
        root = verified.root

        with pytest.raises(SignedReleaseError):
            verify_authenticated_release_inventory(evidence)

        print("PASSED: Foreign production trust rejected.")

        with patch(
            "installer.release_trust.production_trust",
            return_value=trust,
        ):

            actual = verify_authenticated_release_inventory(
                evidence
            )

            assert hashlib.sha256(
                manifest_bytes(actual)
            ).hexdigest() == (
                verified.expectation.manifest_sha256
            )

            print("PASSED: Authenticated inventory verified.")

            record = manifest.files[0]

            wrong_digest = (
                "a" * 64
                if record.sha256 != "a" * 64
                else "b" * 64
            )

            forged_record = replace(
                record,
                sha256=wrong_digest,
            )

            forged_manifest = replace(
                manifest,
                files=(forged_record,) + manifest.files[1:],
            )

            forged_evidence = replace(
                evidence,
                prepared=replace(
                    prepared,
                    verified=replace(
                        verified,
                        manifest=forged_manifest,
                    ),
                ),
            )

            with pytest.raises(
                SignedReleaseError,
                match="Authenticated manifest digest mismatch",
            ):
                verify_authenticated_release_inventory(
                    forged_evidence
                )

            print("PASSED: Forged manifest rejected.")

            target = root / record.path
            original_content = target.read_bytes()

            try:
                target.write_bytes(
                    original_content + b"tampered"
                )

                with pytest.raises(SignedReleaseError):
                    verify_authenticated_release_inventory(
                        evidence
                    )

                print("PASSED: Modified release file rejected.")

                if original_content:
                    target.write_bytes(
                        bytes([original_content[0] ^ 1])
                        + original_content[1:]
                    )

                    with pytest.raises(SignedReleaseError):
                        verify_authenticated_release_inventory(
                            evidence
                        )

                    print("PASSED: Same-size manipulation rejected.")

                target.unlink()

                with pytest.raises(SignedReleaseError):
                    verify_authenticated_release_inventory(
                        evidence
                    )

                print("PASSED: Missing release file rejected.")

            finally:
                target.write_bytes(original_content)

            unexpected = root / "unexpected-evidence.txt"

            assert not unexpected.exists()

            try:
                unexpected.write_bytes(b"unexpected")

                with pytest.raises(SignedReleaseError):
                    verify_authenticated_release_inventory(
                        evidence
                    )

                print("PASSED: Unexpected file rejected.")

            finally:
                unexpected.unlink(missing_ok=True)

            try:
                target.unlink()
                target.symlink_to("/dev/null")

                with pytest.raises(SignedReleaseError):
                    verify_authenticated_release_inventory(
                        evidence
                    )

                print("PASSED: Symbolic link rejected.")

            finally:
                target.unlink(missing_ok=True)
                target.write_bytes(original_content)

            restored = verify_authenticated_release_inventory(
                evidence
            )

            assert manifest_bytes(restored) == manifest_bytes(
                manifest
            )

            print("PASSED: Restored inventory verified.")


def test_authenticated_installation_inventory_binding(
    signed_release,
    tmp_path,
):
    import shutil
    from unittest.mock import patch

    from app.core.installation_layout import (
        InstallationLayout,
        PRODUCTION_INSTALLATION_MARKER,
        publish_production_installation_marker,
    )

    from installer.signed_release import (
        SignedReleaseError,
        verify_authenticated_installation_inventory,
    )

    from installer.release_manifest import manifest_bytes

    from updater.isolated_release_exchange import (
        _capture_transaction_marker,
    )

    _, _, trust = signed_release

    with prepare(signed_release) as evidence:

        verified = evidence.prepared.verified

        program = tmp_path / "speedy_oscam_build"
        runtime = tmp_path / "runtime"

        shutil.copytree(verified.root, program)
        runtime.mkdir(mode=0o700)

        layout = InstallationLayout(program, runtime)

        publish_production_installation_marker(
            layout,
            confirmed=True,
        )

        marker_evidence = _capture_transaction_marker(
            layout,
            confirmed=True,
        )

        marker = program / PRODUCTION_INSTALLATION_MARKER

        marker_content = marker.read_bytes()

        def verify(candidate=marker_evidence):
            return verify_authenticated_installation_inventory(
                evidence,
                layout,
                candidate,
            )

        with pytest.raises(SignedReleaseError):
            verify()

        print("PASSED: Foreign production trust rejected.")

        with patch(
            "installer.release_trust.production_trust",
            return_value=trust,
        ):

            actual = verify()

            assert manifest_bytes(actual) == manifest_bytes(
                verified.manifest
            )

            print("PASSED: Authenticated installed inventory.")

            with pytest.raises(SignedReleaseError):
                verify(None)

            print("PASSED: Missing marker evidence rejected.")

            wrong_evidence = (
                layout.program_root,
                tmp_path / "other-runtime",
                marker_evidence[2],
            )

            with pytest.raises(SignedReleaseError):
                verify(wrong_evidence)

            print("PASSED: Foreign runtime binding rejected.")

            record = verified.manifest.files[0]
            target = program / record.path
            content = target.read_bytes()

            try:
                target.write_bytes(content + b"tampered")

                with pytest.raises(SignedReleaseError):
                    verify()

                print("PASSED: Installed file manipulation rejected.")

            finally:
                target.write_bytes(content)

            unexpected = program / "unexpected-evidence.txt"

            try:
                unexpected.write_bytes(b"unexpected")

                with pytest.raises(SignedReleaseError):
                    verify()

                print("PASSED: Unexpected installed file rejected.")

            finally:
                unexpected.unlink(missing_ok=True)

            assert manifest_bytes(verify()) == manifest_bytes(
                verified.manifest
            )

            print("PASSED: Restored installed inventory verified.")

            assert marker.read_bytes() == marker_content

            replacement = program / ".marker-replacement"

            replacement.write_bytes(marker_content)
            replacement.chmod(0o600)
            replacement.replace(marker)

            with pytest.raises(SignedReleaseError):
                verify()

            print("PASSED: Identical marker replacement rejected.")

            marker.unlink()

            with pytest.raises(SignedReleaseError):
                verify()

            print("PASSED: Missing marker rejected.")

            assert list(runtime.iterdir()) == []

            print("PASSED: Runtime directory unchanged.")
