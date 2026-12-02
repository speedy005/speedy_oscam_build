from fastapi import APIRouter, HTTPException

from app.services.toolchain_manager.installer import install_toolchain
from app.services.toolchain_manager.remover import remove_toolchain
from app.services.toolchain_manager.checker import check_toolchain
from app.services.toolchain_build_templates import (
    list_build_templates,
    get_build_template,
)


router = APIRouter(prefix="/api/toolchains", tags=["Toolchains"])


@router.get("/build-templates")
def toolchain_build_templates():
    try:
        templates = list_build_templates()
    except (OSError, ValueError) as exc:
        raise HTTPException(
            status_code=503,
            detail=f"Template-Katalog nicht verfügbar: {exc}",
        ) from exc

    return {
        "total": len(templates),
        "templates": [
            {key: value for key, value in item.items()
             if key != "settings"}
            for item in templates
        ],
    }


@router.get("/build-templates/{template_id}")
def toolchain_build_template_detail(template_id: str):
    try:
        return get_build_template(template_id)
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail=str(exc),
        ) from exc
    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=404,
            detail="Template nicht gefunden.",
        ) from exc
    except OSError as exc:
        raise HTTPException(
            status_code=503,
            detail="Template konnte nicht gelesen werden.",
        ) from exc


@router.post("/{toolchain_id}/install", status_code=201)
def toolchain_install(toolchain_id: str):
    try:
        result = install_toolchain(toolchain_id)

        return {
            "toolchain_id": result["toolchain_id"],
            "installed": result["installed"],
            "verified": (
                result["download"]["verified"]
                and result["extraction"]["verified"]
            ),
            "download_size_bytes": result["download"]["size_bytes"],
            "sha256": result["download"]["sha256"],
        }

    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Toolchain-Datei nicht gefunden.") from exc

    except OSError as exc:
        raise HTTPException(
            status_code=500,
            detail="Ein Dateisystemfehler ist bei der Toolchain-Installation aufgetreten.",
        ) from exc

    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail="Die Toolchain-Installation ist fehlgeschlagen.",
        ) from exc



@router.get("/{toolchain_id}/check")
def toolchain_check(toolchain_id: str):
    try:
        return check_toolchain(toolchain_id)

    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=404,
            detail="Toolchain-Konfiguration nicht gefunden.",
        ) from exc

    except OSError as exc:
        raise HTTPException(
            status_code=500,
            detail="Die Toolchain konnte nicht geprüft werden.",
        ) from exc

    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail="Die Toolchain-Prüfung ist fehlgeschlagen.",
        ) from exc


@router.delete("/{toolchain_id}")
def toolchain_remove(toolchain_id: str, confirmed: bool = False):
    """Remove a catalog toolchain only after explicit confirmation."""
    if not confirmed:
        raise HTTPException(
            status_code=400,
            detail="Die Entfernung muss ausdrücklich bestätigt werden.",
        )

    try:
        return remove_toolchain(toolchain_id, confirmed=True)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except OSError as exc:
        raise HTTPException(
            status_code=500,
            detail="Die Toolchain konnte nicht entfernt werden.",
        ) from exc


@router.get("/download-sources")
def toolchain_download_sources():
    from app.services.toolchain_manager.download_catalog import (
        load_toolchain_sources,
    )

    try:
        sources = load_toolchain_sources()
    except (OSError, ValueError) as exc:
        raise HTTPException(
            status_code=503,
            detail="Toolchain-Quellenkatalog nicht verfügbar.",
        ) from exc

    return {
        "total": len(sources),
        "verification_pending": len(sources),
        "download_authorized": 0,
        "sources": list(sources),
    }


@router.get("/download-status")
def toolchain_download_status():
    from app.services.toolchain_manager.update_planner import (
        summarize_download_availability,
    )

    try:
        return summarize_download_availability()
    except (OSError, ValueError) as exc:
        raise HTTPException(
            status_code=503,
            detail="Toolchain-Downloadstatus nicht verfügbar.",
        ) from exc


