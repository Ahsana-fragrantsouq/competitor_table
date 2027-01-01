"""
Competitor Table service (Render: https://competitor-table.onrender.com)
=======================================================================
What this app does
  Compares Fragrant Souq products (Airtable "French Inventories") with competitor websites
  (Samawa now, French Fragrance / V Perfumes later) and saves the result in Postgres.

Files in this project
  app.py              -> this file: matching logic + all "run" URLs
  samawa_catalog.py   -> downloads the whole Samawa website (products.json) into Postgres table samawa_catalog
  ff_catalog_page.py  -> simple table page for French Fragrance products (Postgres french_fragrance_catalog)
  competitors_page.py -> the dark tabbed page /competitors (Competitor table | Samawa | French Fragrance | Branded Perfume)
                         + the Settings pages (Automate, User management)
  discount_rate.py    -> Settings -> Auto discount rate: the page box, saving the rate, get_discount_rate()
  price_limits.py     -> LOP / MOP: lowest / highest allowed suggested price (columns, card boxes, Save)
  suggested_price.py  -> THE suggested price rule as plain functions: cheapest - X%, then <= LOP -> LOP, >= MOP -> MOP
  skip_auto.py        -> 'Skip automatic price' checkbox per product: never changed automatically in Airtable
  link_edit.py        -> 'Edit link' (admins only): set / remove a competitor link on a product card
  new_link.py         -> 'Add new link' (admins only): competitor link read + saved in that shop's list + linked
  barcode_edit.py     -> 'Edit' barcode (admins only): our barcode -> Airtable French Inventories 'Barcode' + competitor_table
  item_master.py      -> Item Master page: every French Inventories field copied into table item_master
  description_gen.py  -> 'Create product description' (admins, Item Master): item_master notes -> AI API -> item_master (no Airtable)
  shopify_create.py   -> 'Create in website' (admins, Item Master, only with a description): item_master -> Shopify directly (no Airtable)
  run_history.py      -> Run history of those 2 buttons (every click + steps, input / output) -> /item-master/history
  item_create.py      -> Item Master -> Create a new item: form (no prices) -> new product in item_master (no Airtable)
  brand_sku.py        -> SKU Prefix + Next SKU number per brand (copied from Airtable brands) -> Settings -> Automate
  safe_output.py      -> print / log lines written without a buffer lock (a stuck stdout gave error 500 on every page)
  db_triggers.py      -> Postgres triggers: list price / stock change -> competitor_table -> least + suggested price
  price_triggers.py   -> WHEN one product is recalculated: TRIGGER 1 competitor price / stock changed,
                         TRIGGER 2 admin saved LOP / MOP (recalc_product() = the calculation for one product)
  daily_update.py     -> RUN 1 on the PC (French Fragrance / Branded Perfume / Essenzi) + RUN 2 inside this website
  branded_perfume.py  -> copies French Fragrance products and reads the same pages on brandedperfume.com
  essenzi.py          -> same for essenzi.com (table essenzi_catalog); page reading = es_scraper.py on the PC
  vperfumes.py        -> downloads the vperfumes.com UAE Perfumes category into vperfumes_catalog
  alinjaz.py          -> downloads alinjazperfumes.com (WooCommerce product list) into alinjaz_catalog
  ounass.py           -> downloads ounass.ae women + men fragrance pages into ounass_catalog
  amberiya.py         -> downloads amberiya.ae (Shopify products.json) into amberiya_catalog
  nichegallerie.py    -> downloads nichegallerie.com (WooCommerce product list) into nichegallerie_catalog
  perfumedubai.py     -> downloads perfumedubai.com PERFUMES only (Shopify collection) into perfumedubai_catalog
  mhgboutique.py      -> downloads mhgboutique.com PERFUMES only (Shopify, product type) into mhgboutique_catalog
  emiratespride.py    -> downloads emiratespride.com/ae PERFUMES only (Shopify) into emiratespride_catalog (menu Brands)
  anfasic.py          -> downloads anfasic.ae PERFUMES only (Shopify) into anfasic_catalog (menu Brands)
  khaltat.py          -> downloads khaltat.com PERFUMES only (Shopify) into khaltat_catalog (menu Brands Store)
  oudelite.py         -> downloads ae.oudelite.com PERFUMES only (Shopify) into oudelite_catalog (menu Brands Store)
  brandsperfume.py    -> downloads brandsperfume.com PERFUMES only (Shopify) into brandsperfume_catalog (prefix br)
  abdulsamad.py       -> ae.abdulsamadalqurashi.com perfumes + gift sets into abdulsamad_catalog (prefix aq, Brands Store)
  arabianoud.py       -> ae.arabianoud.com perfumes + gift sets into arabianoud_catalog (prefix ao, Brands Store)
  aljazeera.py        -> uae.aljazeeraperfumes.com perfumes + gift sets into aljazeera_catalog (prefix jz, Brands Store)
  ajmal.py            -> en-ae.ajmal.com perfumes + gift sets into ajmal_catalog (prefix jm, Brands Store)
  alharamain.py       -> shop.alharamainperfumes.com/uae perfumes + gift sets into alharamain_catalog (prefix ah, Brands Store)
  reefperfumes.py     -> ae.reefperfumes.com perfumes + gift sets into reefperfumes_catalog (prefix rf, Brands Store)
  price_check.py      -> DAILY: re-checks price + stock at the EXISTING competitor links of 50 products
                         (Render Cron Job "python price_check.py"; never changes our price or Airtable)

Normal order to run things (open these URLs in the browser)
  1. /samawa-catalog/run?secret=XXX        download Samawa website into Postgres (samawa_catalog)
  2. /competitor/load-fi?secret=XXX        copy ALL French Inventories products into Postgres (competitor_table)
  3. /competitor/match-samawa?secret=XXX   find each product on Samawa -> link, price, stock, suggestion
  4. /competitor/match-ff?secret=XXX       same for French Fragrance (uses french_fragrance_catalog)
  5. /competitor/update-least?secret=XXX   Branded Perfume + Essenzi prices (via FF match) + least price
  6. /competitor/match-vp?secret=XXX       find each product on V Perfumes (vperfumes_catalog, barcode first)
  7. /competitor/load-our-links?secret=XXX our own product page on fragrantsouq.com for each product (by SKU)
  8. /alinjaz/run?secret=XXX then /competitor/match-aj?secret=XXX   Al Injaz Perfumes
  9. /ounass/run?secret=XXX  then /competitor/match-on?secret=XXX   Ounass
 10. /amberiya/run?secret=XXX then /competitor/match-am?secret=XXX  Amberiya
 11. /nichegallerie/run?secret=XXX then /competitor/match-ng?secret=XXX  Niche Gallerie
 12. /perfumedubai/run?secret=XXX then /competitor/match-pd?secret=XXX  Perfume Dubai (test first: /perfumedubai/test)
 13. /mhgboutique/run?secret=XXX then /competitor/match-mh?secret=XXX  MHG Boutique (test first: /mhgboutique/test)
 14. /emiratespride/run?secret=XXX then /competitor/match-ep?secret=XXX  Emirates Pride (test first: /emiratespride/test)
 15. /anfasic/run?secret=XXX then /competitor/match-an?secret=XXX  Anfasic (test first: /anfasic/test)
 16. /khaltat/run?secret=XXX then /competitor/match-kh?secret=XXX  Khaltat (test first: /khaltat/test)
 17. /oudelite/run?secret=XXX then /competitor/match-oe?secret=XXX  Oud Elite (test first: /oudelite/test)
 18. /brandsperfume/run?secret=XXX then /competitor/match-br?secret=XXX  Brands Perfume (test first: /brandsperfume/test)
 19. /abdulsamad/run?secret=XXX then /competitor/match-aq?secret=XXX  Abdul Samad Al Qurashi (test first: /abdulsamad/test)
 20. /arabianoud/run?secret=XXX then /competitor/match-ao?secret=XXX  Arabian Oud (test first: /arabianoud/test)
 21. /aljazeera/run?secret=XXX then /competitor/match-jz?secret=XXX  Al Jazeera Perfumes (test first: /aljazeera/test)
 22. /ajmal/run?secret=XXX then /competitor/match-jm?secret=XXX  Ajmal (test first: /ajmal/test)
 23. /alharamain/run?secret=XXX then /competitor/match-ah?secret=XXX  Al Haramain (test first: /alharamain/test)
 24. /reefperfumes/run?secret=XXX then /competitor/match-rf?secret=XXX  Reef Perfumes (test first: /reefperfumes/test)
     (least price is also recalculated automatically at the end of steps 2, 3 and 4)
  Progress: step 1 -> /samawa-catalog/status | steps 2, 3, 4 -> /samawa/status | Result -> /competitors

Old URL still here (reads Airtable, matches, but saves NOTHING - only writes logs)
  /samawa/run?secret=XXX

FILE MAP of app.py (search "SECTION <number>" to jump there)
  SECTION 1   imports + blueprints            SECTION 9   load our products (load-fi)
  SECTION 2   RUN 2 scheduler                 SECTION 10  match to each competitor shop
  SECTION 3   config                          SECTION 11  PRICES: least + suggested price (LEAST_SQL, SUGGEST_SQL)
  SECTION 4   text helpers                    SECTION 12  background workers
  SECTION 5   old Samawa reader               SECTION 13  URLs (routes) + discount recalculation hook
  SECTION 6   Airtable                        SECTION 14  suggestion OK / Not OK, one product's least price
  SECTION 7   matching (match_one)            SECTION 15  Automate (automatic brands -> Airtable)
  SECTION 8   competitor table columns        SECTION 16  our product pages + remaining routes (+ LOP / MOP link)

Environment variables (Render -> Environment)
  AIRTABLE_TOKEN     Airtable token (only READS Airtable now)
  FF_DATABASE_URL    Postgres URL ending in /french_fragrance_db
  RUN_SECRET         password for all /run URLs (?secret=...)
  USERS              logins for the pages: name:password;name2:password2   (see auth.py)
  SECRET_KEY         any long random text, keeps users logged in after a deploy
  BRANDS_NAME_FIELD  brand name field in the Airtable brands table ("Brand Name")
  MATCH_THRESHOLD    minimum name score to count as a match (default 0.85)
"""

import safe_output                                 # FIRST: logs can never get stuck / break pages (safe_output.py)
safe_output.install()

import os
import gzip                                        # pack big pages (gzip_response)
import re
import time
import difflib
import threading
from decimal import Decimal, ROUND_HALF_UP
import traceback
import unicodedata
from urllib.parse import urlparse

import requests
from flask import Flask, request, jsonify, g, session

# ============================================================ SECTION 1: imports + blueprints (pages in their own files)
# New page file = import its blueprint here + app.register_blueprint(...) below.
# Pages / jobs that live in their own files ("blueprints") and are plugged into this app
from ff_catalog_page import ff_catalog_bp          # /ff-catalog
from samawa_catalog import samawa_catalog_bp       # /samawa-catalog, /samawa-catalog/run, /samawa-catalog/status
from competitors_page import competitors_bp        # /competitors
import competitors_page                            # competitors page helpers
import discount_rate                               # Auto discount rate: get_discount_rate() + "saved" hook (discount_rate.py)
from discount_rate import discount_bp              # POST /settings/discount (save the rate)
import price_limits                                # LOP / MOP: rule, columns, card boxes (price_limits.py)
import price_triggers                              # WHEN prices recalc: competitor change / LOP-MOP saved (price_triggers.py)
import db_triggers                                 # Postgres triggers: competitor lists -> competitor_table -> suggested price
from price_limits import limits_bp                 # POST /competitor/limits (save LOP / MOP)
import skip_auto                                   # 'Skip automatic price' checkbox per product (skip_auto.py)
from skip_auto import skip_bp                      # POST /competitor/no-auto (save the checkbox)
import link_edit                                   # admins: edit / remove a competitor link on the cards (link_edit.py)
from link_edit import link_bp                      # POST /competitor/link
from new_link import new_link_bp                   # POST /competitor/new-link ('Add new link', new_link.py)
import shopify_prices                              # Item Master: 'Load prices from Shopify' (shopify_prices.py)
import barcode_edit                                # admins: edit OUR barcode on the cards (barcode_edit.py)
from barcode_edit import barcode_bp                # POST /competitor/barcode
import stock_edit                                  # admins: edit OUR stock -> Shopify (stock_edit.py)
from stock_edit import stock_bp                    # POST /stock/edit
import stock_sync                                  # admins: 'Sync the stock' on Brands Store tabs (stock_sync.py)
import mcp_server                                  # MCP endpoint /mcp/<key>, READ ONLY (mcp_server.py, 2026-11-20)
try:                                               # menu Bundle (bundle.py) - OPTIONAL: missing -> no Bundle pages
    import bundle
except ImportError:
    bundle = None
from stock_sync import stock_sync_bp               # GET /stock-sync/list?shop=
import item_master                                 # Item Master page: all French Inventories fields (item_master.py)
from item_master import item_master_bp             # /item-master, /item-master/reload, /load, /status
import description_gen                             # 'Create product description' on Item Master (description_gen.py)
from description_gen import desc_bp                # POST /item-master/description
import shopify_create                              # 'Create in website' on Item Master (shopify_create.py)
import item_edit                                   # 'Update price' -> Shopify directly (item_edit.py SECTION 6)
from shopify_create import web_bp                  # POST /item-master/create-in-website
import run_history                                 # Run history of the Item Master buttons (run_history.py)
import job_log                                     # 2026-12-08 run log of jobs -> ops.job_runs (job_log.py)
import item_create                                 # Item Master -> Create a new item (item_create.py)
from item_create import new_item_bp                # /item-master/new
import brand_sku                                   # SKU Prefix + Next SKU number per brand (brand_sku.py)
from brand_sku import brand_sku_bp                 # GET /brand-sku/load?secret= (no page button)
from run_history import history_bp                 # /item-master/history
import audit                                       # QA FIX M6: change history -> ops.audit_log, page /history
import price_history                               # 2026-12-09: automatic price history page /price-history
from branded_perfume import branded_perfume_bp     # /branded-perfume/test, /load, /run, /status
from essenzi import essenzi_bp                     # /essenzi/load, /essenzi/status
from vperfumes import vperfumes_bp                 # /vperfumes/test, /vperfumes/run, /vperfumes/status
from alinjaz import alinjaz_bp                     # /alinjaz/test, /alinjaz/run, /alinjaz/status
from ounass import ounass_bp                       # /ounass/test, /ounass/run, /ounass/status
from amberiya import amberiya_bp                   # /amberiya/test, /amberiya/run, /amberiya/status
from nichegallerie import nichegallerie_bp         # /nichegallerie/test, /nichegallerie/run, /nichegallerie/status
from perfumedubai import perfumedubai_bp           # /perfumedubai/test, /perfumedubai/run, /perfumedubai/status
from mhgboutique import mhgboutique_bp             # /mhgboutique/test, /mhgboutique/run, /mhgboutique/status
from emiratespride import emiratespride_bp         # /emiratespride/test, /emiratespride/run, /emiratespride/status
from anfasic import anfasic_bp                     # /anfasic/test, /anfasic/run, /anfasic/status
from khaltat import khaltat_bp                     # /khaltat/test, /khaltat/run, /khaltat/status
from oudelite import oudelite_bp                   # /oudelite/test, /oudelite/run, /oudelite/status
from brandsperfume import brandsperfume_bp         # /brandsperfume/test, /brandsperfume/run, /brandsperfume/status
from abdulsamad import abdulsamad_bp               # /abdulsamad/test, /abdulsamad/run, /abdulsamad/status
from arabianoud import arabianoud_bp               # /arabianoud/test, /arabianoud/run, /arabianoud/status
from aljazeera import aljazeera_bp                 # /aljazeera/test, /aljazeera/run, /aljazeera/status
from ajmal import ajmal_bp                         # /ajmal/test, /ajmal/run, /ajmal/status
from alharamain import alharamain_bp               # /alharamain/test, /alharamain/run, /alharamain/status
from reefperfumes import reefperfumes_bp           # /reefperfumes/test, /reefperfumes/run, /reefperfumes/status
import brand_refresh                               # Item Master -> Brands: Refresh all / one brand (brand_refresh.py)
from newdb import newdb_bp                         # NEW DATABASE v2: /newdb/test, /newdb/run, /newdb/status ... (newdb.py)
import extractor                                   # Perfume photo extractor pages /extractor/... (extractor.py, database v2 step 6c)
# price_check.py is optional: if the file is not uploaded to GitHub, the app still starts (without /price-check)
try:
    from price_check import price_check_bp         # /price-check/run, /price-check/status (daily price check)
except ImportError as ex:
    price_check_bp = None
    print(f"[PC] price_check.py not found ({ex}) -> /price-check routes are switched off", flush=True)
from auth import auth_bp, init_auth, can           # /login, /logout + login check on every page; can = role permission

app = Flask(__name__)


# ---- gzip: pages are big (Competitor table 500-600 KB HTML). Unpacked, a slow / dropped browser connection kept one
# of the 4 threads busy for minutes (log 2026-11-01: "TimeoutError ... sock.sendall") -> with 4 stuck the site hung.
# Packed they are ~85-90% smaller -> sent fast. Only for browsers that accept gzip; small / file / streamed answers skipped.
GZIP_MIN_BYTES = 2000
GZIP_TYPES = ("text/html", "application/json", "text/css", "application/javascript", "text/plain")


@app.after_request
def gzip_response(resp):
    try:
        if (resp.direct_passthrough or resp.status_code < 200 or resp.status_code >= 300
                or "gzip" not in (request.headers.get("Accept-Encoding") or "").lower()
                or resp.headers.get("Content-Encoding")
                or not (resp.mimetype or "").startswith(GZIP_TYPES)):
            return resp
        data = resp.get_data()
        if len(data) < GZIP_MIN_BYTES:
            return resp
        packed = gzip.compress(data, compresslevel=5)
        resp.set_data(packed)
        resp.headers["Content-Encoding"] = "gzip"
        resp.headers["Content-Length"] = str(len(packed))
        resp.headers.add("Vary", "Accept-Encoding")
        if len(data) > 200_000:                       # log only the big pages
            log(f"[GZIP] {request.path}: {len(data) // 1024} KB -> {len(packed) // 1024} KB")
    except Exception as ex:                           # never break a page because of packing
        log(f"[GZIP] skipped ({ex})")
    return resp


# ---- SECURITY (2026-11-18, outside review): 1 CSRF  2 security headers. Session cookie = SameSite=Lax + HttpOnly +
# Secure (auth.py init_auth) -> other sites' pages cannot send our login cookie with a POST. ON TOP of that:
#   ORIGIN CHECK: every POST / PUT / PATCH / DELETE must come from a page of THIS website (browser 'Origin' header, else
#   'Referer'). A request from another site -> 403, nothing changed (log [CSRF]). No browser header at all (scripts,
#   curl) -> allowed: CSRF needs a browser, and browsers always send Origin on a POST. No PC script POSTs here
#   (Run 1 / scrapers use GET ...?secret=).
#   HEADERS on every answer: no framing by other sites (clickjacking), no MIME guessing, HTTPS only (HSTS),
#   referrer = our site name only for other sites, CSP limited to things that cannot break the inline page code.
UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
SECURITY_HEADERS = {
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Content-Security-Policy": "frame-ancestors 'none'; object-src 'none'; base-uri 'self'; form-action 'self'",
}
HSTS = "max-age=31536000"                            # 1 year; only sent over https (Render)


@app.before_request
def csrf_origin_check():
    if request.method not in UNSAFE_METHODS:
        return None
    if request.path == "/mcp" or request.path.startswith("/mcp/"):   # MCP: secret key, never the login cookie
        return None
    origin = request.headers.get("Origin")
    src = origin if origin and origin != "null" else request.headers.get("Referer") or ""
    if not src:
        if origin == "null":                          # sandboxed / privacy page without Referer -> not trusted
            log(f"[CSRF] BLOCKED {request.method} {request.path}: Origin null")
            return jsonify({"ok": False, "error": "Request refused (not sent from this website)"}), 403
        return None                                   # no browser header = not a browser
    host = urlparse(src).netloc.lower()
    if host != request.host.lower():
        log(f"[CSRF] BLOCKED {request.method} {request.path}: from {host or src[:60]!r}, this site {request.host!r}, "
            f"user {session.get('user')!r}")
        return jsonify({"ok": False, "error": "Request refused (not sent from this website)"}), 403
    return None


@app.after_request
def security_headers(resp):
    try:
        for k, v in SECURITY_HEADERS.items():
            resp.headers.setdefault(k, v)
        if request.is_secure or request.headers.get("X-Forwarded-Proto", "") == "https":
            resp.headers.setdefault("Strict-Transport-Security", HSTS)
    except Exception as ex:                           # never break a page
        log(f"[SECURITY] headers not added: {ex}")
    return resp


app.register_blueprint(ff_catalog_bp)
app.register_blueprint(samawa_catalog_bp)
app.register_blueprint(competitors_bp)
app.register_blueprint(discount_bp)                # Settings -> Auto discount rate (discount_rate.py)
app.register_blueprint(limits_bp)                  # LOP / MOP Save on the product cards (price_limits.py)
app.register_blueprint(skip_bp)                    # 'Skip automatic price' checkbox on the cards (skip_auto.py)
app.register_blueprint(link_bp)                    # 'Edit link' for admins on the cards (link_edit.py)
app.register_blueprint(new_link_bp)                # 'Add new link' for admins on the cards (new_link.py)
app.register_blueprint(shopify_prices.shopify_prices_bp)   # Item Master: Load prices from Shopify (shopify_prices.py)
app.register_blueprint(barcode_bp)                 # 'Edit' our barcode for admins (barcode_edit.py)
app.register_blueprint(stock_bp)                   # 'Edit' our stock for admins -> Shopify (stock_edit.py)
app.register_blueprint(stock_sync_bp)              # 'Sync the stock' popup on Brands Store tabs (stock_sync.py)
app.register_blueprint(mcp_server.mcp_bp)          # MCP endpoint for claude.ai / Claude Desktop (read only)
if bundle:
    app.register_blueprint(bundle.bundle_bp)       # menu Bundle -> /bundle/new (bundle.py)
app.register_blueprint(item_master_bp)             # Item Master page (item_master.py)
app.register_blueprint(desc_bp)                    # 'Create product description' button (description_gen.py)
app.register_blueprint(web_bp)                     # 'Create in website' button (shopify_create.py)
app.register_blueprint(history_bp)                 # Run history page of those buttons (run_history.py)
app.register_blueprint(audit.audit_bp)             # Change history page /history (audit.py, QA fix M6)
app.register_blueprint(price_history.price_history_bp)   # Automatic price history /price-history (price_history.py)
app.register_blueprint(new_item_bp)                # Create a new item form (item_create.py)
app.register_blueprint(brand_sku_bp)               # /brand-sku/load?secret= (brand_sku.py)
app.register_blueprint(branded_perfume_bp)
app.register_blueprint(essenzi_bp)
app.register_blueprint(vperfumes_bp)
app.register_blueprint(alinjaz_bp)
app.register_blueprint(ounass_bp)
app.register_blueprint(amberiya_bp)
app.register_blueprint(nichegallerie_bp)
app.register_blueprint(perfumedubai_bp)            # Perfume Dubai (perfumedubai.py)
app.register_blueprint(mhgboutique_bp)             # MHG Boutique (mhgboutique.py)
app.register_blueprint(emiratespride_bp)           # Emirates Pride (emiratespride.py, menu Brands)
app.register_blueprint(anfasic_bp)                 # Anfasic (anfasic.py, menu Brands)
app.register_blueprint(khaltat_bp)                 # Khaltat (khaltat.py, menu Brands Store)
app.register_blueprint(oudelite_bp)                # Oud Elite (oudelite.py, menu Brands Store)
app.register_blueprint(brandsperfume_bp)           # Brands Perfume (brandsperfume.py, menu Competitors)
app.register_blueprint(abdulsamad_bp)              # Abdul Samad Al Qurashi (abdulsamad.py, menu Brands Store)
app.register_blueprint(arabianoud_bp)              # Arabian Oud (arabianoud.py, menu Brands Store)
app.register_blueprint(aljazeera_bp)               # Al Jazeera Perfumes (aljazeera.py, menu Brands Store)
app.register_blueprint(ajmal_bp)                   # Ajmal (ajmal.py, menu Brands Store)
app.register_blueprint(alharamain_bp)              # Al Haramain (alharamain.py, menu Brands Store)
app.register_blueprint(reefperfumes_bp)            # Reef Perfumes (reefperfumes.py, menu Brands Store)
app.register_blueprint(brand_refresh.refresh_bp)   # POST /brands/refresh, GET /brands/refresh/status
# NEW DATABASE v2 (2026-12-03, user: "Bring the Database v2 redesign from the TEST copy into production"): new tables
# are built NEXT TO the old ones (newdb.py + db_v2/*.sql). On this production database everything in newdb.py stays
# OFF until Render -> Environment has NEWDB_PRODUCTION=on (newdb.production_locked()).
app.register_blueprint(newdb_bp)
from roles import roles_bp                           # Settings -> Role management buttons (roles.py, 2026-12-11)
app.register_blueprint(roles_bp)
# PHOTO EXTRACTOR (from test, 2026-12-14, user: "now i want to add this perfume extractor and role management step by
# step in production"): the separate Perfume Photo Extractor app moved in, saving to the extractor.* tables (extractor.py).
app.register_blueprint(extractor.extractor_bp)
import orders                                        # CRM -> Orders page /orders (orders.py, production 2026-12-18)
app.register_blueprint(orders.orders_bp)
# PRODUCTION (2026-12-31, user: "yes prepare the first four for live without notify customer"): 3 buttons / pages from test
import fulfillment                                   # Orders -> Mark as fulfilled (fulfillment.py)
app.register_blueprint(fulfillment.fulfillment_bp)
import order_cancel                                  # Orders -> Cancel order (order_cancel.py)
app.register_blueprint(order_cancel.order_cancel_bp)
import order_settings                                # Settings -> Orders: shipping carriers (order_settings.py)
app.register_blueprint(order_settings.order_settings_bp)
import order_notify                                  # Orders -> Notify customer: Shopify email + WhatsApp (order_notify.py)
app.register_blueprint(order_notify.order_notify_bp)
import customers                                     # CRM -> Customers page /customers (customers.py, production 2026-12-18)
app.register_blueprint(customers.customers_bp)
import crm_new                                       # CRM -> Create new order / customer (crm_new.py, production 2026-12-18)
app.register_blueprint(crm_new.crm_new_bp)
import whatsapp                                      # CRM -> WhatsApp messages page /whatsapp (whatsapp.py, production 2026-12-18)
app.register_blueprint(whatsapp.whatsapp_bp)
# PRODUCTION (2026-12-22, user: "connect orders and customers in production that we already done and tested in test"):
# the live store's order / customer webhooks save straight into the new tables (shopify_in.py), read only on Shopify
import shopify_in
app.register_blueprint(shopify_in.shopify_in_bp)
import auth as _auth_module
_auth_module.OPEN_PATHS.update(extractor.OPEN_PATHS)   # 'Install app' files: the phone fetches them without the login cookie
_auth_module.OPEN_PATHS.add("/shopify-in/webhook")     # Shopify cannot log in: its own signature is checked (shopify_in.py)
# PRODUCTION (2026-12-25, user: "push shopify product sync to production (Shopify product changes should arrive within
# 1-2 minutes)"): product changes in the live store come into Item Master + the Competitor table (shopify_products_in.py;
# read only on Shopify). Starts only when Render env SHOPIFY_PRODUCTS_IN=on is set.
import shopify_products_in
app.register_blueprint(shopify_products_in.shopify_products_in_bp)
_auth_module.OPEN_PATHS.add(shopify_products_in.WEBHOOK_PATH)   # Shopify cannot log in: its signature is checked
if price_check_bp is not None:
    app.register_blueprint(price_check_bp)
    print("[PC] Daily price check routes registered: /price-check/run, /price-check/status", flush=True)
app.register_blueprint(auth_bp)
init_auth(app)                                     # users from Render env var USERS (see auth.py)

# ============================================================ SECTION 1b: TEST SITE switch (2026-11-11)
# A 2nd Render website (test copy) runs the SAME code with Render env TEST_SITE=on + its OWN database copy +
# SHOPIFY_SHOP / SHOPIFY_API_TOKEN of the DEV store (devfragrantsouq). Then:
#   - NOTHING is written to Airtable (in_airtable() = False -> every write is skipped, our test database still saved)
#   - Run 2 + Brands Perfume quick check are OFF unless RUN2_SCHEDULER=on / BR_QUICK_CHECK=on is set
#   - a red "TEST SITE" bar on every page (test_banner, after_request) so nobody mixes the two sites up
TEST_SITE = os.environ.get("TEST_SITE", "off").lower() in ("on", "1", "true", "yes")
# the REAL database name = last part of FF_DATABASE_URL (shown in the log + red bar; never the password)
DB_NAME = (os.environ.get("FF_DATABASE_URL") or "").partition("?")[0].rpartition("/")[2] or "(FF_DATABASE_URL not set)"
DB_IS_PRODUCTION = DB_NAME == "french_fragrance_db"
if TEST_SITE:
    print(f"[TEST-SITE] ON: Airtable writes OFF, Shopify store = {os.environ.get('SHOPIFY_SHOP') or '(SHOPIFY_SHOP not set!)'}"
          f", database = {DB_NAME}", flush=True)
    if DB_IS_PRODUCTION:
        print("[TEST-SITE] !!! WARNING: the TEST site uses the PRODUCTION database french_fragrance_db - change "
              "FF_DATABASE_URL to .../french_fragrance_test in Render !!!", flush=True)
    os.environ.setdefault("RUN2_SCHEDULER", "off")
    os.environ.setdefault("BR_QUICK_CHECK", "off")
# fixed at the very top of EVERY page (login page centres its box with flex -> a normal div sat beside it, 2026-11-12)
TEST_BAR = ('<style>body{padding-top:34px!important}</style>'
            '<div style="position:fixed;top:0;left:0;right:0;z-index:99999;background:#b3261e;color:#fff;text-align:center;'
            'font:600 14px sans-serif;padding:6px;box-sizing:border-box">TEST SITE &middot; Shopify: '
            + (os.environ.get("SHOPIFY_SHOP") or "not set") + ' &middot; Database: ' + DB_NAME
            + (' &mdash; WARNING: this is the PRODUCTION database!' if DB_IS_PRODUCTION else '')
            + ' &middot; Airtable not changed</div>')


