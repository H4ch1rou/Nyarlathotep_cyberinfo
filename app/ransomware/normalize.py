"""Convierte un registro de la API de ransomware.live en los campos de RansomwareVictim.

Lista blanca de campos: solo se toman metadatos públicos. Se descartan explícitamente
`claim_url` (sitio del grupo, .onion), `screenshot` (captura del sitio de filtración),
`infostealer`, `ransom`, `data_size` y cualquier otro campo no listado aquí.
"""

import hashlib
import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import urlsplit

from app.ingest.dates import parse_date
from app.ingest.normalize import to_plain_text, truncate_words
from app.ransomware.countries import country_name, normalize_code

ALLOWED_FICHA_HOSTS = ("www.ransomware.live", "ransomware.live")
FICHA_BASE = "https://www.ransomware.live/id/"
MAX_DESCRIPTION = 400
_ONION = re.compile(r"\S*\.onion\S*", re.IGNORECASE)
_URL = re.compile(r"https?://\S+", re.IGNORECASE)
_DOMAIN = re.compile(r"\b((?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,24})\b", re.IGNORECASE)
_EMPTY_SECTORS = {"", "not found", "unknown", "n/a", "none", "-"}


@dataclass
class VictimData:
    dedup_key: str
    name: str
    domain: str | None
    country_code: str | None
    country_name: str | None
    sector: str | None
    group_name: str
    published_at: datetime
    attack_date: datetime | None
    description: str
    source_url: str


def _fold(text: str) -> str:
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c)).lower()
    return " ".join(re.sub(r"[^a-z0-9]+", " ", text).split())


def dedup_key(name: str, group: str, published: datetime) -> str:
    raw = f"{_fold(name)}|{_fold(group)}|{published.date().isoformat()}"
    return hashlib.sha256(raw.encode()).hexdigest()


def clean_text(value: str | None, limit: int) -> str:
    """Texto plano sin enlaces .onion ni URLs (la fuente a veces incluye enlaces del grupo)."""
    text = to_plain_text(value)
    text = _ONION.sub("", text)
    text = _URL.sub("", text)
    return truncate_words(" ".join(text.split()), limit)


def extract_domain(*candidates: str | None) -> str | None:
    """'ACME GROUP - acme.com' → 'acme.com'. Nunca devuelve dominios .onion."""
    for value in candidates:
        if not value:
            continue
        value = value.strip()
        host = urlsplit(value).hostname if "://" in value else None
        for cand in [host, *_DOMAIN.findall(value)[::-1]]:
            if not cand:
                continue
            cand = cand.lower().rstrip(".")
            if cand.startswith("www."):
                cand = cand[4:]
            if cand.endswith(".onion") or "." not in cand:
                continue
            return cand[:253]
    return None


def ficha_url(record: dict) -> str | None:
    url = record.get("url") or record.get("permalink")
    if isinstance(url, str):
        parts = urlsplit(url.strip())
        if parts.scheme == "https" and parts.hostname in ALLOWED_FICHA_HOSTS:
            return url.strip()
    rid = record.get("id")
    if isinstance(rid, str) and re.fullmatch(r"[A-Za-z0-9+/=_-]{4,600}", rid):
        return FICHA_BASE + rid
    return None


def _sector(value: str | None) -> str | None:
    value = " ".join((value or "").split())
    return None if value.lower() in _EMPTY_SECTORS else value[:120]


def parse_victim(record: dict) -> VictimData | None:
    """Devuelve None si al registro le falta lo esencial o no tiene ficha válida."""
    if not isinstance(record, dict):
        return None
    name = clean_text(record.get("victim") or record.get("post_title"), 300)
    group = clean_text(record.get("group") or record.get("group_name"), 120)
    published = parse_date(record.get("discovered") or record.get("published"))
    attack = parse_date(record.get("attackdate"))
    source_url = ficha_url(record)
    if not name or not group or (published is None and attack is None) or not source_url:
        return None
    published = published or attack
    if attack is not None and attack.date() == published.date():
        attack = None  # misma fecha que la publicación: no aporta una estimación distinta
    code = normalize_code(record.get("country"))
    return VictimData(
        dedup_key=dedup_key(name, group, published),
        name=name,
        domain=extract_domain(record.get("website"), record.get("domain"), record.get("victim")),
        country_code=code,
        country_name=country_name(code),
        sector=_sector(record.get("activity") or record.get("sector")),
        group_name=group.lower(),
        published_at=published,
        attack_date=attack,
        description=clean_text(record.get("description"), MAX_DESCRIPTION),
        source_url=source_url,
    )
