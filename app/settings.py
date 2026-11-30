"""Configuración de la aplicación vía variables de entorno (pydantic-settings)."""

from functools import lru_cache
from pathlib import Path

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_name: str = "Nyarlathotep_cyberinfo"
    environment: str = "production"  # production | development | test
    log_level: str = "INFO"

    database_url: str = f"sqlite:///{(BASE_DIR / 'data' / 'cyberinfo.db').as_posix()}"

    # Hosts aceptados en la cabecera Host. Por defecto "*" (cualquier IP o dominio). Para
    # restringirlo, define en el .env una lista JSON, p. ej. ["noticias.example.com"].
    allowed_hosts: list[str] = ["*"]
    # Tamaño máximo del cuerpo de una petición (solo se envían formularios pequeños).
    max_body_bytes: int = 64 * 1024

    # Sesiones (tokens aleatorios guardados en servidor; no requieren clave de firma)
    session_cookie_name: str = "cyberinfo_session"
    cookie_secure: bool = True
    session_idle_minutes: int = 120
    session_absolute_hours: int = 24 * 7

    # Login / rate limiting
    login_max_attempts: int = 5
    login_lockout_minutes: int = 15
    login_window_minutes: int = 15

    # Ingesta
    sources_file: Path = BASE_DIR / "config" / "sources.yaml"
    rules_file: Path = BASE_DIR / "config" / "rules.yaml"
    # Intervalo por defecto de cada fuente (se puede ajustar por fuente con refresh_minutes).
    ingest_interval_minutes: int = 60
    # Cada cuánto despierta el worker para ver qué fuentes "tocan".
    ingest_tick_minutes: int = 5
    # Cada cuánto se revisa el catálogo KEV de CISA.
    kev_refresh_minutes: int = 60
    ingest_queue_poll_seconds: int = 15
    http_connect_timeout: float = 10.0
    http_read_timeout: float = 20.0
    http_max_bytes: int = 5 * 1024 * 1024
    http_max_redirects: int = 5
    http_min_domain_interval: float = 2.0
    # Usar el almacén de certificados del SO (truststore). Útil con proxies/antivirus que
    # inspeccionan TLS y cuya CA raíz no está en certifi. En Docker suele bastar con certifi.
    http_use_system_trust: bool = False
    http_user_agent: str = "Nyarlathotep_cyberinfo/0.1 (agregador de noticias de ciberseguridad)"
    kev_url: str = (
        "https://www.cisa.gov/sites/default/files/feeds/known_exploited_vulnerabilities.json"
    )
    # Hosts adicionales permitidos para el fetcher (además de los dominios de sources.yaml).
    extra_allowed_hosts: list[str] = ["www.cisa.gov"]

    summary_max_chars: int = 300

    # Solo desarrollo: usar el CDN "play" de Tailwind (relaja la CSP con 'unsafe-inline').
    dev_tailwind_cdn: bool = False

    page_size: int = 30

    # ransomware.live (sección "Empresas vulneradas")
    ransomware_live_enabled: bool = True
    # API v2 pública (sin key, 1 req/min por endpoint, uso personal según sus términos).
    ransomware_live_base_url: str = "https://api.ransomware.live/v2"
    # API PRO (key gratuita, uso corporativo). Si hay key, se usa esta base.
    ransomware_live_pro_base_url: str = "https://api-pro.ransomware.live"
    # SecretStr: no se muestra en logs, repr ni tracebacks; usar .get_secret_value().
    ransomware_live_api_key: SecretStr = SecretStr("")
    ransomware_live_refresh_minutes: int = 30
    # Separación mínima entre llamadas al mismo endpoint (la v2 permite 1/min).
    ransomware_live_min_interval_seconds: int = 65
    # Backoff exponencial tras 429/5xx: base y tope.
    ransomware_live_backoff_base_minutes: int = 5
    ransomware_live_backoff_max_minutes: int = 360

    # Tiempo real (SSE)
    sse_heartbeat_seconds: float = 15.0
    sse_poll_seconds: float = 2.0  # cada cuánto el publisher revisa si hay artículos nuevos
    sse_max_connections_per_user: int = 3  # por proceso web
    sse_replay_limit: int = 50  # máximo de noticias reenviadas tras una reconexión
    sse_queue_size: int = 100
    # Zona horaria para mostrar fechas y para el filtro "hoy".
    display_timezone: str = "America/Santiago"

    @property
    def is_sqlite(self) -> bool:
        return self.database_url.startswith("sqlite")


@lru_cache
def get_settings() -> Settings:
    return Settings()