@app.after_request
def test_banner(resp):
    """TEST_SITE=on: red bar at the top of every HTML page (runs before gzip_response, which is added earlier)."""
    try:
        if (TEST_SITE and not resp.direct_passthrough and resp.status_code == 200
                and (resp.mimetype or "") == "text/html" and not resp.headers.get("Content-Encoding")):
            html = resp.get_data(as_text=True)
            i = html.find("<body")
            j = html.find(">", i) + 1 if i >= 0 else 0
            resp.set_data(html[:j] + TEST_BAR + html[j:])
    except Exception as ex:                          # never breaks a page
        print(f"[TEST-SITE] banner not added: {ex}", flush=True)
    return resp


# ---- BACK TO TOP button (2026-12-25, user: "add a floating button to move top from bottom"; production 2026-12-25,
# user: "push floating button to production"): a round gold-edged arrow button in the bottom-right corner of EVERY page. Hidden at the top; shows once the page is scrolled down
# about one screen; a click glides back to the top. Added just before </body> (runs before gzip_response, like
# test_banner). A page that already has it is not given a second one.
# QA FIX M1 (2026-12-25, user: "fix H1 and M1 now"): the button was layered ABOVE popups (z-index 99998) and could cover
# their OK / Update buttons on a phone. Now z-index 40: above the page, below every popup, backdrop and drop-down list
# (those use 50 and up). When the bottom bar of ticked rows (.bulkbar) shows, the button moves up above it.
TOP_BTN = ('<style>#ffTopBtn{position:fixed;right:18px;bottom:max(18px,env(safe-area-inset-bottom,0px));'
           'z-index:40;width:46px;height:46px;border-radius:50%;border:1px solid #f2d675;background:#1f2430;'
           'color:#f2d675;font:700 22px/1 sans-serif;cursor:pointer;box-shadow:0 6px 18px rgba(0,0,0,.45);'
           'opacity:0;visibility:hidden;transform:translateY(10px);transition:opacity .2s,transform .2s,visibility .2s}'
           '#ffTopBtn.show{opacity:.92;visibility:visible;transform:none}'
           '#ffTopBtn:hover{opacity:1;background:#f2d675;color:#1f2430}'
           '@media print{#ffTopBtn{display:none}}</style>'
           '<button type="button" id="ffTopBtn" title="Back to top" aria-label="Back to top">&#8593;</button>'
           '<script>(function(){var b=document.getElementById("ffTopBtn");if(!b)return;'
           'function lift(){var h=0;document.querySelectorAll(".bulkbar").forEach(function(x){'
           'var r=x.getBoundingClientRect(),c=getComputedStyle(x);'
           'if(r.height>0&&c.display!=="none"&&c.visibility!=="hidden"&&c.position==="fixed"){h=Math.max(h,window.innerHeight-r.top);}});'
           'b.style.bottom=h?(h+12)+"px":"";}'
           'function f(){b.classList.toggle("show",(window.pageYOffset||document.documentElement.scrollTop)>400);lift();}'
           'window.addEventListener("scroll",f,{passive:true});window.addEventListener("resize",f);setInterval(lift,800);f();'
           'b.addEventListener("click",function(){window.scrollTo({top:0,behavior:"smooth"});});})();</script>')


@app.after_request
def back_to_top_button(resp):
    """Floating 'Back to top' button on every HTML page (runs before gzip_response, which is added earlier)."""
    try:
        if (not resp.direct_passthrough and resp.status_code == 200
                and (resp.mimetype or "") == "text/html" and not resp.headers.get("Content-Encoding")):
            html = resp.get_data(as_text=True)
            i = html.rfind("</body>")
            if i >= 0 and 'id="ffTopBtn"' not in html:
                resp.set_data(html[:i] + TOP_BTN + html[i:])
    except Exception as ex:                          # never breaks a page
        print(f"[TOP-BUTTON] not added: {ex}", flush=True)
    return resp


# ============================================================ SECTION 2: RUN 2 scheduler (one shop a day, inside this website)
# Time / order / round length are set in daily_update.py (RUN2_TIME, RUN2_ORDER, RUN2_ROUND_DAYS).
# RUN 2 (full lists of Samawa, Ounass, V Perfumes, Amberiya, Al Injaz, Niche Gallerie) runs INSIDE this website:
# one background thread checks the time every minute and runs ONE shop a day at RUN2_TIME (round every 2 weeks)
# (the time is set at the top of daily_update.py). Render env var RUN2_SCHEDULER=off switches it off.
if os.environ.get("RUN2_SCHEDULER", "on").lower() != "off":
    try:
        import daily_update
        threading.Thread(target=daily_update.run2_scheduler, daemon=True, name="run2-scheduler").start()
        print(f"[RUN2] Background scheduler started: one shop a day at {daily_update.RUN2_TIME} India time",
              flush=True)
    except Exception as ex:                        # the website must start even if daily_update.py is missing
        print(f"[RUN2] Scheduler NOT started: {ex}", flush=True)
else:
    print("[RUN2] Scheduler switched off (RUN2_SCHEDULER=off)", flush=True)
# ---- SHOPS NOT LINKED to our products (2026-11-13, user: "remove brands perfume from linking to competitor table
#      just be in competitor only"): the shop is still downloaded (Run 2 / Manual sync) and has its own tab under
#      Competitors, but matching gives NO link / suggestion -> never on the Competitor table cards, never in least
#      price / suggested price / AUTO. ct_match_shop + unlink_shop (SECTION matching), cleared at every start.
#      To link Brands Perfume again: remove "br" here, then /competitor/match-br?secret= .
UNLINKED_SHOPS = {"br","pd"}
# Brands Perfume DAILY QUICK CHECK (brandsperfume.py SECTION 6): only pages linked to our products re-read every day
# at BR_QUICK_TIME (06:15 India) -> fresh price + stock. Render env BR_QUICK_CHECK=off switches it off.
# Brands Perfume not linked (UNLINKED_SHOPS) -> nothing to check -> not started.
if "br" in UNLINKED_SHOPS:
    print("[BR-QUICK] Not started: Brands Perfume is not linked to our products (UNLINKED_SHOPS)", flush=True)
elif os.environ.get("BR_QUICK_CHECK", "on").lower() != "off":
    try:
        import brandsperfume
        threading.Thread(target=brandsperfume.br_quick_scheduler, daemon=True, name="br-quick").start()
    except Exception as ex:
        print(f"[BR-QUICK] Scheduler NOT started: {ex}", flush=True)


# ============================================================ SECTION 3: config (Render environment, Airtable ids, field names)
# Change Airtable table / field names and the match threshold here.
# ---------------------------------------------------------------- config
# Settings. Values in os.environ come from Render -> Environment; the rest are fixed IDs / names.
AIRTABLE_TOKEN = os.environ.get("AIRTABLE_TOKEN", "")
if not AIRTABLE_TOKEN:                 # was a crash at start (test site 2026-11-12) -> now only Airtable READS fail
    print("[CONFIG] AIRTABLE_TOKEN not set in Render -> Load from Airtable / Airtable reads will not work", flush=True)
RUN_SECRET = os.environ.get("RUN_SECRET", "")
BASE_ID = "app5gOqDt9aZrW5bV"
FI_TABLE = "tblL03CEHdYy1kUdQ"      # French Inventories
COMP_TABLE = "tblN9zlKmfvOXZ9Ov"    # Competitor table
SAMAWA_BASE = "https://samawa.ae"
MATCH_THRESHOLD = float(os.environ.get("MATCH_THRESHOLD", "0.85"))
# Brands come from the Airtable "brands" table: every record with the checkbox ticked is processed
BRANDS_TABLE = os.environ.get("BRANDS_TABLE", "brands")
BRANDS_NAME_FIELD = os.environ.get("BRANDS_NAME_FIELD", "Name")          # brand name field in brands table
BRANDS_TRACK_FIELD = os.environ.get("BRANDS_TRACK_FIELD", "")  # optional checkbox filter; empty = ALL brands

# French Inventories field names
F_BRAND = "Brand"
F_BARCODE = "Barcode"
F_PERFUME = "Perfume Name"
F_PRODUCT = "Product Name"
F_SIZE = "Size"
F_TYPE = "Type"
F_CATEGORY = "Category"
F_KIND = "Product type"     # Item Master Product type: Perfume / Gift Set / Tester ... (only for special_kind)

# Competitor table field names
C_NAME = "Name"
C_LINK_FI = "French Inventories"
C_URL = "Samawa link"
C_PRICE = "Samawa Price"
C_STOCK = "Samawa Stock?"
C_SUGGEST = "Samawa Suggestion"     # URL field: best guess for unmatched rows (review by hand)
SUGGESTIONS = os.environ.get("SUGGESTIONS", "") == "1"   # turn on only after creating the field above

# Airtable API address + login header, and a normal browser "User-Agent" so Samawa answers like to a browser
AT_URL = f"https://api.airtable.com/v0/{BASE_ID}"
AT_HEADERS = {"Authorization": f"Bearer {AIRTABLE_TOKEN}", "Content-Type": "application/json"}
# AIRTABLE SWITCH (2026-11-24, user: "remove all connection with Airtable ... update suggested price, barcode, stock
# directly in Shopify"). OFF (default): the website NEVER reads or writes Airtable:
#   - our products come from Item Master (our database) -> Competitor table (ct_load_fi)
#   - Update all / automatic brands -> UAE price straight into Shopify (same as the Update price button)
#   - Barcode edit -> Shopify; Item Master Save -> Shopify + our database only
#   - Load from Airtable buttons (Item Master, Brands SKU, Bundles) say "Airtable is switched off"
# Render -> Environment AIRTABLE=on brings the old Airtable behaviour back.
AIRTABLE_ON = os.environ.get("AIRTABLE", "off").strip().lower() in ("on", "1", "true", "yes")
print(f"[AIRTABLE] {'ON - Airtable is read and written' if AIRTABLE_ON else 'OFF - no Airtable at all (Item Master = our product list, prices / barcodes to Shopify)'}",
      flush=True)
SAMAWA_HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124 Safari/537.36"}

# run_lock: only ONE long job (samawa run / load-fi / match-samawa) can run at a time
# state:    progress of the current / last job, shown at /samawa/status
run_lock = threading.Lock()
state = {"last_summary": None, "catalog_incomplete": False}


def log(*args):
    # flush=True so logs show up immediately in Render
    print(*args, flush=True)


# Detailed logs for the small matching helpers (called thousands of times per run).
# Off by default so Render logs stay readable; set env var DEBUG_MATCH=1 on Render to switch them on.
DEBUG_MATCH = os.environ.get("DEBUG_MATCH") == "1"


def dlog(*args):
    if DEBUG_MATCH:
        print(*args, flush=True)


# ============================================================ SECTION 4: text helpers (compare product names)
# Name cleaning: EDP/EDT words, ignored words, size + gender reading.
# ---------------------------------------------------------------- text helpers
# Product names are written differently on every site ("Eau de Parfum" vs "EDP", "Pour Homme" vs "Men").
# These helpers turn names into the same simple form so they can be compared.

# Long wording -> short code (applied after lower-casing)
PHRASES = [
    (" eau de toilette ", " edt "),
    (" eau de parfum ", " edp "),
    (" essence de parfum ", " edp "),
    (" pure parfum ", " parfum "),
    (" extrait de parfum ", " extrait "),
    (" eau de cologne ", " edc "),
    (" men and women ", " unisex "),
    (" women and men ", " unisex "),
    (" pour homme ", " men "),
    (" pour femme ", " women "),
    (" for him ", " men "),
    (" for her ", " women "),
    (" aqva ", " aqua "),   # Bvlgari spelling
    (" aoud ", " oud "),
]

# Words ignored when comparing names: they appear in almost every product, so they say nothing
# about WHICH perfume it is (type, gender and size are checked separately)
STOP = {
    "perfume", "perfumes", "fragrance", "fragrances", "for", "and", "men", "women", "man", "woman",
    "unisex", "him", "her", "homme", "femme", "pour", "edt", "edp", "edc", "extrait", "parfum",
    "eau", "de", "ml", "oz", "spray", "the", "by", "new", "with",
    "edition", "limited", "collection", "special", "signature",
    "woody", "floral", "oriental", "fruity", "spicy", "aromatic", "aquatic", "chypre", "fougere", "gourmand", "citrus",
    "oil", "attar", "concentrated", "cpo",   # perfume-oil wording (Ajmal, Al Haramain ...)
}


def as_text(v):
    """Any Airtable value (text / number / list) -> plain text."""
    dlog(f"[as_text] {str(v)[:60]!r}")
    # Airtable lookups can come back as lists
    if v is None:
        return ""
    if isinstance(v, list):
        return " ".join(str(x) for x in v)
    return str(v)


def norm_text(s):
    """Clean a name for comparing: lowercase, no accents/symbols, no sizes, EDP/EDT codes. Example:
    'Dior Sauvage Eau de Parfum 100ml' -> ' dior sauvage edp '"""
    dlog(f"[norm_text] {str(s)[:80]!r}")
    s = re.sub(r"[\u2018\u2019\u201a\u201b`\u00b4]", " ", as_text(s))  # curly apostrophes -> space (L’Interdit = L'Interdit)
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()  # remove accents
    s = s.lower().replace("&", " and ")
    s = re.sub(r"[^a-z0-9]+", " ", s)
    s = re.sub(r"(?<=[a-z])(?=\d)|(?<=\d)(?=[a-z])", " ", s)  # "torino21" -> "torino 21" (= "Torino 21")
    s = re.sub(r"\b\d+(?:\s\d+)?\s*(?:ml|oz)\b", " ", s)      # drop sizes: "100ml", "100 ml", "1 7 oz"
    s = re.sub(r"\b(\d+)\s+(am|pm)\b", r"\1\2", s)            # "9 am" -> "9am"
    s = f" {s.strip()} "
    for a, b in PHRASES:
        s = s.replace(a, b)
    return s


def key(s):
    """Letters + digits only, lowercase: 'Christian Dior' -> 'christiandior'. Used to compare brand names."""
    dlog(f"[key] {str(s)[:60]!r}")
    s = unicodedata.normalize("NFKD", as_text(s)).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]", "", s.lower())


def tokens(normed):
    """Cleaned name -> set of important words (STOP words and sizes removed): {'dior', 'sauvage'}."""
    dlog(f"[tokens] {str(normed)[:80]!r}")
    out = set()
    for t in normed.split():
        if t in STOP or re.fullmatch(r"\d+(ml|oz)", t):
            continue
        out.add(t)
    return out


def detect_type(normed):
    """Find the concentration in a cleaned name: extrait / edp / edt / edc / parfum, or None."""
    dlog(f"[detect_type] {str(normed)[:80]!r}")
    for code in ("extrait", "edp", "edt", "edc"):
        if f" {code} " in normed:
            return code
    if " cologne " in normed:
        return "edc"
    if " parfum " in normed:
        return "parfum"
    return None


def detect_gender(normed):
    """Find the gender in a cleaned name: men / women / unisex, or None if not mentioned."""
    dlog(f"[detect_gender] {str(normed)[:80]!r}")
    if " unisex " in normed:
        return "unisex"
    men = any(w in normed for w in (" men ", " man ", " homme ", " him "))
    women = any(w in normed for w in (" women ", " woman ", " femme ", " her "))
    if men and women:
        return "unisex"
    if women:
        return "women"
    if men:
        return "men"
    return None


# QA FIX D3 (2026-12-30, user: "fix d1,d2,d3"): a shop's gift set / tester / refill / body product is another product than
# the normal bottle. Checked on the full title, because one extra word hardly lowers the score of a long perfume name.
SET_WORDS = re.compile(r"\b(?:gift\s?sets?|sets?|coffret)\b|\d\s?ml\b[^+]{0,40}\+", re.I)      # also "100ml + 15ml"
OTHER_KINDS = {
    "tester": re.compile(r"\btesters?\b", re.I),
    "refill": re.compile(r"\brefills?\b", re.I),
    "body / hair product": re.compile(r"\bbody (?:lotion|cream|spray|mist|wash|butter|milk|oil|gel)\b|\bshower gel\b|"
                                      r"\bdeodorants?\b|\bdeo\b|\bhair (?:mist|perfume)\b|\bafter ?shave\b|"
                                      r"\bsoap\b|\bcandle\b", re.I),
}


def special_kind(text):
    """What a product is besides a normal bottle: {'gift set'} / {'tester'} / {'refill'} / {'body / hair product'} / {}.
    A gift set is only 'gift set', whatever is inside ("100ml + Body Lotion 75ml")."""
    text = as_text(text)
    if SET_WORDS.search(text):
        return {"gift set"}
    return {kind for kind, words in OTHER_KINDS.items() if words.search(text)}


def parse_size(text):
    """'100 ml' / 'Sauvage 100ml' -> 100.0 (None if no ml size in the text)."""
    dlog(f"[parse_size] {str(text)[:60]!r}")
    m = re.search(r"(\d+(?:\.\d+)?)\s*ml\b", as_text(text).lower())
    return float(m.group(1)) if m else None


def norm_barcode(v):
    """Keep digits only, drop leading zeros. Less than 8 digits is not a real barcode -> None."""
    dlog(f"[norm_barcode] {v!r}")
    digits = re.sub(r"\D", "", as_text(v)).lstrip("0")
    return digits if len(digits) >= 8 else None


def token_hit(t, pool):
    """Is word t in the other name? Allows small spelling differences ('musc' ~ 'musk', 'magestic' ~ 'majestic')."""
    dlog(f"[token_hit] {t!r} in {sorted(pool)[:8]}")
    if t in pool:
        return True
    if any(c.isdigit() for c in t):
        return False            # numbers must be exactly the same: Torino 21 is NOT Torino 22
    for p in pool:
        if abs(len(p) - len(t)) > 2:
            continue
        need = 0.8 if len(p) == len(t) and len(t) >= 5 else 0.85
        if difflib.SequenceMatcher(None, t, p).ratio() >= need:
            return True
    return False


def name_score(fi_tokens, sm_tokens):
    """How similar two names are, 0.0 - 1.0.
    coverage  = how many of OUR words are in their name (60%)
    precision = how many of THEIR words are in our name (40%)
    1.0 = same words. A match needs MATCH_THRESHOLD (0.85)."""
    dlog(f"[name_score] ours={sorted(fi_tokens)} theirs={sorted(sm_tokens)}")
    if not fi_tokens or not sm_tokens:
        return 0.0
    coverage = sum(token_hit(t, sm_tokens) for t in fi_tokens) / len(fi_tokens)
    precision = sum(token_hit(t, fi_tokens) for t in sm_tokens) / len(sm_tokens)
    return round(0.6 * coverage + 0.4 * precision, 3)


# ============================================================ SECTION 5: old Samawa reader (only for the OLD /samawa/run)
# Not used by the daily flow.
# ---------------------------------------------------------------- Samawa (used by the OLD /samawa/run only)
# The new flow reads Samawa from Postgres (samawa_catalog.py fills it), not from these functions.
MAX_PAGES = 100  # Shopify storefront hard limit: page 101+ returns 400 (max 25,000 items per list)


def slim(p):
    # keep only what matching needs (drops body_html/images) -> much less memory on 512 MB instance
    dlog(f"[slim] product {p.get('handle')}")
    return {
        "id": p.get("id"),
        "handle": p.get("handle", ""),
        "title": p.get("title", ""),
        "vendor": p.get("vendor", ""),
        "tags": p.get("tags", []),
        "variants": [{"title": v.get("title"), "sku": v.get("sku"), "price": v.get("price"),
                      "available": v.get("available")} for v in p.get("variants", [])],
    }


RETRY_WAITS = [10, 30, 60, 120, 180]  # seconds to wait between retries when Samawa is busy (429 / 5xx)


def samawa_get(path, page, label):
    """GET one page from Samawa. Retries on 429 / 5xx / network errors. Returns Response or None."""
    for attempt, wait in enumerate([0] + RETRY_WAITS):
        if wait:
            log(f"[SAMAWA] {label} page {page}: retry {attempt}/{len(RETRY_WAITS)} in {wait}s")
            time.sleep(wait)
        try:
            r = requests.get(f"{SAMAWA_BASE}{path}", params={"limit": 250, "page": page},
                             headers=SAMAWA_HEADERS, timeout=60)
        except requests.RequestException as ex:
            log(f"[SAMAWA] {label} page {page}: network error {ex}")
            continue
        if r.status_code == 429 or r.status_code >= 500:
            log(f"[SAMAWA] {label} page {page}: HTTP {r.status_code} (Samawa busy)")
            continue
        return r
    log(f"[SAMAWA] {label} page {page}: giving up after {len(RETRY_WAITS)} retries")
    return None


def fetch_paged(path, label, list_key, max_pages=MAX_PAGES):
    """Download all pages of a Samawa list (products or collections), 250 per page. Used by the OLD /samawa/run."""
    items, page = [], 1
    while page <= max_pages:
        r = samawa_get(path, page, label)
        if r is None:
            state["catalog_incomplete"] = True
            log(f"[SAMAWA] {label}: continuing with {len(items)} items downloaded so far")
            break
        if r.status_code in (400, 404):
            log(f"[SAMAWA] {label}: stopped at page {page} (HTTP {r.status_code})")
            break
        r.raise_for_status()
        batch = r.json().get(list_key, [])
        if not batch:
            break
        if list_key == "products":
            items.extend(slim(p) for p in batch)
        else:
            items.extend(batch)
        log(f"[SAMAWA] {label} page {page}: {len(batch)} (total {len(items)})")
        if len(batch) < 250:
            break
        page += 1
        time.sleep(2)
    return items


BATCH_SIZE = int(os.environ.get("BATCH_SIZE", "10"))   # brands per batch


def collection_matches(c, bkeys):
    """Is this Samawa collection a brand page for one of these brands? (used by the OLD /samawa/run)"""
    dlog(f"[collection_matches] {c.get('title') if isinstance(c, dict) else c}")
    ckey, hkey = key(c.get("title")), key(c.get("handle"))
    # exact name, or brand inside collection name (brand >= 5 letters), or "Dior" inside "Christian Dior"
    return any(bk and (bk in (ckey, hkey) or (len(bk) >= 5 and (bk in ckey or bk in hkey))
                       or (len(ckey) >= 4 and ckey in bk)) for bk in bkeys)


def fetch_brand_collections(brands, collections):
    """Products from Samawa brand collections for these brands only (complete, not affected by 25,000 cap)."""
    bkeys = [key(b) for b in brands]
    by_id = {}
    for c in collections:
        if collection_matches(c, bkeys):
            log(f"[SAMAWA] Brand collection found: '{c.get('title')}' ({c.get('handle')})")
            for p in fetch_paged(f"/collections/{c['handle']}/products.json", c["handle"], "products", max_pages=20):
                by_id[p["id"]] = p
    log(f"[SAMAWA] From brand collections: {len(by_id)} products")
    return list(by_id.values())


def build_index(catalog):
    """One entry per variant. Returns (entries, by_barcode, by_handle)."""
    entries, by_barcode, by_handle = [], {}, {}
    for p in catalog:
        handle = p.get("handle", "")
        title = p.get("title", "")
        tags = [t.lower() for t in p.get("tags", [])]
        full_n = norm_text(title)
        name_n = norm_text(re.split(r"\s-\s|,", title)[0])  # drop " - Aromatic Aquatic..." / ", Oriental Woody..."
        p_type = detect_type(full_n)
        p_size = parse_size(title) or next((parse_size(t) for t in tags if parse_size(t)), None)
        p_gender = detect_gender(full_n)

        for v in p.get("variants", []):
            e = {
                "handle": handle,
                "title": title,
                "vendor_key": key(p.get("vendor")),
                "title_key": key(title),
                "title_norm": full_n,
                "size": parse_size(v.get("title")) or p_size,
                "type": p_type,
                "gender": p_gender,
                "tokens": tokens(name_n),
                "price": float(v.get("price") or 0),
                "available": bool(v.get("available")),
            }
            entries.append(e)
            by_handle.setdefault(handle, []).append(e)
            bc = norm_barcode(v.get("sku"))
            if bc:
                by_barcode[bc] = e
                e["barcode"] = bc
            e["barcode"] = bc                     # used by match_one: barcode differs -> no name match
    log(f"[INDEX] {len(entries)} variants, {len(by_barcode)} barcodes, {len(by_handle)} handles")
    return entries, by_barcode, by_handle


def samawa_fields(e):
    """Samawa entry -> Airtable Competitor fields (OLD /samawa/run only)."""
    dlog("[samawa_fields] reading fields")
    return {C_URL: f"{SAMAWA_BASE}/products/{e['handle']}", C_PRICE: e["price"], C_STOCK: e["available"]}


# ============================================================ SECTION 6: Airtable (read French Inventories + brands)
# Airtable reading helpers.
# ---------------------------------------------------------------- Airtable
# Airtable is only READ now (French Inventories + brands). Nothing is written back.
def at_list(table, params):
    if not AIRTABLE_ON:
        log(f"[AIRTABLE] OFF -> {table} not read")
        raise RuntimeError("Airtable is switched off (AIRTABLE=off): Item Master in our database is the product list")
    """READ all records of an Airtable table (100 per page, follows 'offset' until the end).
    Waits 30s and retries when Airtable says too many requests (429)."""
    records, offset = [], None
    while True:
        p = dict(params)
        if offset:
            p["offset"] = offset
        r = requests.get(f"{AT_URL}/{table}", headers=AT_HEADERS, params=p, timeout=60)
        if r.status_code == 429:
            log("[AIRTABLE] Rate limited, waiting 30s")
            time.sleep(30)
            continue
        if not r.ok:
            log(f"[AIRTABLE] List error {r.status_code}: {r.text}")
            r.raise_for_status()
        data = r.json()
        records.extend(data.get("records", []))
        offset = data.get("offset")
        if not offset:
            break
        time.sleep(0.25)
    return records


def at_batch(table, method, records):
    """WRITE to Airtable, 10 records per request. NOT USED anymore (Airtable is read-only now), kept for reference."""
    for i in range(0, len(records), 10):
        chunk = records[i:i + 10]
        while True:
            r = requests.request(method, f"{AT_URL}/{table}", headers=AT_HEADERS,
                                 json={"records": chunk, "typecast": True}, timeout=60)
            if r.status_code == 429:
                log("[AIRTABLE] Rate limited, waiting 30s")
                time.sleep(30)
                continue
            if not r.ok:
                log(f"[AIRTABLE] {method} error {r.status_code}: {r.text}")
                r.raise_for_status()
            break
        log(f"[AIRTABLE] {method} {i + len(chunk)}/{len(records)} rows done")
        time.sleep(0.25)


def fetch_fi_for_brand(brand):
    """French Inventories products of ONE brand (OLD /samawa/run with ?brands=...)."""
    b = brand.strip().lower().replace('"', '\\"')
    formula = f'TRIM(LOWER(ARRAYJOIN({{{F_BRAND}}})))="{b}"'
    recs = at_list(FI_TABLE, {
        "filterByFormula": formula,
        "fields[]": [F_BARCODE, F_PERFUME, F_PRODUCT, F_SIZE, F_TYPE, F_CATEGORY],
    })
    log(f"[FI] Brand '{brand}': {len(recs)} French Inventories records")
    if not recs:
        log(f"[FI] WARNING: 0 records for '{brand}' - check spelling matches the brands table")
    return recs


def fetch_all_brand_products():
    """Returns {brand name: [French Inventories records]} for all brands (or only ticked ones)."""
    params = {"fields[]": [BRANDS_NAME_FIELD]}
    if BRANDS_TRACK_FIELD:
        params["filterByFormula"] = f"{{{BRANDS_TRACK_FIELD}}}"
    id_to_name = {}
    for r in at_list(BRANDS_TABLE, params):
        name = as_text(r.get("fields", {}).get(BRANDS_NAME_FIELD)).strip()
        if name and not name.isdigit():            # skip empty / barcode-like junk brand rows
            id_to_name[r["id"]] = name
    log(f"[BRANDS] {len(id_to_name)} brands read from '{BRANDS_TABLE}'")

    log("[FI] Reading all French Inventories records ...")
    groups = {}
    for rec in at_list(FI_TABLE, {"fields[]": [F_BRAND, F_BARCODE, F_PERFUME, F_PRODUCT, F_SIZE, F_TYPE, F_CATEGORY]}):
        for bid in rec.get("fields", {}).get(F_BRAND, []):      # Brand = linked record ids
            if bid in id_to_name:
                groups.setdefault(id_to_name[bid], []).append(rec)
                break
    log(f"[FI] {sum(len(v) for v in groups.values())} products in {len(groups)} brands (brands without products skipped)")
    return groups


# ============================================================ SECTION 7: matching one product to a shop (match_one)
# Barcode first, then brand + name + size + type + gender score (MATCH_THRESHOLD).
# ---------------------------------------------------------------- matching
# match_one() is shared: the old /samawa/run and the new /competitor/match-samawa both use it.
def pick_by_size(entries, size):
    """From several variants of one Samawa product, pick the one with the same ml size (else the first)."""
    dlog("[pick_by_size] choosing variant by size")
    if size:
        for e in entries:
            if e["size"] and abs(e["size"] - size) <= 0.5:
                return e
    return entries[0]


# A barcode match is only accepted when the perfume names share at least this much (0 = no word in common).
# "Outlands" vs "Reasons" = 0.0 -> refused, the name match then finds the right product.
BARCODE_MIN_NAME = 0.3
# Name match when BOTH barcodes are known and DIFFERENT: only accepted when the names are (almost) the same.
# Below this -> no match, the product becomes a SUGGESTION (OK / Not OK) instead.
# "Scent Of Peace For Him" vs "Scent Of Peace Natura" (other barcode) = 0.9 -> suggestion, not a link.
# 2026-11-05 user: Roberto Cavalli Serpentine 100ml Parfum (ours 3607347734444) was LINKED to Brands Perfume /
# V Perfumes Serpentine (8052464898299) = different products with the same name (score 1.0).
# -> 1.01 = a name can never beat a different barcode: both barcodes known + different -> SUGGESTION only (OK / Not OK).
BARCODE_CONFLICT_MIN = 1.01


