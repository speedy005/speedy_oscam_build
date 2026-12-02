from io import BytesIO, StringIO
import base64
import csv
import hashlib
import zipfile

import pytest

from installer import wheel_record as module

from installer.wheel_record import (
    WheelRecordError,
    verify_wheel_record,
)

from installer.wheel_storage import (
    VerifiedWheel,
    parse_wheel_filename,
)


FILENAME = "example-1.2.3-py3-none-any.whl"
ROOT = "example-1.2.3.dist-info"
RECORD = ROOT + "/RECORD"
PACKAGE = "example/__init__.py"


def digest(content):
    return (
        "sha256="
        + base64.urlsafe_b64encode(
            hashlib.sha256(content).digest()
        ).decode("ascii").rstrip("=")
    )


def fixture(
    tmp_path,
    *,
    change_rows=None,
    change_files=None,
    record_override=None,
):
    files = {
        ROOT + "/METADATA": (
            b"Metadata-Version: 2.1\n"
            b"Name: example\n"
            b"Version: 1.2.3\n"
            b"Requires-Python: >=3.11\n"
            b"\n"
        ),
        ROOT + "/WHEEL": (
            b"Wheel-Version: 1.0\n"
            b"Root-Is-Purelib: true\n"
            b"Tag: py3-none-any\n"
            b"\n"
        ),
        PACKAGE: b"# fixture\n",
        "example/empty.py": b"",
    }

    rows = [
        [name, digest(content), str(len(content))]
        for name, content in files.items()
    ]

    rows.append([RECORD, "", ""])

    if change_rows is not None:
        change_rows(rows)

    output = StringIO(newline="")

    csv.writer(
        output,
        lineterminator="\n",
    ).writerows(rows)

    files[RECORD] = (
        output.getvalue().encode("utf-8")
        if record_override is None
        else record_override
    )

    if change_files is not None:
        change_files(files)

    buffer = BytesIO()

    with zipfile.ZipFile(
        buffer,
        "w",
        compression=zipfile.ZIP_DEFLATED,
    ) as archive:
        for name, content in files.items():
            archive.writestr(name, content)

    raw = buffer.getvalue()

    path = tmp_path / FILENAME
    path.write_bytes(raw)
    path.chmod(0o600)

    wheel = VerifiedWheel(
        filename=FILENAME,
        identity=parse_wheel_filename(FILENAME),
        size=len(raw),
        sha256=hashlib.sha256(raw).hexdigest(),
    )

    return path, wheel


def test_valid_record(tmp_path):
    result = verify_wheel_record(
        *fixture(tmp_path)
    )

    assert result.record_contents_verified is True
    assert result.dependency_closure_verified is False
    assert result.installation_authorized is False

    assert len(result.verified_files) == 4
    assert PACKAGE in result.verified_files
    assert RECORD not in result.verified_files
    assert result.metadata.name == "example"


def test_empty_file_verified(tmp_path):
    result = verify_wheel_record(
        *fixture(tmp_path)
    )

    assert "example/empty.py" in result.verified_files


def test_verified_digest(tmp_path):
    path, wheel = fixture(tmp_path)

    result = verify_wheel_record(path, wheel)

    assert result.sha256 == wheel.sha256
    assert result.filename == FILENAME


def test_modified_file(tmp_path):
    def change(files):
        files[PACKAGE] = b"# changed\n"

    with pytest.raises(
        WheelRecordError,
        match="SHA256 mismatch",
    ):
        verify_wheel_record(
            *fixture(
                tmp_path,
                change_files=change,
            )
        )


def test_modified_file_size(tmp_path):
    def change(files):
        files[PACKAGE] = b"longer file contents"

    with pytest.raises(
        WheelRecordError,
        match="size mismatch",
    ):
        verify_wheel_record(
            *fixture(
                tmp_path,
                change_files=change,
            )
        )


def test_missing_record_entry(tmp_path):
    def change(rows):
        rows.pop(0)

    with pytest.raises(
        WheelRecordError,
        match="Incomplete RECORD",
    ):
        verify_wheel_record(
            *fixture(tmp_path, change_rows=change)
        )


def test_missing_record_self_entry(tmp_path):
    def change(rows):
        rows.pop()

    with pytest.raises(
        WheelRecordError,
        match="Incomplete RECORD",
    ):
        verify_wheel_record(
            *fixture(tmp_path, change_rows=change)
        )


def test_duplicate_record_entry(tmp_path):
    def change(rows):
        rows.append(rows[0].copy())

    with pytest.raises(
        WheelRecordError,
        match="Duplicate RECORD",
    ):
        verify_wheel_record(
            *fixture(tmp_path, change_rows=change)
        )


