"""Apply db/migrations/*.sql once each, in name order, on startup.

init.sql is the baseline (run by the Postgres container on first start).
Each migration runs in its own transaction and is recorded in schema_migrations.
"""

import logging
from pathlib import Path

from sqlalchemy import text

from app.database import engine

log = logging.getLogger(__name__)

MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "db" / "migrations"


async def apply_migrations() -> list[str]:
    applied: list[str] = []
    async with engine.begin() as conn:
        await conn.execute(text(
            "CREATE TABLE IF NOT EXISTS schema_migrations ("
            " filename VARCHAR(255) PRIMARY KEY,"
            " applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW())"
        ))
        # Only one app process may migrate at a time.
        await conn.execute(text("SELECT pg_advisory_xact_lock(424242)"))
        done = {r[0] for r in await conn.execute(text("SELECT filename FROM schema_migrations"))}

        for path in sorted(MIGRATIONS_DIR.glob("*.sql")):
            if path.name in done:
                continue
            log.info("Applying migration %s", path.name)
            # asyncpg runs a multi-statement script through the raw driver connection.
            raw = await conn.get_raw_connection()
            await raw.driver_connection.execute(path.read_text(encoding="utf-8"))
            await conn.execute(
                text("INSERT INTO schema_migrations (filename) VALUES (:f)"), {"f": path.name}
            )
            applied.append(path.name)
    return applied
