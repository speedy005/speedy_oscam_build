import io
import json
from email.message import Message

import pytest

from installer import github_download as transport
from installer import github_tag as module

from installer.github_tag import (
    API_ROOT,
    GitHubTagError,
    resolve_release_tag,
    verify_release_tag,
    tag_reference_url,
    tag_object_url,
)


VERSION = "1.0.0"
COMMIT = "a" * 40
TAG_SHA = "b" * 40


class Response(io.BytesIO):
    def __init__(self, url, document):
        super().__init__(
            json.dumps(document).encode("utf-8")
        )

        self.url = url
        self.headers = Message()

    def getcode(self):
        return 200

    def geturl(self):
        return self.url


class Opener:
    def __init__(self, documents):
        self.documents = documents
        self.requests = []

    def open(self, request, timeout):
        url = request.full_url
        self.requests.append(url)

        if url not in self.documents:
            pytest.fail("Unexpected simulated request.")

        return Response(
            url,
            self.documents[url],
        )


@pytest.fixture(autouse=True)
def prohibit_network(monkeypatch):
    def forbidden():
        pytest.fail("Real network prohibited.")

    monkeypatch.setattr(
        transport,
        "_create_opener",
        forbidden,
    )


def object_record(kind, sha):
    return {
        "type": kind,
        "sha": sha,
        "url": (
            API_ROOT
            + ("/git/commits/" if kind == "commit"
               else "/git/tags/")
            + sha
        ),
    }


@pytest.fixture
def direct():
    url = tag_reference_url(VERSION)

    return {
        url: {
            "ref": "refs/tags/v1.0.0",
            "url": url,
            "object": object_record(
                "commit", COMMIT
            ),
        }
    }


@pytest.fixture
def annotated(direct):
    url = tag_reference_url(VERSION)

    direct[url]["object"] = object_record(
        "tag", TAG_SHA
    )

    direct[tag_object_url(TAG_SHA)] = {
        "sha": TAG_SHA,
        "url": tag_object_url(TAG_SHA),
        "tag": "v1.0.0",
        "object": object_record(
            "commit", COMMIT
        ),
    }

    return direct


def test_fixed_repository():
    assert API_ROOT == (
        "https://api.github.com/repos/"
        "speedy005/speedy_oscam_build"
    )


def test_direct_tag(direct):
    opener = Opener(direct)

    result = verify_release_tag(
        VERSION, COMMIT, opener=opener
    )

    assert result.commit == COMMIT
    assert result.version == VERSION
    assert result.tag == "v1.0.0"
    assert result.annotated_depth == 0

    assert opener.requests == [
        tag_reference_url(VERSION)
    ]


def test_annotated_tag(annotated):
    opener = Opener(annotated)

    result = verify_release_tag(
        VERSION, COMMIT, opener=opener
    )

    assert result.commit == COMMIT
    assert result.annotated_depth == 1

    assert opener.requests == [
        tag_reference_url(VERSION),
        tag_object_url(TAG_SHA),
    ]


def test_nested_annotated_tag(annotated):
    second = "c" * 40

    annotated[tag_object_url(TAG_SHA)]["object"] = (
        object_record("tag", second)
    )

    annotated[tag_object_url(second)] = {
        "sha": second,
        "url": tag_object_url(second),
        "tag": "previous-tag",
        "object": object_record(
            "commit", COMMIT
        ),
    }

    result = resolve_release_tag(
        VERSION,
        opener=Opener(annotated),
    )

    assert result.commit == COMMIT
    assert result.annotated_depth == 2


def test_commit_mismatch(direct):
    with pytest.raises(
        GitHubTagError, match="commit mismatch"
    ):
        verify_release_tag(
            VERSION,
            "c" * 40,
            opener=Opener(direct),
        )


@pytest.mark.parametrize(
    "field,value",
    [
        ("ref", "refs/heads/master"),
        ("ref", "refs/tags/v2.0.0"),
        ("ref", None),
        ("url", "https://example.com/ref"),
        ("url", None),
        ("object", None),
        ("object", []),
    ],
)
def test_invalid_reference(direct, field, value):
    direct[tag_reference_url(VERSION)][field] = value

    with pytest.raises(GitHubTagError):
        resolve_release_tag(
            VERSION,
            opener=Opener(direct),
        )


@pytest.mark.parametrize(
    "field,value",
    [
        ("type", "tree"),
        ("type", "blob"),
        ("type", None),
        ("sha", "invalid"),
        ("sha", "0" * 40),
        ("sha", None),
        ("url", "https://example.com/object"),
        ("url", None),
    ],
)
def test_invalid_object(direct, field, value):
    direct[tag_reference_url(VERSION)][
        "object"
    ][field] = value

    with pytest.raises(GitHubTagError):
        resolve_release_tag(
            VERSION,
            opener=Opener(direct),
        )


@pytest.mark.parametrize(
    "field,value",
    [
        ("sha", "c" * 40),
        ("url", "https://example.com/tag"),
        ("tag", "v2.0.0"),
        ("object", None),
    ],
)
def test_invalid_annotated_tag(
    annotated, field, value
):
    annotated[tag_object_url(TAG_SHA)][field] = value

    with pytest.raises(GitHubTagError):
        resolve_release_tag(
            VERSION,
            opener=Opener(annotated),
        )


def test_tag_cycle(annotated):
    annotated[tag_object_url(TAG_SHA)]["object"] = (
        object_record("tag", TAG_SHA)
    )

    with pytest.raises(
        GitHubTagError,
        match="Invalid annotated tag chain",
    ):
        resolve_release_tag(
            VERSION,
            opener=Opener(annotated),
        )


def test_tag_depth_limit(annotated, monkeypatch):
    monkeypatch.setattr(
        module, "MAX_TAG_DEPTH", 0
    )

    with pytest.raises(GitHubTagError):
        resolve_release_tag(
            VERSION,
            opener=Opener(annotated),
        )


@pytest.mark.parametrize(
    "version",
    [
        "master",
        "../outside",
        "1.0.0?query",
        "v1.0.0",
        None,
    ],
)
def test_invalid_version_before_request(
    direct, version
):
    opener = Opener(direct)

    with pytest.raises(GitHubTagError):
        resolve_release_tag(
            version,
            opener=opener,
        )

    assert opener.requests == []


@pytest.mark.parametrize(
    "commit",
    ["invalid", None, "0" * 40, "master"],
)
def test_invalid_commit_before_request(
    direct, commit
):
    opener = Opener(direct)

    with pytest.raises(GitHubTagError):
        verify_release_tag(
            VERSION,
            commit,
            opener=opener,
        )

    assert opener.requests == []


def test_network_failure():
    class BrokenOpener:
        def open(self, *args, **kwargs):
            raise OSError("Simulated failure")

    with pytest.raises(GitHubTagError):
        resolve_release_tag(
            VERSION,
            opener=BrokenOpener(),
        )


def test_response_size_limit(direct, monkeypatch):
    monkeypatch.setattr(
        module, "MAX_TAG_BYTES", 8
    )

    with pytest.raises(GitHubTagError):
        resolve_release_tag(
            VERSION,
            opener=Opener(direct),
        )


def test_changed_tag_detected(direct):
    opener = Opener(direct)

    verify_release_tag(
        VERSION, COMMIT, opener=opener
    )

    direct[tag_reference_url(VERSION)]["object"] = (
        object_record("commit", "c" * 40)
    )

    with pytest.raises(GitHubTagError):
        verify_release_tag(
            VERSION, COMMIT, opener=opener
        )
