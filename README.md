# pricepulse — price-monitoring demo platform

A Django admin-driven price-monitoring product built on top of a working
noon.com Egypt scraper. Everything is operated from the Django admin (single
admin role): launch/schedule crawls, mark categories to monitor, and get an
email when a watched product's price drops.

Crawling is **plug-and-play**: noon.com is the first implementation, but a
new site is added as its own `crawlers/<slug>/` package implementing one
interface — no changes to the core admin, models, or job orchestration.

## Quickstart (Docker Compose)

```bash
docker compose up -d --build
docker compose exec web python manage.py migrate
docker compose exec web python manage.py createsuperuser
```

Open http://localhost:8000/admin/.

This brings up Postgres, Redis, the Django app, a Celery worker, and Celery
beat (for scheduled crawls). See `.env` for every knob (DB, Redis, SMTP,
Oxylabs proxy, Camoufox).

### One-off: bring in the data already collected by the original scraper

If you have data in the legacy `noon` Postgres database (the standalone
pipeline this was built from — see `legacy/README.md`), copy it into the new
schema once:

```bash
python manage.py migrate_legacy_data
```

Run this **locally** (not via `docker compose exec`), pointed at
`LEGACY_DATABASE_URL` in `.env` (defaults to `localhost:5432/noon`) — that's
where the original scraper's data already lives. It copies categories,
products, category links, price history, and child products, preserving row
counts exactly (verified: 2,255 / 106,082 / 122,201 / 108,506 / 0 on this
project's data).

## Using the admin

Everything below is a normal Django admin workflow — no separate frontend.

- **Launch a full crawl**: Catalog → Stores → select `noon` → action
  *"Launch full crawl"*. This chains discover → scrape listings → enrich
  product details (PDP) as three `CrawlJob`s; each phase only starts once the
  previous one has actually finished. This is a real, long-running crawl —
  expect it to take a while across ~2,000+ categories.
- **Launch a smaller/targeted crawl**: Jobs → Crawl jobs → *Add*. Pick a
  store, phase (discover / scrape listings / enrich details), and scope
  (all eligible / monitored only / hand-picked categories). Saving the job
  dispatches it to Celery immediately; the change page's inline table shows
  per-category progress as it runs.
- **Mark categories to monitor**: Catalog → Categories → select rows →
  action *"Mark selected categories as monitored"* (or tick the checkbox
  inline and save). A scheduled `scope=monitored` crawl only re-checks these.
- **Price-drop alerts**: Alerts → Price alerts → *Add* (pick a product,
  percent-or-absolute threshold, notify email) — or select products under
  Catalog → Products → action *"Create a price alert"* for a quick 5%-drop
  default you can then edit. An email fires the first time a product's price
  drops by at least the threshold versus its last-known ("baseline") price;
  the baseline resets after each trigger so it doesn't re-fire on every
  snapshot at the same lower price.
- **Schedule a recurring crawl**: Periodic Tasks (django-celery-beat, listed
  in the admin) → *Add*. Task = `jobs.launch_crawl_job`, Keyword Arguments
  (JSON) = e.g. `{"store_slug": "noon", "phase": "listing", "scope":
  "monitored"}`, and a crontab/interval schedule. A `scope=monitored` job
  defaults to re-scraping every page each run (so it actually catches price
  changes); `scope=full`/`selected` default to skipping categories already
  fully paged (bulk one-time collection behavior) unless you also pass
  `"rescrape": true`.

## Email (SMTP)

Alerts use Django's `send_mail`. Leave `EMAIL_HOST` blank in `.env` to use
the console backend (alerts print to the `worker` container's log) — useful
for demoing before you have real SMTP creds. Fill in `EMAIL_HOST` /
`EMAIL_PORT` / `EMAIL_HOST_USER` / `EMAIL_HOST_PASSWORD` /
`EMAIL_USE_TLS` / `DEFAULT_FROM_EMAIL` for real delivery (a Gmail address +
an "app password" works, as does Mailtrap/SendGrid/etc.).

## Adding a second site (plug-and-play crawlers)

1. Create `crawlers/<slug>/` as a Django app implementing `crawlers.base.BaseCrawler`
   (`seed_categories`, `discover_category`, `fetch_category_page`,
   `fetch_product_detail` — see `crawlers/noon/crawler.py` for the reference
   implementation).
2. Register it: in the new app's `AppConfig.ready()`, call
   `crawlers.registry.register_crawler(YourCrawler)`.
3. Add `"crawlers.<slug>"` to `INSTALLED_APPS`.
4. Create a `catalog.Store` row with `crawler_slug="<slug>"` from the admin.

Nothing else changes — `jobs/tasks.py` and the admin only ever talk to a
store through the `BaseCrawler` interface.

## Architecture notes

- **catalog/** — generic domain models (Store, Category, Product,
  PriceSnapshot, ChildProduct). Site-specific richness lives in JSONB
  catch-all fields, not new columns.
- **jobs/** — `CrawlJob`/`CrawlJobCategory` orchestration. Each phase is one
  Celery task that walks its eligible categories **sequentially**, catching
  per-category errors so one bad category doesn't abort the whole job (this
  replaces the original standalone pipeline's "any failure kills every
  worker" supervisor model).
- **alerts/** — `PriceAlert` + the email-on-drop evaluation, invoked right
  after a changed price snapshot is persisted.
- **crawlers/** — the plug-and-play contract + the noon.com implementation
  (ported from the original scraper's `noon_client.py`/`cookie_provider.py`/
  parsing code, now namespaced by store slug instead of hardcoded to noon so
  a second site's crawl doesn't share cookies/rate-limits with the first).

## Known caveats

- **Oxylabs proxy**: as of this rewrite, the configured Oxylabs credentials
  in `.env` return `407 Proxy Authentication Required` on every request —
  this is an account/credentials issue with the third-party proxy, not the
  crawler (confirmed by testing the proxy directly, outside this app, with
  the same result). Without a proxy the crawler still works (verified live
  against noon.com) but is more exposed to IP-based blocking; fix the
  Oxylabs credentials before relying on it for a long unattended crawl.
- **Camoufox inside Docker**: the `Dockerfile` installs a best-effort set of
  headless-Firefox system libraries for Camoufox (the Akamai-cookie
  harvester). If it fails to launch inside the `worker` container, the
  crawler automatically falls back to a plain HTTP warm-up (higher ban
  risk) rather than failing outright — check the worker logs if crawls start
  getting blocked.

## Legacy pipeline

The original standalone scraper (SQLAlchemy + a custom Celery supervisor
with a hard kill-switch, run via `python discover_categories.py` /
`scrape_products.py` / `supervisor.py`) is archived, unmodified, under
`legacy/` — see `legacy/README.md`. It's kept only as a frozen reference; the
crawling logic it contains has been ported into `crawlers/noon/`.
