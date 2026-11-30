# Política de seguridad

## Reportar una vulnerabilidad

Si encuentras una vulnerabilidad en Nyarlathotep_cyberinfo, **no abras un issue público**.
Usa el reporte privado de GitHub: pestaña **Security → Report a vulnerability** de este
repositorio. Incluye pasos para reproducir, versión/commit afectado e impacto estimado.
Intentaremos responder en un plazo de 7 días.

## Versiones soportadas

Solo la rama `main` recibe correcciones de seguridad.

## Buenas prácticas para quien despliega

- No subas nunca tu `.env`, la base de datos (`data/`) ni respaldos al repositorio.
- `RANSOMWARE_LIVE_API_KEY` es un secreto: defínela solo en `.env` o como secreto del
  orquestador. La aplicación nunca la escribe en logs.
- Expón la web solo detrás de HTTPS con `COOKIE_SECURE=true` (ver MANUAL, sección 6.C).
- La plataforma no trae usuarios por defecto; crea el administrador con `app.cli create-admin`.

## Controles automáticos del repositorio

- **gitleaks** en cada push/PR (todo el historial) y como hook de `pre-commit`.
- Hook que bloquea archivos `.env` y claves privadas.
- `ruff`, `pytest` (incluye pruebas de SSRF, XXE, CSRF, sesiones y rate limit) y `pip-audit`
  en CI.
