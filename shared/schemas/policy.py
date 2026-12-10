"""Strict Pydantic v2 DTOs for local SOP policy document search."""

from typing import Literal

from pydantic import Field, field_validator

from shared.schemas.inventory import StrictModel

PolicyCategory = Literal["ALL", "PROCUREMENT", "PENALTY", "AIR_FREIGHT"]


class PolicySearchInput(StrictModel):
    """Validated input schema for search_company_policies."""

    query: str = Field(min_length=2, max_length=200)
    category: PolicyCategory = Field(default="ALL")
    top_k: int = Field(default=5, ge=1, le=20)

    @field_validator("query", mode="after")
    @classmethod
    def _clean_query(cls, value: str) -> str:
        cleaned = value.strip()
        if len(cleaned) < 2:
            raise ValueError("query must contain at least 2 non-whitespace characters")
        return cleaned


class PolicySectionHit(StrictModel):
    """Matched section from a local Markdown SOP document."""

    doc_id: str
    file_name: str
    category: str
    section_title: str
    score: float
    excerpt: str


class PolicySearchResult(StrictModel):
    """Output payload returned by search_company_policies."""

    query: str
    total_hits: int = Field(ge=0)
    hits: list[PolicySectionHit]