from dataclasses import asdict
import re

from app.core.config import TOOLCHAIN_DIR, BACKUP_DIR

from app.services.toolchain_manager.download_catalog import (
    load_download_catalog,
    load_toolchain_sources,
)

from app.services.toolchain_manager.verified_downloader import (
    select_download,
)

from app.services.toolchain_manager.update_planner import (
    plan_updates,
    summarize_updates,
)

from app.services.toolchain_manager.update_guard import (
    UpdateApproval,
    create_update_approval,
)

from app.services.toolchain_manager.update_executor import (
    execute_toolchain_update,
)

from app.services.toolchain_manager.update_batch import (
    execute_batch_updates,
)


def _update_catalog():
    sources = {
        item["toolchain_id"]: item
        for item in load_toolchain_sources()
    }

    catalog = tuple(
        entry for entry in load_download_catalog()
        if entry.toolchain_id in sources
        and entry.toolchain_id.casefold() != "native"
        and entry.provider == sources[entry.toolchain_id]["provider"]
        and entry.url == sources[entry.toolchain_id]["url"]
        and entry.filename == sources[entry.toolchain_id]["filename"]
    )

    return sources, catalog


def _update_approval(toolchain_id, fingerprint):
    if (
        not isinstance(toolchain_id, str)
        or not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}",
            toolchain_id,
        )
        or ".." in toolchain_id
        or toolchain_id.casefold() == "native"
        or not isinstance(fingerprint, str)
        or not re.fullmatch(r"[a-f0-9]{64}", fingerprint)
    ):
        raise ValueError("Invalid update approval.")

    return UpdateApproval(
        toolchain_id=toolchain_id,
        fingerprint=fingerprint,
    )



from app.services.toolchain_manager.installer import resolve_addresses

from app.services.toolchain_manager.update_guard import (
    create_original_update_approval,
    validate_original_update_approval,
)

from app.services.toolchain_manager.installation_metadata import (
    read_original_metadata,
)

from app.services.toolchain_manager.update_planner import (
    compare_original_package,
)

from app.services.toolchain_manager.verified_downloader import (
    probe_original_package,
)


def _original_update_context(toolchain_id):
    _update_approval(toolchain_id, "0" * 64)

    sources, _ = _update_catalog()
    source = sources.get(toolchain_id)

    if source is None:
        raise ValueError("Original source unavailable.")

    if any(
        entry.toolchain_id.casefold() == toolchain_id.casefold()
        for entry in load_download_catalog()
    ):
        raise ValueError("SHA256 catalog takes precedence.")

    installed = read_original_metadata(
        TOOLCHAIN_DIR / toolchain_id,
        expected_id=toolchain_id,
    )

    if installed is None:
        raise ValueError("Original installation metadata missing.")

    if installed["original_md5"] == source["original_md5"]:
        raise ValueError("No new original checksum available.")

    remote = probe_original_package(
        toolchain_id,
        resolver=resolve_addresses,
    )

    plan = compare_original_package(
        installed, source, remote
    )

    if plan["actionable"] is not True:
        raise ValueError("Original update unavailable.")

    return source, remote, plan


