"""Países: nombre en español (traducciones ISO 3166 de pycountry), bandera y grupos rápidos."""

import gettext
from functools import lru_cache

import pycountry

# Acceso rápido "Latinoamérica" (América Latina y el Caribe hispano/lusoparlante).
LATAM_CODES = (
    "AR", "BO", "BR", "CL", "CO", "CR", "CU", "DO", "EC", "GT", "HN", "MX",
    "NI", "PA", "PE", "PR", "PY", "SV", "UY", "VE",
)  # fmt: skip

# Nombres más naturales que los oficiales de ISO para los casos frecuentes.
_OVERRIDES = {
    "KR": "Corea del Sur",
    "KP": "Corea del Norte",
    "RU": "Rusia",
    "IR": "Irán",
    "VE": "Venezuela",
    "BO": "Bolivia",
    "TW": "Taiwán",
    "VN": "Vietnam",
    "TZ": "Tanzania",
    "SY": "Siria",
    "MD": "Moldavia",
    "CZ": "Chequia",
    "LA": "Laos",
}


@lru_cache(maxsize=1)
def _es():
    try:
        return gettext.translation("iso3166-1", pycountry.LOCALES_DIR, languages=["es"])
    except OSError:
        return gettext.NullTranslations()


@lru_cache(maxsize=512)
def country_name(code: str | None) -> str | None:
    code = normalize_code(code)
    if code is None:
        return None
    if code in _OVERRIDES:
        return _OVERRIDES[code]
    country = pycountry.countries.get(alpha_2=code)
    if country is None:
        return None
    name = getattr(country, "common_name", None) or country.name
    return _es().gettext(country.name) if name == country.name else name


def normalize_code(code: str | None) -> str | None:
    code = (code or "").strip().upper()
    if len(code) != 2 or not code.isalpha():
        return None
    return code if pycountry.countries.get(alpha_2=code) else None


def flag(code: str | None) -> str:
    """Emoji de bandera a partir del código ISO-2 (indicadores regionales Unicode)."""
    code = normalize_code(code)
    if code is None:
        return "🏳️"
    return "".join(chr(0x1F1E6 + ord(c) - ord("A")) for c in code)
