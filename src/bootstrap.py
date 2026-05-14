"""Apply migrations and seed once at container start.

Only depends on DATABASE_URL so the init service can run before the rest of
the env is set (e.g. on first boot before GEMINI_API_KEY is filled in).
"""
import logging
import os
import pathlib

import psycopg

from .config import setup_logging

log = logging.getLogger(__name__)
ROOT = pathlib.Path(__file__).resolve().parent.parent


def main() -> None:
    setup_logging(os.environ.get("LOG_LEVEL", "INFO"))
    database_url = os.environ.get("DATABASE_URL")
    if not database_url:
        raise RuntimeError("DATABASE_URL not set")

    with psycopg.connect(database_url, autocommit=True) as c:
        for path in sorted((ROOT / "migrations").glob("*.sql")):
            log.info("apply migration %s", path.name)
            c.execute(path.read_text(encoding="utf-8"))

        seed = ROOT / "seed" / "seed.sql"
        if seed.exists():
            log.info("apply seed %s", seed.name)
            c.execute(seed.read_text(encoding="utf-8"))


if __name__ == "__main__":
    main()
