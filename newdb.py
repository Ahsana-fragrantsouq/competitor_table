"""
New database (v2) - steps 1 and 2 of the migration plan
=======================================================
(2026-11-26, user: "i want to redesign my database as explained in files" -
 design: "FragrantSouq Platform Database v2 - Design", 25 Nov 2026)

The new tables are built NEXT TO the old ones, in the same database, in 8 new
folders (schemas): ops, core, competitor, pricing, sales, crm, purchasing, extractor.
Nothing old is changed or deleted. The website keeps using the old tables until
later steps move each page over.

  Step 1  create the new tables      -> the files in db_v2/ (001_schema.sql, later 002_...)
                                        each file runs ONCE (remembered in table newdb_migrations)
  Step 2  copy the reference data    -> old table                       new table
                                        brand_sku + brand_automation
                                          + brand_discount               core.brands
                                        item_options (+ values in use)   core.option_values
                                        item_master                      core.products
                                          5 market prices                core.product_listings
                                          Shopify qty                    core.stock_levels
                                        competitor_table LOP/MOP/Skip    pricing.product_rules
                                        app_users                        ops.users
                                        app_settings                     ops.settings + ops.run_state
                                     Copying again later is safe: rows are updated, never doubled.

Links (open in the browser, ?secret=RUN_SECRET):
  /newdb/test?secret=...    does steps 1 + 2 completely, shows what WOULD be saved, then UNDOES
                            everything (nothing is saved). Run this first.
  /newdb/run?secret=...     does steps 1 + 2 and SAVES them.
  /newdb/status?secret=...  result of the last test / run + how many rows each new table has.
  /newdb-cost/test?secret=...  READS "Cost" of every product from Airtable French Inventories, shows what would be
                               saved in core.cost_history, then undoes it. (Airtable is only read, never changed.)
  /newdb-cost/run?secret=...   same, SAVED. Needs /newdb/run done first. Safe to repeat: only changed costs are added.
  /newdb-shops/test?secret=...&shops=am,mh   step 3: copies those shops' lists (default: all shops) into
                               competitor.listings, shows the result, then undoes it.
  /newdb-shops/run?secret=...&shops=am,mh    same, SAVED. Safe to repeat (rows updated, never doubled).
  /newdb-matches/test?secret=...&shops=am,vp  step 4: links of the old Competitor table -> competitor.matches
                               (exact page + size), suggestions + rejected links -> competitor.match_suggestions.
                               Undone at the end. Default: all shops.
  /newdb-matches/run?secret=...&shops=am,vp   same, SAVED. Safe to repeat; after the first run the automatic
                               check (below) keeps the links in step too.
  /newdb-compare/run?secret=...  step 5 check: old suggested price vs new for EVERY product, with the reason for
                               each difference. Reads only, never changes anything. Repeat any time.
                               &ignore_age=1 : as if every shop's prices were fresh (shows the real rule differences
                               while the test site's shop prices are weeks old).
  /newdb-bundles/test?secret=...  step 6: old bundles -> sales.bundles + sales.bundle_items, then undone.
  /newdb-bundles/run?secret=...   same, SAVED (once only). From then on the Bundles page uses the new tables.
  /newdb-items/test?secret=...    step 6: copies the latest Item Master into the new tables, switches item_master to
                                  a view on them, compares every column and tries every kind of write, then undoes all.
  /newdb-items/run?secret=...     same, SAVED: Item Master (and every page that reads it) now uses the new tables.
  /newdb-extractor/test?secret=...  step 6c: the old photo extractor's data (Render env EXTRACTOR_OLD_DATABASE_URL, only
                                  read) -> extractor.batches / items / corrections, then undone. Photos the old app
                                  never kept a link of are looked up in Cloudinary (needs the CLOUDINARY_* settings).
  /newdb-extractor/run?secret=...   same, SAVED (once only). The extractor pages are /extractor/... (extractor.py).
  /newdb-users/test?secret=...      role management: logins app_users -> ops.users, role ticks (User = same as before),
                                    app_users renamed app_users_old - then undone (nothing saved)
  /newdb-users/run?secret=...       same, SAVED (once only). Then Settings -> Role management works (roles.py).
  /newdb-airtable/test?secret=...   CRM step 1: READS Airtable only and lists the fields (type + 3 examples) of the
                                    Orders / Order line items / Customers / Lead tables. &tables=A,B = only those.
  /newdb-orders/test?secret=...     CRM step 1: Airtable Customers + Orders + Order line items -> crm.customers,
                                    sales.orders / order_lines / order_charges, then undone
  /newdb-orders/run?secret=...      same, SAVED. Safe to repeat (rows updated, never doubled). Airtable is only READ.
  /newdb-leads/test?secret=...      CRM step 3: Airtable Customers + Lead table -> crm.customers, crm.leads,
                                    crm.lead_products (page CRM -> WhatsApp messages), then undone
  /newdb-leads/run?secret=...       same, SAVED. Safe to repeat: rows updated, never doubled.
  /newdb-sync/run?secret=...   copies the shop-list rows changed since the last check, now. The website also does
                               this by itself every 15 minutes (SECTION 3d; Render env NEWDB_SYNC=off stops it).

SAFETY: on the production database (french_fragrance_db) everything here stays OFF until the owner sets
NEWDB_PRODUCTION=on in Render -> Environment (production_locked() below). Remove it = off again.

Times: the old tables store times without a time zone. They were written by Render (UTC),
so they are read as UTC.
"""
import json
import os
import re
import threading
import time
from datetime import datetime, timezone

import psycopg2
import psycopg2.extras
from flask import Blueprint, jsonify, request

newdb_bp = Blueprint("newdb", __name__)

HERE = os.path.dirname(os.path.abspath(__file__))
MIGRATIONS_DIR = os.path.join(HERE, "db_v2")
PRODUCTION_DB = "french_fragrance_db"
MAIN_ADMIN = "ashref"                    # same as auth.MAIN_ADMIN -> role main_admin
JUNK = "085715166586"                    # junk record: not copied (design, migration plan step 2)

# old Item Master price columns -> new channel
MARKETS = [("uae", "web_uae"), ("asia", "web_asia"), ("kuwait", "web_kuwait"),
           ("america", "web_america"), ("qatar", "web_qatar")]
# old app_settings key -> new place.  ("settings", new key) or ("run_state", run code)
SETTING_MAP = {
    "discount_rate": ("settings", "discount_pct"),
    "daily_brands_per_day": ("settings", "run1_brands_per_day"),
    "daily_update": ("run_state", "run1_daily_brands"),
    "full_lists": ("run_state", "run2_full_lists"),
}

lock = threading.Lock()
status = {"state": "idle"}               # shown by /newdb/status


def log(*a):
    """Print to the Render log (lines start with [NEWDB])."""
    print(*a, flush=True)


def db_name():
    return (os.environ.get("FF_DATABASE_URL") or "").partition("?")[0].rpartition("/")[2]


def env_on(name):
    """True when Render -> Environment has name=on (also 1 / true / yes)."""
    return (os.environ.get(name) or "").strip().lower() in ("on", "1", "true", "yes")


# PRODUCTION SWITCH (2026-12-03, user: "Bring the Database v2 redesign from the TEST copy into production" and
# "newdb.py refuses to run on french_fragrance_db on purpose - explain how and why it must be changed and wait for my
# explicit OK" -> OK given 2026-12-03 for a switch in Render). On the test copy nothing changes. On the production
# database every part of the new tables (the steps, the 15-minute copy, the Save copies, the Bundles page) stays OFF
# until the owner adds NEWDB_PRODUCTION=on in Render -> Environment. Removing it switches everything off again.
def production_locked():
    """True = this is the production database and the owner has NOT switched the new tables on (stay off)."""
    return db_name() == PRODUCTION_DB and not env_on("NEWDB_PRODUCTION")


def secret_ok():
    secret = os.environ.get("RUN_SECRET", "")
    if not secret and db_name() == PRODUCTION_DB:      # 2026-12-03: production never runs these links without a secret
        return False
    return not secret or request.args.get("secret") == secret


# ============================================================ SECTION 1: step 1 - new tables
def migration_files():
    """[(name, path)] of db_v2/NNN_*.sql in number order."""
    names = sorted(f for f in os.listdir(MIGRATIONS_DIR) if re.match(r"^\d{3}_.*\.sql$", f))
    return [(n, os.path.join(MIGRATIONS_DIR, n)) for n in names]


def apply_migrations(cur, report):
    """Run every db_v2 file that has not run yet on this database."""
    cur.execute("""CREATE TABLE IF NOT EXISTS public.newdb_migrations (
                       name TEXT PRIMARY KEY, applied_at TIMESTAMPTZ NOT NULL DEFAULT now())""")
    cur.execute("SELECT name FROM public.newdb_migrations")
    done = {r[0] for r in cur.fetchall()}
    applied = []
    for name, path in migration_files():
        if name in done:
            continue
        log(f"[NEWDB] Applying {name}")
        with open(path, encoding="utf-8") as f:
            cur.execute(f.read())
        cur.execute("INSERT INTO public.newdb_migrations (name) VALUES (%s)", (name,))
        applied.append(name)
    report["step1_new_files"] = applied or "none (all files already applied)"
    report["step1_all_files"] = sorted(done | set(applied))


# ============================================================ SECTION 2: step 2 - helpers
def exists(cur, table):
    cur.execute("SELECT to_regclass(%s)", (table,))
    return cur.fetchone()[0] is not None


def columns(cur, table):
    cur.execute("""SELECT column_name FROM information_schema.columns
                   WHERE table_schema = 'public' AND table_name = %s""", (table,))
    return {r[0] for r in cur.fetchall()}


def rows(cur, table, wanted):
    """SELECT the wanted columns that exist (missing ones come back as None). [] when the table is missing."""
    if not exists(cur, "public." + table):
        return []
    have = columns(cur, table)
    sel = ", ".join(c if c in have else f"NULL AS {c}" for c in wanted)
    cur.execute(f"SELECT {sel} FROM public.{table}")
    return cur.fetchall()


def text(v):
    v = str(v).strip() if v is not None else ""
    return v or None


def key(v):
    return (text(v) or "").lower()


def money(v):
    try:
        return None if v is None or float(v) < 0 else round(float(v), 2)
    except (TypeError, ValueError):
        return None


def size_ml(label):
    """'100 ml' / '100ML' / '7.5 ml' -> number. '3 x 30 ml' or no ml -> None."""
    m = re.fullmatch(r"\s*([0-9]+(?:\.[0-9]+)?)\s*ml\.?\s*", label or "", re.I)
    return float(m.group(1)) if m and float(m.group(1)) > 0 else None


def as_json(v):
    """Old app_settings value (text) -> JSON value. '3' -> 3, '{"a":1}' -> object, 'abc' -> "abc"."""
    if v is None:
        return None
    try:
        return json.loads(v)
    except (TypeError, ValueError):
        return v


def example(lst, n=5):
    return lst[:n] + ([f"... {len(lst) - n} more"] if len(lst) > n else [])


# ============================================================ SECTION 3: step 2 - copy
def copy_brands(cur, report, im):
    sku_rows = rows(cur, "brand_sku", ["brand", "sku_prefix", "next_sku_number", "airtable_id", "created_by"])
    auto_rows = rows(cur, "brand_automation", ["brand", "auto"])
    auto = {key(b): bool(a) for b, a in auto_rows}
    disc = {key(k or b): (text(b), r) for k, b, r in rows(cur, "brand_discount", ["brand_key", "brand", "rate"])}

    brands = {}                                     # lower(name) -> dict
    def add(name):
        k = key(name)
        if k and k not in brands:
            brands[k] = {"name": text(name), "prefix": None, "next": 1001, "airtable_id": None, "created_by": None}
        return brands.get(k)

    bad_prefix, dup_prefix, used_prefix, used_at = [], [], set(), set()
    # 2026-11-26 (test run report): prefix -> brand, used when a product's brand is empty (ADP1022 -> Acqua Di Parma).
    # Only prefixes that belong to ONE brand (LXR is shared by 5 brands -> not used).
    owners = {}
    for name, prefix, _, _, _ in sku_rows:
        p = (text(prefix) or "").upper()
        if p and key(name) and key(name) != JUNK:
            owners.setdefault(p, set()).add(key(name))
    for name, prefix, nxt, at_id, by in sku_rows:
        if key(name) == JUNK:                       # junk record "085715166586" is not a brand
            continue
        b = add(name)
        if not b:
            continue
        p = (text(prefix) or "").upper()
        if p and not re.fullmatch(r"[A-Z]{3,4}", p):
            bad_prefix.append(f"{b['name']}: {prefix!r}")
        elif p and p in used_prefix:
            dup_prefix.append(f"{b['name']}: {p}")
        elif p:
            b["prefix"] = p
            used_prefix.add(p)
        try:
            b["next"] = max(1001, int(nxt)) if nxt is not None else 1001
        except (TypeError, ValueError):
            pass
        at_id = text(at_id)
        if at_id and at_id not in used_at:
            b["airtable_id"] = at_id
            used_at.add(at_id)
        b["created_by"] = text(by)
    for k, (name, _) in disc.items():
        add(name or k)
    for name, _ in auto_rows:
        add(name)
    for r in im:
        if key(r["brand"]) != JUNK:
            add(r["brand"])

    data =[(b["name"], b["prefix"], b["next"], auto.get(k, False),
             money(disc[k][1]) if k in disc else None, b["airtable_id"], b["created_by"] or "import")
            for k, b in brands.items()]
    psycopg2.extras.execute_values(cur, """
        INSERT INTO core.brands (name, sku_prefix, next_sku_number, auto_price, discount_pct, airtable_id, created_by)
        VALUES %s
        ON CONFLICT (name) DO UPDATE SET
          sku_prefix      = EXCLUDED.sku_prefix,
          next_sku_number = GREATEST(core.brands.next_sku_number, EXCLUDED.next_sku_number),
          auto_price      = EXCLUDED.auto_price,
          discount_pct    = EXCLUDED.discount_pct,
          airtable_id     = EXCLUDED.airtable_id,
          updated_by      = 'import'""", data)
    cur.execute("SELECT lower(name::text), id FROM core.brands")
    report["brands"] = {"copied": len(data), "with_sku_prefix": sum(1 for d in data if d[1]),
                        "without_sku_prefix": [d[0] for d in data if not d[1]][:30],
                        "bad_prefix_left_empty": bad_prefix, "duplicate_prefix_left_empty": dup_prefix,
                        "automatic": sum(1 for d in data if d[3]), "own_discount": sum(1 for d in data if d[4] is not None)}
    brand_ids = dict(cur.fetchall())
    by_prefix = {p: brand_ids[next(iter(ks))] for p, ks in owners.items() if len(ks) == 1 and next(iter(ks)) in brand_ids}
    return brand_ids, by_prefix


def copy_options(cur, report, im):
    data, seen = [], set()
    for field, value, by, at in rows(cur, "item_options", ["field", "value", "added_by", "added_at"]):
        k = (key(field), key(value))
        if all(k) and k not in seen:
            seen.add(k)
            data.append((text(field), text(value), by, at or datetime.now(timezone.utc)))
    added = 0
    for field in ("product_type", "type", "category", "size"):         # values already used in Item Master
        for r in im:
            k = (field, key(r[field]))
            if k[1] and k not in seen:
                seen.add(k)
                data.append((field, text(r[field]), "import", datetime.now(timezone.utc)))
                added += 1
    if data:
        psycopg2.extras.execute_values(cur, """
            INSERT INTO core.option_values (field, value, added_by, added_at) VALUES %s
            ON CONFLICT DO NOTHING""", data)
    report["option_values"] = {"copied": len(data), "of_them_from_item_master_values": added}


IM_COLS = ["fi_record_id", "sku", "brand", "product_type", "perfume_name", "product_name", "type", "category",
           "size", "barcode", "top_notes", "middle_notes", "base_notes", "shopify_description", "desc_created_at",
           "gift_items", "source", "edited_fields", "shopify_id", "stock_qty", "image_urls"] \
    + [f"{m}_price" for m, _ in MARKETS] + [f"{m}_comparison_price" for m, _ in MARKETS]


def read_item_master(cur):
    deleted = {r[0] for r in rows(cur, "item_master_deleted", ["fi_record_id"])}
    out, skipped = [], {"deleted_with_item_master_delete": 0, "junk_record": 0}
    for r in rows(cur, "item_master", IM_COLS):
        r = dict(zip(IM_COLS, r))
        if r["fi_record_id"] in deleted:
            skipped["deleted_with_item_master_delete"] += 1
        # 2026-11-30 (user: "make the junk fix"): only the junk RECORD (its SKU is 085715166586) is skipped. Before,
        # every product with barcode 085715166586 was skipped too - but that is the real barcode of ACF1007
        # (A&F First Instinct Together 50 ml, on Shopify with stock).
        elif text(r["sku"]) == JUNK or text(r["fi_record_id"]) == JUNK:
            skipped["junk_record"] += 1
        else:
            out.append(r)
    return out, skipped


def gender_of(category):
    """Item Master 'Category' -> Men / Women / Unisex (or None). 2026-11-30: 'Female', 'Male', 'W' ... understood too."""
    return {"men": "Men", "male": "Men", "m": "Men", "women": "Women", "female": "Women", "w": "Women", "f": "Women",
            "unisex": "Unisex"}.get((text(category) or "").lower())


def completeness(r):
    """Higher = better record. Used when one SKU is in Item Master twice (2026-11-26: PRD1043 = a full record +
    a leftover with no brand and name 'Perfume') -> the fuller one is copied."""
    return (bool(text(r["brand"])), bool(text(r["barcode"])), r["uae_price"] is not None,
            bool(text(r["shopify_id"])), len(text(r["product_name"]) or ""), bool(text(r["perfume_name"])))


def is_leftover(r):
    """An empty leftover record: no perfume name, and the name is only brand + 'Perfume' ('Xerjoff     Perfume')."""
    if text(r["perfume_name"]):
        return False
    rest = " ".join((text(r["product_name"]) or "").lower().split())
    brand = key(r["brand"])
    if brand and rest.startswith(brand):
        rest = rest[len(brand):].strip()
    return rest in ("", "perfume")


def copy_products(cur, report, im, skipped, brand_ids, by_prefix, keep=None):
    """keep = {old id: SKU it already has in core.products} (copy again before the Item Master move, 2026-11-30):
    the product that already has the plain SKU keeps it, one with a temporary "-n" SKU keeps that one."""
    keep = keep or {}
    data, no_sku, no_brand, dup_sku, bad_barcode, seen = [], [], [], [], [], set()
    temp_sku, all_skus = [], {text(r["sku"]) for r in im if text(r["sku"])}
    brand_from_prefix = 0
    im = sorted(im, key=lambda r: r["fi_record_id"] or "")            # same order every time
    for r in sorted(im, key=lambda r: (keep.get(r["fi_record_id"]) == text(r["sku"]), completeness(r)),
                    reverse=True):                                   # best record of each SKU first
        fid, sku = r["fi_record_id"], text(r["sku"])
        if not sku:
            no_sku.append(f"{fid}: {text(r['product_name']) or '(no name)'}")
            continue
        if sku in seen:
            # 2026-11-26 (2nd test report): most "duplicates" are DIFFERENT products with the same SKU (VRS1001S = 4
            # Versace gift sets). Leftovers with no perfume name ("Perfume", "Xerjoff Perfume") are dropped; real
            # products are kept with a temporary SKU "VRS1001S-2" so nothing is lost -> fix the SKU in Item Master.
            if is_leftover(r):
                dup_sku.append(f"{sku}: {fid} '{text(r['product_name']) or ''}' not copied (empty leftover)")
                continue
            n = 2
            had = keep.get(fid) or ""
            if had.startswith(f"{sku}-") and had[len(sku) + 1:].isdigit() and had not in seen:
                n = int(had[len(sku) + 1:])
            while f"{sku}-{n}" in seen or f"{sku}-{n}" in all_skus:
                n += 1
            temp_sku.append(f"{sku} -> {sku}-{n}: {fid} '{text(r['product_name']) or ''}'")
            sku = f"{sku}-{n}"
        bid = brand_ids.get(key(r["brand"]))
        if not bid and not text(r["brand"]):                   # empty brand -> brand of the SKU prefix
            m = re.match(r"([A-Za-z]{3,4})[0-9]", sku)
            bid = by_prefix.get(m.group(1).upper()) if m else None
            brand_from_prefix += 1 if bid else 0
        if not bid:
            no_brand.append(f"{sku}: brand '{text(r['brand']) or ''}' {text(r['product_name']) or ''}")
            continue
        seen.add(sku)
        # '810876037013.' -> stray dot / spaces removed. '3.34613E+12' (spoilt by Excel) stays not valid -> empty
        barcode = re.sub(r"\s", "", text(r["barcode"]) or "").rstrip(".`'") or None   # '6437842514046`' too
        if barcode and not re.fullmatch(r"[0-9]{8,14}", barcode):
            bad_barcode.append(f"{sku}: {barcode}")
            barcode = None
        kinds = " ".join(filter(None, [text(r["product_type"]), text(r["type"]), text(r["product_name"])])).lower()
        size = text(r["size"])
        parts = [text(r["brand"]), text(r["perfume_name"]), size, text(r["type"]), text(r["category"]), text(r["product_type"])]
        data.append((
            sku, bid, text(r["perfume_name"]) or text(r["product_name"]) or sku,
            text(r["product_name"]) or " ".join(p for p in parts if p) or sku,
            text(r["product_type"]), text(r["type"]), gender_of(r["category"]),
            size_ml(size), size, barcode, "tester" in kinds, "gift" in kinds or bool(text(r["gift_items"])),
            text(r["gift_items"]), text(r["top_notes"]), text(r["middle_notes"]), text(r["base_notes"]),
            text(r["shopify_description"]), r["desc_created_at"],
            fid if (fid or "").startswith("rec") else None, fid,
            "manual" if r["source"] == "website" else "import",
            psycopg2.extras.Json(r["edited_fields"] if isinstance(r["edited_fields"], dict) else {})))
    if data:
        psycopg2.extras.execute_values(cur, """
            INSERT INTO core.products (sku, brand_id, perfume_name, product_name, product_type, concentration, gender,
                size_ml, size_label, barcode, is_tester, is_gift_set, gift_items, top_notes, middle_notes, base_notes,
                description_html, description_at, airtable_id, legacy_id, source, edited_fields, created_by)
            VALUES %s
            ON CONFLICT (legacy_id) DO UPDATE SET
              sku = EXCLUDED.sku, brand_id = EXCLUDED.brand_id, perfume_name = EXCLUDED.perfume_name,
              product_name = EXCLUDED.product_name, product_type = EXCLUDED.product_type,
              concentration = EXCLUDED.concentration, gender = EXCLUDED.gender, size_ml = EXCLUDED.size_ml,
              size_label = EXCLUDED.size_label, barcode = EXCLUDED.barcode, is_tester = EXCLUDED.is_tester,
              is_gift_set = EXCLUDED.is_gift_set, gift_items = EXCLUDED.gift_items, top_notes = EXCLUDED.top_notes,
              middle_notes = EXCLUDED.middle_notes, base_notes = EXCLUDED.base_notes,
              description_html = EXCLUDED.description_html, description_at = EXCLUDED.description_at,
              airtable_id = EXCLUDED.airtable_id, edited_fields = EXCLUDED.edited_fields, updated_by = 'import'""",
            data, template="(" + ", ".join(["%s"] * 22) + ", 'import')")
    report["products"] = {"in_item_master": len(im) + sum(skipped.values()), "copied": len(data),
                          "not_copied": dict(skipped, no_sku=len(no_sku), duplicate_sku=len(dup_sku),
                                             brand_not_found=len(no_brand)),
                          "brand_taken_from_sku_prefix": brand_from_prefix,
                          "same_sku_different_product_kept_with_temporary_sku": len(temp_sku),
                          "barcode_not_8_14_digits_left_empty": len(bad_barcode)}
    # full lists (2026-11-26, so every product left out can be fixed in Item Master)
    report["not_copied_details"] = {"no_sku": no_sku, "duplicate_sku": dup_sku, "brand_not_found": no_brand,
                                    "bad_barcode_left_empty": bad_barcode}
    report["temporary_sku_fix_in_item_master"] = temp_sku
    report["products"].update({
                          "with_size_in_ml": sum(1 for d in data if d[7]),
                          "with_gender": sum(1 for d in data if d[6])})
    cur.execute("SELECT legacy_id, id FROM core.products WHERE legacy_id IS NOT NULL")
    return dict(cur.fetchall())


