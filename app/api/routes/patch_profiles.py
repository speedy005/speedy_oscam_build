"""Local patch profile API."""

from fastapi import APIRouter, HTTPException

from app.core import config
from app.services.patch_manager.service import (
    PatchManagerError,
)
from app.services.profile_manager.patch_profiles import (
    PatchProfile,
    get_profile,
    list_profiles,
    save_profile,
    delete_profile,
    export_profile,
    validate_profile_patches,
)


router = APIRouter(
    prefix="/api/patch-profiles",
    tags=["Patch Profiles"],
)


def root():
    return config.PROFILE_DIR / "patches"


def execute(function, *args):
    try:
        return function(*args)

    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=404,
            detail="Profile or required file not found.",
        ) from exc

    except FileExistsError as exc:
        raise HTTPException(
            status_code=409,
            detail="Profile storage conflict.",
        ) from exc

    except (ValueError, PatchManagerError) as exc:
        raise HTTPException(
            status_code=422,
            detail=str(exc)[:2048],
        ) from exc

    except OSError as exc:
        raise HTTPException(
            status_code=503,
            detail="Profile storage unavailable.",
        ) from exc


@router.get("")
def profiles_list():
    return execute(list_profiles, root())


@router.post("", status_code=201)
def profiles_create(payload: PatchProfile):
    execute(
        validate_profile_patches,
        payload,
        config.PATCH_DIR,
    )

    return execute(
        save_profile, root(), payload
    )


@router.post("/import", status_code=201)
def profiles_import(payload: PatchProfile):
    return execute(
        save_profile, root(), payload
    )


@router.get("/{profile_id}")
def profiles_detail(profile_id: str):
    return execute(
        get_profile, root(), profile_id
    )


@router.put("/{profile_id}")
def profiles_update(
    profile_id: str,
    payload: PatchProfile,
):
    execute(
        validate_profile_patches,
        payload,
        config.PATCH_DIR,
    )

    return execute(
        save_profile, root(), payload, profile_id
    )


@router.delete("/{profile_id}")
def profiles_delete(profile_id: str):
    return execute(
        delete_profile, root(), profile_id
    )


@router.get("/{profile_id}/export")
def profiles_export(profile_id: str):
    return execute(
        export_profile, root(), profile_id
    )


@router.post("/{profile_id}/duplicate", status_code=201)
def profiles_duplicate(profile_id: str):
    data = execute(
        export_profile, root(), profile_id
    )

    data["name"] = data["name"][:92] + " (copy)"

    profile = PatchProfile.model_validate(data)

    return execute(
        save_profile, root(), profile
    )


@router.post("/{profile_id}/validate")
def profiles_validate(profile_id: str):
    data = execute(
        export_profile, root(), profile_id
    )

    profile = PatchProfile.model_validate(data)

    return execute(
        validate_profile_patches,
        profile,
        config.PATCH_DIR,
    )
