# noon.com Egypt — category discovery

Collects **every** category from noon.com Egypt (locale `ar-eg`) into PostgreSQL
using `curl_cffi`, so the later product-scraping phase never misses a branch.

## How it solves the nesting/branching problem

Every catalog response embeds `facets[code="category"].data` — the **full
nested category tree of every root department** the requested category belongs
to (siblings included). So one call to *any* category under a department yields
that whole department's tree. Discovery is a breadth-first crawl that keeps
harvesting these trees until no `pending` rows remain. De-dup is by `code`.

`count` inside the facet tree is unreliable (0 when scoped), so
`total_products` / `total_pages` come from each category's **own** response
(`nbHits` / `nbPages`). Note: noon caps `nbPages` at **10** regardless of
`nbHits` — accurate product harvesting must happen at **leaf** categories.

## Setup

```bash
pip install -r requirements.txt
# point at your Postgres (default: postgresql+psycopg://postgres:postgres@localhost:5432/noon)
set NOON_DB_URL=postgresql+psycopg://user:pass@host:5432/noon   # Windows
```

## Commands

```bash
python discover_categories.py init           # create tables
python discover_categories.py from-samples   # offline bootstrap from the captured JSON
python discover_categories.py seed-home      # add alias seeds from the home bundle file
python discover_categories.py crawl          # live BFS crawl (resumable)
python discover_categories.py crawl --max-requests 50   # safe trial run
python discover_categories.py stats
python discover_categories.py reset-errors   # requeue failed rows
```

`crawl` is **resumable**: it processes rows where `status='pending'` and stops
when none remain, so you can Ctrl-C and re-run anytime.

## Schema (`categories` table)

| column | meaning |
|---|---|
| `code` | slug/path used in the API URL (unique key) |
| `id_category` / `id_category_parent` | noon's stable tree ids |
| `name` | Arabic category name |
| `url` / `api_url` / `canonical_url` | website URL / catalog API URL / canonical |
| `depth` / `is_leaf` | position in the category tree |
| `total_products` / `total_pages` | `nbHits` / `nbPages` from the category's own response |
| `last_scraped_page` / `last_scraped_product` | reserved for the product phase |
| `status` | `pending` → `fetched` → (`error`) |

## Cookies / bot wall (Camoufox)

noon sits behind Akamai Bot Manager. The client uses **Camoufox** (hardened
Firefox) to clear the JS challenge, then injects the harvested cookies + exact
user-agent into the `curl_cffi` session:

* **at start of every run** (first `warmup()`),
* **whenever blocked** (`403/429/503` or a non-JSON body), and
* **periodically** every `COOKIE_REFRESH_EVERY` requests (default 250; the
  guest token TTL is ~5 min).

If Camoufox is unavailable it falls back to a plain `curl_cffi` homepage GET,
and you can still paste a fresh `cookie:` into `NOON_COOKIE`.

One-time Camoufox setup (already done in this environment):

```bash
pip install "camoufox[geoip]"
python -m camoufox fetch        # downloads the browser binary
set NOON_CAMOUFOX_HEADFUL=1     # optional: watch the browser while debugging
```

## Product scraping

```bash
python scrape_products.py init                       # create product tables
python scrape_products.py scrape --max-requests 20   # safe trial
python scrape_products.py scrape                      # full run (resumable)
python scrape_products.py stats
```

Only categories with `0 < total_products <= 500` are scraped (override with
`NOON_MAX_PRODUCTS`) — noon caps the catalog API at 10 pages (~500 products),
so larger categories can't be fully covered from the listing and are skipped
(their smaller leaf children cover the same products). Progress is saved per
page in `categories.last_scraped_page` / `last_scraped_product`, so the run is
fully resumable; `--rescrape` re-pages from page 1.

### Product tables

| table | purpose |
|---|---|
| `products` | one row per `sku_config`; name, brand, price-independent fields, `specifications` (plp specs), `image_urls`, rating. `description`/`dimensions`/`pdp_scraped_at` reserved for the PDP pass |
| `product_categories` | many-to-many `products` ↔ `categories` (a product can appear in several categories) |
| `product_history` | price/sale/promo snapshot, appended **only when something changed** vs the last snapshot |
| `child_products` | per-variant rows (size/colour) — table exists now, populated by the later PDP pass |

`description`, `dimensions`, and `child_products` are **not** in the catalog
listing — they come from the Product Detail Page API in a later pass (capture
a PDP request as `pdp_request.txt` / `pdp_response.json` to wire it).

## Production: parallel scraping (Celery)

```bash
python supervisor.py run --workers 4              # full parallel run
python supervisor.py run --workers 2 --limit 5    # small trial
python supervisor.py run --workers 4 --no-prime   # cookies already in Redis
```

`supervisor.py` is the only entry point you run — it owns the three rules:

1. **Kill-all on any failure.** Every task error is caught by a Celery
   `task_failure` signal that writes the full traceback to Redis
   (`noon:fatal`). The supervisor polls it (and each worker process); on the
   first failure — or any worker dying unexpectedly — it logs the traceback +
   the crashing worker's last log lines and **hard-kills every worker**
   (Windows `taskkill /F /T`, POSIX `SIGKILL` on the process group), exiting
   non-zero. Tasks do **not** retry (fail-fast by design).
2. **One-time Camoufox.** The supervisor primes cookies **once** into the
   shared Redis store before any worker starts. Workers never launch a
   browser; they all read the same cookie bundle. A forced refresh (block /
   ~5-min token expiry) is single-flighted behind a Redis lock, so at most one
   Camoufox ever runs.
3. **Global rate limit.** A Redis token bucket caps the *combined* request
   rate of all workers at `NOON_MAX_RPS` (default 3/s). Repeated `403/429/503`
   trips `pause_all`, idling every worker for `NOON_BAN_COOLDOWN` seconds.

Task granularity: **one task per category** (pages 1..N internally, resumable
via `last_scraped_page`). Each worker runs `--pool=solo`, so real concurrency
= `--workers` processes (Windows-safe). Logs: `logs/supervisor.log`,
`logs/worker{i}.log`.

Requires the `celery` and `redis` Python packages in the run environment and a
reachable Redis at `NOON_REDIS_URL` (broker/backend/cookies/lock/limiter all
use it). Key env knobs: `NOON_WORKERS`, `NOON_MAX_RPS`, `NOON_COOKIE_TTL`,
`NOON_BAN_COOLDOWN`, `NOON_REDIS_URL`.
