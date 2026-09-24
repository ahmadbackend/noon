"""Idempotent schema migration for the PDP-enrichment phase.

The categories/products tables already exist from earlier phases, so
create_all() won't add new columns. Postgres supports
`ADD COLUMN IF NOT EXISTS`, so this is safe to run repeatedly.

  python migrate.py
"""
from __future__ import annotations

from sqlalchemy import text

from db import engine, init_db

_DDL = [
    "ALTER TABLE products   ADD COLUMN IF NOT EXISTS pdp_specifications JSONB",
    "ALTER TABLE products   ADD COLUMN IF NOT EXISTS variant_group      JSONB",
    "ALTER TABLE products   ADD COLUMN IF NOT EXISTS description        TEXT",
    "ALTER TABLE products   ADD COLUMN IF NOT EXISTS dimensions         JSONB",
    "ALTER TABLE products   ADD COLUMN IF NOT EXISTS pdp_scraped_at     "
    "TIMESTAMPTZ",
    "ALTER TABLE categories ADD COLUMN IF NOT EXISTS pdp_done           "
    "BOOLEAN NOT NULL DEFAULT FALSE",
    "CREATE INDEX IF NOT EXISTS ix_categories_pdp_done "
    "ON categories (pdp_done)",
    "CREATE INDEX IF NOT EXISTS ix_products_pdp_scraped_at "
    "ON products (pdp_scraped_at)",
]


def main() -> int:
    init_db()  # create any brand-new tables (e.g. child_products)
    with engine.begin() as conn:
        for ddl in _DDL:
            conn.execute(text(ddl))
            print("OK:", ddl.split("  ")[0].strip(), "...")
    print("migration complete")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
