from enum import Enum
from pathlib import Path
import re
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


def normalize_source_origin(value: str | None) -> str | None:
    return {
        "nitro_default": "catalog_default",
        "nitro_custom": "catalog_custom",
    }.get(value, value)


class SourceType(str, Enum):
    GIT = "git"
    SVN = "svn"
    LOCAL = "local"


class SourceCreate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=80)
    source_type: SourceType
    url: str | None = Field(default=None, max_length=2048)
    local_path: str | None = Field(default=None, max_length=2048)
    revision: str | None = Field(default=None, max_length=200)
    source_origin: str | None = Field(default=None, max_length=30)
    source_key: str | None = Field(default=None, max_length=80)

    @field_validator("source_origin")
    @classmethod
    def validate_source_origin(cls, value: str | None) -> str | None:
        value = normalize_source_origin(value)
        allowed = {"catalog_default", "catalog_custom", "manual", "github"}
        if value is not None and value not in allowed:
            raise ValueError("Ungültige Quellenherkunft.")
        return value

    @field_validator("source_key")
    @classmethod
    def validate_source_key(cls, value: str | None) -> str | None:
        if value is not None and not re.fullmatch(r"[A-Za-z0-9_]{1,80}", value):
            raise ValueError("Ungültige Quellenkennung.")
        return value

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", value):
            raise ValueError(
                "Name darf nur Buchstaben, Zahlen, Punkt, Bindestrich "
                "und Unterstrich enthalten."
            )
        return value

    @field_validator("url")
    @classmethod
    def validate_url(cls, value: str | None) -> str | None:
        if value is None:
            return None

        parsed = urlparse(value)

        if parsed.scheme not in {"https", "http", "ssh", "git", "svn"}:
            raise ValueError("Nicht unterstütztes URL-Protokoll.")

        if not parsed.hostname:
            raise ValueError("Die Repository-URL benötigt einen Hostnamen.")

        if parsed.username or parsed.password:
            raise ValueError(
                "Zugangsdaten dürfen nicht direkt in der URL stehen."
            )

        return value

    @field_validator("local_path")
    @classmethod
    def validate_local_path(cls, value: str | None) -> str | None:
        if value is not None:
            value = str(Path(value).expanduser())
        return value

    @model_validator(mode="after")
    def validate_source_location(self):
        if self.source_type == SourceType.LOCAL:
            if not self.local_path:
                raise ValueError("Für lokale Quellen ist local_path erforderlich.")
            if self.url:
                raise ValueError("Lokale Quellen dürfen keine Repository-URL haben.")
        else:
            if not self.url:
                raise ValueError("Für Git und SVN ist eine URL erforderlich.")
            if self.local_path:
                raise ValueError("Git- und SVN-Quellen dürfen keinen local_path haben.")

            scheme = urlparse(self.url).scheme
            if self.source_type == SourceType.GIT and scheme == "svn":
                raise ValueError("svn:// ist nur für SVN-Quellen zulässig.")
            if self.source_type == SourceType.SVN and scheme in {"ssh", "git"}:
                raise ValueError("Dieses URL-Protokoll ist für SVN nicht zulässig.")

        return self


class SourceInfo(BaseModel):
    id: str
    name: str
    source_type: SourceType
    url: str | None = None
    local_path: str | None = None
    revision: str | None = None
    source_origin: str | None = None
    source_key: str | None = None
    checkout_path: str | None = None
    commit_hash: str | None = None
    status: str = "registered"

    @field_validator("source_origin")
    @classmethod
    def normalize_origin(cls, value: str | None) -> str | None:
        return normalize_source_origin(value)


class RevisionInfo(BaseModel):
    revision: str
    name: str | None = None
    author: str | None = None
    date: str | None = None
    message: str | None = None
    is_current: bool = False


class SourceUpdateRequest(BaseModel):
    revision: str | None = Field(default=None, max_length=200)
    create_backup: bool = True
    allow_dirty_worktree: bool = False


class SourceRevisionSwitchRequest(BaseModel):
    """Select an existing Git branch or tag for a managed checkout."""

    revision: str = Field(min_length=1, max_length=255)