def copy_listings_and_stock(cur, report, im, product_ids):
    listings, stock = [], []
    for r in im:
        pid = product_ids.get(r["fi_record_id"])
        if not pid:
            continue
        before = len(listings)
        for m, ch in MARKETS:
            price, compare = money(r[f"{m}_price"]), money(r[f"{m}_comparison_price"])
            if price is None and compare is None:
                continue
            listings.append((pid, ch, price, compare, text(r["shopify_id"]),
                             "active" if text(r["shopify_id"]) and price else "not_listed"))
        if len(listings) == before and text(r["shopify_id"]):
            # 2026-11-30 (Item Master move check): in Shopify but no price in any market -> keep its Shopify id
            listings.append((pid, "web_uae", None, None, text(r["shopify_id"]), "not_listed"))
        if r["stock_qty"] is not None:
            stock.append((pid, "shopify", int(round(float(r["stock_qty"])))))
    if listings:
        psycopg2.extras.execute_values(cur, """
            INSERT INTO core.product_listings (product_id, channel_code, price, compare_at_price, external_id, status,
                                               price_source, updated_by)
            VALUES %s
            ON CONFLICT (product_id, channel_code) DO UPDATE SET
              price = EXCLUDED.price, compare_at_price = EXCLUDED.compare_at_price, external_id = EXCLUDED.external_id,
              status = EXCLUDED.status, price_source = 'import', updated_by = 'import', updated_at = now()""",
            listings, template="(%s, %s, %s, %s, %s, %s, 'import', 'import')")
    if stock:
        psycopg2.extras.execute_values(cur, """
            INSERT INTO core.stock_levels (product_id, location_code, qty) VALUES %s
            ON CONFLICT (product_id, location_code) DO UPDATE SET qty = EXCLUDED.qty, updated_at = now()""", stock)
    per_channel = {}
    for l in listings:
        per_channel[l[1]] = per_channel.get(l[1], 0) + 1
    report["product_listings"] = {"copied": len(listings), "per_channel": per_channel}
    report["stock_levels"] = {"copied": len(stock), "location": "shopify"}


def copy_rules(cur, report, product_ids):
    cols = ["fi_record_id", "lop", "mop", "limits_by", "limits_at", "no_auto", "no_auto_by", "no_auto_at"]
    data, bad, no_product = [], [], 0
    for r in rows(cur, "competitor_table", cols):
        fid, lop, mop, lby, lat, no_auto, nby, nat = r
        if lop is None and mop is None and not no_auto:
            continue
        pid = product_ids.get(fid)
        if not pid:
            no_product += 1
            continue
        lop, mop = money(lop), money(mop)
        if lop is not None and mop is not None and lop > mop:
            bad.append(f"{fid}: LOP {lop} > MOP {mop}")
            continue
        data.append((pid, lop, "manual" if lop is not None else "none", mop, bool(no_auto), lby, lat, nby, nat))
    if data:
        psycopg2.extras.execute_values(cur, """
            INSERT INTO pricing.product_rules (product_id, lop, lop_source, mop, no_auto, limits_by, limits_at,
                                               no_auto_by, no_auto_at)
            VALUES %s
            ON CONFLICT (product_id) DO UPDATE SET
              lop = EXCLUDED.lop, lop_source = EXCLUDED.lop_source, mop = EXCLUDED.mop, no_auto = EXCLUDED.no_auto,
              limits_by = EXCLUDED.limits_by, limits_at = EXCLUDED.limits_at,
              no_auto_by = EXCLUDED.no_auto_by, no_auto_at = EXCLUDED.no_auto_at""", data)
    report["product_rules"] = {"copied": len(data), "skip_automatic_price": sum(1 for d in data if d[4]),
                               "not_copied_lop_above_mop": bad, "not_copied_product_not_in_item_master": no_product}



# 2026-12-01 (user: "yes fix it", after "after save it changes to 90 but after refresh again changes to 80"):
# LOP / MOP / Skip automatic price were copied into pricing.product_rules only ONCE (step 2). Saves on the product
# card only change the old competitor_table, so the Competitor table page (new prices) kept the old limits.
# mirror_rules() copies them again: right after every Save on the card (price_limits.py, skip_auto.py) and in the
# 15-minute sync (sync_shop_lists_once) for anything changed elsewhere. Only rows that really differ are written.
# A rule made by the new tables with lop_source 'cost' keeps 'cost' while the old table has no LOP.
# LOP above MOP is not copied (the new table refuses it; the card refuses it too).
RULES_MIRROR_SQL = """
INSERT INTO pricing.product_rules AS r (product_id, lop, lop_source, mop, no_auto, limits_by, limits_at,
                                        no_auto_by, no_auto_at)
SELECT p.id, ct.lop, CASE WHEN ct.lop IS NOT NULL THEN 'manual' ELSE 'none' END, ct.mop,
       COALESCE(ct.no_auto, FALSE), ct.limits_by, ct.limits_at, ct.no_auto_by, ct.no_auto_at
  FROM public.competitor_table ct
  JOIN core.products p ON p.legacy_id = ct.fi_record_id
 WHERE (ct.lop IS NULL OR ct.mop IS NULL OR ct.lop <= ct.mop)
   AND (ct.lop IS NOT NULL OR ct.mop IS NOT NULL OR COALESCE(ct.no_auto, FALSE)
        OR EXISTS (SELECT 1 FROM pricing.product_rules x WHERE x.product_id = p.id))
   {where}
ON CONFLICT (product_id) DO UPDATE SET
  lop = EXCLUDED.lop,
  lop_source = CASE WHEN EXCLUDED.lop IS NOT NULL THEN 'manual'
                    WHEN r.lop_source = 'cost' THEN 'cost' ELSE 'none' END,
  mop = EXCLUDED.mop, no_auto = EXCLUDED.no_auto,
  limits_by = EXCLUDED.limits_by, limits_at = EXCLUDED.limits_at,
  no_auto_by = EXCLUDED.no_auto_by, no_auto_at = EXCLUDED.no_auto_at
WHERE (r.lop, r.mop, r.no_auto) IS DISTINCT FROM (EXCLUDED.lop, EXCLUDED.mop, EXCLUDED.no_auto)
   OR (EXCLUDED.lop IS NOT NULL AND r.lop_source <> 'manual')"""


def mirror_rules(cur, fid=None):
    """Copy LOP / MOP / Skip automatic price from the old competitor_table into pricing.product_rules.
    fid = one product (after a Save on the card), None = every product (15-minute sync).
    Returns the number of rows written. Does nothing while production is locked or before step 2 was saved.
    Does NOT commit (the caller commits)."""
    if production_locked() or not exists(cur, "pricing.product_rules"):
        return 0
    if fid:
        cur.execute(RULES_MIRROR_SQL.format(where="AND ct.fi_record_id = %s"), (fid,))
    else:
        cur.execute(RULES_MIRROR_SQL.format(where=""))
    return cur.rowcount


def mirror_rules_safe(cur, fid, tag):
    """mirror_rules() for ONE product, called by the card's Save. A problem is logged and undone (SAVEPOINT),
    so the Save itself always works; the 15-minute sync copies it later."""
    cur.execute("SAVEPOINT mirror_rules")
    try:
        n = mirror_rules(cur, fid)
        cur.execute("RELEASE SAVEPOINT mirror_rules")
        if n:
            log(f"[{tag}] {fid}: LOP / MOP / Skip also saved in the new tables (pricing.product_rules)")
    except Exception as ex:
        cur.execute("ROLLBACK TO SAVEPOINT mirror_rules")
        log(f"[{tag}] {fid}: new tables not updated now ({str(ex).strip()[:150]}) -> the 15-minute sync does it")



# QA FIX D1 (2026-12-15, user: "fix D1 to D5 in test first"): after OK on a suggestion, Edit link, Remove link or Add
# new link the Competitor table page kept the OLD suggested price until the 15-minute sync. mirror_links_safe() copies
# the links of THIS product (and the shop-list row behind them) to the new tables right in the same Save.
# PRODUCTION 2026-12-21 (user: "yes prepare the D1 link fix pull request"): brought from the test copy together with its
# later sync correction (one_product, see copy_matches). Works because NEWDB_PRODUCTION=on; without it nothing happens.
MIRROR_WAIT = "10s"                                    # longest wait when the 15-minute sync is just running


def mirror_links(cur, fid, shop):
    """Links of ONE product on ONE shop (French Fragrance: + Branded Perfume, Essenzi) -> competitor.listings / matches.
    Does nothing while production is locked or before step 4 was saved. Returns rows changed. Does NOT commit."""
    if production_locked() or not exists(cur, "competitor.matches"):
        return 0
    cur.execute("SELECT EXISTS (SELECT 1 FROM competitor.matches)")
    if not cur.fetchone()[0]:
        return 0
    cur.execute(f"SET LOCAL lock_timeout = '{MIRROR_WAIT}'")
    cur.execute("SELECT pg_advisory_xact_lock(hashtext('newdb_job'))")     # never at the same time as the sync
    shops = ["ff", "bp", "es"] if shop == "ff" else [shop]
    cur.execute(f"SELECT {', '.join(s + '_link' for s in shops)} FROM public.competitor_table WHERE fi_record_id = %s",
                (fid,))
    links = [u for u in (cur.fetchone() or ()) if u]
    if links:
        copy_shop_lists(cur, {}, shops, links=links)
    rep = {}
    copy_matches(cur, rep, shops, one_product=fid)
    cur.execute("SET LOCAL lock_timeout TO DEFAULT")
    return sum(r.get("changed") or 0 for r in rep["shops"].values())


def mirror_links_safe(cur, fid, shop, tag):
    """mirror_links() called by the Save buttons. A problem is logged and undone (SAVEPOINT), so the Save itself
    always works; the 15-minute sync copies it later."""
    cur.execute("SAVEPOINT mirror_links")
    try:
        n = mirror_links(cur, fid, shop)
        cur.execute("RELEASE SAVEPOINT mirror_links")
        log(f"[{tag}] {fid}: {shop} link also saved in the new tables ({n} rows changed)")
    except Exception as ex:
        cur.execute("ROLLBACK TO SAVEPOINT mirror_links")
        log(f"[{tag}] {fid}: new tables not updated now ({str(ex).strip()[:150]}) -> the 15-minute sync does it")


# 2026-12-01 (user: "When an admin saves the discount rate, a brand rate or automatic brands, copy it to the new database straight away")
# The discount rate (app_settings), brand rates (brand_discount) and automatic brands (brand_automation) were copied
# to the new tables only ONCE (step 2), so the Competitor table page (new prices) kept the old rate.
# mirror_price_settings() copies all three again: right after each Save (discount_rate.py, app.py /automate/save)
# and in the 15-minute sync. Only values that really differ are written. A brand that is not in core.brands
# (e.g. the junk record "085715166586") is left out.
def mirror_price_settings(cur):
    """Returns {"discount_pct": 0/1, "brand_rates": n, "automatic_brands": n} = rows changed. Does NOT commit."""
    if production_locked() or not exists(cur, "ops.settings") or not exists(cur, "core.brands"):
        return {}
    out = {}
    if exists(cur, "public.app_settings"):
        cur.execute("""INSERT INTO ops.settings AS s (key, value, updated_by, updated_at)
                       SELECT 'discount_pct', to_jsonb(a.value::numeric), a.updated_by, now()
                         FROM public.app_settings a
                        WHERE a.key = 'discount_rate' AND a.value ~ '^[0-9]+([.][0-9]+)?$'
                       ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_by = EXCLUDED.updated_by,
                                                       updated_at = now()
                       WHERE (s.value #>> '{}')::numeric IS DISTINCT FROM (EXCLUDED.value #>> '{}')::numeric""")
        out["discount_pct"] = cur.rowcount
    if exists(cur, "public.brand_discount"):
        cur.execute("""UPDATE core.brands b SET discount_pct = d.rate, updated_by = 'sync'
                         FROM (SELECT b2.id, (SELECT x.rate FROM public.brand_discount x
                                               WHERE x.brand_key = lower(trim(b2.name::text))) AS rate
                                 FROM core.brands b2) d
                        WHERE d.id = b.id AND b.discount_pct IS DISTINCT FROM d.rate""")
        out["brand_rates"] = cur.rowcount
    if exists(cur, "public.brand_automation"):
        cur.execute("""UPDATE core.brands b SET auto_price = d.auto, updated_by = 'sync'
                         FROM (SELECT b2.id, COALESCE((SELECT bool_or(a.auto) FROM public.brand_automation a
                                                        WHERE lower(trim(a.brand)) = lower(b2.name::text)), FALSE) AS auto
                                 FROM core.brands b2) d
                        WHERE d.id = b.id AND b.auto_price IS DISTINCT FROM d.auto""")
        out["automatic_brands"] = cur.rowcount
    return out


def mirror_price_settings_safe(cur, tag):
    """mirror_price_settings() for a Save button: a problem is logged and undone (SAVEPOINT), the Save itself
    always works; the 15-minute sync copies it later."""
    cur.execute("SAVEPOINT mirror_settings")
    try:
        n = mirror_price_settings(cur)
        cur.execute("RELEASE SAVEPOINT mirror_settings")
        if any(n.values()):
            log(f"[{tag}] also saved in the new tables: {n}")
    except Exception as ex:
        cur.execute("ROLLBACK TO SAVEPOINT mirror_settings")
        log(f"[{tag}] new tables not updated now ({str(ex).strip()[:150]}) -> the 15-minute sync does it")


def copy_users(cur, report):
    data = []
    for u, pw, role, active, by, at, last, fails, locked in rows(
            cur, "app_users", ["username", "password_hash", "role", "active", "created_by", "created_at",
                               "last_login", "failed_logins", "locked_until"]):
        role = "main_admin" if key(u) == MAIN_ADMIN else ("admin" if role == "admin" else "user")
        data.append((key(u), pw, role, active is not False, by, at or datetime.now(timezone.utc), last,
                     max(0, fails or 0), locked))
    if data:
        psycopg2.extras.execute_values(cur, """
            INSERT INTO ops.users (username, password_hash, role_code, active, created_by, created_at, last_login,
                                   failed_logins, locked_until)
            VALUES %s
            ON CONFLICT (username) DO UPDATE SET
              password_hash = EXCLUDED.password_hash, role_code = EXCLUDED.role_code, active = EXCLUDED.active,
              last_login = EXCLUDED.last_login, failed_logins = EXCLUDED.failed_logins,
              locked_until = EXCLUDED.locked_until""", data)
    report["users"] = {"copied": len(data), "roles": sorted({d[2] for d in data})}


def copy_settings(cur, report):
    settings, runs = [], []
    for k, v, by, at in rows(cur, "app_settings", ["key", "value", "updated_by", "updated_at"]):
        if v is None:
            continue
        where, new_key = SETTING_MAP.get(k, ("settings", k))
        item = (new_key, psycopg2.extras.Json(as_json(v)), by, at or datetime.now(timezone.utc))
        (runs if where == "run_state" else settings).append(item)
    if settings:
        psycopg2.extras.execute_values(cur, """
            INSERT INTO ops.settings (key, value, updated_by, updated_at) VALUES %s
            ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_by = EXCLUDED.updated_by,
                                            updated_at = EXCLUDED.updated_at""", settings)
    if runs:
        psycopg2.extras.execute_values(cur, """
            INSERT INTO ops.run_state (run_code, state, updated_by, updated_at) VALUES %s
            ON CONFLICT (run_code) DO UPDATE SET state = EXCLUDED.state, updated_by = EXCLUDED.updated_by,
                                                 updated_at = EXCLUDED.updated_at""", runs)
    cur.execute("SELECT value FROM ops.settings WHERE key = 'discount_pct'")
    d = cur.fetchone()
    report["settings"] = {"copied": len(settings), "run_state_rows": [r[0] for r in runs],
                          "discount_pct_now": d[0] if d else None,
                          "note": "min_margin_pct = 10 is a placeholder (open decision in the design)"}


def copy_reference_data(cur, report):
    if item_master_moved(cur):
        raise RuntimeError("Item Master has moved to the new tables (step 6) - step 2 cannot copy it again")
    cur.execute("SET LOCAL TIME ZONE 'UTC'")        # old times without zone were written by Render (UTC)
    im, skipped = read_item_master(cur)
    brand_ids, by_prefix = copy_brands(cur, report, im)
    copy_options(cur, report, im)
    product_ids = copy_products(cur, report, im, skipped, brand_ids, by_prefix)
    copy_listings_and_stock(cur, report, im, product_ids)
    copy_rules(cur, report, product_ids)
    copy_users(cur, report)
    copy_settings(cur, report)
    report["cost_history"] = "nothing to copy: the old tables have no cost column (Airtable Cost was never copied)"
    if exists(cur, "public.competitor_table"):
        cur.execute("""SELECT count(*) FROM public.competitor_table c
                       WHERE NOT EXISTS (SELECT 1 FROM core.products p WHERE p.legacy_id = c.fi_record_id)""")
        report["competitor_table_rows_without_product"] = cur.fetchone()[0]


# ============================================================ SECTION 3b: Airtable Cost -> core.cost_history
# 2026-11-26 (user: "i need to add cost from airtable. for now just keep in database later use in website").
# French Inventories "Cost" is READ from Airtable (nothing is written to Airtable) and saved in core.cost_history,
# source 'airtable'. Not used by any page yet. Run again later: only products whose Airtable cost CHANGED get a
# new row (the old one stays as history), so nothing is doubled.
# VAT: saved as WITHOUT 5% VAT (vat_included = FALSE), the design's assumption - still an open decision.
# Same Airtable base / table as app.py BASE_ID / FI_TABLE (copied here: app.py imports this file).
AT_BASE_ID = "app5gOqDt9aZrW5bV"
AT_FI_TABLE = "tblL03CEHdYy1kUdQ"            # French Inventories
COST_FIELDS = ["Cost", "Cost Price", "Unit Cost", "Purchase Cost"]   # first one found is used


def norm_field(name):
    return re.sub(r"[^a-z0-9]", "", str(name).lower())


def read_airtable_costs(report):
    """[(airtable record id, {field: value})] of French Inventories - READ only, all fields (field names vary)."""
    import requests
    token = os.environ.get("AIRTABLE_TOKEN", "")
    if not token:
        raise RuntimeError("AIRTABLE_TOKEN is not set in Render -> Environment, so Airtable cannot be read")
    url = f"https://api.airtable.com/v0/{AT_BASE_ID}/{AT_FI_TABLE}"
    out, offset = [], None
    while True:
        params = {"pageSize": 100}
        if offset:
            params["offset"] = offset
        r = requests.get(url, headers={"Authorization": f"Bearer {token}"}, params=params, timeout=60)
        if r.status_code == 429:                   # too many requests -> wait and try again
            log("[NEWDB-COST] Airtable rate limit, waiting 30 s")
            time.sleep(30)
            continue
        if not r.ok:
            raise RuntimeError(f"Airtable read error {r.status_code}: {r.text[:300]}")
        data = r.json()
        out.extend((rec["id"], rec.get("fields", {})) for rec in data.get("records", []))
        offset = data.get("offset")
        if not offset:
            break
        time.sleep(0.25)
    log(f"[NEWDB-COST] Read {len(out)} French Inventories records from Airtable")
    report["airtable_records_read"] = len(out)
    return out


def cost_number(v):
    """Airtable number / lookup list / text 'AED 95.50' -> 95.5, or None (empty, 0, not a number)."""
    if isinstance(v, list):
        v = v[0] if v else None
    if isinstance(v, str):
        v = re.sub(r"[^0-9.]", "", v.replace(",", ""))
    try:
        v = round(float(v), 2)
    except (TypeError, ValueError):
        return None
    return v if v > 0 else None


def copy_costs(cur, report, records):
    if not exists(cur, "core.products"):
        raise RuntimeError("the new tables are not saved yet - open /newdb/run first")
    seen = {}
    for _, f in records:
        for name in f:
            seen.setdefault(norm_field(name), name)
    report["airtable_fields_with_cost_in_name"] = sorted(n for k, n in seen.items() if "cost" in k)
    field = next((seen[norm_field(c)] for c in COST_FIELDS if norm_field(c) in seen), None)
    if not field:
        raise RuntimeError("no cost field found in French Inventories. Fields with 'cost' in the name: "
                           f"{report['airtable_fields_with_cost_in_name'] or 'none'} - add the right name to "
                           "COST_FIELDS in newdb.py")
    report["cost_field_used"] = field
    cur.execute("SELECT airtable_id, id FROM core.products WHERE airtable_id IS NOT NULL")
    products = dict(cur.fetchall())
    cur.execute("""SELECT DISTINCT ON (product_id) product_id, unit_cost FROM core.cost_history
                   WHERE source = 'airtable' ORDER BY product_id, effective_at DESC, id DESC""")
    last = {pid: float(c) for pid, c in cur.fetchall()}
    new, unchanged, no_cost, no_product = [], 0, 0, []
    for rid, f in records:
        cost = cost_number(f.get(field))
        if cost is None:
            no_cost += 1
            continue
        pid = products.get(rid)
        if not pid:
            no_product.append(f"{rid}: {f.get('SKU') or ''} {f.get('Product Name') or ''} cost {cost}".strip())
            continue
        if last.get(pid) == cost:
            unchanged += 1
            continue
        new.append((pid, cost, f"Airtable French Inventories '{field}'"))
    if new:
        psycopg2.extras.execute_values(cur, """
            INSERT INTO core.cost_history (product_id, unit_cost, vat_included, source, created_by, note)
            VALUES %s""", new, template="(%s, %s, FALSE, 'airtable', 'import', %s)")
    report["cost"] = {"records_with_cost": len(records) - no_cost, "records_without_cost": no_cost,
                      "saved_new_or_changed": len(new), "unchanged_since_last_import": unchanged,
                      "cost_for_product_not_in_new_tables": len(no_product),
                      "vat": "saved as WITHOUT 5% VAT (open decision in the design)"}
    report["cost_not_saved_details"] = no_product


# ============================================================ SECTION 3c: step 3 - shop lists -> competitor.listings
# 2026-11-26 (user: "start step 3"). Design step 3: every shop's product list goes into ONE table,
# competitor.listings, one row per shop + page + size (Shopify variant). The old <shop>_catalog tables and the
# scrapers are NOT changed: this copies from them (safe to repeat - rows are updated, never doubled), so the
# Competitor table keeps working on the old tables meanwhile.
#   price_inc_vat : ALWAYS with 5% VAT. Samawa's 'price' already has VAT; the others: price_inc_tax, or price x 1.05
#   stock_status  : In stock -> in_stock, Out of stock -> out_of_stock, Not on site -> not_on_site
#   check_status  : Branded Perfume / Essenzi 'status' ok -> ok, not_found -> page_missing, blocked/error -> failed
#   last_success_at only moves when the page was read OK -> old prices of failed pages stop counting (design)
#   text cleaned on the way in ("Â", "â€™" from wrong encoding)
# Shops and their columns: db_triggers.SHOP_LISTS (the same list Trigger A uses).
SHOP_EXTRA = {   # shop -> (name column, size column, status column) where they differ from name / volume / -
    "bp": ("bp_title", "bp_size", "bp_status"),
    "es": ("es_title", "es_size", "es_status"),
}
STOCK_MAP = {"in stock": "in_stock", "out of stock": "out_of_stock", "not on site": "not_on_site"}
GIFT_RE = re.compile(r"\b(gift set|set|coffret)\b", re.I)


def clean_text(v):
    """Fix text saved with the wrong encoding: 'CrÃ¨me' -> 'Crème', 'Itâ€™s' -> 'It's', stray 'Â' removed."""
    v = text(v)
    if not v:
        return None
    if "Ã" in v or "â€" in v or "Â" in v:
        for enc in ("cp1252", "latin-1"):              # UTF-8 that was read as Windows-1252 / Latin-1
            try:
                v = v.encode(enc).decode("utf-8")
                break
            except (UnicodeEncodeError, UnicodeDecodeError):
                pass
    v = v.replace("Â ", " ").replace("Â", "").replace(" ", " ")
    return " ".join(v.split()) or None


def clean_gtin(v):
    d = re.sub(r"\D", "", str(v or ""))
    return d if 8 <= len(d) <= 14 else None


def any_size_ml(label):
    """'100 ml' / 'EDP 100ML' / '3.4 oz' -> ml (first size found), else None."""
    m = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*ml\b", label or "", re.I)
    if m and float(m.group(1)) > 0:
        return float(m.group(1))
    m = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*(?:fl\.?\s*)?oz\b", label or "", re.I)
    return round(float(m.group(1)) * 29.5735, 0) if m and float(m.group(1)) > 0 else None


class BrandFinder:
    """Brand of a shop row: from its brand column (any capitals, ' Beauty' / ' Parfums' dropped) or, for shops
    without one (FF, V Perfumes, Al Injaz ...), from the start of the product name. Longest brand name wins."""
    SUFFIX = re.compile(r"\s+(beauty|fragrances?|parfums?|perfumes?|cosmetics|paris)$", re.I)

    def __init__(self, cur):
        cur.execute("SELECT id, name::text, aliases FROM core.brands")
        self.by_name, self.by_first = {}, {}
        for bid, name, aliases in cur.fetchall():
            for n in [name] + list(aliases or []):
                k = " ".join(n.lower().split())
                if not k:
                    continue
                self.by_name.setdefault(k, bid)
                self.by_first.setdefault(k.split()[0], []).append((k, bid))
        for lst in self.by_first.values():
            lst.sort(key=lambda x: -len(x[0]))

    def find(self, brand_raw, name):
        k = " ".join((brand_raw or "").lower().split())
        if k:
            if k in self.by_name:
                return self.by_name[k]
            k2 = self.SUFFIX.sub("", k).strip()
            if k2 in self.by_name:
                return self.by_name[k2]
        n = " ".join((name or "").lower().split())
        for cand, bid in self.by_first.get(n.split()[0] if n else "", []):
            if n == cand or n.startswith(cand + " "):
                return bid
        return None


