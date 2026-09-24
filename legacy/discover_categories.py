"""Discover EVERY noon.com Egypt category and store it in PostgreSQL.

Why this works (the nesting/branching problem):
  Every catalog response embeds `facets[code="category"].data` — the FULL
  nested category tree of every ROOT department the requested category belongs
  to (siblings included). So we never "follow one branch and miss the parent":
  one call to any category under a department yields that whole department's
  tree. Discovery is therefore a breadth-first crawl:

      seed codes -> fetch catalog -> harvest the facet tree
                 -> upsert every node as `pending`
                 -> set the requested category's own totals (`fetched`)
                 -> repeat until no `pending` rows remain.

  De-duplication is by `code` (unique). `count` inside the facet tree is
  unreliable (0 when scoped), so accurate total_products/total_pages come
  only from each category's OWN response (nbHits / nbPages).

Usage:
  python discover_categories.py init                 # create tables
  python discover_categories.py from-samples         # offline bootstrap from local JSON
  python discover_categories.py seed-home            # add seeds from the home bundle file
  python discover_categories.py crawl [--limit N] [--max-requests N]
  python discover_categories.py stats
  python discover_categories.py reset-errors
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
from typing import Any, Iterable, Iterator

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

import config
from db import engine, get_session, init_db
from models import (
    STATUS_ERROR,
    STATUS_FETCHED,
    STATUS_PENDING,
    Category,
)
from noon_client import CatalogClient, api_url, site_url

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s | %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("noon.discover")

# Bootstrap entry points. BFS expands from here; each one only needs to belong
# to a department for that department's whole tree to be harvested.
SEED_CODES: list[str] = [
    "eg-kids-clothing",
    "home-and-kitchen/home-appliances-31235/small-appliances/fryers",
    "fashion",
    "baby-products",
    "toys-and-games",
    "home-and-kitchen",
]


# --------------------------------------------------------------------------- #
# Facet tree parsing
# --------------------------------------------------------------------------- #
def extract_category_facet(data: dict[str, Any]) -> list[dict[str, Any]]:
    for f in data.get("facets") or []:
        if isinstance(f, dict) and f.get("code") == "category":
            return f.get("data") or []
    return []


def flatten_tree(nodes: Iterable[dict[str, Any]], depth: int = 0) -> Iterator[dict[str, Any]]:
    """Yield {id_category, id_category_parent, code, name, depth, is_leaf}."""
    for n in nodes or []:
        children = n.get("children") or []
        code = (n.get("code") or "").strip("/")
        if not code:
            continue
        yield {
            "id_category": n.get("id_category"),
            "id_category_parent": n.get("id_category_parent"),
            "code": code,
            "name": n.get("name"),
            "depth": depth,
            "is_leaf": len(children) == 0,
        }
        yield from flatten_tree(children, depth + 1)


# --------------------------------------------------------------------------- #
# Upserts (PostgreSQL ON CONFLICT)
# --------------------------------------------------------------------------- #
def upsert_tree_nodes(session, nodes: list[dict[str, Any]]) -> int:
    """Insert/refresh tree-metadata for nodes. Never regresses totals/status."""
    if not nodes:
        return 0
    # De-dupe within the batch by code (last wins).
    by_code: dict[str, dict[str, Any]] = {}
    for row in flatten_tree(nodes):
        by_code[row["code"]] = row

    rows = []
    for r in by_code.values():
        rows.append({
            "id_category": r["id_category"],
            "id_category_parent": r["id_category_parent"],
            "code": r["code"],
            "name": r["name"],
            "depth": r["depth"],
            "is_leaf": r["is_leaf"],
            "url": site_url(r["code"]),
            "api_url": api_url(r["code"]),
            "status": STATUS_PENDING,
        })

    stmt = pg_insert(Category).values(rows)
    stmt = stmt.on_conflict_do_update(
        index_elements=[Category.code],
        set_={
            "id_category": stmt.excluded.id_category,
            "id_category_parent": stmt.excluded.id_category_parent,
            "name": stmt.excluded.name,
            "depth": stmt.excluded.depth,
            "is_leaf": stmt.excluded.is_leaf,
            "url": stmt.excluded.url,
            "api_url": stmt.excluded.api_url,
            # status/totals deliberately NOT touched here.
        },
    )
    session.execute(stmt)
    session.commit()
    return len(rows)


def upsert_seed(session, code: str) -> None:
    code = code.strip("/")
    stmt = pg_insert(Category).values(
        code=code,
        url=site_url(code),
        api_url=api_url(code),
        status=STATUS_PENDING,
    ).on_conflict_do_nothing(index_elements=[Category.code])
    session.execute(stmt)
    session.commit()


def set_totals(session, code: str, data: dict[str, Any]) -> None:
    """Record a category's OWN totals from its catalog response."""
    code = code.strip("/")
    canonical = data.get("canonical_url")
    session.execute(
        pg_insert(Category)
        .values(
            code=code,
            url=site_url(code),
            api_url=api_url(code),
            canonical_url=canonical,
            total_products=data.get("nbHits"),
            total_pages=data.get("nbPages"),
            status=STATUS_FETCHED,
        )
        .on_conflict_do_update(
            index_elements=[Category.code],
            set_={
                "canonical_url": canonical,
                "total_products": data.get("nbHits"),
                "total_pages": data.get("nbPages"),
                "status": STATUS_FETCHED,
                "error": None,
            },
        )
    )
    session.commit()


