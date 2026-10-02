"""Servicio worker: scheduler (APScheduler) + ingesta. Nunca corre dentro de uvicorn.

Jobs:
- ingest: despierta cada INGEST_TICK_MINUTES (y al arrancar) y consulta solo las fuentes cuyo
  refresh_minutes venció (por defecto INGEST_INTERVAL_MINUTES); el KEV cada KEV_REFRESH_MINUTES.
- ingest_queue: atiende las peticiones "Actualizar ahora" encoladas desde la web.
- ransomware: víctimas de ransomware.live cada RANSOMWARE_LIVE_REFRESH_MINUTES.
- purge_sessions: limpia sesiones expiradas.
Ejecutar una sola réplica del worker (las réplicas web pueden escalar libremente).
"""

import signal
from datetime import UTC, datetime

from apscheduler.schedulers.blocking import BlockingScheduler
from sqlalchemy import select, update

from app.db import SessionLocal
from app.ingest.pipeline import INGEST_LOCK, run_ingest
from app.log import get_logger, setup_logging
from app.models import IngestRequest, utcnow
from app.ransomware.ingest import run_ransomware_ingest
from app.security.sessions import purge_expired
from app.settings import get_settings

log = get_logger("worker")


def job_ingest() -> None:
    if INGEST_LOCK.locked():
        log.info("ingest_skipped_busy")
        return
    try:
        run_ingest(due_only=True)
    except Exception:
        log.exception("ingest_crashed")


def job_ingest_queue() -> None:
    """Toma la petición pendiente más antigua (claim atómico) y ejecuta una ingesta."""
    if INGEST_LOCK.locked():
        return
    with SessionLocal() as db:
        pending = db.scalars(
            select(IngestRequest.id)
            .where(IngestRequest.status == "pending")
            .order_by(IngestRequest.created_at)
        ).all()
        if not pending:
            return
        claimed = db.execute(
            update(IngestRequest)
            .where(IngestRequest.id == pending[0], IngestRequest.status == "pending")
            .values(status="running", started_at=utcnow())
        ).rowcount
        db.commit()
        if not claimed:
            return
        request_id = pending[0]
    log.info("ingest_request_started", request_id=request_id, queued=len(pending))
    status = "done"
    try:
        run_ingest()
    except Exception:
        status = "error"
        log.exception("ingest_request_failed", request_id=request_id)
    with SessionLocal() as db:
        # Las demás peticiones pendientes quedan cubiertas por esta misma corrida.
        db.execute(
            update(IngestRequest)
            .where(IngestRequest.id.in_(pending))
            .values(status=status, finished_at=utcnow())
        )
        db.commit()


def job_ransomware() -> None:
    try:
        run_ransomware_ingest()
    except Exception:
        log.exception("ransomware_crashed")


def job_purge_sessions() -> None:
    with SessionLocal() as db:
        n = purge_expired(db)
    if n:
        log.info("sessions_purged", count=n)


def recover_stale_requests() -> None:
    """Si el worker murió a mitad de una corrida, las peticiones 'running' quedan huérfanas."""
    with SessionLocal() as db:
        db.execute(
            update(IngestRequest)
            .where(IngestRequest.status == "running")
            .values(status="error", finished_at=utcnow())
        )
        db.commit()


def build_scheduler() -> BlockingScheduler:
    settings = get_settings()
    sched = BlockingScheduler(
        timezone="UTC",
        job_defaults={"coalesce": True, "max_instances": 1, "misfire_grace_time": 300},
    )
    sched.add_job(
        job_ingest,
        "interval",
        minutes=settings.ingest_tick_minutes,
        id="ingest",
        next_run_time=datetime.now(UTC),
    )
    sched.add_job(
        job_ingest_queue,
        "interval",
        seconds=settings.ingest_queue_poll_seconds,
        id="ingest_queue",
    )
    if settings.ransomware_live_enabled:
        # Despierta con el mismo tick que las noticias; run_ransomware_ingest decide si toca.
        sched.add_job(
            job_ransomware,
            "interval",
            minutes=settings.ingest_tick_minutes,
            id="ransomware",
            next_run_time=datetime.now(UTC),
        )
    sched.add_job(job_purge_sessions, "interval", minutes=30, id="purge_sessions")
    return sched


def main() -> None:
    settings = get_settings()
    setup_logging(settings.log_level)
    recover_stale_requests()
    sched = build_scheduler()

    def _stop(*_):
        log.info("worker_stopping")
        sched.shutdown(wait=False)

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    log.info("worker_started", jobs=[j.id for j in sched.get_jobs()])
    sched.start()


if __name__ == "__main__":
    main()
