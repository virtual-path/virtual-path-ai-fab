"""Pydantic request/response models (see docs/api-contract.md)."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class GenerateRequest(BaseModel):
    prompt: str = Field(min_length=1, max_length=4000)
    task_id: str | None = Field(default=None, max_length=64)
    # Optional material selection (common machining material id or name, e.g. "45", "6061").
    # Empty / missing means auto-detect from the prompt (default 45 steel).
    material: str | None = Field(default=None, max_length=64)
    # Optional reference image (data URL: data:image/png|jpeg|webp;base64,...) for
    # image -> CAD generation. Empty / whitespace-only is treated like no image.
    image_data_url: str | None = Field(default=None, max_length=12_000_000)
    image_name: str | None = Field(default=None, max_length=120)

    @field_validator("prompt")
    @classmethod
    def _prompt_not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("prompt must not be blank")
        return value

    @field_validator("material")
    @classmethod
    def _material_strip(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        return value or None

    @field_validator("image_data_url", "image_name")
    @classmethod
    def _image_fields_strip(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        return value or None


class EditRequest(BaseModel):
    """POST /api/tasks/{task_id}/edit — transactional CAD / drawing edit request."""

    kind: Literal["cad", "drawing"]
    # kind="cad": partial patch of top-level PARAMS keys (JSON primitives) and/or a full
    # script replacement and/or a material change.
    params: dict[str, Any] | None = None
    material: str | None = Field(default=None, max_length=64)
    script: str | None = None
    # kind="drawing": engineering drawing overrides (title_block / tech_requirements /
    # general_notes / roughness / gdt) applied to the MBD model before re-export.
    drawing: dict[str, Any] | None = None


class ProcessRequest(BaseModel):
    params: dict[str, Any] = Field(default_factory=dict)
    task_id: str | None = Field(default=None, max_length=64)


class StepModel(BaseModel):
    model_config = ConfigDict(extra="allow")

    op: str = Field(min_length=1, max_length=32)
    station: str = Field(min_length=1, max_length=32)
    name: str | None = Field(default=None, max_length=120)
    description: str | None = Field(default=None, max_length=600)

    @field_validator("op")
    @classmethod
    def _op_normalized(cls, value: str) -> str:
        return value.strip().lower()


class SimulateRequest(BaseModel):
    task_id: str | None = Field(default=None, max_length=64)
    steps: list[StepModel] = Field(min_length=1, max_length=12)
    workpieces: int = Field(default=10, ge=1, le=100)
    seed: int = Field(default=42, ge=0, le=2_147_483_647)


class LLMSettingsUpdate(BaseModel):
    mode: Literal["auto", "live", "cache"] | None = None
    base_url: str | None = Field(default=None, max_length=500)
    api_key: str | None = Field(default=None, max_length=500)
    model: str | None = Field(default=None, max_length=200)

    @field_validator("base_url")
    @classmethod
    def _base_url_shape(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if value and not (value.startswith("http://") or value.startswith("https://")):
            raise ValueError("base_url must start with http:// or https://")
        return value.rstrip("/")

    @field_validator("model")
    @classmethod
    def _model_strip(cls, value: str | None) -> str | None:
        return value.strip() if value is not None else None

    @field_validator("api_key")
    @classmethod
    def _key_strip(cls, value: str | None) -> str | None:
        return value.strip() if value is not None else None


class LLMTestRequest(BaseModel):
    """Optional unsaved overrides for `POST /api/settings/llm/test`.

    Empty / missing fields fall back to the saved (effective) LLM configuration; an empty
    api_key reuses the stored key, so the UI can test a form before saving it.
    """

    base_url: str | None = Field(default=None, max_length=500)
    model: str | None = Field(default=None, max_length=200)
    api_key: str | None = Field(default=None, max_length=500)
    # Optional saved-model profile: when given without a form api_key, the profile's stored
    # key/base_url/model are probed (so a saved model can be tested without activating it).
    model_id: str | None = Field(default=None, max_length=64)

    @field_validator("base_url")
    @classmethod
    def _test_base_url_shape(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if value and not (value.startswith("http://") or value.startswith("https://")):
            raise ValueError("base_url must start with http:// or https://")
        return value.rstrip("/")

    @field_validator("model", "api_key")
    @classmethod
    def _test_strip(cls, value: str | None) -> str | None:
        return value.strip() if value is not None else None


class LLMModelUpdate(BaseModel):
    """Edit a saved LLM model profile (`PUT /api/settings/llm/models/{model_id}`).

    Only the fields present in the request are changed. `api_key` omitted/None keeps the
    stored key; a non-empty string replaces it; an empty string clears it. An empty `name`
    falls back to the default `<provider> · <model>` label.
    """

    name: str | None = Field(default=None, max_length=80)
    base_url: str | None = Field(default=None, max_length=500)
    model: str | None = Field(default=None, max_length=200)
    api_key: str | None = Field(default=None, max_length=500)

    @field_validator("name")
    @classmethod
    def _model_name_strip(cls, value: str | None) -> str | None:
        return value.strip() if value is not None else None

    @field_validator("base_url")
    @classmethod
    def _model_base_url_shape(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if not (value.startswith("http://") or value.startswith("https://")):
            raise ValueError("base_url must start with http:// or https://")
        return value.rstrip("/")

    @field_validator("model")
    @classmethod
    def _model_name_required(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if not value:
            raise ValueError("model must not be empty")
        return value

    @field_validator("api_key")
    @classmethod
    def _model_key_strip(cls, value: str | None) -> str | None:
        return value.strip() if value is not None else None


ExportArtifact = Literal[
    "drawing.dxf",
    "drawing.svg",
    "drawing.pdf",
    "drawing_qa.json",
    "mbd.json",
    "report.html",
    "report.json",
    "ai_log.json",
    "ai_log.md",
    "ai_log.zip",
    "ai_log_all.zip",
]


class ExportRequest(BaseModel):
    """POST /api/export — copy/generate one artifact into the local exports folder.

    ``task_id`` is required for every task artifact; ``ai_log_all.zip`` ignores it.
    """

    artifact: ExportArtifact
    task_id: str | None = Field(default=None, max_length=64)


class ExportFileRequest(BaseModel):
    """POST /api/export/file — write a frontend-generated text file (e.g. ``*.aifab.json``).

    ``filename`` is validated server-side (basename only, no traversal, Windows-safe);
    ``content`` is capped at 10 MB of characters.
    """

    filename: str
    content: str = Field(max_length=10_000_000)