def copy_shop_lists(cur, report, only=None, since=None, links=None):
    # links = only these product pages (a link just saved on a card, mirror_links below)
    from db_triggers import SHOP_LISTS                     # (shop, table, link column, price columns, stock column)
    cur.execute("SET LOCAL TIME ZONE 'UTC'")               # old times without zone were written by NOW() (UTC)
    if not exists(cur, "core.brands"):
        raise RuntimeError("the new tables are not saved yet - open /newdb/run first")
    cur.execute("SELECT code FROM competitor.shops")
    known = {r[0] for r in cur.fetchall()}
    lists = [x for x in SHOP_LISTS if only is None or x[0] in only]
    unknown = sorted(set(only or []) - {x[0] for x in SHOP_LISTS})
    if unknown:
        raise RuntimeError(f"unknown shop code(s): {unknown}. Codes: {[x[0] for x in SHOP_LISTS]}")
    brands = BrandFinder(cur)
    report["shops"] = {}
    for shop, table, link_col, price_cols, stock_col in lists:
        r = report["shops"][shop] = {"from_table": table}
        if shop not in known:
            r["result"] = "skipped: shop not in competitor.shops"
            continue
        if not exists(cur, "public." + table):
            r["result"] = "skipped: table does not exist (shop never downloaded)"
            continue
        have = columns(cur, table)
        name_c, size_c, status_c = SHOP_EXTRA.get(shop, ("name", "volume", None))

        def col(c, fallback=None):
            return c if c and c in have else (fallback if fallback and fallback in have else "NULL")
        inc_c = price_cols[0] if len(price_cols) == 2 else None      # with VAT
        ex_c = price_cols[-1]                                       # Samawa: its only 'price' (already with VAT)
        sel = [col(link_col), col("variant_id"), col("product_id"), col("gtin"), col("sku"), col("brand"),
               f"COALESCE({col(name_c)}, {col('name')})" if name_c != "name" else col("name"),
               col("product_type"),
               f"COALESCE({col(size_c)}, {col('volume')})" if size_c != "volume" else col("volume"),
               col(inc_c), col(ex_c), col(stock_col), col(status_c), col("checked_at"), col("updated_at")]
        if links is not None:
            cur.execute(f"SELECT {', '.join(sel)} FROM public.{table} WHERE {link_col} = ANY(%s)", (list(links),))
        elif since is not None and "updated_at" in have:   # automatic sync: only rows changed since last time
            cur.execute(f"SELECT {', '.join(sel)} FROM public.{table} WHERE updated_at > %s", (since,))
        else:
            cur.execute(f"SELECT {', '.join(sel)} FROM public.{table}")
        rows, seen = [], set()
        stats = {"rows_in_old_list": 0, "no_link": 0, "same_page_twice": 0, "no_price": 0,
                 "brand_found": 0, "with_barcode": 0, "with_size": 0, "price_from_ex_vat_x_1_05": 0}
        for (url, variant, pid, gtin, sku, brand, name, ptype, size, inc, ex, stock, status, checked,
             updated) in cur.fetchall():
            stats["rows_in_old_list"] += 1
            url = text(url)
            if not url:
                stats["no_link"] += 1                  # Branded Perfume / Essenzi page not found yet
                continue
            variant = text(variant)
            k = (url, variant or "")
            if k in seen:
                stats["same_page_twice"] += 1
                continue
            seen.add(k)
            name = clean_text(name) or url
            if shop == "samawa":
                price = money(ex)
            elif inc is not None:
                price = money(inc)
            elif ex is not None:
                price = money(float(ex) * 1.05)
                stats["price_from_ex_vat_x_1_05"] += 1
            else:
                price = None
            if price is None:
                stats["no_price"] += 1
            st = STOCK_MAP.get((stock or "").strip().lower(), "unknown")
            s_ = (status or "").strip().lower()
            if status_c and s_:
                check = "ok" if s_ == "ok" else ("page_missing" if "not_found" in s_ or "missing" in s_ else "failed")
            else:
                check = "page_missing" if st == "not_on_site" else "ok"
            when = checked or updated
            success = when if check == "ok" and price is not None else None
            bid = brands.find(brand, name)
            gt = clean_gtin(gtin)
            size = clean_text(size)
            ml = any_size_ml(size) or any_size_ml(name)
            stats["brand_found"] += 1 if bid else 0
            stats["with_barcode"] += 1 if gt else 0
            stats["with_size"] += 1 if ml else 0
            low = name.lower()
            rows.append((shop, url, text(pid), variant, gt, text(sku), clean_text(brand), bid, name,
                         clean_text(ptype), ml, size, "tester" in low, bool(GIFT_RE.search(low)), price, st,
                         check, when, success))
        for i in range(0, len(rows), 1000):
            psycopg2.extras.execute_values(cur, """
                INSERT INTO competitor.listings (shop_code, url, external_product_id, external_variant_id, gtin,
                    shop_sku, brand_raw, brand_id, name, product_type, size_ml, size_label, is_tester, is_gift_set,
                    price_inc_vat, stock_status, check_status, last_checked_at, last_success_at)
                VALUES %s
                ON CONFLICT (shop_code, url, COALESCE(external_variant_id, '')) DO UPDATE SET
                  external_product_id = EXCLUDED.external_product_id, gtin = EXCLUDED.gtin,
                  shop_sku = EXCLUDED.shop_sku, brand_raw = EXCLUDED.brand_raw,
                  brand_id = COALESCE(EXCLUDED.brand_id, competitor.listings.brand_id), name = EXCLUDED.name,
                  product_type = EXCLUDED.product_type, size_ml = EXCLUDED.size_ml, size_label = EXCLUDED.size_label,
                  is_tester = EXCLUDED.is_tester, is_gift_set = EXCLUDED.is_gift_set,
                  price_inc_vat = COALESCE(EXCLUDED.price_inc_vat, competitor.listings.price_inc_vat),
                  stock_status = EXCLUDED.stock_status, check_status = EXCLUDED.check_status,
                  last_checked_at = EXCLUDED.last_checked_at,
                  last_success_at = COALESCE(EXCLUDED.last_success_at, competitor.listings.last_success_at)""",
                rows[i:i + 1000])
        cur.execute("""SELECT count(*), count(*) FILTER (WHERE stock_status = 'in_stock'),
                              max(last_success_at)::text FROM competitor.listings WHERE shop_code = %s""", (shop,))
        total, in_stock, newest = cur.fetchone()
        cur.execute("UPDATE competitor.shops SET last_success_at = %s::timestamptz WHERE code = %s AND %s IS NOT NULL",
                    (newest, shop, newest))
        stats.update(copied=len(rows), listings_now=total, in_stock_now=in_stock, newest_price_read=newest)
        r.update(stats)
        r["result"] = "ok"
        log(f"[NEWDB-SHOPS] {shop}: {len(rows)} rows -> competitor.listings ({total} now)")
    cur.execute("SELECT count(*) FROM competitor.listing_history")
    report["listing_history_rows"] = cur.fetchone()[0]


# ============================================================ SECTION 3d: step 3 - keep competitor.listings up to date
# 2026-11-27 (step 3, last part): every SYNC_MINUTES the website copies the shop-list rows that changed since the
# last check (each download - PC or website - stamps its rows with updated_at). So competitor.listings follows the old
# lists automatically, whoever downloaded the shop. Several website processes -> a database lock lets only one copy
# at a time. Progress: ops.run_state 'newdb_shop_sync' (shown on /newdb/status).
# Switch off: Render env NEWDB_SYNC=off.  On the production database only when NEWDB_PRODUCTION=on.
SYNC_MINUTES = 15
SYNC_RUN_CODE = "newdb_shop_sync"


def sync_shop_lists_once():
    """Copy the changed rows of every shop list. Returns a short summary (or why it was skipped)."""
    if production_locked():
        return {"skipped": "production database: NEWDB_PRODUCTION is not on"}
    conn = psycopg2.connect(os.environ["FF_DATABASE_URL"], sslmode="require")
    try:
        cur = conn.cursor()
        if not exists(cur, "competitor.listings") or not exists(cur, "ops.run_state"):
            return {"skipped": "new tables not saved yet"}
        cur.execute("SELECT pg_try_advisory_xact_lock(hashtext('newdb_job'))")   # same lock as the manual jobs
        if not cur.fetchone()[0]:
            return {"skipped": "another /newdb job or sync is running"}
        cur.execute("SELECT now(), (SELECT state->>'last_started' FROM ops.run_state WHERE run_code = %s)",
                    (SYNC_RUN_CODE,))
        now, last = cur.fetchone()
        # first automatic run: start from the newest copy already made by hand (nothing missed, nothing redone)
        since = last
        if since is None:
            cur.execute("SELECT max(updated_at)::text FROM competitor.listings")
            since = cur.fetchone()[0]
        cur.execute("SELECT (%s::timestamptz - interval '5 minutes')::text", (since,))   # small overlap, safe
        since = cur.fetchone()[0]
        report = {}
        copy_shop_lists(cur, report, None, since)
        changed = {k: v.get("copied") for k, v in report.get("shops", {}).items() if v.get("copied")}
        state = {"last_started": now.isoformat(), "changed_since": since, "rows_copied": changed,
                 "total_rows_copied": sum(changed.values())}
        # step 4 (2026-11-27): once the links were copied by hand (/newdb-matches/run), keep them in step too -
        # links still change on the old Competitor table (match runs, OK / Not OK, Edit link)
        cur.execute("SELECT EXISTS (SELECT 1 FROM competitor.matches)")
        if cur.fetchone()[0]:
            mrep = {}
            copy_matches(cur, mrep, None)
            state["links_changed"] = {k: v.get("changed") for k, v in mrep.get("shops", {}).items()
                                      if v.get("changed")}
        # 2026-12-01 (user: "yes fix it"): LOP / MOP / Skip automatic price follow the old table too
        state["lop_mop_skip_changed"] = mirror_rules(cur)
        state["price_settings_changed"] = mirror_price_settings(cur)   # discount rate, brand rates, automatic brands
        # PRODUCTION (2026-12-29, user: "is new orders in competitor system depending on airtable . no need of airtable"):
        # orders are no longer joined with Airtable "Orders" (join_shopify_orders is not called any more, no Airtable
        # read). New orders get plain numbers (crm_new.next_order_number); any order still called N-... gets one here.
        # A problem here never stops the rest of this copy (savepoint).
        cur.execute("SAVEPOINT number_orders")
        try:
            if exists(cur, "sales.orders"):
                from crm_new import number_waiting_orders
                state["orders_numbered"] = number_waiting_orders(cur)
            cur.execute("RELEASE SAVEPOINT number_orders")
        except Exception as ex:
            cur.execute("ROLLBACK TO SAVEPOINT number_orders")
            state["orders_numbered"] = {"error": str(ex).strip()[:300]}
            log(f"[NEWDB-SYNC] numbering N- orders failed (will try again next time): {str(ex).strip()[:300]}")
        cur.execute("""INSERT INTO ops.run_state (run_code, state, updated_by) VALUES (%s, %s, 'newdb sync')
                       ON CONFLICT (run_code) DO UPDATE SET state = EXCLUDED.state, updated_by = EXCLUDED.updated_by,
                                                            updated_at = now()""",
                    (SYNC_RUN_CODE, psycopg2.extras.Json(state)))
        conn.commit()
        if changed:
            log(f"[NEWDB-SYNC] {state['total_rows_copied']} changed shop-list rows copied: {changed}")
        return state
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def sync_loop():
    time.sleep(120)                                   # let the website start first
    while True:
        try:
            sync_shop_lists_once()
        except Exception as ex:                       # never stops the website; tries again next time
            log(f"[NEWDB-SYNC] ERROR (will try again in {SYNC_MINUTES} min): {str(ex).strip()[:300]}")
        time.sleep(SYNC_MINUTES * 60)


if os.environ.get("NEWDB_SYNC", "on").lower() == "off":
    log("[NEWDB-SYNC] switched off (NEWDB_SYNC=off)")
elif production_locked():
    log("[NEWDB-SYNC] not started: production database (NEWDB_PRODUCTION is not on)")
elif os.environ.get("FF_DATABASE_URL"):
    threading.Thread(target=sync_loop, daemon=True, name="newdb-sync").start()
    log(f"[NEWDB-SYNC] started: changed shop-list rows -> competitor.listings every {SYNC_MINUTES} min")


# ============================================================ SECTION 3e: step 4 - links -> competitor.matches
# 2026-11-27 (user: "start step 4"). Every link on the old Competitor table becomes ONE row in competitor.matches,
# pointing at the EXACT row (page + size) in competitor.listings. Old table columns per shop -> new place:
#   <shop>_link        -> competitor.matches (one per product per shop)
#   <shop>_method      -> method: 'barcode...' barcode | 'fuzzy...' / 'confirmed' fuzzy | 'set by X' manual |
#                         Branded Perfume / Essenzi follow French Fragrance -> 'follows'
#   <shop>_confirmed   -> confirmed (OK clicked or link set by an admin)
#   <shop>_suggestion  -> competitor.match_suggestions, status 'pending'
#   <shop>_rejected    -> competitor.match_suggestions, status 'rejected' (every refused link, all sizes of it)
# One page with several sizes: the size is chosen by 1 same barcode, 2 same size (ml), 3 same price as the old
# table shows. Still unclear -> no link, every size goes to the OK / Not OK queue ('pending'), as the design says.
# The old table stays the master until step 5: running this again makes the new tables follow it (links removed
# there are removed here, rejected links are never removed). Unlinked shops (UNLINKED_SHOPS in app.py) have no links.
def url_key(u):
    """Same page written slightly differently: no http(s)://, no www., no trailing /, lower case."""
    u = (u or "").strip().lower()
    u = re.sub(r"^https?://", "", u)
    u = re.sub(r"^www\.", "", u)
    return u.rstrip("/")


def map_method(shop, method):
    m = (method or "").strip().lower()
    if shop in ("bp", "es"):
        return "follows"
    if m.startswith("barcode"):
        return "barcode"
    if m.startswith("set by") or m.startswith("manual") or m.startswith("added by"):
        return "manual"
    return "fuzzy"                                   # fuzzy..., confirmed (a name suggestion accepted with OK)


def choose_size(cands, product, old_price):
    """cands: [(listing_id, size_ml, gtin, price)] on the same page. Returns (listing_id, how) or (None, 'unclear')."""
    if len(cands) == 1:
        return cands[0][0], "one size"
    barcode, ml = product
    if barcode:
        hit = [c for c in cands if c[2] and c[2].lstrip("0") == barcode.lstrip("0")]
        if len(hit) == 1:
            return hit[0][0], "barcode"
    if ml:
        hit = [c for c in cands if c[1] and abs(float(c[1]) - float(ml)) < 0.5]
        if len(hit) == 1:
            return hit[0][0], "size"
        if hit:
            cands = hit
    if old_price is not None:
        hit = [c for c in cands if c[3] is not None and abs(float(c[3]) - float(old_price)) < 0.01]
        if len(hit) == 1:
            return hit[0][0], "price"
    return None, "unclear"


def copy_matches(cur, report, only=None, one_product=None):
    # one_product = only this product (a link just saved on a card, mirror_links above); None = every product
    # 2026-12-16: was called 'fid' like the loop variable below -> after the first shop the 15-minute sync took the
    # last product for 'one product only' and removed the links of every other shop. Never reuse this name below.
    from db_triggers import COMPETITORS                # (label, prefix) - prefix = shop code in competitor.shops
    if not exists(cur, "competitor.listings"):
        raise RuntimeError("the new tables are not saved yet - open /newdb/run first")
    codes = [c for _, c in COMPETITORS]
    unknown = sorted(set(only or []) - set(codes))
    if unknown:
        raise RuntimeError(f"unknown shop code(s): {unknown}. Codes: {codes}")
    have = columns(cur, "competitor_table")
    cur.execute("SELECT legacy_id, id, barcode, size_ml FROM core.products WHERE legacy_id IS NOT NULL"
                + (" AND legacy_id = %s" if one_product else ""), (one_product,) if one_product else None)
    products = {lid: (pid, (bc, ml)) for lid, pid, bc, ml in cur.fetchall()}
    pids = [p for p, _ in products.values()]
    report["shops"], details = {}, {}
    for shop in [c for c in codes if only is None or c in only]:
        r = report["shops"][shop] = {}
        if f"{shop}_link" not in have:
            r["result"] = "skipped: no link column in competitor_table"
            continue
        # this shop's listings: by exact link and by a forgiving link key
        sql, args = """SELECT id, url, size_ml, gtin, price_inc_vat FROM competitor.listings
                       WHERE shop_code = %s""", [shop]
        if one_product:                                # one product: only the pages it needs (same key as url_key())
            cur.execute(f"""SELECT {shop}_link, {f'{shop}_suggestion' if f'{shop}_suggestion' in have else 'NULL'},
                                   {f'{shop}_rejected' if f'{shop}_rejected' in have else 'NULL'}
                              FROM competitor_table WHERE fi_record_id = %s""", (one_product,))
            link, suggestion, rej = cur.fetchone() or (None, None, None)
            keys = [url_key(u) for u in [link, suggestion] + (rej or "").split("\n") if text(u)]
            sql += """ AND rtrim(regexp_replace(regexp_replace(lower(btrim(url)), '^https?://', ''), '^www[.]', ''), '/')
                           = ANY(%s)"""
            args.append(keys)
        cur.execute(sql, args)
        by_url, by_key = {}, {}
        for lid, url, ml, gt, price in cur.fetchall():
            by_url.setdefault(url, []).append((lid, ml, gt, price))
            by_key.setdefault(url_key(url), []).append((lid, ml, gt, price))

        def find(link):
            return by_url.get(link) or by_key.get(url_key(link)) or []

        def col(c):
            return f"{shop}_{c}" if f"{shop}_{c}" in have else "NULL"
        cur.execute(f"""SELECT fi_record_id, {shop}_link, {col('method')}, {col('score')}, {col('confirmed')},
                               {col('price')}, {col('suggestion')}, {col('rejected')} FROM competitor_table"""
                    + (" WHERE fi_record_id = %s" if one_product else ""), (one_product,) if one_product else None)
        new_matches, pending, rejected = {}, set(), set()
        st = {"links_in_old_table": 0, "linked": 0, "size_chosen_by": {}, "unclear_size_sent_to_ok_queue": 0,
              "link_not_in_shop_list": 0, "product_not_in_new_tables": 0, "suggestions_pending": 0,
              "rejected_links": 0}
        missing, unclear = [], []
        for fid, link, method, score, confirmed, old_price, suggestion, rej in cur.fetchall():
            link, suggestion = text(link), text(suggestion)
            if not (link or suggestion or text(rej)):
                continue
            if fid not in products:
                st["product_not_in_new_tables"] += 1
                continue
            pid, prod = products[fid]
            if link:
                st["links_in_old_table"] += 1
                cands = find(link)
                if not cands:
                    st["link_not_in_shop_list"] += 1
                    missing.append(f"{fid}: {link}")
                else:
                    lid, how = choose_size(cands, prod, old_price)
                    if lid:
                        st["linked"] += 1
                        st["size_chosen_by"][how] = st["size_chosen_by"].get(how, 0) + 1
                        sc = float(score) if score is not None and 0 <= float(score) <= 1 else None
                        new_matches[pid] = (lid, map_method(shop, method), sc, bool(confirmed),
                                            text(method)[7:].strip() if (text(method) or "").lower().startswith("set by") else None)
                    else:
                        st["unclear_size_sent_to_ok_queue"] += 1
                        unclear.append(f"{fid}: {link} ({len(cands)} sizes)")
                        pending.update((pid, c[0]) for c in cands)
            if suggestion:
                cands = find(suggestion)
                lid, _ = choose_size(cands, prod, None) if cands else (None, "")
                pending.update([(pid, lid)] if lid else [(pid, c[0]) for c in cands])
            for u in (rej or "").split("\n"):
                if text(u):
                    rejected.update((pid, c[0]) for c in find(text(u)))
        pending -= rejected                              # refused once -> never suggested again
        pending -= {(pid, m[0]) for pid, m in new_matches.items()}
        st["suggestions_pending"], st["rejected_links"] = len(pending), len(rejected)

        # make competitor.matches follow the old table (only rows that changed are written)
        cur.execute("SELECT product_id, listing_id, method, confirmed FROM competitor.matches WHERE shop_code = %s"
                    + (" AND product_id = ANY(%s)" if one_product else ""), (shop, pids) if one_product else (shop,))
        old = {pid: (lid, m, c) for pid, lid, m, c in cur.fetchall()}
        gone = [pid for pid in old if pid not in new_matches]
        if gone:
            cur.execute("DELETE FROM competitor.matches WHERE shop_code = %s AND product_id = ANY(%s)", (shop, gone))
        upd = [(pid, shop, lid, m, sc, c, by) for pid, (lid, m, sc, c, by) in new_matches.items()
               if old.get(pid) != (lid, m, c)]
        for i in range(0, len(upd), 1000):
            psycopg2.extras.execute_values(cur, """
                INSERT INTO competitor.matches (product_id, shop_code, listing_id, method, score, confirmed, matched_by)
                VALUES %s
                ON CONFLICT (product_id, shop_code) DO UPDATE SET listing_id = EXCLUDED.listing_id,
                  method = EXCLUDED.method, score = EXCLUDED.score, confirmed = EXCLUDED.confirmed,
                  matched_by = EXCLUDED.matched_by, matched_at = now()""", upd[i:i + 1000])
        # suggestions: rejected kept for ever; pending follows the old table
        if rejected:
            psycopg2.extras.execute_values(cur, """
                INSERT INTO competitor.match_suggestions (product_id, listing_id, shop_code, method, status,
                                                          decided_by, decided_at)
                VALUES %s
                ON CONFLICT (product_id, listing_id) DO UPDATE SET status = 'rejected'
                WHERE competitor.match_suggestions.status <> 'rejected'""",
                [(a, b, shop) for a, b in rejected], template="(%s, %s, %s, 'imported', 'rejected', 'import', now())")
        cur.execute("""SELECT product_id, listing_id FROM competitor.match_suggestions
                       WHERE shop_code = %s AND status = 'pending'"""
                    + (" AND product_id = ANY(%s)" if one_product else ""), (shop, pids) if one_product else (shop,))
        old_pending = set(cur.fetchall())
        stale = list(old_pending - pending)
        if stale:
            psycopg2.extras.execute_values(cur, """
                DELETE FROM competitor.match_suggestions s USING (VALUES %s) AS v(p, l)
                WHERE s.product_id = v.p AND s.listing_id = v.l AND s.status = 'pending'""", stale)
        add = list(pending - old_pending)
        if add:
            psycopg2.extras.execute_values(cur, """
                INSERT INTO competitor.match_suggestions (product_id, listing_id, shop_code, method, status)
                VALUES %s ON CONFLICT (product_id, listing_id) DO NOTHING""",
                [(a, b, shop) for a, b in add], template="(%s, %s, %s, 'imported', 'pending')")
        st["changed"] = len(gone) + len(upd) + len(stale) + len(add)
        st["result"] = "ok"
        r.update(st)
        details[shop] = {"link_not_in_shop_list": missing, "unclear_size": unclear}
        log(f"[NEWDB-MATCHES] {shop}: {st['linked']} linked, {st['suggestions_pending']} pending, "
            f"{st['rejected_links']} rejected, {st['changed']} rows changed")
    report["matches_details"] = details
    if one_product:                                    # one product: no totals over the whole table
        return
    cur.execute("SELECT count(*), count(*) FILTER (WHERE confirmed) FROM competitor.matches")
    report["matches_total"], report["matches_confirmed"] = cur.fetchone()
    # how many products now get a price from the new tables (fresh, in stock, matched)
    cur.execute("SELECT count(DISTINCT product_id) FROM competitor.v_valid_prices")
    report["products_with_a_valid_competitor_price_now"] = cur.fetchone()[0]


# ============================================================ SECTION 3f: step 5 - compare old and new suggested price
# 2026-11-27 (user: "start step 5"). Design step 5: "Compare old and new suggested prices for every product before
# switching". Reads both, changes NOTHING. For every product that differs it says WHY, checking the shop that was
# cheapest on the OLD table in the new tables:
#   link not copied | shop not used for pricing | stock differs | page check failed | no price in the list |
#   price too old (older than the shop's max_age_days) | unconfirmed link on a shop without barcodes (Ounass) |
#   list price differs from the old table | new cheapest is another shop | same cheapest, other rule (discount,
#   LOP / MOP, cost floor)
EXAMPLES = 25


