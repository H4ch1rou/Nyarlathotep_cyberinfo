# Nyarlathotep_cyberinfo

Agregador multiusuario de noticias de ciberseguridad. Reúne 25 fuentes (medios, research,
alertas oficiales, fuentes en español y comunidad), las clasifica por reglas (categoría,
CVEs, criticidad con el catálogo KEV de CISA, región Chile/LATAM), agrupa las historias
repetidas entre fuentes y las presenta en una vista con filtros, en la que cada usuario puede
marcar noticias como favoritas; la lectura se registra sola al abrir el link original, con su
fecha, para filtrar después por lo leído.

**Stack:** Python 3.12 · FastAPI · SQLAlchemy 2 + Alembic · SQLite (WAL) · Jinja2 + HTMX +
Tailwind · feedparser / httpx / selectolax · APScheduler · Docker Compose.

---

## Índice

1. [Arquitectura](#arquitectura)
2. [Instalación con Docker](#instalación-con-docker)
3. [Desarrollo local](#desarrollo-local)
4. [Configuración](#configuración)
5. [Frecuencia de actualización](#frecuencia-de-actualización)
6. [Cómo agregar una fuente](#cómo-agregar-una-fuente)
7. [Cómo agregar o ajustar reglas](#cómo-agregar-o-ajustar-reglas)
8. [Escalar a PostgreSQL](#escalar-a-postgresql)
9. [Seguridad](#seguridad)
10. [Operación](#operación)
11. [Preparado para la fase 2](#preparado-para-la-fase-2)

---

## Arquitectura

```
                  ┌──────────────── docker compose ────────────────┐
 navegador ──▶    │  web (uvicorn, N workers)    worker (1 réplica) │
  HTMX           │   FastAPI + Jinja2            APScheduler        │
                  │      │   ▲  IngestRequest       │ cada 60 min    │
                  │      ▼   │  (cola en BD)        ▼ + cola manual  │
                  │   ┌────────── SQLite (WAL) ◀── ingesta ──▶ Internet
                  │   └── volumen cyberinfo-data     (SafeFetcher)   │
                  └────────────────────────────────────────────────┘
```

- **web** solo atiende HTTP. El scheduler **nunca** corre dentro de uvicorn, así se evitan
  ejecuciones duplicadas con varios workers.
- **worker** despierta cada 5 minutos, consulta solo las fuentes a las que les toca según su
  `refresh_minutes` (ver [Frecuencia de actualización](#frecuencia-de-actualización)) y atiende el botón "Actualizar ahora": la web inserta
  una fila `IngestRequest` y el worker la reclama de forma atómica (sin Redis y portable a
  PostgreSQL). Ejecuta **una sola réplica** del worker.
- **migrate** es un servicio efímero que aplica `alembic upgrade head` antes de arrancar los
  demás.

Flujo de ingesta (`app/ingest/pipeline.py`):

1. Sincroniza `config/sources.yaml` → tabla `sources`.
2. Descarga el KEV (GET condicional) y reclasifica los artículos cuyos CVEs cambiaron de estado.
3. Procesa cada fuente de forma aislada. Si una falla, el error se registra en
   `FetchLog`/`Source` y se sigue con las demás. Los pasos son: RSS o scraping → sanitización
   → `Summarizer` → deduplicación por URL normalizada → clasificación → clustering.

```
app/
├── settings.py, db.py, log.py, cli.py, worker.py, notify.py, search.py
├── models/        User, Source, Article, Category, CVE, UserArticleState, StoryCluster, FetchLog…
├── security/      sesiones, CSRF, rate limit, cabeceras, límites, dependencias de autorización
├── ingest/        http (SafeFetcher), rss, scrape, kev, normalize, summarizer, pipeline, check
├── classify/      rules (carga de rules.yaml), classifier
├── dedup/         cluster (rapidfuzz + CVEs)
└── web/           main, filters, templating, routes/, templates/, static/
config/            sources.yaml, rules.yaml
alembic/           migraciones (0002 crea el índice FTS5)
tests/             pytest con fixtures locales (sin red)
```

## Instalación con Docker

Requisitos: Docker con Compose v2.

```bash
cp .env.example .env
# Edita .env (ver "Configuración"). Para probar por http (sin TLS) desde otra IP o dominio:
# COOKIE_SECURE=false
docker compose up --build -d
docker compose exec web python -m app.cli create-admin --email admin@example.com
```

Abre <http://localhost:9080> e ingresa. El worker lanza una ingesta al arrancar, así que las
noticias aparecen en uno o dos minutos. Logs:

```bash
docker compose logs -f worker     # una línea JSON por fuente y corrida
docker compose logs -f web
```

Notas:

- **Puertos:** el único servicio que publica un puerto es `web`. Escucha en `9080` dentro del
  contenedor y se publica en el host en `WEB_PORT` (por defecto `9080`). Para evitar choques
  con otros contenedores, cambia `WEB_PORT` en `.env` por otro puerto libre mayor que 9000.
  `worker` y `migrate` no exponen puertos, y SQLite es un archivo, no un servicio de red.
- La base vive en el volumen nombrado `cyberinfo-data`. No se usa un bind mount porque SQLite
  en modo WAL necesita bloqueos fiables, y estos fallan en carpetas compartidas de
  Windows/macOS.
- Los contenedores corren como usuario no root (uid 10001), con sistema de archivos de solo
  lectura, `cap_drop: ALL` y `no-new-privileges`.
- El CSS se compila dentro de la imagen con el CLI standalone de Tailwind, sin necesidad de
  Node.
- En producción, pon un reverse proxy con TLS delante (Caddy, nginx o Traefik). Configura
  `FORWARDED_ALLOW_IPS` con su IP para que el rate limit del login vea la IP real del cliente.

## Desarrollo local

```bash
python -m venv .venv
.venv/Scripts/pip install -e ".[dev]"        # Linux/macOS: .venv/bin/pip
cp .env.example .env                          # pon COOKIE_SECURE=false y ENVIRONMENT=development
```

Descarga el [CLI standalone de Tailwind v4](https://github.com/tailwindlabs/tailwindcss/releases)
en `.tools/tailwindcss` (o `.tools/tailwindcss.exe`). Después:

| Tarea | Make | PowerShell |
|---|---|---|
| Compilar CSS | `make css` | `.\scripts\tasks.ps1 css` |
| Migrar BD | `make migrate` | `.\scripts\tasks.ps1 migrate` |
| Crear admin | `python -m app.cli create-admin --email tu@correo` | igual |
| Web (reload) | `make run` | `.\scripts\tasks.ps1 run` |
| Worker | `make worker` | `.\scripts\tasks.ps1 worker` |
| Ingesta inmediata | `make ingest-now` | `.\scripts\tasks.ps1 ingest-now` |
| Verificar feeds en vivo | `make check-feeds` | `.\scripts\tasks.ps1 check-feeds` |
| Tests | `make test` | `.\scripts\tasks.ps1 test` |
| Lint y formato | `make lint` / `make format` | `.\scripts\tasks.ps1 lint` |

Otros comandos de la CLI (`python -m app.cli --help`):

- `sync-sources`: aplica `sources.yaml` a la BD sin ingerir.
- `ingest-now [--source ID ...]`: ingesta completa o de las fuentes indicadas.
- `reclassify [--recluster]`: reaplica `rules.yaml`. Con `--recluster` rehace también la
  deduplicación.

> **Antivirus o proxy con inspección TLS:** si los feeds fallan con
> `CERTIFICATE_VERIFY_FAILED`, define `HTTP_USE_SYSTEM_TRUST=true` para usar el almacén de
> certificados del sistema operativo (vía `truststore`) en lugar de `certifi`.

## Configuración

Todo se configura con variables de entorno (o con `.env`, que nunca se sube al repositorio).
Ver `.env.example`.

| Variable | Por defecto | Descripción |
|---|---|---|
| `ENVIRONMENT` | `production` | En `production`, la app advierte en los logs si detecta una configuración insegura |
| `DATABASE_URL` | `sqlite:///./data/cyberinfo.db` | Cualquier URL de SQLAlchemy |
| `ALLOWED_HOSTS` | `["*"]` | Hosts aceptados en la cabecera Host. `*` = cualquiera; para restringir, una lista JSON |
| `COOKIE_SECURE` | `true` | `false` solo para desarrollo por http |
| `SESSION_IDLE_MINUTES` / `SESSION_ABSOLUTE_HOURS` | `120` / `168` | Expiración de la sesión |
| `LOGIN_MAX_ATTEMPTS` / `LOGIN_WINDOW_MINUTES` / `LOGIN_LOCKOUT_MINUTES` | `5` / `15` / `15` | Rate limit del login |
| `INGEST_INTERVAL_MINUTES` | `60` | Frecuencia por defecto de las fuentes sin `refresh_minutes` |
| `INGEST_TICK_MINUTES` | `5` | Cada cuánto despierta el worker para ver qué fuentes tocan |
| `KEV_REFRESH_MINUTES` | `60` | Cada cuánto se revisa el catálogo KEV |
| `HTTP_*` | — | Timeouts, tamaño máximo, intervalo por dominio, User-Agent, truststore |
| `DISPLAY_TIMEZONE` | `America/Santiago` | Zona para mostrar fechas y para el filtro "hoy" |
| `DEV_TAILWIND_CDN` | `false` | Solo desarrollo: Tailwind por CDN (relaja la CSP) |

## Frecuencia de actualización

Cada fuente define en `config/sources.yaml` cada cuántos minutos se consulta
(`refresh_minutes`, de 5 a 1440). Si no lo define, usa `INGEST_INTERVAL_MINUTES`. El worker
despierta cada `INGEST_TICK_MINUTES` y consulta solo las fuentes cuyo intervalo ya venció; si a
ninguna le toca, no hace ninguna petición de red.

| Grupo | Fuentes | Cada |
|---|---|---|
| Alertas oficiales | CISA, CSIRT Chile, INCIBE-CERT | 15 min |
| Medios de alto volumen | BleepingComputer, The Hacker News, SecurityWeek, Dark Reading, The Record, CyberScoop | 30 min |
| Español, comunidad y The Register | Una al Día, Segu-Info, WeLiveSecurity ES, SANS ISC, The Register | 1 h |
| Blog de periodismo | Krebs on Security | 2 h |
| Research | Google TI, Microsoft, Talos, Unit 42, Securelist, ESET, Check Point | 3 h |
| Research de baja frecuencia | SentinelLabs, PortSwigger, Project Zero | 6 h |

Cómo ajustarla:

- Cambia `refresh_minutes` en el YAML. Se aplica en la siguiente vuelta del worker, sin
  reiniciar nada.
- Cada consulta usa `ETag`/`If-Modified-Since`, así que las que no traen novedades son
  baratas (304). Aun así, intervalos muy cortos en sitios que publican poco pueden provocar
  bloqueos anti-bot.
- El botón **Actualizar ahora** y `python -m app.cli ingest-now` consultan todas las fuentes
  sin esperar su turno.
- El panel de fuentes muestra la frecuencia de cada una y cuándo será su próxima consulta.

## Cómo agregar una fuente

1. Agrega una entrada a `config/sources.yaml`:

   ```yaml
   - id: mi-fuente                 # slug único: [a-z0-9_-]
     name: Mi Fuente
     site_url: https://www.ejemplo.com
     feed_url: https://www.ejemplo.com/feed/
     method: rss                   # rss | scrape
     language: es                  # en | es
     type: news                    # news | research | official_alert | community
     region: latam                 # global | chile | latam | es
     enabled: true
     refresh_minutes: 60           # opcional: cada cuántos minutos se consulta (5–1440)
     # allowed_hosts: [cdn.ejemplo.net]   # solo si el feed redirige a otro dominio
     # max_bytes: 20971520                # solo para feeds muy grandes (máx. 25 MB)
   ```

2. Verifica la fuente en vivo con `python -m app.cli check-feeds`. Si la URL devuelve HTML, el
   comando muestra los `<link rel="alternate">` que declara la página.
3. Si el sitio no tiene RSS, usa `method: scrape` y define selectores CSS. Documenta en un
   comentario por qué no hay feed:

   ```yaml
     method: scrape
     feed_url: https://www.ejemplo.com/alertas/     # página de listado
     scrape:
       list_selector: "div.card"      # un nodo por noticia
       title_selector: "h2"
       link_selector: "a.titulo"      # href relativo o absoluto
       summary_selector: ""           # vacío → primer párrafo del artículo
       date_selector: "time"          # usa el atributo datetime o el texto (admite español)
       timezone: America/Santiago     # zona de las fechas sin offset
   ```

   El scraping respeta `robots.txt`: un 4xx significa sin restricciones; un 5xx o un error de
   red significa no rastrear. También limita la cantidad de artículos que se visitan por
   corrida.
4. No hace falta reiniciar: el YAML se sincroniza en cada ingesta. Si quitas una fuente del
   YAML, queda deshabilitada y sus artículos se conservan.

> El fetcher **solo** accede a los dominios declarados en `sources.yaml` (y sus subdominios).
> Agregar una fuente amplía esa allowlist, así que revisa cada URL nueva.

## Cómo agregar o ajustar reglas

`config/rules.yaml` controla la clasificación (sin IA):

- **Categorías:** cada una tiene `slug`, `name` y `keywords`. Las coincidencias ignoran
  mayúsculas y tildes y usan límites de palabra. Espacios y guiones son intercambiables
  (`zero-day` coincide con `zero day`). Un `*` al final de una palabra admite sufijos
  (`vulnerabilit*`), y el prefijo `re:` permite usar una regex sobre el texto en minúsculas y
  sin tildes. Una noticia puede tener varias categorías; si no calza ninguna, queda en
  `general`.
- **Criticidad:**
  - `critical` si algún CVE está en el KEV o aparece un término de `critical_terms`.
  - `high` si tiene un CVE fuera del KEV, viene de una alerta oficial o aparece un término de
    `high_terms`.
  - `normal` en el resto de los casos.
- **Regiones:** se evalúan en orden (Chile antes que LATAM) y, si no hay coincidencias, se usa
  la región de la fuente.
- **Deduplicación:** `window_hours`, `title_similarity` (rapidfuzz `token_set_ratio`) y
  `min_title_tokens`.

Después de editar las reglas, ejecuta `python -m app.cli reclassify` (agrega `--recluster` si
cambiaste los parámetros de dedup) y luego `make test`. `tests/test_classifier.py` tiene
ejemplos de cada categoría que conviene ampliar.

## Escalar a PostgreSQL

Todo el acceso a datos pasa por SQLAlchemy, así que basta con cambiar la URL:

1. `pip install "psycopg[binary]"`. En la imagen, añade la dependencia a `pyproject.toml`.
2. Define `DATABASE_URL=postgresql+psycopg://usuario:clave@db:5432/cyberinfo` y agrega un
   servicio `db: postgres:16` al compose.
3. Ejecuta `alembic upgrade head`. La migración del índice FTS5 no hace nada fuera de SQLite.
4. La búsqueda de texto cae automáticamente a `ILIKE` (`app/search.py`). Para volúmenes
   grandes, agrega en una migración nueva una columna `tsvector` con índice GIN y úsala en
   `text_condition`.
5. Para migrar los datos existentes, usa por ejemplo `pgloader sqlite:///data/cyberinfo.db
   postgresql://...`, o bien parte de cero y deja que la ingesta repueble la base.

Con PostgreSQL puedes escalar `web` horizontalmente. El worker sigue siendo una sola réplica.

## Seguridad

| Control | Implementación |
|---|---|
| Contraseñas | argon2id (`argon2-cffi`) con rehash automático, mínimo de 12 caracteres con mayúsculas, minúsculas y números, y hash señuelo para que el tiempo de respuesta no revele si el usuario existe |
| Sesiones | Token aleatorio en cookie `HttpOnly`, `SameSite=Lax` y `Secure` configurable; en la BD solo se guarda su SHA-256; el token rota en el login; expiración por inactividad y absoluta; se invalida al desactivar el usuario o al cambiar la contraseña o el rol |
| CSRF | Token sincronizado por sesión (cookie anónima antes del login), exigido en **todas** las rutas POST (test que las recorre), más una verificación de `Origin`; HTMX lo envía en `X-CSRF-Token` |
| Login | Rate limit persistido en la BD por email y por IP, con bloqueo temporal; mensaje de error genérico |
| Autorización | `require_admin` en todo `/admin`; el estado de un artículo siempre usa el `user_id` de la sesión (sin IDOR) |
| XSS | El contenido de los feeds pasa a texto plano con `nh3`; el autoescape de Jinja está activo y ninguna plantilla usa `|safe` (hay un test); los links solo aceptan http/https; todo `target="_blank"` lleva `rel="noopener noreferrer"` |
| XML | `defusedxml` rechaza entidades y DTD externos (XXE, billion laughs) antes de pasar el contenido a feedparser |
| SSRF | Allowlist de dominios de `sources.yaml`; la IP se valida **al conectar** (backend de red de httpcore) y se rechazan las privadas, loopback, link-local, reservadas y multicast; las redirecciones son manuales y se revalidan; solo puertos 80/443 y sin credenciales en la URL |
| Fetching | Timeouts, tamaño máximo contado tras descomprimir, User-Agent identificable, intervalo por dominio, `robots.txt` y `Crawl-delay`, ETag/If-Modified-Since |
| Cabeceras | CSP estricta (`script-src 'self'`, `style-src 'self'`, sin `unsafe-inline` ni `unsafe-eval`; HTMX con `allowEval:false`), `frame-ancestors 'none'`, X-Frame-Options, nosniff, Referrer-Policy, COOP/CORP, HSTS (con `COOKIE_SECURE`) y `no-store` en HTML |
| Peticiones | Límite de 64 KB en el cuerpo; `TrustedHostMiddleware` si se restringe `ALLOWED_HOSTS` |
| Secretos | Solo en variables de entorno; `.env` está en `.gitignore` y `.dockerignore`; no hay secretos en el código |
| Contenedor | Usuario no root, FS de solo lectura, `cap_drop: ALL`, `no-new-privileges` |

Pendientes recomendados para producción: reverse proxy con TLS, backups del volumen y
auditorías periódicas de dependencias (`pip-audit`).

## Operación

- **Panel de fuentes** (`/admin/sources`, solo admin): semáforo por fuente (verde = última
  corrida OK; amarillo = 1–2 fallos seguidos; rojo = ≥ 3 fallos o sin éxito en 24 h), último
  error, historial de `FetchLog` y botón **Actualizar ahora**.
- **Usuarios** (`/admin/users`): crear, activar o desactivar, cambiar rol (nadie puede
  quitarse su propio rol de admin y siempre queda al menos un admin) y resetear la contraseña
  (genera una clave temporal que se muestra una sola vez). Cada usuario cambia su contraseña
  en `/account/password`, al que se accede haciendo clic en su nombre.
- **Logs:** JSON en stdout (structlog), con un evento `source_fetched` o `source_failed` por
  fuente y corrida.

## Preparado para la fase 2

- **Resúmenes con IA:** implementa el protocolo `Summarizer` (`app/ingest/summarizer.py`), por
  ejemplo con Ollama o con la API de Claude, y devuélvelo en `get_summarizer()`.
- **Clasificación con LLM:** `Classifier` es independiente del pipeline; puede envolverse o
  sustituirse en `build_classifier()`.
- **Notificaciones de noticias `critical`:** registra un `Notifier` en `app/notify.py`
  (`on_critical_article` ya se invoca con cada artículo nuevo crítico).
- **Exportación de favoritas:** `UserArticleState` ya tiene el estado por usuario. Basta con
  agregar una ruta que lo exporte a CSV o JSON.
