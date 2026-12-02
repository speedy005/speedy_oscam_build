from io import BytesIO
import hashlib
import stat
import zipfile

import pytest

from installer import wheel_metadata as module
from installer.wheel_metadata import (
    WheelMetadataError,
    inspect_wheel_metadata,
)
from installer.wheel_storage import (
    VerifiedWheel,
    parse_wheel_filename,
)


FILENAME = "example-1.2.3-py3-none-any.whl"
ROOT = "example-1.2.3.dist-info"

METADATA = (
    "Metadata-Version: 2.1\n"
    "Name: example\n"
    "Version: 1.2.3\n"
    "Requires-Python: >=3.11\n"
    "Requires-Dist: indirect>=1.0\n"
    "\n"
)

WHEEL = (
    "Wheel-Version: 1.0\n"
    "Root-Is-Purelib: true\n"
    "Tag: py3-none-any\n"
    "\n"
)


def fixture(
    tmp_path,
    *,
    filename=FILENAME,
    metadata=METADATA,
    wheel_document=WHEEL,
    root=ROOT,
    omit=None,
    extra=(),
    raw=None,
):
    if raw is None:
        buffer = BytesIO()

        with zipfile.ZipFile(
            buffer, "w"
        ) as archive:
            entries = {
                root + "/METADATA": metadata,
                root + "/WHEEL": wheel_document,
                root + "/RECORD": "synthetic record\n",
                "example/__init__.py": "# fixture\n",
            }

            for name, content in entries.items():
                if name != omit:
                    archive.writestr(name, content)

            for name, content in extra:
                archive.writestr(name, content)

        raw = buffer.getvalue()

    path = tmp_path / filename
    path.write_bytes(raw)
    path.chmod(0o600)

    verified = VerifiedWheel(
        filename=filename,
        identity=parse_wheel_filename(filename),
        size=len(raw),
        sha256=hashlib.sha256(raw).hexdigest(),
    )

    return path, verified


def test_valid_metadata(tmp_path):
    result = inspect_wheel_metadata(
        *fixture(tmp_path)
    )

    assert result.name == "example"
    assert result.version == "1.2.3"
    assert result.requires_python == ">=3.11"
    assert result.requires_dist == ("indirect>=1.0",)
    assert result.tags == ("py3-none-any",)

    assert result.metadata_verified is True
    assert result.compatibility_verified is True
    assert result.record_contents_verified is False
    assert result.dependency_closure_verified is False
    assert result.installation_authorized is False


@pytest.mark.parametrize(
    "old,new",
    [
        ("Name: example", "Name: foreign"),
        ("Version: 1.2.3", "Version: 9.0.0"),
        ("Requires-Python: >=3.11", "Requires-Python: >=99"),
        ("Requires-Python: >=3.11", "Requires-Python: invalid"),
        ("Requires-Dist: indirect>=1.0", "Requires-Dist: !!!"),
        (
            "Requires-Dist: indirect>=1.0",
            "Requires-Dist: indirect @ https://example.com/x.whl",
        ),
        ("Name: example", "Name: example\nName: foreign"),
        ("Name: example\n", ""),
        ("Metadata-Version: 2.1\n", ""),
    ],
)
def test_invalid_metadata(tmp_path, old, new):
    with pytest.raises(WheelMetadataError):
        inspect_wheel_metadata(
            *fixture(
                tmp_path,
                metadata=METADATA.replace(old, new),
            )
        )


@pytest.mark.parametrize(
    "old,new",
    [
        ("Wheel-Version: 1.0", "Wheel-Version: 9.0"),
        ("Root-Is-Purelib: true", "Root-Is-Purelib: invalid"),
        ("Tag: py3-none-any", "Tag: cp299-none-any"),
        ("Tag: py3-none-any\n", ""),
        ("Wheel-Version: 1.0\n", ""),
    ],
)
def test_invalid_wheel_document(tmp_path, old, new):
    with pytest.raises(WheelMetadataError):
        inspect_wheel_metadata(
            *fixture(
                tmp_path,
                wheel_document=WHEEL.replace(old, new),
            )
        )


@pytest.mark.parametrize(
    "name",
    ["METADATA", "WHEEL", "RECORD"],
)
def test_missing_metadata_member(tmp_path, name):
    with pytest.raises(WheelMetadataError):
        inspect_wheel_metadata(
            *fixture(
                tmp_path,
                omit=ROOT + "/" + name,
            )
        )


@pytest.mark.parametrize(
    "filename",
    [
        "example-1.2.3-cp299-cp299-linux_x86_64.whl",
        "example-1.2.3-py3-none-win_amd64.whl",
        "example-1.2.3-py3-none-macosx_14_0_arm64.whl",
    ],
)
def test_incompatible_wheel(tmp_path, filename):
    with pytest.raises(
        WheelMetadataError,
        match="incompatible",
    ):
        inspect_wheel_metadata(
            *fixture(tmp_path, filename=filename)
        )