def compare_prices(cur, report, ignore_age=False):
    from db_triggers import COMPETITORS
    if not exists(cur, "competitor.matches"):
        raise RuntimeError("step 4 is not saved yet - open /newdb-matches/run first")
    # 2026-11-27: &ignore_age=1 -> every shop's price-age limit set to 10 years INSIDE this check only (the whole
    # check is rolled back), to see the real rule differences while the test site's shop prices are weeks old
    report["ignore_age"] = bool(ignore_age)
    if ignore_age:
        cur.execute("UPDATE competitor.shops SET max_age_days = 3650")
    have = columns(cur, "competitor_table")
    codes = [c for _, c in COMPETITORS if f"{c}_link" in have]
    sel = ", ".join(f"{c}_link, {c}_price, {c}_stock" for c in codes)
    cur.execute(f"SELECT fi_record_id, sku, suggested_price, {sel} FROM competitor_table")
    old = {}
    for row in cur.fetchall():
        fid, sku, sug = row[:3]
        cheap = None
        for i, c in enumerate(codes):
            link, price, stock = row[3 + 3 * i: 6 + 3 * i]
            if link and stock and price is not None and float(price) > 0:
                if cheap is None or float(price) < cheap[0]:
                    cheap = (float(price), c)
        old[fid] = (sku, float(sug) if sug is not None else None, cheap)
    cur.execute("""SELECT p.legacy_id, v.suggested_price, v.cheapest_price, l.shop_code
                     FROM pricing.v_suggested_price v
                     JOIN core.products p ON p.id = v.product_id
                     LEFT JOIN competitor.listings l ON l.id = v.cheapest_listing_id""")
    new = {lid: (float(s_) if s_ is not None else None, float(c) if c is not None else None, sh)
           for lid, s_, c, sh in cur.fetchall()}
    cur.execute("""SELECT p.legacy_id, m.shop_code, l.price_inc_vat, l.stock_status, l.check_status,
                          l.last_success_at >= now() - make_interval(days => s.max_age_days) AS fresh,
                          floor(extract(epoch FROM now() - l.last_success_at) / 86400)::int AS age_days,
                          s.max_age_days, s.has_gtin, m.confirmed, s.used_for_pricing AND s.active
                     FROM competitor.matches m
                     JOIN competitor.listings l ON l.id = m.listing_id
                     JOIN competitor.shops s ON s.code = m.shop_code
                     JOIN core.products p ON p.id = m.product_id""")
    info = {(r[0], r[1]): r[2:] for r in cur.fetchall()}

    counts_, examples, by_shop, too_old_only = {}, {}, {}, 0
    for fid, (sku, o, cheap) in old.items():
        if fid not in new:
            reason = "product not in the new tables"
            n = None
        else:
            n = new[fid][0]
            if o is None and n is None:
                reason = "same (both empty)"
            elif o is not None and n is not None and abs(o - n) < 0.005:
                reason = "same"
            elif cheap is None:
                reason = "new has a price, old has none"
            else:
                code = cheap[1]
                mi = info.get((fid, code))
                if not mi:
                    reason = "old cheapest link not copied"
                else:
                    price, stock, check, fresh, age, max_age, has_gtin, confirmed, used = mi
                    if not used:
                        reason = "old cheapest shop not used for pricing"
                    elif stock != "in_stock":
                        reason = f"stock differs (list says {stock})"
                    elif check != "ok":
                        reason = "page check failed"
                    elif price is None or float(price) <= 0:
                        reason = "no price in the list"
                    elif not fresh:
                        reason = "price too old"
                        too_old_only += 1
                    elif not has_gtin and not confirmed:
                        reason = "unconfirmed link on a shop without barcodes (Ounass)"
                    elif abs(float(price) - cheap[0]) > 0.01:
                        reason = "list price differs from the old table"
                    elif new[fid][2] and new[fid][2] != code:
                        reason = "new cheapest is another shop"
                    else:
                        reason = "same cheapest price, other rule (discount, LOP / MOP, cost floor)"
                by_shop.setdefault(reason, {})
                by_shop[reason][code] = by_shop[reason].get(code, 0) + 1
        counts_[reason] = counts_.get(reason, 0) + 1
        if not reason.startswith("same") and len(examples.setdefault(reason, [])) < EXAMPLES:
            examples[reason].append(f"{sku}: old {o} -> new {n}"
                                    + (f" (old cheapest {cheap[1]} {cheap[0]})" if cheap else ""))
    total = sum(counts_.values())
    same = counts_.get("same", 0) + counts_.get("same (both empty)", 0)
    report["products_compared"] = total
    report["same"] = same
    report["different"] = total - same
    report["reasons"] = dict(sorted(counts_.items(), key=lambda x: -x[1]))
    report["reasons_by_old_cheapest_shop"] = by_shop
    report["old_has_suggested_price"] = sum(1 for v in old.values() if v[1] is not None)
    report["new_has_suggested_price"] = sum(1 for v in new.values() if v[0] is not None)
    report["differences_only_because_prices_are_too_old"] = too_old_only
    cur.execute("""SELECT s.code, s.max_age_days, max(l.last_success_at)::date::text,
                          floor(extract(epoch FROM now() - max(l.last_success_at)) / 86400)::int
                     FROM competitor.shops s LEFT JOIN competitor.listings l ON l.shop_code = s.code
                    WHERE s.used_for_pricing GROUP BY s.code, s.max_age_days ORDER BY s.code""")
    report["shop_freshness"] = {c: {"newest_price": d, "days_old": age, "limit_days": m,
                                    "counts_now": age is not None and age <= m}
                                for c, m, d, age in cur.fetchall()}
    report["compare_examples"] = examples


# ============================================================ SECTION 3g: step 5 - Competitor table page reads the new price
# 2026-11-30 (user: "continue" step 5, "just follow design"). Design step 5: "Switch the competitor table page to read
# pricing.v_suggested_price. Keep a view named like the old competitor_table for pages not moved yet."
#   pricing.competitor_table = a VIEW with every column of the old public.competitor_table, except
#       suggested_price      -> from pricing.v_suggested_price (new tables: exact size, fresh prices only, Ounass only
#                               when confirmed, LOP / MOP, cost floor)
#       least_price          -> lower of our UAE price and the cheapest valid competitor price
#       least_priced_website -> who has it ("Fragrant Souq", the shop, or both when equal)
#   ONLY the Competitor table page reads it (it looks in schema 'pricing' first, for its own request only).
#   Every other page and job - Update price, automatic brands, Shopify, triggers - still uses the old table.
#   The view is made again by itself when the old table gets a new column.
# To go back to the old prices on the page: PAGE_READS_NEW_PRICES = False.
PAGE_READS_NEW_PRICES = True
PAGE_VIEW_REPLACED = ("suggested_price", "least_price", "least_priced_website")
_page_view_columns = None                              # old table's columns when this process last made the view


def page_view_sql(cols):
    keep = ", ".join(f"ct.{c}" for c in cols if c not in PAGE_VIEW_REPLACED)
    return f"""
CREATE VIEW pricing.competitor_table AS
SELECT {keep},
       CASE WHEN ct.uae_price > 0 AND (n.cheapest_price IS NULL OR ct.uae_price <= n.cheapest_price)
            THEN ct.uae_price ELSE n.cheapest_price END                         AS least_price,
       CASE WHEN n.cheapest_price IS NULL THEN CASE WHEN ct.uae_price > 0 THEN 'Fragrant Souq' END
            WHEN ct.uae_price > 0 AND ct.uae_price < n.cheapest_price THEN 'Fragrant Souq'
            WHEN ct.uae_price > 0 AND ct.uae_price = n.cheapest_price THEN 'Fragrant Souq, ' || n.cheapest_shop
            ELSE n.cheapest_shop END                                            AS least_priced_website,
       n.suggested_price                                                        AS suggested_price
  FROM public.competitor_table ct
  LEFT JOIN core.products p ON p.legacy_id = ct.fi_record_id
  LEFT JOIN pricing.v_suggested_price n ON n.product_id = p.id"""


def use_new_prices(conn, cur):
    """Called by the Competitor table page (competitors_page.py) right after it opens its database connection.
    Makes / refreshes the view, then lets THIS request read 'competitor_table' from schema pricing.
    Any problem -> False and the page simply shows the old prices (never breaks the page)."""
    global _page_view_columns
    # 2026-11-30 (user: "commit and push" after no [NEWDB-PAGE] line showed in the Render log): every page load now
    # writes ONE line saying whether the page uses the new prices, or why not.
    if not PAGE_READS_NEW_PRICES:
        log("[NEWDB-PAGE] page shows the OLD prices: switch PAGE_READS_NEW_PRICES is off")
        return False
    # 2026-12-03 (production plan, user OK): on production the page shows the new prices only when BOTH
    # NEWDB_PRODUCTION=on and NEWDB_PAGE_PRICES=on are set in Render -> Environment - the second one is added only
    # after the step 5 comparison was checked (before step 4 the new tables have no links, so no suggested price).
    if production_locked() or (db_name() == PRODUCTION_DB and not env_on("NEWDB_PAGE_PRICES")):
        log("[NEWDB-PAGE] page shows the OLD prices: production database, NEWDB_PRODUCTION / NEWDB_PAGE_PRICES not on")
        return False
    try:
        cur.execute("SELECT to_regclass('pricing.v_suggested_price') IS NOT NULL AS ok")
        r = cur.fetchone()
        if not (r["ok"] if isinstance(r, dict) else r[0]):        # new tables not made on this database
            log(f"[NEWDB-PAGE] page shows the OLD prices: pricing.v_suggested_price not found in {db_name()}")
            return False
        cur.execute("""SELECT column_name AS c FROM information_schema.columns
                       WHERE table_schema = 'public' AND table_name = 'competitor_table' ORDER BY ordinal_position""")
        cols = tuple(r["c"] if isinstance(r, dict) else r[0] for r in cur.fetchall())
        cur.execute("SELECT to_regclass('pricing.competitor_table') IS NOT NULL AS ok")
        r = cur.fetchone()
        view_there = r["ok"] if isinstance(r, dict) else r[0]
        if cols != _page_view_columns or not view_there:
            cur.execute("SELECT pg_advisory_xact_lock(hashtext('newdb_page_view'))")   # one process at a time
            cur.execute("DROP VIEW IF EXISTS pricing.competitor_table")
            cur.execute(page_view_sql(cols))
            conn.commit()
            _page_view_columns = cols
            log(f"[NEWDB-PAGE] view pricing.competitor_table made ({len(cols)} columns of the old table)")
        cur.execute("SET LOCAL search_path = pricing, public")
        log("[NEWDB-PAGE] page uses the NEW prices (pricing.competitor_table)")
        return True
    except Exception as ex:
        conn.rollback()
        log(f"[NEWDB-PAGE] page shows the OLD prices (view not ready): {str(ex).strip()[:300]}")
        return False


# ============================================================ SECTION 3h: step 6 - bundles -> sales.bundles
# 2026-11-30 (user: "start step 6"). Design step 6: "Move bundles and Item Master pages". Design table list:
#   sales.bundles       <- old table bundles          (bundle offers: SKU, title, discount, listing period, status)
#   sales.bundle_items  <- old bundles.items JSON     (products and quantities in each bundle)
# User's choices (2026-11-30):
#   - bundle price is worked out LIVE (current UAE prices x qty - discount); the old saved price is not copied
#   - a SKU used twice = the same bundle twice: the older bundle is kept, the other is left out
#     (2026-11-30, user: "instead of -2 in bundle remove one from duplicate bundle"; first it got "-2")
#   - the bundle made only of the junk record 085715166586 is left out
# Copied ONCE (refuses when sales.bundles already has bundles: after the move the Bundles page saves there).
# Bundle numbers stay the same (#12 stays #12), so links like /bundle/edit/12 keep working.
def copy_bundles(cur, report):
    r = report["bundles"] = {}
    if not exists(cur, "public.bundles"):
        r["result"] = "no old table bundles - nothing to copy"
        return
    cur.execute("SELECT count(*) FROM sales.bundles")
    if cur.fetchone()[0]:
        raise RuntimeError("sales.bundles already has bundles - this copy is done once only "
                           "(the Bundles page now saves its bundles there)")
    cur.execute("SET LOCAL TIME ZONE 'UTC'")                          # old times were written by Render (UTC)
    cur.execute("SELECT legacy_id, id FROM core.products WHERE legacy_id IS NOT NULL")
    pid = dict(cur.fetchall())
    cur.execute("""SELECT fi_record_id, uae_price FROM public.competitor_table""")
    uae = {a: b for a, b in cur.fetchall()}
    cur.execute("""SELECT id, title, sku, items, discount_type, discount_value, active_until, stock_check,
                          description, airtable_id, created_by, created_at, updated_by, updated_at, bundle_price
                     FROM public.bundles ORDER BY id""")
    old = cur.fetchall()
    used, renamed, skipped, price_changed = set(), [], [], []
    bundle_rows, item_rows = [], []
    now = datetime.now(timezone.utc)
    for (bid, title, sku, items, dtype, dval, until, stock, desc, at_id, cby, cat, uby, uat, saved) in old:
        items = items if isinstance(items, list) else (as_json(items) or [])
        lines, missing = {}, []
        for it in items:
            it = it or {}
            fi = it.get("fi")
            if fi in pid:
                lines[fi] = lines.get(fi, 0) + max(1, int(it.get("qty") or 1))
            else:
                missing.append(fi or it.get("sku") or "?")
        if missing or not lines:
            skipped.append(f"#{bid} {sku}: product not in the new tables ({', '.join(map(str, missing))[:120]})")
            continue
        s = text(sku) or f"BUNDLE{bid}"
        if s.upper() in used:
            # 2026-11-30 (user: "instead of -2 in bundle remove one from duplicate bundle"): same SKU again = the
            # same bundle entered twice -> the older one is kept, this one is left out
            renamed.append(f"#{bid} {s}: same SKU as an older bundle - duplicate left out")
            continue
        used.add(s.upper())
        dtype = dtype if dtype in ("amount", "percent") else "amount"
        dval = max(0.0, float(dval or 0))
        bundle_rows.append((bid, s, text(title) or s, desc, dtype, dval, until, "active", text(at_id),
                            psycopg2.extras.Json(stock) if stock is not None else None,
                            cby, cat or now, uby, uat or cat or now))
        for pos, (fi, q) in enumerate(lines.items(), 1):
            item_rows.append((bid, pid[fi], q, pos))
        # live price now vs the price saved when the bundle was made (for the report only)
        total = sum(float(uae.get(fi) or 0) * q for fi, q in lines.items())
        disc = total * dval / 100 if dtype == "percent" else dval
        live = round(max(0.0, total - disc), 2)
        if saved is not None and abs(live - float(saved)) >= 0.01:
            price_changed.append(f"#{bid} {s}: saved {float(saved):.2f} -> now {live:.2f}")
    psycopg2.extras.execute_values(cur, """
        INSERT INTO sales.bundles (id, sku, title, description, discount_type, discount_value, active_until, status,
                                   airtable_id, stock_check, created_by, created_at, updated_by, updated_at)
        VALUES %s""", bundle_rows)
    psycopg2.extras.execute_values(cur, """
        INSERT INTO sales.bundle_items (bundle_id, product_id, qty, position) VALUES %s""", item_rows)
    cur.execute("""SELECT setval(pg_get_serial_sequence('sales.bundles', 'id'),
                                 GREATEST((SELECT max(id) FROM sales.bundles), 1))""")
    r.update({"old_bundles": len(old), "copied": len(bundle_rows), "products_in_bundles": len(item_rows),
              "not_copied": skipped, "duplicates_left_out": renamed,
              "bundle_price": "now worked out live: current UAE price x qty - discount",
              "live_price_differs_from_saved_price": len(price_changed),
              "live_price_examples": example(price_changed, 10),
              "result": "ok"})
    log(f"[NEWDB-BUNDLES] {len(bundle_rows)} of {len(old)} bundles copied, {len(skipped)} left out, "
        f"{len(renamed)} SKUs numbered")


# ============================================================ SECTION 3i: step 6 - Item Master -> core tables
# 2026-11-30 (user: "start moving item master page"). Design step 6 "Move ... Item Master pages"; design table list:
#   core.products <- item_master, core.product_listings <- uae_price, asia_price ... (5 markets), core.stock_levels <-
#   stock_qty, core.product_images <- image_urls. User's choices (2026-11-30):
#   - FULL SWITCH: the latest Item Master is copied again, then the old table is renamed item_master_old (backup) and
#     a VIEW named item_master takes its place (like step 5's "keep a view named like the old table"). Every page and
#     button that reads item_master now reads the new tables; every write to item_master (Edit, Create a new item,
#     Create in website, description, Load prices from Shopify, Edit stock, Update price, Add barcode, Delete) is sent
#     into the new tables by the trigger item_master_write - so nothing is written to the old table any more.
#   - rows that cannot go into the new tables (no SKU, unknown brand ...) are listed by the TEST run so they can be
#     fixed first; anything still not fixed at the RUN stays only in item_master_old.
#   - 'Load from Airtable' (/item-master/load) is switched off after the move (item_master.py).
# What the new tables refuse (design CHECK rules): a product without SKU or brand, a barcode that is not 8-14 digits,
# a second product with the same SKU. A brand typed in Item Master that is not in core.brands yet is added there.
ITEM_MASTER_VIEW_SQL = r"""
CREATE VIEW public.item_master AS
SELECT COALESCE(p.legacy_id, 'p' || p.id)                                AS fi_record_id,
       (p.updated_at AT TIME ZONE 'UTC')                                 AS loaded_at,
       p.sku, b.name::text AS brand, p.product_type, p.perfume_name,
       (SELECT l.price FROM core.product_listings l WHERE l.product_id = p.id AND l.channel_code = 'web_uae')     AS uae_price,
       (SELECT l.price FROM core.product_listings l WHERE l.product_id = p.id AND l.channel_code = 'web_asia')    AS asia_price,
       (SELECT l.price FROM core.product_listings l WHERE l.product_id = p.id AND l.channel_code = 'web_america') AS america_price,
       (SELECT l.price FROM core.product_listings l WHERE l.product_id = p.id AND l.channel_code = 'web_kuwait')  AS kuwait_price,
       (SELECT l.price FROM core.product_listings l WHERE l.product_id = p.id AND l.channel_code = 'web_qatar')   AS qatar_price,
       (SELECT l.compare_at_price FROM core.product_listings l
         WHERE l.product_id = p.id AND l.channel_code = 'web_uae')                                              AS uae_comparison_price,
       (SELECT s.qty::numeric FROM core.stock_levels s WHERE s.product_id = p.id AND s.location_code = 'shopify') AS stock_qty,
       p.concentration AS type, p.gender AS category, p.size_label AS size, p.barcode,
       p.top_notes, p.middle_notes, p.base_notes, p.description_html AS shopify_description, p.product_name,
       (SELECT max(l.external_id) FROM core.product_listings l
         WHERE l.product_id = p.id AND l.channel_code LIKE 'web\_%')                                            AS shopify_id,
       (SELECT string_agg(i.url, E'\n' ORDER BY i.position, i.id) FROM core.product_images i
         WHERE i.product_id = p.id)                                                                              AS image_urls,
       p.gift_items, (p.description_at AT TIME ZONE 'UTC') AS desc_created_at,
       CASE WHEN p.source = 'manual' THEN 'website' END                  AS source,
       p.edited_fields,
       (SELECT l.compare_at_price FROM core.product_listings l
         WHERE l.product_id = p.id AND l.channel_code = 'web_asia')                                             AS asia_comparison_price,
       (SELECT l.compare_at_price FROM core.product_listings l
         WHERE l.product_id = p.id AND l.channel_code = 'web_kuwait')                                           AS kuwait_comparison_price,
       (SELECT l.compare_at_price FROM core.product_listings l
         WHERE l.product_id = p.id AND l.channel_code = 'web_america')                                          AS america_comparison_price,
       (SELECT l.compare_at_price FROM core.product_listings l
         WHERE l.product_id = p.id AND l.channel_code = 'web_qatar')                                            AS qatar_comparison_price,
       b.airtable_id                                                     AS brand_airtable_id
  FROM core.products p JOIN core.brands b ON b.id = p.brand_id
 WHERE p.status <> 'deleted'
"""

ITEM_MASTER_TRIGGER_SQL = r"""
CREATE OR REPLACE FUNCTION public.item_master_write() RETURNS trigger LANGUAGE plpgsql AS $f$
-- A write to the view item_master -> the new tables (database v2 step 6, newdb.py SECTION 3i)
DECLARE
  pid BIGINT; bid INTEGER; bc TEXT; g TEXT; kinds TEXT; ml NUMERIC; line TEXT; pos INT := 0; m TEXT;
  sid TEXT; jn JSONB; jo JSONB := '{}'::jsonb;
BEGIN
  IF TG_OP <> 'INSERT' THEN
    jo := to_jsonb(OLD);
    SELECT id INTO pid FROM core.products WHERE legacy_id = OLD.fi_record_id;
    IF pid IS NULL AND OLD.fi_record_id ~ '^p[0-9]+$' THEN pid := substr(OLD.fi_record_id, 2)::bigint; END IF;
    IF pid IS NULL THEN RAISE EXCEPTION 'product % not found in the new tables', OLD.fi_record_id; END IF;
  END IF;
  IF TG_OP = 'DELETE' THEN
    UPDATE core.products SET status = 'deleted', deleted_at = now(), deleted_by = 'Item Master' WHERE id = pid;
    RETURN OLD;
  END IF;
  jn := to_jsonb(NEW);
  IF COALESCE(btrim(NEW.sku), '') = '' THEN
    RAISE EXCEPTION 'a product needs a SKU (new tables) - give the brand a SKU prefix first';
  END IF;
  IF COALESCE(btrim(NEW.brand), '') = '' THEN RAISE EXCEPTION 'a product needs a brand'; END IF;
  SELECT id INTO bid FROM core.brands WHERE lower(name::text) = lower(btrim(NEW.brand));
  IF bid IS NULL THEN
    INSERT INTO core.brands (name, created_by) VALUES (btrim(NEW.brand), 'Item Master') RETURNING id INTO bid;
  END IF;
  bc := NULLIF(rtrim(regexp_replace(COALESCE(NEW.barcode, ''), '\s', '', 'g'), '.`' || chr(39)), '');
  IF jn->'barcode' IS DISTINCT FROM jo->'barcode' AND bc IS NOT NULL AND bc !~ '^[0-9]{8,14}$' THEN
    RAISE EXCEPTION 'barcode "%" is not valid: it must be 8 to 14 digits', NEW.barcode;
  END IF;
  g := CASE lower(btrim(COALESCE(NEW.category, '')))
         WHEN 'men' THEN 'Men' WHEN 'male' THEN 'Men' WHEN 'm' THEN 'Men'
         WHEN 'women' THEN 'Women' WHEN 'female' THEN 'Women' WHEN 'w' THEN 'Women' WHEN 'f' THEN 'Women'
         WHEN 'unisex' THEN 'Unisex' END;
  kinds := lower(concat_ws(' ', NEW.product_type, NEW.type, NEW.product_name));
  ml := NULLIF(substring(lower(COALESCE(NEW.size, '')) from '^\s*([0-9]+(?:\.[0-9]+)?)\s*ml\.?\s*$'), '')::numeric;
  IF ml <= 0 THEN ml := NULL; END IF;
  IF TG_OP = 'INSERT' THEN
    INSERT INTO core.products (sku, brand_id, perfume_name, product_name, product_type, concentration, gender, size_ml,
        size_label, barcode, is_tester, is_gift_set, gift_items, top_notes, middle_notes, base_notes, description_html,
        description_at, airtable_id, legacy_id, source, edited_fields, created_by, updated_by)
    VALUES (btrim(NEW.sku), bid,
        COALESCE(NULLIF(btrim(NEW.perfume_name), ''), NULLIF(btrim(NEW.product_name), ''), btrim(NEW.sku)),
        COALESCE(NULLIF(btrim(NEW.product_name), ''), btrim(NEW.sku)),
        NULLIF(btrim(NEW.product_type), ''), NULLIF(btrim(NEW.type), ''), g, ml, NULLIF(btrim(NEW.size), ''), bc,
        kinds LIKE '%tester%', kinds LIKE '%gift%' OR COALESCE(NEW.gift_items, '') <> '', NEW.gift_items,
        NEW.top_notes, NEW.middle_notes, NEW.base_notes, NEW.shopify_description,
        NEW.desc_created_at AT TIME ZONE 'UTC',
        CASE WHEN NEW.fi_record_id LIKE 'rec%' THEN NEW.fi_record_id END, NEW.fi_record_id,
        CASE WHEN NEW.source = 'website' THEN 'manual' ELSE 'import' END,
        COALESCE(NEW.edited_fields, '{}'::jsonb), 'Item Master', 'Item Master')
    RETURNING id INTO pid;
  ELSE
    UPDATE core.products SET
        sku = btrim(NEW.sku), brand_id = bid,
        perfume_name = COALESCE(NULLIF(btrim(NEW.perfume_name), ''), NULLIF(btrim(NEW.product_name), ''), btrim(NEW.sku)),
        product_name = COALESCE(NULLIF(btrim(NEW.product_name), ''), btrim(NEW.sku)),
        product_type = NULLIF(btrim(NEW.product_type), ''), concentration = NULLIF(btrim(NEW.type), ''),
        gender = g, size_ml = ml, size_label = NULLIF(btrim(NEW.size), ''),
        barcode = CASE WHEN jn->'barcode' IS DISTINCT FROM jo->'barcode' THEN bc ELSE barcode END,
        is_tester = kinds LIKE '%tester%', is_gift_set = kinds LIKE '%gift%' OR COALESCE(NEW.gift_items, '') <> '',
        gift_items = NEW.gift_items, top_notes = NEW.top_notes, middle_notes = NEW.middle_notes,
        base_notes = NEW.base_notes, description_html = NEW.shopify_description,
        description_at = NEW.desc_created_at AT TIME ZONE 'UTC',
        edited_fields = COALESCE(NEW.edited_fields, '{}'::jsonb), updated_by = 'Item Master'
      WHERE id = pid;
  END IF;
  -- 5 market prices + comparison prices -> core.product_listings (one row per market)
  sid := NULLIF(btrim(COALESCE(NEW.shopify_id, '')), '');
  FOREACH m IN ARRAY ARRAY['uae', 'asia', 'kuwait', 'america', 'qatar'] LOOP
    IF jn->(m || '_price') IS DISTINCT FROM jo->(m || '_price')
       OR jn->(m || '_comparison_price') IS DISTINCT FROM jo->(m || '_comparison_price') THEN
      IF TG_OP = 'INSERT' AND jn->>(m || '_price') IS NULL AND jn->>(m || '_comparison_price') IS NULL THEN
        CONTINUE;
      END IF;
      INSERT INTO core.product_listings (product_id, channel_code, price, compare_at_price, external_id, status,
                                         price_source, updated_by)
      VALUES (pid, 'web_' || m, (jn->>(m || '_price'))::numeric, (jn->>(m || '_comparison_price'))::numeric, sid,
              CASE WHEN sid IS NOT NULL AND jn->>(m || '_price') IS NOT NULL THEN 'active' ELSE 'not_listed' END,
              'manual', 'Item Master')
      ON CONFLICT (product_id, channel_code) DO UPDATE SET
        price = EXCLUDED.price, compare_at_price = EXCLUDED.compare_at_price, price_source = 'manual',
        updated_by = 'Item Master', updated_at = now();
    END IF;
  END LOOP;
  IF jn->'shopify_id' IS DISTINCT FROM jo->'shopify_id' THEN
    UPDATE core.product_listings SET external_id = sid, updated_at = now(),
           status = CASE WHEN sid IS NOT NULL AND price IS NOT NULL THEN 'active' ELSE status END
     WHERE product_id = pid AND channel_code LIKE 'web\_%';
    IF NOT FOUND AND sid IS NOT NULL THEN
      INSERT INTO core.product_listings (product_id, channel_code, external_id, updated_by)
      VALUES (pid, 'web_uae', sid, 'Item Master');
    END IF;
  END IF;
  -- Shopify stock -> core.stock_levels (location 'shopify')
  IF jn->'stock_qty' IS DISTINCT FROM jo->'stock_qty' THEN
    IF NEW.stock_qty IS NULL THEN
      DELETE FROM core.stock_levels WHERE product_id = pid AND location_code = 'shopify';
    ELSE
      INSERT INTO core.stock_levels (product_id, location_code, qty) VALUES (pid, 'shopify', round(NEW.stock_qty)::int)
      ON CONFLICT (product_id, location_code) DO UPDATE SET qty = EXCLUDED.qty, updated_at = now();
    END IF;
  END IF;
  -- picture links (one per line) -> core.product_images
  IF jn->'image_urls' IS DISTINCT FROM jo->'image_urls' THEN
    DELETE FROM core.product_images WHERE product_id = pid;
    FOR line IN SELECT btrim(x) FROM regexp_split_to_table(COALESCE(NEW.image_urls, ''), '\n') x LOOP
      IF line ILIKE 'http%' THEN
        pos := pos + 1;
        INSERT INTO core.product_images (product_id, url, source, position, approved, added_by)
        VALUES (pid, line, CASE WHEN line ILIKE '%cloudinary%' THEN 'cloudinary'
                                WHEN line ILIKE '%shopify%' THEN 'shopify' ELSE 'upload' END, pos, TRUE, 'Item Master')
        ON CONFLICT (product_id, url) DO NOTHING;
      END IF;
    END LOOP;
  END IF;
  RETURN NEW;
END $f$;
CREATE TRIGGER item_master_write INSTEAD OF INSERT OR UPDATE OR DELETE ON public.item_master
  FOR EACH ROW EXECUTE FUNCTION public.item_master_write();
"""


