# Nyarlathotep_cyberinfo

> Autor: **[H4ch1rou](https://github.com/H4ch1rou)** · Licencia [MIT](LICENSE)

Agregador multiusuario de noticias de ciberseguridad. Reúne 25 fuentes (medios, research,
alertas oficiales, fuentes en español y comunidad), las clasifica por reglas (categoría,
CVEs, criticidad con el catálogo KEV de CISA, región Chile/LATAM), agrupa las historias
repetidas entre fuentes y las presenta en una vista con filtros, en la que cada usuario puede
consultar todo **sin cuenta**. Quien inicia sesión puede además marcar favoritas y lleva un
registro automático de lo leído (con fecha). El login es obligatorio solo para administrar.

> 📘 **¿Primera vez?** Lee el **[Manual de usuario](MANUAL.md)**: objetivo del proyecto, puesta
> en marcha paso a paso, configuración, uso y solución de problemas. Este README es la
> referencia técnica.

**Stack:** Python 3.12 · FastAPI · SQLAlchemy 2 + Alembic · SQLite (WAL) · Jinja2 + HTMX +
Tailwind · feedparser / httpx / selectolax · APScheduler · Docker Compose.

---

## Índice

1. [Arquitectura](#arquitectura)
2. [Instalación con Docker](#instalación-con-docker)
3. [Desarrollo local](#desarrollo-local)
4. [Configuración](#configuración)
5. [Frecuencia de actualización](#frecuencia-de-actualización)
6. [Tiempo real](#tiempo-real)
7. [Empresas vulneradas (ransomware.live)](#empresas-vulneradas-ransomwarelive)
8. [Cómo agregar una fuente](#cómo-agregar-una-fuente)
9. [Cómo agregar o ajustar reglas](#cómo-agregar-o-ajustar-reglas)
10. [Escalar a PostgreSQL](#escalar-a-postgresql)
11. [Seguridad](#seguridad)
12. [Operación](#operación)
13. [Preparado para la fase 2](#preparado-para-la-fase-2)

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

Abre <http://localhost:9080>: la lectura es **libre, sin cuenta**. Ingresa (enlace "Ingresar") solo para administrar. El worker lanza una ingesta al arrancar, así que las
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

## Tiempo real

Las noticias nuevas aparecen en el feed sin recargar la página, vía Server-Sent Events.

```
worker ──INSERT──▶ SQLite ◀──max(id) cada 2 s── ArticleChangeFeed (1 por proceso web)
                                                    │ publish(NewArticles)
                                                    ▼
                                        InMemoryBroker ──asyncio.Queue──▶ conexión SSE 1..N
                                                                               │ filtros del usuario
                                                                               ▼
                                     GET /stream/noticias ── event: noticia + HTML de la tarjeta
```

- **Endpoint:** `GET /stream/noticias?<mismos filtros que el feed>` (requiere sesión). Emite:
  - `retry: 5000`;
  - un evento `sync` con el id base;
  - un evento `noticia` por cada artículo nuevo que cumple los filtros, con `id: <id del
    artículo>` y como datos el HTML de `partials/_item.html` (autoescape de Jinja2 incluido);
  - `: ping` cada `SSE_HEARTBEAT_SECONDS` (15 s).
- **Desacople:** la ingesta corre en otro contenedor, así que la BD hace de registro de
  eventos. Un único publisher por proceso web consulta `max(articles.id)` y publica en el
  broker. Cada conexión tiene su `asyncio.Queue` acotada; si un cliente se atrasa, se
  resincroniza desde la BD en lugar de bloquear a los demás.
- **Pasar a Redis:** implementa `Broker` (`app/realtime/broker.py`) con PUBLISH/SUBSCRIBE, haz
  que el worker publique `NewArticles(max_id)` tras cada commit y reemplaza
  `ArticleChangeFeed`. El endpoint y el frontend no cambian.
- **Reconexión:** el navegador reenvía `Last-Event-ID`. Cuando htmx recrea el `EventSource`,
  el frontend envía `last_event_id` en la URL. El servidor reenvía lo perdido (máximo
  `SSE_REPLAY_LIMIT` = 50).
- **Filtros:** el stream aplica exactamente la misma consulta que el feed (fuente, categoría,
  criticidad, tipo, región, idioma, KEV, búsqueda). Solo se activa con orden por fecha en
  "No leídas" o "Todas", que es donde una noticia nueva puede aparecer arriba.
- **Sin mover el contenido:** si el usuario no está arriba de la página, aparece el aviso
  "↑ N noticias nuevas"; las tarjetas se insertan al pulsarlo o al volver arriba.
- **Límites:** `SSE_MAX_CONNECTIONS_PER_USER` (3) conexiones por usuario y **por proceso web**
  (con `--workers 2` el máximo efectivo es 6); al superarlo responde 429. Las suscripciones
  y los cupos se liberan al desconectarse.
- **Proxy:** se envía `X-Accel-Buffering: no` y `Cache-Control: no-cache`. En nginx usa además
  `proxy_buffering off;` y `proxy_read_timeout` mayor que 15 s.

### Prueba manual

1. Levanta todo: `docker compose up -d --build`, ingresa y quédate en **No leídas**, ordenado
   por **Más recientes**. Junto al contador debe verse el punto **"En vivo"** en verde.
2. Abre las herramientas de desarrollo del navegador, pestaña **Red**, y filtra por `stream`.
   Debe aparecer `/stream/noticias` con tipo `eventsource`. En su pestaña **EventStream** se ven
   el evento `sync` y luego un `ping` cada 15 s (los comentarios no se listan en todos los
   navegadores).
3. Fuerza noticias nuevas: en otra pestaña, **Fuentes → Actualizar ahora** (o
   `docker compose exec worker python -m app.cli ingest-now`). Si no hay novedades reales,
   inserta una de prueba:
   ```bash
   docker compose exec web python -c "from app.db import SessionLocal; from app.models import Article, utcnow; db=SessionLocal(); a=Article(source_id='bleepingcomputer', title='Prueba SSE ransomware', url='https://www.bleepingcomputer.com/prueba-sse', url_normalized='https://www.bleepingcomputer.com/prueba-sse', summary='Noticia de prueba', published_at=utcnow(), language='en', type='news'); db.add(a); db.commit(); print(a.id)"
   ```
4. **Estando arriba de la página:** la tarjeta aparece al inicio de la lista en unos 2 s, sin
   recargar.
5. **Estando a mitad de la lista:** repite el paso 3. El contenido no se mueve y aparece
   arriba el aviso **"↑ 1 noticia nueva"**. Al pulsarlo (o al volver arriba), la tarjeta se
   inserta y la página sube.
6. **Filtros:** marca la fuente "CSIRT Gobierno de Chile" e inserta una noticia de prueba de
   BleepingComputer: no debe llegar. Inserta otra con `source_id='csirt-cl'`: debe llegar.
7. **Reconexión:** con la pestaña abierta, ejecuta `docker compose restart web` e inserta una
   noticia mientras el servicio está caído. El indicador pasa a **"Reconectando…"**; al
   volver, se reconecta solo y la noticia perdida llega gracias a `Last-Event-ID`.
8. **Límite:** abre el feed en cuatro pestañas con el mismo usuario. Con `--workers 2`
   pueden abrirse hasta 6, así que para verlo arranca con un solo worker o baja
   `SSE_MAX_CONNECTIONS_PER_USER=1`. La pestaña que excede recibe 429 y queda
   reintentando; al cerrar otra, conecta.
9. **Limpieza:** cierra la pestaña; en `docker compose logs web` aparece `sse_close` para ese
   usuario.

## Empresas vulneradas (ransomware.live)

La sección **/empresas-vulneradas** lista las organizaciones que los grupos de ransomware
publican en sus sitios de filtración, a partir de la API oficial de
[ransomware.live](https://www.ransomware.live/api) (no se hace scraping).

**API usada** (verificada el 2026-10-01):

| | v2 (por defecto) | PRO (si defines `RANSOMWARE_LIVE_API_KEY`) |
|---|---|---|
| Base | `https://api.ransomware.live/v2` | `https://api-pro.ransomware.live` |
| Autenticación | ninguna | cabecera `X-API-KEY` (key gratuita) |
| Límite | 1 petición/min por endpoint | sin límite duro, 500 000 llamadas/mes, uso justo |
| Endpoint | `/recentvictims` (100 más recientes) | `/victims/recent` |
| Términos | **uso personal**, no corporativo | apto para uso corporativo |

> Si la plataforma se usa en una organización, solicita la key PRO gratuita en
> ransomware.live y defínela en `.env`: los términos de la v2 la limitan a uso personal.

**Ingesta:** el job `ransomware` del worker (el mismo scheduler de las noticias) consulta cada
`RANSOMWARE_LIVE_REFRESH_MINUTES` (30) minutos. Usa el mismo `SafeFetcher` (allowlist,
anti-SSRF, timeouts, User-Agent identificable), y además:

- **Rate limit propio:** como mínimo `RANSOMWARE_LIVE_MIN_INTERVAL_SECONDS` (65 s) entre
  llamadas al mismo endpoint, persistido en la BD.
- **Backoff exponencial ante 429/5xx o errores de red:** 5, 10, 20… minutos, hasta 6 h
  (`RANSOMWARE_LIVE_BACKOFF_*`). Se respeta `Retry-After` y un éxito reinicia el contador.
- **Caché:** si la respuesta es idéntica a la anterior (hash SHA-256), no se reprocesa.
- **Upsert:** se deduplica por nombre + grupo + fecha de publicación, normalizados. Si un
  registro existente trae datos nuevos se actualiza (`updated_at`), sin borrar los que ya
  había.

**Qué se guarda (y qué no):** víctima, dominio, país (ISO-2 y nombre en español), sector,
grupo, fecha de publicación en el muro, fecha estimada del ataque si es distinta, descripción
saneada y la URL de la ficha en ransomware.live. Se descartan explícitamente `claim_url`
(enlace .onion al sitio del grupo), `screenshot` (captura del sitio de filtración),
`infostealer`, `ransom` y `data_size`. De la descripción se eliminan URLs y menciones .onion,
y solo se aceptan fichas `https://www.ransomware.live/...`.

**Métricas** (`/empresas-vulneradas/metricas`, pestaña "Métricas"):

- **KPIs:** víctimas publicadas en el periodo, últimos 30 días frente a los 30 previos,
  países afectados, grupos activos y sector más afectado.
- **Tendencia mensual:** línea con área, promedio mensual y variación del último mes completo
  frente al anterior; el mes en curso va punteado porque está incompleto.
- **Grupos más activos:** los 8 grupos con más víctimas publicadas.
- **Países por año:** heatmap de los 10 países con más víctimas; el resto se agrupa en "Otros".
- **Latinoamérica por país:** ranking regional con Chile destacado y porcentaje sobre el
  total de la región.
- **Sectores de las empresas víctimas:** barras con cantidad y porcentaje; los 10 primeros y
  luego "Otros" y "Sin clasificar" (top 8).
- **Filtros:** una fila arriba con periodo (12 meses, 24 meses o todo el historial) y zona
  (mundo, Chile o Latinoamérica). Afectan a todo el dashboard.
- **Detalle:** cada barra o celda tiene tooltip (hover y teclado) y lleva al listado filtrado.
- **Implementación:** sin librería de gráficos ni estilos inline (CSP estricta). La paleta
  está validada para daltonismo y contraste en modo claro y oscuro.
- **Historial:** las métricas por año necesitan datos de meses anteriores. La primera vez
  conviene ejecutar `ransomware-backfill --months 12` (o más).

**Comandos:**

```bash
python -m app.cli ransomware-now                 # consulta ya (respeta rate limit y backoff)
python -m app.cli ransomware-backfill --months 3 # histórico mes a mes (~1 min entre llamadas)
```

El estado del job (último resultado, error y backoff vigente) se ve en el panel de fuentes.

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
| Autorización | Lectura pública (noticias, empresas vulneradas, métricas y stream SSE). Login solo para `/admin` (`require_admin`), favoritas, lecturas y la cuenta propia; el estado de un artículo siempre usa el `user_id` de la sesión (sin IDOR) |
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

## Licencia

Publicado bajo la [licencia MIT](LICENSE): puedes usar, copiar, modificar y redistribuir este
código libremente, incluso con fines comerciales, manteniendo el aviso de copyright. Se
entrega "tal cual", sin garantías.

Los datos que la plataforma recolecta pertenecen a sus respectivas fuentes y están sujetos a
sus propios términos de uso (por ejemplo, la API v2 de ransomware.live es para uso personal).
