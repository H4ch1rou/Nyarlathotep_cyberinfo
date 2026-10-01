"""Protección CSRF: token sincronizado por sesión (o cookie anónima antes del login).

Se aplica como dependencia global de la app: no hace nada en métodos seguros y exige el token
(campo `csrf_token` del formulario o cabecera `X-CSRF-Token`, que envía HTMX) en el resto.
"""

import secrets
from urllib.parse import urlsplit

from fastapi import HTTPException, Request

SAFE_METHODS = {"GET", "HEAD", "OPTIONS", "TRACE"}
HEADER_NAME = "X-CSRF-Token"
FIELD_NAME = "csrf_token"


def _origin_ok(request: Request) -> bool:
    origin = request.headers.get("origin")
    if not origin or origin == "null":
        # Sin Origin (algunos clientes); el token sigue siendo obligatorio.
        return origin is None
    return urlsplit(origin).netloc == request.headers.get("host", "")


async def csrf_protect(request: Request) -> None:
    if request.method in SAFE_METHODS:
        return
    expected = getattr(request.state, "csrf_token", None)
    if not expected:
        raise HTTPException(status_code=403, detail="CSRF token ausente")
    if not _origin_ok(request):
        raise HTTPException(status_code=403, detail="Origen no permitido")
    provided = request.headers.get(HEADER_NAME)
    if not provided:
        content_type = request.headers.get("content-type", "")
        if content_type.startswith(("application/x-www-form-urlencoded", "multipart/form-data")):
            form = await request.form()
            value = form.get(FIELD_NAME)
            provided = value if isinstance(value, str) else None
    if not provided or not secrets.compare_digest(provided, expected):
        raise HTTPException(status_code=403, detail="CSRF token inválido")