@router.get("/updates")
def toolchain_updates():
    try:
        sources, catalog = _update_catalog()

        plans = plan_updates(
            TOOLCHAIN_DIR,
            tuple(sources),
            catalog,
        )

        result = summarize_updates(plans)

        sha_ids = {
            entry.toolchain_id.casefold()
            for entry in load_download_catalog()
        }

        for item in result["items"]:
            tid = item["toolchain_id"]

            if tid.casefold() in sha_ids:
                continue

            if tid.casefold() == "native":
                continue

            try:
                installed = read_original_metadata(
                    TOOLCHAIN_DIR / tid,
                    expected_id=tid,
                )
            except (OSError, ValueError):
                continue

            if installed is None:
                continue

            source = sources[tid]

            changed = (
                installed["original_md5"]
                != source["original_md5"]
            )

            item.update({
                "verification_method": "original_md5",
                "provider_sha256_verified": False,
                "installed_version": "unknown",
                "available_version": "unknown",
                "remote_availability_verified": False,
                "actionable": False,
                "status": (
                    "original_update_candidate"
                    if changed
                    else "original_checksum_unchanged"
                ),
            })

        result["original_update_candidates"] = sum(
            item["status"] == "original_update_candidate"
            for item in result["items"]
        )

        from collections import Counter

        result["counts"] = dict(Counter(
            item["status"] for item in result["items"]
        ))

        result["actionable"] = sum(
            item.get("actionable") is True
            for item in result["items"]
        )

        result["download_bytes"] = sum(
            item.get("download_bytes") or 0
            for item in result["items"]
            if item.get("actionable") is True
        )

        result["updates_available"] = sum(
            item["status"] == "update_available"
            for item in result["items"]
        )

        return result

    except (OSError, ValueError) as exc:
        raise HTTPException(
            status_code=503,
            detail="Toolchain-Updateplanung nicht verfügbar.",
        ) from exc


@router.get("/updates/{toolchain_id}/preview")
def toolchain_update_preview(toolchain_id: str):
    try:
        _, catalog = _update_catalog()

        if not any(
            entry.toolchain_id == toolchain_id
            for entry in catalog
        ):
            source, remote, plan = _original_update_context(
                toolchain_id
            )

            approval = create_original_update_approval(
                TOOLCHAIN_DIR, source, remote
            )

            return {
                "approval": asdict(approval),
                "plan": plan,
                "verification_method": "original_md5",
                "provider_sha256_verified": False,
                "backup_required": True,
                "confirmation_required": True,
            }

        entry = select_download(toolchain_id, catalog)

        approval = create_update_approval(
            TOOLCHAIN_DIR, entry
        )

        plans = plan_updates(
            TOOLCHAIN_DIR,
            (toolchain_id,),
            (entry,),
        )

        if plans[0].status.value != "update_available":
            raise ValueError("Update unavailable.")

        if create_update_approval(
            TOOLCHAIN_DIR, entry
        ) != approval:
            raise ValueError("Update preview changed.")

        return {
            "approval": asdict(approval),
            "plan": plans[0].to_dict(),
            "backup_required": True,
            "confirmation_required": True,
        }

    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail=str(exc),
        ) from exc
    except OSError as exc:
        raise HTTPException(
            status_code=503,
            detail="Updatevorschau nicht verfügbar.",
        ) from exc


@router.post("/updates/{toolchain_id}/execute")
def toolchain_update_execute(toolchain_id: str, request: dict):
    try:
        if (
            set(request) != {"confirmed", "fingerprint"}
            or request["confirmed"] is not True
        ):
            raise ValueError(
                "Explicit update confirmation required."
            )

        approval = _update_approval(
            toolchain_id,
            request["fingerprint"],
        )

        _, catalog = _update_catalog()

        if not any(
            entry.toolchain_id == toolchain_id
            for entry in catalog
        ):
            source, remote, _ = _original_update_context(
                toolchain_id
            )

            validate_original_update_approval(
                TOOLCHAIN_DIR, source, remote, approval
            )

            return execute_toolchain_update(
                toolchain_id,
                approval,
                BACKUP_DIR / "toolchains",
                confirmed=True,
                original_source=source,
                original_remote=remote,
            )

        select_download(toolchain_id, catalog)

        return execute_toolchain_update(
            toolchain_id,
            approval,
            BACKUP_DIR / "toolchains",
            confirmed=True,
        )

    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail=str(exc),
        ) from exc
    except OSError as exc:
        raise HTTPException(
            status_code=500,
            detail="Toolchain-Update fehlgeschlagen.",
        ) from exc