def match_one(fields, brand, brand_entries, by_barcode, trust_barcode=False):
    """THE MATCHING RULES - find ONE French Inventories product on the competitor site.

    fields        : our product (Product Name, Perfume Name, Size, Type, Category, Barcode)
    brand         : our brand name
    brand_entries : competitor products of the same brand (from build_index / sm_entries_from_db)
    by_barcode    : competitor products by barcode

    Steps:
      1. Remove impossible candidates: different ml size, or men vs women.
      2. Barcode: same barcode AND name looks right -> match.
         Even a "trusted" barcode (French Fragrance, V Perfumes) needs at least BARCODE_MIN_NAME of the perfume name
         in common: shops sometimes put one product's barcode on another (Amouage Outlands -> Reasons).
      3. Name: best name_score >= MATCH_THRESHOLD (0.85) -> match.
         EDP vs EDT costs -0.12, so it only matches if the name is almost perfect.
         Two different products with the same score -> "ambiguous" (no match, sent as suggestion).
         Their gift set / tester / refill / body product, while ours is not -> never linked by name, only a suggestion.
      4. Barcode check on the name match: our barcode and theirs both known but DIFFERENT -> only accepted
         when the name score >= BARCODE_CONFLICT_MIN (0.95), else no match + suggestion (another version of the
         perfume usually has its own barcode: "For Him" vs "Natura").

    Returns (match, method, score, guess)
      match  = competitor product or None
      method = "barcode" / "fuzzy" / reason for no match (e.g. "low score (...)")
      guess  = best candidate when there is no match (becomes the SUGGESTION link)
    """
    product_name = as_text(fields.get(F_PRODUCT))
    fi_size = parse_size(fields.get(F_SIZE)) or parse_size(product_name)
    fi_type = detect_type(norm_text(fields.get(F_TYPE))) or detect_type(norm_text(product_name))
    fi_gender = detect_gender(norm_text(fields.get(F_CATEGORY)))
    brand_tokens = tokens(norm_text(brand))
    fi_tokens = tokens(norm_text(fields.get(F_PERFUME) or product_name)) - brand_tokens

    def score(e):
        # returns None when the candidate is impossible (wrong size / type / gender)
        dlog(f"[score] candidate {e.get('title')!r}")
        if fi_size and (not e["size"] or abs(e["size"] - fi_size) > 0.5):
            return None
        if fi_gender and e["gender"] and "unisex" not in (fi_gender, e["gender"]) and fi_gender != e["gender"]:
            return None
        s = name_score(fi_tokens, e["tokens"] - brand_tokens)
        if fi_type and e["type"] and fi_type != e["type"]:
            s -= 0.12   # EDT vs EDP: allowed only if the name is a near-perfect match
        return round(s, 3)

    def method(base, e):
        dlog(f"[method] {base} -> {e.get('title')!r}")
        return f"{base}(type {fi_type}->{e['type']})" if fi_type and e["type"] and fi_type != e["type"] else base

    # QA FIX M2 (2026-12-01, user: "fix M2"): EDT (or Cologne) vs another type is a DIFFERENT product -> never
    # LINKED by name, however good the name is (before, a perfect name 1.0 - 0.12 = 0.88 still beat 0.85).
    # It can still come back as a SUGGESTION (OK / Not OK). EDP vs Parfum vs Extrait keep the -0.12 only: shops
    # mix those words up for the same bottle. Barcode matches are not changed by this.
    def type_blocks(e):
        return bool(fi_type and e["type"] and fi_type != e["type"] and {fi_type, e["type"]} & {"edt", "edc"})

    # QA FIX D3 (2026-12-30): "La Vie Est Belle Tester" / "... Set 100ml + 15ml" was linked to our normal bottle (0.92).
    # Only this direction: OUR tester may still follow the price of the normal bottle (as before). Barcode matches and
    # links confirmed with OK / set by an admin are not changed.
    our_kind = special_kind(f"{product_name} {as_text(fields.get(F_KIND))}")

    def kind_blocks(e):
        return special_kind(e.get("title")) - our_kind

    scored = [(s, e) for e in brand_entries if (s := score(e)) is not None]
    scored.sort(key=lambda x: x[0], reverse=True)
    top = scored[0][0] if scored else 0.0

    # 1) barcode - trusted only if it passes size/type/gender AND no other product has a better name
    bc = norm_barcode(fields.get(F_BARCODE))
    if bc and bc in by_barcode:
        e = by_barcode[bc]
        s = score(e)
        if s is not None and ((not fi_tokens) or (trust_barcode and s >= BARCODE_MIN_NAME)
                              or (s >= 0.6 and s >= top - 0.001)):
            return e, method("barcode", e), s, None
        log(f"[BARCODE-REJECT] {product_name} -> barcode points to '{e['title']}' (name score={s}, "
            f"{'trusted shop, ' if trust_barcode else ''}name does not agree) -> using name match instead")

    # 2) fuzzy
    if not fi_tokens:
        return None, "no name tokens", 0.0, None
    if not scored:
        return None, "no candidate with same size/type/gender", 0.0, None
    blocked = scored[0]                                  # best candidate overall (maybe another type)
    scored = [(s, e) for s, e in scored if not type_blocks(e)]
    if not scored:
        log(f"[TYPE-BLOCK] {product_name} -> only '{blocked[1]['title']}' ({blocked[1]['type']} vs ours {fi_type}) "
            f"-> not linked, suggestion only")
        return None, f"type differs (best: {blocked[1]['title']})", blocked[0], blocked[1]
    blocked = scored[0]                                  # QA FIX D3: best one of the right type (maybe a set / tester)
    scored = [(s, e) for s, e in scored if not kind_blocks(e)]
    if blocked[0] >= MATCH_THRESHOLD and (not scored or scored[0][0] < MATCH_THRESHOLD):
        kind = ", ".join(sorted(kind_blocks(blocked[1])))
        if kind:
            log(f"[KIND-BLOCK] {product_name} -> '{blocked[1]['title']}' is a {kind}, ours is not "
                f"-> not linked, suggestion only")
            return None, f"{kind} (best: {blocked[1]['title']})", blocked[0], blocked[1]
    if not scored:
        return None, f"low score (best: {blocked[1]['title']})", blocked[0], blocked[1]
    best_score, best = scored[0]
    if best_score < MATCH_THRESHOLD:
        return None, f"low score (best: {best['title']})", best_score, best
    tied = [e for s, e in scored if s >= best_score - 0.02]
    if len({e["handle"] for e in tied}) > 1:
        if all(name_score(fi_tokens, e["tokens"] - brand_tokens) >= 0.95 for e in tied):
            # Samawa has duplicate listings of the same perfume -> prefer in stock, then cheapest
            best = sorted(tied, key=lambda e: (not e["available"], e["price"]))[0]
            log(f"[DUPLICATE] {product_name}: {len(tied)} listings, picked '{best['title']}'")
        else:
            return None, f"ambiguous ({tied[0]['title']} | {tied[1]['title']})", best_score, tied[0]
    # 4) barcode check: both barcodes known and different -> the name must be (almost) the same
    if bc and best.get("barcode") and best["barcode"] != bc and best_score < BARCODE_CONFLICT_MIN:
        log(f"[BARCODE-CONFLICT] {product_name} -> '{best['title']}' has another barcode "
            f"({best['barcode']} vs ours {bc}), name score {best_score} < {BARCODE_CONFLICT_MIN} -> suggestion only")
        return None, f"barcode differs (best: {best['title']})", best_score, best
    return best, method("fuzzy", best), best_score, None


def run_match(brands, rematch=False, fi_groups=None):
    """OLD /samawa/run: downloads Samawa + reads Airtable, matches, but only LOGS the result (saves nothing).
    Replaced by /competitor/load-fi + /competitor/match-samawa. Kept for reference."""
    started = time.time()
    batches = [brands[i:i + BATCH_SIZE] for i in range(0, len(brands), BATCH_SIZE)]
    log(f"[RUN] rematch={rematch} | {len(brands)} brands in {len(batches)} batches of {BATCH_SIZE}")
    summary = {"brands": len(brands), "rematch": rematch, "batches_done": 0, "batches_total": len(batches),
               "matched_barcode": 0, "matched_fuzzy": 0, "existing_link_refreshed": 0, "link_gone": 0,
               "unmatched": 0, "created": 0, "updated": 0, "unmatched_list": []}
    state["last_summary"] = summary          # live progress in /samawa/status

    # 1) things downloaded ONCE for the whole run
    state["catalog_incomplete"] = False
    log("[SAMAWA] Downloading full catalog from products.json ...")
    base_entries, base_barcode, base_handle = build_index(fetch_paged("/products.json", "catalog", "products"))
    collections = fetch_paged("/collections.json", "collections", "collections")
    base_incomplete = state["catalog_incomplete"]

    comp_rows = at_list(COMP_TABLE, {"fields[]": [C_LINK_FI, C_URL]})
    comp_by_fi = {}
    for row in comp_rows:
        for fid in row.get("fields", {}).get(C_LINK_FI, []):
            comp_by_fi[fid] = row
    log(f"[COMP] {len(comp_rows)} existing Competitor rows")

    # 2) brands 10 by 10
    for bi, batch in enumerate(batches, 1):
        log(f"\n########## BATCH {bi}/{len(batches)}: {batch} ##########")
        state["catalog_incomplete"] = base_incomplete
        c_entries, c_barcode, c_handle = build_index(fetch_brand_collections(batch, collections))
        entries = base_entries + c_entries
        by_barcode = {**base_barcode, **c_barcode}
        by_handle = {**base_handle, **c_handle}
        safe_mode = state["catalog_incomplete"]
        if safe_mode:
            log("[SAFE-MODE] Samawa download incomplete -> will NOT clear links or untick stock in this batch")

        creates, updates = [], []
        for brand in batch:
            bkey, bnorm = key(brand), norm_text(brand)
            # vendor "Dior" also counts for brand "Christian Dior" (vendor name inside brand name)
            brand_entries = [e for e in entries if e["vendor_key"].startswith(bkey) or bnorm in e["title_norm"]
                             or (len(e["vendor_key"]) >= 4 and e["vendor_key"] in bkey)]
            recs = fi_groups[brand] if fi_groups is not None else fetch_fi_for_brand(brand)
            log(f"\n[BRAND] ===== {brand}: {len(recs)} products | {len(brand_entries)} Samawa variants =====")

            for rec in recs:
                fid, f = rec["id"], rec.get("fields", {})
                pname = as_text(f.get(F_PRODUCT)) or as_text(f.get(F_PERFUME))
                row = comp_by_fi.get(fid)
                existing_url = None if rematch else (row or {}).get("fields", {}).get(C_URL)

                # A) row already has a Samawa link (manual or earlier run) -> keep link, refresh price/stock
                if existing_url:
                    handle = urlparse(existing_url).path.rstrip("/").split("/products/")[-1]
                    found = by_handle.get(handle)
                    if found:
                        e = pick_by_size(found, parse_size(f.get(F_SIZE)) or parse_size(pname))
                        updates.append({"id": row["id"], "fields": samawa_fields(e)})
                        summary["existing_link_refreshed"] += 1
                        log(f"[REFRESH] {pname} -> AED {e['price']} | stock={e['available']}")
                    elif safe_mode:
                        log(f"[SAFE-MODE] {pname} -> handle '{handle}' not downloaded, left unchanged")
                    else:
                        updates.append({"id": row["id"], "fields": {C_STOCK: False}})
                        summary["link_gone"] += 1
                        log(f"[GONE] {pname} -> handle '{handle}' not in Samawa catalog, stock unticked")
                    continue

                # B) find a match
                e, method, score, guess = match_one(f, brand, brand_entries, by_barcode)
                note = {}
                if e:
                    summary["matched_barcode" if method.startswith("barcode") else "matched_fuzzy"] += 1
                    log(f"[MATCH:{method} {score}] {pname} -> {e['title']} | AED {e['price']} | stock={e['available']}")
                    sf = samawa_fields(e)
                    if SUGGESTIONS:
                        sf[C_SUGGEST] = None                             # matched -> clear old suggestion
                else:
                    summary["unmatched"] += 1
                    if len(summary["unmatched_list"]) < 300:
                        summary["unmatched_list"].append(f"{pname} | {method} | {score}")
                    log(f"[NO MATCH] {pname} | {method} | score={score}")
                    sf = {}
                    if SUGGESTIONS:
                        # best guess (score >= 0.5) so the team only needs to verify, not search
                        good = guess is not None and score >= 0.5
                        note = {C_SUGGEST: f"{SAMAWA_BASE}/products/{guess['handle']}" if good else None}

                if row:
                    if sf:
                        updates.append({"id": row["id"], "fields": sf})
                    elif rematch and not safe_mode:
                        # rematch: clear the old (possibly wrong) link
                        updates.append({"id": row["id"], "fields": {C_URL: None, C_PRICE: None, C_STOCK: False, **note}})
                    elif note:
                        updates.append({"id": row["id"], "fields": note})
                else:
                    creates.append({"fields": {C_NAME: pname, C_LINK_FI: [fid], **sf, **note}})

        # Airtable upload removed - results only in logs and /samawa/status
        log(f"\n[NO-UPLOAD] Batch {bi}/{len(batches)}: {len(creates)} new + {len(updates)} updated rows NOT sent to Airtable")
        summary["created"] += len(creates)
        summary["updated"] += len(updates)
        summary["batches_done"] = bi
        summary["seconds"] = round(time.time() - started, 1)
        log(f"[BATCH DONE] {bi}/{len(batches)} | matched {summary['matched_barcode'] + summary['matched_fuzzy']} "
            f"| unmatched {summary['unmatched']} | {summary['seconds']}s")
        time.sleep(5)   # small pause between batches (gentle on Samawa)

    summary["catalog_incomplete"] = base_incomplete
    summary["seconds"] = round(time.time() - started, 1)
    log(f"[DONE] {summary}")
    return summary



# ============================================================ SECTION 8: competitor table in Postgres (columns = CT_CREATE)
# New column = one 'ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS ...' line in CT_CREATE.
# ================================================================ COMPETITOR TABLE (Postgres)  <- NEW FLOW
# Step 1: /competitor/load-fi       -> all French Inventories products -> competitor_table
# Step 2: /competitor/match-samawa  -> match every product to samawa_catalog -> link, price, stock, suggestion
# Step 3: /competitor/match-ff      -> same for French Fragrance (french_fragrance_catalog) -> ff_* columns
# Step 4: /competitor/match-vp      -> same for V Perfumes (vperfumes_catalog) -> vp_* columns
#
# competitor_table = ONE row per French Inventories product:
#   fi_record_id           Airtable record id of the product (never changes -> used to update the right row)
#   french_inventory_code  Item ID, e.g. "ADP1018/ Acqua Di Parma Ambra 180 ml EDP Perfume"
#   sku, product_name, uae_price
#   brand, barcode, perfume_name   (not shown on the page, only used for matching)
#   samawa_link / samawa_price / samawa_stock   filled when a match is found
#   samawa_suggestion      best guess link when NO match (team checks it by hand)
#   samawa_method / samawa_score   why it matched or not (e.g. "fuzzy" 0.92, "low score" 0.61)
#   ff_link / ff_price / ff_stock / ff_suggestion / ff_method / ff_score   same, for French Fragrance
#   bp_link / bp_price / bp_stock   Branded Perfume  - taken from the French Fragrance match (same products)
#   es_link / es_price / es_stock   Essenzi          - taken from the French Fragrance match (same products)
#   vp_link / vp_price / vp_stock / vp_suggestion / vp_method / vp_score   V Perfumes (own matching, barcode first)
#   aj_link / aj_price / aj_stock / aj_suggestion / aj_method / aj_score   Al Injaz Perfumes (same way)
#   on_link / on_price / on_stock / on_suggestion / on_method / on_score   Ounass (brand cleaned, name match)
#   am_link / am_price / am_stock / am_suggestion / am_method / am_score   Amberiya (Shopify vendor = brand)
#   ng_link / ng_price / ng_stock / ng_suggestion / ng_method / ng_score   Niche Gallerie (brand inside the name)
#   pd_link / pd_price / pd_stock / pd_suggestion / pd_method / pd_score   Perfume Dubai (Shopify vendor = brand)
#   mh_link / mh_price / mh_stock / mh_suggestion / mh_method / mh_score   MHG Boutique (Shopify vendor = brand)
#   ep_link / ep_price / ep_stock / ep_suggestion / ep_method / ep_score   Emirates Pride (Shopify, menu Brands)
#   an_link / an_price / an_stock / an_suggestion / an_method / an_score   Anfasic (Shopify, menu Brands)
#   kh_link / kh_price / kh_stock / kh_suggestion / kh_method / kh_score   Khaltat (Shopify, menu Brands Store)
#   oe_link / oe_price / oe_stock / oe_suggestion / oe_method / oe_score   Oud Elite (Shopify, menu Brands Store)
#   br_link / br_price / br_stock / br_suggestion / br_method / br_score   Brands Perfume (Shopify, brandsperfume.com)
#   aq_link / aq_price / aq_stock / aq_suggestion / aq_method / aq_score   Abdul Samad Al Qurashi (menu Brands Store)
#   ao_link / ao_price / ao_stock / ao_suggestion / ao_method / ao_score   Arabian Oud (menu Brands Store)
#   jz_link / jz_price / jz_stock / jz_suggestion / jz_method / jz_score   Al Jazeera Perfumes (menu Brands Store)
#   jm_link / jm_price / jm_stock / jm_suggestion / jm_method / jm_score   Ajmal (menu Brands Store)
#   ah_link / ah_price / ah_stock / ah_suggestion / ah_method / ah_score   Al Haramain (menu Brands Store)
#   rf_link / rf_price / rf_stock / rf_suggestion / rf_method / rf_score   Reef Perfumes (menu Brands Store)
#   <shop>_title           the competitor's own product name (shown as the link text on the page)
#   our_link / our_title   OUR product page on fragrantsouq.com (matched by SKU) - /competitor/load-our-links
#   <shop>_confirmed       TRUE = suggestion accepted with "OK" -> later match runs keep this link
#   <shop>_rejected        link refused with "Not OK" -> never suggested again for this product
#   least_price            lowest price: ours (always) + every shop that has it IN STOCK, VAT included
#   least_priced_website   who has that price; ties are all listed, e.g. "Fragrant Souq, Samawa"
#   suggested_price        lowest IN-STOCK COMPETITOR price (ours not included) minus the Auto discount rate
#                          saved in Settings -> Auto discount rate (e.g. 2.5% : 100 -> 97.5 -> 98)
import psycopg2
import psycopg2.extras
from psycopg2.extras import execute_values

F_ITEM_ID = "Item ID"          # French Inventories fields (in addition to F_BRAND, F_BARCODE ... above)
F_SKU = "SKU"
F_UAE_PRICE = "UAE Price"

# Creates the table the first time; "ADD COLUMN IF NOT EXISTS" adds new columns later without losing data
CT_CREATE = """
CREATE TABLE IF NOT EXISTS competitor_table (
    id SERIAL PRIMARY KEY,
    fi_record_id TEXT UNIQUE NOT NULL,
    updated_at TIMESTAMP DEFAULT NOW()
);
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS french_inventory_code TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS sku TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS product_name TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS uae_price NUMERIC(10,2);
-- TRUE = our UAE price was set by OUR website straight in Shopify ('Update price' / Item Master Edit), not in
-- Airtable -> loading from Airtable (CT_UPSERT_FI) keeps it. Back to FALSE when a price is written to Airtable.
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS uae_price_website BOOLEAN DEFAULT FALSE;
-- AUTO price last SENT TO AIRTABLE (2026-11-24, user: "now only do the price correction in competitor table"):
-- uae_price = the REAL Shopify price (save_our_shopify_prices) and AUTO no longer overwrites it; AUTO compares the
-- suggested price with this column instead (else it would resend the same ~700 products after every run).
-- First time: filled with the suggested price of the automatic brands (today's AUTO run had sent exactly that).
DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                 WHERE table_name = 'competitor_table' AND column_name = 'auto_sent_price') THEN
    ALTER TABLE competitor_table ADD COLUMN auto_sent_price NUMERIC(10,2);
    IF to_regclass('brand_automation') IS NOT NULL THEN
      UPDATE competitor_table SET auto_sent_price = suggested_price
       WHERE suggested_price IS NOT NULL
         AND LOWER(brand) IN (SELECT LOWER(brand) FROM brand_automation WHERE auto);
    END IF;
  END IF;
END $$;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS website_edits JSONB;   -- Item Master Edit: fields kept on Airtable load (item_edit.py)
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS brand TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS barcode TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS perfume_name TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS samawa_link TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS samawa_price NUMERIC(10,2);
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS samawa_stock BOOLEAN DEFAULT FALSE;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS samawa_suggestion TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS samawa_method TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS samawa_score NUMERIC(5,3);
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS ff_link TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS ff_price NUMERIC(10,2);
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS ff_stock BOOLEAN DEFAULT FALSE;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS ff_suggestion TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS ff_method TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS ff_score NUMERIC(5,3);
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS bp_link TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS bp_price NUMERIC(10,2);
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS bp_stock BOOLEAN DEFAULT FALSE;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS es_link TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS es_price NUMERIC(10,2);
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS es_stock BOOLEAN DEFAULT FALSE;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS vp_link TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS vp_price NUMERIC(10,2);
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS vp_stock BOOLEAN DEFAULT FALSE;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS vp_suggestion TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS vp_method TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS vp_score NUMERIC(5,3);
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS samawa_title TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS ff_title TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS bp_title TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS es_title TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS vp_title TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS samawa_confirmed BOOLEAN DEFAULT FALSE;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS ff_confirmed BOOLEAN DEFAULT FALSE;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS vp_confirmed BOOLEAN DEFAULT FALSE;
-- Branded Perfume / Essenzi link set by an admin (link_edit.py) -> no longer follows French Fragrance
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS bp_confirmed BOOLEAN DEFAULT FALSE;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS es_confirmed BOOLEAN DEFAULT FALSE;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS samawa_rejected TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS ff_rejected TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS vp_rejected TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS aj_link TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS aj_price NUMERIC(10,2);
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS aj_stock BOOLEAN DEFAULT FALSE;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS aj_suggestion TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS aj_method TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS aj_score NUMERIC(5,3);
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS aj_title TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS aj_confirmed BOOLEAN DEFAULT FALSE;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS aj_rejected TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS on_link TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS on_price NUMERIC(10,2);
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS on_stock BOOLEAN DEFAULT FALSE;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS on_suggestion TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS on_method TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS on_score NUMERIC(5,3);
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS on_title TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS on_confirmed BOOLEAN DEFAULT FALSE;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS on_rejected TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS am_link TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS am_price NUMERIC(10,2);
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS am_stock BOOLEAN DEFAULT FALSE;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS am_suggestion TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS am_method TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS am_score NUMERIC(5,3);
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS am_title TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS am_confirmed BOOLEAN DEFAULT FALSE;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS am_rejected TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS ng_link TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS ng_price NUMERIC(10,2);
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS ng_stock BOOLEAN DEFAULT FALSE;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS ng_suggestion TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS ng_method TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS ng_score NUMERIC(5,3);
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS ng_title TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS ng_confirmed BOOLEAN DEFAULT FALSE;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS ng_rejected TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS pd_link TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS pd_price NUMERIC(10,2);
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS pd_stock BOOLEAN DEFAULT FALSE;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS pd_suggestion TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS pd_method TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS pd_score NUMERIC(5,3);
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS pd_title TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS pd_confirmed BOOLEAN DEFAULT FALSE;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS pd_rejected TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS mh_link TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS mh_price NUMERIC(10,2);
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS mh_stock BOOLEAN DEFAULT FALSE;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS mh_suggestion TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS mh_method TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS mh_score NUMERIC(5,3);
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS mh_title TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS mh_confirmed BOOLEAN DEFAULT FALSE;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS mh_rejected TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS ep_link TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS ep_price NUMERIC(10,2);
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS ep_stock BOOLEAN DEFAULT FALSE;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS ep_suggestion TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS ep_method TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS ep_score NUMERIC(5,3);
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS ep_title TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS ep_confirmed BOOLEAN DEFAULT FALSE;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS ep_rejected TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS an_link TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS an_price NUMERIC(10,2);
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS an_stock BOOLEAN DEFAULT FALSE;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS an_suggestion TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS an_method TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS an_score NUMERIC(5,3);
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS an_title TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS an_confirmed BOOLEAN DEFAULT FALSE;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS an_rejected TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS kh_link TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS kh_price NUMERIC(10,2);
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS kh_stock BOOLEAN DEFAULT FALSE;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS kh_suggestion TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS kh_method TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS kh_score NUMERIC(5,3);
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS kh_title TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS kh_confirmed BOOLEAN DEFAULT FALSE;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS kh_rejected TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS oe_link TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS oe_price NUMERIC(10,2);
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS oe_stock BOOLEAN DEFAULT FALSE;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS oe_suggestion TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS oe_method TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS oe_score NUMERIC(5,3);
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS oe_title TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS oe_confirmed BOOLEAN DEFAULT FALSE;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS oe_rejected TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS br_link TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS br_price NUMERIC(10,2);
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS br_stock BOOLEAN DEFAULT FALSE;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS br_suggestion TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS br_method TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS br_score NUMERIC(5,3);
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS br_title TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS br_confirmed BOOLEAN DEFAULT FALSE;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS br_rejected TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS aq_link TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS aq_price NUMERIC(10,2);
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS aq_stock BOOLEAN DEFAULT FALSE;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS aq_suggestion TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS aq_method TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS aq_score NUMERIC(5,3);
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS aq_title TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS aq_confirmed BOOLEAN DEFAULT FALSE;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS aq_rejected TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS ao_link TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS ao_price NUMERIC(10,2);
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS ao_stock BOOLEAN DEFAULT FALSE;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS ao_suggestion TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS ao_method TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS ao_score NUMERIC(5,3);
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS ao_title TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS ao_confirmed BOOLEAN DEFAULT FALSE;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS ao_rejected TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS jz_link TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS jz_price NUMERIC(10,2);
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS jz_stock BOOLEAN DEFAULT FALSE;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS jz_suggestion TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS jz_method TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS jz_score NUMERIC(5,3);
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS jz_title TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS jz_confirmed BOOLEAN DEFAULT FALSE;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS jz_rejected TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS jm_link TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS jm_price NUMERIC(10,2);
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS jm_stock BOOLEAN DEFAULT FALSE;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS jm_suggestion TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS jm_method TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS jm_score NUMERIC(5,3);
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS jm_title TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS jm_confirmed BOOLEAN DEFAULT FALSE;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS jm_rejected TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS ah_link TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS ah_price NUMERIC(10,2);
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS ah_stock BOOLEAN DEFAULT FALSE;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS ah_suggestion TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS ah_method TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS ah_score NUMERIC(5,3);
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS ah_title TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS ah_confirmed BOOLEAN DEFAULT FALSE;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS ah_rejected TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS rf_link TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS rf_price NUMERIC(10,2);
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS rf_stock BOOLEAN DEFAULT FALSE;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS rf_suggestion TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS rf_method TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS rf_score NUMERIC(5,3);
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS rf_title TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS rf_confirmed BOOLEAN DEFAULT FALSE;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS rf_rejected TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS our_link TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS our_title TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS our_stock BOOLEAN;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS our_stock_qty INTEGER;   -- stock number on fragrantsouq.com (Shopify admin)
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS least_price NUMERIC(10,2);
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS least_priced_website TEXT;
ALTER TABLE competitor_table ADD COLUMN IF NOT EXISTS suggested_price NUMERIC(10,2);
CREATE INDEX IF NOT EXISTS idx_ct_sku ON competitor_table (sku);
CREATE INDEX IF NOT EXISTS idx_ct_brand ON competitor_table (brand);
""" + price_limits.LIMITS_CREATE + skip_auto.SKIP_CREATE   # LOP / MOP columns (price_limits.py) + no_auto (skip_auto.py)

# Step 1 save: new product -> insert, existing product (same fi_record_id) -> update its details.
# Samawa columns are NOT touched here, so re-running step 1 keeps the match results.
CT_UPSERT_FI = """
INSERT INTO competitor_table
    (fi_record_id, french_inventory_code, sku, product_name, uae_price,
     brand, barcode, perfume_name)
VALUES %s
ON CONFLICT (fi_record_id) DO UPDATE SET
    -- website_edits (item_edit.py, 2026-11-06): fields changed in Item Master -> Edit are KEPT (Airtable's old value
    -- came back on the next Airtable load / Brands Refresh: user "edit in item master ... not updating competitor table")
    french_inventory_code = CASE WHEN competitor_table.website_edits ? 'product_name'
                                 THEN competitor_table.french_inventory_code ELSE EXCLUDED.french_inventory_code END,
    sku          = EXCLUDED.sku,
    product_name = CASE WHEN competitor_table.website_edits ? 'product_name'
                        THEN competitor_table.product_name ELSE EXCLUDED.product_name END,
    uae_price    = CASE WHEN competitor_table.uae_price_website THEN competitor_table.uae_price
                        ELSE EXCLUDED.uae_price END,          -- price set in Shopify by our website: keep it
    brand        = CASE WHEN competitor_table.website_edits ? 'brand'
                        THEN competitor_table.brand ELSE EXCLUDED.brand END,
    barcode      = CASE WHEN competitor_table.website_edits ? 'barcode'
                        THEN competitor_table.barcode ELSE EXCLUDED.barcode END,
    perfume_name = EXCLUDED.perfume_name,
    updated_at   = NOW();
"""

def ct_update_sql(prefix):
    """Save query for one shop: updates only that shop's columns (samawa_* or ff_*) of many rows at once."""
    log(f"[CT-SAVE-SQL] Building save query for shop prefix '{prefix}'")
    return f"""
UPDATE competitor_table AS c SET
    {prefix}_link       = v.link,
    {prefix}_price      = v.price::numeric,
    {prefix}_stock      = v.stock::boolean,
    {prefix}_suggestion = v.suggestion,
    {prefix}_method     = v.method,
    {prefix}_score      = v.score::numeric,
    {prefix}_title      = v.title,
    updated_at          = NOW()
FROM (VALUES %s) AS v(fi_record_id, link, price, stock, suggestion, method, score, title)
WHERE c.fi_record_id = v.fi_record_id;
"""


