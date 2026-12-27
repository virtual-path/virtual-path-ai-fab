"""Pydantic request/response models (see docs/api-contract.md)."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class GenerateRequest(BaseModel):
    prompt: str = Field(min_length=1, max_length=4000)
    task_id: str | None = Field(default=None, max_length=64)

    @field_validator("prompt")
    @classmethod
    def _prompt_not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("prompt must not be blank")
        return value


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