@router.post("/updates/batch")
def toolchain_update_batch(request: dict):
    try:
        if (
            set(request) != {
                "confirmed", "approvals", "stop_on_error"
            }
            or request["confirmed"] is not True
            or type(request["stop_on_error"]) is not bool
            or not isinstance(request["approvals"], list)
            or not 1 <= len(request["approvals"]) <= 101
        ):
            raise ValueError("Invalid batch update request.")

        _, catalog = _update_catalog()

        approvals = []
        seen = set()
        original_contexts = {}

        for item in request["approvals"]:
            if (
                not isinstance(item, dict)
                or set(item) != {
                    "toolchain_id", "fingerprint"
                }
            ):
                raise ValueError("Invalid batch approval.")

            approval = _update_approval(
                item["toolchain_id"],
                item["fingerprint"],
            )

            key = approval.toolchain_id.casefold()

            if key in seen:
                raise ValueError("Duplicate update approval.")

            seen.add(key)

            tid = approval.toolchain_id

            if any(
                entry.toolchain_id == tid
                for entry in catalog
            ):
                select_download(tid, catalog)
            else:
                source, remote, _ = _original_update_context(tid)

                validate_original_update_approval(
                    TOOLCHAIN_DIR, source, remote, approval
                )

                original_contexts[tid] = (source, remote)

            approvals.append(approval)

        return execute_batch_updates(
            tuple(approvals),
            BACKUP_DIR / "toolchains",
            confirmed=True,
            stop_on_error=request["stop_on_error"],
            **(
                {"original_contexts": original_contexts}
                if original_contexts
                else {}
            ),
        )

    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail=str(exc),
        ) from exc
    except OSError as exc:
        raise HTTPException(
            status_code=500,
            detail="Sammelupdate fehlgeschlagen.",
        ) from exc


# Speedy independent library inspection

from app.services.toolchain_catalog import list_toolchains
from app.services.library_manager.catalog import LIBRARY_CATALOG
from app.services.library_manager.sysroot import discover_sysroot
from app.services.library_manager.version_discovery import (
    discover_version_evidence,
)


@router.get("/libraries/catalog")
def toolchain_library_catalog():
    return {
        "total": len(LIBRARY_CATALOG),
        "libraries": [
            asdict(item)
            for item in LIBRARY_CATALOG
        ],
    }


@router.get("/{toolchain_id}/libraries")
def toolchain_libraries(toolchain_id: str):
    if (
        not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}",
            toolchain_id,
        )
        or ".." in toolchain_id
        or toolchain_id.casefold() == "native"
    ):
        raise HTTPException(
            status_code=400,
            detail="Invalid cross-toolchain ID.",
        )

    try:
        matches = [
            item for item in list_toolchains()
            if item["id"] == toolchain_id
        ]

        if len(matches) != 1:
            raise HTTPException(
                status_code=404,
                detail="Toolchain not found.",
            )

        item = matches[0]

        if not item["installed"]:
            raise HTTPException(
                status_code=409,
                detail="Toolchain not installed.",
            )

        layout = discover_sysroot(
            TOOLCHAIN_DIR / toolchain_id,
            configured_sysroot=item.get("sysroot", ""),
        )

        report = discover_version_evidence(
            layout.sysroot,
            pkgconfig_dirs=tuple(
                directory.relative_to(
                    layout.sysroot
                ).as_posix()
                for directory in layout.pkgconfig_dirs
            ),
            include_dirs=tuple(
                directory.relative_to(
                    layout.sysroot
                ).as_posix()
                for directory in layout.include_dirs
            ),
        )

        libraries = []

        for definition in LIBRARY_CATALOG:
            evidence = tuple(
                entry for entry in report.evidence
                if entry.family == definition.library_id
            )

            versions = {
                entry.version for entry in evidence
            }

            sources = {
                entry.source for entry in evidence
            }

            if not versions:
                status = "unknown"
                version = None
            elif len(versions) > 1:
                status = "conflict"
                version = None
            else:
                version = next(iter(versions))
                status = (
                    "corroborated"
                    if len(sources) > 1
                    else "detected"
                )

            libraries.append({
                "library_id": definition.library_id,
                "display_name": definition.display_name,
                "system_library": definition.system_library,
                "version": version,
                "status": status,
                "evidence_count": len(evidence),
                "update_supported": False,
            })

        return {
            "toolchain_id": toolchain_id,
            "sysroot_detection": layout.detection,
            "read_only": True,
            "total": len(libraries),
            "libraries": libraries,
            "discovery": report.to_dict(),
        }

    except (OSError, ValueError) as exc:
        raise HTTPException(
            status_code=503,
            detail="Library inspection unavailable.",
        ) from exc


