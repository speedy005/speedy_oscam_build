"""Independent local patch profile storage."""

import json
import os
import re
import stat
import tempfile
from pathlib import Path
from uuid import uuid4

from pydantic import Field, field_validator

from app.api.routes.patches import PatchSelectionRequest
from app.services.patch_manager.selection import (
    prepare_patch_selection,
)
from app.services.patch_manager.download_config import (
    _validate_name,
)


MAX_PROFILE_BYTES = 256 * 1024


class PatchProfile(PatchSelectionRequest):
    schema_version: int = Field(default=1, ge=1, le=1)
    name: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=2000)
    webif: bool = False

    @field_validator("name")
    @classmethod
    def validate_name(cls, value):
        value = value.strip()

        if not value or any(
            ord(char) < 32 or ord(char) == 127
            for char in value
        ):
            raise ValueError("Invalid profile name.")

        return value

    @field_validator("patches")
    @classmethod
    def validate_patches(cls, value):
        names = set()

        for item in value:
            _validate_name(item.name)

            key = item.name.casefold()

            if key in names:
                raise ValueError("Duplicate patch.")

            names.add(key)

        return value


def _validate_id(profile_id):
    if not isinstance(profile_id, str) or not re.fullmatch(
        r"[0-9a-f]{32}", profile_id
    ):
        raise ValueError("Invalid profile ID.")


def _directory(root, create=False):
    root = Path(root).absolute()

    if ".." in root.parts:
        raise ValueError("Invalid profile directory.")

    current = Path("/")

    for component in root.parts[1:]:
        current = current / component

        if create:
            current.mkdir(mode=0o700, exist_ok=True)

        if not stat.S_ISDIR(current.lstat().st_mode):
            raise ValueError("Unsafe profile directory.")

    return root


def _read(root, profile_id):
    _validate_id(profile_id)

    path = _directory(root) / (profile_id + ".json")

    fd = os.open(
        path,
        os.O_RDONLY
        | os.O_NOFOLLOW
        | os.O_NONBLOCK
        | os.O_CLOEXEC,
    )

    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())

        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or info.st_size > MAX_PROFILE_BYTES
        ):
            raise ValueError("Unsafe profile file.")

        data = handle.read(MAX_PROFILE_BYTES + 1)

        if len(data) > MAX_PROFILE_BYTES:
            raise ValueError("Profile exceeds size limit.")

    return PatchProfile.model_validate_json(data)


def get_profile(root, profile_id):
    profile = _read(root, profile_id)

    return {
        "id": profile_id,
        **profile.model_dump(),
    }


def list_profiles(root):
    try:
        root = _directory(root)
    except FileNotFoundError:
        return {
            "count": 0,
            "profiles": [],
            "invalid": [],
        }

    profiles = []
    invalid = []

    for path in sorted(root.iterdir()):
        if not re.fullmatch(
            r"[0-9a-f]{32}\.json", path.name
        ):
            continue

        try:
            profiles.append(
                get_profile(root, path.stem)
            )
        except (ValueError, OSError):
            invalid.append({
                "id": path.stem,
                "error": "Invalid profile file.",
            })

    profiles.sort(
        key=lambda item: (
            item["name"].casefold(), item["id"]
        )
    )

    return {
        "count": len(profiles),
        "profiles": profiles,
        "invalid": invalid,
    }


def validate_profile_patches(profile, patch_dir):
    return prepare_patch_selection(
        patch_dir,
        [
            item.model_dump()
            for item in profile.patches
        ],
    )


def save_profile(root, profile, profile_id=None):
    profile = PatchProfile.model_validate(
        profile.model_dump()
    )

    create = profile_id is None

    if create:
        profile_id = uuid4().hex
    else:
        _read(root, profile_id)

    root = _directory(root, create=True)
    target = root / (profile_id + ".json")

    data = (
        profile.model_dump_json(indent=2) + "\n"
    ).encode("utf-8")

    if len(data) > MAX_PROFILE_BYTES:
        raise ValueError("Profile exceeds size limit.")

    fd, temporary = tempfile.mkstemp(
        prefix=".profile-",
        suffix=".tmp",
        dir=root,
    )

    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())

        if create:
            os.link(temporary, target)
        else:
            os.replace(temporary, target)

    finally:
        Path(temporary).unlink(missing_ok=True)

    return {
        "id": profile_id,
        **profile.model_dump(),
    }


def delete_profile(root, profile_id):
    _read(root, profile_id)

    target = _directory(root) / (
        profile_id + ".json"
    )

    target.unlink()

    return {
        "id": profile_id,
        "deleted": True,
    }


def export_profile(root, profile_id):
    return _read(
        root, profile_id
    ).model_dump()
