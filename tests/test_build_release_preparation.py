import hashlib
import io
import json
import tarfile
from email.message import Message

import pytest

from installer import github_download as transport
from installer import release_archive as policy
from installer.github_release import (
    ARCHIVE_NAME,
    MANIFEST_NAME,
    METADATA_NAME,
    GITHUB_API_URL,
    ReleaseAsset,
    _asset_url,
)
from installer.release_manifest import (
    create_manifest,
    manifest_bytes,
)
from installer.release_preparation import (
    ReleasePreparationError,
    prepare_release,
)


VERSION = "1.0.0"
COMMIT = "a" * 40
REPOSITORY = "speedy005/speedy_oscam_build"


def digest(content):
    return hashlib.sha256(content).hexdigest()


def encode(data):
    return json.dumps(data).encode("utf-8")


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


def prepare(release, **kwargs):
    control, documents, expected = release

    options = {
        "expected_metadata_sha256": expected,
        "opener": Opener(documents),
    }

    options.update(kwargs)

    return prepare_release(control, **options)


def test_complete_preparation(release):
    control, _, _ = release

    with prepare(release) as result:
        assert result.release.version == VERSION
        assert result.metadata.commit == COMMIT
        assert result.verified.root.is_dir()
        assert result.installation_authorized is False

        for record in result.verified.manifest.files:
            assert digest(
                (result.verified.root / record.path)
                .read_bytes()
            ) == record.sha256

    assert list(control.iterdir()) == []


def test_download_order(release):
    _, documents, _ = release
    opener = Opener(documents)

    with prepare(release, opener=opener):
        pass

    assert opener.requests == [
        GITHUB_API_URL,
        _asset_url("v" + VERSION, METADATA_NAME),
        _asset_url("v" + VERSION, MANIFEST_NAME),
        _asset_url("v" + VERSION, ARCHIVE_NAME),
    ]


def test_archive_streamed_in_chunks(
    release, monkeypatch
):
    _, documents, _ = release
    opener = Opener(documents)

    monkeypatch.setattr(
        transport, "CHUNK_SIZE", 32
    )

    with prepare(release, opener=opener):
        pass

    archive_response = opener.responses[-1]

    assert len(archive_response.read_sizes) > 2
    assert all(
        0 < size <= 32
        for size in archive_response.read_sizes
    )


def test_progress_events(release):
    events = []

    with prepare(
        release,
        progress=lambda *args: events.append(args),
    ):
        pass

    stages = [event[0] for event in events]

    assert stages[0] == "release_metadata"
    assert "manifest_download" in stages
    assert "archive_download" in stages
    assert stages[-1] == "release_verified"

    archive_events = [
        (done, total)
        for stage, done, total in events
        if stage == "archive_download"
        and done is not None
    ]

    assert archive_events[0][0] == 0
    assert archive_events[-1][0] == (
        archive_events[-1][1]
    )


def test_expected_version_and_commit(release):
    with prepare(
        release,
        expected_version=VERSION,
        expected_commit=COMMIT,
    ) as result:
        assert result.metadata.commit == COMMIT


@pytest.mark.parametrize(
    "field,value",
    [
        ("expected_version", "2.0.0"),
        ("expected_commit", "b" * 40),
        ("expected_metadata_sha256", "0" * 64),
        ("expected_metadata_sha256", None),
        ("expected_metadata_sha256", "invalid"),
        ("progress", "invalid"),
    ],
)
def test_invalid_expectations(release, field, value):
    control, _, _ = release

    with pytest.raises(ReleasePreparationError):
        with prepare(release, **{field: value}):
            pytest.fail("Invalid release accepted.")

    assert list(control.iterdir()) == []


@pytest.mark.parametrize(
    "name",
    [METADATA_NAME, MANIFEST_NAME, ARCHIVE_NAME],
)
def test_corrupted_download(release, name):
    control, documents, _ = release
    url = _asset_url("v" + VERSION, name)

    content = documents[url]

    documents[url] = (
        bytes([content[0] ^ 1]) + content[1:]
    )

    with pytest.raises(ReleasePreparationError):
        with prepare(release):
            pytest.fail("Corrupted release accepted.")

    assert list(control.iterdir()) == []


