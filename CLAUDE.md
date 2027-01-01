# CLAUDE.md

This file gives Claude Code (claude.ai/code) guidance for working with the code in this repository.

## What this is

This is Fragrant Souq's **Competitor Table** service, the **PRODUCTION** copy. It has its own GitHub repo (`competitor_table`) and Render site (`competitor-table.onrender.com`). It uses the database `french_fragrance_db` and the **LIVE** Shopify store.

It is a Flask app, started on Render by gunicorn. It:
- downloads competitor perfume shops (UAE, prices in AED) into Postgres,
- matches them to our products,
- works out the least competitor price and a suggested price,
- pushes prices and stock to Shopify.

The UI is server-rendered HTML built inside Python, mostly in `competitors_page.py`. There is no build step, no test suite and no linter.

**Changes here reach real customers.** The owner is not a developer, so explain each step in plain English. Ask for the owner's OK before anything that writes to the database, Render, GitHub or Shopify.

A separate **test copy** lives in `../Competitor table updation - test` (repo `competitor_table_test`, database `french_fragrance_test`, Shopify dev store). The two repos do **not** share git history and have drifted apart, so move changes between them file by file. Never copy whole files across blindly.

**Production-only files:** keep these, and don't overwrite them from test.
- `mcp_server.py`: the claude.ai connector. Its change tools change the LIVE store.
- `copy_to_test.py`
- `runtime.txt`
- `salla_check.py`

## Commands

```bash
pip install -r requirements.txt              # flask, requests, gunicorn, psycopg2-binary, curl_cffi
python app.py                                # local run on $PORT (default 5000); needs FF_DATABASE_URL etc.
python suggested_price.py                    # self-test of the suggested-price rule (the only built-in test)
python sql.py "SELECT ... FROM competitor_table WHERE sku = 'X'"   # one-off SQL; reads FF_DATABASE_URL from daily_update.bat
python daily_update.py --test                # RUN 1 dry run (PC only, prints, saves nothing)
```

Shop jobs are started from the browser: `/<shop>/test?secret=RUN_SECRET`, then `/<shop>/run?secret=...`, then `/competitor/match-<prefix>?secret=...`. Progress is at `/<shop>/status`.

Schedules:
- **RUN 1** runs on the owner's PC: Windows Task Scheduler runs `daily_update.bat` at 11:30 India time, Mon–Fri.
- **RUN 2** runs inside the website every day at `RUN2_TIME` (07:00 India time).

Quiet time for database work: weekdays 14:00–20:00 India time. Check the run status first.

## Architecture (short)

**`app.py` is the hub.** It's split into numbered `SECTION n` comments, with the file map at the top. It holds:
- matching (`match_one`),
- the `SHOPS` registry,
- the price SQL (`LEAST_SQL`, `SUGGEST_SQL`),
- background workers behind one `run_lock`,
- most routes.

Every other page or job is its own module with a Flask `Blueprint`, registered in SECTION 1.

**Pricing rule:** cheapest in-stock competitor price minus X% (`discount_rate.py`), rounded, then clamped to LOP/MOP (`price_limits.py`). The same rule lives in three places, so change all three together:
- `suggested_price.py`
- `SUGGEST_SQL` in `app.py`
- the Postgres triggers in `db_triggers.py`

**Run log:** `job_log.py` writes one row per run into `ops.job_runs` (design v2): RUN 1 (`run1_pc`), RUN 2 (`run2_shop`), match / price runs (`_ct_worker`) and automatic prices (`auto_price`). A row still `running` long after it started = the run stopped without finishing. Saving the log never stops a job.

**Airtable:** off by default (`AIRTABLE` env, `in_airtable()`). Our product list is the `item_master` table, and prices, barcodes and stock go straight to Shopify.

## Database v2 (brought from test, started 3 Dec 2026)

This is the design "FragrantSouq Platform Database v2 — Design" (25 Nov 2026) and `fragrantsouq_schema_v2.sql`. Only do what those files say, and ask before adding anything else.

New tables are built **next to** the old ones, in 8 schemas: `ops`, `core`, `competitor`, `pricing`, `sales`, `crm`, `purchasing`, `extractor`.
- `db_v2/NNN_*.sql` are numbered migrations. Each runs once, tracked in `public.newdb_migrations`. Never edit one that has already run; add a new file instead.
- `newdb.py` applies them and copies data.
- Finished reports go into `public.newdb_reports`. A dry run also writes its report there.

**Switches in Render → Environment** (on production, everything is OFF until these are set):

| Setting | What it does |
|---|---|
| `NEWDB_PRODUCTION=on` | Allows the `/newdb…` steps, the 15-minute copy and the copies on Save (`newdb.production_locked()`) |
| `NEWDB_PAGE_PRICES=on` | The Competitor table page reads new prices (view `pricing.competitor_table`). Set only after the step 5 comparison was checked |
| `NEWDB_BUNDLES=on` | The Bundles page, and the connector's list_bundles, use `sales.bundles` (`bundle.use_new`) |
| `NEWDB_SYNC=off` | Stops the 15-minute copy |
| `NEWDB_AUTO_PRICE=on` | Automatic prices the design way: compare the suggested price (`pricing.v_suggested_price`) with our real UAE price and record every change in `pricing.price_decisions` (SECTION 15b of `app.py`). Check `/auto-price/test?secret=...` first, which only reads |

