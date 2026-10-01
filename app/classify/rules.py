"""Carga y compilación de config/rules.yaml."""

import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import yaml
from pydantic import BaseModel, Field

from app.settings import get_settings


def fold(text: str) -> str:
    """Minúsculas y sin tildes, para comparar EN/ES de forma robusta."""
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(c for c in decomposed if not unicodedata.combining(c)).lower()


def keyword_pattern(keyword: str) -> str:
    if keyword.startswith("re:"):
        return f"(?:{keyword[3:]})"
    parts = []
    for word in re.split(r"[\s\-]+", fold(keyword.strip())):
        if not word:
            continue
        # "*" al final de cualquier palabra admite sufijos: "campana* fraudulenta*".
        parts.append(re.escape(word.rstrip("*")) + (r"\w*" if word.endswith("*") else ""))
    body = r"[\s\-]*".join(parts)
    return rf"(?<!\w){body}(?!\w)"


def compile_keywords(keywords: list[str]) -> re.Pattern | None:
    if not keywords:
        return None
    return re.compile("|".join(keyword_pattern(k) for k in keywords), re.IGNORECASE)


class CategoryRule(BaseModel):
    slug: str = Field(pattern=r"^[a-z0-9-]+$")
    name: str
    keywords: list[str] = Field(default_factory=list)


class DefaultCategory(BaseModel):
    slug: str = "general"
    name: str = "General"


class CriticalityRules(BaseModel):
    critical_terms: list[str] = Field(default_factory=list)
    high_terms: list[str] = Field(default_factory=list)


class DedupRules(BaseModel):
    window_hours: int = 72
    title_similarity: int = Field(default=85, ge=50, le=100)
    min_title_tokens: int = Field(default=4, ge=1)


class RulesFile(BaseModel):
    categories: list[CategoryRule]
    default_category: DefaultCategory = DefaultCategory()
    criticality: CriticalityRules = CriticalityRules()
    regions: dict[str, list[str]] = Field(default_factory=dict)
    dedup: DedupRules = DedupRules()


@dataclass(frozen=True)
class CompiledRules:
    raw: RulesFile
    categories: list[tuple[CategoryRule, re.Pattern]]
    critical: re.Pattern | None
    high: re.Pattern | None
    regions: list[tuple[str, re.Pattern]]

    @property
    def dedup(self) -> DedupRules:
        return self.raw.dedup

    @property
    def default_category(self) -> DefaultCategory:
        return self.raw.default_category


def compile_rules(data: dict) -> CompiledRules:
    raw = RulesFile.model_validate(data)
    return CompiledRules(
        raw=raw,
        categories=[(c, compile_keywords(c.keywords)) for c in raw.categories if c.keywords],
        critical=compile_keywords(raw.criticality.critical_terms),
        high=compile_keywords(raw.criticality.high_terms),
        regions=[(name, compile_keywords(kws)) for name, kws in raw.regions.items() if kws],
    )


def load_rules(path: Path | None = None) -> CompiledRules:
    path = path or get_settings().rules_file
    return compile_rules(yaml.safe_load(Path(path).read_text(encoding="utf-8")))


@lru_cache
def get_rules() -> CompiledRules:
    return load_rules()
