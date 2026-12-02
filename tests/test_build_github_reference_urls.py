import copy
from unittest.mock import patch

import pytest
import installer.github_tag as module

VERSION = "0.1.0"
TAG = "v0.1.0"
COMMIT = "2e8e5a58a6f1141daeeff1503f5c258f0d9af23a"
TAG_SHA = "b85dade31790aca03b7b41ef48e6918a72e529da"

API = "https://api.github.com/repos/speedy005/speedy_oscam_build"

REQUEST = API + "/git/ref/tags/" + TAG
RESPONSE = API + "/git/refs/tags/" + TAG
TAG_URL = API + "/git/tags/" + TAG_SHA
COMMIT_URL = API + "/git/commits/" + COMMIT


def documents():
    reference = {
        "ref": "refs/tags/" + TAG,
        "url": RESPONSE,
        "object": {
            "type": "tag",
            "sha": TAG_SHA,
            "url": TAG_URL,
        },
    }

    annotated = {
        "sha": TAG_SHA,
        "url": TAG_URL,
        "tag": TAG,
        "object": {
            "type": "commit",
            "sha": COMMIT,
            "url": COMMIT_URL,
        },
    }

    return reference, annotated


def verify(reference, annotated, expected=COMMIT):
    calls = []

    def read_document(url, opener):
        calls.append(url)

        if url == REQUEST:
            return copy.deepcopy(reference)

        if url == TAG_URL:
            return copy.deepcopy(annotated)

        raise AssertionError("Unexpected request: " + url)

    with patch.object(
        module,
        "_read_document",
        side_effect=read_document,
    ):
        result = module.verify_release_tag(
            VERSION, expected
        )

    return result, calls


@pytest.mark.parametrize("url", [REQUEST, RESPONSE])
@pytest.mark.parametrize("direct", [False, True])
def test_valid_reference_urls(url, direct):
    reference, annotated = documents()
    reference["url"] = url

    if direct:
        reference["object"] = {
            "type": "commit",
            "sha": COMMIT,
            "url": COMMIT_URL,
        }

    result, calls = verify(reference, annotated)

    assert result.commit == COMMIT
    assert result.version == VERSION
    assert result.tag == TAG
    assert result.annotated_depth == (0 if direct else 1)

    assert calls == (
        [REQUEST] if direct else [REQUEST, TAG_URL]
    )


@pytest.mark.parametrize("url", [
    RESPONSE.replace("https:", "http:", 1),
    RESPONSE.replace("api.github.com", "example.invalid"),
    RESPONSE.replace(
        "api.github.com", "api.github.com.example.invalid"
    ),
    RESPONSE.replace(
        "speedy_oscam_build", "other_repository"
    ),
    RESPONSE.replace("speedy005", "other_owner"),
    RESPONSE.replace("v0.1.0", "v0.1.1"),
    RESPONSE.replace("/tags/", "/heads/"),
    RESPONSE + "?test=1",
    RESPONSE + "#test",
    RESPONSE + "/",
    RESPONSE.replace("https://", "https://user@"),
    RESPONSE.replace("api.github.com", "api.github.com:443"),
    RESPONSE.replace("/refs/", "/ref%73/"),
    " " + RESPONSE,
    None,
    123,
])
def test_invalid_reference_urls(url):
    reference, annotated = documents()
    reference["url"] = url

    with pytest.raises(module.GitHubTagError):
        verify(reference, annotated)


@pytest.mark.parametrize("mutation", [
    "reference_name",
    "reference_object_url",
    "reference_object_type",
    "tag_sha",
    "tag_name",
    "tag_url",
    "commit_url",
    "cycle",
    "expected_commit",
])
def test_reference_identity_manipulations(mutation):
    reference, annotated = documents()
    expected = COMMIT

    if mutation == "reference_name":
        reference["ref"] = "refs/tags/v0.1.1"

    elif mutation == "reference_object_url":
        reference["object"]["url"] += "?invalid=1"

    elif mutation == "reference_object_type":
        reference["object"]["type"] = "tree"

    elif mutation == "tag_sha":
        annotated["sha"] = "a" * 40

    elif mutation == "tag_name":
        annotated["tag"] = "v0.1.1"

    elif mutation == "tag_url":
        annotated["url"] += "/"

    elif mutation == "commit_url":
        annotated["object"]["url"] += "/"

    elif mutation == "cycle":
        annotated["object"] = copy.deepcopy(
            reference["object"]
        )

    elif mutation == "expected_commit":
        expected = "a" * 40

    with pytest.raises(module.GitHubTagError):
        verify(reference, annotated, expected)