# Independent library update planning.

from app.services.toolchain_manager.update_planner import (
    plan_library_update,
)


@router.post("/{toolchain_id}/libraries/update-preview")
def toolchain_library_update_preview(
    toolchain_id: str,
    request: dict,
):
    """Compare a proposed version without changing the toolchain."""

    try:
        if (
            not isinstance(request, dict)
            or set(request) != {
                "library_id",
                "available_version",
            }
        ):
            raise ValueError("Invalid library update request.")

        family = request["library_id"]
        available = request["available_version"]

        if (
            not isinstance(family, str)
            or not isinstance(available, str)
            or not re.fullmatch(
                r"[A-Za-z0-9][A-Za-z0-9_.+-]{0,127}",
                available,
            )
        ):
            raise ValueError("Invalid library or version.")

        definitions = [
            item for item in LIBRARY_CATALOG
            if item.library_id == family
        ]

        if len(definitions) != 1:
            raise ValueError("Unknown library.")

        definition = definitions[0]

        inspection = toolchain_libraries(toolchain_id)

        matches = [
            item for item in inspection["libraries"]
            if item["library_id"] == family
        ]

        if len(matches) != 1:
            raise ValueError("Library inspection unavailable.")

        installed = matches[0]

        version = (
            installed["version"]
            if installed["status"] in {
                "detected", "corroborated"
            }
            else None
        )

        plan = plan_library_update(
            family,
            version,
            available,
            compatibility_verified=False,
            system_library=definition.system_library,
        )

        return {
            "toolchain_id": toolchain_id,
            "library_id": family,
            "installed_version_status": installed["status"],
            "available_version_source": "user_proposed",
            "available_version_verified": False,
            "remote_availability_verified": False,
            "plan": plan,
            "read_only": True,
        }

    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail=str(exc),
        ) from exc
    except OSError as exc:
        raise HTTPException(
            status_code=503,
            detail="Library update planning unavailable.",
        ) from exc


# Explicit upstream library version check.

from app.services.toolchain_manager.versions import (
    LIBRARY_UPDATE_PROVIDERS,
    check_library_variant_update,
)


@router.post("/{toolchain_id}/libraries/check-updates")
def toolchain_library_online_check(
    toolchain_id: str,
    request: dict,
):
    """Check upstream version metadata without downloading archives."""

    try:
        if (
            not isinstance(request, dict)
            or set(request) != {
                "library_id", "confirmed"
            }
            or request["confirmed"] is not True
        ):
            raise ValueError(
                "Explicit library metadata check required."
            )

        family = request["library_id"]

        if not isinstance(family, str):
            raise ValueError("Invalid library ID.")

        definitions = [
            item for item in LIBRARY_CATALOG
            if item.library_id == family
        ]

        if len(definitions) != 1:
            raise ValueError("Unknown library.")

        definition = definitions[0]

        if definition.system_library:
            raise ValueError("System library is protected.")

        if family not in LIBRARY_UPDATE_PROVIDERS:
            raise ValueError(
                "Online library provider not yet supported."
            )

        inspection = toolchain_libraries(toolchain_id)

        matches = [
            item for item in inspection["libraries"]
            if item["library_id"] == family
        ]

        if len(matches) != 1:
            raise ValueError("Library inspection unavailable.")

        installed = matches[0]

        if (
            installed["status"] not in {
                "detected", "corroborated"
            }
            or not isinstance(installed["version"], str)
            or not installed["version"]
        ):
            raise ValueError(
                "Installed library version unknown."
            )

        result = check_library_variant_update(
            family,
            installed["version"],
        )

        selection = result["selection"]
        available = result["available_version"]

        plan = None

        if available is not None:
            plan = plan_library_update(
                family,
                installed["version"],
                available,
                compatibility_verified=False,
                system_library=definition.system_library,
            )

        return {
            "toolchain_id": toolchain_id,
            "library_id": family,
            "installed_version": installed["version"],
            "installed_version_status": installed["status"],
            "available_version": available,
            "provider": result["provider"],
            "provider_checked": result["provider_checked"],
            "variant": result["variant"],
            "status": result["status"],
            "candidate_archives": result["candidate_archives"],
            "selection": selection,
            "plan": plan,
            "read_only": True,
            "compatibility_verified": False,
            "download_authorized": False,
            "execution_authorized": False,
        }

    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail=str(exc),
        ) from exc

    except OSError as exc:
        raise HTTPException(
            status_code=503,
            detail="Library provider unavailable.",
        ) from exc


