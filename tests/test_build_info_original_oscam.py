"""Regression tests for original OSCam source fragments."""

from dataclasses import replace

import pytest

from app.services.build_info.service import (
    prepare_branding,
)

from app.services.build_info.settings import (
    BrandingSettings,
    BuildInfoError,
)

from app.services.build_info.metadata import (
    BuildMetadata,
)

from app.services.build_info.backup_bundle import (
    restore_bundle,
)


C_FILE = "oscam.c"
HTML_FILE = "webif/status/status.html"

ORIGINAL_C = r"""
		fprintf(fp, "Unix Starttime: %" PRId64 "\n", (int64_t)walltime);
		fprintf(fp, "Starttime:      %02d.%02d.%04d %02d:%02d:%02d\n",
				st.tm_mday, st.tm_mon + 1, st.tm_year + 1900,
				st.tm_hour, st.tm_min, st.tm_sec);
	}

	fprintf(fp, "Build Date:     %s\n", CS_BUILD_DATE);
	fprintf(fp, "Version:        %s@%s\n", CS_VERSION, CS_GIT_COMMIT);
	fprintf(fp, "Compiler:       %s\n", CS_TARGET);
#ifdef USE_COMPRESS
	fprintf(fp, "Compression:    %s, level %s\n", COMP_VERSION, COMP_LEVEL);
#endif
	fprintf(fp, "Box Type:       %s (%s)\n", boxtype_get(), boxname_get());
	fprintf(fp, "PID:            %d\n", getppid());
	fprintf(fp, "TempDir:        %s\n", cs_tmpdir);
#ifdef MODULE_GBOX
	if(cfg.gbox_tmp_dir == NULL)
	{
		fprintf(fp, "GBox tmp_dir:   not defined using: %s\n", cs_tmpdir);
	}
	else
	{
		fprintf(fp, "GBox tmp_dir:   %s\n", cfg.gbox_tmp_dir);
	}
#endif

	fprintf(fp, "ConfigDir:      %s\n", cs_confdir);

#ifdef WEBIF
	fprintf(fp, "WebifPort:      %d\n", cfg.http_port);
#endif

#ifdef WITH_SIGNING
	fprintf(fp, "\n");
	fprintf(fp, "Signature:      %s\n", (osi.is_verified ? "Valid - successfully verified using built-in Public Key" : "Invalid - wrong signature or internal error occured!"));
	fprintf(fp, "  Binary:       %s%s\n", osi.resolved_binfile, osi.binfile_exists ? "" : " is inaccessible!");
	fprintf(fp, "  Signer:       %s\n", config_ssl);
	fprintf(fp, "  SHA256:       %s\n", osi.hash_sha256 ? osi.hash_sha256 : "n/a");
	fprintf(fp, "Certificate:    %s %s Certificate\n", ((osi.cert_is_valid_self || osi.cert_is_valid_system) ? "Trusted" : "Untrusted"), (osi.cert_is_cacert ? "CA" : "self signed"));
	fprintf(fp, "  Subject:      %s\n", osi.cert_subject);
	fprintf(fp, "  Issuer:       %s\n", osi.cert_issuer);
	fprintf(fp, "  Version:      %d\n", osi.cert_version);
	fprintf(fp, "  Serial:       %s\n", osi.cert_serial);
	fprintf(fp, "  Fingerprint:  %s\n", osi.cert_fingerprint);
	fprintf(fp, "  Valid from:   %s\n", osi.cert_valid_from);
	fprintf(fp, "  Valid to:     %s\n", osi.cert_valid_to);
	fprintf(fp, "  Status:       %s\n", (osi.cert_is_expired ? "Expired" : "Valid"));
	fprintf(fp, "  Type:         %s\n", osi.pkey_type);
	if (osi.system_ca_file) fprintf(fp, "System CA:      %s\n", osi.system_ca_file);
#endif
""".encode("utf-8")


ORIGINAL_HTML = """
<DIV ID="subnav">
	<UL ID="nav">
		<LI><B>##HTTPOSCAMLABEL## ##CS_VERSION##</B></LI>
		<LI CLASS="configmenu"><A HREF="##SCM_URL##/commit/##CS_GIT_COMMIT##" TARGET="_blank">Commit</A></LI>
		<LI CLASS="configmenu"><A HREF="##SCM_URL##/commits/master" TARGET="_blank">Timeline</A></LI>
		<LI CLASS="configmenu"><A HREF="#statusfooter">Status</A></LI>
##TPLPOLLINGSET##
""".encode("utf-8")


@pytest.fixture
def original():
    return {
        C_FILE: ORIGINAL_C,
        HTML_FILE: ORIGINAL_HTML,
    }


def prepare(files, **options):
    arguments = {
        "source_id": "test-source",
        "revision": "efe064ec",
        "settings": BrandingSettings(
            camname="OSCam-Emu-Icam",
            c_build="by speedy005",
            html_build="- build - by speedy005",
            enabled=True,
        ),
        "metadata": BuildMetadata(
            build_text="by speedy005",
            compiler_flags="-O2 -pipe",
            compiler_option="-O2",
            toolchain="test-arm",
            libraries=(
                "OpenSSL: 3.6.5 (Sysroot-Metadaten)",
            ),
        ),
    }

    arguments.update(options)

    return prepare_branding(
        files,
        **arguments,
    )