def item_master_moved(cur):
    """True once step 6 has replaced the table item_master by the view (Item Master is in the new tables)."""
    cur.execute("SELECT relkind::text FROM pg_class WHERE oid = to_regclass('public.item_master')")
    r = cur.fetchone()
    return bool(r) and (r["relkind"] if isinstance(r, dict) else r[0]) == "v"


def copy_images(cur, report, im, product_ids):
    data = []
    for r in im:
        pid = product_ids.get(r["fi_record_id"])
        seen, pos = set(), 0
        for line in (text(r.get("image_urls")) or "").splitlines():
            u = line.strip()
            if pid and u.lower().startswith("http") and u not in seen:
                seen.add(u)
                pos += 1
                src = "cloudinary" if "cloudinary" in u.lower() else "shopify" if "shopify" in u.lower() else "upload"
                data.append((pid, u, src, pos))
    cur.execute("DELETE FROM core.product_images WHERE product_id = ANY(%s)", (list(set(product_ids.values())),))
    if data:
        psycopg2.extras.execute_values(cur, """
            INSERT INTO core.product_images (product_id, url, source, position, approved, added_by) VALUES %s""",
            data, template="(%s, %s, %s, %s, TRUE, 'import')")
    report["product_images"] = {"copied": len(data), "products_with_images": len({d[0] for d in data})}


# old column -> how both sides are compared (the new tables clean some values)
ITEM_COMPARE = {
    "sku": "NULLIF(btrim({}.sku), '')", "brand": "lower(NULLIF(btrim({}.brand), ''))",
    "product_type": "NULLIF(btrim({}.product_type), '')", "perfume_name": "NULLIF(btrim({}.perfume_name), '')",
    "product_name": "NULLIF(btrim({}.product_name), '')", "type": "NULLIF(btrim({}.type), '')",
    "category": None, "size": "NULLIF(btrim({}.size), '')", "barcode": None,
    "top_notes": "NULLIF(btrim({}.top_notes), '')", "middle_notes": "NULLIF(btrim({}.middle_notes), '')",
    "base_notes": "NULLIF(btrim({}.base_notes), '')", "shopify_description": "NULLIF(btrim({}.shopify_description), '')",
    "shopify_id": "NULLIF(btrim({}.shopify_id), '')", "gift_items": "NULLIF(btrim({}.gift_items), '')",
    "source": "NULLIF({}.source, '')", "edited_fields": "COALESCE({}.edited_fields, '{{}}'::jsonb)",
    "stock_qty": "round({}.stock_qty)", "image_urls": None, "desc_created_at": "date_trunc('second', {}.desc_created_at)",
}
for _m, _ in MARKETS:
    ITEM_COMPARE[f"{_m}_price"] = "round({}.%s_price, 2)" % _m
    ITEM_COMPARE[f"{_m}_comparison_price"] = "round({}.%s_comparison_price, 2)" % _m


def compare_item_master(cur, report):
    """Old table (item_master_old) vs the view, column by column, for every product that moved.
    The view is read ONCE into a temporary snapshot (reading it 25 times took minutes)."""
    cur.execute("CREATE TEMP TABLE im_view_check ON COMMIT DROP AS SELECT * FROM public.item_master")
    cur.execute("CREATE INDEX ON im_view_check (fi_record_id)")
    diff = {}
    for col, how in ITEM_COMPARE.items():
        if col == "category":
            a = ("CASE lower(btrim(COALESCE(o.category, ''))) WHEN 'men' THEN 'Men' WHEN 'male' THEN 'Men' WHEN 'm' "
                 "THEN 'Men' WHEN 'women' THEN 'Women' WHEN 'female' THEN 'Women' WHEN 'w' THEN 'Women' WHEN 'f' "
                 "THEN 'Women' WHEN 'unisex' THEN 'Unisex' END")
            b = "v.category"
        elif col == "barcode":
            a = "NULLIF(rtrim(regexp_replace(COALESCE(o.barcode, ''), '\\s', '', 'g'), '.`' || chr(39)), '')"
            a = f"CASE WHEN {a} ~ '^[0-9]{{8,14}}$' THEN {a} END"
            b = "v.barcode"
        elif col == "image_urls":
            a = ("(SELECT string_agg(btrim(x), E'\\n') FROM regexp_split_to_table(COALESCE(o.image_urls, ''), '\\n') x "
                 "WHERE btrim(x) ILIKE 'http%')")
            b = "v.image_urls"
        else:
            a, b = how.format("o"), how.format("v")
        cur.execute(f"""SELECT count(*), (array_agg(o.sku || ': ' || COALESCE(({a})::text, '(empty)') || ' -> '
                                              || COALESCE(({b})::text, '(empty)') ORDER BY o.sku))[1:3]
                          FROM public.item_master_old o JOIN im_view_check v USING (fi_record_id)
                         WHERE ({a}) IS DISTINCT FROM ({b})""")
        n, ex = cur.fetchone()
        if n:
            diff[col] = {"products": n, "examples": [e[:160] for e in ex or []]}
    cur.execute("SELECT count(*) FROM public.item_master_old")
    old_n = cur.fetchone()[0]
    cur.execute("SELECT count(*) FROM im_view_check")
    new_n = cur.fetchone()[0]
    cur.execute("""SELECT o.fi_record_id || ' ' || COALESCE(o.sku, '(no SKU)') || ' ' || COALESCE(o.product_name, '')
                     FROM public.item_master_old o
                    WHERE NOT EXISTS (SELECT 1 FROM im_view_check v WHERE v.fi_record_id = o.fi_record_id)
                    ORDER BY o.sku NULLS FIRST""")
    left = [r[0][:150] for r in cur.fetchall()]
    report["check_old_vs_new"] = {
        "products_in_old_table": old_n, "products_shown_from_new_tables": new_n,
        "left_out_stay_only_in_backup": left,
        "differences_by_column": diff or "none",
        "expected_differences": "sku: temporary SKUs (SKU-2 ...); brand: empty brand taken from the SKU prefix; "
                                "perfume_name / product_name: empty ones filled (the new tables need a name); "
                                "category: Female -> Women, Male -> Men ...; barcode: invalid ones empty; "
                                "image_urls: only real links (http...) - Airtable record ids are not pictures"}


def check_item_master_writes(cur, report):
    """Every kind of write the website does, tried on the view and then undone (SAVEPOINT)."""
    out = {}
    cur.execute("SAVEPOINT write_check")
    try:
        cur.execute("""SELECT fi_record_id, sku, brand, uae_price, stock_qty FROM public.item_master
                        WHERE uae_price IS NOT NULL AND sku NOT LIKE '%%-_' ORDER BY sku LIMIT 1""")
        fid, sku, brand, price, qty = cur.fetchone()
        cur.execute("""UPDATE public.item_master SET uae_price = uae_price + 1, stock_qty = COALESCE(stock_qty, 0) + 1,
                              edited_fields = COALESCE(edited_fields, '{}'::jsonb) || '{"uae_price": "check"}'
                        WHERE fi_record_id = %s""", (fid,))
        cur.execute("SELECT uae_price, stock_qty, edited_fields ? 'uae_price' FROM public.item_master "
                    "WHERE fi_record_id = %s", (fid,))
        p2, q2, ed = cur.fetchone()
        out["update_price_stock"] = "ok" if (p2 == price + 1 and q2 == (qty or 0) + 1 and ed) else \
            f"WRONG: {price}->{p2}, {qty}->{q2}, edited {ed}"
        cur.execute("SELECT 1 FROM public.item_master WHERE fi_record_id = %s FOR UPDATE", (fid,))
        out["lock_for_update"] = "ok"
        cur.execute("""INSERT INTO public.item_master (fi_record_id, source, loaded_at, sku, brand, perfume_name, size,
                                                       type, category, product_type, barcode, product_name)
                       VALUES ('newWRITECHECK', 'website', NOW(), 'ZZCHECK0001', %s, 'Check', '100 ml', 'EDP',
                               'Female', 'Perfume', NULL, 'Check product')""", (brand,))
        cur.execute("SELECT sku, category, size FROM public.item_master WHERE fi_record_id = 'newWRITECHECK'")
        out["create_new_item"] = "ok" if cur.fetchone() == ("ZZCHECK0001", "Women", "100 ml") else "WRONG"
        cur.execute("DELETE FROM public.item_master WHERE fi_record_id = 'newWRITECHECK' RETURNING sku")
        cur.fetchone()
        cur.execute("SELECT count(*) FROM public.item_master WHERE fi_record_id = 'newWRITECHECK'")
        out["delete"] = "ok" if cur.fetchone()[0] == 0 else "WRONG"
        cur.execute("SAVEPOINT bad_barcode")
        try:
            cur.execute("UPDATE public.item_master SET barcode = '12AB' WHERE fi_record_id = %s", (fid,))
            out["bad_barcode_refused"] = "WRONG: was saved"
        except psycopg2.Error:
            out["bad_barcode_refused"] = "ok"
        cur.execute("ROLLBACK TO SAVEPOINT bad_barcode")
    finally:
        cur.execute("ROLLBACK TO SAVEPOINT write_check")     # the checks are never kept
    report["write_check"] = out


def move_item_master(cur, report):
    if item_master_moved(cur):
        raise RuntimeError("Item Master has already moved to the new tables")
    cur.execute("SET LOCAL TIME ZONE 'UTC'")
    cur.execute("SELECT legacy_id, sku FROM core.products WHERE legacy_id IS NOT NULL")
    keep = dict(cur.fetchall())
    im, skipped = read_item_master(cur)
    brand_ids, by_prefix = copy_brands(cur, report, im)
    product_ids = copy_products(cur, report, im, skipped, brand_ids, by_prefix, keep=keep)
    # prices / stock copied fresh: rows of products whose price or stock is now empty are removed too
    cur.execute("DELETE FROM core.product_listings WHERE channel_code LIKE 'web\\_%%'")
    cur.execute("DELETE FROM core.stock_levels WHERE location_code = 'shopify'")
    copy_listings_and_stock(cur, report, im, product_ids)
    copy_images(cur, report, im, product_ids)
    # 2026-12-04 (owner: "dont move those 44 products new db"): products deleted from Item Master AFTER the last copy
    # (e.g. PNH1043, EXN1043) must not come back. product_ids holds EVERY product already in the new tables, so it
    # never marked anything; compare with the rows in Item Master NOW instead.
    in_item_master_now = [r["fi_record_id"] for r in im if r.get("fi_record_id")]
    cur.execute("""UPDATE core.products SET status = 'deleted', deleted_at = now(), deleted_by = 'Item Master move'
                    WHERE status <> 'deleted' AND legacy_id IS NOT NULL AND NOT (legacy_id = ANY(%s))
                    RETURNING sku""",
                (in_item_master_now,))
    gone = [r[0] for r in cur.fetchall()]
    report["products_marked_deleted_not_in_item_master_now"] = len(gone)
    report["products_marked_deleted_list"] = gone
    # the switch: old table kept as backup, the view takes its name
    cur.execute("ALTER TABLE public.item_master RENAME TO item_master_old")
    cur.execute(ITEM_MASTER_VIEW_SQL)
    cur.execute(ITEM_MASTER_TRIGGER_SQL)
    compare_item_master(cur, report)
    check_item_master_writes(cur, report)
    report["switch"] = ("item_master is now a view on the new tables; the old table is item_master_old (backup, "
                        "not changed any more); /item-master/load (Airtable) is off")
    log(f"[NEWDB-ITEMS] Item Master moved: {report['check_old_vs_new']['products_shown_from_new_tables']} products")


# ============================================================ SECTION 3j: step 6c - old photo extractor data -> extractor.*
# (2026-12-10, user: "same app ... but i want also to bring all the datas saved in perfume extractor";
#  "Find them in Cloudinary" for photos the old app never kept a link of)
# The old app (own database, Render env EXTRACTOR_OLD_DATABASE_URL, READ ONLY) had 3 tables with no links between them:
#   recorded_items  what the AI read; all items of one photo have the SAME created_at -> one batch per (shop, time)
#   master_table    saved items; all items of one Save have the same updated_at + the photo link
#   corrections     logged 1-16 seconds BEFORE the items of the same Save (same shop), linked by "brand name" text
# How they are put back together:
#   photo of a batch  the Cloudinary link holds its upload time (/v1788328984/ = seconds since 1970): the photo uploaded
#                     closest to the AI read (up to 2 minutes later) is that batch's photo. Photos never saved in the
#                     old app are looked up in the Cloudinary folder 'perfume_extractor' (read only); none found = ''.
#   saved item        the AI-read item of that photo with the same brand + name (or the brand + name before the
#                     correction). Saved twice (the old app made a 2nd row) = a copy of the item (raw '_copy_of').
#   correction        the item saved right after it with the same "brand name"; if nothing was saved: the item of
#                     the shop's last photo before it.
# Old ids / SKU are kept in raw under keys starting with '_' (_old_recorded_id, _old_master_id, _old_sku ...).
# Copy ONCE: refused when extractor.batches already has rows.
OLD_EXTRACTOR_FIELDS = ["brand", "name", "size", "concentration", "gender", "condition"]
# Item Master choices + synonyms the extractor needs (design: "Edp" and "Eau de Parfum" are saved as EDP)
EXTRACTOR_OPTIONS = [("condition", "Sealed", []), ("condition", "Tester", []), ("condition", "Used", []),
                     ("condition", "Unknown", []),
                     ("type", "EDP", ["Eau de Parfum"]), ("type", "EDT", ["Eau de Toilette"]),
                     ("type", "EDC", ["Eau de Cologne"]), ("type", "Extrait De Parfum", ["Parfum Extrait"])]


def seed_extractor_options(cur, report):
    added = []
    for field, value, synonyms in EXTRACTOR_OPTIONS:
        cur.execute("SELECT value, synonyms FROM core.option_values WHERE field = %s AND lower(value) = lower(%s)",
                    (field, value))
        row = cur.fetchone()
        if not row:
            cur.execute("""INSERT INTO core.option_values (field, value, synonyms, added_by, sort_order)
                           VALUES (%s, %s, %s, 'photo extractor', 900)""", (field, value, synonyms))
            added.append(f"{field}: {value}" + (f" (= {', '.join(synonyms)})" if synonyms else ""))
            continue
        new = [s for s in synonyms if s.lower() not in [x.lower() for x in (row[1] or [])]]
        if new:
            cur.execute("""UPDATE core.option_values SET synonyms = synonyms || %s::text[]
                           WHERE field = %s AND value = %s""", (new, field, row[0]))
            added.append(f"{field}: {row[0]} = {', '.join(new)}")
    report["choices_added"] = added


def read_old_extractor(report):
    url = os.environ.get("EXTRACTOR_OLD_DATABASE_URL")
    if not url:
        raise RuntimeError("Render env EXTRACTOR_OLD_DATABASE_URL is not set (the old extractor's DATABASE_URL)")
    old = psycopg2.connect(url.replace("postgres://", "postgresql://", 1), sslmode="prefer", connect_timeout=15)
    try:
        old.set_session(readonly=True)                       # the old app's data is only read, never changed
        cur = old.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        out = {}
        for t, order in (("recorded_items", "created_at, id"), ("master_table", "updated_at, id"),
                         ("corrections", "created_at, id")):
            cur.execute(f"SELECT * FROM {t} ORDER BY {order}")
            out[t] = [dict(r) for r in cur.fetchall()]
    finally:
        old.close()
    report["old_rows"] = {t: len(v) for t, v in out.items()}
    return out


def _upload_time(url):
    m = re.search(r"/v(\d{9,11})/", url or "")
    return datetime.fromtimestamp(int(m.group(1)), timezone.utc) if m else None


def _ctx(brand, name):
    return f"{(brand or '').strip()} {(name or '').strip()}".strip().lower()


def copy_extractor(cur, report):
    import extractor
    cur.execute("SELECT count(*) FROM extractor.batches")
    if cur.fetchone()[0]:
        raise RuntimeError("extractor.batches already has rows - the old extractor data was copied before")
    old = read_old_extractor(report)
    seed_extractor_options(cur, report)
    opts = extractor.Options(cur)
    utc = lambda t: t if t is None or t.tzinfo else t.replace(tzinfo=timezone.utc)

    # --- photo groups (one AI read = one batch) and saves
    rec_groups = {}
    for r in old["recorded_items"]:
        rec_groups.setdefault((r["shop_name"], utc(r["created_at"])), []).append(r)
    saves = {}
    for r in old["master_table"]:
        saves.setdefault((r["shop_name"], r["image_url"], utc(r["updated_at"])), []).append(r)
    master_urls = {}
    for (shop, url, _), _rows in saves.items():
        if url and url not in master_urls:
            master_urls[url] = (shop, _upload_time(url))

    # --- which photo belongs to which AI read: closest upload 0-120 s after it (5 s before allowed), one-to-one
    def assign(candidates, groups, taken_groups, taken_urls, out, how):
        pairs = []
        for gkey in groups:
            if gkey in taken_groups:
                continue
            shop, t = gkey
            for url, (cshop, ut) in candidates.items():
                if url in taken_urls or ut is None or (cshop is not None and cshop != shop):
                    continue
                d = (ut - t).total_seconds()
                if -5 <= d <= 120:
                    pairs.append((abs(d), gkey, url))
        for _, gkey, url in sorted(pairs, key=lambda p: p[0]):
            if gkey not in taken_groups and url not in taken_urls:
                out[gkey] = (url, how)
                taken_groups.add(gkey)
                taken_urls.add(url)

    photo_of, taken_g, taken_u = {}, set(), set()
    assign(master_urls, rec_groups, taken_g, taken_u, photo_of, "saved link")
    cloud = extractor.list_cloudinary_photos()
    report["cloudinary_photos_listed"] = "Cloudinary is not set up on Render - not looked up" if cloud is None else len(cloud)
    if cloud:
        assign({u: (None, t) for u, t in cloud if u not in master_urls}, rec_groups, taken_g, taken_u, photo_of,
               "found in Cloudinary")

    # --- batches + AI-read items
    batch_of_url, batch_items, batches_by_shop = {}, {}, {}
    stats = {"batches": 0, "photo_from_saved_link": 0, "photo_found_in_cloudinary": 0, "photo_not_found": 0}
    for gkey in sorted(rec_groups, key=lambda k: k[1]):
        shop, t = gkey
        url, how = photo_of.get(gkey, ("", None))
        stats["photo_from_saved_link" if how == "saved link" else
              "photo_found_in_cloudinary" if how else "photo_not_found"] += 1
        items = [dict({f: r.get(f) for f in OLD_EXTRACTOR_FIELDS}, _old_recorded_id=r["id"]) for r in rec_groups[gkey]]
        bid, ids = extractor.save_batch(cur, shop, url, items, None, opts, uploaded_at=t)
        cur.execute("UPDATE extractor.batches SET ai_model = NULL WHERE id = %s", (bid,))   # model not known
        stats["batches"] += 1
        batch_items[bid] = [{"id": i, "raw": it, "saved": False} for i, it in zip(ids, items)]
        batches_by_shop.setdefault(extractor.shop_key(shop), []).append((t, bid))
        if url:
            batch_of_url[url] = bid
    # a saved photo with no AI read at all -> its own batch
    for url, (shop, ut) in master_urls.items():
        if url not in batch_of_url:
            first_save = min(k[2] for k in saves if k[1] == url)
            bid, _ = extractor.save_batch(cur, shop, url, [], None, opts, uploaded_at=ut or first_save)
            cur.execute("UPDATE extractor.batches SET ai_model = NULL WHERE id = %s", (bid,))
            batch_of_url[url], batch_items[bid] = bid, []
            batches_by_shop.setdefault(extractor.shop_key(shop), []).append((ut or first_save, bid))
            stats["batches"] += 1
            stats["batches_from_saved_photo_only"] = stats.get("batches_from_saved_photo_only", 0) + 1

    # corrections grouped per Save moment
    corr_groups = {}
    for c in old["corrections"]:
        corr_groups.setdefault((c["shop_name"], utc(c["created_at"])), []).append(c)

    def corr_group_before(shop, saved_at):
        best = None
        for (cshop, ct), rows in corr_groups.items():
            d = (saved_at - ct).total_seconds()
            if cshop == shop and 0 <= d <= 300 and (best is None or d < best[0]):
                best = (d, rows)
        return best[1] if best else []

    # --- saved items (old master_table)
    pairing = {"same_brand_name": 0, "brand_name_before_correction": 0, "copy_saved_again": 0, "no_ai_row": 0}
    sku_found = sku_not_found = 0
    sku_missing = []
    saved_in = {}                          # save key -> [(item id, context)]
    cur2 = cur.connection.cursor()
    for skey in sorted(saves, key=lambda k: k[2]):
        shop, url, saved_at = skey
        bid = batch_of_url.get(url)
        before = corr_group_before(shop, saved_at)
        for m in saves[skey]:
            ctx = _ctx(m["brand"], m["name"])
            orig = {"brand": m["brand"], "name": m["name"]}
            for c in before:                                     # brand / name as the AI read them
                if (c["item_context"] or "").strip().lower() == ctx and c["field_name"] in orig:
                    orig[c["field_name"]] = c["original_value"]
            cands = batch_items.get(bid, [])
            hit, how = None, None
            for want, label in ((ctx, "same_brand_name"), (_ctx(orig["brand"], orig["name"]), "brand_name_before_correction")):
                same = [x for x in cands if _ctx(x["raw"].get("brand"), x["raw"].get("name")) == want]
                if same:
                    hit = next((x for x in same if not x["saved"]), None) or dict(same[0], copy=True)
                    how = label
                    break
            if hit and not hit.get("copy"):
                item_id = hit["id"]
                hit["saved"] = True
                pairing[how] += 1
            else:
                if hit:                                          # saved again in the old app -> a copy of the item
                    raw = dict(hit["raw"], _copy_of=hit["id"])
                    pairing["copy_saved_again"] += 1
                else:
                    raw = dict({f: m.get(f) for f in OLD_EXTRACTOR_FIELDS}, _no_ai_row=True)
                    pairing["no_ai_row"] += 1
                if bid is None:
                    bid, _ = extractor.save_batch(cur, shop, url or "", [], None, opts, uploaded_at=saved_at)
                    batch_of_url[url], batch_items[bid] = bid, []
                item_id = extractor.insert_item(cur, bid, raw, extractor.clean_fields(cur, opts, raw))
                batch_items[bid].append({"id": item_id, "raw": raw, "saved": True})
            f = extractor.clean_fields(cur, opts, m)
            pid, status = None, "new"
            if m.get("sku"):
                cur2.execute("SELECT id FROM core.products WHERE upper(sku) = upper(%s)", (m["sku"],))
                row = cur2.fetchone()
                if row:
                    pid, status = row[0], "in_catalog"
                    sku_found += 1
                else:
                    status = "unchecked"
                    sku_not_found += 1
                    sku_missing.append(m["sku"])
            cur.execute("""UPDATE extractor.items SET brand_text = %s, brand_id = %s, name = %s, size_label = %s,
                                  size_ml = %s, concentration = %s, gender = %s, condition = %s,
                                  matched_product_id = %s, match_status = %s, saved = TRUE, saved_at = %s,
                                  raw = raw || %s
                            WHERE id = %s""",
                        (f["brand_text"], f["brand_id"], f["name"], f["size_label"], f["size_ml"], f["concentration"],
                         f["gender"], f["condition"], pid, status, saved_at,
                         psycopg2.extras.Json({k: v for k, v in (("_old_master_id", m["id"]), ("_old_sku", m.get("sku")),
                                                                 ("_old_product_name", m.get("product_name"))) if v}),
                         item_id))
            cur.execute("UPDATE extractor.batches SET status = 'reviewed' WHERE id = %s", (bid,))
            saved_in.setdefault(skey, []).append((item_id, ctx))

    # --- corrections
    links = {"item_saved_right_after": 0, "ai_item_same_brand_name": 0, "ai_item_brand_name_before_correction": 0,
             "ai_item_name_in_text": 0, "first_item_of_that_photo (guess)": 0, "not_copied_no_photo": 0}
    for (shop, ct), rows in sorted(corr_groups.items(), key=lambda kv: kv[0][1]):
        after = [(k[2] - ct).total_seconds() for k in saves if k[0] == shop and 0 <= (k[2] - ct).total_seconds() <= 300]
        skey = None
        if after:
            d = min(after)
            skey = next(k for k in saves if k[0] == shop and (k[2] - ct).total_seconds() == d)
        prior = sorted([x for x in batches_by_shop.get(extractor.shop_key(shop), []) if x[0] <= ct], reverse=True)
        bid = (batch_of_url.get(skey[1]) if skey else None) or (prior[0][1] if prior else None)
        for c in rows:
            ctx = (c["item_context"] or "").strip().lower()
            item_id = next((i for i, x in saved_in.get(skey, []) if x == ctx), None) if skey else None
            how = "item_saved_right_after" if item_id else None
            cands = [x for x in batch_items.get(bid, []) if not x["raw"].get("_copy_of")]
            if not item_id and cands:
                # "brand name" with the corrected words put back to what the AI read
                before_fix = ctx
                for c2 in rows:
                    if ((c2["item_context"] or "").strip().lower() == ctx and c2["field_name"] in ("brand", "name")
                            and c2["corrected_value"]):
                        before_fix = before_fix.replace(c2["corrected_value"].strip().lower(),
                                                        (c2["original_value"] or "").strip().lower())
                before_fix = " ".join(before_fix.split())
                raw_ctx = lambda x: _ctx(x["raw"].get("brand"), x["raw"].get("name"))
                for test, label in (
                        (lambda x: raw_ctx(x) == ctx, "ai_item_same_brand_name"),
                        (lambda x: before_fix != ctx and raw_ctx(x) == before_fix,
                         "ai_item_brand_name_before_correction"),
                        (lambda x: (x["raw"].get("name") or "").strip() != ""
                         and (x["raw"].get("name") or "").strip().lower() in ctx, "ai_item_name_in_text")):
                    found = next((x for x in cands if test(x)), None)
                    if found:
                        item_id, how = found["id"], label
                        break
                if not item_id:
                    item_id, how = cands[0]["id"], "first_item_of_that_photo (guess)"
            if not item_id:
                links["not_copied_no_photo"] += 1
                continue
            links[how] += 1
            cur.execute("""INSERT INTO extractor.corrections (item_id, field, original_value, corrected_value,
                                                              corrected_at) VALUES (%s, %s, %s, %s, %s)""",
                        (item_id, c["field_name"], c["original_value"], c["corrected_value"], ct))

    cur.execute("""SELECT (SELECT count(*) FROM extractor.batches), (SELECT count(*) FROM extractor.items),
                          (SELECT count(*) FROM extractor.items WHERE saved),
                          (SELECT count(*) FROM extractor.corrections),
                          (SELECT count(*) FROM competitor.shops WHERE kind = 'physical')""")
    b, i, s, c, shops = cur.fetchone()
    cur.execute("SELECT name FROM competitor.shops WHERE kind = 'physical' ORDER BY name")
    report.update({
        "photos": stats, "saved_items_paired_with_ai_item": pairing,
        "saved_items_sku": {"found_in_item_master": sku_found, "not_in_item_master": sku_not_found,
                            "not_found_skus": sorted(set(sku_missing))},
        "corrections_linked": links,
        "new_tables": {"extractor.batches": b, "extractor.items": i, "items_saved": s,
                       "extractor.corrections": c, "physical_shops": shops},
        "physical_shops": [r[0] for r in cur.fetchall()],
    })
    log(f"[NEWDB-EXTRACTOR] {b} photos, {i} items ({s} saved), {c} corrections, {shops} physical shops")