@router.post("/build-templates/{template_id}/preview")
def toolchain_build_preview(
    template_id: str,
    machine: str | None = None,
):
    """Prepare an independent toolchain build description."""
    template = toolchain_build_template_detail(template_id)

    method = template.get("method")

    ctng_configuration = None

    freetz_configuration = None

    if method == "FREETZ":
        from app.services.toolchain_manager.local_preparation import (
            resolve_freetz_template_configuration,
        )

        freetz_configuration = (
            resolve_freetz_template_configuration(template)
        )


    if method == "CTNG":
        from app.services.toolchain_manager.local_preparation import (
            resolve_ctng_template_configuration,
        )

        ctng_configuration = resolve_ctng_template_configuration(
            template
        )


    if method not in {"CTNG", "OESDK", "ANDK", "FREETZ"}:
        raise HTTPException(
            status_code=400,
            detail="Unsupported toolchain build method.",
        )

    workflows = {
        "CTNG": (
            "prepare_local_sources",
            "configure_crosstool_ng",
            "create_toolchain",
        ),
        "OESDK": (
            "verify_sdk_archive",
            "prepare_sdk",
            "integrate_sdk",
        ),
        "ANDK": (
            "verify_ndk_archive",
            "prepare_ndk",
            "integrate_ndk",
        ),
        "FREETZ": (
            "prepare_local_sources",
            "configure_freetz",
            "create_toolchain",
        ),
    }

    openembedded_target = None

    if method == "OESDK":
        from app.services.toolchain_manager.local_preparation import (
            parse_openembedded_template_settings,
            LocalArchiveError,
        )

        try:
            openembedded_target = (
                parse_openembedded_template_settings(
                    template,
                    machine=machine,
                )
            )
        except LocalArchiveError as exc:
            raise HTTPException(
                status_code=400,
                detail=str(exc),
            ) from exc

        openembedded_target.update({
            "local_sdk_supported": True,
            "relocation_required": True,
            "relocation_verified": False,
            "compiler_execution_verified": False,
            "installation_authorized": False,
        })

    elif machine is not None:
        raise HTTPException(
            status_code=400,
            detail="Machine selection requires an OpenEmbedded template.",
        )

    android_target = None

    if method == "ANDK":
        from app.services.toolchain_manager.local_preparation import (
            ANDROID_TEMPLATE_API_LEVELS,
            parse_android_template_settings,
        )

        levels = ANDROID_TEMPLATE_API_LEVELS.get(template_id)

        if not levels:
            raise HTTPException(
                status_code=400,
                detail="Unsupported Android build template.",
            )

        original = parse_android_template_settings(template)

        android_target = {
            "architecture": "armv7a",
            "target": "armv7a-linux-androideabi",
            "api_levels": list(levels),
            "default_api_level": (
                levels[0] if len(levels) == 1 else None
            ),
            "api_selection_required": len(levels) > 1,
            "local_ndk_supported": True,
            "original_settings_verified": True,
            "original_settings": original,
            "compiler_execution_verified": False,
            "execution_authorized": False,
        }

    return {
        "template_id": template_id,
        "method": method,
        "template": template,
        "android_target": android_target,
        "ctng_configuration": ctng_configuration,
        "freetz_configuration": freetz_configuration,
        "openembedded_target": openembedded_target,
        "workflow": [
            *workflows[method],
            "verify_toolchain",
            "prepare_library_integration",
            "register_toolchain",
        ],
        "local_sources_supported": True,
        "execution_implemented": False,
        "planning_only": True,
        "confirmation_required": True,
        "build_started": False,
        "checkout_started": False,
        "execution_authorized": False,
        "nitro_required": False,
        "github_release_required": False,
    }


