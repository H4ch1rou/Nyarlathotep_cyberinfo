# Manual de usuario — Nyarlathotep_cyberinfo

Guía práctica para entender qué hace la plataforma, ponerla en marcha y configurarla bien.
Para el detalle técnico (arquitectura, reglas, seguridad, escalado) ver [README.md](README.md).

---

## Contenido

1. [Objetivo del proyecto](#1-objetivo-del-proyecto)
2. [Qué ofrece](#2-qué-ofrece)
3. [Requisitos](#3-requisitos)
4. [Puesta en marcha paso a paso](#4-puesta-en-marcha-paso-a-paso)
5. [Configuración](#5-configuración)
6. [Escenarios de despliegue recomendados](#6-escenarios-de-despliegue-recomendados)
7. [Uso de la plataforma](#7-uso-de-la-plataforma)
8. [Administración](#8-administración)
9. [Operación y mantenimiento](#9-operación-y-mantenimiento)
10. [Solución de problemas](#10-solución-de-problemas)
11. [Preguntas frecuentes](#11-preguntas-frecuentes)

---

## 1. Objetivo del proyecto

**Nyarlathotep_cyberinfo** es una plataforma de *inteligencia de noticias de ciberseguridad*
para analistas y equipos de seguridad. Su objetivo es **estar al día de lo más importante de la
industria sin tener que revisar decenas de sitios a mano**.

Para eso:

- **Reúne** en un solo lugar las noticias de 25 fuentes: medios especializados, laboratorios de
  research, alertas oficiales (CISA, CSIRT de Gobierno de Chile, INCIBE-CERT), fuentes en
  español y comunidad.
- **Prioriza** cada noticia de forma automática y sin IA, con reglas transparentes:
  - categoría (ransomware, vulnerabilidad, phishing, APT…);
  - CVEs mencionados;
  - **criticidad**: es crítica si un CVE está en el catálogo KEV de CISA (vulnerabilidades
    explotadas activamente) o si se habla de zero-day o explotación activa;
  - región: Chile, Latinoamérica o global.
- **Evita duplicados**: si varias fuentes cubren la misma historia, se muestra una sola tarjeta
  con "También en: …".
- **Sigue a los grupos de ransomware**: la sección *Empresas vulneradas* lista las
  organizaciones que esos grupos publican en sus sitios de filtración (fuente:
  ransomware.live) e incluye un dashboard de métricas por país, sector, grupo y mes.

La lectura es **libre, sin crear cuenta**. El login solo se usa para administrar la plataforma
y, si alguien lo desea, para llevar favoritas y un registro de lo leído.

---

## 2. Qué ofrece

| Sección | Para qué sirve |
|---|---|
| **Noticias** (`/`) | Feed unificado con filtros (fuente, categoría, criticidad, solo KEV, región, idioma, fechas) y búsqueda por texto o por CVE. Las noticias nuevas aparecen solas, sin recargar. |
| **Empresas vulneradas** (`/empresas-vulneradas`) | Organizaciones publicadas por grupos de ransomware: país con bandera, sector, grupo y fecha, con filtros por país (accesos rápidos a Chile y Latinoamérica), sector, grupo y fechas. |
| **Métricas** (pestaña dentro de Empresas vulneradas) | KPIs, tendencia mensual, grupos más activos, países por año, sectores y ranking de Latinoamérica. |
| **Panel admin** (solo administradores) | Estado de cada fuente con semáforo, botón "Actualizar ahora", estado de la integración con ransomware.live y gestión de usuarios. |

Al hacer clic en una noticia o una empresa se abre la **fuente original** (o la ficha en
ransomware.live) en una pestaña nueva.

> **Sobre "Empresas vulneradas":** que un grupo publique a una organización en su muro es una
> *reivindicación del atacante*, no una confirmación del incidente. La plataforma **nunca**
> descarga, guarda ni enlaza datos filtrados ni sitios `.onion`: solo usa metadatos públicos.

---

## 3. Requisitos

**Para usarla con Docker (recomendado):**

- Docker Engine con **Docker Compose v2** (`docker compose version`).
- 1 CPU, 1 GB de RAM y ~1 GB de disco son suficientes.
- Salida a internet por HTTPS (puerto 443) hacia las fuentes de noticias y ransomware.live.
- Un puerto libre en el host, **9080** por defecto (configurable).

**Para desarrollo local sin Docker:** Python 3.12 o superior, y el CLI standalone de
Tailwind v4 para compilar el CSS (ver README).

---

## 4. Puesta en marcha paso a paso

### 4.1 Obtener el código

```bash
git clone <url-del-repositorio> nyarlathotep_cyberinfo
cd nyarlathotep_cyberinfo
```

### 4.2 Crear el archivo de configuración

```bash
cp .env.example .env
```

Abre `.env` y revisa, como mínimo, estas líneas (el detalle está en la
[sección 5](#5-configuración)):

```ini
WEB_PORT=9080                 # puerto del host; cámbialo si 9080 está ocupado
COOKIE_SECURE=false           # false si entrarás por http://; true solo detrás de HTTPS
HTTP_USER_AGENT=Nyarlathotep_cyberinfo/0.1 (+mailto:tu-correo@tu-dominio)
```

> **Importante:** `.env` contiene la configuración de tu instalación y **no debe subirse al
> repositorio** (ya está en `.gitignore`).

### 4.3 Construir y levantar

```bash
docker compose up -d --build
```

Se crean tres servicios:

| Servicio | Qué hace |
|---|---|
| `migrate` | Prepara o actualiza la base de datos y termina. |
| `web` | La aplicación web, en `http://<servidor>:9080`. |
| `worker` | Descarga noticias, el catálogo KEV y los datos de ransomware.live de forma periódica. |

Comprueba que todo esté arriba:

```bash
docker compose ps          # web y worker en "running"; migrate en "exited (0)"
docker compose logs -f worker
```

En uno o dos minutos el worker termina la primera descarga y las noticias aparecen en la web.

### 4.4 Crear el administrador

La plataforma **no trae usuarios ni contraseñas por defecto**. Crea el primer administrador:

```bash
docker compose exec web python -m app.cli create-admin --email tu@correo.com --name "Tu Nombre"
```

Te pedirá la contraseña dos veces. Debe tener **al menos 12 caracteres** y combinar
mayúsculas, minúsculas y números.

### 4.5 (Recomendado) Cargar historial de ransomware

La consulta automática a ransomware.live trae solo las víctimas más recientes. Para que las
métricas por mes y por año tengan datos, carga historial **una sola vez**:

```bash
docker compose exec worker python -m app.cli ransomware-backfill --months 12
```

Tarda alrededor de **1 minuto por mes**, por el límite de uso de la API. Puedes pedir hasta 24
meses.

### 4.6 Entrar

Abre `http://<ip-o-dominio-del-servidor>:9080`. Verás las noticias sin necesidad de cuenta.
Para administrar, usa el enlace **Ingresar** (arriba a la derecha).

---

## 5. Configuración

Toda la configuración se hace con variables en el archivo `.env`. Después de cambiarlo,
aplica los cambios con:

```bash
docker compose up -d
```

(o `docker compose up -d --build` si además actualizaste el código).

### 5.1 Variables esenciales

| Variable | Valor por defecto | Cuándo cambiarla |
|---|---|---|
| `WEB_PORT` | `9080` | Si ese puerto ya lo usa otro servicio. Usa uno libre mayor que 9000. |
| `COOKIE_SECURE` | `true` | Pon `false` si accedes por **http://** (sin certificado). Si no, el login no se mantiene. |
| `ALLOWED_HOSTS` | `["*"]` | Para aceptar solo ciertos dominios o IPs, por ejemplo `["noticias.miempresa.cl", "10.0.0.5"]` (formato JSON). |
| `DISPLAY_TIMEZONE` | `America/Santiago` | Zona horaria de las fechas y del filtro "Hoy". |
| `HTTP_USER_AGENT` | genérico | Agrega un contacto real (`+mailto:…`). Es una cortesía con los sitios consultados y reduce bloqueos. |
| `ENVIRONMENT` | `production` | Déjalo así. En producción la app avisa en los logs si detecta una configuración insegura. |

### 5.2 Frecuencia de actualización

| Variable | Defecto | Descripción |
|---|---|---|
| `INGEST_TICK_MINUTES` | `5` | Cada cuánto el worker revisa qué fuentes toca consultar. |
| `INGEST_INTERVAL_MINUTES` | `60` | Frecuencia por defecto de las fuentes que no definen la suya. |
| `KEV_REFRESH_MINUTES` | `60` | Cada cuánto se revisa el catálogo KEV de CISA. |
| `RANSOMWARE_LIVE_REFRESH_MINUTES` | `30` | Cada cuánto se consulta ransomware.live. |

Cada fuente tiene además su propia frecuencia en `config/sources.yaml`
(`refresh_minutes`): las alertas oficiales cada 15 min, los medios grandes cada 30 min y el
research cada 3 a 6 h. Los cambios en ese archivo se aplican en la siguiente vuelta del
worker, sin reiniciar.

### 5.3 ransomware.live

| Variable | Defecto | Descripción |
|---|---|---|
| `RANSOMWARE_LIVE_ENABLED` | `true` | `false` desactiva la sección Empresas vulneradas. |
| `RANSOMWARE_LIVE_API_KEY` | vacío | **Recomendado para uso en organizaciones** (ver nota). |

> **Términos de uso:** sin key se usa la API v2 pública de ransomware.live. Sus términos la
> limitan a **uso personal**, con 1 consulta por minuto. Si la plataforma la usa una empresa o
> un equipo, solicita la **key PRO gratuita** en
> [ransomware.live/api](https://www.ransomware.live/api) y colócala en
> `RANSOMWARE_LIVE_API_KEY`. El cambio de API es automático.

### 5.4 Red y certificados

| Variable | Defecto | Descripción |
|---|---|---|
| `HTTP_USE_SYSTEM_TRUST` | `false` | Pon `true` si un antivirus o proxy corporativo inspecciona HTTPS y los feeds fallan con `CERTIFICATE_VERIFY_FAILED`. |
| `FORWARDED_ALLOW_IPS` | `127.0.0.1` | IP de tu reverse proxy (nginx, Traefik…), para que la app vea la IP real de los usuarios. |

### 5.5 Tiempo real

| Variable | Defecto | Descripción |
|---|---|---|
| `SSE_MAX_CONNECTIONS_PER_USER` | `3` | Pestañas en vivo simultáneas por usuario (o por IP si es anónimo), por proceso web. |
| `SSE_HEARTBEAT_SECONDS` | `15` | Señal periódica para que los proxies no corten la conexión. |

El resto de variables de `.env.example` tienen valores por defecto adecuados y normalmente no
hace falta tocarlas.

---

## 6. Escenarios de despliegue recomendados

### A. Prueba en tu equipo (`http://localhost`)

```ini
WEB_PORT=9080
COOKIE_SECURE=false
```

Entra a `http://localhost:9080`.

### B. Servidor en la red interna, acceso por IP (`http://10.0.0.5:9080`)

```ini
WEB_PORT=9080
COOKIE_SECURE=false
ALLOWED_HOSTS=["10.0.0.5", "localhost"]   # opcional: restringe a esa IP
```

Recuerda abrir el puerto en el firewall **solo para tu red**, porque la lectura es pública.

### C. Producción con dominio y HTTPS (recomendado si se expone)

1. Pon un reverse proxy con certificado (Caddy, nginx o Traefik) delante del puerto 9080.
2. En `.env`:

   ```ini
   COOKIE_SECURE=true
   ALLOWED_HOSTS=["noticias.miempresa.cl"]
   FORWARDED_ALLOW_IPS=<ip-del-proxy>
   ```

3. En el proxy, para que funcione el tiempo real, desactiva el buffering en
   `/stream/noticias`. En nginx: `proxy_buffering off;` y `proxy_read_timeout 60s;`.

Ejemplo mínimo con **Caddy** (gestiona el certificado solo):

```
noticias.miempresa.cl {
    reverse_proxy 127.0.0.1:9080 {
        flush_interval -1
    }
}
```

---

## 7. Uso de la plataforma

### 7.1 Noticias

- **Tarjeta de noticia:** muestra criticidad (Crítica / Alta / Normal), el badge **KEV** si
  algún CVE está siendo explotado activamente, la fuente, hace cuánto se publicó, el resumen,
  las categorías y los CVEs. Al hacer clic en el título se abre la noticia original.
- **"También en: …":** la misma historia publicada por otras fuentes; despliégalo para verlas.
- **Filtros (panel izquierdo):** se combinan entre sí y quedan en la URL, así que puedes
  guardarla o compartirla. Los más útiles:
  - **Solo KEV** + **Criticidad: Crítica** → lo que hay que atender primero;
  - **Región: Chile** → lo que afecta al país;
  - **Búsqueda por CVE:** escribe por ejemplo `CVE-2024-3400` en el buscador.
- **Orden:** "Más recientes" o "Criticidad".
- **Tiempo real:** con el indicador **"En vivo"** activo, las noticias nuevas aparecen arriba
  solas. Si estás leyendo más abajo, verás un aviso "↑ N noticias nuevas"; púlsalo para verlas.
- **Tema claro/oscuro:** botón ☾/☀ del encabezado.

**Con cuenta iniciada** además puedes:

- marcar **favoritas** (★);
- llevar un registro automático de lectura: al abrir una noticia queda marcada "✓ Leída" con
  su fecha;
- usar las pestañas **No leídas / Favoritas / Leídas / Todas**, y en "Leídas" filtrar por
  fecha de lectura.

### 7.2 Empresas vulneradas

- **Listado:** tarjetas con la organización, el país (con bandera), el sector, la fecha de
  publicación y la etiqueta "Reportado por <grupo>". Al hacer clic se abre la ficha en
  ransomware.live.
- **Filtros:** accesos rápidos **🇨🇱 Chile** y **Latinoamérica**, además de país, sector, grupo,
  rango de fechas y búsqueda por nombre o dominio.
- **Pestaña Métricas:**
  - indicadores del periodo;
  - tendencia mensual (el último tramo punteado es el mes en curso, aún incompleto);
  - grupos más activos;
  - países por año;
  - sectores más afectados;
  - ranking de Latinoamérica con Chile destacado.

  Elige el **periodo** (12 meses, 24 meses o todo) y la **zona** arriba. Al hacer clic en
  cualquier barra o celda se abre el listado filtrado.

---

## 8. Administración

Ingresa con tu cuenta de administrador para ver **Fuentes** y **Usuarios** en el menú.

### 8.1 Fuentes (`/admin/sources`)

- **Semáforo por fuente:**
  - 🟢 última consulta correcta;
  - 🟡 1 o 2 fallos seguidos;
  - 🔴 3 o más fallos, o sin éxito en 24 h.
- **Columnas:** frecuencia, próxima consulta, último error e historial de cada fuente.
- **Actualizar ahora:** fuerza una descarga de todas las fuentes sin esperar su turno. La
  página no se bloquea; el avance se muestra solo.
- **Estado de ransomware.live:** modo (v2 o PRO), última consulta, víctimas cargadas y si hay
  una pausa por límite de uso.

> **Agregar, quitar o pausar fuentes** se hace editando `config/sources.yaml` (ver README,
> "Cómo agregar una fuente"). Con `enabled: false` una fuente queda en pausa.

### 8.2 Usuarios (`/admin/users`)

- **Crear usuario:** con rol `user` o `admin`.
- **Desactivar / activar:** al desactivar se cierran sus sesiones.
- **Cambiar rol:** nadie puede quitarse a sí mismo el rol de admin, y siempre queda al menos
  un administrador.
- **Resetear contraseña:** genera una clave temporal que **se muestra una sola vez**.
  Entrégala por un canal seguro y pide a la persona que la cambie en **/account/password**
  (haciendo clic en su nombre, arriba a la derecha).

---

## 9. Operación y mantenimiento

### 9.1 Comandos útiles

Todos se ejecutan desde la carpeta del proyecto:

| Acción | Comando |
|---|---|
| Ver estado | `docker compose ps` |
| Ver logs (JSON) | `docker compose logs -f web` · `docker compose logs -f worker` |
| Forzar descarga de noticias | `docker compose exec worker python -m app.cli ingest-now` |
| Consultar ransomware.live ya | `docker compose exec worker python -m app.cli ransomware-now` |
| Verificar que los feeds respondan | `docker compose exec worker python -m app.cli check-feeds` |
| Reaplicar reglas de clasificación | `docker compose exec worker python -m app.cli reclassify` |
| Reiniciar | `docker compose restart` |
| Detener | `docker compose down` (los datos se conservan) |

### 9.2 Actualizar a una versión nueva

```bash
git pull
docker compose up -d --build
```

El servicio `migrate` actualiza la base de datos automáticamente antes de levantar la web.

### 9.3 Respaldos

Los datos viven en el volumen Docker `cyberinfo-data`, en una base SQLite. Para respaldarla en
caliente, sin detener el servicio:

```bash
docker compose exec web python -c "import sqlite3; s=sqlite3.connect('/srv/data/cyberinfo.db'); d=sqlite3.connect('/srv/data/backup.db'); s.backup(d); d.close()"
docker compose cp web:/srv/data/backup.db ./backup-$(date +%F).db
```

Para restaurar, detén los servicios y copia el respaldo como `/srv/data/cyberinfo.db` dentro
del volumen.

> `docker compose down -v` **borra el volumen y todos los datos**. No uses `-v` salvo que
> quieras empezar de cero.

---

## 10. Solución de problemas

| Síntoma | Causa probable | Solución |
|---|---|---|
| `Invalid host header` | `ALLOWED_HOSTS` no incluye la IP o dominio con que entras | Agrégala, o usa `ALLOWED_HOSTS=["*"]`, y ejecuta `docker compose up -d`. |
| Ingreso los datos y vuelvo a la pantalla de login sin error | `COOKIE_SECURE=true` entrando por `http://` | Pon `COOKIE_SECURE=false` (o usa HTTPS) y ejecuta `docker compose up -d`. |
| "Credenciales inválidas" con la clave correcta | Error de tipeo o usuario desactivado | Revisa mayúsculas. Un admin puede resetear la contraseña desde Usuarios. |
| "Demasiados intentos" | Bloqueo temporal tras 5 intentos fallidos | Espera 15 minutos (`LOGIN_LOCKOUT_MINUTES`). |
| No aparecen noticias | El worker aún no termina la primera descarga, o no hay salida a internet | Revisa `docker compose logs worker` y prueba `check-feeds`. |
| Fuentes en rojo con `CERTIFICATE_VERIFY_FAILED` | Antivirus o proxy que inspecciona HTTPS | `HTTP_USE_SYSTEM_TRUST=true`. |
| Una fuente con "HTML en lugar de RSS / desafío anti-bot" | El sitio bloquea clientes automáticos (por ejemplo The Register) | Suele resolverse solo. Si persiste, desactívala en `sources.yaml` (`enabled: false`). |
| Empresas vulneradas vacía | ransomware.live aún no se consultó o hay una pausa por límite | Revisa su estado en el panel Fuentes. Ejecuta `ransomware-now` o `ransomware-backfill`. |
| Métricas con muchos meses vacíos | Solo se cargaron las víctimas recientes | `ransomware-backfill --months 12` (sección 4.5). |
| El indicador "En vivo" queda en "Reconectando…" | Un proxy está cortando o bufferizando el stream | Desactiva el buffering en el proxy (sección 6C). |
| `port is already allocated` al levantar | El puerto ya está en uso | Cambia `WEB_PORT` en `.env`. |
| Las banderas se ven como "CL" o "US" | Navegador con caché antigua | Recarga forzando (Ctrl+F5); la app incluye su propia fuente de banderas. |

---

## 11. Preguntas frecuentes

**¿Necesito cuenta para leer?**
No. La lectura es libre. La cuenta sirve para administrar y, si se desea, para favoritas y el
registro de lectura.

**¿Usa inteligencia artificial?**
No. La clasificación, la criticidad y la deduplicación usan reglas configurables en
`config/rules.yaml`. La plataforma está preparada para agregar resúmenes con IA más adelante.

**¿De dónde salen los datos de "Empresas vulneradas"?**
De la API pública de ransomware.live. Solo se guardan metadatos (nombre, país, sector, grupo,
fechas y el enlace a la ficha). Nunca se guardan datos filtrados, capturas ni enlaces `.onion`.

**¿Cada cuánto se actualiza?**
Las alertas oficiales cada 15 minutos, los medios grandes cada 30, el research cada 3 a 6
horas y ransomware.live cada 30 minutos. El botón "Actualizar ahora" fuerza una descarga de
noticias en cualquier momento.

**¿Puedo agregar mis propias fuentes o reglas?**
Sí: fuentes en `config/sources.yaml` y reglas en `config/rules.yaml`. El paso a paso está en el
README.

**¿Puedo usar PostgreSQL en vez de SQLite?**
Sí, basta con cambiar `DATABASE_URL`. Ver "Escalar a PostgreSQL" en el README.
