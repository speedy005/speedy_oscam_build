"""Persistent update settings and history regression."""

from dataclasses import replace
import hashlib
import json
import os

import pytest

from updater.check_controller import (
    UpdateCheckSettings,
)

from updater.check_storage import (
    STATE_NAME,
    UpdateCheckState,
    UpdateCheckStorageError,
    decode_check_state,
    encode_check_state,
    read_check_state,
    write_check_state,
)


@pytest.fixture
def control(tmp_path):
    root = tmp_path / "update-control"
    root.mkdir(mode=0o700)
    return root


@pytest.fixture
def state():
    return UpdateCheckState(
        settings=UpdateCheckSettings(),
        last_attempt=100000,
        last_success=99000,
    )


def test_default_state():
    state = UpdateCheckState()

    assert state.settings.automatic_enabled
    assert state.settings.interval_seconds == 86400
    assert state.settings.channel == "stable"
    assert state.last_attempt is None
    assert state.last_success is None


def test_state_roundtrip(state):
    raw = encode_check_state(state)

    assert decode_check_state(raw) == state
    assert encode_check_state(state) == raw


def test_missing_state(control):
    assert read_check_state(control) is None
    assert not tuple(control.iterdir())


def test_persistent_state(control, state):
    assert write_check_state(
        control,
        state,
        expected_previous=None,
    ) == state

    assert read_check_state(control) == state

    path = control / STATE_NAME

    assert path.stat().st_mode & 0o777 == 0o600
    assert path.stat().st_nlink == 1

    assert not tuple(
        control.glob(".update-state-pending-*")
    )


def test_settings_replacement(control, state):
    write_check_state(
        control,
        state,
        expected_previous=None,
    )

    changed = replace(
        state,
        settings=UpdateCheckSettings(
            automatic_enabled=False,
            interval_seconds=3600,
            channel="preview",
        ),
    )

    write_check_state(
        control,
        changed,
        expected_previous=state,
    )

    assert read_check_state(control) == changed
    assert changed.last_attempt == state.last_attempt
    assert changed.last_success == state.last_success


def test_history_replacement(control, state):
    write_check_state(
        control,
        state,
        expected_previous=None,
    )

    changed = replace(
        state,
        last_attempt=200000,
        last_success=200000,
    )

    write_check_state(
        control,
        changed,
        expected_previous=state,
    )

    assert read_check_state(control) == changed


def test_stale_writer_rejected(control, state):
    write_check_state(
        control,
        state,
        expected_previous=None,
    )

    changed = replace(
        state,
        last_attempt=200000,
    )

    write_check_state(
        control,
        changed,
        expected_previous=state,
    )

    with pytest.raises(
        UpdateCheckStorageError,
        match="changed since reading",
    ):
        write_check_state(
            control,
            state,
            expected_previous=state,
        )

    assert read_check_state(control) == changed


@pytest.mark.parametrize(
    "changes",
    [
        {"last_attempt": 99999},
        {"last_success": 98999},
        {"last_success": None},
        {
            "last_attempt": None,
            "last_success": None,
        },
    ],
)
def test_history_regression(
    control, state, changes
):
    write_check_state(
        control,
        state,
        expected_previous=None,
    )

    with pytest.raises(
        UpdateCheckStorageError,
        match="history regression",
    ):
        write_check_state(
            control,
            replace(state, **changes),
            expected_previous=state,
        )

    assert read_check_state(control) == state


@pytest.mark.parametrize(
    "changes",
    [
        {"schema": True},
        {"schema": 2},
        {"settings": None},
        {"last_attempt": True},
        {"last_attempt": -1},
        {"last_attempt": None},
        {"last_success": 100001},
        {"last_success": "99000"},
        {"last_success": -1},
    ],
)
def test_invalid_state(state, changes):
    with pytest.raises(UpdateCheckStorageError):
        encode_check_state(
            replace(state, **changes)
        )


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"invalid",
        b"{}",
        b"[]",
        b"\xff",
        b"x" * 16385,
    ],
)
def test_invalid_document(raw):
    with pytest.raises(UpdateCheckStorageError):
        decode_check_state(raw)


def test_checksum_mismatch(state):
    raw = encode_check_state(state)

    damaged = raw.replace(
        b"100000", b"200000"
    )

    with pytest.raises(
        UpdateCheckStorageError,
        match="checksum mismatch",
    ):
        decode_check_state(damaged)


def test_noncanonical_document(state):
    raw = encode_check_state(state)

    with pytest.raises(UpdateCheckStorageError):
        decode_check_state(raw + b"\n")


@pytest.mark.parametrize(
    "field",
    [
        "update_authorized",
        "production_authorized",
        "network_performed",
    ],
)
def test_unknown_authorization_field(state, field):
    document = json.loads(
        encode_check_state(state)
    )

    document["state"][field] = True

    def canonical(value):
        return (
            json.dumps(
                value,
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=True,
            ).encode("ascii")
            + b"\n"
        )

    document["sha256"] = hashlib.sha256(
        canonical(document["state"])
    ).hexdigest()

    with pytest.raises(UpdateCheckStorageError):
        decode_check_state(
            canonical(document)
        )


def test_state_symlink(control, state, tmp_path):
    external = tmp_path / "external.json"
    external.write_bytes(encode_check_state(state))
    external.chmod(0o600)

    (control / STATE_NAME).symlink_to(external)

    with pytest.raises(UpdateCheckStorageError):
        read_check_state(control)

    with pytest.raises(UpdateCheckStorageError):
        write_check_state(
            control,
            state,
            expected_previous=None,
        )

    assert external.read_bytes() == (
        encode_check_state(state)
    )


def test_state_hardlink(control, state, tmp_path):
    write_check_state(
        control,
        state,
        expected_previous=None,
    )

    os.link(
        control / STATE_NAME,
        tmp_path / "external.json",
    )

    with pytest.raises(UpdateCheckStorageError):
        read_check_state(control)


def test_state_permissions(control, state):
    write_check_state(
        control,
        state,
        expected_previous=None,
    )

    (control / STATE_NAME).chmod(0o644)

    with pytest.raises(UpdateCheckStorageError):
        read_check_state(control)


def test_control_permissions(control, state):
    control.chmod(0o755)

    with pytest.raises(UpdateCheckStorageError):
        write_check_state(
            control,
            state,
            expected_previous=None,
        )


def test_control_symlink(control, state, tmp_path):
    alias = tmp_path / "alias"
    alias.symlink_to(
        control,
        target_is_directory=True,
    )

    with pytest.raises(UpdateCheckStorageError):
        write_check_state(
            alias,
            state,
            expected_previous=None,
        )


def test_failed_replacement_preserves_state(
    control, state, monkeypatch
):
    from updater import check_storage

    write_check_state(
        control,
        state,
        expected_previous=None,
    )

    def fail_replace(*args, **kwargs):
        raise OSError("Simulated replacement failure")

    monkeypatch.setattr(
        check_storage.os,
        "replace",
        fail_replace,
    )

    with pytest.raises(
        OSError,
        match="Simulated replacement failure",
    ):
        write_check_state(
            control,
            replace(
                state,
                last_attempt=200000,
            ),
            expected_previous=state,
        )

    assert read_check_state(control) == state

    assert not tuple(
        control.glob(".update-state-pending-*")
    )