@pytest.mark.parametrize(
    "name",
    [
        "../outside.py",
        "/absolute.py",
        "example/../../outside.py",
        "example\\outside.py",
        "example//invalid.py",
        "example/./invalid.py",
        "example/file:stream",
        "example/file?.py",
        "example/trailing.",
        "example/trailing ",
        "EXAMPLE/__INIT__.PY",
        "example/__init__.py/child",
    ],
)
def test_unsafe_archive_member(tmp_path, name):
    with pytest.raises(WheelMetadataError):
        inspect_wheel_metadata(
            *fixture(
                tmp_path,
                extra=((name, "invalid"),),
            )
        )


def test_symlink_archive_member(tmp_path):
    info = zipfile.ZipInfo("example/link")
    info.create_system = 3
    info.external_attr = (
        stat.S_IFLNK | 0o777
    ) << 16

    with pytest.raises(WheelMetadataError):
        inspect_wheel_metadata(
            *fixture(
                tmp_path,
                extra=((info, "/tmp/external"),),
            )
        )


def test_wrong_dist_info(tmp_path):
    with pytest.raises(WheelMetadataError):
        inspect_wheel_metadata(
            *fixture(
                tmp_path,
                root="foreign-1.2.3.dist-info",
            )
        )


def test_multiple_dist_info(tmp_path):
    with pytest.raises(WheelMetadataError):
        inspect_wheel_metadata(
            *fixture(
                tmp_path,
                extra=(
                    ("foreign-1.0.dist-info/METADATA", "x"),
                ),
            )
        )


def test_invalid_zip(tmp_path):
    with pytest.raises(WheelMetadataError):
        inspect_wheel_metadata(
            *fixture(
                tmp_path,
                raw=b"not a ZIP archive",
            )
        )


def test_changed_wheel(tmp_path):
    path, wheel = fixture(tmp_path)

    raw = path.read_bytes()

    path.write_bytes(
        bytes([raw[0] ^ 1]) + raw[1:]
    )

    with pytest.raises(
        WheelMetadataError,
        match="SHA256 mismatch",
    ):
        inspect_wheel_metadata(path, wheel)


@pytest.mark.parametrize(
    "limit",
    [
        "MAX_MEMBERS",
        "MAX_MEMBER_BYTES",
        "MAX_EXPANDED_BYTES",
        "MAX_METADATA_BYTES",
        "MAX_WHEEL_BYTES",
    ],
)
def test_size_limits(tmp_path, monkeypatch, limit):
    arguments = fixture(tmp_path)

    monkeypatch.setattr(module, limit, 1)

    with pytest.raises(WheelMetadataError):
        inspect_wheel_metadata(*arguments)


def test_no_execution_or_network(
    tmp_path, monkeypatch
):
    import subprocess
    import socket

    arguments = fixture(tmp_path)

    def forbidden(*args, **kwargs):
        pytest.fail(
            "Execution or network prohibited."
        )

    monkeypatch.setattr(
        subprocess, "run", forbidden
    )

    monkeypatch.setattr(
        subprocess, "Popen", forbidden
    )

    monkeypatch.setattr(
        socket, "create_connection", forbidden
    )

    inspect_wheel_metadata(*arguments)


def test_package_code_not_executed(tmp_path):
    marker = tmp_path / "executed"

    arguments = fixture(
        tmp_path,
        extra=(
            (
                "example/side_effect.py",
                f"open({str(marker)!r}, 'w').write('x')",
            ),
        ),
    )

    inspect_wheel_metadata(*arguments)

    assert not marker.exists()


def test_read_only_verification(tmp_path):
    path, wheel = fixture(tmp_path)

    before = path.stat()
    raw = path.read_bytes()

    inspect_wheel_metadata(path, wheel)

    after = path.stat()

    assert before.st_mtime_ns == after.st_mtime_ns
    assert before.st_ctime_ns == after.st_ctime_ns
    assert path.read_bytes() == raw



def test_declared_extra_metadata(tmp_path):
    path, wheel = fixture(
        tmp_path,
        metadata=(
            b"Metadata-Version: 2.1\n"
            b"Name: example\n"
            b"Version: 1.2.3\n"
            b"Provides-Extra: feature\n"
            b"Provides-Extra: other\n\n"
        ),
    )

    result = inspect_wheel_metadata(path, wheel)

    assert result.provides_extra == (
        "feature", "other"
    )


@pytest.mark.parametrize(
    "declaration",
    [
        b"Provides-Extra: invalid extra\n",
        b"Provides-Extra: -invalid\n",
        b"Provides-Extra: feature\nProvides-Extra: Feature\n",
        b"Provides-Extra: my_feature\nProvides-Extra: my-feature\n",
    ],
)
def test_invalid_extra_metadata(tmp_path, declaration):
    path, wheel = fixture(
        tmp_path,
        metadata=(
            b"Metadata-Version: 2.1\n"
            b"Name: example\n"
            b"Version: 1.2.3\n"
            + declaration
            + b"\n"
        ),
    )

    with pytest.raises(WheelMetadataError):
        inspect_wheel_metadata(path, wheel)