def mark_error(session, code: str, msg: str) -> None:
    code = code.strip("/")
    session.execute(
        pg_insert(Category)
        .values(code=code, url=site_url(code), api_url=api_url(code),
                status=STATUS_ERROR, error=msg[:2000])
        .on_conflict_do_update(
            index_elements=[Category.code],
            set_={"status": STATUS_ERROR, "error": msg[:2000]},
        )
    )
    session.commit()


# --------------------------------------------------------------------------- #
# Commands
# --------------------------------------------------------------------------- #
def cmd_init() -> None:
    init_db()
    log.info("Tables created on %s", engine.url.render_as_string(hide_password=True))


def cmd_from_samples() -> None:
    """Offline bootstrap: ingest the captured JSON files (no network)."""
    init_db()
    with get_session() as s:
        for code in SEED_CODES:
            upsert_seed(s, code)
        total_nodes = 0
        for fname in config.SAMPLE_FILES:
            if not os.path.exists(fname):
                log.warning("sample missing: %s", fname)
                continue
            with open(fname, encoding="utf-8") as fh:
                data = json.load(fh)
            tree = extract_category_facet(data)
            n = upsert_tree_nodes(s, tree)
            total_nodes += n
            # The file itself is one category's own response -> set its totals.
            canon = (data.get("canonical_url") or "").lstrip("/").split("?")[0]
            if canon:
                set_totals(s, canon, data)
            log.info("%s -> %d tree nodes (own: %s, %s products)",
                     fname, n, canon or "?", data.get("nbHits"))
        log.info("from-samples done: ~%d node upserts", total_nodes)
    cmd_stats()


def cmd_seed_home() -> None:
    """Add alias-category seeds parsed from the home bundle RSC file."""
    path = config.HOME_BUNDLE_FILE
    if not os.path.exists(path):
        log.warning("home bundle file not found: %s", path)
        return
    text = open(path, encoding="utf-8").read()
    codes = sorted({
        m for m in re.findall(rf"/{config.LOCALE_PREFIX}/([a-z0-9][a-z0-9\-/]+)", text)
        if not m.endswith(("/", "."))
    })
    init_db()
    with get_session() as s:
        for c in codes:
            upsert_seed(s, c)
    log.info("seed-home: added/kept %d alias seeds from %s", len(codes), path)


def cmd_crawl(limit: int | None, max_requests: int | None) -> None:
    init_db()
    with get_session() as s:
        for code in SEED_CODES:
            upsert_seed(s, code)

    client = CatalogClient()
    done = 0
    try:
        while True:
            with get_session() as s:
                q = (
                    select(Category.code)
                    .where(Category.status == STATUS_PENDING)
                    .order_by(Category.depth.is_(None), Category.depth, Category.id)
                )
                if limit:
                    q = q.limit(limit)
                pending = [row[0] for row in s.execute(q).all()]

            if not pending:
                log.info("no pending categories left - discovery complete")
                break

            log.info("pending batch: %d categories", len(pending))
            for code in pending:
                if max_requests and done >= max_requests:
                    log.info("hit --max-requests=%d, stopping", max_requests)
                    return
                done += 1
                try:
                    data = client.get_catalog(code)
                except Exception as exc:  # noqa: BLE001
                    log.error("[%s] giving up: %s", code, exc)
                    with get_session() as s:
                        mark_error(s, code, str(exc))
                    continue

                with get_session() as s:
                    n = upsert_tree_nodes(s, extract_category_facet(data))
                    set_totals(s, code, data)
                log.info("[%d] %s -> %s products, %s pages (+%d tree nodes)",
                         done, code, data.get("nbHits"), data.get("nbPages"), n)
    finally:
        client.close()
    cmd_stats()


def cmd_stats() -> None:
    with get_session() as s:
        total = s.scalar(select(func.count()).select_from(Category)) or 0
        by_status = dict(
            s.execute(
                select(Category.status, func.count()).group_by(Category.status)
            ).all()
        )
        leaves = s.scalar(
            select(func.count()).select_from(Category).where(Category.is_leaf.is_(True))
        ) or 0
        products = s.scalar(select(func.sum(Category.total_products))) or 0
    log.info("categories=%d  by_status=%s  leaves=%d  sum(total_products on leaves≈)=%s",
             total, by_status, leaves, products)


def cmd_reset_errors() -> None:
    with get_session() as s:
        s.query(Category).filter(Category.status == STATUS_ERROR).update(
            {Category.status: STATUS_PENDING, Category.error: None}
        )
        s.commit()
    log.info("error rows reset to pending")


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(description="noon.com Egypt category discovery")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init")
    sub.add_parser("from-samples")
    sub.add_parser("seed-home")
    sub.add_parser("stats")
    sub.add_parser("reset-errors")
    c = sub.add_parser("crawl")
    c.add_argument("--limit", type=int, default=None,
                   help="max pending rows pulled per batch")
    c.add_argument("--max-requests", type=int, default=None,
                   help="stop after N network requests (safety cap)")
    args = p.parse_args(argv)

    match args.cmd:
        case "init":
            cmd_init()
        case "from-samples":
            cmd_from_samples()
        case "seed-home":
            cmd_seed_home()
        case "crawl":
            cmd_crawl(args.limit, args.max_requests)
        case "stats":
            cmd_stats()
        case "reset-errors":
            cmd_reset_errors()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