def test_both_files_modified(original):
    result = prepare(original)

    assert set(result.changed_files) == {
        C_FILE, HTML_FILE
    }


def test_original_input_unchanged(original):
    prepare(original)

    assert original[C_FILE] == ORIGINAL_C
    assert original[HTML_FILE] == ORIGINAL_HTML


def test_original_starttime_preserved(original):
    result = prepare(original)

    prefix = ORIGINAL_C.split(
        b'\tfprintf(fp, "Build Date:'
    )[0]

    assert result.files[C_FILE].startswith(
        prefix
    )


def test_original_runtime_block_preserved(original):
    result = prepare(original)

    anchor = b'#ifdef USE_COMPRESS'

    suffix = ORIGINAL_C[
        ORIGINAL_C.index(anchor):
    ]

    assert result.files[C_FILE].endswith(
        suffix
    )


@pytest.mark.parametrize(
    "token",
    [
        b"CS_BUILD_DATE",
        b"CS_VERSION",
        b"CS_GIT_COMMIT",
        b"CS_TARGET",
        b"COMP_VERSION",
        b"COMP_LEVEL",
        b"boxtype_get()",
        b"getppid()",
        b"cfg.gbox_tmp_dir",
        b"cfg.http_port",
        b"osi.is_verified",
        b"osi.hash_sha256",
        b"osi.cert_fingerprint",
        b"osi.system_ca_file",
    ],
)
def test_original_symbols_preserved(
    original, token
):
    result = prepare(original)

    assert result.files[C_FILE].count(
        token
    ) == ORIGINAL_C.count(token)


def test_custom_version(original):
    result = prepare(original)

    assert b"OSCam-Emu-Icam" in (
        result.files[C_FILE]
    )


def test_build_text(original):
    result = prepare(original)

    assert b"by speedy005" in (
        result.files[C_FILE]
    )


def test_library_metadata(original):
    result = prepare(original)

    assert (
        b"3.6.5 (Sysroot-Metadaten)"
        in result.files[C_FILE]
    )


def test_html_original_lines_preserved(original):
    result = prepare(original)

    for line in ORIGINAL_HTML.splitlines():
        if line.strip():
            assert line in result.files[HTML_FILE]


def test_html_position(original):
    result = prepare(original)

    content = result.files[HTML_FILE]

    assert (
        content.index(b"##HTTPOSCAMLABEL##")
        < content.index(b"- build - by speedy005")
        < content.index(b">Commit</A>")
    )


def test_custom_html_color(original):
    result = prepare(
        original,
        color="#ff0000",
    )

    assert b"#ff0000" in result.files[HTML_FILE]


def test_c_only(original):
    result = prepare(
        original,
        enable_html=False,
    )

    assert result.files[HTML_FILE] == ORIGINAL_HTML
    assert result.files[C_FILE] != ORIGINAL_C


def test_html_only(original):
    result = prepare(
        original,
        enable_c=False,
    )

    assert result.files[C_FILE] == ORIGINAL_C
    assert result.files[HTML_FILE] != ORIGINAL_HTML


def test_exact_restoration(original):
    result = prepare(original)

    restored = restore_bundle(
        result.backup,
        result.files,
        source_id="test-source",
        revision="efe064ec",
    )

    assert restored == original


def test_repeated_application(original):
    first = prepare(original)

    second = prepare(
        first.files,
        backup=first.backup,
    )

    assert second.files == first.files
    assert second.changed_files == ()


def test_updated_metadata(original):
    first = prepare(original)

    second = prepare(
        first.files,
        backup=first.backup,
        metadata=BuildMetadata(
            build_text="Updated build",
        ),
    )

    assert b"Updated build" in second.files[C_FILE]
    assert b"by speedy005" not in second.files[C_FILE]

    restored = restore_bundle(
        second.backup,
        second.files,
        source_id="test-source",
        revision="efe064ec",
    )

    assert restored == original


def test_disabled_restores_original(original):
    first = prepare(original)

    result = prepare(
        first.files,
        backup=first.backup,
        settings=BrandingSettings(
            enabled=False,
        ),
    )

    assert result.files == original


def test_modified_source_rejected(original):
    first = prepare(original)

    modified = dict(first.files)

    modified[C_FILE] += b"\n/* external change */\n"

    with pytest.raises(BuildInfoError):
        prepare(
            modified,
            backup=first.backup,
        )


def test_wrong_revision_rejected(original):
    first = prepare(original)

    with pytest.raises(BuildInfoError):
        prepare(
            first.files,
            backup=first.backup,
            revision="different-revision",
        )


def test_crlf_preserved(original):
    files = {
        name: content.replace(b"\n", b"\r\n")
        for name, content in original.items()
    }

    result = prepare(files)

    for content in result.files.values():
        assert b"\n" not in content.replace(
            b"\r\n", b""
        )

    restored = restore_bundle(
        result.backup,
        result.files,
        source_id="test-source",
        revision="efe064ec",
    )

    assert restored == files
