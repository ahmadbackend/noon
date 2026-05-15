"""One-off diagnostics for the categories table."""
from sqlalchemy import func, select, text
from db import get_session
from models import Category

with get_session() as s:
    total = s.scalar(select(func.count()).select_from(Category))
    null_id = s.scalar(select(func.count()).select_from(Category)
                       .where(Category.id_category.is_(None)))
    distinct_id = s.scalar(select(func.count(func.distinct(Category.id_category)))
                           .where(Category.id_category.is_not(None)))
    print(f"total rows............ {total}")
    print(f"id_category IS NULL... {null_id}  (alias/seed rows)")
    print(f"distinct id_category.. {distinct_id}  (real categories)")

    print("\n-- by status --")
    for st, c in s.execute(select(Category.status, func.count())
                           .group_by(Category.status)).all():
        print(f"  {st:10} {c}")

    print("\n-- by depth --")
    for d, c in s.execute(select(Category.depth, func.count())
                          .group_by(Category.depth)
                          .order_by(Category.depth)).all():
        print(f"  depth {str(d):>4}: {c}")

    print("\n-- same id_category under MULTIPLE codes (path explosion?) --")
    dup = s.execute(text(
        "SELECT id_category, count(*) n, min(code), max(code) "
        "FROM categories WHERE id_category IS NOT NULL "
        "GROUP BY id_category HAVING count(*) > 1 ORDER BY n DESC LIMIT 8"
    )).all()
    print(f"  id_category values with >1 code row: "
          f"{s.scalar(text('SELECT count(*) FROM (SELECT 1 FROM categories WHERE id_category IS NOT NULL GROUP BY id_category HAVING count(*)>1) q'))}")
    for r in dup:
        print(f"  id={r[0]} appears {r[1]}x  e.g. {r[2][:60]!r} .. {r[3][:60]!r}")

    print("\n-- longest / suspicious codes --")
    for r in s.execute(text(
        "SELECT code, char_length(code) L, id_category FROM categories "
        "ORDER BY L DESC LIMIT 6")).all():
        print(f"  len={r[1]} id={r[2]} {r[0][:120]!r}")

    print("\n-- code segment-depth distribution (slashes in code) --")
    for r in s.execute(text(
        "SELECT (length(code)-length(replace(code,'/',''))) seg, count(*) "
        "FROM categories GROUP BY seg ORDER BY seg")).all():
        print(f"  {r[0]} slashes: {r[1]}")
