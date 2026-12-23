"""Las salidas ambiguas jamás autorizan una entrada."""

import json
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class AuditVerdict(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True, allow_inf_nan=False)
    decision: Literal["APPROVE", "REDUCE", "VETO"]
    size_multiplier: float
    risk_score: int = Field(ge=0, le=100)
    needs_web_check: bool
    reason: str

    @field_validator("reason")
    @classmethod
    def clean_reason(cls, value: str) -> str:
        value = " ".join(value.split())
        if not value:
            raise ValueError("Falta el motivo")
        value.encode("utf-8")
        return value[:240]

    @model_validator(mode="after")
    def bound(self) -> "AuditVerdict":
        limit = {"APPROVE": 1.0, "REDUCE": 0.75, "VETO": 0.0}[self.decision]
        object.__setattr__(self, "size_multiplier", max(0.0, min(limit, self.size_multiplier)))
        return self


def veto(reason: str) -> AuditVerdict:
    return AuditVerdict(
        decision="VETO", size_multiplier=0, risk_score=100, needs_web_check=False, reason=reason
    )


def _unique(items: list[tuple[str, object]]) -> dict:
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("Campo JSON duplicado")
    return result


def parse_verdict(raw: str | None, finish_reason: str) -> AuditVerdict:
    if finish_reason != "stop" or not isinstance(raw, str) or not raw.strip():
        raise ValueError("Respuesta incompleta")
    return AuditVerdict.model_validate(json.loads(raw, object_pairs_hook=_unique))


def validate_response(raw: str | None, finish_reason: str = "stop") -> AuditVerdict:
    try:
        return parse_verdict(raw, finish_reason)
    except (ValueError, TypeError, RecursionError):
        return veto("Respuesta IA incompleta o inválida")