def pg_conn():
    """Open a connection to the Postgres database french_fragrance_db."""
    url = os.environ.get("FF_DATABASE_URL")
    if not url:
        raise RuntimeError("FF_DATABASE_URL is not set")
    log(f"[PG] Opening connection to {DB_NAME}")              # real name from FF_DATABASE_URL
    return psycopg2.connect(url, sslmode="require")


def first_text(v):
    """Airtable lookups / multi-selects come back as lists -> first value as text."""
    dlog(f"[first_text] {str(v)[:60]!r}")
    if isinstance(v, list):
        v = v[0] if v else None
    if v is None:
        return None
    v = str(v).strip()
    return v or None


def first_number(v):
    """Airtable number / currency / lookup -> number with 2 decimals (None if empty)."""
    dlog(f"[first_number] {str(v)[:60]!r}")
    if isinstance(v, list):
        v = v[0] if v else None
    try:
        return round(float(v), 2) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


# ============================================================ SECTION 9: load our products (French Inventories -> competitor_table)
# /competitor/load-fi
# ---------------------------------------------------------------- step 1: French Inventories -> Postgres
def ct_load_fi(only_brands=None, least=True):
    """STEP 1 - copy ALL French Inventories products from Airtable into competitor_table.
    only_brands = list of brand names -> only those brands' products are saved (Brands page -> Refresh).
    least=False -> least / suggested price NOT recalculated here (the caller does it once at the end).

    1. Read the brands table (Brand in French Inventories is a link, so we need id -> brand name).
    2. Read every French Inventories product (Item ID, SKU, Product Name, UAE Price, Brand, Barcode, Perfume Name).
    3. Save them in Postgres, 500 at a time (insert new / update existing).
    """
    started = time.time()
    summary = {"step": "load-fi", "products": 0, "without_brand": 0, "bad_price": []}
    state["last_summary"] = summary
    if not AIRTABLE_ON:
        return ct_load_from_item_master(summary, started, only_brands, least)

    # brand record id -> brand name (Brand in French Inventories is a linked field)
    brand_names = {}
    for r in at_list(BRANDS_TABLE, {"fields[]": [BRANDS_NAME_FIELD]}):
        name = as_text(r.get("fields", {}).get(BRANDS_NAME_FIELD)).strip()
        if name:
            brand_names[r["id"]] = name
    log(f"[CT-LOAD] {len(brand_names)} brands read from '{BRANDS_TABLE}'")

    log("[CT-LOAD] Reading all French Inventories products from Airtable ...")
    recs = at_list(FI_TABLE, {"fields[]": [F_ITEM_ID, F_SKU, F_PRODUCT, F_UAE_PRICE, F_BRAND, F_BARCODE,
                                           F_PERFUME]})
    log(f"[CT-LOAD] {len(recs)} French Inventories records downloaded")

    rows = []
    for rec in recs:
        f = rec.get("fields", {})
        brand = next((brand_names[b] for b in (f.get(F_BRAND) or []) if b in brand_names), None)
        if not brand:
            summary["without_brand"] += 1

        # A price of 1,000,000+ is a typing mistake in Airtable (usually a barcode in the price field).
        # Save it as empty instead of crashing, and list it so it can be fixed in French Inventories.
        uae_price = first_number(f.get(F_UAE_PRICE))
        if uae_price is not None and abs(uae_price) >= 1_000_000:
            item_id = first_text(f.get(F_ITEM_ID))
            log(f"[CT-LOAD] WRONG UAE PRICE {uae_price} for '{item_id}' -> saved as empty, please fix in Airtable")
            summary["bad_price"].append(f"{item_id} | {uae_price}")
            uae_price = None

        rows.append((
            rec["id"], first_text(f.get(F_ITEM_ID)), first_text(f.get(F_SKU)), first_text(f.get(F_PRODUCT)),
            uae_price, brand, first_text(f.get(F_BARCODE)), first_text(f.get(F_PERFUME)),
        ))

    if only_brands:                               # Brands page -> Refresh one brand: keep only its products
        wanted = {b.strip().lower() for b in only_brands}
        rows = [r for r in rows if (r[5] or "").strip().lower() in wanted]
        log(f"[CT-LOAD] Only brands {sorted(wanted)}: {len(rows)} products to save")
    conn = pg_conn()
    cur = conn.cursor()
    try:
        log("[CT-LOAD] Creating / updating competitor_table columns")
        cur.execute(CT_CREATE)
        conn.commit()
        # deleted on the Item Master page (item_master.py Delete, 2026-11-06: also off the Competitor table) ->
        # NOT loaded again from Airtable
        cur.execute("SELECT to_regclass('item_master_deleted') IS NOT NULL")
        if cur.fetchone()[0]:
            cur.execute("SELECT fi_record_id FROM item_master_deleted")
            gone = {r[0] for r in cur.fetchall()}
            if gone:
                before = len(rows)
                rows = [r for r in rows if r[0] not in gone]
                log(f"[CT-LOAD] {before - len(rows)} products skipped: deleted on the Item Master page")
        for i in range(0, len(rows), 500):
            execute_values(cur, CT_UPSERT_FI, rows[i:i + 500])
            conn.commit()
            summary["products"] = min(i + 500, len(rows))
            log(f"[CT-LOAD] Saved {summary['products']}/{len(rows)} products")
    finally:
        cur.close()
        conn.close()

    summary["seconds"] = round(time.time() - started, 1)
    log(f"[CT-LOAD DONE] {summary}")
    if least:
        summary["least"] = ct_update_least()      # our UAE prices may have changed -> recalculate least price
    return summary


def ct_load_from_item_master(summary, started, only_brands=None, least=True):
    """AIRTABLE=off: our products come from ITEM MASTER (our database) instead of Airtable - same columns, same
    rules (edited fields kept, deleted products not loaded again). french_inventory_code = 'SKU/Product name'."""
    conn = pg_conn()
    cur = conn.cursor()
    try:
        cur.execute(CT_CREATE)
        conn.commit()
        cur.execute("SELECT fi_record_id, sku, product_name, uae_price, brand, barcode, perfume_name FROM item_master")
        rows = []
        for fid, sku, pname, price, brand, barcode, perfume in cur.fetchall():
            if not brand:
                summary["without_brand"] += 1
            code = "/".join(x for x in ((sku or "").strip(), (pname or "").strip()) if x) or None
            rows.append((fid, code, sku, pname, price, brand, barcode, perfume))
        if only_brands:
            wanted = {b.strip().lower() for b in only_brands}
            rows = [r for r in rows if (r[5] or "").strip().lower() in wanted]
        cur.execute("SELECT to_regclass('item_master_deleted') IS NOT NULL")
        if cur.fetchone()[0]:
            cur.execute("SELECT fi_record_id FROM item_master_deleted")
            gone = {r[0] for r in cur.fetchall()}
            rows = [r for r in rows if r[0] not in gone]
        for i in range(0, len(rows), 500):
            execute_values(cur, CT_UPSERT_FI, rows[i:i + 500])
            conn.commit()
            summary["products"] = min(i + 500, len(rows))
        log(f"[CT-LOAD] Airtable OFF -> {len(rows)} products from Item Master into competitor_table")
    finally:
        cur.close()
        conn.close()
    summary["source"] = "item_master"
    summary["seconds"] = round(time.time() - started, 1)
    log(f"[CT-LOAD DONE] {summary}")
    if least:
        summary["least"] = ct_update_least()
    return summary


# ============================================================ SECTION 10: match our products to each competitor shop
# Each shop: *_entries_from_db() reads its table, SHOPS lists them, ct_match_shop() matches + saves price/stock.
# ---------------------------------------------------------------- step 2 / 3: match to a competitor shop
def sm_entries_from_db(cur):
    """samawa_catalog rows -> same entry format build_index() makes, so match_one() works unchanged."""
    cur.execute("SELECT product_url, gtin, brand, name, price, stock, volume FROM samawa_catalog "
                "WHERE stock <> 'Not on site'")
    entries, by_barcode = [], {}
    for url, gtin, brand, name, price, stock, volume in cur.fetchall():
        name = name or ""
        full_n = norm_text(name)
        e = {
            "handle": urlparse(url or "").path.rstrip("/").split("/products/")[-1],
            "url": url,
            "title": name,
            "vendor_key": key(brand),
            "title_key": key(name),
            "title_norm": full_n,
            "size": parse_size(volume) or parse_size(name),
            "type": detect_type(full_n),
            "gender": detect_gender(full_n),
            "tokens": tokens(norm_text(re.split(r"\s-\s|,", name)[0])),   # drop " - 100ml" variant part
            "price": float(price or 0),
            "available": stock == "In stock",
        }
        entries.append(e)
        bc = norm_barcode(gtin)
        if bc:
            by_barcode[bc] = e
            e["barcode"] = bc                     # used by match_one: barcode differs -> no name match
    log(f"[CT-MATCH] {len(entries)} Samawa variants loaded from samawa_catalog | {len(by_barcode)} with barcode")
    return entries, by_barcode


def ff_entries_from_db(cur):
    """french_fragrance_catalog rows -> same entry format as Samawa, so match_one() works unchanged.
    French Fragrance has no brand column: the brand is found inside the product name instead."""
    cur.execute("SELECT product_url, gtin, name, COALESCE(price_inc_tax, price), stock, volume "
                "FROM french_fragrance_catalog")
    entries, by_barcode = [], {}
    for url, gtin, name, price, stock, volume in cur.fetchall():
        name = name or ""
        full_n = norm_text(name)
        e = {
            "handle": (url or "").rstrip("/"),
            "url": url,
            "title": name,
            "vendor_key": "",                     # no brand column -> brand is matched in title_norm
            "title_key": key(name),
            "title_norm": full_n,
            "size": parse_size(volume) or parse_size(name),
            "type": detect_type(full_n),
            "gender": detect_gender(full_n),
            "tokens": tokens(norm_text(re.split(r"\s-\s|,", name)[0])),
            "price": float(price or 0),           # price including 5% VAT when available
            "available": stock == "In stock",
        }
        entries.append(e)
        bc = norm_barcode(gtin)
        if bc:
            by_barcode[bc] = e
            e["barcode"] = bc                     # used by match_one: barcode differs -> no name match
    log(f"[CT-MATCH] {len(entries)} French Fragrance products loaded from french_fragrance_catalog "
        f"| {len(by_barcode)} with GTIN")
    return entries, by_barcode


def vp_entries_from_db(cur):
    """vperfumes_catalog rows -> same entry format, so match_one() works unchanged.
    V Perfumes has no brand column (brand is at the start of the name) and its sku = barcode (gtin)."""
    cur.execute("SELECT to_regclass('vperfumes_catalog')")
    if cur.fetchone()[0] is None:
        log("[CT-MATCH] vperfumes_catalog does not exist yet")
        return [], {}
    cur.execute("SELECT product_url, gtin, name, COALESCE(price_inc_tax, price), stock, volume "
                "FROM vperfumes_catalog WHERE COALESCE(stock, '') <> 'Not on site'")
    entries, by_barcode = [], {}
    for url, gtin, name, price, stock, volume in cur.fetchall():
        name = name or ""
        full_n = norm_text(name)
        e = {
            "handle": (url or "").rstrip("/"),
            "url": url,
            "title": name,
            "vendor_key": "",                     # no brand column -> brand is matched in title_norm
            "title_key": key(name),
            "title_norm": full_n,
            "size": parse_size(volume) or parse_size(name),
            "type": detect_type(full_n),
            "gender": detect_gender(full_n),
            "tokens": tokens(norm_text(re.split(r"\s-\s|,", name)[0])),
            "price": float(price or 0),           # price shown on V Perfumes (VAT included)
            "available": stock == "In stock",
        }
        entries.append(e)
        bc = norm_barcode(gtin)
        if bc:
            by_barcode[bc] = e
            e["barcode"] = bc                     # used by match_one: barcode differs -> no name match
    log(f"[CT-MATCH] {len(entries)} V Perfumes products loaded from vperfumes_catalog | {len(by_barcode)} with barcode")
    return entries, by_barcode


def aj_entries_from_db(cur):
    """alinjaz_catalog rows -> same entry format, so match_one() works unchanged.
    No brand column (brand is at the start of the name); gtin only when their SKU is a real barcode."""
    cur.execute("SELECT to_regclass('alinjaz_catalog')")
    if cur.fetchone()[0] is None:
        log("[CT-MATCH] alinjaz_catalog does not exist yet")
        return [], {}
    cur.execute("SELECT product_url, gtin, name, COALESCE(price_inc_tax, price), stock, volume "
                "FROM alinjaz_catalog WHERE COALESCE(stock, '') <> 'Not on site'")
    entries, by_barcode = [], {}
    for url, gtin, name, price, stock, volume in cur.fetchall():
        name = name or ""
        full_n = norm_text(name)
        e = {"handle": (url or "").rstrip("/"), "url": url, "title": name, "vendor_key": "",
             "title_key": key(name), "title_norm": full_n,
             "size": parse_size(volume) or parse_size(name), "type": detect_type(full_n),
             "gender": detect_gender(full_n), "tokens": tokens(norm_text(re.split(r"\s-\s|,", name)[0])),
             "price": float(price or 0), "available": stock == "In stock"}
        entries.append(e)
        bc = norm_barcode(gtin)
        if bc:
            by_barcode[bc] = e
            e["barcode"] = bc                     # used by match_one: barcode differs -> no name match
    log(f"[CT-MATCH] {len(entries)} Al Injaz products loaded from alinjaz_catalog | {len(by_barcode)} with barcode")
    return entries, by_barcode


# Ounass writes brands as "YSL Beauty", "TOM FORD BEAUTY", "Ajmal Perfumes" -> cleaned before matching
ON_BRAND_ALIASES = {"ysl": "Yves Saint Laurent", "d&g": "Dolce & Gabbana"}
ON_BRAND_SUFFIX = re.compile(r"\s+(beauty|fragrances?|parfums?|perfumes?|cosmetics)$", re.I)


def on_clean_brand(b):
    """'YSL Beauty' -> 'Yves Saint Laurent', 'TOM FORD BEAUTY' -> 'TOM FORD', 'Ajmal Perfumes' -> 'Ajmal'."""
    dlog(f"[on_clean_brand] Ounass brand {b!r}")
    b = (b or "").strip()
    if b.lower().startswith("parfums de") or b.lower().startswith("parfums "):
        return b                                          # 'Parfums de Marly' is the real brand name
    b = ON_BRAND_SUFFIX.sub("", b).strip()
    return ON_BRAND_ALIASES.get(b.lower(), b)


def on_entries_from_db(cur):
    """ounass_catalog rows -> same entry format. Title = cleaned brand + name (Ounass keeps them apart)."""
    cur.execute("SELECT to_regclass('ounass_catalog')")
    if cur.fetchone()[0] is None:
        log("[CT-MATCH] ounass_catalog does not exist yet")
        return [], {}
    cur.execute("SELECT product_url, brand, name, COALESCE(price_inc_tax, price), stock, volume "
                "FROM ounass_catalog WHERE COALESCE(stock, '') <> 'Not on site'")
    entries = []
    for url, brand, name, price, stock, volume in cur.fetchall():
        b = on_clean_brand(brand)
        title = f"{b} {name or ''}".strip()
        full_n = norm_text(title)
        entries.append({"handle": (url or "").rstrip("/"), "url": url, "title": title, "vendor_key": key(b),
                        "title_key": key(title), "title_norm": full_n,
                        "size": parse_size(volume) or parse_size(name), "type": detect_type(full_n),
                        "gender": detect_gender(full_n), "tokens": tokens(norm_text(re.split(r"\s-\s|,", title)[0])),
                        "price": float(price or 0), "available": stock == "In stock"})
    log(f"[CT-MATCH] {len(entries)} Ounass products loaded from ounass_catalog (no barcodes)")
    return entries, {}


def am_entries_from_db(cur, table="amberiya_catalog", label="Amberiya"):
    """amberiya_catalog rows -> same entry format as Samawa (Shopify: brand = vendor, name = title - size).
    Also used for Perfume Dubai (same Shopify columns): table="perfumedubai_catalog"."""
    cur.execute("SELECT to_regclass(%s)", (table,))
    if cur.fetchone()[0] is None:
        log(f"[CT-MATCH] {table} does not exist yet")
        return [], {}
    cur.execute("SELECT product_url, gtin, brand, name, COALESCE(price_inc_tax, price), stock, volume "
                f"FROM {table} WHERE COALESCE(stock, '') <> 'Not on site'")
    entries, by_barcode = [], {}
    for url, gtin, brand, name, price, stock, volume in cur.fetchall():
        name = name or ""
        full_n = norm_text(name)
        e = {"handle": url or "", "url": url, "title": f"{brand or ''} {name}".strip(), "vendor_key": key(brand),
             "title_key": key(name), "title_norm": full_n,
             "size": parse_size(volume) or parse_size(name), "type": detect_type(full_n),
             "gender": detect_gender(full_n + " " + norm_text(url)),        # gender is often only in the link
             "tokens": tokens(norm_text(re.split(r"\s-\s|,", name)[0])),   # drop " - 100ml" variant part
             "price": float(price or 0), "available": stock == "In stock"}
        entries.append(e)
        bc = norm_barcode(gtin)
        if bc:
            by_barcode[bc] = e
            e["barcode"] = bc                     # used by match_one: barcode differs -> no name match
    log(f"[CT-MATCH] {len(entries)} {label} variants loaded from {table} | {len(by_barcode)} with barcode")
    return entries, by_barcode


def pd_entries_from_db(cur):
    """perfumedubai_catalog rows (Shopify, same columns as Amberiya) -> entries for matching."""
    return am_entries_from_db(cur, "perfumedubai_catalog", "Perfume Dubai")


def mh_entries_from_db(cur):
    """mhgboutique_catalog rows (Shopify, same columns as Amberiya) -> entries for matching."""
    return am_entries_from_db(cur, "mhgboutique_catalog", "MHG Boutique")


def ep_entries_from_db(cur):
    """emiratespride_catalog rows (Shopify, same columns as Amberiya) -> entries for matching."""
    return am_entries_from_db(cur, "emiratespride_catalog", "Emirates Pride")


def an_entries_from_db(cur):
    """anfasic_catalog rows (Shopify, same columns as Amberiya) -> entries for matching."""
    return am_entries_from_db(cur, "anfasic_catalog", "Anfasic")


def kh_entries_from_db(cur):
    """khaltat_catalog rows (Shopify, same columns as Amberiya) -> entries for matching."""
    return am_entries_from_db(cur, "khaltat_catalog", "Khaltat")


def oe_entries_from_db(cur):
    """oudelite_catalog rows (Shopify, same columns as Amberiya) -> entries for matching."""
    return am_entries_from_db(cur, "oudelite_catalog", "Oud Elite")


def br_entries_from_db(cur):
    """brandsperfume_catalog rows (Shopify, same columns as Amberiya) -> entries for matching."""
    return am_entries_from_db(cur, "brandsperfume_catalog", "Brands Perfume")


def aq_entries_from_db(cur):
    """abdulsamad_catalog rows (same columns as Amberiya) -> entries for matching."""
    return am_entries_from_db(cur, "abdulsamad_catalog", "Abdul Samad Al Qurashi")


def ao_entries_from_db(cur):
    """arabianoud_catalog rows (same columns as Amberiya) -> entries for matching."""
    return am_entries_from_db(cur, "arabianoud_catalog", "Arabian Oud")


def jz_entries_from_db(cur):
    """aljazeera_catalog rows (same columns as Amberiya) -> entries for matching."""
    return am_entries_from_db(cur, "aljazeera_catalog", "Al Jazeera Perfumes")


def jm_entries_from_db(cur):
    """ajmal_catalog rows (same columns as Amberiya) -> entries for matching."""
    return am_entries_from_db(cur, "ajmal_catalog", "Ajmal")


def ah_entries_from_db(cur):
    """alharamain_catalog rows (same columns as Amberiya) -> entries for matching."""
    return am_entries_from_db(cur, "alharamain_catalog", "Al Haramain")


def rf_entries_from_db(cur):
    """reefperfumes_catalog rows (same columns as Amberiya) -> entries for matching."""
    return am_entries_from_db(cur, "reefperfumes_catalog", "Reef Perfumes")


def ng_entries_from_db(cur):
    """nichegallerie_catalog rows -> same entry format (WooCommerce like Al Injaz: brand is inside the name)."""
    cur.execute("SELECT to_regclass('nichegallerie_catalog')")
    if cur.fetchone()[0] is None:
        log("[CT-MATCH] nichegallerie_catalog does not exist yet")
        return [], {}
    cur.execute("SELECT product_url, gtin, name, COALESCE(price_inc_tax, price), stock, volume "
                "FROM nichegallerie_catalog WHERE COALESCE(stock, '') <> 'Not on site'")
    entries, by_barcode = [], {}
    for url, gtin, name, price, stock, volume in cur.fetchall():
        name = name or ""
        full_n = norm_text(name)
        e = {"handle": (url or "").rstrip("/"), "url": url, "title": name, "vendor_key": "",
             "title_key": key(name), "title_norm": full_n,
             "size": parse_size(volume) or parse_size(name), "type": detect_type(full_n),
             "gender": detect_gender(full_n), "tokens": tokens(norm_text(re.split(r"\s-\s|,", name)[0])),
             "price": float(price or 0), "available": stock == "In stock"}
        entries.append(e)
        bc = norm_barcode(gtin)
        if bc:
            by_barcode[bc] = e
            e["barcode"] = bc                     # used by match_one: barcode differs -> no name match
    log(f"[CT-MATCH] {len(entries)} Niche Gallerie products loaded from nichegallerie_catalog | {len(by_barcode)} with barcode")
    return entries, by_barcode


# One entry per competitor shop. To add a new shop later (e.g. V Perfumes):
#   1. load its products into a Postgres table, 2. write a loader like ff_entries_from_db,
#   3. add its columns to CT_CREATE, 4. add one entry here + one route below.
SHOPS = {
    "samawa": {"label": "Samawa", "prefix": "samawa", "loader": sm_entries_from_db,
               "empty_hint": "samawa_catalog is empty - run /samawa-catalog/run first",
               "trust_barcode": False},   # Samawa SKUs are sometimes wrong -> barcode must also look right by name
    "ff": {"label": "French Fragrance", "prefix": "ff", "loader": ff_entries_from_db,
           "empty_hint": "french_fragrance_catalog is empty - load it first",
           "trust_barcode": True},       # French Fragrance GTINs are mostly reliable -> barcode trusted IF the name
                                         # shares at least BARCODE_MIN_NAME (else name matching, see match_one)
    "vp": {"label": "V Perfumes", "prefix": "vp", "loader": vp_entries_from_db,
           "empty_hint": "vperfumes_catalog is empty - run /vperfumes/run first",
           "trust_barcode": True},       # V Perfumes sku = real barcode -> trusted IF the name shares at least
                                         # BARCODE_MIN_NAME (else name matching, see match_one)
    "aj": {"label": "Al Injaz", "prefix": "aj", "loader": aj_entries_from_db,
           "empty_hint": "alinjaz_catalog is empty - run /alinjaz/run first",
           "trust_barcode": False},      # not sure their SKUs are always barcodes -> name must agree too
    "on": {"label": "Ounass", "prefix": "on", "loader": on_entries_from_db,
           "empty_hint": "ounass_catalog is empty - run /ounass/run first",
           "trust_barcode": False},      # no barcodes on Ounass -> name matching only
    "am": {"label": "Amberiya", "prefix": "am", "loader": am_entries_from_db,
           "empty_hint": "amberiya_catalog is empty - run /amberiya/run first",
           "trust_barcode": False},      # barcode must also agree by name
    "ng": {"label": "Niche Gallerie", "prefix": "ng", "loader": ng_entries_from_db,
           "empty_hint": "nichegallerie_catalog is empty - run /nichegallerie/run first",
           "trust_barcode": False},      # no SKUs on the site -> name matching
    "pd": {"label": "Perfume Dubai", "prefix": "pd", "loader": pd_entries_from_db,
           "empty_hint": "perfumedubai_catalog is empty - run /perfumedubai/run first",
           "trust_barcode": False},      # barcode must also agree by name (like Amberiya)
    "mh": {"label": "MHG Boutique", "prefix": "mh", "loader": mh_entries_from_db,
           "empty_hint": "mhgboutique_catalog is empty - run /mhgboutique/run first",
           "trust_barcode": False},      # barcode must also agree by name
    "ep": {"label": "Emirates Pride", "prefix": "ep", "loader": ep_entries_from_db,
           "empty_hint": "emiratespride_catalog is empty - run /emiratespride/run first",
           "trust_barcode": False},      # barcode must also agree by name
    "an": {"label": "Anfasic", "prefix": "an", "loader": an_entries_from_db,
           "empty_hint": "anfasic_catalog is empty - run /anfasic/run first",
           "trust_barcode": False},      # barcode must also agree by name
    "kh": {"label": "Khaltat", "prefix": "kh", "loader": kh_entries_from_db,
           "empty_hint": "khaltat_catalog is empty - run /khaltat/run first",
           "trust_barcode": False},      # barcode must also agree by name
    "oe": {"label": "Oud Elite", "prefix": "oe", "loader": oe_entries_from_db,
           "empty_hint": "oudelite_catalog is empty - run /oudelite/run first",
           "trust_barcode": False},      # barcode must also agree by name
    "br": {"label": "Brands Perfume", "prefix": "br", "loader": br_entries_from_db,
           "empty_hint": "brandsperfume_catalog is empty - run /brandsperfume/run first",
           "trust_barcode": False},      # barcode must also agree by name
    "aq": {"label": "Abdul Samad Al Qurashi", "prefix": "aq", "loader": aq_entries_from_db,
           "empty_hint": "abdulsamad_catalog is empty - run /abdulsamad/run first",
           "trust_barcode": False},      # barcode must also agree by name
    "ao": {"label": "Arabian Oud", "prefix": "ao", "loader": ao_entries_from_db,
           "empty_hint": "arabianoud_catalog is empty - run /arabianoud/run first",
           "trust_barcode": False},      # barcode must also agree by name
    "jz": {"label": "Al Jazeera Perfumes", "prefix": "jz", "loader": jz_entries_from_db,
           "empty_hint": "aljazeera_catalog is empty - run /aljazeera/run first",
           "trust_barcode": False},      # barcode must also agree by name
    "jm": {"label": "Ajmal", "prefix": "jm", "loader": jm_entries_from_db,
           "empty_hint": "ajmal_catalog is empty - run /ajmal/run first",
           "trust_barcode": False},      # barcode must also agree by name
    "ah": {"label": "Al Haramain", "prefix": "ah", "loader": ah_entries_from_db,
           "empty_hint": "alharamain_catalog is empty - run /alharamain/run first",
           "trust_barcode": False},      # barcode must also agree by name
    "rf": {"label": "Reef Perfumes", "prefix": "rf", "loader": rf_entries_from_db,
           "empty_hint": "reefperfumes_catalog is empty - run /reefperfumes/run first",
           "trust_barcode": False},      # barcode must also agree by name
}


# words that are often missing from a shop's product title: "Initio Parfums" is written "Initio ..." on Al Injaz
BRAND_GENERIC_WORDS = {"parfums", "parfum", "perfumes", "perfume", "fragrances", "fragrance", "paris", "london",
                       "milano", "cosmetics"}


def brand_core(bnorm):
    """norm_text(brand) without BRAND_GENERIC_WORDS -> ' initio ' ; None when nothing was dropped or the rest is
    too short to be safe (under 4 letters, e.g. 'Le Parfums' -> None)."""
    words = bnorm.split()
    core = [w for w in words if w not in BRAND_GENERIC_WORDS]
    if len(core) == len(words) or len("".join(core)) < 4:
        return None
    return " " + " ".join(core) + " "


# Our product WITHOUT a size (not in the name, Item Master Size empty) -> a NAME match is only a SUGGESTION
# (OK / Not OK on the card), never an automatic link (Creed "Aventus Tester" was linked to Aventus 50 ml, 2026-11).
# Barcode matches, links confirmed with OK and links set by an admin stay as they are. False = old behaviour.
# OFF (user's choice 2026-11-02): wrong links are fixed by hand with "Remove link" on the shop pages (link_edit.py).
NO_SIZE_ONLY_SUGGEST = False


# ---- SHOPS NOT LINKED to our products: UNLINKED_SHOPS is set in SECTION 2 (before the schedulers)
UNLINK_COLS = ["link", "title", "price", "stock", "suggestion", "method", "score", "confirmed"]


def unlink_shop(shop_key, only_brands=None):
    """Clear every link / suggestion of shop_key in competitor_table (the shop's own list is NOT touched).
    Returns the fi_record_ids that had something."""
    p = SHOPS[shop_key]["prefix"]
    sets = ", ".join(f"{p}_{c} = NULL" if c not in ("stock", "confirmed") else f"{p}_{c} = FALSE"
                     for c in UNLINK_COLS)
    where = f"({p}_link IS NOT NULL OR {p}_suggestion IS NOT NULL)"
    params = []
    if only_brands:
        where += " AND LOWER(brand) = ANY(%s)"
        params.append([b.lower() for b in only_brands])
    conn = pg_conn()
    cur = conn.cursor()
    try:
        cur.execute(CT_CREATE)
        cur.execute(f"UPDATE competitor_table SET {sets} WHERE {where} RETURNING fi_record_id", params)
        ids = [r[0] for r in cur.fetchall()]
        conn.commit()
    finally:
        cur.close()
        conn.close()
    log(f"[UNLINK-{p.upper()}] {SHOPS[shop_key]['label']}: {len(ids)} products un-linked "
        f"(shop not linked to our products, UNLINKED_SHOPS)")
    return ids


def unlink_at_start():
    """Website start: links of an un-linked shop still in the table -> cleared + least / suggested price again."""
    try:
        cleared = sum(len(unlink_shop(k)) for k in UNLINKED_SHOPS if k in SHOPS)
        if cleared:
            log(f"[UNLINK] {cleared} products changed -> least / suggested price recalculated")
            ct_update_least()
    except Exception as ex:
        log(f"[UNLINK] at start FAILED: {ex}")