# ============================================================ SECTION 3k: role management - logins -> ops.users
# (2026-12-11, user: "add role management in test site"; chosen: "Move to design table" + User role "Same as today")
# 1. every login of app_users -> ops.users (same username, password, active / locked state; main admin = Main admin,
#    admin = Admin, user = User). Logins only in ops.users from an old copy are disabled (they were not in use).
# 2. role ticks: Main admin + Admin = everything, User = what users could do before (see competitor table +
#    Update price), Viewer = as the design (read only). Changed later on Settings -> Role management (roles.py).
# 3. app_users is renamed app_users_old (backup) -> from now on the login page and User management use ops.users
#    (auth.py logins_moved()). Refused when that was done already.
def move_logins(cur, report):
    import auth
    if not exists(cur, "public.app_users"):
        raise RuntimeError("logins were moved already (app_users is gone) - nothing to do")
    if exists(cur, "public.app_users_old"):
        raise RuntimeError("app_users_old already exists - remove or rename it first")
    for t in ("ops.users", "ops.roles", "ops.permissions", "ops.role_permissions"):
        if not exists(cur, t):
            raise RuntimeError(f"{t} is missing - run /newdb/run (steps 1 + 2) first")
    copy_users(cur, report)                                   # SECTION 3: same copy as step 2, fresh
    cur.execute("""UPDATE ops.users SET active = FALSE
                    WHERE active AND username NOT IN (SELECT lower(username) FROM public.app_users)
                RETURNING username""")
    report["users_only_in_old_copy_disabled"] = [r[0] for r in cur.fetchall()]
    auth._ensure_split(cur)               # 2026-12-19: Create / Edit / Delete / View permissions (auth.SPLIT_PERMISSIONS)
    cur.execute("SELECT code FROM ops.permissions")
    have = {r[0] for r in cur.fetchall()}
    missing = [c for c in auth.ALL_PERMISSIONS if c not in have]
    if missing:
        raise RuntimeError(f"ops.permissions is missing {missing} - run /newdb/run first")
    # 2026-12-14 (user: "instead of main admin change to super admin"): role main_admin is shown as "Super admin"
    cur.execute("UPDATE ops.roles SET name = 'Super admin' WHERE code = 'main_admin'")
    ticks = {"main_admin": sorted(have), "admin": sorted(have), "user": sorted(auth.USER_TODAY)}
    for role, perms in ticks.items():
        cur.execute("DELETE FROM ops.role_permissions WHERE role_code = %s", (role,))
        psycopg2.extras.execute_values(cur, "INSERT INTO ops.role_permissions (role_code, permission_code) VALUES %s",
                                       [(role, p) for p in perms])
    cur.execute("""SELECT r.code, ARRAY(SELECT permission_code FROM ops.role_permissions p WHERE p.role_code = r.code
                                        ORDER BY 1) FROM ops.roles r ORDER BY 1""")
    report["role_ticks"] = {c: list(p) for c, p in cur.fetchall()}
    # check: every old login is in ops.users with the same password, active state and role
    cur.execute("""SELECT o.username, o.role, o.active, u.role_code, u.active AS new_active,
                          (u.password_hash = o.password_hash) AS same_pw
                     FROM public.app_users o LEFT JOIN ops.users u ON u.username = lower(o.username)
                    ORDER BY 1""")
    check, bad = [], []
    for name, old_role, act, new_role, new_act, same_pw in cur.fetchall():
        check.append(f"{name}: {old_role} -> {new_role}{'' if act else ' (disabled)'}")
        want = "main_admin" if key(name) == MAIN_ADMIN else ("admin" if old_role == "admin" else "user")
        if new_role != want or not same_pw or bool(act) != bool(new_act):
            bad.append(name)
    report["logins"] = check
    if bad:
        raise RuntimeError(f"logins not copied correctly: {bad}")
    cur.execute("ALTER TABLE public.app_users RENAME TO app_users_old")
    report["old_table"] = "app_users renamed app_users_old (backup) - the website now logs in with ops.users"


# ============================================================ SECTION 4: counts
V2_TABLES = ["ops.users", "ops.settings", "ops.run_state", "core.brands", "core.option_values", "core.products",
             "core.product_listings", "core.stock_levels", "core.cost_history", "competitor.shops",
             "competitor.listings", "competitor.matches", "pricing.product_rules", "sales.bundles",
             "sales.bundle_items", "core.product_images", "extractor.batches", "extractor.items",
             "extractor.corrections", "crm.customers", "crm.customer_identities", "sales.orders",
             "sales.order_lines", "sales.order_charges", "crm.leads", "crm.lead_products"]


def counts(cur):
    out = {}
    for t in V2_TABLES:
        if exists(cur, t):
            cur.execute(f"SELECT count(*) FROM {t}")
            out[t] = cur.fetchone()[0]
        else:
            out[t] = "not created yet"
    return out


# ============================================================ SECTION 5: the job (background thread)
JOB_NAMES = {"all": "steps 1 + 2", "cost": "Airtable cost -> core.cost_history",
             "shops": "step 3: shop lists -> competitor.listings",
             "matches": "step 4: links -> competitor.matches",
             "compare": "step 5: old vs new suggested price",
             "bundles": "step 6: bundles -> sales.bundles",
             "items": "step 6: Item Master -> core tables",
             "extractor": "step 6c: old photo extractor data -> extractor tables",
             "users": "role management: logins -> ops.users",
             "orders": "CRM step 1: Airtable orders + customers -> sales.orders / crm.customers",
             "leads": "CRM step 3: Airtable Lead table + customers -> crm.leads / crm.customers"}


