"""Atomic configuration replacement inside a locked workspace."""

import os
import stat
from uuid import uuid4

from .config_editor import (
    ConfigEditorError,
    validate_content,
)

from .config_workspace import (
    open_config_directory,
    read_config_file,
    identity,
)

from .config_backup import digest

from .config_revision_guard import compare_checksum


class ConfigurationRecoveryRequired(ConfigEditorError):
    """Publication occurred, but final verification failed."""


def replace_configuration_header(
    workspace,
    candidate,
    *,
    expected_sha256,
    expected_rules_sha256,
    expected_candidate_sha256,
):
    """Internal writer. Caller must hold the workspace lock."""

    raw = validate_content(candidate)

    compare_checksum(
        expected_candidate_sha256,
        digest(raw),
        "Candidate configuration",
    )

    with open_config_directory(workspace) as fd:
        original = read_config_file(fd, "config.h")
        script = read_config_file(fd, "config.sh")

        compare_checksum(
            expected_sha256,
            digest(validate_content(original)),
            "Configuration",
        )

        compare_checksum(
            expected_rules_sha256,
            digest(validate_content(script)),
            "Configuration rules",
        )

        if original == candidate:
            return {
                "successful": True,
                "workspace_modified": False,
                "candidate_sha256": digest(raw),
            }

        before = os.stat(
            "config.h",
            dir_fd=fd,
            follow_symlinks=False,
        )

        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_nlink != 1
            or before.st_mode & 0o7000
        ):
            raise ConfigEditorError(
                "Unsafe configuration file permissions."
            )

        temporary = (
            ".config-header-" + uuid4().hex + ".tmp"
        )

        created = False
        published = False

        try:
            output = os.open(
                temporary,
                os.O_WRONLY
                | os.O_CREAT
                | os.O_EXCL
                | os.O_NOFOLLOW
                | os.O_CLOEXEC,
                0o600,
                dir_fd=fd,
            )

            created = True

            with os.fdopen(output, "wb") as stream:
                stream.write(raw)
                stream.flush()

                os.fchmod(
                    stream.fileno(),
                    stat.S_IMODE(before.st_mode),
                )

                os.fsync(stream.fileno())

            current = os.stat(
                "config.h",
                dir_fd=fd,
                follow_symlinks=False,
            )

            if identity(before) != identity(current):
                raise ConfigEditorError(
                    "Configuration changed before replacement."
                )

            if (
                read_config_file(fd, "config.h") != original
                or read_config_file(fd, "config.sh") != script
            ):
                raise ConfigEditorError(
                    "Configuration changed before replacement."
                )

            with open_config_directory(workspace) as check_fd:
                first = os.fstat(fd)
                second = os.fstat(check_fd)

                if (
                    first.st_dev,
                    first.st_ino,
                ) != (
                    second.st_dev,
                    second.st_ino,
                ):
                    raise ConfigEditorError(
                        "Workspace directory changed."
                    )

            os.replace(
                temporary,
                "config.h",
                src_dir_fd=fd,
                dst_dir_fd=fd,
            )

            published = True

            os.fsync(fd)

            if read_config_file(fd, "config.h") != candidate:
                raise ConfigEditorError(
                    "Stored configuration verification failed."
                )

            if read_config_file(fd, "config.sh") != script:
                raise ConfigEditorError(
                    "Configuration rules changed."
                )

            return {
                "successful": True,
                "workspace_modified": True,
                "candidate_sha256": digest(raw),
            }

        except (OSError, ValueError) as exc:
            if published:
                raise ConfigurationRecoveryRequired(
                    "Configuration replaced, but final "
                    "verification failed. Recovery required."
                ) from exc

            raise

        finally:
            if created and not published:
                try:
                    os.unlink(temporary, dir_fd=fd)
                except FileNotFoundError:
                    pass