@router.get("/{toolchain_id}/libraries/updater-status")
def toolchain_library_updater_status(toolchain_id: str):
    """Expose current TUP capabilities without executing operations."""
    from app.services.toolchain_manager import update_executor
    from app.services.library_manager import packaging_service

    inspection = toolchain_libraries(toolchain_id)

    return {
        "toolchain_id": inspection["toolchain_id"],
        "updater": "Speedy TUP",
        "toolchain_download_retained": True,
        "toolchain_update_retained": True,
        "single_update_retained": True,
        "batch_update_retained": True,
        "backup_restore_retained": True,
        "library_update_production_ready": False,
        "full_nitro_feature_parity_verified": False,
        "capability_status_only": True,
        "independent": True,
        "nitro_runtime_required": False,
        "github_release_required": False,
        "library_inventory_available": True,
        "library_version_check_available": True,
        "library_update_preview_available": True,
        "local_archive_preparation_implemented": callable(
            getattr(
                packaging_service,
                "archive_staged_library_result",
                None,
            )
        ),
        "replacement_preparation_implemented": callable(
            getattr(
                update_executor,
                "prepare_toolchain_library_replacement",
                None,
            )
        ),
        "atomic_exchange_implemented": callable(
            getattr(
                update_executor,
                "_exchange_library_replacement_trees",
                None,
            )
        ),
        "library_activation_available": False,
        "library_activation_status": "production_disabled",
        "read_only": True,
        "download_started": False,
        "installation_started": False,
        "build_started": False,
        "checkout_started": False,
    }


@router.get("/{toolchain_id}/backups")
def toolchain_backup_list(toolchain_id: str):
    from app.services.toolchain_manager.backup_storage import (
        validate_id,
        list_toolchain_backups,
    )

    try:
        validate_id(toolchain_id)

        if toolchain_id.casefold() == "native":
            raise ValueError("Native toolchain is protected.")

        result = list_toolchain_backups(
            BACKUP_DIR / "toolchains",
            toolchain_id=toolchain_id,
        )

        return {
            "toolchain_id": toolchain_id,
            "backups": [
                {
                    "backup_id": record.backup_id,
                    "toolchain_id": record.toolchain_id,
                    "version": record.version,
                    "created_at": record.created_at,
                }
                for record in result["backups"]
            ],
            "invalid_backup_count": len(result["invalid"]),
            "read_only": True,
        }

    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail=str(exc),
        ) from exc

    except OSError as exc:
        raise HTTPException(
            status_code=500,
            detail="Backup directory unavailable.",
        ) from exc


@router.post("/{toolchain_id}/backups", status_code=201)
def toolchain_backup_create(toolchain_id: str, request: dict):
    from app.services.toolchain_manager.backup_storage import (
        validate_id,
        create_toolchain_backup,
    )
    from app.services.toolchain_manager.backup_manifest import (
        verify_backup_integrity,
    )

    if (
        type(request) is not dict
        or set(request) != {"confirmed"}
        or request["confirmed"] is not True
    ):
        raise HTTPException(
            status_code=400,
            detail="Explicit backup confirmation required.",
        )

    try:
        validate_id(toolchain_id)

        if toolchain_id.casefold() == "native":
            raise ValueError("Native toolchain is protected.")

        record = create_toolchain_backup(
            TOOLCHAIN_DIR,
            BACKUP_DIR / "toolchains",
            toolchain_id,
        )

        verification = verify_backup_integrity(
            BACKUP_DIR / "toolchains",
            record.backup_id,
        )

        return {
            "backup_id": record.backup_id,
            "toolchain_id": record.toolchain_id,
            "version": record.version,
            "created_at": record.created_at,
            "tree_sha256": verification["tree_sha256"],
            "backup_created": True,
            "integrity_verified": True,
        }

    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail=str(exc),
        ) from exc

    except OSError as exc:
        raise HTTPException(
            status_code=500,
            detail="Backup creation failed.",
        ) from exc


