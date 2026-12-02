"""Offline tests for branding sources without Git."""

import json

import pytest

from tests.test_build_branding_hook import (
    environment,
    run,
)


def test_local_source_uses_fingerprint(environment):
    environment.session["source_commit"] = None
    environment.session["source_sha256"] = "a" * 64

    run(environment)

    assert environment.prepare.call_args.kwargs[
        "revision"
    ] == "sha256-" + "a" * 64


def test_git_commit_has_priority(environment):
    environment.session["source_commit"] = "efe064ec"
    environment.session["source_sha256"] = "a" * 64

    run(environment)

    assert environment.prepare.call_args.kwargs[
        "revision"
    ] == "efe064ec"


@pytest.mark.parametrize(
    "fingerprint",
    [
        None,
        "",
        "a" * 63,
        "a" * 65,
        "A" * 64,
        "z" * 64,
        True,
        123,
    ],
)
def test_invalid_local_identity(environment, fingerprint):
    environment.session["source_commit"] = None
    environment.session["source_sha256"] = fingerprint

    with pytest.raises(
        ValueError, match="Missing source revision"
    ):
        run(environment)

    environment.prepare.assert_not_called()


def test_report_contains_source_identity(environment):
    environment.session["source_commit"] = "efe064ec"
    environment.session["source_commit_full"] = (
        "efe064ec" + "a" * 32
    )
    environment.session["source_sha256"] = "b" * 64

    run(environment)

    report = json.loads(
        environment.report.read_text(encoding="utf-8")
    )

    assert report["source_commit"] == "efe064ec"
    assert report["source_commit_full"] == (
        "efe064ec" + "a" * 32
    )
    assert report["source_sha256"] == "b" * 64
