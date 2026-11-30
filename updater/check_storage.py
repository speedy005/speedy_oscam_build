"""Persistent update check settings and non-authorizing history."""

from dataclasses import asdict, dataclass
from pathlib import Path
import hashlib
import hmac
import json
import os
import stat
import tempfile

from installer.foundation import installation_lock

from updater.check_controller import (
    UpdateCheckSettings,
    validate_check_settings,
    _validate_timestamp,
)


STATE_NAME = "update-check-state.json"
MAX_STATE_BYTES = 16384
SCHEMA_VERSION = 1


class UpdateCheckStorageError(ValueError):
    """Invalid or unsafe update check state."""


@dataclass(frozen=True)
class UpdateCheckState:
    settings: UpdateCheckSettings = UpdateCheckSettings()
    last_attempt: int | None = None
    last_success: int | None = None
    schema: int = SCHEMA_VERSION


def validate_check_state(state):
    if not isinstance(state, UpdateCheckState):
        raise UpdateCheckStorageError(
            "Update check state required."
        )

    if (
        type(state.schema) is not int
        or state.schema != SCHEMA_VERSION
    ):
        raise UpdateCheckStorageError(
            "Unsupported update state schema."
        )

    try:
        validate_check_settings(state.settings)

        for value in (
            state.last_attempt,
            state.last_success,
        ):
            if value is not None:
                _validate_timestamp(value)

    except (ValueError, TypeError) as exc:
        raise UpdateCheckStorageError(
            "Invalid update state settings or timestamp."
        ) from exc

    if state.last_success is not None:
        if (
            state.last_attempt is None
            or state.last_success > state.last_attempt
        ):
            raise UpdateCheckStorageError(
                "Inconsistent update check history."
            )

    return state


def _canonical(document):
    return (
        json.dumps(
            document,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
            allow_nan=False,
        ).encode("ascii")
        + b"\n"
    )


def encode_check_state(state):
    validate_check_state(state)

    payload = asdict(state)

    raw = _canonical({
        "state": payload,
        "sha256": hashlib.sha256(
            _canonical(payload)
        ).hexdigest(),
    })

    if len(raw) > MAX_STATE_BYTES:
        raise UpdateCheckStorageError(
            "Update state size limit exceeded."
        )

    return raw


def decode_check_state(raw):
    if (
        not isinstance(raw, bytes)
        or not 0 < len(raw) <= MAX_STATE_BYTES
    ):
        raise UpdateCheckStorageError(
            "Invalid update state size."
        )

    try:
        document = json.loads(raw.decode("ascii"))

        if (
            not isinstance(document, dict)
            or set(document) != {"state", "sha256"}
            or not isinstance(document["state"], dict)
            or not isinstance(document["sha256"], str)
        ):
            raise UpdateCheckStorageError(
                "Invalid update state document."
            )

        payload = document["state"]

        expected = hashlib.sha256(
            _canonical(payload)
        ).hexdigest()

        if not hmac.compare_digest(
            expected,
            document["sha256"],
        ):
            raise UpdateCheckStorageError(
                "Update state checksum mismatch."
            )

        if set(payload) != {
            "settings",
            "last_attempt",
            "last_success",
            "schema",
        }:
            raise UpdateCheckStorageError(
                "Unexpected update state fields."
            )

        settings = payload["settings"]

        if (
            not isinstance(settings, dict)
            or set(settings) != {
                "automatic_enabled",
                "interval_seconds",
                "channel",
            }
        ):
            raise UpdateCheckStorageError(
                "Unexpected update settings fields."
            )

        state = UpdateCheckState(
            settings=UpdateCheckSettings(**settings),
            last_attempt=payload["last_attempt"],
            last_success=payload["last_success"],
            schema=payload["schema"],
        )

        validate_check_state(state)

        if encode_check_state(state) != raw:
            raise UpdateCheckStorageError(
                "Noncanonical update state."
            )

        return state

    except UpdateCheckStorageError:
        raise

    except (
        UnicodeError,
        ValueError,
        TypeError,
        KeyError,
        RecursionError,
    ) as exc:
        raise UpdateCheckStorageError(
            "Malformed update state."
        ) from exc


def _validate_control(control):
    if (
        not isinstance(control, Path)
        or not control.is_absolute()
        or control == Path("/")
        or ".." in control.parts
        or control.resolve() != control
    ):
        raise UpdateCheckStorageError(
            "Unsafe update control directory."
        )

    info = control.lstat()

    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.geteuid()
        or stat.S_IMODE(info.st_mode) != 0o700
    ):
        raise UpdateCheckStorageError(
            "Unsafe update control permissions."
        )


def _identity(info):
    return (
        info.st_dev,
        info.st_ino,
        info.st_mode,
        info.st_uid,
        info.st_nlink,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


def read_check_state(control):
    _validate_control(control)

    path = control / STATE_NAME

    try:
        descriptor = os.open(
            path,
            os.O_RDONLY
            | os.O_NOFOLLOW
            | os.O_NONBLOCK
            | os.O_CLOEXEC,
        )

    except FileNotFoundError:
        return None

    except OSError as exc:
        raise UpdateCheckStorageError(
            "Unsafe update state file."
        ) from exc

    with os.fdopen(descriptor, "rb") as stream:
        before = os.fstat(stream.fileno())

        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_uid != os.geteuid()
            or before.st_nlink != 1
            or stat.S_IMODE(before.st_mode) != 0o600
            or not 0 < before.st_size <= MAX_STATE_BYTES
        ):
            raise UpdateCheckStorageError(
                "Unsafe update state metadata."
            )

        raw = stream.read(MAX_STATE_BYTES + 1)

        after = os.fstat(stream.fileno())

        if (
            len(raw) != before.st_size
            or _identity(before) != _identity(after)
            or _identity(after) != _identity(path.lstat())
        ):
            raise UpdateCheckStorageError(
                "Update state changed during reading."
            )

    return decode_check_state(raw)


def write_check_state(
    control,
    state,
    *,
    expected_previous,
):
    """Atomically replace state using compare-and-swap."""

    raw = encode_check_state(state)

    if expected_previous is not None:
        validate_check_state(expected_previous)

    _validate_control(control)

    with installation_lock(control):
        _validate_control(control)

        current = read_check_state(control)

        if current != expected_previous:
            raise UpdateCheckStorageError(
                "Update state changed since reading."
            )

        if current is not None:
            for field in (
                "last_attempt",
                "last_success",
            ):
                previous = getattr(current, field)
                proposed = getattr(state, field)

                if previous is not None and (
                    proposed is None
                    or proposed < previous
                ):
                    raise UpdateCheckStorageError(
                        "Update history regression."
                    )

        descriptor, name = tempfile.mkstemp(
            prefix=".update-state-pending-",
            dir=control,
        )

        pending = Path(name)
        destination = control / STATE_NAME

        try:
            with os.fdopen(descriptor, "wb") as stream:
                os.fchmod(stream.fileno(), 0o600)
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())

            if read_check_state(control) != current:
                raise UpdateCheckStorageError(
                    "Update state changed before publication."
                )

            os.replace(pending, destination)

            directory = os.open(
                control,
                os.O_RDONLY
                | os.O_DIRECTORY
                | os.O_NOFOLLOW
                | os.O_CLOEXEC,
            )

            try:
                os.fsync(directory)

            finally:
                os.close(directory)

            if read_check_state(control) != state:
                raise UpdateCheckStorageError(
                    "Published update state mismatch."
                )

        finally:
            pending.unlink(missing_ok=True)

    return state
