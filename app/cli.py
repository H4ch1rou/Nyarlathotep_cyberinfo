"""CLI de administración: python -m app.cli <comando>."""

import argparse
import getpass
import sys

from sqlalchemy import select

from app.db import SessionLocal
from app.log import get_logger, setup_logging
from app.models import User
from app.security.passwords import hash_password, validate_password_strength
from app.settings import get_settings

log = get_logger("cli")


def _read_password(from_stdin: bool) -> str:
    if from_stdin:
        return sys.stdin.readline().rstrip("\n")
    first = getpass.getpass("Contraseña: ")
    second = getpass.getpass("Repite la contraseña: ")
    if first != second:
        sys.exit("Las contraseñas no coinciden.")
    return first


def cmd_create_admin(args: argparse.Namespace) -> None:
    email = args.email.strip().lower()
    password = _read_password(args.password_stdin)
    if err := validate_password_strength(password):
        sys.exit(err)
    with SessionLocal() as db:
        if db.scalar(select(User).where(User.email == email)):
            sys.exit(f"Ya existe un usuario con email {email}.")
        db.add(
            User(
                email=email,
                name=args.name,
                password_hash=hash_password(password),
                role="admin",
                is_active=True,
            )
        )
        db.commit()
    print(f"Administrador {email} creado.")


def cmd_sync_sources(_args: argparse.Namespace) -> None:
    from app.ingest.sources import sync_sources

    with SessionLocal() as db:
        result = sync_sources(db)
    print(result)


def cmd_ingest_now(args: argparse.Namespace) -> None:
    from app.ingest.pipeline import run_ingest

    summary = run_ingest(only=args.source or None)
    for row in summary.per_source:
        print(f"{row.source_id:28} {row.status:13} nuevos={row.new_items:<4} {row.error or ''}")
    print(f"KEV: {summary.kev}")


def cmd_reclassify(args: argparse.Namespace) -> None:
    from app.ingest.pipeline import reclassify_all, recluster_all

    with SessionLocal() as db:
        n = reclassify_all(db)
        print(f"{n} artículos reclasificados.")
        if args.recluster:
            print(f"{recluster_all(db)} artículos agrupados en clusters.")


def cmd_ransomware_now(_args: argparse.Namespace) -> None:
    from app.ransomware.ingest import run_ransomware_ingest

    print(f"ransomware.live: {run_ransomware_ingest(force=True)}")


def cmd_ransomware_backfill(args: argparse.Namespace) -> None:
    from app.ransomware.ingest import backfill

    print(f"Carga histórica de {args.months} mes(es); ~1 min entre llamadas (rate limit).")
    for month, result in backfill(args.months):
        print(f"{month}: {result}")


def cmd_check_feeds(_args: argparse.Namespace) -> None:
    from app.ingest.check import check_all

    check_all()


def main(argv: list[str] | None = None) -> None:
    setup_logging(get_settings().log_level)
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("create-admin", help="Crea el primer usuario administrador")
    p.add_argument("--email", required=True)
    p.add_argument("--name", default="Administrador")
    p.add_argument(
        "--password-stdin", action="store_true", help="Lee la contraseña desde stdin (scripts)"
    )
    p.set_defaults(func=cmd_create_admin)

    sub.add_parser("sync-sources", help="Sincroniza config/sources.yaml con la BD").set_defaults(
        func=cmd_sync_sources
    )

    p = sub.add_parser("ingest-now", help="Ejecuta una ingesta completa ahora")
    p.add_argument("--source", action="append", help="Limitar a una fuente (repetible)")
    p.set_defaults(func=cmd_ingest_now)

    p = sub.add_parser("reclassify", help="Reclasifica todos los artículos (tras editar rules)")
    p.add_argument("--recluster", action="store_true", help="Rehace también la deduplicación")
    p.set_defaults(func=cmd_reclassify)
    sub.add_parser(
        "ransomware-now", help="Consulta ransomware.live ahora (ignora el intervalo)"
    ).set_defaults(func=cmd_ransomware_now)
    p = sub.add_parser("ransomware-backfill", help="Carga víctimas de meses anteriores")
    p.add_argument("--months", type=int, default=3, choices=range(1, 25), metavar="1-24")
    p.set_defaults(func=cmd_ransomware_backfill)

    sub.add_parser("check-feeds", help="Verifica en vivo cada feed configurado").set_defaults(
        func=cmd_check_feeds
    )

    args = parser.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
