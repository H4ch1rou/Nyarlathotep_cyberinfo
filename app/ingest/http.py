"""Cliente HTTP seguro para la ingesta.

Defensas:
- Allowlist: solo hosts declarados en sources.yaml (y sus subdominios) + hosts extra explícitos.
- Anti-SSRF: resuelve DNS y rechaza IPs privadas, loopback, link-local, reservadas o multicast.
  La validación ocurre en el backend de red (en el momento de conectar) y se conecta a la IP ya
  validada, así que un DNS rebinding no puede colar una IP interna; TLS mantiene el SNI original.
- Redirecciones manuales con revalidación de cada salto.
- Timeouts, tamaño máximo (contado tras descompresión), User-Agent identificable,
  intervalo mínimo por dominio, robots.txt (para scraping) y GET condicional.
"""

from __future__ import annotations

import ipaddress
import socket
import ssl
import threading
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import httpcore
import httpx

from app.log import get_logger
from app.settings import Settings, get_settings

log = get_logger("ingest.http")

ALLOWED_SCHEMES = ("http", "https")
ALLOWED_PORTS = (80, 443)
REDIRECT_CODES = (301, 302, 303, 307, 308)
FEED_ACCEPT = (
    "application/rss+xml, application/atom+xml, application/xml;q=0.9, text/xml;q=0.9, */*;q=0.5"
)
HTML_ACCEPT = "text/html,application/xhtml+xml;q=0.9,*/*;q=0.5"


class FetchError(Exception):
    """Error recuperable al obtener un recurso (HTTP, red, tamaño...)."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class BlockedURLError(FetchError):
    """URL bloqueada por política (SSRF, host no permitido, esquema/puerto inválido, robots)."""


def is_public_ip(ip: str) -> bool:
    addr = ipaddress.ip_address(ip)
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    return not (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
        or not addr.is_global
    )


def resolve_public(host: str, port: int) -> str:
    """Resuelve `host` y devuelve una IP pública. Si alguna IP no es pública, bloquea."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise FetchError(f"DNS: no se pudo resolver {host}: {exc}") from exc
    ips = [info[4][0] for info in infos]
    if not ips:
        raise FetchError(f"DNS: {host} sin direcciones")
    for ip in ips:
        if not is_public_ip(ip):
            raise BlockedURLError(f"SSRF: {host} resuelve a una IP no pública ({ip})")
    return ips[0]


class GuardedNetworkBackend(httpcore.SyncBackend):
    """Backend de httpcore que valida la IP de destino justo antes de conectar."""

    def __init__(self, resolver=resolve_public):
        self._resolver = resolver

    def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        ip = self._resolver(host, port)
        return super().connect_tcp(ip, port, timeout, local_address, socket_options)


class GuardedTransport(httpx.HTTPTransport):
    def __init__(self, *, verify, resolver=resolve_public, **kwargs):
        super().__init__(verify=verify, trust_env=False, **kwargs)
        # httpx no expone el backend de red: lo sustituimos en el pool de httpcore.
        # (Versiones fijadas en pyproject; test_ssrf verifica que el bloqueo funciona.)
        self._pool._network_backend = GuardedNetworkBackend(resolver)


def base_domain(host: str) -> str:
    host = host.lower().rstrip(".")
    return host[4:] if host.startswith("www.") else host


@dataclass
class HostPolicy:
    domains: set[str] = field(default_factory=set)

    @classmethod
    def from_urls(cls, urls: Iterable[str], extra_hosts: Iterable[str] = ()) -> HostPolicy:
        domains = {base_domain(h) for h in extra_hosts if h}
        for url in urls:
            host = urlsplit(url).hostname
            if host:
                domains.add(base_domain(host))
        return cls(domains)

    def allows(self, host: str) -> bool:
        host = host.lower().rstrip(".")
        return any(host == d or host.endswith("." + d) for d in self.domains)


@dataclass
class FetchResult:
    url: str
    status: int
    content: bytes
    headers: httpx.Headers
    not_modified: bool = False

    @property
    def content_type(self) -> str:
        return self.headers.get("content-type", "")

    @property
    def text(self) -> str:
        enc = None
        ct = self.content_type
        if "charset=" in ct:
            enc = ct.split("charset=")[-1].split(";")[0].strip()
        try:
            return self.content.decode(enc or "utf-8", errors="replace")
        except LookupError:
            return self.content.decode("utf-8", errors="replace")


def _ssl_verify(settings: Settings):
    if settings.http_use_system_trust:
        import truststore

        return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    return True