def job(save, kind="all", shops=None):
    started = time.time()
    report = {"job": JOB_NAMES[kind],
              "mode": "RUN (saved)" if save else "TEST (nothing saved)", "database": db_name(),
              "started_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    status.clear()
    status.update(state="running", report=report)
    conn = None
    try:
        # Airtable is read BEFORE the database transaction opens (reading 9,600 records takes about a minute)
        airtable = (read_airtable_costs(report) if kind == "cost" else
                    read_airtable_orders(report) if kind == "orders" else
                    read_airtable_leads(report) if kind == "leads" else None)
        conn = psycopg2.connect(os.environ["FF_DATABASE_URL"], sslmode="require")
        cur = conn.cursor()
        # one run at a time across ALL website processes (the threading lock only covers one process)
        cur.execute("SELECT pg_try_advisory_xact_lock(hashtext('newdb_job'))")
        if not cur.fetchone()[0]:
            raise RuntimeError("another /newdb run is still going - wait for it to finish")
        if kind == "cost":
            copy_costs(cur, report, airtable)
        elif kind == "shops":
            copy_shop_lists(cur, report, shops)
        elif kind == "matches":
            copy_matches(cur, report, shops)
        elif kind == "compare":
            compare_prices(cur, report, ignore_age=bool(shops))
        elif kind == "bundles":
            copy_bundles(cur, report)
        elif kind == "items":
            move_item_master(cur, report)
        elif kind == "extractor":
            copy_extractor(cur, report)
        elif kind == "users":
            move_logins(cur, report)
        elif kind == "orders":
            copy_orders(cur, report, airtable, save)
        elif kind == "leads":
            copy_leads(cur, report, airtable)
        else:
            apply_migrations(cur, report)            # step 1 and step 2 in ONE transaction:
            copy_reference_data(cur, report)         # any error -> nothing at all is saved
        report["new_table_counts"] = counts(cur)
        if save:
            conn.commit()
            report["result"] = "SAVED"
        else:
            conn.rollback()
            again = {"all": "/newdb/run", "cost": "/newdb-cost/run", "shops": "/newdb-shops/run",
                     "matches": "/newdb-matches/run", "compare": None,
                     "bundles": "/newdb-bundles/run", "items": "/newdb-items/run",
                     "extractor": "/newdb-extractor/run", "users": "/newdb-users/run",
                     "orders": "/newdb-orders/run", "leads": "/newdb-leads/run"}[kind]
            report["result"] = (f"TEST OK - everything undone, nothing saved. Open {again} to save." if again
                                else "DONE - comparison only, nothing changed")
        status["state"] = "done"
    except Exception as ex:
        if conn:
            conn.rollback()
        report["result"] = "ERROR - nothing saved"
        report["error"] = str(ex).strip()[:1500]
        status["state"] = "error"
        log(f"[NEWDB] ERROR: {ex}")
    finally:
        if conn:
            conn.close()
        report["seconds"] = round(time.time() - started, 1)
        log(f"[NEWDB] {report['result']} in {report['seconds']} s")
        save_report(report)
        lock.release()


# 2026-11-26: the website runs in several processes; each had its own `status`, so /newdb/status could show an
# old "running". The finished report is now saved in table public.newdb_reports -> every process shows the same.
def save_report(report):
    try:
        c = psycopg2.connect(os.environ["FF_DATABASE_URL"], sslmode="require")
        cur = c.cursor()
        cur.execute("""CREATE TABLE IF NOT EXISTS public.newdb_reports (
                           id SERIAL PRIMARY KEY, finished_at TIMESTAMPTZ NOT NULL DEFAULT now(), report JSONB)""")
        cur.execute("INSERT INTO public.newdb_reports (report) VALUES (%s)", (psycopg2.extras.Json(report, dumps=lambda o: json.dumps(o, default=str)),))
        c.commit()
        c.close()
    except Exception as ex:
        log(f"[NEWDB] could not save the report: {ex}")


def start(save, kind="all", shops=None):
    if not secret_ok():
        return jsonify({"ok": False, "error": "wrong secret"}), 403
    if production_locked():
        log("[NEWDB] Refused: production database and NEWDB_PRODUCTION is not on")
        return jsonify({"ok": False, "error": f"refused: {PRODUCTION_DB} is the production database and the new "
                                              "tables are switched off (Render -> Environment NEWDB_PRODUCTION=on "
                                              "switches them on)."}), 403
    if not lock.acquire(blocking=False):
        return jsonify({"ok": False, "error": "already running - see /newdb/status"}), 409
    threading.Thread(target=job, args=(save, kind, shops), daemon=True, name="newdb").start()
    return jsonify({"ok": True, "started": "run (saves)" if save else "test (saves nothing)",
                    "see": "/newdb/status?secret=..."})


@newdb_bp.route("/newdb/test")
def newdb_test():
    """Steps 1 + 2 completely, then everything undone."""
    return start(save=False)


@newdb_bp.route("/newdb/run")
def newdb_run():
    """Steps 1 + 2, saved."""
    return start(save=True)


@newdb_bp.route("/newdb-cost/test")
def newdb_cost_test():
    """Airtable Cost -> core.cost_history, then undone (nothing saved)."""
    return start(save=False, kind="cost")


@newdb_bp.route("/newdb-cost/run")
def newdb_cost_run():
    """Airtable Cost -> core.cost_history, saved."""
    return start(save=True, kind="cost")


def wanted_shops():
    """?shops=am,mh -> ['am', 'mh'];  ?shops=all or nothing -> None (= every shop)."""
    v = (request.args.get("shops") or "").strip().lower()
    return None if v in ("", "all") else [x.strip() for x in v.split(",") if x.strip()]


@newdb_bp.route("/newdb-shops/test")
def newdb_shops_test():
    """Shop lists -> competitor.listings, then undone (nothing saved). ?shops=am,mh (default: all shops)."""
    return start(save=False, kind="shops", shops=wanted_shops())


@newdb_bp.route("/newdb-shops/run")
def newdb_shops_run():
    """Shop lists -> competitor.listings, saved. ?shops=am,mh (default: all shops)."""
    return start(save=True, kind="shops", shops=wanted_shops())


@newdb_bp.route("/newdb-matches/test")
def newdb_matches_test():
    """Step 4: competitor_table links -> competitor.matches / match_suggestions, then undone. ?shops=am,vp"""
    return start(save=False, kind="matches", shops=wanted_shops())


@newdb_bp.route("/newdb-matches/run")
def newdb_matches_run():
    """Step 4, saved. ?shops=am,vp (default: all shops)."""
    return start(save=True, kind="matches", shops=wanted_shops())


@newdb_bp.route("/newdb-compare/run")
def newdb_compare_run():
    """Step 5 check: old suggested price vs new, for every product. Reads only - nothing is ever changed."""
    # &ignore_age=1: as if every shop's prices were fresh (test site prices are weeks old) - undone at the end
    return start(save=False, kind="compare", shops=request.args.get("ignore_age") == "1" or None)


@newdb_bp.route("/newdb-bundles/test")
def newdb_bundles_test():
    """Step 6: old bundles -> sales.bundles + sales.bundle_items, then undone (nothing saved)."""
    return start(save=False, kind="bundles")


@newdb_bp.route("/newdb-bundles/run")
def newdb_bundles_run():
    """Step 6, saved (once). After this the Bundles page reads and saves the new tables (bundle.py)."""
    return start(save=True, kind="bundles")


@newdb_bp.route("/newdb-items/test")
def newdb_items_test():
    """Step 6: Item Master -> core tables + switch to the view, checked, then undone (nothing saved)."""
    return start(save=False, kind="items")


@newdb_bp.route("/newdb-items/run")
def newdb_items_run():
    """Step 6, saved: from now on Item Master (and every page reading it) uses the new tables."""
    return start(save=True, kind="items")


@newdb_bp.route("/newdb-extractor/test")
def newdb_extractor_test():
    """Step 6c: old photo extractor data -> extractor.batches / items / corrections, then undone (nothing saved)."""
    return start(save=False, kind="extractor")


@newdb_bp.route("/newdb-extractor/run")
def newdb_extractor_run():
    """Step 6c, saved (once). The old extractor's database is only read."""
    return start(save=True, kind="extractor")


@newdb_bp.route("/newdb-users/test")
def newdb_users_test():
    """Role management: logins -> ops.users + role ticks + app_users renamed, checked, then undone (nothing saved)."""
    return start(save=False, kind="users")


@newdb_bp.route("/newdb-users/run")
def newdb_users_run():
    """Role management, saved (once): from now on logins are in ops.users and Settings -> Role management works."""
    return start(save=True, kind="users")


@newdb_bp.route("/newdb-sync/run")
def newdb_sync_run():
    """Copy the changed shop-list rows NOW (the same thing the automatic check does every SYNC_MINUTES)."""
    if not secret_ok():
        return jsonify({"ok": False, "error": "wrong secret"}), 403
    try:
        return jsonify({"ok": True, "result": sync_shop_lists_once()})
    except Exception as ex:
        return jsonify({"ok": False, "error": str(ex).strip()[:500]}), 500


@newdb_bp.route("/newdb/status")
def newdb_status():
    if not secret_ok():
        return jsonify({"ok": False, "error": "wrong secret"}), 403
    # 2026-11-26: the LAST report of EACH job is shown separately (a main test after the cost test hid the cost
    # report). Long lists are shortened to counts; add &full=1 to see them.
    full = request.args.get("full") == "1"
    running = status.get("state") == "running"
    out = {"running_now_in_this_process": (status.get("report") or {}).get("job") if running else None}
    try:
        conn = psycopg2.connect(os.environ["FF_DATABASE_URL"], sslmode="require")
        cur = conn.cursor()
        for label, job_name in (("last_whatsapp_messages", JOB_NAMES["leads"]),
                                ("last_orders", JOB_NAMES["orders"]),
                                ("last_logins", JOB_NAMES["users"]),
                                ("last_extractor", JOB_NAMES["extractor"]),
                                ("last_item_master", JOB_NAMES["items"]),
                                ("last_bundles", JOB_NAMES["bundles"]),
                                ("last_compare", JOB_NAMES["compare"]),
                                ("last_matches", JOB_NAMES["matches"]),
                                ("last_shop_lists", JOB_NAMES["shops"]),
                                ("last_cost_import", JOB_NAMES["cost"]),
                                ("last_steps_1_2", JOB_NAMES["all"])):
            row = None
            if exists(cur, "public.newdb_reports"):
                cur.execute("""SELECT finished_at::text, report FROM public.newdb_reports
                               WHERE COALESCE(report->>'job', 'steps 1 + 2') = %s ORDER BY id DESC LIMIT 1""",
                            (job_name,))
                row = cur.fetchone()
            if not row:
                out[label] = "not run yet (or still running)"
                continue
            rep = dict(row[1])
            if not full:
                for k in ("temporary_sku_fix_in_item_master", "not_copied_details", "cost_not_saved_details",
                          "matches_details", "compare_examples"):
                    if isinstance(rep.get(k), list):
                        rep[k] = f"{len(rep[k])} rows (add &full=1 to see them)"
                    elif isinstance(rep.get(k), dict):
                        rep[k] = {a: ({x: len(y) for x, y in b.items()} if isinstance(b, dict) else len(b))
                                  for a, b in rep[k].items()}
            out[label] = {"finished_at": row[0], "result": rep.get("result"), "report": rep}
        if exists(cur, "ops.run_state"):
            cur.execute("SELECT state, updated_at::text FROM ops.run_state WHERE run_code = %s", (SYNC_RUN_CODE,))
            row = cur.fetchone()
            out["automatic_shop_sync"] = ({"every_minutes": SYNC_MINUTES, "last": row[0], "saved_at": row[1]}
                                          if row else f"not run yet (first check about 2 min after start, "
                                                      f"then every {SYNC_MINUTES} min)")
        out["saved_now"] = counts(cur)
        if exists(cur, "public.newdb_migrations"):
            cur.execute("SELECT name, applied_at::text FROM public.newdb_migrations ORDER BY name")
            out["applied_files"] = cur.fetchall()
        conn.close()
    except Exception as ex:
        out["saved_now"] = f"could not read: {ex}"
    return jsonify(out)


# PRODUCTION 2026-12-18 (user: "now move the whole crm to live step by step ... 1)orders"): SECTION 3l + 3m
# copied from the test copy unchanged (only the migration name in the comments: 004 here, 003 on test).
# ============================================================ SECTION 3l: CRM step 1 (orders) - look at Airtable first
# CRM (2026-12-11, user: "orders ... customer ... whatsapp log ... we can do these 3 by 3 steps. after completing
# orders move to next. and take all the datas from airtable"). Before copying anything we need the real Airtable
# field names, so this page only READS Airtable (nothing is written anywhere) and lists, for the Orders / Order
# line items / Customers / Lead tables, every field with its type and 3 example values.
# /newdb-airtable/test?secret=...                     tables whose name has order / customer / lead / whatsapp
# /newdb-airtable/test?secret=...&tables=Orders,Customers   only these tables (exact Airtable names)
AT_FIELD_WORDS = ("order", "customer", "lead", "whatsapp", "line item")
AT_FALLBACK_TABLES = ["Orders", "Order Line items", "Customers", "Lead table"]


def at_get(path, params=None):
    import requests
    token = os.environ.get("AIRTABLE_TOKEN", "")
    if not token:
        raise RuntimeError("AIRTABLE_TOKEN is not set in Render -> Environment, so Airtable cannot be read")
    for _ in range(5):
        r = requests.get("https://api.airtable.com/v0/" + path, headers={"Authorization": f"Bearer {token}"},
                         params=params or {}, timeout=60)
        if r.status_code == 429:                   # too many requests -> wait and try again
            log("[NEWDB] Airtable: too many requests, waiting 30 seconds")
            time.sleep(30)
            continue
        return r
    return r


def short_value(v):
    """Airtable value -> short text for the field list (files show only their file name)."""
    if isinstance(v, list):
        v = [x.get("filename") or x.get("url") if isinstance(x, dict) else x for x in v[:3]]
    elif isinstance(v, dict):
        v = v.get("filename") or v.get("name") or v.get("email") or v
    s = json.dumps(v, ensure_ascii=False, default=str) if not isinstance(v, str) else v
    return s if len(s) <= 80 else s[:77] + "..."


@newdb_bp.route("/newdb-airtable/test")
def newdb_airtable_test():
    if not secret_ok():
        return jsonify({"ok": False, "error": "wrong secret"}), 403
    wanted = [t.strip() for t in (request.args.get("tables") or "").split(",") if t.strip()]
    out = {"note": "READ ONLY: Airtable is only read, nothing is saved"}
    try:
        tables = None
        r = at_get(f"meta/bases/{AT_BASE_ID}/tables")
        if r.ok:                                       # token may read the base's table list
            all_tables = r.json().get("tables", [])
            out["all_tables_in_base"] = [t["name"] for t in all_tables]
            tables = [t for t in all_tables
                      if (t["name"] in wanted if wanted else any(w in t["name"].lower() for w in AT_FIELD_WORDS))]
        else:
            out["table_list"] = (f"the token may not read the table list ({r.status_code}), so fields are taken "
                                 f"from the records. Use &tables=Name1,Name2 for other tables.")
            tables = [{"name": n, "id": n, "fields": None} for n in (wanted or AT_FALLBACK_TABLES)]
        for t in tables:
            rr = at_get(f"{AT_BASE_ID}/{t['id']}", {"pageSize": 100})
            if not rr.ok:
                out[t["name"]] = f"could not read: {rr.status_code} {rr.text[:200]}"
                continue
            recs = [x.get("fields", {}) for x in rr.json().get("records", [])]
            if t.get("fields") is not None:
                names = [(f["name"], f["type"]) for f in t["fields"]]
            else:
                seen = {}
                for f in recs:
                    for n, v in f.items():
                        seen.setdefault(n, type(v).__name__)
                names = sorted(seen.items())
            out[t["name"]] = {
                "fields": {n: {"type": typ, "examples": [short_value(f[n]) for f in recs if f.get(n) not in
                                                         (None, "", [])][:3]} for n, typ in names}}
        return jsonify(out)
    except Exception as ex:
        out["error"] = str(ex).strip()[:500]
        return jsonify(out), 500


# ============================================================ SECTION 3m: CRM step 1 - Airtable orders -> sales.orders
# CRM step 1 (2026-12-11, user: "orders - order number, orderid, channel Order id, shopify order no, orderline items,
# customer, order date, shipping date, order packing slip, payment status, shipping status, payment reference, sales
# channel ... take all the datas from airtable"). Airtable is only READ. Choices made by the user (2026-12-11):
#   - Airtable Customers are copied in the same job (orders point at a customer); the Customers PAGE is step 2
#   - Shopify order no + packing slip: 2 extra columns (db_v2/004_order_extras.sql on production, 003 on the test copy)
#   - packing slips: were copied to Cloudinary; 2026-12-15 (user: "delete the packing slip files and stop copying new
#     ones"): not copied any more, /run deletes the copied files and clears their links (Airtable keeps the originals)
#   - payment reference: first thought not in Airtable; the user's screenshot (2026-12-11) shows Orders field
#     "Payment Reference" -> copied into sales.payments (design place): one row per order that has one,
#     method = payment mode (or 'unknown'), amount = order total, paid at = order date
#   - Payment Status "Cancelled" -> payment 'voided' (shipping status stays 'cancelled')
#   - Sales Channel "Shopify" -> web_uae (all of them)
# Safe to repeat: customers and orders are found again by their Airtable record id and updated, never doubled.
# The lines and Airtable charges of a copied order are replaced by the latest Airtable ones each time.
AT_ORDERS, AT_LINES, AT_CUSTOMERS = "Orders", "Order Line items", "Customers"
CHANNEL_MAP = {"shopify": "web_uae", "website": "web_uae", "trendyol": "trendyol", "amazon": "amazon_ae",
               "amazonae": "amazon_ae", "noon": "noon", "ebay": "ebay", "tiktok": "tiktok_us",
               "tiktokshop": "tiktok_us", "whatsapp": "whatsapp", "store": "store", "walkin": "store",
               "offline": "store", "shop": "store",
               "direct": "store"}                             # 2026-12-11 user: Direct -> "Walk-in / offline"
PAYMENT_MAP = {"pending": "pending", "paid": "paid", "cancelled": "voided", "canceled": "voided", "voided": "voided",
               "refunded": "refunded", "completed": "paid",
               "failed": "voided",                            # 2026-12-11 user: Failed -> "Voided"
               "partiallypaid": "partially_paid", "partiallyrefunded": "partially_refunded"}
SHIPPING_MAP = {"new": "unfulfilled", "unfulfilled": "unfulfilled", "pending": "unfulfilled",
                "processing": "unfulfilled", "packaged": "unfulfilled", "packed": "unfulfilled", "shipped": "fulfilled", "fulfilled": "fulfilled",
                "delivered": "delivered", "returned": "returned", "cancelled": "cancelled", "canceled": "cancelled",
                "partiallyshipped": "partial", "partial": "partial"}
# Customer fields that were empty in the first 100 Airtable records: the first name found is used
CUST_PHONE2 = ["Contact number2", "Contact number 2", "Contact Number", "Contact No", "Mobile 2", "Phone 2"]
CUST_TAGS = ["Tag", "Tags"]
CUST_POINTS = ["Loyalty points", "Loyalty Points", "Points"]
CUST_SHOPIFY_ID = ["Shopify Id", "Shopify ID", "Shopify customer id", "Shopify Customer Id"]
ORDER_PAY_MODE = ["Payment Mode", "Payment mode", "Payment Method", "Payment method"]
ORDER_COURIER = ["Courier", "Courier Name"]
ORDER_TRACKING = ["Tracking number", "Tracking Number", "AWB", "Tracking"]
ORDER_PAY_REF = ["Payment Reference", "Payment reference"]
PAYMENT_BY = "airtable import"                                # created_by of payments copied from Airtable
CHARGE_FIELDS = [("Courier Charge", "courier"), ("Platform Charge", "platform_fee"),
                 ("Cash Withdrawel Charge", "cash_withdrawal"), ("Payment Gateway charge", "payment_gateway"),
                 ("Other Misc Charges like Duty, Tax", "other")]
CHARGE_NOTE = "Airtable Order Line items"


def at_all(table):
    """Every record of one Airtable table: [(record id, created time, {field: value})]. READ only."""
    out, offset = [], None
    while True:
        params = {"pageSize": 100}
        if offset:
            params["offset"] = offset
        r = at_get(f"{AT_BASE_ID}/{table}", params)
        if not r.ok:
            raise RuntimeError(f"Airtable '{table}' read error {r.status_code}: {r.text[:300]}")
        data = r.json()
        out.extend((x["id"], x.get("createdTime"), x.get("fields", {})) for x in data.get("records", []))
        offset = data.get("offset")
        if not offset:
            break
        time.sleep(0.25)
    log(f"[NEWDB-ORDERS] Read {len(out)} '{table}' records from Airtable")
    return out


def read_airtable_orders(report):
    data = {t: at_all(t) for t in (AT_CUSTOMERS, AT_ORDERS, AT_LINES)}
    report["airtable_records_read"] = {t: len(v) for t, v in data.items()}
    return data


def first(v):
    """Airtable link / lookup list -> its first value; other values as they are."""
    if isinstance(v, list):
        return v[0] if v else None
    return v


def pick(f, names):
    for n in names:
        if f.get(n) not in (None, "", []):
            return f[n]
    return None


def plain(v):
    return re.sub(r"[^a-z0-9]", "", str(v or "").lower())


ARABIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")   # QA-3: Arabic / Persian digits


def phone_e164(v, country_code=None):
    """'+971 50 123 4567' / '0501234567' / '501234567' / '00971...' -> '+971501234567'. None when not a number.
    2026-12-11: the customer's Airtable "Country code" (like +92 / 92) completes a local number written without it
    (Pakistan 0314..., Egypt 010...).
    QA FIX QA-2 + QA-3 (2026-12-18, user: "fix QA-3 and QA-2 and qa 4"):
      - an extension at the end ('ext 2', 'extension 12', 'x 5', '#3') is left out; before, its digits were added to
        the number and a wrong number was saved
      - Arabic digits (٠٥٠ / ۰۵۰) are read as 0-9
      - UAE landline 0X XXX XXXX (04 123 4567, 02 ..., 06 ...) -> +9714...; before, it could not be read."""
    s = str(first(v) or "").strip()
    if not s:
        return None
    s = s.translate(ARABIC_DIGITS)
    s = re.sub(r"(?i)\s*(?:ext(?:ension|n)?\.?|x|#)\s*[0-9]{1,6}\s*$", "", s).strip()
    digits = re.sub(r"[^0-9]", "", s)
    code = re.sub(r"\D", "", str(country_code or ""))
    if s.startswith("+"):
        pass
    elif digits.startswith("00"):
        digits = digits[2:]
    elif code and code != "971" and 1 <= len(code) <= 3:
        if not (digits.startswith(code) and len(digits) >= 11):  # not already written with the country code
            digits = code + digits.lstrip("0")
    elif digits.startswith("0") and len(digits) == 10:          # UAE mobile 05x xxx xxxx
        digits = "971" + digits[1:]
    elif len(digits) == 9 and digits.startswith("5"):            # UAE mobile without the 0
        digits = "971" + digits
    elif len(digits) == 9 and digits[0] == "0" and digits[1] in "234679":   # UAE landline 0X XXX XXXX (QA-3)
        digits = "971" + digits[1:]
    p = "+" + digits
    return p if re.fullmatch(r"\+[1-9][0-9]{6,14}", p) else None


def at_time(v, fallback=None):
    """Airtable date '2026-01-03' (UAE day) or date-time -> text Postgres reads as a time; None when unreadable."""
    v = text(first(v)) or fallback
    if not v:
        return None
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", v):
        return v + " 00:00:00+04"
    try:
        datetime.fromisoformat(v.replace("Z", "+00:00"))
        return v
    except ValueError:
        return None


def at_date(v):
    v = text(first(v))
    return v[:10] if v and re.match(r"\d{4}-\d{2}-\d{2}", v) else None


def amount(v):
    try:
        v = float(first(v))
        return round(v, 2) if v == v else None                     # NaN -> None
    except (TypeError, ValueError):
        return None


def delete_packing_slip(url):
    """2026-12-15 (user: "delete the packing slip files and stop copying new ones"): delete one copied PDF from
    Cloudinary, found by the link we saved. Only files in the folder packing_slips. The original stays in Airtable."""
    import hashlib
    from urllib.parse import unquote
    import requests
    cloud, key, secret = (os.environ.get(k) for k in ("CLOUDINARY_CLOUD_NAME", "CLOUDINARY_API_KEY",
                                                       "CLOUDINARY_API_SECRET"))
    if not (cloud and key and secret):
        raise RuntimeError("Cloudinary is not set up (CLOUDINARY_* in Render -> Environment)")
    m = re.fullmatch(r"https://res\.cloudinary\.com/([^/]+)/raw/upload/(?:v\d+/)?(packing_slips/[^/?#]+)", url)
    if not m or m.group(1) != cloud:
        raise RuntimeError("not one of our packing slip files")
    public_id, ts = unquote(m.group(2)), str(int(time.time()))
    sig = hashlib.sha1(f"invalidate=true&public_id={public_id}&timestamp={ts}{secret}".encode()).hexdigest()
    r = requests.post(f"https://api.cloudinary.com/v1_1/{cloud}/raw/destroy",
                      data={"api_key": key, "timestamp": ts, "public_id": public_id, "invalidate": "true",
                            "signature": sig}, timeout=60)
    r.raise_for_status()
    if r.json().get("result") not in ("ok", "not found"):         # not found = deleted before
        raise RuntimeError(f"Cloudinary answered {r.json().get('result')}")


def delete_packing_slips(cur, report, save):
    """All copied packing slips: file deleted, then its link cleared. A file that fails keeps its link -> next run."""
    cur.execute("SELECT id, packing_slip_url FROM sales.orders WHERE packing_slip_url IS NOT NULL ORDER BY id")
    slips, done, failed = cur.fetchall(), [], []
    for oid, url in slips if save else []:
        try:
            delete_packing_slip(url)
            done.append(oid)
        except Exception as ex:
            failed.append(f"order id {oid}: {str(ex)[:150]}")
    if done:
        cur.execute("UPDATE sales.orders SET packing_slip_url = NULL WHERE id = ANY(%s)", (done,))
    report["packing_slips"] = {"copied": "no - not copied any more (2026-12-15)",
                               "deleted_from_cloudinary" if save else "would_be_deleted_from_cloudinary_on_run":
                               len(done) if save else len(slips),
                               "failed": len(failed), "failed_examples": example(failed, 20)}


def unused_fields(records, used):
    seen = set()
    for _, _, f in records:
        seen.update(f)
    return sorted(seen - set(used))


def products_by_airtable_id(cur):
    cur.execute("SELECT airtable_id, id FROM core.products WHERE airtable_id IS NOT NULL")
    prod = dict(cur.fetchall())
    cur.execute("SELECT legacy_id, id FROM core.products WHERE legacy_id IS NOT NULL")
    for a, i in cur.fetchall():
        prod.setdefault(a, i)
    return prod


def channel_finder(cur):
    """channel(Airtable text, problems, label) -> our channel code; unknown names are collected in problems."""
    cur.execute("SELECT code FROM core.channels")
    channels = {r[0] for r in cur.fetchall()}

    def channel(v, problems, what):
        v = text(first(v))
        if not v:
            return None
        c = CHANNEL_MAP.get(plain(v)) or (plain(v) if plain(v) in channels else None)
        if not c:
            problems.setdefault(v, []).append(what)
        return c
    return channel


def copy_customers(cur, report, customers, channel, with_orders=()):
    """Airtable Customers -> crm.customers. Used by the orders copy and (2026-12-17) the WhatsApp messages copy.
    Returns {Airtable record id: our customer id}, merged records included."""
    # ---- customers -> crm.customers (+ Amazon / Trendyol / eBay / Shopify ids -> crm.customer_identities)
    # 2026-12-11 (user chose "Merge into one"): customers with the same WhatsApp number are the same person -> ONE
    # customer is kept (the oldest Airtable record); the others' orders and platform ids go to it and their details
    # fill the kept customer's empty ones. A number that cannot be read is kept in the notes.
    cr = report["customers"] = {}
    cur.execute("SELECT airtable_id, phone_e164 FROM crm.customers WHERE phone_e164 IS NOT NULL")
    phone_owner = {p: a for a, p in cur.fetchall()}
    # 2026-12-17: customers made on the website (crm_new.py) have no Airtable id. The same WhatsApp number in Airtable is
    # the same person ("Merge into one"): the orders and ids go to our customer, whose details stay as typed
    cur.execute("SELECT phone_e164, id FROM crm.customers WHERE phone_e164 IS NOT NULL AND airtable_id IS NULL")
    made_here, here = dict(cur.fetchall()), {}
    # 2026-12-17: customers removed with the Remove button (Change history) are not copied again, except when they have an
    # order in Airtable (with_orders) or are saved again already
    gone_ids, gone_phones, removed = set(), set(), []
    if exists(cur, "ops.audit_log"):
        cur.execute("""SELECT old_values->>'airtable_id', old_values->>'phone_e164' FROM ops.audit_log
                       WHERE table_name = 'crm.customers' AND action = 'delete'""")
        for a, p in cur.fetchall():
            gone_ids.add(a)
            gone_phones.add(p)
    cur.execute("SELECT airtable_id FROM crm.customers WHERE airtable_id IS NOT NULL")
    saved_ids = {a for a, in cur.fetchall()}
    unknown_channel, bad_phone, same_phone, merged, idents = {}, [], [], [], []
    keep, alias, by_phone = {}, {}, {}                            # alias: merged Airtable id -> kept Airtable id
    for rid, created, f in sorted(customers, key=lambda c: c[1] or ""):          # oldest first
        name = text(f.get("Customer Name"))
        cc = text(first(f.get("Country code")))
        raw_phone = text(first(f.get("Whatsapp number")))
        phone = phone_e164(raw_phone, cc)
        notes = None
        if raw_phone and not phone:
            bad_phone.append(f"{name}: '{raw_phone}'")
            notes = f"WhatsApp number in Airtable: {raw_phone}"
        tags = pick(f, CUST_TAGS)
        tags = [text(t) for t in (tags if isinstance(tags, list) else str(tags or "").split(",")) if text(t)]
        row = {"name": name, "phone": phone, "phone2": phone_e164(pick(f, CUST_PHONE2), cc),
               "email": text(f.get("Mail id")), "address": text(f.get("Address")),
               "country": cc.upper() if cc and re.fullmatch(r"[A-Za-z]{2}", cc) else None,
               "channel": channel(f.get("Acquired sales channel"), unknown_channel, name or rid),
               "tags": tags, "points": int(amount(pick(f, CUST_POINTS)) or 0), "notes": notes,
               "created": at_time(created) or "now"}
        for field, ch in (("Amazon Id", "amazon_ae"), ("Trendyol Id", "trendyol"), ("Ebay Customer ID", "ebay")):
            if text(first(f.get(field))):
                idents.append((rid, ch, text(first(f.get(field)))))
        if text(first(pick(f, CUST_SHOPIFY_ID))):
            idents.append((rid, "web_uae", text(first(pick(f, CUST_SHOPIFY_ID)))))
        if phone in made_here:
            here[rid] = made_here[phone]
            continue
        if ((rid in gone_ids or (phone and phone in gone_phones)) and rid not in with_orders and rid not in saved_ids
                and phone not in phone_owner):
            removed.append(rid)
            continue
        k = by_phone.get(phone) if phone else None
        if k:                                                     # same number as an older customer -> merge
            alias[rid] = k
            kr = keep[k]
            for col in ("name", "phone2", "email", "address", "country", "channel", "notes"):
                kr[col] = kr[col] or row[col]
            kr["tags"] = kr["tags"] + [t for t in row["tags"] if t not in kr["tags"]]
            kr["points"] = max(kr["points"], row["points"])
            merged.append(f"{name} ({rid}) -> {keep[k]['name']} ({k}): {phone}")
            continue
        if phone and phone_owner.get(phone, rid) != rid:          # number saved before on another customer
            same_phone.append(f"{name} ({rid}): {phone} already belongs to {phone_owner[phone]} - kept without it")
            row["phone"] = None
        elif phone:
            phone_owner[phone] = rid
            by_phone[phone] = rid
        keep[rid] = row
    crow = [(r["name"], r["phone"], r["phone2"], r["email"], r["address"], r["country"], r["channel"], r["tags"],
             r["points"], r["notes"], rid, r["created"]) for rid, r in keep.items()]
    # 2026-12-31 (user: "add edit customer name option in customers"): a name changed on the website stays as it is
    # 2027-01-01 (user: "yes build number check and edit number in test"): also a number changed there
    got = psycopg2.extras.execute_values(cur, """
        INSERT INTO crm.customers (name, phone_e164, phone2_e164, email, address_line, country_code,
                                   acquired_channel, tags, loyalty_points, notes, airtable_id, created_at, created_by)
        VALUES %s
        ON CONFLICT (airtable_id) DO UPDATE SET
          name = CASE WHEN crm.customers.id::text IN (SELECT a.record_id FROM ops.audit_log a
                                                       WHERE a.table_name = 'crm.customers' AND a.action = 'update'
                                                         AND a.new_values->>'name' IS NOT NULL)
                      THEN crm.customers.name ELSE EXCLUDED.name END,
          phone_e164 = CASE WHEN crm.customers.id::text IN (SELECT a.record_id FROM ops.audit_log a
                                                             WHERE a.table_name = 'crm.customers' AND a.action = 'update'
                                                               AND a.new_values ? 'phone_e164')
                            THEN crm.customers.phone_e164 ELSE EXCLUDED.phone_e164 END,
          phone2_e164 = CASE WHEN crm.customers.id::text IN (SELECT a.record_id FROM ops.audit_log a
                                                             WHERE a.table_name = 'crm.customers' AND a.action = 'update'
                                                               AND a.new_values ? 'phone2_e164')
                            THEN crm.customers.phone2_e164 ELSE EXCLUDED.phone2_e164 END,
          email = EXCLUDED.email, address_line = EXCLUDED.address_line, country_code = EXCLUDED.country_code,
          acquired_channel = EXCLUDED.acquired_channel, tags = EXCLUDED.tags,
          loyalty_points = EXCLUDED.loyalty_points, notes = EXCLUDED.notes
        RETURNING airtable_id, id""", crow,
        template="(%s, %s, %s, %s, %s, %s, %s, %s::text[], %s, %s, %s, %s::timestamptz, 'import')", fetch=True)
    cust_id = dict(got)
    for rid, k in alias.items():                                  # merged records -> the kept customer
        cust_id[rid] = cust_id[k]
    cust_id.update(here)
    idents = list({(ch, ext): (cust_id[r], ch, ext) for r, ch, ext in idents if r in cust_id}.values())
    got = psycopg2.extras.execute_values(cur, """
        INSERT INTO crm.customer_identities (customer_id, channel_code, external_id) VALUES %s
        ON CONFLICT (channel_code, external_id) DO NOTHING RETURNING 1""", idents, fetch=True) if idents else []
    cr.update({"airtable_customers": len(customers), "copied_or_updated": len(crow),
               "removed_on_the_website_not_copied": len(removed),
               "same_person_as_a_customer_made_on_the_website": len(here),
               "merged_same_whatsapp_number": len(merged), "merged_examples": example(merged, 20),
               "platform_ids_saved": len(got),
               "platform_ids_already_used_by_another_customer": len(idents) - len(got),
               "whatsapp_number_not_readable_kept_in_notes": len(bad_phone),
               "examples_not_readable": example(bad_phone, 20),
               "same_whatsapp_number_as_a_customer_saved_before": len(same_phone),
               "examples_same_number": example(same_phone, 20),
               "unknown_acquired_channel": {k: len(v) for k, v in unknown_channel.items()},
               "airtable_fields_not_copied": unused_fields(customers, [
                   "Customer Name", "Whatsapp number", "Mail id", "Address", "Acquired sales channel", "Amazon Id",
                   "Trendyol Id", "Ebay Customer ID", "Country code"]
                   + CUST_PHONE2 + CUST_TAGS + CUST_POINTS + CUST_SHOPIFY_ID)})
    return cust_id


def copy_orders(cur, report, data, save):
    if not exists(cur, "core.products"):
        raise RuntimeError("the new tables are not saved yet - open /newdb/run first")
    apply_migrations(cur, report)                                 # db_v2/004 (003 on test): Shopify order no + packing slip
    customers, orders, lines = data[AT_CUSTOMERS], data[AT_ORDERS], data[AT_LINES]
    channel = channel_finder(cur)
    # 2026-12-17: orders removed with the Remove button (Change history) are not copied again
    gone_orders, removed_orders = set(), 0
    if exists(cur, "ops.audit_log"):
        cur.execute("""SELECT old_values->>'airtable_id' FROM ops.audit_log WHERE table_name = 'sales.orders'
                          AND action = 'delete' AND old_values->>'airtable_id' IS NOT NULL""")
        gone_orders = {a for a, in cur.fetchall()}
    cust_id = copy_customers(cur, report, customers, channel,
                             with_orders={c for r, _, f in orders if r not in gone_orders for c in (f.get("Customer") or []) if isinstance(c, str)})

    # ---- order lines grouped by order (Airtable link "Order", else the order's channel order id)
    order_by_ext = {}
    for rid, _, f in orders:
        if text(f.get("Order ID")):
            order_by_ext.setdefault(text(f.get("Order ID")), rid)
    lines_of, orphan_lines = {}, []
    for rid, created, f in lines:
        o = first(f.get("Order")) or first(f.get("Orders")) or order_by_ext.get(text(f.get("Order ID")) or "")
        if o:
            lines_of.setdefault(o, []).append((rid, f))
        else:
            orphan_lines.append(f"{rid}: {text(f.get('Code')) or ''}")

    # ---- orders -> sales.orders
    orr = report["orders"] = {}
    cur.execute("""SELECT channel_code, external_order_id, airtable_id FROM sales.orders
                   WHERE external_order_id IS NOT NULL""")
    ext_owner = {(c, e): a for c, e, a in cur.fetchall()}
    # TEST SITE (2026-12-22, user: "like this i want to directly connect customers (i think shopify and competitor
    # system)"): website orders now also come straight from Shopify (shopify_in.py, no Airtable id). The Airtable order
    # with the same Shopify order id is the same order -> it is JOINED (gets the Airtable id) instead of "kept without it"
    cur.execute("""SELECT channel_code, external_order_id, id FROM sales.orders
                   WHERE airtable_id IS NULL AND external_order_id IS NOT NULL AND raw ? 'shopify'""")
    from_shopify = {(c, e): i for c, e, i in cur.fetchall()}
    joins = []
    unknown_channel, unknown_pay, unknown_ship, skipped, dup_ext = {}, {}, {}, [], []
    no_date = 0
    guessed, ebay_no_lines = [], []
    orow, pay_refs = [], {}
    for rid, created, f in orders:
        if rid in gone_orders:
            removed_orders += 1
            continue
        label = f"{f.get('Order #') or ''} {text(f.get('Order ID')) or rid}".strip()
        my_lines = lines_of.get(rid, [])
        ch_txt = f.get("Sales Channel") or (my_lines and my_lines[0][1].get("Sales Channel"))
        ch = channel(ch_txt, unknown_channel, label)
        if not text(first(ch_txt)):
            # 2026-12-11 (user: "Guess from the order id"): empty Sales Channel -> Amazon-style id 402-7524426-9878708
            # = Amazon, Shopify-style 13-14 digit number = website UAE; anything else is left out
            oid_txt = text(f.get("Order ID")) or ""
            ch = ("amazon_ae" if re.fullmatch(r"\d{3}-\d{7}-\d{7}", oid_txt) else
                  "web_uae" if re.fullmatch(r"\d{13,14}", oid_txt) else None)
            if ch:
                guessed.append(f"{label}: {ch}")
        if not ch:
            skipped.append(f"{label}: sales channel '{text(first(f.get('Sales Channel'))) or 'empty'}' unknown")
            continue
        ext = text(f.get("Order ID"))
        if ext and (ch, ext) in from_shopify:                     # same order as one that came from Shopify
            joins.append((from_shopify.pop((ch, ext)), rid))
            ext_owner[(ch, ext)] = rid
        if ext and ext_owner.get((ch, ext), rid) != rid:
            dup_ext.append(f"{label}: same {ch} order id as Airtable order {ext_owner[(ch, ext)]} - kept without it")
            ext = None
        if ext:
            ext_owner[(ch, ext)] = rid
        when = at_time(f.get("Order Date")) or (my_lines and at_time(my_lines[0][1].get("Order Date")))
        if not when:
            no_date += 1
            when = at_time(created)
        pay_txt, ship_txt = text(first(f.get("Payment Status"))), text(first(f.get("Shipping Status")))
        pay = PAYMENT_MAP.get(plain(pay_txt)) if pay_txt else "pending"
        if not pay:
            unknown_pay[pay_txt] = unknown_pay.get(pay_txt, 0) + 1
            pay = "pending"
        ship = SHIPPING_MAP.get(plain(ship_txt)) if ship_txt else "unfulfilled"
        if not ship:
            unknown_ship[ship_txt] = unknown_ship.get(ship_txt, 0) + 1
            ship = "unfulfilled"
        subtotal = sum(amount(lf.get("Sub Total")) or 0 for _, lf in my_lines)
        shipping = sum(amount(lf.get("Shipping charge")) or 0 for _, lf in my_lines)
        tax = sum(amount(lf.get("Tax Amount")) or 0 for _, lf in my_lines)
        # 2026-12-15 (checked on all saved orders): lines + shipping = Airtable's own "Net price" on every order, while
        # "Total Order Amount" is in DOLLARS for eBay and only one line for some Amazon orders -> that field is used
        # only when the order has no lines
        total = round(subtotal + shipping, 2) if my_lines else (amount(f.get("Total Order Amount")) or 0)
        if not my_lines and ch == "ebay" and total:
            ebay_no_lines.append(f"{label}: {total}")
        ref = text(first(pick(f, ORDER_PAY_REF)))
        if ref:
            pay_refs[rid] = ref
        cust = cust_id.get(first(f.get("Customer")) or "") or cust_id.get(
            first(my_lines and my_lines[0][1].get("Customer")) or "")
        orow.append((ch, ext, text(f.get("Order #")), text(first(f.get("Shopify order id"))), cust, when,
                     round(subtotal, 2), round(shipping, 2), round(tax, 2),
                     total, pay,
                     text(first(pick(f, ORDER_PAY_MODE))), ship, at_date(f.get("Ship By")),
                     text(first(pick(f, ORDER_COURIER))), text(first(pick(f, ORDER_TRACKING))), rid,
                     psycopg2.extras.Json({"order": {k: v for k, v in f.items() if k != "Order Packing Slip"},
                                           "lines": [lf for _, lf in my_lines]},
                                          dumps=lambda o: json.dumps(o, default=str))))
    if joins:
        psycopg2.extras.execute_values(cur, """UPDATE sales.orders o SET airtable_id = v.rid FROM (VALUES %s) v(oid, rid)
                                               WHERE o.id = v.oid AND o.airtable_id IS NULL""", joins)
    # 2026-12-22: an order Shopify sent (raw 'shopify') keeps Shopify's amounts, statuses, customer and products; Airtable
    # gives its Order # and fills only what Shopify does not have (payment mode, courier, tracking, ship by)
    mine = "(sales.orders.raw ? 'shopify')"

    def keep(col):
        return f"{col} = CASE WHEN {mine} THEN sales.orders.{col} ELSE EXCLUDED.{col} END"

    def fill(col):
        return f"{col} = CASE WHEN {mine} THEN COALESCE(sales.orders.{col}, EXCLUDED.{col}) ELSE EXCLUDED.{col} END"
    got = psycopg2.extras.execute_values(cur, """
        INSERT INTO sales.orders (channel_code, external_order_id, order_number, shopify_order_no, customer_id,
                                  order_date, subtotal, shipping_charged, tax, total, payment_status, payment_mode,
                                  fulfillment_status, ship_by, courier, tracking_number, airtable_id, raw)
        VALUES %s
        ON CONFLICT (airtable_id) DO UPDATE SET """ + ", ".join(
            [keep(c) for c in ("channel_code", "external_order_id", "order_date", "subtotal", "shipping_charged", "tax",
                               "total", "payment_status", "fulfillment_status")]
            + [fill(c) for c in ("shopify_order_no", "customer_id", "payment_mode", "ship_by", "courier",
                                 "tracking_number")]
            + ["order_number = EXCLUDED.order_number",
               f"raw = CASE WHEN {mine} THEN sales.orders.raw || EXCLUDED.raw ELSE EXCLUDED.raw END"]) + """
        RETURNING airtable_id, id""", orow,
        template="(%s, %s, %s, %s, %s, %s::timestamptz, %s, %s, %s, %s, %s, %s, %s, %s::date, %s, %s, %s, %s)",
        fetch=True) if orow else []
    order_id = dict(got)

    # ---- lines -> sales.order_lines, line charges -> sales.order_charges (replaced on every copy)
    prod = products_by_airtable_id(cur)
    cur.execute("SELECT id, product_name FROM core.products")
    prod_name = dict(cur.fetchall())
    ids = list(order_id.values())
    # 2026-12-22: the products of an order Shopify sent stay as Shopify sent them (shopify_in.py)
    cur.execute("SELECT id FROM sales.orders WHERE id = ANY(%s) AND raw ? 'shopify'", (ids,))
    shopify_lines = {i for i, in cur.fetchall()}
    cur.execute("DELETE FROM sales.order_lines WHERE order_id = ANY(%s)", ([i for i in ids if i not in shopify_lines],))
    cur.execute("DELETE FROM sales.order_charges WHERE order_id = ANY(%s) AND note = %s", (ids, CHARGE_NOTE))
    lrow, crow2, no_product, qty_fixed, lines_of_skipped = [], [], 0, 0, 0
    for o_rid, my_lines in lines_of.items():
        oid = order_id.get(o_rid)
        if not oid:
            lines_of_skipped += len(my_lines)
            continue
        charges = {}
        for rid, f in my_lines:
            p = prod.get(first(f.get("Product")) or "")
            if first(f.get("Product")) and not p:
                no_product += 1
            q = amount(f.get("Qty"))
            if not q or q <= 0:
                qty_fixed += 1
                q = 1
            q = int(q)
            sub = amount(f.get("Sub Total"))
            rate = amount(f.get("Rate"))
            rate = rate if rate is not None else (round(sub / q, 2) if sub is not None else 0)
            # 2026-12-15: the Airtable name is often empty although the product is linked -> name from Item Master.
            # "Code" is SKU/name/order id: only its middle part is a name
            code_name = (text(f.get("Code")) or "").split("/", 1)[-1].rpartition("/")[0]
            title = (text(first(f.get("Product Name (from Product)"))) or prod_name.get(p)
                     or text(f.get("Amazon Product Name")) or text(f.get("Trendyol Product Name"))
                     or text(code_name) or "(no product linked in Airtable)")
            if oid not in shopify_lines:                          # products came from Shopify; the charges still do
                lrow.append((oid, p, text(first(f.get("SKU (from Product)"))), title, q, rate,
                             amount(f.get("Tax Amount")) or 0, sub if sub is not None else round(rate * q, 2)))
            for field, typ in CHARGE_FIELDS:
                charges[typ] = charges.get(typ, 0) + (amount(f.get(field)) or 0)
        crow2.extend((oid, typ, round(v, 2), CHARGE_NOTE) for typ, v in charges.items() if v > 0)
    if lrow:
        psycopg2.extras.execute_values(cur, """
            INSERT INTO sales.order_lines (order_id, product_id, sku, title, qty, unit_price, tax, line_total)
            VALUES %s""", lrow)
    if crow2:
        psycopg2.extras.execute_values(cur, """
            INSERT INTO sales.order_charges (order_id, type, amount, note) VALUES %s""", crow2)

    # ---- Payment Reference -> sales.payments (replaced on every copy, only the rows this copy made)
    cur.execute("DELETE FROM sales.payments WHERE order_id = ANY(%s) AND created_by = %s", (ids, PAYMENT_BY))
    prow = [(order_id[r], ref) for r, ref in pay_refs.items() if r in order_id]
    if prow:
        psycopg2.extras.execute_values(cur, """
            INSERT INTO sales.payments (order_id, method, amount, paid_at, reference, created_by)
            SELECT o.id, COALESCE(o.payment_mode, 'unknown'), o.total, o.order_date, v.ref, v.who
              FROM (VALUES %s) v(oid, ref, who) JOIN sales.orders o ON o.id = v.oid""",
            [(oid, ref, PAYMENT_BY) for oid, ref in prow])

    # ---- customer totals from their orders (cancelled / voided orders not counted)
    cur.execute("""
        UPDATE crm.customers c SET first_order_at = s.first_at, last_order_at = s.last_at,
               orders_count = s.n, total_spent = s.spent
          FROM (SELECT customer_id, min(order_date) first_at, max(order_date) last_at, count(*) n,
                       COALESCE(sum(total), 0) spent
                  FROM sales.orders
                 WHERE customer_id IS NOT NULL AND payment_status <> 'voided' AND fulfillment_status <> 'cancelled'
                 GROUP BY customer_id) s
         WHERE c.id = s.customer_id""")
    orr.update({"airtable_orders": len(orders), "copied_or_updated": len(order_id), "not_copied": len(skipped),
                "removed_on_the_website_not_copied": removed_orders,
                "not_copied_examples": example(skipped, 20),
                "orders_without_customer": sum(1 for r in orow if r[4] is None),
                "orders_without_order_date_used_airtable_created_time": no_date,
                "same_channel_order_id_twice": len(dup_ext), "same_order_id_examples": example(dup_ext, 20),
                "ebay_orders_without_lines_total_may_be_dollars": ebay_no_lines,
                "empty_sales_channel_guessed_from_order_id": example(guessed, 20),
                "unknown_sales_channel": {k: len(v) for k, v in unknown_channel.items()},
                "unknown_payment_status_saved_as_pending": unknown_pay,
                "unknown_shipping_status_saved_as_unfulfilled": unknown_ship,
                "payment_references_saved": len(prow),
                "joined_with_an_order_from_shopify": len(joins),
                "airtable_fields_not_copied": unused_fields(orders, [
                    "Order #", "Order ID", "Shopify order id", "Customer", "Order Date", "Sales Channel",
                    "Payment Status", "Shipping Status", "Ship By", "Total Order Amount", "Order Line items"] + ORDER_PAY_MODE + ORDER_COURIER + ORDER_TRACKING + ORDER_PAY_REF)})
    report["order_lines"] = {
        "airtable_lines": len(lines), "copied": len(lrow), "charges_saved": len(crow2),
        "lines_without_order": len(orphan_lines), "lines_without_order_examples": example(orphan_lines, 10),
        "lines_of_orders_not_copied": lines_of_skipped,
        "product_not_in_new_tables": no_product, "qty_empty_or_0_saved_as_1": qty_fixed,
        "airtable_fields_not_copied": unused_fields(lines, [
            "Order", "Orders", "Order ID", "Product", "SKU (from Product)", "Product Name (from Product)",
            "Amazon Product Name", "Trendyol Product Name", "Code", "Qty", "Rate", "Sub Total", "Tax Amount",
            "Shipping charge", "Sales Channel", "Order Date", "Customer"] + [c for c, _ in CHARGE_FIELDS])}
    delete_packing_slips(cur, report, save)                       # last: only when everything above went well
    log(f"[NEWDB-ORDERS] {report['customers']['copied_or_updated']} customers, {len(order_id)} orders, {len(lrow)} lines")


@newdb_bp.route("/newdb-orders/test")
def newdb_orders_test():
    """CRM step 1: Airtable Customers + Orders + Order line items -> new tables, then undone (nothing saved)."""
    return start(save=False, kind="orders")


@newdb_bp.route("/newdb-orders/run")
def newdb_orders_run():
    """CRM step 1, saved (packing slips copied earlier are deleted from Cloudinary). Safe to repeat: rows updated, never doubled.
    SWITCHED OFF (PRODUCTION 2026-12-29, user: "no need of airtable" + "give order serial number for any order"): every
    order gets this system's serial number (crm_new.next_order_number); copying Airtable "Orders" again would bring
    Airtable's own numbers back. /newdb-orders/test (saves nothing) still works."""
    if not secret_ok():
        return jsonify({"ok": False, "error": "wrong secret"}), 403
    log("[NEWDB] /newdb-orders/run refused: orders no longer come from Airtable")
    return jsonify({"ok": False, "error": "switched off: orders no longer come from Airtable - every order gets this "
                                          "system's serial number (2026-12-29)"}), 410


def join_shopify_orders(cur):
    """NOT USED since 2026-12-29 (user: "no need of airtable"; orders get plain numbers in crm_new.py).
    2026-12-25 (user: "yes" to: join the N- orders by themselves). A website order that came straight from Shopify
    (shopify_in.py) gets a temporary number N-1, N-2 ... because Airtable's Order # is not known yet. Every 15 minutes
    (the automatic copy, SECTION 3d) the waiting N- orders are looked up in Airtable "Orders" by their Shopify order id
    (one Airtable read, only when some are waiting; Airtable is only READ). When Airtable has the order:
    - the order gets Airtable's Order # and the Airtable link (the same join /newdb-orders/run makes);
    - Shopify's amounts, statuses, customer and products stay; Airtable only fills what is empty (Shopify order no,
      payment mode, courier, tracking, ship by).
    Charges and payment references still come with the next /newdb-orders/run, as before."""
    if not exists(cur, "sales.orders"):
        return {"skipped": "orders not copied yet"}
    cur.execute("""SELECT id, external_order_id FROM sales.orders
                    WHERE channel_code = 'web_uae' AND airtable_id IS NULL AND raw ? 'shopify'
                      AND order_number LIKE 'N-%%' AND external_order_id ~ '^[0-9]{6,20}$'
                    ORDER BY id LIMIT 50""")
    waiting = {e: i for i, e in cur.fetchall()}
    if not waiting:
        return {"waiting": 0, "joined": 0}
    if not os.environ.get("AIRTABLE_TOKEN"):
        return {"waiting": len(waiting), "joined": 0, "skipped": "AIRTABLE_TOKEN is not set"}
    formula = "OR(" + ",".join(f"{{Order ID}}&''='{e}'" for e in waiting) + ")"   # digits only (checked above)
    r = at_get(f"{AT_BASE_ID}/{AT_ORDERS}", {"filterByFormula": formula, "pageSize": 100})
    if not r.ok:
        raise RuntimeError(f"Airtable 'Orders' read error {r.status_code}: {r.text[:200]}")
    gone = set()
    if exists(cur, "ops.audit_log"):                              # removed with the Remove button: not brought back
        cur.execute("""SELECT old_values->>'airtable_id' FROM ops.audit_log WHERE table_name = 'sales.orders'
                          AND action = 'delete' AND old_values->>'airtable_id' IS NOT NULL""")
        gone = {a for a, in cur.fetchall()}
    joined, notes = [], []
    for rec in r.json().get("records", []):
        rid, f = rec["id"], rec.get("fields", {})
        oid = waiting.get(text(f.get("Order ID")) or "")
        number = text(f.get("Order #"))
        if not oid or not number:
            continue                                              # Airtable has no Order # yet: next time
        if rid in gone:
            notes.append(f"{number}: removed on the website before - not joined")
            continue
        cur.execute("SELECT order_number FROM sales.orders WHERE airtable_id = %s", (rid,))
        other = cur.fetchone()
        if other:
            notes.append(f"{number}: already on order {other[0]} - not joined")
            continue
        cur.execute("""
            UPDATE sales.orders SET airtable_id = %(rid)s, order_number = %(no)s,
                   shopify_order_no = COALESCE(shopify_order_no, %(sno)s), payment_mode = COALESCE(payment_mode, %(pm)s),
                   ship_by = COALESCE(ship_by, %(sb)s::date), courier = COALESCE(courier, %(co)s),
                   tracking_number = COALESCE(tracking_number, %(tr)s),
                   raw = COALESCE(raw, '{}'::jsonb) || jsonb_build_object('order', %(f)s::jsonb), updated_at = now()
             WHERE id = %(id)s AND airtable_id IS NULL RETURNING order_number""",
                    {"rid": rid, "no": number, "sno": text(first(f.get("Shopify order id"))),
                     "pm": text(first(pick(f, ORDER_PAY_MODE))), "sb": at_date(f.get("Ship By")),
                     "co": text(first(pick(f, ORDER_COURIER))), "tr": text(first(pick(f, ORDER_TRACKING))),
                     "f": json.dumps({k: v for k, v in f.items() if k != "Order Packing Slip"}, default=str),
                     "id": oid})
        if cur.fetchone():
            joined.append(number)
    if joined:
        log(f"[NEWDB-SYNC] Shopify orders joined with Airtable: {', '.join(joined)}")
    return {"waiting": len(waiting), "joined": len(joined), "order_numbers": joined, "not_joined": notes}


# ============================================================ SECTION 3n: CRM step 3 - Airtable Lead table -> crm.leads
# 2026-12-17 (user: "whatsapp messages - customer (when click that need to get customer's full details), last
# communicated date, summary of latest communication, interested products, message created date, all time summary").
# PRODUCTION 2026-12-18 (user: "yes start stage 3 whatsapp messages"): same as the test site.
# Airtable is only READ. The Customers are copied first, so a new WhatsApp customer is there to link to.
# Safe to repeat: a lead is found again by its Airtable record id and updated; its interested products are replaced.
# "Message created date" = Airtable "Lead created date" (crm.leads.created_at).
# Not copied (not asked for): image_url, Last Attended by. A lead without a customer cannot be saved (design).
AT_LEADS = "Lead table"
LEAD_FIELDS = {"customer": "Customers", "last": "Last communicated date", "products": "Interested products",
               "skus": "SKU (from Interested products)", "created": "Lead created date",
               "summary": "Summery of last conversation", "all": "All time summary", "source": "Lead Source"}


def read_airtable_leads(report):
    data = {t: at_all(t) for t in (AT_LEADS, AT_CUSTOMERS)}       # leads first: their customers are then surely read
    report["airtable_records_read"] = {t: len(v) for t, v in data.items()}
    return data


def copy_leads(cur, report, data):
    from wa_repeats import without_repeats
    if not exists(cur, "crm.leads"):
        raise RuntimeError("the new tables are not saved yet - open /newdb/run first")
    leads = data[AT_LEADS]
    in_airtable = set(unused_fields(leads, []))
    missing = [n for k, n in LEAD_FIELDS.items() if n not in in_airtable and k != "skus"]
    if missing:                                                   # a renamed field must not empty the saved texts
        raise RuntimeError(f"Airtable '{AT_LEADS}' has no field {missing} - was it renamed?")
    cust_id = copy_customers(cur, report, data[AT_CUSTOMERS], channel_finder(cur))
    prod = products_by_airtable_id(cur)

    rows, links, no_customer, no_product, no_created, sources = [], {}, [], [], 0, {}
    for rid, created, f in leads:
        v = {k: f.get(n) for k, n in LEAD_FIELDS.items()}
        cust = cust_id.get(first(v["customer"]) or "")
        if not cust:
            no_customer.append(f"{rid}: {text(f.get('Code')) or '(empty)'}")
            continue
        when = at_time(v["created"])
        if not when:
            no_created += 1
            when = at_time(created) or "now"
        source = (text(first(v["source"])) or "whatsapp").lower()
        sources[source] = sources.get(source, 0) + 1
        # 2026-12-21 (user: "delete duplicates"): the same chat summarized several times is copied once (wa_repeats.py)
        all_time = without_repeats(text(v["all"])) if source == "whatsapp" else text(v["all"])
        rows.append((cust, source, when, at_time(v["last"]), text(v["summary"]), all_time, rid))
        wanted, skus = v["products"] or [], v["skus"] or []
        for i, p in enumerate(wanted):
            if p in prod:
                links.setdefault(rid, set()).add(prod[p])
            else:
                no_product.append(str(skus[i]) if len(skus) == len(wanted) else p)
    # 2026-12-21: the WhatsApp bot also saves its chats directly on this site (whatsapp.py SECTION 3), without Airtable.
    # A card made that way gets the id of the same customer's Airtable lead, so there is no second card; and a card with a
    # newer chat from the bot keeps its texts and date (Airtable only has the day, so the bot's time is the newer one).
    # But when Airtable's all time summary ends with that same latest chat, it has everything the card has, plus chats from
    # before the bot saved here (17-21 Dec): then Airtable's all time summary is taken.
    cur.execute("SELECT airtable_id FROM crm.leads WHERE airtable_id IS NOT NULL")
    saved = {a for a, in cur.fetchall()}
    cur.execute("SELECT customer_id, id FROM crm.leads WHERE airtable_id IS NULL AND source = 'whatsapp' ORDER BY id")
    from_bot, joined = dict(cur.fetchall()), 0
    for r in sorted((r for r in rows if r[1] == "whatsapp" and r[6] not in saved), key=lambda r: r[3] or "", reverse=True):
        if r[0] in from_bot:
            cur.execute("UPDATE crm.leads SET airtable_id = %s WHERE id = %s", (r[6], from_bot.pop(r[0])))
            joined += 1
    newer = "(crm.leads.source = 'whatsapp' AND crm.leads.last_contact_at > EXCLUDED.last_contact_at)"
    complete = "right(EXCLUDED.all_time_summary, length(crm.leads.last_summary)) = crm.leads.last_summary"
    got = psycopg2.extras.execute_values(cur, f"""
        INSERT INTO crm.leads (customer_id, source, created_at, last_contact_at, last_summary, all_time_summary,
                               airtable_id, created_by) VALUES %s
        ON CONFLICT (airtable_id) DO UPDATE SET
          customer_id = EXCLUDED.customer_id, source = EXCLUDED.source, created_at = EXCLUDED.created_at,
          last_contact_at = CASE WHEN {newer} THEN crm.leads.last_contact_at ELSE EXCLUDED.last_contact_at END,
          last_summary = CASE WHEN {newer} THEN crm.leads.last_summary ELSE EXCLUDED.last_summary END,
          all_time_summary = CASE WHEN {newer} AND ({complete}) IS NOT TRUE THEN crm.leads.all_time_summary ELSE EXCLUDED.all_time_summary END
        RETURNING airtable_id, id""", rows,
        template="(%s, %s, %s::timestamptz, %s::timestamptz, %s, %s, %s, 'import')", fetch=True) if rows else []
    lead_id = dict(got)
    cur.execute("DELETE FROM crm.lead_products WHERE lead_id = ANY(%s)", (list(lead_id.values()),))
    prow = [(lead_id[r], p) for r, ps in links.items() for p in sorted(ps)]
    if prow:
        psycopg2.extras.execute_values(cur, "INSERT INTO crm.lead_products (lead_id, product_id) VALUES %s", prow)
    report["whatsapp_messages"] = {
        "airtable_leads": len(leads), "copied_or_updated": len(lead_id), "by_source": sources,
        "joined_with_a_card_from_the_bot": joined,
        "not_copied_no_customer": len(no_customer), "no_customer_examples": example(no_customer, 20),
        "without_last_communicated_date": sum(1 for r in rows if not r[3]),
        "without_latest_summary": sum(1 for r in rows if not r[4]),
        "without_all_time_summary": sum(1 for r in rows if not r[5]),
        "without_created_date_used_airtable_created_time": no_created,
        "interested_products_saved": len(prow), "interested_products_not_in_item_master": len(no_product),
        "not_in_item_master_examples": example(sorted(set(no_product)), 20),
        "airtable_fields_not_copied": unused_fields(leads, LEAD_FIELDS.values())}
    log(f"[NEWDB-LEADS] {len(lead_id)} WhatsApp messages, {len(prow)} interested products")


@newdb_bp.route("/newdb-leads/test")
def newdb_leads_test():
    """CRM step 3: Airtable Customers + Lead table -> new tables, then undone (nothing saved)."""
    return start(save=False, kind="leads")


@newdb_bp.route("/newdb-leads/run")
def newdb_leads_run():
    """CRM step 3, saved. Safe to repeat: rows updated, never doubled."""
    return start(save=True, kind="leads")