def ct_match_shop(shop_key, only_brands=None, least=True):
    """STEP 2 / 3 - find every competitor_table product on ONE shop and save link / price / stock / suggestion.

    1. Load all products of the shop from Postgres (samawa_catalog or french_fragrance_catalog).
    2. Load all our products from competitor_table and group them by brand.
    3. For each brand: take only that shop's products of the same brand, run match_one() for each of ours.
         matched      -> <shop>_link, <shop>_price, <shop>_stock, suggestion cleared
         not matched  -> link/price cleared, suggestion = best guess if its score >= 0.5
    4. Save every ~500 products, so results appear on /competitors while it runs.
    Size, EDP/EDT and gender are read from the product name.
    only_brands = list of brand names -> only those brands are matched (Brands page -> Refresh).
    least=False -> least / suggested price NOT recalculated here (the caller does it once at the end).
    """
    shop = SHOPS[shop_key]
    tag = f"CT-{shop_key.upper()}"                # log prefix: [CT-SAMAWA ...] / [CT-FF ...]
    started = time.time()
    if shop_key in UNLINKED_SHOPS:                # not linked to our products -> only clear (see UNLINKED_SHOPS)
        ids = unlink_shop(shop_key, only_brands)
        if ids and least:
            ct_update_least()
        summary = {"step": f"match-{shop_key}", "products": 0, "unlinked": len(ids),
                   "note": f"{shop['label']} is not linked to our products (UNLINKED_SHOPS)"}
        state["last_summary"] = summary
        log(f"[{tag}] skipped: {summary['note']}")
        return summary
    summary = {"step": f"match-{shop_key}", "products": 0, "matched_barcode": 0, "matched_fuzzy": 0,
               "unmatched": 0, "with_suggestion": 0, "skipped_no_brand": 0, "brands_done": 0}
    state["last_summary"] = summary

    conn = pg_conn()
    cur = conn.cursor()
    try:
        cur.execute(CT_CREATE)                    # adds the shop's columns if they don't exist yet
        conn.commit()
        entries, by_barcode = shop["loader"](cur)
        if not entries:
            summary["error"] = shop["empty_hint"]
            log(f"[{tag}] {summary['error']}")
            return summary

        p = shop["prefix"]
        # links confirmed with "OK" (kept) and links refused with "Not OK" / "Remove link" (never linked or suggested again)
        # PRODUCTION 2026-12-21 (user: "if you remove a wrong link, it stays empty until someone adds a link. a wrong link
        # you already refused can't come back"; from the test copy, 2026-11-21): <shop>_rejected holds EVERY refused link,
        # one per line. A product whose link was removed ("removed by ...") is not matched on this shop any more until
        # a link is added by hand (Edit link / Add new link).
        cur.execute(f"SELECT fi_record_id, {p}_link, {p}_rejected, {p}_confirmed, {p}_method FROM competitor_table")
        confirmed, rejected, removed = {}, {}, {}
        for fid, link, rej, conf, meth in cur.fetchall():
            if conf and link:
                confirmed[fid] = link
            elif (meth or "").startswith("removed by"):
                removed[fid] = meth
            if rej:
                rejected[fid] = {u.strip() for u in rej.split("\n") if u.strip()}
        by_url = {e["url"]: e for e in entries}
        log(f"[{tag}] {len(confirmed)} confirmed links kept, {len(removed)} removed links kept empty, "
            f"{len(rejected)} products with refused links remembered")

        # our SIZE: from the product name ("... 100 ml EDP ..."), else Item Master's Size field (item_master.size)
        cur.execute("SELECT to_regclass('item_master') IS NOT NULL")
        if cur.fetchone()[0]:
            cur.execute("""SELECT ct.fi_record_id, ct.brand, ct.product_name, ct.perfume_name, ct.barcode, im.size,
                                  im.product_type
                           FROM competitor_table ct LEFT JOIN item_master im ON im.fi_record_id = ct.fi_record_id""")
        else:
            cur.execute("SELECT fi_record_id, brand, product_name, perfume_name, barcode, NULL, NULL "
                        "FROM competitor_table")
        groups = {}
        for fid, brand, pname, perfume, barcode, im_size, im_kind in cur.fetchall():
            summary["products"] += 1
            if not brand:
                summary["skipped_no_brand"] += 1
                continue
            # size, type (EDP/EDT) and gender are read from the product name, e.g. "... 100 ml EDP Men Perfume";
            # F_SIZE = Item Master size ("100 ml") - match_one uses it first, the name second
            fields = {F_PRODUCT: pname, F_PERFUME: perfume, F_SIZE: im_size, F_TYPE: None,
                      F_CATEGORY: pname, F_BARCODE: barcode, F_KIND: im_kind}
            groups.setdefault(brand, []).append((fid, fields))
        if only_brands:                           # Brands page -> Refresh: only these brands
            wanted = {b.strip().lower() for b in only_brands}
            groups = {b: g for b, g in groups.items() if b.strip().lower() in wanted}
            log(f"[{tag}] Only brands {sorted(wanted)}: {sum(len(g) for g in groups.values())} of our products")
        brands = sorted(groups)
        summary["brands_total"] = len(brands)
        log(f"[{tag}] {summary['products']} products in {len(brands)} brands "
            f"({summary['skipped_no_brand']} without brand skipped)")

        save_sql = ct_update_sql(shop["prefix"])
        updates = []
        for bi, brand in enumerate(brands, 1):
            bkey, bnorm = key(brand), norm_text(brand)
            bcore = brand_core(bnorm)                 # "initio parfums" -> " initio " (None = nothing to drop)
            # same brand = shop's brand starts with ours, or our brand name is inside the product title,
            # or shop brand "Dior" inside our "Christian Dior",
            # or (shops with the brand only in the title) our brand WITHOUT "Parfums / Perfumes / Paris ..." is in it:
            # Al Injaz "Initio Oud for Greatness Neo" for our brand "Initio Parfums"
            brand_entries = [e for e in entries if (e["vendor_key"] and e["vendor_key"].startswith(bkey))
                             or bnorm in e["title_norm"]
                             or (len(e["vendor_key"]) >= 4 and e["vendor_key"] in bkey)
                             or (bcore and not e["vendor_key"] and bcore in e["title_norm"])]
            if shop_key in ("ff", "vp", "aj", "on", "ng"):
                # French Fragrance / V Perfumes titles start with the FULL brand ("Christian Dior Sauvage ...").
                # Our brand is "Dior" -> the word "christian" would lower the name score.
                # So for FF, ignore the words written BEFORE our brand name in the title.
                trimmed = []
                for e in brand_entries:
                    pos = e["title_norm"].find(bnorm)
                    if pos < 0 and bcore:                 # title has the short brand ("initio") -> trim before that
                        pos = e["title_norm"].find(bcore)
                    # "Santal 33 by Le Labo": the words before the brand ARE the perfume name -> keep them
                    if pos > 0 and not e["title_norm"][:pos + 1].endswith(" by "):
                        e = {**e, "tokens": e["tokens"] - tokens(e["title_norm"][:pos])}
                    trimmed.append(e)
                brand_entries = trimmed
            log(f"\n[{tag}-BRAND] {bi}/{len(brands)} {brand}: {len(groups[brand])} products | "
                f"{len(brand_entries)} {shop['label']} products")

            for fid, fields in groups[brand]:
                pname = fields[F_PRODUCT] or fields[F_PERFUME] or fid
                if fid in confirmed:
                    # confirmed by the team -> keep the link, only refresh price / stock / name
                    ce = by_url.get(confirmed[fid])
                    if ce:
                        updates.append((fid, ce["url"], ce["price"], ce["available"], None, "confirmed", None, ce["title"]))
                    else:
                        log(f"[{tag}-CONFIRMED] {pname} -> link no longer in catalog, stock set to out")
                        updates.append((fid, confirmed[fid], None, False, None, "confirmed", None, None))
                    summary["kept_confirmed"] = summary.get("kept_confirmed", 0) + 1
                    continue
                if fid in removed:
                    # "Remove link" was used on this shop -> stays empty until a link is added by hand
                    updates.append((fid, None, None, False, None, removed[fid][:200], None, None))
                    summary["kept_removed"] = summary.get("kept_removed", 0) + 1
                    continue
                e, method, score, guess = match_one(fields, brand, brand_entries, by_barcode,
                                                    trust_barcode=shop["trust_barcode"])
                if e and e["url"] in rejected.get(fid, ()):
                    # the team refused this exact link (Remove link / Not OK) -> never put it back.
                    # The text must NOT start with "removed by": nobody removed a link here now, so another
                    # (correct) product of this shop can still be matched in a later run.
                    log(f"[{tag}-REFUSED] {pname} -> {e['title']} was refused before -> no match")
                    e, method, guess = None, "refused link found again", None
                if (e and NO_SIZE_ONLY_SUGGEST and not method.startswith("barcode")
                        and not (parse_size(fields[F_SIZE]) or parse_size(fields[F_PRODUCT]))):
                    # OUR product has NO size (name "Aventus Tester", Item Master Size empty) -> the matcher cannot
                    # tell 50 / 100 ml apart -> NOT linked automatically, only a suggestion to check (OK / Not OK).
                    # A barcode match is kept (the barcode itself is one exact size).
                    log(f"[{tag}-NO SIZE] {pname} -> {e['title']} only suggested (our product has no size)")
                    summary["no_size_suggested"] = summary.get("no_size_suggested", 0) + 1
                    e, guess, method = None, e, "no size on our product - check suggestion"
                if e:
                    summary["matched_barcode" if method.startswith("barcode") else "matched_fuzzy"] += 1
                    log(f"[{tag}-MATCH:{method} {score}] {pname} -> {e['title']} | AED {e['price']} | stock={e['available']}")
                    updates.append((fid, e["url"], e["price"], e["available"], None, method, score, e["title"]))
                else:
                    summary["unmatched"] += 1
                    suggestion = guess["url"] if guess is not None and score >= 0.5 else None
                    if suggestion and suggestion in rejected.get(fid, ()):
                        suggestion = None                 # team said "Not OK" to this link before
                    if suggestion:
                        summary["with_suggestion"] += 1
                    log(f"[{tag}-NO MATCH] {pname} | {method} | score={score}"
                        + (f" | suggestion {suggestion}" if suggestion else ""))
                    updates.append((fid, None, None, False, suggestion, method[:200], score, None))

            # save every 500 products so results appear while it runs
            if len(updates) >= 500 or bi == len(brands):
                execute_values(cur, save_sql, updates)
                conn.commit()
                log(f"[{tag}-SAVE] {len(updates)} rows written to competitor_table")
                updates = []
            summary["brands_done"] = bi
            summary["seconds"] = round(time.time() - started, 1)
    finally:
        cur.close()
        conn.close()

    summary["seconds"] = round(time.time() - started, 1)
    log(f"[{tag} DONE] {summary}")
    if least:
        summary["least"] = ct_update_least()      # new shop prices -> recalculate least price
    return summary


def ct_match_samawa():
    """STEP 2 - match all products to Samawa."""
    log("[CT-SAMAWA] Step 2 started: match all products to Samawa")
    return ct_match_shop("samawa")


def ct_match_ff():
    """STEP 3 - match all products to French Fragrance."""
    log("[CT-FF] Step 3 started: match all products to French Fragrance")
    return ct_match_shop("ff")


def ct_match_vp():
    """STEP 4 - match all products to V Perfumes."""
    log("[CT-VP] Step 4 started: match all products to V Perfumes")
    return ct_match_shop("vp")


def ct_match_aj():
    """Match all products to Al Injaz Perfumes."""
    log("[CT-AJ] Started: match all products to Al Injaz")
    return ct_match_shop("aj")


def ct_match_on():
    """Match all products to Ounass."""
    log("[CT-ON] Started: match all products to Ounass")
    return ct_match_shop("on")


def ct_match_am():
    """Match all products to Amberiya."""
    log("[CT-AM] Started: match all products to Amberiya")
    return ct_match_shop("am")


def ct_match_ng():
    """Match all products to Niche Gallerie."""
    log("[CT-NG] Started: match all products to Niche Gallerie")
    return ct_match_shop("ng")


def ct_match_pd():
    """Match all products to Perfume Dubai."""
    log("[CT-PD] Started: match all products to Perfume Dubai")
    return ct_match_shop("pd")


def ct_match_mh():
    """Match all products to MHG Boutique."""
    log("[CT-MH] Started: match all products to MHG Boutique")
    return ct_match_shop("mh")


def ct_match_ep():
    """Match all products to Emirates Pride."""
    log("[CT-EP] Started: match all products to Emirates Pride")
    return ct_match_shop("ep")


def ct_match_an():
    """Match all products to Anfasic."""
    log("[CT-AN] Started: match all products to Anfasic")
    return ct_match_shop("an")


def ct_match_kh():
    """Match all products to Khaltat."""
    log("[CT-KH] Started: match all products to Khaltat")
    return ct_match_shop("kh")


def ct_match_oe():
    """Match all products to Oud Elite."""
    log("[CT-OE] Started: match all products to Oud Elite")
    return ct_match_shop("oe")


def ct_match_br():
    """Match all products to Brands Perfume."""
    log("[CT-BR] Started: match all products to Brands Perfume")
    return ct_match_shop("br")


def ct_match_aq():
    """Match all products to Abdul Samad Al Qurashi."""
    log("[CT-AQ] Started: match all products to Abdul Samad Al Qurashi")
    return ct_match_shop("aq")


def ct_match_ao():
    """Match all products to Arabian Oud."""
    log("[CT-AO] Started: match all products to Arabian Oud")
    return ct_match_shop("ao")


def ct_match_jz():
    """Match all products to Al Jazeera Perfumes."""
    log("[CT-JZ] Started: match all products to Al Jazeera Perfumes")
    return ct_match_shop("jz")


def ct_match_jm():
    """Match all products to Ajmal."""
    log("[CT-JM] Started: match all products to Ajmal")
    return ct_match_shop("jm")


def ct_match_ah():
    """Match all products to Al Haramain."""
    log("[CT-AH] Started: match all products to Al Haramain")
    return ct_match_shop("ah")


def ct_match_rf():
    """Match all products to Reef Perfumes."""
    log("[CT-RF] Started: match all products to Reef Perfumes")
    return ct_match_shop("rf")


# ============================================================ SECTION 11: PRICES: least price + suggested price
# LEAST_SQL = cheapest of our price + in-stock competitors | SUGGEST_SQL = cheapest in-stock competitor - discount rate (discount_rate.py) | ct_update_least() runs both.
# ---------------------------------------------------------------- Branded Perfume / Essenzi + least price
# Branded Perfume and Essenzi sell the SAME products as French Fragrance (same company, same links).
# So a product matched to French Fragrance (ff_link) is also matched to them:
#   competitor_table.ff_link = french_fragrance_catalog.product_url
#   french_fragrance_catalog.id = branded_perfume_catalog.ff_id / essenzi_catalog.ff_id
SISTER_LINKS = [
    # (label, prefix in competitor_table, catalog table, catalog column prefix)
    ("Branded Perfume", "bp", "branded_perfume_catalog", "bp"),
    ("Essenzi", "es", "essenzi_catalog", "es"),
]

# All offers: our UAE price ALWAYS + every competitor only when IN STOCK with a real price (all include VAT).
# Order number = order in which tied websites are listed.
LEAST_SQL = """
UPDATE competitor_table SET least_price = NULL, least_priced_website = NULL;

WITH offers AS (
    -- OUR price: always compared (our own stock is not checked)
    SELECT fi_record_id, 'Fragrant Souq' AS site, uae_price AS price, 1 AS ord
      FROM competitor_table WHERE uae_price > 0
    UNION ALL
    SELECT fi_record_id, 'Samawa', samawa_price, 2
      FROM competitor_table WHERE samawa_stock AND samawa_link IS NOT NULL AND samawa_price > 0
    UNION ALL
    SELECT fi_record_id, 'French Fragrance', ff_price, 3
      FROM competitor_table WHERE ff_stock AND ff_link IS NOT NULL AND ff_price > 0
    UNION ALL
    SELECT fi_record_id, 'Branded Perfume', bp_price, 4
      FROM competitor_table WHERE bp_stock AND bp_link IS NOT NULL AND bp_price > 0
    UNION ALL
    SELECT fi_record_id, 'Essenzi', es_price, 5
      FROM competitor_table WHERE es_stock AND es_link IS NOT NULL AND es_price > 0
    UNION ALL
    SELECT fi_record_id, 'V Perfumes', vp_price, 6
      FROM competitor_table WHERE vp_stock AND vp_link IS NOT NULL AND vp_price > 0
    UNION ALL
    SELECT fi_record_id, 'Al Injaz', aj_price, 7
      FROM competitor_table WHERE aj_stock AND aj_link IS NOT NULL AND aj_price > 0
    UNION ALL
    SELECT fi_record_id, 'Ounass', on_price, 8
      FROM competitor_table WHERE on_stock AND on_link IS NOT NULL AND on_price > 0
    UNION ALL
    SELECT fi_record_id, 'Amberiya', am_price, 9
      FROM competitor_table WHERE am_stock AND am_link IS NOT NULL AND am_price > 0
    UNION ALL
    SELECT fi_record_id, 'Niche Gallerie', ng_price, 10
      FROM competitor_table WHERE ng_stock AND ng_link IS NOT NULL AND ng_price > 0
    UNION ALL
    SELECT fi_record_id, 'Perfume Dubai', pd_price, 11
      FROM competitor_table WHERE pd_stock AND pd_link IS NOT NULL AND pd_price > 0
    UNION ALL
    SELECT fi_record_id, 'MHG Boutique', mh_price, 12
      FROM competitor_table WHERE mh_stock AND mh_link IS NOT NULL AND mh_price > 0
    UNION ALL
    SELECT fi_record_id, 'Emirates Pride', ep_price, 13
      FROM competitor_table WHERE ep_stock AND ep_link IS NOT NULL AND ep_price > 0
    UNION ALL
    SELECT fi_record_id, 'Anfasic', an_price, 14
      FROM competitor_table WHERE an_stock AND an_link IS NOT NULL AND an_price > 0
    UNION ALL
    SELECT fi_record_id, 'Khaltat', kh_price, 15
      FROM competitor_table WHERE kh_stock AND kh_link IS NOT NULL AND kh_price > 0
    UNION ALL
    SELECT fi_record_id, 'Oud Elite', oe_price, 16
      FROM competitor_table WHERE oe_stock AND oe_link IS NOT NULL AND oe_price > 0
    UNION ALL
    SELECT fi_record_id, 'Brands Perfume', br_price, 17
      FROM competitor_table WHERE br_stock AND br_link IS NOT NULL AND br_price > 0
    UNION ALL
    SELECT fi_record_id, 'Abdul Samad Al Qurashi', aq_price, 18
      FROM competitor_table WHERE aq_stock AND aq_link IS NOT NULL AND aq_price > 0
    UNION ALL
    SELECT fi_record_id, 'Arabian Oud', ao_price, 19
      FROM competitor_table WHERE ao_stock AND ao_link IS NOT NULL AND ao_price > 0
    UNION ALL
    SELECT fi_record_id, 'Al Jazeera Perfumes', jz_price, 20
      FROM competitor_table WHERE jz_stock AND jz_link IS NOT NULL AND jz_price > 0
    UNION ALL
    SELECT fi_record_id, 'Ajmal', jm_price, 21
      FROM competitor_table WHERE jm_stock AND jm_link IS NOT NULL AND jm_price > 0
    UNION ALL
    SELECT fi_record_id, 'Al Haramain', ah_price, 22
      FROM competitor_table WHERE ah_stock AND ah_link IS NOT NULL AND ah_price > 0
    UNION ALL
    SELECT fi_record_id, 'Reef Perfumes', rf_price, 23
      FROM competitor_table WHERE rf_stock AND rf_link IS NOT NULL AND rf_price > 0
),
best AS (
    SELECT fi_record_id, MIN(price) AS min_price FROM offers GROUP BY fi_record_id
),
winners AS (   -- every website that has the lowest price (ties -> all of them)
    SELECT o.fi_record_id, b.min_price, string_agg(o.site, ', ' ORDER BY o.ord) AS sites
    FROM offers o JOIN best b ON b.fi_record_id = o.fi_record_id AND o.price = b.min_price
    GROUP BY o.fi_record_id, b.min_price
)
UPDATE competitor_table c
SET least_price = w.min_price, least_priced_website = w.sites
FROM winners w
WHERE c.fi_record_id = w.fi_record_id;
"""


# Suggested price = cheapest in-stock COMPETITOR price minus the Auto discount rate,
# then kept between the product's LOP and MOP (typed on /competitors; empty = no limit):
#     raw <= LOP -> LOP     raw >= MOP -> MOP     otherwise raw       (no competitor in stock -> no suggested price)
# The rule as Python functions = suggested_price.py (used for ONE product). SUGGEST_SQL below = the SAME rule in SQL
# for ALL products at once - if you change the rule, change both.
# The rate is NOT in the code: the admin writes it in Settings -> Auto discount rate
# (table app_settings, key 'discount_rate'). It is read again every time prices are calculated.
# No rate saved yet -> suggested prices are left as they are (nothing is guessed).
SUGGEST_DECIMALS = 0        # rounding: 78.85 -> 79 (nearest whole AED; 2 = keep 78.85)

# %(rate)s = the common rate in %, e.g. 2 (passed in when the SQL runs); a brand in brand_discount uses its own %
SUGGEST_SQL = f"""
UPDATE competitor_table SET suggested_price = NULL;

WITH competitor_offers AS (
    SELECT fi_record_id, samawa_price AS price FROM competitor_table
      WHERE samawa_stock AND samawa_link IS NOT NULL AND samawa_price > 0
    UNION ALL
    SELECT fi_record_id, ff_price FROM competitor_table WHERE ff_stock AND ff_link IS NOT NULL AND ff_price > 0
    UNION ALL
    SELECT fi_record_id, bp_price FROM competitor_table WHERE bp_stock AND bp_link IS NOT NULL AND bp_price > 0
    UNION ALL
    SELECT fi_record_id, es_price FROM competitor_table WHERE es_stock AND es_link IS NOT NULL AND es_price > 0
    UNION ALL
    SELECT fi_record_id, vp_price FROM competitor_table WHERE vp_stock AND vp_link IS NOT NULL AND vp_price > 0
    UNION ALL
    SELECT fi_record_id, aj_price FROM competitor_table WHERE aj_stock AND aj_link IS NOT NULL AND aj_price > 0
    UNION ALL
    SELECT fi_record_id, on_price FROM competitor_table WHERE on_stock AND on_link IS NOT NULL AND on_price > 0
    UNION ALL
    SELECT fi_record_id, am_price FROM competitor_table WHERE am_stock AND am_link IS NOT NULL AND am_price > 0
    UNION ALL
    SELECT fi_record_id, ng_price FROM competitor_table WHERE ng_stock AND ng_link IS NOT NULL AND ng_price > 0
    UNION ALL
    SELECT fi_record_id, pd_price FROM competitor_table WHERE pd_stock AND pd_link IS NOT NULL AND pd_price > 0
    UNION ALL
    SELECT fi_record_id, mh_price FROM competitor_table WHERE mh_stock AND mh_link IS NOT NULL AND mh_price > 0
    UNION ALL
    SELECT fi_record_id, ep_price FROM competitor_table WHERE ep_stock AND ep_link IS NOT NULL AND ep_price > 0
    UNION ALL
    SELECT fi_record_id, an_price FROM competitor_table WHERE an_stock AND an_link IS NOT NULL AND an_price > 0
    UNION ALL
    SELECT fi_record_id, kh_price FROM competitor_table WHERE kh_stock AND kh_link IS NOT NULL AND kh_price > 0
    UNION ALL
    SELECT fi_record_id, oe_price FROM competitor_table WHERE oe_stock AND oe_link IS NOT NULL AND oe_price > 0
    UNION ALL
    SELECT fi_record_id, br_price FROM competitor_table WHERE br_stock AND br_link IS NOT NULL AND br_price > 0
    UNION ALL
    SELECT fi_record_id, aq_price FROM competitor_table WHERE aq_stock AND aq_link IS NOT NULL AND aq_price > 0
    UNION ALL
    SELECT fi_record_id, ao_price FROM competitor_table WHERE ao_stock AND ao_link IS NOT NULL AND ao_price > 0
    UNION ALL
    SELECT fi_record_id, jz_price FROM competitor_table WHERE jz_stock AND jz_link IS NOT NULL AND jz_price > 0
    UNION ALL
    SELECT fi_record_id, jm_price FROM competitor_table WHERE jm_stock AND jm_link IS NOT NULL AND jm_price > 0
    UNION ALL
    SELECT fi_record_id, ah_price FROM competitor_table WHERE ah_stock AND ah_link IS NOT NULL AND ah_price > 0
    UNION ALL
    SELECT fi_record_id, rf_price FROM competitor_table WHERE rf_stock AND rf_link IS NOT NULL AND rf_price > 0
)
UPDATE competitor_table c
-- LOP / MOP (price_limits.py clamp_sql): below LOP -> LOP, above MOP -> MOP, empty = no limit
-- rate = the brand's OWN rate (Settings -> Auto discount rate -> Brand discount, table brand_discount) else the common rate (no percent sign here: psycopg2 reads it)
SET suggested_price = {price_limits.clamp_sql(f"ROUND(m.min_price * (1 - COALESCE((SELECT bd.rate FROM brand_discount bd WHERE bd.brand_key = LOWER(TRIM(c.brand))), %(rate)s) / 100.0), {SUGGEST_DECIMALS})")}
FROM (SELECT fi_record_id, MIN(price) AS min_price FROM competitor_offers GROUP BY fi_record_id) m
WHERE c.fi_record_id = m.fi_record_id;
"""


def ct_update_least():
    """1. Copy Branded Perfume + Essenzi price/stock into competitor_table (via the French Fragrance match).
    2. Recalculate least_price + least_priced_website + suggested_price for every product.
    Runs automatically after load-fi / match-samawa / match-ff, and by /competitor/update-least."""
    started = time.time()
    result = {}
    conn = pg_conn()
    cur = conn.cursor()
    try:
        cur.execute(CT_CREATE)
        for label, p, table, cp in SISTER_LINKS:
            cur.execute("SELECT to_regclass(%s)", (table,))
            if cur.fetchone()[0] is None:
                log(f"[CT-LEAST] {table} does not exist yet -> {label} skipped")
                continue
            # clear old values, then take them from the sister catalog through the French Fragrance match.
            # A link set by an admin (<p>_confirmed, link_edit.py) is kept: only its price + stock are refreshed.
            cur.execute(f"UPDATE competitor_table SET {p}_link = NULL, {p}_price = NULL, {p}_stock = FALSE, "
                        f"{p}_title = NULL WHERE NOT COALESCE({p}_confirmed, FALSE)")
            cur.execute(f"""UPDATE competitor_table c SET
                               {p}_price = COALESCE(s.{cp}_price_inc_tax, s.{cp}_price, c.{p}_price),
                               {p}_stock = (s.{cp}_stock = 'In stock')
                            FROM {table} s WHERE c.{p}_confirmed AND c.{p}_link = s.{cp}_url""")
            if cur.rowcount:
                log(f"[CT-LEAST] {label}: {cur.rowcount} links set by an admin kept (price + stock refreshed)")
            # product name on that site if the catalog has it (filled by the PC scraper), else French Fragrance name
            cur.execute("SELECT 1 FROM information_schema.columns WHERE table_name = %s AND column_name = %s",
                        (table, f"{cp}_title"))
            title_sql = f"COALESCE(s.{cp}_title, f.name)" if cur.fetchone() else "f.name"
            cur.execute(f"""
                UPDATE competitor_table c SET
                    {p}_link  = s.{cp}_url,
                    {p}_title = {title_sql},
                    {p}_price = COALESCE(s.{cp}_price_inc_tax, s.{cp}_price),
                    {p}_stock = (s.{cp}_stock = 'In stock')
                FROM french_fragrance_catalog f
                JOIN {table} s ON s.ff_id = f.id
                WHERE c.ff_link = f.product_url
                  AND COALESCE(s.{cp}_stock, '') <> 'Not on site'
                  AND NOT COALESCE(c.{p}_confirmed, FALSE)
            """)
            result[p] = cur.rowcount
            log(f"[CT-LEAST] {label}: {cur.rowcount} products linked through the French Fragrance match")

        cur.execute(LEAST_SQL)
        rate = discount_rate.get_discount_rate(cur)        # Settings -> Auto discount rate, e.g. 2.5
        result["discount_rate"] = rate
        if rate is None:
            log("[CT-LEAST] WARNING: no Auto discount rate saved (Settings -> Auto discount rate) "
                "-> suggested prices NOT recalculated")
        else:
            cur.execute("SELECT COUNT(*) FROM brand_discount")      # made by get_discount_rate()
            own = cur.fetchone()[0]
            log(f"[CT-LEAST] Suggested price = cheapest in-stock competitor - {rate}% "
                f"({own} brands with their own %, Settings -> Auto discount rate -> Brand discount)")
            cur.execute(SUGGEST_SQL, {"rate": rate})
            log(f"[CT-LEAST] Suggested price written for {cur.rowcount} products "
                f"(products with no in-stock competitor get no suggested price)")
        cur.execute("SELECT COUNT(*) FROM competitor_table WHERE suggested_price IS NOT NULL")
        result["with_suggested_price"] = cur.fetchone()[0]
        cur.execute("SELECT COUNT(*) FROM competitor_table WHERE least_price IS NOT NULL")
        result["with_least_price"] = cur.fetchone()[0]
        cur.execute("SELECT least_priced_website, COUNT(*) FROM competitor_table "
                    "WHERE least_priced_website IS NOT NULL GROUP BY 1 ORDER BY 2 DESC LIMIT 10")
        result["cheapest_counts"] = {site: n for site, n in cur.fetchall()}
        conn.commit()
    finally:
        cur.close()
        conn.close()
    result["seconds"] = round(time.time() - started, 1)
    log(f"[CT-LEAST DONE] {result}")
    try:
        result["auto"] = auto_apply(reason="after least-price update")   # Settings -> Automate brands
    except Exception as ex:
        log(f"[AUTO] skipped after least-price update: {ex}")
    return result