class SafeFetcher:
    def __init__(
        self,
        policy: HostPolicy,
        settings: Settings | None = None,
        *,
        transport: httpx.BaseTransport | None = None,
        resolver=resolve_public,
    ):
        self.settings = settings or get_settings()
        self.policy = policy
        self._resolver = resolver
        self._last_hit: dict[str, float] = {}
        self._domain_delay: dict[str, float] = {}
        self._robots: dict[str, tuple[float, RobotFileParser | None]] = {}
        self._lock = threading.Lock()
        s = self.settings
        self.client = httpx.Client(
            transport=transport or GuardedTransport(verify=_ssl_verify(s), resolver=resolver),
            timeout=httpx.Timeout(
                connect=s.http_connect_timeout,
                read=s.http_read_timeout,
                write=s.http_read_timeout,
                pool=s.http_connect_timeout,
            ),
            follow_redirects=False,
            trust_env=False,
            headers={"User-Agent": s.http_user_agent, "Accept-Language": "en, es;q=0.8"},
        )

    def close(self) -> None:
        self.client.close()

    def __enter__(self) -> SafeFetcher:
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # --- Políticas ---------------------------------------------------------------------------
    def validate_url(self, url: str) -> None:
        parts = urlsplit(url)
        if parts.scheme not in ALLOWED_SCHEMES:
            raise BlockedURLError(f"Esquema no permitido: {parts.scheme!r}")
        host = parts.hostname
        if not host:
            raise BlockedURLError("URL sin host")
        if parts.username or parts.password:
            raise BlockedURLError("URL con credenciales embebidas")
        port = parts.port or (443 if parts.scheme == "https" else 80)
        if port not in ALLOWED_PORTS:
            raise BlockedURLError(f"Puerto no permitido: {port}")
        if not self.policy.allows(host):
            raise BlockedURLError(f"Host no declarado en sources.yaml: {host}")
        # Chequeo temprano (mensaje claro); el definitivo ocurre al conectar.
        self._resolver(host, port)

    def _throttle(self, host: str) -> None:
        key = base_domain(host)
        delay = max(self.settings.http_min_domain_interval, self._domain_delay.get(key, 0.0))
        with self._lock:
            last = self._last_hit.get(key)
            now = time.monotonic()
            wait = 0.0 if last is None else last + delay - now
            self._last_hit[key] = now + max(wait, 0.0)
        if wait > 0:
            time.sleep(wait)

    # --- Fetch -------------------------------------------------------------------------------
    def get(
        self,
        url: str,
        *,
        accept: str = FEED_ACCEPT,
        etag: str | None = None,
        last_modified: str | None = None,
        max_bytes: int | None = None,
        extra_headers: dict[str, str] | None = None,
    ) -> FetchResult:
        headers = {"Accept": accept, **(extra_headers or {})}
        if etag:
            headers["If-None-Match"] = etag
        if last_modified:
            headers["If-Modified-Since"] = last_modified
        current = url
        for _hop in range(self.settings.http_max_redirects + 1):
            self.validate_url(current)
            self._throttle(urlsplit(current).hostname or "")
            try:
                with self.client.stream("GET", current, headers=headers) as resp:
                    if resp.status_code in REDIRECT_CODES:
                        location = resp.headers.get("location")
                        if not location:
                            raise FetchError(f"Redirección {resp.status_code} sin Location")
                        current = urljoin(current, location)
                        continue
                    if resp.status_code == 304:
                        return FetchResult(current, 304, b"", resp.headers, not_modified=True)
                    if resp.status_code >= 400:
                        raise FetchError(f"HTTP {resp.status_code} en {current}", resp.status_code)
                    content = self._read_limited(resp, max_bytes)
                    return FetchResult(current, resp.status_code, content, resp.headers)
            except httpx.TimeoutException as exc:
                raise FetchError(f"Timeout en {current}: {type(exc).__name__}") from exc
            except httpx.HTTPError as exc:
                raise FetchError(f"Error de red en {current}: {exc}") from exc
        raise FetchError(f"Demasiadas redirecciones desde {url}")

    def _read_limited(self, resp: httpx.Response, max_bytes: int | None = None) -> bytes:
        limit = max_bytes or self.settings.http_max_bytes
        declared = resp.headers.get("content-length")
        if declared and declared.isdigit() and int(declared) > limit:
            raise FetchError(f"Respuesta demasiado grande ({declared} bytes)")
        chunks: list[bytes] = []
        total = 0
        for chunk in resp.iter_bytes():
            total += len(chunk)
            if total > limit:
                raise FetchError(f"Respuesta supera el máximo de {limit} bytes")
            chunks.append(chunk)
        return b"".join(chunks)

    # --- robots.txt --------------------------------------------------------------------------
    def robots_allowed(self, url: str) -> bool:
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        cached = self._robots.get(origin)
        if cached is None or time.monotonic() - cached[0] > 24 * 3600:
            parser = self._load_robots(origin)
            self._robots[origin] = (time.monotonic(), parser)
        else:
            parser = cached[1]
        if parser is None:
            return False
        agent = self.settings.http_user_agent.split("/")[0]
        allowed = parser.can_fetch(agent, url)
        delay = parser.crawl_delay(agent)
        if delay:
            self._domain_delay[base_domain(parts.hostname or "")] = min(float(delay), 30.0)
        return allowed

    def _load_robots(self, origin: str) -> RobotFileParser | None:
        """RFC 9309: 4xx → sin restricciones; 5xx o error de red → no rastrear."""
        parser = RobotFileParser()
        try:
            res = self.get(f"{origin}/robots.txt", accept="text/plain")
            parser.parse(res.text.splitlines())
        except FetchError as exc:
            if exc.status is not None and 400 <= exc.status < 500:
                parser.parse([])
            else:
                log.warning("robots_unavailable", origin=origin, error=str(exc))
                return None
        return parser
