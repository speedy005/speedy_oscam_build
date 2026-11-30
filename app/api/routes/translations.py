from fastapi import APIRouter, HTTPException

from app.services.language_manager import LANGUAGES
from app.services.ui_translation_service import get_ui_translations

router = APIRouter(prefix="/api/translations", tags=["Translations"])


@router.get("")
def list_translations():
    return {
        "languages": [
            {"code": code, "name": name}
            for code, name in LANGUAGES.items()
        ],
        "fallback_language": "en",
    }


@router.get("/{language}")
def read_translations(language: str):
    try:
        return get_ui_translations(language)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
