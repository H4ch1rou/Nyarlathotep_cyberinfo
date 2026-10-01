"""Servicio worker: scheduler (APScheduler) + ingesta. Nunca corre dentro de uvicorn."""

import signal

from apscheduler.schedulers.blocking import BlockingScheduler

from app.db import SessionLocal
from app.log import get_logger, setup_logging
from app.security.sessions import purge_expired
from app.settings import get_settings

log = get_logger("worker")


def job_purge_sessions() -> None:
    with SessionLocal() as db:
        n = purge_expired(db)
    if n:
        log.info("sessions_purged", count=n)


def build_scheduler() -> BlockingScheduler:
    sched = BlockingScheduler(
        timezone="UTC",
        job_defaults={"coalesce": True, "max_instances": 1, "misfire_grace_time": 300},
    )
    sched.add_job(job_purge_sessions, "interval", minutes=30, id="purge_sessions")
    return sched


def main() -> None:
    settings = get_settings()
    setup_logging(settings.log_level)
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
