from pydantic import BaseModel, ConfigDict, Field, field_validator


class BuildCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=120)
    toolchain: str | None = Field(default=None, max_length=80)
    source_id: str | None = Field(default=None, min_length=1, max_length=80)

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Build name must not be empty.")
        return value

    @field_validator("source_id")
    @classmethod
    def normalize_source_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if not value:
            raise ValueError("Source-ID darf nicht leer sein.")
        return value

    @field_validator("toolchain")
    @classmethod
    def normalize_toolchain(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        return value or None