@pytest.mark.parametrize(
    "name",
    [METADATA_NAME, MANIFEST_NAME, ARCHIVE_NAME],
)
def test_truncated_download(release, name):
    control, documents, _ = release
    url = _asset_url("v" + VERSION, name)

    documents[url] = documents[url][:-1]

    with pytest.raises(ReleasePreparationError):
        with prepare(release):
            pytest.fail("Incomplete release accepted.")

    assert list(control.iterdir()) == []


def test_manifest_failure_stops_archive_download(release):
    _, documents, _ = release

    url = _asset_url("v" + VERSION, MANIFEST_NAME)
    documents[url] = b"invalid"

    opener = Opener(documents)

    with pytest.raises(ReleasePreparationError):
        with prepare(release, opener=opener):
            pytest.fail("Invalid manifest accepted.")

    assert _asset_url(
        "v" + VERSION, ARCHIVE_NAME
    ) not in opener.requests


def test_metadata_failure_stops_other_downloads(release):
    _, documents, _ = release
    opener = Opener(documents)

    with pytest.raises(ReleasePreparationError):
        with prepare(
            release,
            opener=opener,
            expected_metadata_sha256="0" * 64,
        ):
            pytest.fail("Untrusted metadata accepted.")

    assert len(opener.requests) == 2


def test_invalid_api_response(release):
    control, documents, _ = release

    documents[GITHUB_API_URL] = b"invalid"

    with pytest.raises(ReleasePreparationError):
        with prepare(release):
            pytest.fail("Invalid API response accepted.")

    assert list(control.iterdir()) == []


def test_unsafe_control_directory(release):
    control, documents, _ = release
    control.chmod(0o755)

    opener = Opener(documents)

    with pytest.raises(ReleasePreparationError):
        with prepare(release, opener=opener):
            pytest.fail("Unsafe directory accepted.")

    assert opener.requests == []


def test_consumer_failure_cleanup(release):
    control, _, _ = release

    with pytest.raises(
        RuntimeError, match="consumer failure"
    ):
        with prepare(release):
            raise RuntimeError("consumer failure")

    assert list(control.iterdir()) == []


def test_existing_installation_preserved(
    release, tmp_path
):
    installed = tmp_path / "speedy_oscam_build"
    installed.mkdir()

    marker = installed / "VERSION"
    marker.write_bytes(b"existing installation")

    with prepare(release):
        assert marker.read_bytes() == (
            b"existing installation"
        )

    assert marker.read_bytes() == (
        b"existing installation"
    )


def test_runtime_data_preserved(release, tmp_path):
    runtime = tmp_path / "runtime"
    runtime.mkdir()

    config = runtime / "settings.json"
    config.write_bytes(b'{"preserve":true}')

    with prepare(release):
        pass

    assert config.read_bytes() == (
        b'{"preserve":true}'
    )


def test_responses_closed(release):
    _, documents, _ = release
    opener = Opener(documents)

    with prepare(release, opener=opener):
        pass

    assert all(
        response.closed
        for response in opener.responses
    )


def test_stream_requires_checksum(release):
    control, documents, _ = release

    url = _asset_url("v" + VERSION, ARCHIVE_NAME)

    asset = ReleaseAsset(
        name=ARCHIVE_NAME,
        url=url,
        size=len(documents[url]),
    )

    opener = Opener(documents)

    with pytest.raises(transport.DownloadError):
        transport.download_asset_to_storage(
            asset,
            VERSION,
            control,
            expected_sha256=None,
            opener=opener,
        )

    assert opener.requests == []


def test_stream_failure_removes_partial_file(
    release, monkeypatch
):
    control, documents, _ = release

    url = _asset_url("v" + VERSION, ARCHIVE_NAME)

    asset = ReleaseAsset(
        name=ARCHIVE_NAME,
        url=url,
        size=len(documents[url]),
    )

    class InterruptedResponse(Response):
        def read(self, size=-1):
            if self.read_sizes:
                raise OSError("Simulated interruption")

            return super().read(size)

    class InterruptedOpener:
        def open(self, request, timeout):
            return InterruptedResponse(
                url, documents[url]
            )

    monkeypatch.setattr(
        transport, "CHUNK_SIZE", 8
    )

    from installer.download_storage import (
        DownloadStorageError,
    )

    with pytest.raises((
        transport.DownloadError,
        DownloadStorageError,
    )):
        transport.download_asset_to_storage(
            asset,
            VERSION,
            control,
            expected_sha256=digest(documents[url]),
            opener=InterruptedOpener(),
        )

    assert list(control.iterdir()) == []