@router.get("/{toolchain_id}/backups/{backup_id}/verify")
def toolchain_backup_verify(
    toolchain_id: str,
    backup_id: str,
):
    from app.services.toolchain_manager.backup_storage import (
        validate_id,
        read_backup_record,
    )
    from app.services.toolchain_manager.backup_manifest import (
        verify_backup_integrity,
    )

    try:
        validate_id(toolchain_id)

        if toolchain_id.casefold() == "native":
            raise ValueError("Native toolchain is protected.")

        record = read_backup_record(
            BACKUP_DIR / "toolchains",
            backup_id,
        )

        if record.toolchain_id != toolchain_id:
            raise ValueError("Backup belongs to another toolchain.")

        verification = verify_backup_integrity(
            BACKUP_DIR / "toolchains",
            backup_id,
        )

        return {
            "toolchain_id": toolchain_id,
            "backup_id": backup_id,
            "tree_sha256": verification["tree_sha256"],
            "integrity_verified": True,
            "read_only": True,
        }

    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail=str(exc),
        ) from exc

    except OSError as exc:
        raise HTTPException(
            status_code=500,
            detail="Backup verification failed.",
        ) from exc


@router.post("/{toolchain_id}/backups/{backup_id}/restore")
def toolchain_backup_restore(
    toolchain_id: str,
    backup_id: str,
    request: dict,
):
    from app.services.toolchain_manager.backup_storage import (
        validate_id,
        read_backup_record,
    )
    from app.services.toolchain_manager.backup_manifest import (
        verify_backup_integrity,
    )
    from app.services.toolchain_manager.backup_restore import (
        restore_toolchain_backup,
    )
    from app.services.toolchain_manager.operation_scope import (
        toolchain_operation,
    )

    if (
        type(request) is not dict
        or set(request) != {"confirmed", "tree_sha256"}
        or request["confirmed"] is not True
        or type(request["tree_sha256"]) is not str
        or not re.fullmatch(
            r"[0-9a-f]{64}",
            request["tree_sha256"],
        )
    ):
        raise HTTPException(
            status_code=400,
            detail="Explicit verified restoration required.",
        )

    try:
        validate_id(toolchain_id)

        if toolchain_id.casefold() == "native":
            raise ValueError("Native toolchain is protected.")

        with toolchain_operation(
            TOOLCHAIN_DIR,
            create_root=True,
        ):
            record = read_backup_record(
                BACKUP_DIR / "toolchains",
                backup_id,
            )

            if record.toolchain_id != toolchain_id:
                raise ValueError(
                    "Backup belongs to another toolchain."
                )

            verification = verify_backup_integrity(
                BACKUP_DIR / "toolchains",
                backup_id,
            )

            if verification["tree_sha256"] != request["tree_sha256"]:
                raise ValueError(
                    "Backup differs from confirmed verification."
                )

            result = restore_toolchain_backup(
                TOOLCHAIN_DIR,
                BACKUP_DIR / "toolchains",
                backup_id,
                confirmed=True,
            )

            return {
                "toolchain_id": result.toolchain_id,
                "backup_id": result.backup_id,
                "version": result.version,
                "restored": result.restored,
                "replaced_existing": result.replaced_existing,
                "previous_backup_id": result.previous_backup_id,
            }

    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail=str(exc),
        ) from exc

    except OSError as exc:
        raise HTTPException(
            status_code=500,
            detail="Backup restoration failed.",
        ) from exc