def ct_update_least_job():
    """For /competitor/update-least (e.g. after the Branded Perfume / Essenzi scrapers finished)."""
    log("[CT-LEAST] /competitor/update-least started (Branded Perfume + Essenzi prices, least price, automatic brands)")
    summary = {"step": "update-least"}
    state["last_summary"] = summary
    summary.update(ct_update_least())
    return summary


# 2026-12-08 (user: "Build on production now", design: ops.job_runs): every match / price run is logged.
# Label from _ct_start -> job name + shop: "CT-NG" -> match of shop ng, "CT-LEAST" -> update_least ...
CT_JOBS = {"CT-LEAST": ("update_least", None), "CT-LOAD": ("load_fi", None), "CT-OUR": ("load_our_links", None),
           "CT-MATCH": ("match", "samawa"), "CT-FF": ("match", "ff")}


def _ct_job_name(label, fn):
    """(job, shop_code) for the run log."""
    if label in CT_JOBS:
        return CT_JOBS[label]
    if label and label.startswith("CT-"):
        return "match", label[3:].lower()                 # CT-NG -> ("match", "ng")
    return getattr(fn, "__name__", "job"), None            # e.g. ct_update_least_job after a discount change


def _ct_worker(fn, label=None, trigger="system", started_by=None):
    """Background thread for step 1 / step 2. Always releases run_lock at the end, even after an error."""
    job, shop = _ct_job_name(label, fn)
    run = job_log.Job(job, trigger=trigger, shop_code=shop, started_by=started_by, connect=pg_conn)
    try:
        state["last_summary"] = fn()
        run.finish("done", stats=state["last_summary"] if isinstance(state["last_summary"], dict) else None)
    except Exception as ex:
        log(f"[CT-ERROR] {ex}\n{traceback.format_exc()}")
        state["last_summary"] = {"error": str(ex)}
        run.finish("error", error=str(ex))
    finally:
        run_lock.release()


# ============================================================ SECTION 12: background workers (jobs run in a thread)
# One job at a time (run_lock); progress at /samawa/status.
# ---------------------------------------------------------------- routes
def _worker(brands, rematch=False):
    """Background thread for the OLD /samawa/run (the browser gets an answer immediately, work continues here)."""
    try:
        fi_groups = None
        if not brands:                                  # no brands in URL -> all brands from brands table
            fi_groups = fetch_all_brand_products()
            brands = sorted(fi_groups)
        if not brands:
            log(f"[RUN] No brands found in '{BRANDS_TABLE}' -> nothing to do")
            state["last_summary"] = {"error": f"no brands found in {BRANDS_TABLE}"}
            return
        state["last_summary"] = run_match(brands, rematch, fi_groups)
    except Exception as ex:
        log(f"[ERROR] {ex}\n{traceback.format_exc()}")
        state["last_summary"] = {"error": str(ex)}
    finally:
        run_lock.release()


# ============================================================ SECTION 13: URLs (routes): run / match / status / recalculate
# All /competitor/... and /samawa/... links. recalc_after_discount_change() = what Save on Auto discount rate starts.
# ================================================================ URLs (routes)
# Every long job starts in a background thread and answers the browser immediately with {"started": true}.
# Watch progress at /samawa/status or in Render -> Logs.

@app.get("/")
def health():
    """Health check - Render / you can open / to see the service is alive."""
    log("[HEALTH] / checked (Render health check or browser)")
    return jsonify({"ok": True, "service": "samawa-matcher"})


@app.post("/samawa/run")
def trigger():
    """OLD run started by a script (POST, secret in header X-Run-Secret). Logs only."""
    if RUN_SECRET and request.headers.get("X-Run-Secret") != RUN_SECRET:
        return jsonify({"error": "unauthorized"}), 401
    body = request.get_json(silent=True) or {}
    brands = body.get("brands") or []          # empty -> brands table
    rematch = bool(body.get("rematch"))
    if not run_lock.acquire(blocking=False):
        return jsonify({"error": "a run is already in progress"}), 409
    log(f"[RUN] Started for brands: {brands or 'from brands table'}")
    threading.Thread(target=_worker, args=(brands, rematch), daemon=True).start()
    return jsonify({"started": True, "brands": brands or "from brands table", "rematch": rematch}), 202


@app.get("/samawa/run")
def trigger_from_url():
    # Browser-friendly trigger: /samawa/run?secret=XXX&brands=Afnan,Armaf
    if RUN_SECRET and request.args.get("secret") != RUN_SECRET:
        log("[RUN-URL] Unauthorized attempt")
        return jsonify({"error": "unauthorized"}), 401
    brands = [b.strip() for b in request.args.get("brands", "").split(",") if b.strip()]  # empty -> brands table
    rematch = request.args.get("rematch") == "1"
    if not run_lock.acquire(blocking=False):
        log("[RUN-URL] Rejected: a run is already in progress")
        return jsonify({"error": "a run is already in progress"}), 409
    log(f"[RUN-URL] Started from browser for brands: {brands or 'from brands table'}")
    threading.Thread(target=_worker, args=(brands, rematch), daemon=True).start()
    return jsonify({"started": True, "brands": brands or "from brands table", "rematch": rematch,
                    "check_status": "/samawa/status"}), 202


@app.get("/samawa/status")
def status():
    """Progress / result of the current or last job: /samawa/run, /competitor/load-fi, /competitor/match-samawa."""
    log(f"[STATUS] status requested | running={state.get('running')}")
    return jsonify({"running": run_lock.locked(), "last_summary": state["last_summary"]})


def _ct_start(fn, label):
    """Shared start logic for step 1 / 2: check ?secret=, make sure nothing else is running, start in background."""
    if RUN_SECRET and request.args.get("secret") != RUN_SECRET:
        log(f"[{label}] Unauthorized attempt")
        return jsonify({"error": "unauthorized"}), 401
    if not run_lock.acquire(blocking=False):
        return jsonify({"error": "a run is already in progress"}), 409
    log(f"[{label}] Started")
    # run log: started by a logged-in person (manual) or by a link with the secret (PC Run 1 / Render: system)
    who = g.get("user")
    threading.Thread(target=_ct_worker, args=(fn, label, "manual" if who else "system", who or "secret link"),
                     daemon=True).start()
    return jsonify({"started": True, "step": label, "check_status": "/samawa/status"}), 202


def recalc_after_discount_change():
    """Called by Settings -> Auto discount rate after Save: recalculate every suggested price now
    (and update the automatic brands in Airtable). Returns False when another run is busy -
    that run recalculates at its end anyway, with the new rate."""
    log("[DISCOUNT] recalc_after_discount_change() called by Settings -> Auto discount rate")
    if not run_lock.acquire(blocking=False):
        log("[DISCOUNT] A run is in progress -> it will use the new rate when it reaches the price step")
        return False
    log("[DISCOUNT] New rate saved -> recalculating all suggested prices in the background")
    threading.Thread(target=_ct_worker, args=(ct_update_least_job, "CT-LEAST", "manual", "discount rate saved"),
                     daemon=True).start()
    return True


discount_rate.ON_DISCOUNT_CHANGE = recalc_after_discount_change   # discount_rate.py SECTION 6


def recalc_brands(brands):
    """Settings -> Brand discount saved / removed: recalculate least + suggested price of THESE brands' products only
    (was: the full recalculation of every product - slow, 2026-11-06). Automatic brands among them -> their new
    price goes out like after a normal price run (auto_apply in the background). Returns the number of products."""
    keys = [str(b).strip().lower() for b in brands if str(b).strip()]
    conn = pg_conn()
    cur = conn.cursor()
    try:
        cur.execute("SELECT fi_record_id FROM competitor_table WHERE LOWER(TRIM(brand)) = ANY(%s)", (keys,))
        fids = [r[0] for r in cur.fetchall()]
        for fid in fids:
            price_triggers.recalc_product(cur, fid, reason="brand discount")
        conn.commit()
        auto = [b for b in auto_brands(cur) if b in keys]          # automatic brands among the changed ones
        conn.commit()
    finally:
        cur.close()
        conn.close()
    log(f"[DISCOUNT-BRAND] {len(fids)} products of {keys} recalculated | automatic among them: {auto or '-'}")
    if auto:
        threading.Thread(target=lambda: auto_apply(auto, reason="brand discount changed"), daemon=True).start()
    return len(fids)


discount_rate.ON_BRAND_CHANGE = recalc_brands                    # discount_rate.py SECTION 7


# ---------------------------------------------------------------- Run 2 "Run again" for ONE failed shop (2026-11-09)
# User: Automate page kept showing "Al Haramain X 2026-11-09 no product list found" although /alharamain/run worked
# by hand afterwards (a manual run does not change the Run 2 table). Button "Run again" next to a failed / incomplete
# Run 2 shop -> the SAME steps as the 07:00 run for that shop (daily_update.run2_shop: download, new products,
# matching) -> its row gets the new date + result, then least / suggested price (+ automatic brands).
run2_retry_lock = threading.Lock()


# Used by 2 buttons (admins): "Run again" (Automate page, failed shop) and "Manual sync" (every Render shop tab,
# 2026-11-12, user: "in each competitors and brand store add manual sync button to sync all products").
# Body {"label": "Samawa"} or {"shop": "samawa"}. Same steps as the 07:00 Run 2 for that ONE shop: whole list
# downloaded, new products saved, matching, least + suggested price; the shop's timer starts again today.
# Progress in app_settings 'full_lists' -> "manual_sync" {label, status running/done/error, started, finished, msg};
# GET /settings/run2/sync-status reads it. The 07:00 Run 2 waits while it runs (daily_update.render_full_lists).
@app.post("/settings/run2/retry")
def run2_retry_route():
    if not can("competitor.match"):   # role management (2026-12-11): was "admins only"
        return jsonify({"ok": False, "error": "Your role does not allow this."}), 403
    body = request.get_json(silent=True) or {}
    label = str(body.get("label") or "").strip()
    import daily_update as du
    key = str(body.get("shop") or "").strip() or next((k for k, lbl in du.RUN2_LABELS.items() if lbl == label), None)
    if key not in du.RUN2_ORDER:
        return jsonify({"ok": False, "error": f"'{label or key}' is not synced by the website (PC shop)"}), 400
    label = du.RUN2_LABELS[key]
    if not run2_retry_lock.acquire(blocking=False):
        busy = (_manual_sync_info() or {}).get("label") or "another shop"
        return jsonify({"ok": False, "error": f"{busy} is syncing now - wait until it is finished"}), 409

    import json                                              # (app.py has no module-level json import)

    def mark(state, status, msg=""):
        """Save the Manual sync progress in the Run 2 state (shop tab + Automate page read it)."""
        ms = state.setdefault("manual_sync", {})
        now = du.india_now().isoformat(timespec="minutes")
        if status == "running":
            ms.clear()
            ms.update({"label": label, "shop": key, "by": user, "started": now})
        else:
            ms["finished"] = now
        ms.update({"status": status, "msg": msg})
        du.write_state(state)

    def job():
        try:
            du.STATE_KEY = du.RUN2_STATE_KEY                  # Run 2 progress (app_settings 'full_lists'), never Run 1's
            c = pg_conn()
            try:
                state = json.loads(du.read_setting(c.cursor(), du.RUN2_STATE_KEY) or "{}")
            finally:
                c.close()
            if state.get("weekly_status") == "running":
                log(f"[RUN2-RETRY] {label}: the 07:00 Run 2 is running now -> not started")
                mark(state, "error", "the 07:00 Run 2 is running now - try again when it is finished")
                return
            log(f"[RUN2-RETRY] {label}: started by {user}")
            mark(state, "running")
            res = du.run2_shop(state, key, trigger="manual", started_by=user)   # download -> new products -> matching
                                                                               # (writes the state; logged in ops.job_runs)
            res["done_on"] = du.india_now().date().isoformat()
            state.setdefault("weekly_results", {})[label] = res
            du.write_state(state)
            r = du.render_get("/competitor/update-least")   # least + suggested price + automatic brands
            err = str(res.get("error") or (res.get("match") or {}).get("error") or "")
            if err:
                mark(state, "error", err[:200])
            elif res.get("incomplete"):
                mark(state, "done", f"incomplete: only {res.get('saved', '?')} products read - old prices kept for the rest")
            else:
                mark(state, "done", f"{res.get('saved', '?')} products read, {res.get('new_added', 0)} new")
            log(f"[RUN2-RETRY] {label}: done {json.dumps(res, default=str)[:300]} | update-least "
                f"{r.status_code if r is not None else 'not started'}")
        except Exception as ex:
            log(f"[RUN2-RETRY] {label}: ERROR {ex}\n{traceback.format_exc()}")
            try:
                mark(state, "error", str(ex)[:200])
            except Exception:
                pass
        finally:
            run2_retry_lock.release()

    user = g.get("user")
    threading.Thread(target=job, daemon=True, name="run2-retry").start()
    return jsonify({"ok": True, "started": label})


def _manual_sync_info():
    """The last Manual sync / Run again (app_settings 'full_lists' -> manual_sync), or None."""
    import json
    import daily_update as du
    c = pg_conn()
    try:
        return (json.loads(du.read_setting(c.cursor(), du.RUN2_STATE_KEY) or "{}").get("manual_sync") or None)
    finally:
        c.close()


@app.get("/settings/run2/sync-status")
def run2_sync_status_route():
    """Progress of the Manual sync button: {"ok": true, "sync": {label, status, started, finished, msg}}."""
    return jsonify({"ok": True, "sync": _manual_sync_info(), "busy": run2_retry_lock.locked()})
log("[DISCOUNT] Settings page linked: saving a new rate will recalculate suggested prices")


@app.get("/competitor/load-fi")
def ct_load_fi_route():
    # Step 1: /competitor/load-fi?secret=XXX -> all French Inventories products into competitor_table
    log("[ROUTE] /competitor/load-fi called")
    return _ct_start(ct_load_fi, "CT-LOAD")


@app.get("/competitor/match-samawa")
def ct_match_samawa_route():
    # Step 2: /competitor/match-samawa?secret=XXX -> Samawa link / price / stock / suggestion for every product
    log("[ROUTE] /competitor/match-samawa called")
    return _ct_start(ct_match_samawa, "CT-MATCH")


@app.get("/competitor/match-ff")
def ct_match_ff_route():
    # Step 3: /competitor/match-ff?secret=XXX -> French Fragrance link / price / stock / suggestion for every product
    log("[ROUTE] /competitor/match-ff called")
    return _ct_start(ct_match_ff, "CT-FF")


# ============================================================ SECTION 14: suggestion OK / Not OK + one product's least price
# least_for() = recalculates least + suggested price of ONE product (after OK / Not OK) -> price_triggers.recalc_product().
# ---------------------------------------------------------------- suggestion OK / Not OK buttons
# Where each shop's products are, so an accepted suggestion gets its name / price / stock
SUGGESTION_SHOPS = {
    "samawa": ("Samawa", "SELECT name, price, stock FROM samawa_catalog WHERE product_url = %s LIMIT 1"),
    "ff": ("French Fragrance", "SELECT name, COALESCE(price_inc_tax, price), stock FROM french_fragrance_catalog "
                               "WHERE product_url = %s LIMIT 1"),
    "vp": ("V Perfumes", "SELECT name, COALESCE(price_inc_tax, price), stock FROM vperfumes_catalog "
                         "WHERE product_url = %s LIMIT 1"),
    "aj": ("Al Injaz", "SELECT name, COALESCE(price_inc_tax, price), stock FROM alinjaz_catalog "
                       "WHERE product_url = %s LIMIT 1"),
    "on": ("Ounass", "SELECT CONCAT_WS(' ', brand, name), COALESCE(price_inc_tax, price), stock FROM ounass_catalog "
                     "WHERE product_url = %s LIMIT 1"),
    "am": ("Amberiya", "SELECT CONCAT_WS(' ', brand, name), COALESCE(price_inc_tax, price), stock FROM amberiya_catalog "
                       "WHERE product_url = %s LIMIT 1"),
    "ng": ("Niche Gallerie", "SELECT name, COALESCE(price_inc_tax, price), stock FROM nichegallerie_catalog "
                             "WHERE product_url = %s LIMIT 1"),
    "pd": ("Perfume Dubai", "SELECT CONCAT_WS(' ', brand, name), COALESCE(price_inc_tax, price), stock "
                            "FROM perfumedubai_catalog WHERE product_url = %s LIMIT 1"),
    "mh": ("MHG Boutique", "SELECT CONCAT_WS(' ', brand, name), COALESCE(price_inc_tax, price), stock "
                           "FROM mhgboutique_catalog WHERE product_url = %s LIMIT 1"),
    "ep": ("Emirates Pride", "SELECT CONCAT_WS(' ', brand, name), COALESCE(price_inc_tax, price), stock "
                             "FROM emiratespride_catalog WHERE product_url = %s LIMIT 1"),
    "an": ("Anfasic", "SELECT CONCAT_WS(' ', brand, name), COALESCE(price_inc_tax, price), stock "
                      "FROM anfasic_catalog WHERE product_url = %s LIMIT 1"),
    "kh": ("Khaltat", "SELECT CONCAT_WS(' ', brand, name), COALESCE(price_inc_tax, price), stock "
                      "FROM khaltat_catalog WHERE product_url = %s LIMIT 1"),
    "oe": ("Oud Elite", "SELECT CONCAT_WS(' ', brand, name), COALESCE(price_inc_tax, price), stock "
                        "FROM oudelite_catalog WHERE product_url = %s LIMIT 1"),
    "br": ("Brands Perfume", "SELECT CONCAT_WS(' ', brand, name), COALESCE(price_inc_tax, price), stock "
                             "FROM brandsperfume_catalog WHERE product_url = %s LIMIT 1"),
    "aq": ("Abdul Samad Al Qurashi", "SELECT CONCAT_WS(' ', brand, name), COALESCE(price_inc_tax, price), stock "
                                     "FROM abdulsamad_catalog WHERE product_url = %s LIMIT 1"),
    "ao": ("Arabian Oud", "SELECT CONCAT_WS(' ', brand, name), COALESCE(price_inc_tax, price), stock "
                          "FROM arabianoud_catalog WHERE product_url = %s LIMIT 1"),
    "jz": ("Al Jazeera Perfumes", "SELECT CONCAT_WS(' ', brand, name), COALESCE(price_inc_tax, price), stock "
                                  "FROM aljazeera_catalog WHERE product_url = %s LIMIT 1"),
    "jm": ("Ajmal", "SELECT CONCAT_WS(' ', brand, name), COALESCE(price_inc_tax, price), stock "
                    "FROM ajmal_catalog WHERE product_url = %s LIMIT 1"),
    "ah": ("Al Haramain", "SELECT CONCAT_WS(' ', brand, name), COALESCE(price_inc_tax, price), stock "
                          "FROM alharamain_catalog WHERE product_url = %s LIMIT 1"),
    "rf": ("Reef Perfumes", "SELECT CONCAT_WS(' ', brand, name), COALESCE(price_inc_tax, price), stock "
                            "FROM reefperfumes_catalog WHERE product_url = %s LIMIT 1"),
}
LEAST_ORDER = [("Samawa", "samawa"), ("French Fragrance", "ff"), ("Branded Perfume", "bp"),
               ("Essenzi", "es"), ("V Perfumes", "vp"), ("Al Injaz", "aj"),
               ("Ounass", "on"), ("Amberiya", "am"),
               ("Niche Gallerie", "ng"), ("Perfume Dubai", "pd"), ("MHG Boutique", "mh"),
               ("Emirates Pride", "ep"), ("Anfasic", "an"), ("Khaltat", "kh"),
               ("Oud Elite", "oe"), ("Brands Perfume", "br"),
               ("Abdul Samad Al Qurashi", "aq"), ("Arabian Oud", "ao"),
               ("Al Jazeera Perfumes", "jz"), ("Ajmal", "jm"),
               ("Al Haramain", "ah"), ("Reef Perfumes", "rf")]


def link_sisters_for(cur, fid):
    """After a French Fragrance link changes: refresh Branded Perfume + Essenzi for ONE product."""
    for label, p, table, cp in SISTER_LINKS:
        cur.execute("SELECT to_regclass(%s)", (table,))
        if cur.fetchone()[0] is None:
            continue
        cur.execute("SELECT 1 FROM information_schema.columns WHERE table_name = %s AND column_name = %s",
                    (table, f"{cp}_title"))
        title_sql = f"COALESCE(s.{cp}_title, f.name)" if cur.fetchone() else "f.name"
        # 1. clear the OLD link first (same as ct_update_least). Without this, when the new French Fragrance product
        #    is not on this site, the link of the previous French Fragrance product stayed (Essenzi kept a wrong link).
        #    A link set by an admin (<p>_confirmed) is kept.
        cur.execute(f"""UPDATE competitor_table SET {p}_link = NULL, {p}_title = NULL, {p}_price = NULL,
                               {p}_stock = FALSE
                        WHERE fi_record_id = %s AND NOT COALESCE({p}_confirmed, FALSE)""", (fid,))
        cleared = cur.rowcount
        # 2. take the link from the sister catalog through the (new) French Fragrance link
        cur.execute(f"""
            UPDATE competitor_table c SET
                {p}_link = s.{cp}_url, {p}_title = {title_sql},
                {p}_price = COALESCE(s.{cp}_price_inc_tax, s.{cp}_price), {p}_stock = (s.{cp}_stock = 'In stock')
            FROM french_fragrance_catalog f JOIN {table} s ON s.ff_id = f.id
            WHERE c.fi_record_id = %s AND c.ff_link = f.product_url AND COALESCE(s.{cp}_stock, '') <> 'Not on site'
              AND NOT COALESCE(c.{p}_confirmed, FALSE)          -- link set by an admin -> kept
        """, (fid,))
        if cur.rowcount:
            log(f"[SUGGEST] {label} linked for {fid}: follows the French Fragrance link")
        elif cleared:
            log(f"[SUGGEST] {label} for {fid}: French Fragrance product not on {label} -> old link removed")
        else:
            log(f"[SUGGEST] {label} for {fid}: link set by an admin -> kept")


def least_for(cur, fid):
    """Recalculate least price / least priced website / suggested price for ONE product.
    The calculation is in price_triggers.recalc_product() (same rules as LEAST_SQL + SUGGEST_SQL,
    suggested price rule = suggested_price.py). Used after OK on a suggestion and after Update price."""
    price_triggers.recalc_product(cur, fid, reason="one product")


@app.post("/competitor/suggestion")
def ct_suggestion_route():
    """OK / Not OK buttons next to a suggestion link on /competitors.
    Body (JSON): {"fi_record_id": "recXXX", "shop": "samawa" | "ff" | "vp", "action": "ok" | "notok"}"""
    # QA FIX M1 (2026-12-01, user: "make M1 admin only too"): admins only
    if not can("competitor.match"):   # role management (2026-12-11): was "admins only"
        log(f"[SUGGESTION] Refused: {g.get('user')} is not an admin")
        return jsonify({"ok": False, "error": "Your role does not allow this."}), 403
    body = request.get_json(silent=True) or {}
    fid, shop, action = str(body.get("fi_record_id") or ""), body.get("shop"), body.get("action")
    if shop not in SUGGESTION_SHOPS or action not in ("ok", "notok") or not fid.startswith(OWN_ID_PREFIXES):
        return jsonify({"ok": False, "error": "wrong request"}), 400
    label, catalog_sql = SUGGESTION_SHOPS[shop]
    conn = pg_conn()
    cur = conn.cursor()
    try:
        cur.execute(CT_CREATE)
        cur.execute(f"SELECT {shop}_suggestion FROM competitor_table WHERE fi_record_id = %s", (fid,))
        row = cur.fetchone()
        url = row[0] if row else None
        if not url:
            return jsonify({"ok": False, "error": "No suggestion for this product any more"}), 404
        ch = audit.track(cur, "competitor_table", "fi_record_id", fid)     # QA FIX M6: change history

        if action == "notok":
            # remove the suggestion and remember it, so the next match run does not suggest it again
            # PRODUCTION 2026-12-21 (user: "if click not ok dont ever come back again"): ADDED to the refused links
            # (one per line); before, it replaced them and an older refused link could come back
            cur.execute(f"""UPDATE competitor_table SET {shop}_suggestion = NULL, {shop}_rejected = CASE
                               WHEN COALESCE({shop}_rejected, '') = '' THEN %s
                               WHEN %s = ANY(string_to_array({shop}_rejected, E'\\n')) THEN {shop}_rejected
                               ELSE {shop}_rejected || E'\\n' || %s END,
                            updated_at = NOW() WHERE fi_record_id = %s""", (url, url, url, fid))
            ch.done()                                # 2026-12-04 change history (from test, QA fix M6)
            conn.commit()
            log(f"[SUGGEST] NOT OK: {fid} {label} {url}")
            return jsonify({"ok": True, "action": "notok"})

        # OK -> it becomes the real match, with name / price / stock from that shop's catalog
        cur.execute(catalog_sql, (url,))
        item = cur.fetchone()
        name, price, stock = item if item else (None, None, None)
        cur.execute(f"""UPDATE competitor_table SET
                {shop}_link = %s, {shop}_title = %s, {shop}_price = %s, {shop}_stock = %s,
                {shop}_suggestion = NULL, {shop}_confirmed = TRUE, {shop}_method = 'confirmed', {shop}_score = NULL,
                updated_at = NOW()
            WHERE fi_record_id = %s""", (url, name, price, stock == "In stock", fid))
        if shop == "ff":
            link_sisters_for(cur, fid)            # Branded Perfume / Essenzi follow the French Fragrance link
        least_for(cur, fid)
        import newdb                              # QA FIX D1 (2026-12-15): the page shows the new price at once
        newdb.mirror_links_safe(cur, fid, shop, "SUGGEST")
        ch.done()
        conn.commit()
        log(f"[SUGGEST] OK: {fid} {label} -> {name} | AED {price} | {stock}")
        return jsonify({"ok": True, "action": "ok", "name": name, "price": float(price) if price else None,
                        "stock": stock})
    finally:
        cur.close()
        conn.close()


# Products made with Item Master -> Create a new item (item_create.py) have ids "new..." and are NOT in Airtable.
# Every Airtable write skips them (one unknown id makes Airtable refuse a whole batch of 10); our database is updated.
OWN_ID_PREFIXES = ("rec", "new")             # ids a route accepts: rec = from Airtable, new = Create a new item


def in_airtable(fid):
    """True for products that exist in Airtable (record id rec...). Every Airtable WRITE checks this first.
    TEST SITE (TEST_SITE=on) -> always False = nothing is ever written to the real Airtable.
    AIRTABLE=off -> always False = nothing is written to Airtable."""
    if not AIRTABLE_ON:
        return False
    if TEST_SITE:
        return False
    return str(fid).startswith("rec")


def airtable_set_prices(good, tag="PRICES"):
    """Write UAE Price to Airtable for many products ({fi_record_id: price}), 10 per request (Airtable limit),
    then save our new price + least price in Postgres. Returns (done_ids, failed {id: error}).
    Products not in Airtable (new...) skip the Airtable part - only our database is updated."""
    if not AIRTABLE_ON:
        return shopify_set_prices(good, tag)
    local = [f for f in good if not in_airtable(f)]
    if local:
        log(f"[{tag}] {len(local)} product(s) made on our website (not in Airtable) -> price saved in our database only")
    fids = [f for f in good if in_airtable(f)]
    failed = {}
    for i in range(0, len(fids), 10):
        chunk = fids[i:i + 10]
        body = {"records": [{"id": f, "fields": {F_UAE_PRICE: good[f]}} for f in chunk], "typecast": True}
        r = requests.patch(f"{AT_URL}/{FI_TABLE}", headers=AT_HEADERS, timeout=30, json=body)
        if r.status_code == 429:                       # too many requests -> wait and try once more
            log(f"[{tag}] Airtable busy (429) -> waiting 30s")
            time.sleep(30)
            r = requests.patch(f"{AT_URL}/{FI_TABLE}", headers=AT_HEADERS, timeout=30, json=body)
        if not r.ok:
            log(f"[{tag}] Airtable error {r.status_code}: {r.text[:300]}")
            for f in chunk:
                failed[f] = f"Airtable {r.status_code}"
        else:
            log(f"[{tag}] Airtable updated {i + len(chunk)}/{len(fids)}")
        time.sleep(0.25)                               # Airtable allows 5 requests per second

    done = [f for f in fids if f not in failed] + local
    conn = pg_conn()
    cur = conn.cursor()
    try:
        for f in done:
            if tag == "AUTO":                          # AUTO: Airtable only - our price stays the REAL Shopify price
                cur.execute("UPDATE competitor_table SET auto_sent_price = %s, updated_at = NOW() "
                            "WHERE fi_record_id = %s", (good[f], f))
                continue
            cur.execute("UPDATE competitor_table SET uae_price = %s, uae_price_website = FALSE, auto_sent_price = %s, "
                        "updated_at = NOW() WHERE fi_record_id = %s", (good[f], good[f], f))   # Airtable is right again
            least_for(cur, f)                          # least price / suggested price for this product
        conn.commit()
    finally:
        cur.close()
        conn.close()
    return done, failed


def shopify_set_prices(good, tag="PRICES", history=True):
    """AIRTABLE=off: UAE price of many products ({fi_record_id: price}) straight into SHOPIFY, one by one - exactly
    what the 'Update price' button does (item_edit.shopify_set_uae_price: variant price + UAE price list), then our
    database: competitor_table + item_master UAE price, least / suggested price. Returns (done_ids, failed {id: error}).
    history=False (2026-12-09, user: "automatic changes record in another history option instead of audit log"):
    nothing goes into the Change history (ops.audit_log) - automatic pricing keeps its own record in
    pricing.price_decisions (SECTION 15b, page /price-history)."""
    done, failed = [], {}
    for i, fid in enumerate(good, 1):
        price = round(float(good[fid]), 2)
        conn = pg_conn()
        cur = conn.cursor()
        try:
            res = item_edit.shopify_set_uae_price(conn, fid, price)
            if not res.get("ok"):
                failed[fid] = res.get("error") or "Shopify error"
                log(f"[{tag}] {i}/{len(good)} {fid}: NOT updated - {failed[fid]}")
                continue
            ch = audit.track(cur, "competitor_table", "fi_record_id", fid) if history else None  # QA FIX M6
            cur.execute("UPDATE competitor_table SET uae_price = %s, uae_price_website = TRUE, updated_at = NOW() "
                        "WHERE fi_record_id = %s", (price, fid))
            least_for(cur, fid)
            cur.execute("SELECT to_regclass('item_master') IS NOT NULL")
            if cur.fetchone()[0]:
                cur.execute("UPDATE item_master SET uae_price = %s WHERE fi_record_id = %s", (price, fid))
            if ch:
                ch.done(by=audit.who(f"automatic ({tag})"))
            conn.commit()
            done.append(fid)
            log(f"[{tag}] {i}/{len(good)} {fid}: Shopify + our database AED {price}")
        except Exception as ex:
            conn.rollback()
            failed[fid] = str(ex)[:150]
            log(f"[{tag}] {i}/{len(good)} {fid}: ERROR {failed[fid]}")
        finally:
            cur.close()
            conn.close()
        time.sleep(0.6)                                # Shopify allows ~2 requests per second
    log(f"[{tag}] Shopify: {len(done)} prices updated, {len(failed)} failed")
    return done, failed


