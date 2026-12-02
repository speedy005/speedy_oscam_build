import json

import pytest

from installer import backend_policy_document as document
from installer import process_isolation
from installer.backend_trust_policy import (
    BackendTrustPolicyError,
)


A = "a" * 64
B = "b" * 64
C = "c" * 64


def encode(data):
    return (
        json.dumps(
            data,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
        ) + chr(10)
    ).encode("ascii")


def valid_data():
    return {
        "schema": 1,
        "backend": "/usr/bin/bwrap",
        "sha256": [A, B],
    }


@pytest.mark.parametrize(
    "digests",
    [
        (A,),
        (A, B),
        (A, B, C),
        tuple(
            f"{number:064x}"
            for number in range(1, 257)
        ),
    ],
)
def test_roundtrip(digests):
    raw = document.backend_policy_bytes(digests)

    assert type(raw) is bytes
    assert raw.endswith(bytes([10]))
    assert document.parse_backend_policy_document(
        raw
    ) == digests

    assert document.backend_policy_bytes(
        document.parse_backend_policy_document(raw)
    ) == raw


@pytest.mark.parametrize(
    "raw",
    [
        None,
        True,
        1,
        "",
        b"",
        bytearray(b"{}"),
        b"{}",
        b"[]",
        b"null",
        b"true",
        b"1",
        bytes([255]),
        b"{" * 2000,
        b"x" * 32769,
    ],
)
def test_invalid_document(raw):
    with pytest.raises(BackendTrustPolicyError):
        document.parse_backend_policy_document(raw)


@pytest.mark.parametrize(
    "schema",
    [None, True, False, 0, 2, "1", 1.0],
)
def test_invalid_schema(schema):
    data = valid_data()
    data["schema"] = schema

    with pytest.raises(BackendTrustPolicyError):
        document.parse_backend_policy_document(
            encode(data)
        )


@pytest.mark.parametrize(
    "backend",
    [
        None,
        True,
        "",
        "bwrap",
        "/bin/bwrap",
        "/tmp/bwrap",
        "/usr/bin/../bin/bwrap",
    ],
)
def test_invalid_backend(backend):
    data = valid_data()
    data["backend"] = backend

    with pytest.raises(BackendTrustPolicyError):
        document.parse_backend_policy_document(
            encode(data)
        )


@pytest.mark.parametrize(
    "digests",
    [
        None,
        True,
        A,
        [],
        [A, A],
        [B, A],
        ["0" * 64],
        ["A" * 64],
        ["a" * 63],
        ["a" * 65],
        [1],
        [True],
        [None],
        [[A]],
        [
            f"{number:064x}"
            for number in range(1, 258)
        ],
    ],
)
def test_invalid_inventory(digests):
    data = valid_data()
    data["sha256"] = digests

    with pytest.raises(BackendTrustPolicyError):
        document.parse_backend_policy_document(
            encode(data)
        )


@pytest.mark.parametrize(
    "key",
    ["schema", "backend", "sha256"],
)
def test_missing_key(key):
    data = valid_data()
    del data[key]

    with pytest.raises(BackendTrustPolicyError):
        document.parse_backend_policy_document(
            encode(data)
        )


@pytest.mark.parametrize(
    "key",
    [
        "authorized",
        "production_authorized",
        "installation_authorized",
        "signature",
    ],
)
def test_extra_key(key):
    data = valid_data()
    data[key] = True

    with pytest.raises(BackendTrustPolicyError):
        document.parse_backend_policy_document(
            encode(data)
        )


@pytest.mark.parametrize(
    "key,value",
    [
        ("schema", "1"),
        ("backend", '"/usr/bin/bwrap"'),
        ("sha256", "[]"),
    ],
)
def test_duplicate_key(key, value):
    raw = document.backend_policy_bytes((A,))

    duplicate = (
        raw.rstrip()[:-1]
        + b","
        + json.dumps(key).encode("ascii")
        + b":"
        + value.encode("ascii")
        + b"}"
        + bytes([10])
    )

    with pytest.raises(
        BackendTrustPolicyError,
        match="Duplicate backend policy key",
    ):
        document.parse_backend_policy_document(
            duplicate
        )


@pytest.mark.parametrize(
    "variant",
    [
        "no_newline",
        "extra_newline",
        "leading_space",
        "pretty",
        "reordered",
    ],
)
def test_noncanonical_document(variant):
    raw = document.backend_policy_bytes((A, B))

    if variant == "no_newline":
        raw = raw.rstrip()
    elif variant == "extra_newline":
        raw += bytes([10])
    elif variant == "leading_space":
        raw = b" " + raw
    elif variant == "pretty":
        raw = json.dumps(
            valid_data(), indent=2
        ).encode("ascii") + bytes([10])
    elif variant == "reordered":
        raw = json.dumps(
            valid_data(),
            separators=(",", ":"),
        ).encode("ascii") + bytes([10])

    with pytest.raises(
        BackendTrustPolicyError,
        match="Noncanonical",
    ):
        document.parse_backend_policy_document(raw)


def test_parsing_does_not_measure_or_authorize(
    monkeypatch,
):
    def forbidden(*args, **kwargs):
        pytest.fail("Unexpected backend access")

    monkeypatch.setattr(
        process_isolation,
        "measure_isolation_backend",
        forbidden,
    )

    raw = document.backend_policy_bytes((A, B))

    assert document.parse_backend_policy_document(
        raw
    ) == (A, B)

    with pytest.raises(
        Exception,
        match="Production isolation capability unavailable",
    ):
        process_isolation.require_production_isolation()


def test_fixed_document_path():
    assert document.POLICY_PATH == (
        "installer/backend-trust.json"
    )