**Steps.** Each has `/test` (does everything, then rolls back) and `/run`, plus `?secret=RUN_SECRET`:

| Step | Link | What it copies |
|---|---|---|
| 1–2 | `/newdb` | Schemas + reference data |
| 2b | `/newdb-cost` | Airtable Cost (read only) |
| 3 | `/newdb-shops?shops=...` | Shop lists → `competitor.listings` |
| 4 | `/newdb-matches` | Links → `competitor.matches` |
| 5 | `/newdb-compare/run` | Comparison only, read only |
| 6 | `/newdb-bundles` | Bundles → `sales.bundles` |
| 6 | `/newdb-items` | Item Master → core tables |
| 6c | `/newdb-extractor` | Old Perfume Photo Extractor app's database (env `EXTRACTOR_OLD_DATABASE_URL`, read only) → `extractor.*` (once only) |
| Roles | `/newdb-users` | Logins `app_users` → `ops.users` (old table kept as `app_users_old`), role ticks |

Status for all steps: `/newdb/status`.

**After `/newdb-items/run`:**
- `item_master` is a **VIEW** on the core tables. Its INSTEAD OF trigger `item_master_write` sends every write to the core tables.
- The old table is kept as `item_master_old`.
- Never ALTER or INDEX `item_master` from then on. `item_master.create_table()` and `newdb.item_master_moved()` guard this.
- Airtable → Item Master loading is off.

Update price, automatic brands, the Shopify push and the triggers still use `public.competitor_table`.

**Two histories (2026-12-09):** `/history` (`audit.py`, `ops.audit_log`) keeps changes made by people. Automatic pricing the v2 way keeps its own record in `pricing.price_decisions`, shown at `/price-history` (`price_history.py`). Trigger C (least / suggested price moves into `ops.audit_log`) is no longer installed, at the owner's choice.

**Role management (from test, 2026-12-14):** each role's ticked permissions (`ops.role_permissions`, page Settings → Role management = `roles.py`) control every page and button. Code checks `auth.can("items.edit")` (pages: `{% if can('...') %}`, page/job links: `auth.PATH_PERMISSIONS`); `auth.is_admin()` means `users.manage`. Before `/newdb-users/run`: admin = everything, user = `competitor.view` only (Update price is admin-only since 2026-12-08). Logins moved on production 2026-12-14. Since 2027-01-01 every menu page has its own permission (`shops.view`, `brandstore.view`, `settings.view/pricing/automate/orders`, `runs.view`, `history.view`, `brands.*`, `orders.*`, `customers.*`, `whatsapp.view`, `extractor.view/create/edit/delete`); the old `crm.view/create/edit/delete` and `extractor.use` are `auth.RETIRED` (kept in the database, never checked). A new page needs a line in `auth.PATH_PERMISSIONS`, `SPLIT_PERMISSIONS`, `ALL_PERMISSIONS` and `roles.py`, and its connector tool in `mcp_tools.py` / `TOOL_PERMISSION`. The Update price button stays admin-only here (on the test site it follows `pricing.update`). The connector (`mcp_server.py`) acts as user `claude`, which must keep the role Admin.

**Photo extractor (from test, 2026-12-14):** the old separate "Perfume Photo Extractor" app now lives in `extractor.py` (`/extractor/...`, screens in `extractor_templates/extractor/`, phone app `/extractor/m/`), only for roles with `extractor.use`. Claude vision reads shelf photos (env `ANTHROPIC_API_KEY`), photos go to Cloudinary folder `perfume_extractor` (env `CLOUDINARY_CLOUD_NAME` / `_API_KEY` / `_API_SECRET`). Saves to `extractor.batches` / `items` / `corrections` + physical shops in `competitor.shops` (code `ph_...`); saved items are linked to `core.products` by brand + name + size + concentration (`find_match`). Generate SKU goes through `item_create` (Brand SKU counter, `item_master` view).

**Don't run `copy_to_test.py` after the v2 move.** It only knows the old `public` tables.

## Environment variables

- Database and site: `FF_DATABASE_URL`, `RUN_SECRET`, `SECRET_KEY`, `TEST_SITE`
- Shopify: `SHOPIFY_SHOP`, `SHOPIFY_API_TOKEN` (or `SHOPIFY_CLIENT_ID` / `SHOPIFY_CLIENT_SECRET`), `SHOPIFY_API_VERSION`
- Airtable: `AIRTABLE`, `AIRTABLE_TOKEN`
- Schedules: `RUN2_SCHEDULER`, `BR_QUICK_CHECK`
- Matching: `MATCH_THRESHOLD`, `SUGGESTIONS`
- Other: `RESET_ADMIN`, `OUR_SITE`
- Database v2 switches: see the table above

`daily_update.bat` (gitignored) holds the production database URL. Never commit it or `.env`, and never print the password.

## Code conventions

- Comments and docstrings use plain English for a non-developer owner.
- When behaviour changes because the owner asked, add a dated comment quoting the request, e.g. `# 2026-12-03 (user: "..."): ...`.
- Long jobs run in background threads with a status dict polled by `/status` routes.
- Postgres access is raw `psycopg2`.