def shopify_set_barcode_hook(fid, barcode):
    """AIRTABLE=off: barcode_edit.py 'Edit' barcode -> Shopify variant barcode + item_master (instead of Airtable)."""
    conn = pg_conn()
    try:
        res = item_edit.shopify_set_barcode(conn, fid, barcode)
        if not res.get("ok"):
            return False, res.get("error")
        cur = conn.cursor()
        cur.execute("SELECT to_regclass('item_master') IS NOT NULL")
        if cur.fetchone()[0]:
            cur.execute("UPDATE item_master SET barcode = %s WHERE fi_record_id = %s", (barcode, fid))
        conn.commit()
        return True, None
    finally:
        conn.close()


def airtable_set_barcode(fid, barcode):
    """Write OUR barcode to Airtable French Inventories (field F_BARCODE) for ONE product.
    Used by barcode_edit.py ('Edit' barcode on the cards, admins only). Returns (True, None) or (False, error)."""
    if not in_airtable(fid):                           # made on our website -> only our database (barcode_edit.py)
        log(f"[BARCODE-EDIT] {fid} is not in Airtable -> Airtable skipped")
        return True, None
    body = {"records": [{"id": fid, "fields": {F_BARCODE: barcode}}], "typecast": True}
    try:
        r = requests.patch(f"{AT_URL}/{FI_TABLE}", headers=AT_HEADERS, timeout=30, json=body)
        if r.status_code == 429:                       # too many requests -> wait and try once more
            log("[BARCODE-EDIT] Airtable busy (429) -> waiting 30s")
            time.sleep(30)
            r = requests.patch(f"{AT_URL}/{FI_TABLE}", headers=AT_HEADERS, timeout=30, json=body)
    except requests.RequestException as ex:
        log(f"[BARCODE-EDIT] Airtable not reachable: {ex}")
        return False, "not reachable"
    if not r.ok:
        log(f"[BARCODE-EDIT] Airtable error {r.status_code}: {r.text[:300]}")
        return False, f"error {r.status_code}"
    log(f"[BARCODE-EDIT] Airtable {fid}: {F_BARCODE} = {barcode}")
    return True, None


def airtable_update_fields(fid, fields, tag="AIRTABLE"):
    """Write any fields of ONE French Inventories record, e.g. {"Shopify Description": "..."}.
    Used by description_gen.py ('Create product description'). Returns (True, None) or (False, error)."""
    if not in_airtable(fid):                           # made on our website -> nothing to write in Airtable
        log(f"[{tag}] {fid} is not in Airtable -> Airtable skipped")
        return True, None
    body = {"records": [{"id": fid, "fields": fields}], "typecast": True}
    try:
        r = requests.patch(f"{AT_URL}/{FI_TABLE}", headers=AT_HEADERS, timeout=30, json=body)
        if r.status_code == 429:                       # too many requests -> wait and try once more
            log(f"[{tag}] Airtable busy (429) -> waiting 30s")
            time.sleep(30)
            r = requests.patch(f"{AT_URL}/{FI_TABLE}", headers=AT_HEADERS, timeout=30, json=body)
    except requests.RequestException as ex:
        log(f"[{tag}] Airtable not reachable: {ex}")
        return False, "not reachable"
    if not r.ok:
        log(f"[{tag}] Airtable error {r.status_code}: {r.text[:300]}")
        return False, f"error {r.status_code}"
    log(f"[{tag}] Airtable {fid}: updated {', '.join(fields)}")
    return True, None


# ============================================================ SECTION 15: Automate: brands on automatic -> Airtable UAE Price
# auto_apply() = UAE Price := suggested price for automatic brands | Update price / Update all routes.
# ---------------------------------------------------------------- Automate (Settings -> Automate)
# Brands ticked on /settings/automate are on AUTOMATIC: their UAE Price in Airtable is set to the suggested price
#   - right away when "Update all" is clicked, and
#   - again after every match / least-price run (prices change -> new suggested price -> Airtable updated).
# Unticked brands are MANUAL: nothing is changed automatically (use the Update price buttons yourself).
AUTO_CREATE = """
CREATE TABLE IF NOT EXISTS brand_automation (
    brand       TEXT PRIMARY KEY,            -- brand name as in competitor_table / French Inventories
    auto        BOOLEAN NOT NULL DEFAULT FALSE,
    updated_by  TEXT,                        -- user who ticked / unticked it
    updated_at  TIMESTAMP DEFAULT NOW()
);
"""
auto_lock = threading.Lock()


def auto_brands(cur):
    """Brands that are on automatic (lower case)."""
    log("[AUTO] Reading automatic brands from brand_automation")
    cur.execute(AUTO_CREATE)
    cur.execute("SELECT LOWER(brand) FROM brand_automation WHERE auto")
    return [r[0] for r in cur.fetchall()]


def auto_apply(brands=None, reason=""):
    """Automatic prices (see _auto_apply below), logged as one run 'auto_price' in ops.job_runs
    (2026-12-08, user: "Build on production now"). Some prices not sent -> run status 'partial'."""
    with job_log.Job("auto_price", trigger="system", started_by=reason or None, connect=pg_conn,
                     stats={"reason": reason, "brands_given": brands}) as run:
        result = _auto_apply(brands, reason)
        run.stats.update(result)
        if result.get("failed"):
            run.status = "partial"
        return result


def _auto_apply(brands=None, reason=""):
    """Set UAE Price = suggested price in Airtable for every product of the automatic brands
    (or only `brands`, when given) whose price is different. Products without a suggested price are skipped."""
    with auto_lock:                                    # never two automatic updates at the same time
        if auto_v2_on():                               # 2026-12-09: the Database v2 way (see SECTION 15b below)
            return _auto_apply_v2(brands, reason)
        conn = pg_conn()
        cur = conn.cursor()
        try:
            wanted = [b.lower() for b in brands] if brands is not None else auto_brands(cur)
            conn.commit()
            if not wanted:
                log(f"[AUTO] {reason}: no automatic brands -> nothing to do")
                return {"brands": 0, "products": 0, "updated": 0, "failed": 0}
            cur.execute("""SELECT fi_record_id, suggested_price FROM competitor_table
                           WHERE LOWER(brand) = ANY(%s) AND suggested_price > 0
                             AND auto_sent_price IS DISTINCT FROM suggested_price   -- not uae_price (= Shopify)
                             AND """ + skip_auto.NOT_SKIPPED_SQL, (wanted,))      # 'Skip automatic price' ticked -> left out
            good = {fid: float(p) for fid, p in cur.fetchall()}
            cur.execute("SELECT COUNT(*) FROM competitor_table WHERE LOWER(brand) = ANY(%s) AND no_auto", (wanted,))
            skipped = cur.fetchone()[0]
            if skipped:
                log(f"[AUTO] {reason}: {skipped} products of automatic brands have 'Skip automatic price' ticked -> not changed")
        finally:
            cur.close()
            conn.close()
        log(f"[AUTO] {reason}: {len(wanted)} automatic brands -> {len(good)} products need a new price")
        if not good:
            return {"brands": len(wanted), "products": 0, "updated": 0, "failed": 0}
        done, failed = airtable_set_prices(good, tag="AUTO")
        result = {"brands": len(wanted), "products": len(good), "updated": len(done), "failed": len(failed)}
        log(f"[AUTO DONE] {reason}: {result}")
        return result


# ============================================================ SECTION 15b: automatic prices the Database v2 way
# 2026-12-09 (user: "do as in redesign file"). The problem it solves: since 24 Nov automatic pricing compared the
# suggested price with auto_sent_price (the price it REMEMBERS sending), not with the real Shopify price. That column
# was filled for every product on 24 Nov without the prices being sent, so ~740 products looked "done" and were
# never changed, and products sent since then were sent again on every run (Shopify sending never filled it).
# The design ("FragrantSouq Platform Database v2 - Design", 25 Nov 2026) replaces auto_sent_price with
# pricing.price_decisions: every price change is one row (old price, new price, cheapest competitor, discount,
# cost, LOP, MOP, reason, status, Shopify result, retries). This section does exactly that:
#   1. products of the automatic brands whose suggested price (pricing.v_suggested_price = the same price the
#      Competitor table page shows: stale shop prices, e.g. Niche Gallerie, do not count) is different from our
#      CURRENT UAE price (core.product_listings, web_uae = the Shopify price);
#   2. one decision row per product, status 'pending' (an older unfinished row of that product -> 'superseded');
#   3. sent to Shopify like the 'Update price' button (shopify_set_prices) -> 'sent', or 'failed' + the error;
#      outside LOP / MOP -> 'skipped' (never sent). The same price failing again uses the SAME row (attempts + 1)
#      and after AUTO_V2_MAX_ATTEMPTS tries it is left alone (no Shopify call every run for a missing product).
# SWITCH: on only when Render -> Environment has NEWDB_AUTO_PRICE=on (and Airtable is off). Without it nothing
# changes: the old way above keeps running. Before switching it on, /auto-price/test?secret=RUN_SECRET lists what
# the first run would send (reads only, changes nothing).
AUTO_V2_MAX_ATTEMPTS = 3

AUTO_V2_SQL = """
SELECT ct.fi_record_id, v.product_id, v.sku, v.product_name, b.name::text AS brand,
       v.our_price, v.suggested_price, v.cheapest_price, v.cheapest_shop, v.cheapest_listing_id,
       v.discount_pct, v.unit_cost, v.lop_effective, v.mop
  FROM pricing.v_suggested_price v
  JOIN core.products p          ON p.id = v.product_id
  JOIN core.brands b            ON b.id = p.brand_id
  JOIN public.competitor_table ct ON ct.fi_record_id = p.legacy_id
 WHERE {brands}
   AND v.suggested_price > 0
   AND NOT v.no_auto AND NOT COALESCE(ct.no_auto, FALSE)      -- 'Skip automatic price' ticked -> left out
   AND v.our_price IS DISTINCT FROM v.suggested_price
 ORDER BY v.sku
"""


def auto_v2_on():
    """True = automatic prices go the Database v2 way (NEWDB_AUTO_PRICE=on in Render, Airtable off)."""
    import newdb
    return (not AIRTABLE_ON) and not newdb.production_locked() and newdb.env_on("NEWDB_AUTO_PRICE")


def auto_v2_rows(cur, wanted=None):
    """Products that need a new price, as dicts. Reads only.
    wanted None = the brands on automatic in the new tables (core.brands.auto_price, as in the design; 2026-12-09,
    user: "change to redesign way"); a list (lower case) = only those brands ('Update all' on Settings -> Automate)."""
    if wanted is None:
        cur.execute(AUTO_V2_SQL.format(brands="b.auto_price"))
    else:
        cur.execute(AUTO_V2_SQL.format(brands="LOWER(b.name::text) = ANY(%s)"), (list(wanted),))
    names = [d[0] for d in cur.description]
    return [dict(zip(names, r)) for r in cur.fetchall()]


def _auto_v2_one(row, reason):
    """Decision row + Shopify for ONE product. Returns 'sent', 'failed', 'skipped' or 'given_up'."""
    fid, pid, price = row["fi_record_id"], row["product_id"], row["suggested_price"]
    conn = pg_conn()
    cur = conn.cursor()
    try:
        cur.execute("""SELECT id, new_price, status, attempts FROM pricing.price_decisions
                        WHERE product_id = %s ORDER BY created_at DESC, id DESC LIMIT 1""", (pid,))
        last = cur.fetchone()
        same = last is not None and last[1] == price
        refused = price_outside_limits(cur, fid, float(price))  # LOP / MOP of the old table too (2026-12-08 rule)
        if same and last[2] == "skipped" and refused:           # already recorded as outside LOP / MOP
            conn.commit()                                       # (LOP / MOP changed since -> a new row below)
            return "skipped"
        if same and last[2] in ("pending", "failed"):
            if last[3] >= AUTO_V2_MAX_ATTEMPTS:                 # tried enough times: wait for a person
                conn.commit()
                return "given_up"
            did = last[0]                                       # retry: same row, attempts + 1
        else:
            cur.execute("""UPDATE pricing.price_decisions SET status = 'superseded'
                            WHERE product_id = %s AND status IN ('pending', 'failed')""", (pid,))
            cur.execute("""INSERT INTO pricing.price_decisions
                               (product_id, channel_code, old_price, new_price, cheapest_listing_id, cheapest_price,
                                discount_pct, unit_cost, lop, mop, reason, status, target, created_by)
                           VALUES (%s, 'web_uae', %s, %s, %s, %s, %s, %s, %s, %s, 'auto', 'pending', 'shopify', %s)
                           RETURNING id""",
                        (pid, row["our_price"], price, row["cheapest_listing_id"], row["cheapest_price"],
                         row["discount_pct"], row["unit_cost"], row["lop_effective"], row["mop"],
                         f"automatic ({reason})"[:200]))
            did = cur.fetchone()[0]
        if refused:
            cur.execute("""UPDATE pricing.price_decisions SET status = 'skipped', skip_reason = %s
                            WHERE id = %s""", (refused[:300], did))
            conn.commit()
            log(f"[AUTO-V2] {row['sku']}: not sent - {refused}")
            return "skipped"
        conn.commit()                                           # 'pending' is saved before Shopify is asked
    finally:
        cur.close()
        conn.close()

    done, failed = shopify_set_prices({fid: float(price)}, tag="AUTO", history=False)   # recorded here instead
    ok = fid in done
    conn = pg_conn()
    cur = conn.cursor()
    try:
        cur.execute("""UPDATE pricing.price_decisions
                          SET attempts = attempts + 1, status = %s, error = %s,
                              sent_at = CASE WHEN %s = 'sent' THEN now() ELSE sent_at END
                        WHERE id = %s""",
                    ("sent" if ok else "failed", None if ok else str(failed.get(fid))[:300],
                     "sent" if ok else "failed", did))
        conn.commit()
    finally:
        cur.close()
        conn.close()
    return "sent" if ok else "failed"


def _auto_apply_v2(brands=None, reason=""):
    """Automatic prices the Database v2 way (SECTION 15b). Called by _auto_apply under auto_lock."""
    conn = pg_conn()
    cur = conn.cursor()
    try:
        wanted = [b.lower() for b in brands] if brands is not None else None
        rows = auto_v2_rows(cur, wanted) if wanted is None or wanted else []
        n_brands = len(wanted) if wanted is not None else auto_v2_brand_count(cur)
        conn.commit()
    finally:
        cur.close()
        conn.close()
    log(f"[AUTO-V2] {reason}: {n_brands} automatic brands -> {len(rows)} products differ from the suggested price")
    count = {"sent": 0, "failed": 0, "skipped": 0, "given_up": 0}
    for i, row in enumerate(rows, 1):
        try:
            count[_auto_v2_one(row, reason)] += 1
        except Exception as ex:                                 # one bad product never stops the others
            count["failed"] += 1
            log(f"[AUTO-V2] {row.get('sku')}: ERROR {str(ex)[:200]}")
    result = {"brands": n_brands, "products": len(rows), "updated": count["sent"], "failed": count["failed"],
              "skipped_lop_mop": count["skipped"], "given_up": count["given_up"], "way": "v2"}
    log(f"[AUTO-V2 DONE] {reason}: {result}")
    return result


@app.get("/auto-price/test")
def auto_price_test_route():
    """READS ONLY: what the next automatic run would send the Database v2 way, switch on or off.
    ?secret=RUN_SECRET (or logged in as admin), optional &format=csv (a file for the team to check)."""
    if not can("settings.pricing") and RUN_SECRET and request.args.get("secret") != RUN_SECRET:   # roles (2026-12-14)
        return jsonify({"ok": False, "error": "wrong secret"}), 403
    conn = pg_conn()
    cur = conn.cursor()
    try:
        cur.execute("SET TRANSACTION READ ONLY")
        rows = auto_v2_rows(cur)                                # brands on automatic in the new tables
        n_brands = auto_v2_brand_count(cur)
    finally:
        conn.rollback()
        cur.close()
        conn.close()
    for r in rows:
        old, new = r["our_price"], r["suggested_price"]
        r["change_pct"] = round(float((new - old) / old * 100), 1) if old else None
    if request.args.get("format") == "csv":
        import csv, io
        cols = ["sku", "product_name", "brand", "our_price", "suggested_price", "change_pct", "cheapest_shop",
                "cheapest_price", "lop_effective", "mop"]
        out = io.StringIO()
        w = csv.writer(out)
        w.writerow(cols)
        for r in rows:
            w.writerow([r[c] for c in cols])
        return out.getvalue(), 200, {"Content-Type": "text/csv; charset=utf-8",
                                     "Content-Disposition": "attachment; filename=auto_price_test.csv"}
    by_shop = {}
    for r in rows:
        by_shop[r["cheapest_shop"] or "-"] = by_shop.get(r["cheapest_shop"] or "-", 0) + 1
    return jsonify({"ok": True, "switch_on": auto_v2_on(), "automatic_brands": n_brands, "products": len(rows),
                    "price_down": sum(1 for r in rows if r["our_price"] and r["suggested_price"] < r["our_price"]),
                    "price_up": sum(1 for r in rows if r["our_price"] and r["suggested_price"] > r["our_price"]),
                    "no_price_now": sum(1 for r in rows if not r["our_price"]),
                    "change_over_20_pct": sum(1 for r in rows if r["change_pct"] is not None and abs(r["change_pct"]) > 20),
                    "by_cheapest_shop": dict(sorted(by_shop.items(), key=lambda kv: -kv[1])),
                    "first_50": [{k: (float(v) if isinstance(v, Decimal) else v) for k, v in r.items()
                                  if k in ("sku", "our_price", "suggested_price", "change_pct", "cheapest_shop")}
                                 for r in rows[:50]]})


def auto_v2_brand_count(cur):
    """How many brands are on automatic in the new tables (core.brands.auto_price). Reads only."""
    cur.execute("SELECT COUNT(*) FROM core.brands WHERE auto_price")
    return cur.fetchone()[0]


@app.post("/automate/save")
def automate_save_route():
    """'Update all' on /settings/automate. Body: {"auto": [brands ticked], "manual": [brands unticked]}.
    Saves the choice, then updates the newly automatic brands' prices in Airtable in the background."""
    # QA FIX H1 (2026-12-01, user: "fix H1"): only admins may switch brands to automatic (it changes store prices).
    if not can("settings.automate"):   # role management (2026-12-11): was "admins only"
        log(f"[AUTOMATE] Refused: {g.get('user')} is not an admin")
        return jsonify({"ok": False, "error": "Your role does not allow this."}), 403
    body = request.get_json(silent=True) or {}
    auto = [str(b).strip() for b in body.get("auto") or [] if str(b).strip()]
    manual = [str(b).strip() for b in body.get("manual") or [] if str(b).strip()]
    if not auto and not manual:
        return jsonify({"ok": False, "error": "Nothing changed"}), 400
    user = g.get("user") or "unknown"
    conn = pg_conn()
    cur = conn.cursor()
    try:
        cur.execute(AUTO_CREATE)
        audit_done = audit.track_many(cur, "brand_automation", "brand", auto + manual)   # QA FIX M6
        rows = [(b, True, user) for b in auto] + [(b, False, user) for b in manual]
        execute_values(cur, """INSERT INTO brand_automation (brand, auto, updated_by) VALUES %s
                               ON CONFLICT (brand) DO UPDATE SET auto = EXCLUDED.auto,
                                   updated_by = EXCLUDED.updated_by, updated_at = NOW()""", rows)
        if auto_v2_on():                                     # 2026-12-09: the Database v2 way (SECTION 15b)
            to_update = len(auto_v2_rows(cur, [b.lower() for b in auto])) if auto else 0
        else:
            cur.execute("""SELECT COUNT(*) FROM competitor_table WHERE LOWER(brand) = ANY(%s) AND suggested_price > 0
                             AND auto_sent_price IS DISTINCT FROM suggested_price AND """ + skip_auto.NOT_SKIPPED_SQL,
                        ([b.lower() for b in auto],))
            to_update = cur.fetchone()[0]
        import newdb                                         # 2026-12-03 (database v2): automatic brands in the new
        newdb.mirror_price_settings_safe(cur, "AUTOMATE")    # tables at once (does nothing while production is locked)
        audit_done()                                         # 2026-12-04 change history (from test, QA fix M6)
        conn.commit()
    finally:
        cur.close()
        conn.close()
    log(f"[AUTO] {user} set AUTOMATIC: {auto or '-'} | MANUAL: {manual or '-'} | {to_update} products to update now")
    if auto and to_update:
        threading.Thread(target=lambda: auto_apply(auto, reason=f"Update all by {user}"), daemon=True).start()
    return jsonify({"ok": True, "auto": len(auto), "manual": len(manual), "to_update": to_update})


# 2026-12-08 (user: "make Update price admin-only and respect LOP/MOP"): the 'Update price' button and the
# 'Update all' bar change the LIVE price on fragrantsouq.com, so only admins may use them, and a price below the
# product's LOP or above its MOP is refused (equal to LOP / MOP is allowed). Nothing is sent to Shopify when refused.
def price_outside_limits(cur, fid, price):
    """Plain-English reason when `price` is below the product's LOP or above its MOP, else None.
    Empty LOP / MOP = no limit (same rule as suggested_price.apply_lop_mop)."""
    cur.execute("SELECT lop, mop FROM competitor_table WHERE fi_record_id = %s", (fid,))
    lop, mop = cur.fetchone() or (None, None)
    if lop is not None and price < float(lop):
        return f"AED {price:g} is below the LOP (AED {float(lop):g}) of this product. Change the LOP first if this price is right."
    if mop is not None and price > float(mop):
        return f"AED {price:g} is above the MOP (AED {float(mop):g}) of this product. Change the MOP first if this price is right."
    return None


@app.post("/competitor/update-prices")
def ct_update_prices_route():
    """'Update all' bar on /competitors: set UAE Price in Airtable for SEVERAL products at once.
    Body (JSON): {"items": [{"fi_record_id": "recXXX", "price": 79}, ...]}  (max 50 = one page)
    ADMINS ONLY; a product whose price is outside its LOP / MOP is skipped (listed in "refused")."""
    if not can("pricing.update"):                            # role management (2026-12-14): was role == "admin"
        log(f"[PRICES] {g.get('user')} ({g.get('role')}) has no pricing.update -> bulk price update refused")
        return jsonify({"ok": False, "error": "Your role does not allow price updates"}), 403
    items = (request.get_json(silent=True) or {}).get("items") or []
    good, skipped, refused = {}, [], {}
    for it in items[:50]:
        fid = str(it.get("fi_record_id") or "").strip()
        try:
            price = round(float(it.get("price")), 2)
        except (TypeError, ValueError):
            skipped.append(fid); continue
        if fid.startswith(OWN_ID_PREFIXES) and 0 < price < 100000:
            good[fid] = price
        else:
            skipped.append(fid)
    if good:                                                 # LOP / MOP check before anything goes to Shopify
        conn = pg_conn()
        cur = conn.cursor()
        try:
            for fid in list(good):
                why = price_outside_limits(cur, fid, good[fid])
                if why:
                    refused[fid] = why
                    del good[fid]
                    log(f"[PRICES] {fid}: refused - {why}")
        finally:
            cur.close()
            conn.close()
    if not good:
        msg = (f"{len(refused)} product(s) are outside their LOP / MOP - nothing updated" if refused
               else "No valid prices to update")
        return jsonify({"ok": False, "error": msg, "refused": refused, "skipped": skipped}), 400
    log(f"[PRICES] Bulk update by {g.get('user')} for {len(good)} products "
        f"({len(skipped)} skipped, {len(refused)} outside LOP / MOP)")

    done, failed = airtable_set_prices(good, tag="PRICES")
    log(f"[PRICES] Done: {len(done)} updated, {len(failed)} failed, {len(skipped)} skipped, {len(refused)} refused")
    problems = []
    if failed:
        problems.append(f"{len(failed)} not updated")
    if refused:
        problems.append(f"{len(refused)} outside their LOP / MOP, not updated")
    return jsonify({"ok": not failed and not refused, "updated": len(done), "failed": failed, "skipped": skipped,
                    "refused": refused, "error": (" | ".join(problems) or None)})


# ============================================================ SECTION 16: our product pages (fragrantsouq.com) + remaining routes
# /competitor/load-our-links, match-xx routes, /competitor/update-price, /competitor/update-least.
# ---------------------------------------------------------------- OUR product pages (fragrantsouq.com)
OUR_SITE = os.environ.get("OUR_SITE", "https://fragrantsouq.com")


def our_product_link(p, v, in_stock):
    """(link, title, in stock) of one size of a Shopify product. More than one size -> the link opens the right one."""
    url = f"{OUR_SITE}/products/{p.get('handle')}"
    if len(p.get("variants", [])) > 1:
        url += f"?variant={v.get('id')}"
    return url, (p.get("title") or "").strip(), in_stock


def can_be_bought(v):
    """Same as "available" in Shopify's public list: stock not tracked, or sold when out of stock, or stock above 0."""
    return (not v.get("inventory_management") or v.get("inventory_policy") == "continue"
            or int(v.get("inventory_quantity") or 0) > 0)


def our_stock_numbers():
    """Stock NUMBER of every SKU on fragrantsouq.com: Shopify ADMIN API (the public list only says in / out of stock).
    Uses Render env SHOPIFY_SHOP + SHOPIFY_API_TOKEN (same as 'Create in website'). Returns {SKU: qty} ({} when the
    token is missing or Shopify refuses - the page then simply shows no stock number).
    The same pass also fills LAST_SHOPIFY: "variant_price", "links" {SKU: (link, title, in stock)} of the products
    customers can see, and "complete" (True only when EVERY page was read) - see ct_load_our_links, 2026-12-15."""
    LAST_SHOPIFY.update(variant_price={}, links={}, complete=False)
    import shopify_create as sc                          # fixed token, or client id + secret (Dev Dashboard app)
    shop, ver = sc.SHOP, sc.API_VERSION
    if not shop or not sc.TOKEN:
        log("[OUR-QTY] SHOPIFY_SHOP / SHOPIFY_API_TOKEN (or SHOPIFY_CLIENT_ID + SECRET) not set -> no stock numbers")
        return {}
    try:
        token = sc.access_token()
    except Exception as ex:
        log(f"[OUR-QTY] no Shopify token: {ex} -> no stock numbers")
        return {}
    url = f"https://{shop}/admin/api/{ver}/products.json"
    params = {"limit": 250, "fields": "id,title,handle,status,published_at,variants"}
    qty, pages = {}, 0
    links = LAST_SHOPIFY["links"]
    vprice = LAST_SHOPIFY["variant_price"]                  # SKU -> variant price (read in the same pass, 2026-11-24)
    while url and pages < 200:
        try:
            r = requests.get(url, params=params, headers={"X-Shopify-Access-Token": token}, timeout=60)
        except requests.RequestException as ex:
            log(f"[OUR-QTY] network error {ex} -> stock numbers incomplete")
            break
        if r.status_code == 429:                         # Shopify: too fast -> wait and try the same page again
            time.sleep(2)
            continue
        if not r.ok:
            log(f"[OUR-QTY] Shopify answered HTTP {r.status_code}: {r.text[:150]} -> stock numbers stop here")
            break
        for p in r.json().get("products", []):
            # on the website = active + published on the Online Store (drafts and hidden products get no link)
            on_site = p.get("status") == "active" and bool(p.get("published_at"))
            for v in p.get("variants", []):
                sku = (v.get("sku") or "").strip().upper()
                if sku and on_site and sku not in links:
                    links[sku] = our_product_link(p, v, can_be_bought(v))
                if sku and v.get("inventory_quantity") is not None:
                    qty[sku] = qty.get(sku, 0) + int(v["inventory_quantity"])   # same SKU twice -> added up
                if sku and v.get("price") not in (None, "") and sku not in vprice:
                    vprice[sku] = round(float(v["price"]), 2)
        pages += 1
        nxt = re.search(r'<([^>]+)>;\s*rel="next"', r.headers.get("Link", ""))  # Shopify pages: Link header
        url, params = (nxt.group(1), None) if nxt else (None, None)
        time.sleep(0.5)
    LAST_SHOPIFY["complete"] = not url                       # a next page is left = stopped early
    log(f"[OUR-QTY] {len(qty)} SKUs with a stock number ({pages} pages read from Shopify admin)")
    return qty


# ---- OUR UAE PRICE FROM SHOPIFY (2026-11-24, user: "the price shown as our price is completely different from our
# website price" - AMF1085 table 80, fragrantsouq.com 120; choice: "Read it from Shopify"). The price a UAE customer
# pays = the Shopify "United Arab Emirates" PRICE LIST price (same list the Update price button writes), else the
# variant price. Read in load-our-links (with the stock numbers) -> competitor_table.uae_price (+ uae_price_website so
# Load from Airtable keeps it) for every SKU whose price differs, then least + suggested price of those products.
# Daily by our_shopify_scheduler (OUR_SYNC_TIME India); Render env OUR_SHOPIFY_SYNC=off = no daily run. Log [OUR-PRICE].
LAST_SHOPIFY = {}
UAE_PRICE_QUERY = """query($id: ID!, $after: String) { priceList(id: $id) { currency
  prices(first: 250, after: $after, originType: FIXED) { pageInfo { hasNextPage endCursor }
    edges { node { price { amount } variant { sku } } } } } }"""


