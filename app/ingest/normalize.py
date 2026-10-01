"""Normalización de URLs y sanitización de texto proveniente de feeds (contenido no confiable)."""

import html
import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import nh3

# Parámetros de tracking que no cambian el recurso.
_TRACKING_PREFIXES = ("utm_",)
_TRACKING_PARAMS = {"fbclid", "gclid", "mc_cid", "mc_eid", "_hsenc", "_hsmi", "mkt_tok"}
_WS = re.compile(r"\s+")
# Etiquetas de bloque: se separan con un espacio para no pegar palabras al quitar el marcado.
_BLOCK_TAGS = re.compile(
    r"(<\s*/?\s*(?:p|div|br|li|ul|ol|h[1-6]|tr|td|th|blockquote|section|article)\b[^>]*>)",
    re.I,
)


def safe_link(url: str | None) -> str | None:
    """Devuelve la URL si es http/https con host; si no, None (descarta javascript:, data:...)."""
    if not url:
        return None
    url = url.strip()
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme.lower() not in ("http", "https") or not parts.netloc:
        return None
    if any(c in url for c in ("\n", "\r", "\t", " ", '"', "<", ">")):
        return None
    return url


def normalize_url(url: str) -> str:
    """Clave de deduplicación: sin utm_*, sin fragmento, sin slash final, host en minúsculas."""
    parts = urlsplit(url.strip())
    scheme = "https" if parts.scheme.lower() in ("http", "https") else parts.scheme.lower()
    host = (parts.hostname or "").lower()
    port = parts.port
    netloc = host if port in (None, 80, 443) else f"{host}:{port}"
    query = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if not k.lower().startswith(_TRACKING_PREFIXES) and k.lower() not in _TRACKING_PARAMS
    ]
    path = parts.path or ""
    while path.endswith("/"):
        path = path[:-1]
    return urlunsplit((scheme, netloc, path, urlencode(sorted(query)), ""))


def to_plain_text(raw: str | None) -> str:
    """HTML no confiable → texto plano. nh3 elimina todas las etiquetas (y el contenido de
    <script>/<style>); luego se decodifican entidades y se colapsan espacios. El resultado se
    muestra siempre con autoescape de Jinja, nunca como HTML."""
    if not raw:
        return ""
    text = raw
    # Dos pasadas: algunos feeds traen HTML escapado dentro del HTML (&lt;p&gt;...), que tras
    # decodificar entidades vuelve a ser marcado y también debe eliminarse.
    for _ in range(2):
        text = _BLOCK_TAGS.sub(r" \1 ", text)
        text = html.unescape(nh3.clean(text, tags=set(), attributes={}, strip_comments=True))
        if "<" not in text:
            break
    text = text.replace("\u00a0", " ").replace("\u200b", "")
    return _WS.sub(" ", text).strip()


def truncate_words(text: str, max_chars: int = 300) -> str:
    """Trunca en el último límite de palabra antes de `max_chars` y añade '…'."""
    if len(text) <= max_chars:
        return text
    cut = text[:max_chars]
    if " " in cut:
        cut = cut.rsplit(" ", 1)[0]
    return cut.rstrip(" ,;:.-–—") + "…"