def test_extra_archive_file(tmp_path):
    def change(files):
        files["example/unlisted.py"] = b"x"

    with pytest.raises(
        WheelRecordError,
        match="Incomplete RECORD",
    ):
        verify_wheel_record(
            *fixture(tmp_path, change_files=change)
        )


def test_missing_archive_file(tmp_path):
    def change(files):
        del files[PACKAGE]

    with pytest.raises(
        WheelRecordError,
        match="Unexpected RECORD",
    ):
        verify_wheel_record(
            *fixture(tmp_path, change_files=change)
        )


@pytest.mark.parametrize(
    "name",
    [
        "../outside.py",
        "/absolute.py",
        "example/../outside.py",
        "example\\outside.py",
        "example/./__init__.py",
        "EXAMPLE/__INIT__.PY",
        "",
    ],
)
def test_invalid_record_path(tmp_path, name):
    def change(rows):
        rows[0][0] = name

    with pytest.raises(WheelRecordError):
        verify_wheel_record(
            *fixture(tmp_path, change_rows=change)
        )


@pytest.mark.parametrize(
    "value",
    [
        "",
        "md5=" + "a" * 32,
        "sha512=" + "a" * 86,
        "sha256=invalid",
        "sha256=" + "a" * 44,
        "sha256=" + "+" * 43,
        "sha256=" + "/" * 43,
        "sha256=" + "a" * 42 + "B",
        "sha256=" + "a" * 43 + "=",
    ],
)
def test_invalid_record_digest(tmp_path, value):
    def change(rows):
        rows[0][1] = value

    with pytest.raises(WheelRecordError):
        verify_wheel_record(
            *fixture(tmp_path, change_rows=change)
        )


@pytest.mark.parametrize(
    "value",
    [
        "",
        "-1",
        "+1",
        "01",
        "1.0",
        "1e2",
        " 1",
        "1 ",
        "99999999999",
        "9999999999",
    ],
)
def test_invalid_record_size(tmp_path, value):
    def change(rows):
        rows[0][2] = value

    with pytest.raises(WheelRecordError):
        verify_wheel_record(
            *fixture(tmp_path, change_rows=change)
        )


@pytest.mark.parametrize(
    "field,value",
    [
        (1, "sha256=" + "a" * 43),
        (2, "0"),
    ],
)
def test_record_self_hash_rejected(
    tmp_path, field, value
):
    def change(rows):
        rows[-1][field] = value

    with pytest.raises(
        WheelRecordError,
        match="must not hash itself",
    ):
        verify_wheel_record(
            *fixture(tmp_path, change_rows=change)
        )


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"\xff",
        b"\x00",
        b"invalid",
        b"one,two",
        b"one,two,three,four",
        b'"unterminated',
    ],
)
def test_malformed_record(tmp_path, raw):
    with pytest.raises(WheelRecordError):
        verify_wheel_record(
            *fixture(
                tmp_path,
                record_override=raw,
            )
        )


def test_record_size_limit(tmp_path, monkeypatch):
    arguments = fixture(tmp_path)

    monkeypatch.setattr(
        module, "MAX_METADATA_BYTES", 1
    )

    with pytest.raises(WheelRecordError):
        verify_wheel_record(*arguments)


def test_member_count_limit(tmp_path, monkeypatch):
    arguments = fixture(tmp_path)

    monkeypatch.setattr(
        module, "MAX_MEMBERS", 1
    )

    with pytest.raises(WheelRecordError):
        verify_wheel_record(*arguments)


def test_expanded_size_limit(tmp_path, monkeypatch):
    arguments = fixture(tmp_path)

    monkeypatch.setattr(
        module, "MAX_EXPANDED_BYTES", 1
    )

    with pytest.raises(WheelRecordError):
        verify_wheel_record(*arguments)


def test_archive_hash_revalidated(tmp_path):
    path, wheel = fixture(tmp_path)

    raw = path.read_bytes()

    path.write_bytes(
        bytes([raw[0] ^ 1]) + raw[1:]
    )

    with pytest.raises(WheelRecordError):
        verify_wheel_record(path, wheel)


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

    verify_wheel_record(*arguments)


def test_package_code_not_executed(tmp_path):
    marker = tmp_path / "executed"

    def change(files):
        # Unlisted executable content must be rejected.
        files["example/execute.py"] = (
            f"open({str(marker)!r}, 'w').write('x')"
        ).encode("utf-8")

    with pytest.raises(WheelRecordError):
        verify_wheel_record(
            *fixture(tmp_path, change_files=change)
        )

    assert not marker.exists()


def test_read_only_verification(tmp_path):
    path, wheel = fixture(tmp_path)

    before = path.stat()
    raw = path.read_bytes()

    verify_wheel_record(path, wheel)

    after = path.stat()

    assert before.st_mtime_ns == after.st_mtime_ns
    assert before.st_ctime_ns == after.st_ctime_ns
    assert path.read_bytes() == raw