def uae_price_list():
    """{SKU: fixed UAE price} from the Shopify 'United Arab Emirates' price list ({} when it cannot be read)."""
    import shopify_create as sc
    out, after, pages = {}, None, 0
    try:
        while pages < 200:
            res = sc.shopify_graphql(UAE_PRICE_QUERY, {"id": sc.PRICE_LIST_IDS["UAE"], "after": after})
            pl = (res.get("data") or {}).get("priceList") or {}
            if res.get("errors") or not pl:
                log(f"[OUR-PRICE] UAE price list not read: {str(res.get('errors'))[:200]}")
                break
            prices = pl.get("prices") or {}
            for e in prices.get("edges") or []:
                n = e.get("node") or {}
                sku = ((n.get("variant") or {}).get("sku") or "").strip().upper()
                amt = (n.get("price") or {}).get("amount")
                if sku and amt not in (None, "") and sku not in out:
                    out[sku] = round(float(amt), 2)
            pages += 1
            info = prices.get("pageInfo") or {}
            if not info.get("hasNextPage"):
                break
            after = info.get("endCursor")
            time.sleep(0.3)
    except Exception as ex:
        log(f"[OUR-PRICE] UAE price list not read: {ex}")
    log(f"[OUR-PRICE] UAE price list: {len(out)} SKUs with a fixed price ({pages} pages)")
    return out


# ---- 2026-11-30 (user: "our price showing suggested price as price in shopify" - YSL1029 table/admin 343,
# fragrantsouq.com 348): the price a UAE customer SEES = Shopify contextualPricing for country AE (UAE price list +
# market adjustment / rounding), read for every variant. Used by save_our_shopify_prices; {} -> old price list read.
UAE_SHOWN_QUERY = """query($after: String) { productVariants(first: 250, after: $after) {
  pageInfo { hasNextPage endCursor }
  nodes { sku contextualPricing(context: {country: AE}) { price { amount } } } } }"""


def uae_customer_prices():
    """{SKU: price a UAE customer sees on fragrantsouq.com} ({} when it cannot be read)."""
    import shopify_create as sc
    out, after, pages = {}, None, 0
    try:
        while pages < 400:
            res = None
            for wait in (0, 5, 15, 30):
                if wait:
                    time.sleep(wait)
                res = sc.shopify_graphql(UAE_SHOWN_QUERY, {"after": after})
                if "THROTTLED" not in str(res.get("errors") or ""):
                    break
            data = (res.get("data") or {}).get("productVariants") or {}
            if res.get("errors") or not data:
                log(f"[OUR-PRICE] UAE shop prices not read (page {pages + 1}): {str(res.get('errors'))[:200]}")
                return {}                                  # half a list is worse than none -> old way
            for n in data.get("nodes") or []:
                sku = (n.get("sku") or "").strip().upper()
                amt = ((n.get("contextualPricing") or {}).get("price") or {}).get("amount")
                if sku and amt not in (None, "") and sku not in out:
                    out[sku] = round(float(amt), 2)
            pages += 1
            info = data.get("pageInfo") or {}
            if not info.get("hasNextPage"):
                break
            after = info.get("endCursor")
            time.sleep(1)
    except Exception as ex:
        log(f"[OUR-PRICE] UAE shop prices not read: {ex}")
        return {}
    log(f"[OUR-PRICE] UAE shop prices: {len(out)} SKUs ({pages} pages)")
    return out


def save_our_shopify_prices(cur, wanted=None):
    """Shopify UAE price (price list, else variant price) -> competitor_table.uae_price where it differs.
    Uses the variant prices of the last our_stock_numbers() pass. Returns how many products changed."""
    vprice = LAST_SHOPIFY.get("variant_price") or {}
    if not vprice:
        log("[OUR-PRICE] no Shopify variant prices read -> our prices not changed")
        return 0
    shown = uae_customer_prices()                           # the price a UAE customer really SEES (2026-11-30)
    prices = {**vprice, **(shown or uae_price_list())}      # else: price list wins over the variant price
    diff = [k for k, v in shown.items() if k in vprice and abs(vprice[k] - v) >= 0.01]
    if diff:
        log(f"[OUR-PRICE] {len(diff)} SKUs: UAE shop price differs from the Shopify variant price "
            f"(e.g. {', '.join(f'{k} {vprice[k]}->{shown[k]}' for k in diff[:8])})")
    sql = """UPDATE competitor_table c SET uae_price = v.price, uae_price_website = TRUE, updated_at = NOW()
               FROM (VALUES %s) AS v(sku, price)
              WHERE UPPER(TRIM(c.sku)) = v.sku AND c.uae_price IS DISTINCT FROM v.price"""
    if wanted:
        sql += cur.mogrify(" AND LOWER(c.brand) = ANY(%s)", [wanted]).decode().replace("%", "%%")
    rows = execute_values(cur, sql + " RETURNING c.fi_record_id, c.sku", [(k, v) for k, v in prices.items()],
                          template="(%s, %s::numeric)", page_size=1000, fetch=True)
    for fid, _ in rows:                                      # least + suggested price of the changed products
        price_triggers.recalc_product(cur, fid, "OUR-PRICE")
    log(f"[OUR-PRICE] {len(rows)} products got their Shopify UAE price"
        + (f" (e.g. {', '.join(r[1] for r in rows[:8])})" if rows else ""))
    return len(rows)


def our_public_links():
    """({SKU: (link, title, in stock)}, complete?) from the PUBLIC products.json of our website (250 per page).
    Only the second choice since 2026-12-15: the website can block our server (HTTP 403)."""
    by_sku, products_read, page = {}, 0, 1
    while page <= 100:                                   # Shopify limit: 100 pages x 250 = 25,000 products
        r = None
        for wait in (0, 10, 30, 60):
            if wait:
                log(f"[OUR] page {page}: busy, retry in {wait}s")
                time.sleep(wait)
            try:
                r = requests.get(f"{OUR_SITE}/products.json", params={"limit": 250, "page": page},
                                 headers=SAMAWA_HEADERS, timeout=60)
            except requests.RequestException as ex:
                log(f"[OUR] page {page}: network error {ex}")
                r = None
                continue
            if r.status_code == 429 or r.status_code >= 500:
                continue
            break
        if r is None or not r.ok:
            log(f"[OUR] page {page}: stopped (HTTP {getattr(r, 'status_code', '-')})")
            return by_sku, False
        try:
            products = r.json().get("products", [])
        except ValueError:                               # a "are you a robot" page instead of the list
            log(f"[OUR] page {page}: stopped (the answer is not a product list)")
            return by_sku, False
        for p in products:
            for v in p.get("variants", []):
                sku = (v.get("sku") or "").strip().upper()
                if sku:
                    by_sku[sku] = our_product_link(p, v, bool(v.get("available")))
        products_read += len(products)
        log(f"[OUR] page {page}: {len(products)} products (total {products_read}, {len(by_sku)} SKUs)")
        if len(products) < 250:
            return by_sku, True
        page += 1
        time.sleep(1)
    return by_sku, False


def ct_load_our_links(only_brands=None):
    """Read every product of our Shopify store and save our_link + our_title + our_stock (and stock number, UAE price)
    in competitor_table, matched by SKU (Shopify variant SKU = French Inventories SKU).
    only_brands = list of brand names -> only those brands' rows are changed (Brands page -> Refresh).

    2026-12-15 (user: "on saturday the product shows not on fragrantsouq even the product is present in website"):
    on 12 Dec the public website answered HTTP 403 on page 1 and ALL links were wiped. Now:
      - the links come from the Shopify ADMIN API (same pass as the stock numbers); public list = second choice
      - old links / stock numbers are only cleared after a COMPLETE read; otherwise they stay and the summary
        has "error" (the daily job then tries again)."""
    started = time.time()
    summary = {"step": "load-our-links", "links_from": "Shopify admin", "shopify_skus": 0, "linked": 0}
    state["last_summary"] = summary
    qty = our_stock_numbers()                            # stock NUMBER (Shopify admin) -> our_stock_qty
    qty_ok = LAST_SHOPIFY["complete"]
    by_sku, links_ok = LAST_SHOPIFY["links"], qty_ok
    if not (links_ok and by_sku):
        log("[OUR] links not read from Shopify admin -> trying the public website")
        summary["links_from"] = "public website"
        by_sku, links_ok = our_public_links()
    links_ok = bool(links_ok and by_sku)                 # an empty list is never believed
    summary["shopify_skus"] = len(by_sku)
    problems = []
    if not links_ok:
        problems.append("links not read completely, old links kept")
    if not qty_ok:
        problems.append("stock numbers not read completely, old numbers kept")
    if problems:
        summary["error"] = "; ".join(problems)
        log(f"[OUR] {summary['error']}")

    conn = pg_conn()
    cur = conn.cursor()
    try:
        cur.execute(CT_CREATE)
        wanted = [b.strip().lower() for b in only_brands] if only_brands else None
        brand_sql = " AND LOWER(TRIM(c.brand)) = ANY(%s)" if wanted else ""
        if links_ok:
            cur.execute("UPDATE competitor_table c SET our_link = NULL, our_title = NULL, our_stock = NULL WHERE TRUE"
                        + brand_sql, [wanted] if wanted else [])
            rows = [(k, u, t, st) for k, (u, t, st) in by_sku.items()]
            sql = """UPDATE competitor_table c SET our_link = v.url, our_title = v.title, our_stock = v.stock
                     FROM (VALUES %s) AS v(sku, url, title, stock)
                     WHERE UPPER(TRIM(c.sku)) = v.sku"""
            if wanted:                                # only these brands (values are quoted by mogrify)
                sql += cur.mogrify(brand_sql, [wanted]).decode().replace("%", "%%")   # % in a name stays literal
            execute_values(cur, sql, rows, page_size=1000)
        if qty and qty_ok:
            cur.execute("UPDATE competitor_table c SET our_stock_qty = NULL WHERE TRUE" + brand_sql,
                        [wanted] if wanted else [])
            qsql = """UPDATE competitor_table c SET our_stock_qty = v.qty FROM (VALUES %s) AS v(sku, qty)
                      WHERE UPPER(TRIM(c.sku)) = v.sku"""
            if wanted:
                qsql += cur.mogrify(brand_sql, [wanted]).decode().replace("%", "%%")
            execute_values(cur, qsql, list(qty.items()), page_size=1000)
            summary["stock_numbers"] = len(qty)
        if qty:
            summary["our_prices_changed"] = save_our_shopify_prices(cur, wanted)   # our UAE price = Shopify
        if links_ok:
            out = sum(1 for _, _, st in by_sku.values() if not st)
            log(f"[OUR] {out} of {len(by_sku)} SKUs are OUT OF STOCK on fragrantsouq.com")
        cur.execute("SELECT COUNT(*), COUNT(our_link) FROM competitor_table")
        total, linked = cur.fetchone()
        conn.commit()
    finally:
        cur.close()
        conn.close()
    summary.update(linked=linked, not_on_shopify=total - linked, seconds=round(time.time() - started, 1))
    log(f"[OUR DONE] {summary}")
    return summary


@app.get("/competitor/load-our-links")
def ct_load_our_links_route():
    # /competitor/load-our-links?secret=XXX -> our product page link for every product (by SKU)
    log("[ROUTE] /competitor/load-our-links called")
    return _ct_start(ct_load_our_links, "CT-OUR")


@app.get("/competitor/match-ng")
def ct_match_ng_route():
    # /competitor/match-ng?secret=XXX -> Niche Gallerie link / price / stock / suggestion for every product
    log("[ROUTE] /competitor/match-ng called")
    return _ct_start(ct_match_ng, "CT-NG")


@app.get("/competitor/match-oe")
def ct_match_oe_route():
    # /competitor/match-oe?secret=XXX -> Oud Elite link / price / stock / suggestion for every product
    log("[ROUTE] /competitor/match-oe called")
    return _ct_start(ct_match_oe, "CT-OE")


@app.get("/competitor/match-ah")
def ct_match_ah_route():
    # /competitor/match-ah?secret=XXX -> Al Haramain link / price / stock / suggestion for every product
    log("[ROUTE] /competitor/match-ah called")
    return _ct_start(ct_match_ah, "CT-AH")


@app.get("/competitor/match-rf")
def ct_match_rf_route():
    # /competitor/match-rf?secret=XXX -> Reef Perfumes link / price / stock / suggestion for every product
    log("[ROUTE] /competitor/match-rf called")
    return _ct_start(ct_match_rf, "CT-RF")


@app.get("/competitor/match-jm")
def ct_match_jm_route():
    # /competitor/match-jm?secret=XXX -> Ajmal link / price / stock / suggestion for every product
    log("[ROUTE] /competitor/match-jm called")
    return _ct_start(ct_match_jm, "CT-JM")


@app.get("/competitor/match-jz")
def ct_match_jz_route():
    # /competitor/match-jz?secret=XXX -> Al Jazeera Perfumes link / price / stock / suggestion for every product
    log("[ROUTE] /competitor/match-jz called")
    return _ct_start(ct_match_jz, "CT-JZ")


@app.get("/competitor/match-ao")
def ct_match_ao_route():
    # /competitor/match-ao?secret=XXX -> Arabian Oud link / price / stock / suggestion for every product
    log("[ROUTE] /competitor/match-ao called")
    return _ct_start(ct_match_ao, "CT-AO")


@app.get("/competitor/match-aq")
def ct_match_aq_route():
    # /competitor/match-aq?secret=XXX -> Abdul Samad Al Qurashi link / price / stock / suggestion for every product
    log("[ROUTE] /competitor/match-aq called")
    return _ct_start(ct_match_aq, "CT-AQ")


@app.get("/competitor/match-br")
def ct_match_br_route():
    # /competitor/match-br?secret=XXX -> Brands Perfume link / price / stock / suggestion for every product
    log("[ROUTE] /competitor/match-br called")
    return _ct_start(ct_match_br, "CT-BR")


@app.get("/competitor/match-kh")
def ct_match_kh_route():
    # /competitor/match-kh?secret=XXX -> Khaltat link / price / stock / suggestion for every product
    log("[ROUTE] /competitor/match-kh called")
    return _ct_start(ct_match_kh, "CT-KH")


@app.get("/competitor/match-an")
def ct_match_an_route():
    # /competitor/match-an?secret=XXX -> Anfasic link / price / stock / suggestion for every product
    log("[ROUTE] /competitor/match-an called")
    return _ct_start(ct_match_an, "CT-AN")


@app.get("/competitor/match-ep")
def ct_match_ep_route():
    # /competitor/match-ep?secret=XXX -> Emirates Pride link / price / stock / suggestion for every product
    log("[ROUTE] /competitor/match-ep called")
    return _ct_start(ct_match_ep, "CT-EP")


@app.get("/competitor/match-mh")
def ct_match_mh_route():
    # /competitor/match-mh?secret=XXX -> MHG Boutique link / price / stock / suggestion for every product
    log("[ROUTE] /competitor/match-mh called")
    return _ct_start(ct_match_mh, "CT-MH")


@app.get("/competitor/match-pd")
def ct_match_pd_route():
    # /competitor/match-pd?secret=XXX -> Perfume Dubai link / price / stock / suggestion for every product
    log("[ROUTE] /competitor/match-pd called")
    return _ct_start(ct_match_pd, "CT-PD")


@app.get("/competitor/match-am")
def ct_match_am_route():
    # /competitor/match-am?secret=XXX -> Amberiya link / price / stock / suggestion for every product
    log("[ROUTE] /competitor/match-am called")
    return _ct_start(ct_match_am, "CT-AM")


@app.get("/competitor/match-on")
def ct_match_on_route():
    # /competitor/match-on?secret=XXX -> Ounass link / price / stock / suggestion for every product
    log("[ROUTE] /competitor/match-on called")
    return _ct_start(ct_match_on, "CT-ON")


@app.get("/competitor/match-aj")
def ct_match_aj_route():
    # /competitor/match-aj?secret=XXX -> Al Injaz link / price / stock / suggestion for every product
    log("[ROUTE] /competitor/match-aj called")
    return _ct_start(ct_match_aj, "CT-AJ")


@app.get("/competitor/match-vp")
def ct_match_vp_route():
    # Step 4: /competitor/match-vp?secret=XXX -> V Perfumes link / price / stock / suggestion for every product
    log("[ROUTE] /competitor/match-vp called")
    return _ct_start(ct_match_vp, "CT-VP")


@app.post("/competitor/update-price")
def ct_update_price_route():
    """'Update price' button on /competitors: the new UAE price goes STRAIGHT INTO SHOPIFY (no Airtable):
    variant price + 'United Arab Emirates' price list (item_edit.shopify_set_uae_price), then our database:
    competitor_table.uae_price (+ uae_price_website -> Airtable load keeps it) + least price, item_master.uae_price.
    Body (JSON): {"fi_record_id": "recXXXX", "price": 79}
    ADMINS ONLY, and the price must be between the product's LOP and MOP (2026-12-08, see price_outside_limits)."""
    if not can("pricing.update"):                            # role management (2026-12-14): was role == "admin"
        log(f"[PRICE] {g.get('user')} ({g.get('role')}) has no pricing.update -> Update price refused")
        return jsonify({"ok": False, "error": "Your role does not allow price updates"}), 403
    body = request.get_json(silent=True) or {}
    fid = str(body.get("fi_record_id") or "").strip()
    try:
        price = round(float(body.get("price")), 2)
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "Price must be a number"}), 400
    if not fid.startswith(OWN_ID_PREFIXES) or not (0 < price < 100000):
        return jsonify({"ok": False, "error": "Wrong product or price (must be between 0 and 100,000)"}), 400
    log(f"[PRICE] Update requested by {g.get('user')}: {fid} -> AED {price} (Shopify, no Airtable)")

    conn = pg_conn()
    cur = conn.cursor()
    shopify_done = False
    why = price_outside_limits(cur, fid, price)              # LOP / MOP: refused BEFORE Shopify is touched
    if why:
        log(f"[PRICE] {fid}: refused - {why}")
        cur.close()
        conn.close()
        return jsonify({"ok": False, "error": why}), 400
    try:
        # 1) Shopify first - nothing is saved here when Shopify did not take it
        res = item_edit.shopify_set_uae_price(conn, fid, price)
        if not res.get("ok"):
            log(f"[PRICE] {fid}: NOT updated - {res.get('error')}")
            return jsonify({"ok": False, "error": res.get("error")}), 502
        shopify_done = True
        log(f"[PRICE] Shopify updated: {fid} -> {res.get('answer')}")
        ch = audit.track(cur, "competitor_table", "fi_record_id", fid)     # QA FIX M6: change history
        # 2) Postgres: our price + least price / least priced website for the page
        cur.execute("UPDATE competitor_table SET uae_price = %s, uae_price_website = TRUE, updated_at = NOW() "
                    "WHERE fi_record_id = %s", (price, fid))
        # least + suggested price of THIS product only (was LEAST_SQL = every product: slow, and it waited on /
        # clashed with a running download or match -> error page "Unexpected token '<'", 2026-11-03, MCV1003)
        least_for(cur, fid)
        cur.execute("SELECT least_price, least_priced_website FROM competitor_table WHERE fi_record_id = %s", (fid,))
        row = cur.fetchone()
        # Item Master shows the same UAE price; marked as edited -> an Airtable load keeps it
        cur.execute("SELECT to_regclass('item_master') IS NOT NULL")
        if cur.fetchone()[0]:
            cur.execute("UPDATE item_master SET uae_price = %s, edited_fields = COALESCE(edited_fields, '{}'::jsonb) "
                        "|| jsonb_build_object('uae_price', %s::text) WHERE fi_record_id = %s",
                        (price, g.get("user") or "update price", fid))
        ch.done()
        conn.commit()
    except Exception as ex:                          # always a readable answer (never the HTML error page)
        conn.rollback()
        log(f"[PRICE] {fid}: ERROR {ex}\n{traceback.format_exc()}")
        msg = (f"Shopify IS updated to AED {price}, but our database was not ({str(ex)[:150]}) - click Update price again"
               if shopify_done else f"Error: {str(ex)[:200]}")
        return jsonify({"ok": False, "error": msg}), 500
    finally:
        cur.close()
        conn.close()
    least, site = (row or (None, None))
    log(f"[PRICE] Done: {fid} -> AED {price} | least now {least} ({site})")
    return jsonify({"ok": True, "price": price,
                    "least_price": float(least) if least is not None else None, "least_site": site})


# ---- LOP / MOP: Save route + rule live in price_limits.py; here app.py gives it the functions it needs
price_limits.init(connect=pg_conn, create_sql=CT_CREATE,
                  automatic_brands=auto_brands, push_prices=airtable_set_prices)
skip_auto.init(connect=pg_conn, create_sql=CT_CREATE,          # 'Skip automatic price' checkbox (skip_auto.py)
               automatic_brands=auto_brands, push_prices=airtable_set_prices)
link_edit.init(connect=pg_conn, create_sql=CT_CREATE,          # 'Edit link' for admins (link_edit.py)
               link_sisters=link_sisters_for, recalc_one=least_for)
item_edit.AIRTABLE_ON = item_edit.AIRTABLE_ON and AIRTABLE_ON      # AIRTABLE=off -> Item Master Save: Shopify + database only
barcode_edit.init(connect=pg_conn, airtable_barcode=airtable_set_barcode if AIRTABLE_ON else shopify_set_barcode_hook)   # 'Edit' our barcode (barcode_edit.py)
stock_edit.init(connect=pg_conn)                                             # 'Edit' our stock -> Shopify (stock_edit.py)
stock_sync.init(connect=pg_conn)                                             # 'Sync the stock' list (stock_sync.py)
mcp_server.init(connect=pg_conn)                                             # MCP endpoint, read only (mcp_server.py)
if bundle:
    bundle.init(connect=pg_conn, read_airtable=at_list)                      # Bundle menu + Airtable import (bundle.py)
shopify_prices.init(connect=pg_conn)                                         # Item Master: prices FROM Shopify (shopify_prices.py)
item_master.init(connect=pg_conn, read_airtable=at_list,       # Item Master: Airtable -> item_master (item_master.py)
                 fi_table=FI_TABLE, brands_table=BRANDS_TABLE, brands_name_field=BRANDS_NAME_FIELD,
                 run_secret=RUN_SECRET)


def at_find_brand(name):
    """Airtable brands record id of a brand name (any capitals) - Item Master Save writes Brand (a LINKED field)."""
    if not AIRTABLE_ON:
        return None
    safe = str(name).replace("\\", "").replace("'", "\\'").strip().lower()
    recs = at_list(BRANDS_TABLE, {"filterByFormula": f"LOWER(TRIM({{{BRANDS_NAME_FIELD}}}))='{safe}'",
                                  "fields[]": BRANDS_NAME_FIELD, "pageSize": 5})
    log(f"[ITEM-AIRTABLE] brand {name!r} -> {recs[0]['id'] if recs else 'NOT in the brands table'}")
    return recs[0]["id"] if recs else None


item_master._hooks.update(                                     # Item Master Save -> also Airtable (item_edit SECTION 7)
    write_airtable=lambda fid, fields: airtable_update_fields(fid, fields, "ITEM-AIRTABLE"),
    find_brand=at_find_brand)
description_gen.init(connect=pg_conn,                           # 'Create product description' (description_gen.py)
                     write_airtable=lambda fid, fields: airtable_update_fields(fid, fields, "DESC"))  # only if ALSO_WRITE_AIRTABLE
shopify_create.init(connect=pg_conn)                           # 'Create in website' (shopify_create.py)
run_history.init(connect=pg_conn)                              # Run history of the buttons (run_history.py)
audit.init(connect=pg_conn)                                    # Change history page (audit.py, QA fix M6)
price_history.init(connect=pg_conn)                            # Automatic price history page (price_history.py)
item_create.init(connect=pg_conn)                              # Create a new item (item_create.py)
extractor.init(connect=pg_conn)                                # Perfume photo extractor (extractor.py)
orders.init(connect=pg_conn)                                   # CRM -> Orders page (orders.py)
customers.init(connect=pg_conn)                                # CRM -> Customers page (customers.py)
crm_new.init(connect=pg_conn)                                  # CRM -> Create new order / customer (crm_new.py)
whatsapp.init(connect=pg_conn)                                 # CRM -> WhatsApp messages page (whatsapp.py)
shopify_in.init(connect=pg_conn)                               # Website orders / customers straight from Shopify (shopify_in.py)
shopify_products_in.init(connect=pg_conn)                      # Product changes in Shopify -> Item Master (shopify_products_in.py)
brand_refresh.init(run_lock=run_lock, load_fi=ct_load_fi,       # Brands page -> Refresh (brand_refresh.py)
                   load_item_master=item_master.load_all if AIRTABLE_ON else (lambda *a, **k: {"skipped": "Airtable is switched off"}),
                   load_our_links=ct_load_our_links,
                   match_shop=ct_match_shop, shops=[(k, s["label"]) for k, s in SHOPS.items()],
                   update_least=ct_update_least)
brand_sku.init(connect=pg_conn, read_airtable=at_list,          # SKU Prefix + Next SKU number (brand_sku.py)
               brands_table=BRANDS_TABLE, brands_name_field=BRANDS_NAME_FIELD, run_secret=RUN_SECRET)


# ---------------------------------------------------------------- database triggers (db_triggers.py)
# Installed once when the website starts (in the background, so a slow database never blocks the start):
#   TRIGGER A: price / stock changes in a competitor list (vperfumes_catalog ...) -> copied into competitor_table
#   TRIGGER B: competitor price / stock / LOP / MOP changes in competitor_table -> least + suggested price at once
# Works for every change: scrapers, Run 1, Run 2 and queries typed by hand. Off: python db_triggers.py remove
def install_db_triggers():
    conn = None
    try:
        conn = pg_conn()
        cur = conn.cursor()
        cur.execute(CT_CREATE)                       # all competitor_table columns exist before the triggers use them
        result = db_triggers.install(cur)
        conn.commit()
        log(f"[DB-TRIGGERS] {result}")
    except Exception as ex:
        log(f"[DB-TRIGGERS] Not installed now ({str(ex).strip()[:200]}) -> prices still update at the end of each run")
    finally:
        if conn:
            conn.close()


def start_jobs():
    """Website start (background): database triggers, then un-linked shops cleared (UNLINKED_SHOPS)."""
    install_db_triggers()
    unlink_at_start()


threading.Thread(target=start_jobs, daemon=True).start()


# ---- DAILY "our links + stock + UAE price from Shopify" (2026-11-24, see save_our_shopify_prices): once a day at
# OUR_SYNC_TIME India (before Run 2 at 07:00) = ct_load_our_links (our_link, stock numbers, OUR UAE PRICE). Waits while
# another job holds run_lock. Saved day in app_settings 'our_shopify_sync' (a restart does not run it twice).
# Render env OUR_SHOPIFY_SYNC=off = off (test site: off unless OUR_SHOPIFY_SYNC=on). Log [OUR-SYNC].
# 2026-12-15: a failed / incomplete read no longer counts as done - tried again every OUR_SYNC_RETRY_MIN minutes, at
# most OUR_SYNC_TRIES times a day. Every try is one row in ops.job_runs (job 'load_our_links', error = what failed).
OUR_SYNC_TIME = "06:30"
OUR_SYNC_RETRY_MIN = 30
OUR_SYNC_TRIES = 6


def our_shopify_scheduler():
    import json                                              # (app.py has no module-level json import)
    import daily_update as du
    time.sleep(90)                                           # let the website start first
    day, tries, next_try = None, 0, 0                        # tries of today; next_try = time.time() of the next one
    while True:
        try:
            now = du.india_now()
            today = now.date().isoformat()
            if day != today:
                day, tries, next_try = today, 0, 0
            if now.strftime("%H:%M") >= OUR_SYNC_TIME and tries < OUR_SYNC_TRIES and time.time() >= next_try:
                c = pg_conn()
                try:
                    done = du.read_setting(c.cursor(), "our_shopify_sync")
                    c.commit()
                finally:
                    c.close()
                if done != today and run_lock.acquire(blocking=False):
                    try:
                        tries, next_try = tries + 1, time.time() + OUR_SYNC_RETRY_MIN * 60
                        log(f"[OUR-SYNC] {today}: our links + stock + UAE price from Shopify (try {tries})")
                        with job_log.Job("load_our_links", trigger="schedule", connect=pg_conn) as run:
                            res = ct_load_our_links()
                            run.stats.update(res)
                            if res.get("error"):
                                run.finish("partial", error=res["error"])
                        if res.get("error"):
                            log(f"[OUR-SYNC] NOT complete: {res['error']} -> " + (
                                f"trying again in {OUR_SYNC_RETRY_MIN} minutes" if tries < OUR_SYNC_TRIES
                                else "no more tries today"))
                        else:
                            log(f"[OUR-SYNC] done: {json.dumps(res, default=str)[:300]}")
                            c = pg_conn()
                            try:
                                cur = c.cursor()
                                cur.execute("""INSERT INTO app_settings (key, value, updated_by) VALUES ('our_shopify_sync',
                                               %s, 'our_shopify_scheduler') ON CONFLICT (key) DO UPDATE
                                               SET value = EXCLUDED.value, updated_at = NOW()""", (today,))
                                c.commit()
                            finally:
                                c.close()
                    finally:
                        run_lock.release()
                elif done != today:
                    log("[OUR-SYNC] another job is running -> trying again in a minute")
        except Exception as ex:
            log(f"[OUR-SYNC] ERROR {ex}")
        time.sleep(60)


if os.environ.get("OUR_SHOPIFY_SYNC", "off" if TEST_SITE else "on").lower() == "on":
    threading.Thread(target=our_shopify_scheduler, daemon=True, name="our-shopify-sync").start()
    log(f"[OUR-SYNC] daily our links + stock + UAE price from Shopify at {OUR_SYNC_TIME} India")
else:
    log("[OUR-SYNC] daily Shopify price / stock read is OFF (OUR_SHOPIFY_SYNC)")


@app.get("/competitor/update-least")
def ct_update_least_route():
    # /competitor/update-least?secret=XXX -> take latest Branded Perfume / Essenzi prices + recalculate least price
    log("[ROUTE] /competitor/update-least called")
    return _ct_start(ct_update_least_job, "CT-LEAST")


# Local testing only (python app.py). On Render the app is started by gunicorn.
if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)))
