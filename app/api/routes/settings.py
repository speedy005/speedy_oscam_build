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
