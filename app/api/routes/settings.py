from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from app.services.language_manager import (
    get_language_settings,
    reset_language,
    set_language,
)

from app.services.source_settings import (
    get_source_settings,
    set_source_settings,
)

router = APIRouter(prefix="/api/settings", tags=["Settings"])


class LanguageUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    language: str = Field(min_length=2, max_length=10)


@router.get("/language")
def read_language(request: Request):
    try:
        return get_language_settings(
            request.headers.get("accept-language")
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc))


@router.put("/language")
def update_language(payload: LanguageUpdate):
    try:
        return set_language(payload.language)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc))


@router.delete("/language")
def delete_language():
    try:
        return reset_language()
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc))


class SourceSettingsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_key: str = Field(min_length=1, max_length=255)
    revision: str = Field(default="HEAD", min_length=1, max_length=255)


@router.get("/source")
def read_source_settings():
    try:
        return get_source_settings()
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.put("/source")
def update_source_settings(payload: SourceSettingsUpdate):
    try:
        return set_source_settings(payload.source_key, payload.revision)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


# S3 preferences are stored only; no build is started.
from app.services.nitro_settings import settings_schema
from app.services.nitro_preferences import (
    get_nitro_preferences,
    set_nitro_preferences,
)


@router.get("/nitro/schema")
def read_nitro_schema():
    return settings_schema()


@router.get("/nitro")
def read_nitro_preferences():
    try:
        return get_nitro_preferences()
    except RuntimeError as exc:
        raise HTTPException(
            status_code=503,
            detail=str(exc),
        ) from exc


@router.put("/nitro")
def update_nitro_preferences(payload: dict):
    try:
        return set_nitro_preferences(payload)
    except ValueError as exc:
        raise HTTPException(
            status_code=422,
            detail=str(exc),
        ) from exc
    except RuntimeError as exc:
        raise HTTPException(
            status_code=503,
            detail=str(exc),
        ) from exc


# Legacy API compatibility. New clients use /nitro.
from app.services.nitro_preferences import (
    migrate_legacy_preferences,
    legacy_preferences_view,
)


@router.get("/s3/schema", deprecated=True)
def read_legacy_s3_schema():
    schema = settings_schema()

    general = schema["general"]

    general["S3_UPDATE_CHECK"] = general.pop(
        "SPEEDY_UPDATE_CHECK"
    )

    general["S3_URL_CHECK"] = general.pop(
        "SPEEDY_URL_CHECK"
    )

    return schema


@router.get("/s3", deprecated=True)
def read_legacy_s3_preferences():
    return legacy_preferences_view(
        read_nitro_preferences()
    )


@router.put("/s3", deprecated=True)
def update_legacy_s3_preferences(payload: dict):
    try:
        migrated = migrate_legacy_preferences(payload)

    except ValueError as exc:
        raise HTTPException(
            status_code=422,
            detail=str(exc),
        ) from exc

    return legacy_preferences_view(
        update_nitro_preferences(migrated)
    )
