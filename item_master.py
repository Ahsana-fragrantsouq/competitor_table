"""
Item Master  (menu: Competitor table | Competitors | Settings | Item Master  ->  /item-master)
=============================================================================================
A full copy of every Airtable French Inventories product in the database table item_master.

What is saved (one row per Airtable record, key = fi_record_id = the Airtable record id):
  sku, brand, product_type, perfume_name, product_name, type, category, size, barcode,
  top_notes, middle_notes, base_notes, shopify_description,
  uae_price, asia_price, america_price, kuwait_price, qatar_price, uae/asia/kuwait/america/qatar_comparison_price, stock_qty
  shopify_id, image_urls (one link per line), gift_items (one per line), desc_created_at
  -> everything the Item Master buttons need is in OUR database, they never read Airtable
     (so Airtable can be removed later; "Load from Airtable" is then only an import)
  + brand_airtable_id = the Airtable record id of the linked Brand (used by brand_sku.py when a brand was renamed)
  (DATABASE REDESIGN step 1a, 2026-11-19: the raw JSON copy 'airtable_fields' of every record was REMOVED - its values
   are already in the normal columns. Backup of the old table: item_master_backup_20261119, see REDESIGN_1A_SQL)
                       (except DROP_FIELDS, e.g. "Item ID": never saved anywhere)
The page SHOWS the 5 prices (UAE / Asia / Kuwait / America / Qatar, admins can Edit them -> Shopify, item_edit.py).
The page SHOWS each price's comparison price under it (editable, 2026-11-03).
The page HIDES stock qty, Shopify description and Airtable record id; they are only in the database:
  python sql.py "SELECT sku, uae_price, asia_price, america_price, kuwait_price, qatar_price,
                 uae_comparison_price, stock_qty FROM item_master WHERE sku = 'AMF1085'"

DATABASE v2 (2026-12-03, user: "Bring the Database v2 redesign from the TEST copy into production"; Airtable after
the move: "off"): after /newdb-items/run the table item_master is replaced by a VIEW with the same columns on the new
tables (core.products, core.product_listings, core.stock_levels, core.product_images). Everything below still reads /
writes "item_master", the view sends it to the new tables. The old table is kept as item_master_old (backup).
Loading from Airtable is then OFF (load_all, /item-master/load, and the Airtable part of "Refresh brand").

When it is loaded from Airtable:
  (NOT automatic: only when someone starts it)
  - /item-master/load?secret=XXX   (progress: /item-master/status)   (the page button was removed)
Products deleted in Airtable are deleted from item_master at the next full load.
What our website created is never overwritten by a load: shopify_id (Create in website) and a description made by
Create product description (desc_created_at set) - see WEBSITE_COLS_SQL.

Airtable field names: FIELDS below lists, per column, the Airtable names that are tried (upper / lower case and
spaces do not matter). Fields NOT found are listed on the page and in the log [ITEM-MASTER] -> add the real
name to that column's list.

Where things are (change them here):
  SECTION 1  settings      -> FIELDS (column, type, Airtable names, shown on page?), PER_PAGE
  SECTION 2  table         -> IM_CREATE (item_master)
  SECTION 3  Airtable -> values (text / number / brand link)
  SECTION 4  load          -> load_all(): Airtable -> item_master, summary saved in app_settings 'item_master'
  SECTION 5  (removed: there is no automatic daily load)
  SECTION 6  page HTML     -> IM_HTML
  SECTION 7  routes        -> /item-master, /item-master/edit (admin Edit, item_edit.py), /item-master/load, /item-master/status
  SECTION 8  hooks         -> init(): Airtable reader + database connection from app.py
"""

import re
import json
import time
import math
import threading
from datetime import datetime
from urllib.parse import urlencode

import psycopg2.extras
from psycopg2.extras import execute_values
from flask import Blueprint, request, jsonify, render_template_string, g

import competitors_page                     # menu bar (render_nav, NAV_CSS) + menu counts
import description_gen                      # 'Create product description' button (description_gen.py)
import shopify_create                       # 'Create in website' button (shopify_create.py)
import item_edit                            # 'Edit' button on each card (item_edit.py)
import stock_edit                           # 'Edit' our stock -> Shopify (stock_edit.py)
import shopify_prices                       # 'Load prices from Shopify' button (shopify_prices.py)
import sort_option                         # 'Sort by' SKU / Brand / Perfume / Product name (sort_option.py)
from auth import can            # role management (2026-12-11): was "admins only"; each button checks its permission

item_master_bp = Blueprint("item_master", __name__)


def log(*a):
    """Print to the Render log (lines start with [ITEM-MASTER])."""
    print(*a, flush=True)


# ============================================================ SECTION 1: settings
# (column in item_master, SQL type, Airtable field names tried in this order, shown on the page?)
# Stock qty is saved but NOT shown (shown=False). The 5 prices + their comparison prices ARE shown (+ Edit).
FIELDS = [
    ("sku",                  "TEXT",          ["SKU"],                                                 True),
    ("brand",                "TEXT",          ["Brand"],                                               True),
    ("product_type",         "TEXT",          ["Product Type"],                                        True),
    ("perfume_name",         "TEXT",          ["Perfume Name"],                                        True),
    ("uae_price",            "NUMERIC(12,2)", ["UAE Price"],                                           True),
    ("asia_price",           "NUMERIC(12,2)", ["Asia Price"],                                          True),
    ("america_price",        "NUMERIC(12,2)", ["America Price", "USA Price", "US Price"],              True),
    ("kuwait_price",         "NUMERIC(12,2)", ["Kuwait Price"],                                        True),
    ("qatar_price",          "NUMERIC(12,2)", ["Qatar Price"],                                         True),
    # comparison prices: SHOWN under each price + editable (user's request 2026-11-03)
    # real Airtable names (user's screenshot 2026-11-06): 'UAE Comparison Price', 'kuwait_comparison_price',
    # 'america_comparison_price', 'qatar_comparison_price' -> FIRST in the lists: an EMPTY Airtable column is not
    # in the download, so Item Master Save (item_edit SECTION 7) writes to the FIRST name of the list
    ("uae_comparison_price", "NUMERIC(12,2)", ["UAE Comparison Price", "UAE Compare Price",
                                               "UAE Compare At Price", "UAE Compare at price"],        True),
    ("asia_comparison_price", "NUMERIC(12,2)", ["Asia Comparison Price", "Asia Compare Price",
                                                "Asia Compare At Price"],                              True),
    ("kuwait_comparison_price", "NUMERIC(12,2)", ["kuwait_comparison_price", "Kuwait Comparison Price", "Kuwait Compare Price",
                                                  "Kuwait Compare At Price"],                          True),
    ("america_comparison_price", "NUMERIC(12,2)", ["america_comparison_price", "America Comparison Price", "America Compare Price",
                                                   "USA Comparison Price", "US Comparison Price",
                                                   "America Compare At Price"],                        True),
    ("qatar_comparison_price", "NUMERIC(12,2)", ["qatar_comparison_price", "Qatar Comparison Price", "Qatar Compare Price",
                                                 "Qatar Compare At Price"],                            True),
    ("stock_qty",            "NUMERIC(12,2)", ["Qty given in shopify", "Shopify Qty"],                False),
    ("type",                 "TEXT",          ["Type"],                                                True),
    ("category",             "TEXT",          ["Category"],                                            True),
    ("size",                 "TEXT",          ["Size"],                                                True),
    ("barcode",              "TEXT",          ["Barcode"],                                             True),
    ("top_notes",            "TEXT",          ["Top Notes", "Top Note"],                               True),
    ("middle_notes",         "TEXT",          ["Middle Notes", "Middle Note", "Heart Notes"],          True),
    ("base_notes",           "TEXT",          ["Base Notes", "Base Note"],                             True),
    ("shopify_description",  "TEXT",          ["Shopify Description", "Description"],                  False),
    ("product_name",         "TEXT",          ["Product Name"],                                        True),
    # needed by the Item Master buttons, so they never have to read Airtable (later Airtable can be removed):
    ("shopify_id",           "TEXT",          ["ShopifyID"],                                           False),
    ("image_urls",           "TEXT",          ["Image URLs"],                                          False),
    ("gift_items",           "TEXT",          ["Items in Gift Set"],                                   False),
]
# Linked Airtable fields: record ids are turned into real values while loading (SECTION 4), one per line:
#   image_urls <- "Image URLs" table, field "Name" (= the image link)   gift_items <- the linked products' Product Name
LINKED_COLS = {"image_urls": ("Image URLs", "Name"), "gift_items": (None, "Product Name")}   # None = French Inventories
# Columns OUR WEBSITE writes. "Load from Airtable" never overwrites them once our website has set them:
#   shopify_id           set by 'Create in website'        -> Airtable value only used while ours is empty
#   shopify_description  set by 'Create product description' (desc_created_at filled) -> Airtable value ignored
WEBSITE_COLS_SQL = {
    "shopify_id": "COALESCE(NULLIF(item_master.shopify_id, ''), EXCLUDED.shopify_id)",
    "shopify_description": "CASE WHEN item_master.desc_created_at IS NOT NULL THEN item_master.shopify_description "
                           "ELSE EXCLUDED.shopify_description END",
}
# fields an admin changed with 'Edit' (item_edit.py, listed in edited_fields) -> Airtable load keeps our value
for _c in item_edit.KEEP_COLS:                 # edited fields + product name rebuilt by Edit
    WEBSITE_COLS_SQL.setdefault(_c, f"CASE WHEN item_master.edited_fields ? '{_c}' THEN item_master.{_c} ELSE EXCLUDED.{_c} END")
# Airtable fields NOT saved at all (not as a column, not in airtable_fields). Old saved values are removed at start.
DROP_FIELDS = ["Item ID"]
NUMBER_COLS = {c for c, t, _, _ in FIELDS if t.startswith("NUMERIC")}
SHOWN = [c for c, _, _, shown in FIELDS if shown]              # page columns (Airtable record id is not shown)
LABELS = {"sku": "SKU", "brand": "Brand", "product_type": "Product type", "perfume_name": "Perfume name",
          "type": "Type", "category": "Category", "size": "Size", "barcode": "Barcode", "top_notes": "Top notes",
          "middle_notes": "Middle notes", "base_notes": "Base notes", "shopify_description": "Shopify description",
          "product_name": "Product name", "uae_price": "UAE price",
          "asia_price": "Asia price", "kuwait_price": "Kuwait price", "america_price": "America price",
          "qatar_price": "Qatar price", "uae_comparison_price": "UAE comparison",
          "asia_comparison_price": "Asia comparison", "kuwait_comparison_price": "Kuwait comparison",
          "america_comparison_price": "America comparison", "qatar_comparison_price": "Qatar comparison"}
SEARCH_COLS = ["sku", "brand", "perfume_name", "product_name", "barcode", "fi_record_id"]

# FILTER like the Competitor table (2026-12-25, user: "in item master use same filter section as competitor table"):
# same Filter button / panel / fields / Quick links (competitors_page FILTER_FIELDS), only the columns are named for
# this page: im. = item_master, ct. = competitor_table (same product = same fi_record_id; price status, competitor
# shops, least / suggested price and fragrantsouq.com come from the Competitor table).
def _ct(sql):
    """Competitor table price SQL -> with 'ct.' before its columns (item_master has a uae_price too)."""
    return re.sub(r"\b(suggested_price|uae_price|least_priced_website|our_link)\b", r"ct.\1", sql)


IM_FILTER_FIELDS = {k: dict(v) for k, v in competitors_page.FILTER_FIELDS.items()}
IM_FILTER_FIELDS["price"]["sql"] = {k: _ct(c) for k, (_, c) in competitors_page.PRICE_FILTERS.items()}
IM_FILTER_FIELDS["website"]["sql"] = {k: _ct(c) for k, c in IM_FILTER_FIELDS["website"]["sql"].items()}
for _k, _col in {"brand": "im.brand", "name": "im.product_name", "sku": "im.sku",
                 "uae_price": "COALESCE(ct.uae_price, im.uae_price)",      # = the UAE price shown on the card
                 "least": "ct.least_price", "suggested": "ct.suggested_price", "site": "ct.least_priced_website"}.items():
    IM_FILTER_FIELDS[_k]["col"] = _col

PER_PAGE = 50
SETTING_KEY = "item_master"                 # app_settings row with the last load summary


# ============================================================ SECTION 2: table (created / new columns added automatically)
IM_CREATE = ("""
CREATE TABLE IF NOT EXISTS item_master (
    fi_record_id     TEXT PRIMARY KEY,          -- Airtable French Inventories record id (rec...)
    brand_airtable_id TEXT,                     -- Airtable record id of the linked Brand (brand_sku.py)
    loaded_at        TIMESTAMP DEFAULT NOW()    -- when this row was last copied from Airtable
);
""" + "".join(f"ALTER TABLE item_master ADD COLUMN IF NOT EXISTS {c} {t};\n" for c, t, _, _ in FIELDS)
    + "CREATE INDEX IF NOT EXISTS item_master_sku ON item_master (sku);\n"
    # fields that are not kept any more (DROP_FIELDS): old column + old values inside airtable_fields removed
    + "ALTER TABLE item_master DROP COLUMN IF EXISTS item_id;\n"
    # when 'Create product description' (description_gen.py) wrote shopify_description -> Load keeps it
    + "ALTER TABLE item_master ADD COLUMN IF NOT EXISTS desc_created_at TIMESTAMP;\n"
    # 'website' = made with Item Master -> Create a new item (item_create.py) -> Load from Airtable never deletes it
    + "ALTER TABLE item_master ADD COLUMN IF NOT EXISTS source TEXT;\n"
    # {column: who} of fields an admin changed with 'Edit' (item_edit.py) -> Load from Airtable keeps them
    + item_edit.EDIT_SQL + "\n")

# ---- DATABASE REDESIGN step 1a (2026-11-19, user: "reduce data redundancy, one field once in the database"):
# item_master.airtable_fields (raw JSON copy of every Airtable field = the same values as the normal columns) is removed.
# Runs ONCE (only while the column still exists): 1 full backup table item_master_backup_20261119 (undo = copy back),
# 2 the only value used from it (linked Brand record id, brand_sku.py) -> own column brand_airtable_id, 3 column dropped.
REDESIGN_1A_SQL = """
ALTER TABLE item_master ADD COLUMN IF NOT EXISTS brand_airtable_id TEXT;
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM information_schema.columns
             WHERE table_name = 'item_master' AND column_name = 'airtable_fields') THEN
    IF to_regclass('item_master_backup_20261119') IS NULL THEN
      CREATE TABLE item_master_backup_20261119 AS SELECT * FROM item_master;
      RAISE NOTICE '[REDESIGN-1A] backup item_master_backup_20261119 made';
    END IF;
    UPDATE item_master SET brand_airtable_id = airtable_fields->'Brand'->>0
     WHERE brand_airtable_id IS NULL AND jsonb_typeof(airtable_fields->'Brand') = 'array';
    ALTER TABLE item_master DROP COLUMN airtable_fields;
    RAISE NOTICE '[REDESIGN-1A] item_master.airtable_fields removed (brand record id kept in brand_airtable_id)';
  END IF;
END $$;
"""
IM_CREATE += REDESIGN_1A_SQL


def create_table(cur):
    """Run IM_CREATE (table + new columns) - but NOT after the database v2 move (2026-12-03, database v2 to
    production): item_master is then a VIEW on the new tables (newdb.py SECTION 3i), there are no columns to add.
    Returns True when the old table was checked."""
    import newdb
    if newdb.item_master_moved(cur):
        return False
    cur.execute(IM_CREATE)
    return True


SETTINGS_CREATE = """
CREATE TABLE IF NOT EXISTS app_settings (
    key TEXT PRIMARY KEY, value TEXT, updated_by TEXT, updated_at TIMESTAMP DEFAULT NOW()
);
"""


# ============================================================ SECTION 3: Airtable value -> text / number
def name_key(s):
    """'UAE Comparison Price' / 'uae_comparison price' -> 'uaecomparisonprice' (for finding field names)."""
    return re.sub(r"[^a-z0-9]", "", str(s).lower())


def is_record_id(v):
    """Airtable linked-record id, e.g. 'recAbC123...' (17 characters)."""
    return isinstance(v, str) and len(v) == 17 and v.startswith("rec")


def to_text(v):
    """Any Airtable value -> text. Lists (multi-select, lookups) are joined with ', '."""
    if v is None:
        return None
    if isinstance(v, list):
        parts = [to_text(x) for x in v]
        v = ", ".join(p for p in parts if p)
    elif isinstance(v, dict):                   # AI field / button / attachment -> its value, name or url
        v = v.get("value") or v.get("label") or v.get("name") or v.get("url") or json.dumps(v)
    v = str(v).strip()
    return v or None


def to_number(v):
    """Airtable number / currency / lookup / text like 'AED 1,250' -> number (None when not a number)."""
    if isinstance(v, list):
        v = v[0] if v else None
    if isinstance(v, bool) or v in (None, ""):
        return None
    try:
        n = float(re.sub(r"[^0-9.\-]", "", v) if isinstance(v, str) else v)
    except (TypeError, ValueError):
        return None
    if math.isnan(n) or abs(n) >= 1e10:         # does not fit NUMERIC(12,2) -> typing mistake in Airtable
        return None
    return round(n, 2)


# Columns that do NOT have to come from Airtable (2026-11-06, user asked why the page warned "Not found in Airtable:
# kuwait_comparison_price, america_comparison_price, qatar_comparison_price"): the comparison prices are loaded once
# from SHOPIFY (shopify_prices.py) and then edited in Item Master -> a missing Airtable field is normal for them:
# no warning on the page (still written in the log), and an Airtable field with that name is still used if it exists.
NOT_FROM_AIRTABLE = {"uae_comparison_price", "asia_comparison_price", "kuwait_comparison_price",
                     "america_comparison_price", "qatar_comparison_price"}


def pick_fields(seen_names):
    """Column -> real Airtable field name, using the names seen in the downloaded records.
    Returns (found {column: airtable name}, missing [column, ...])."""
    by_key = {name_key(n): n for n in seen_names}
    found, missing = {}, []
    for col, _, names, _ in FIELDS:
        real = next((by_key[name_key(n)] for n in names if name_key(n) in by_key), None)
        if real:
            found[col] = real
        else:
            missing.append(col)
    return found, missing


# ============================================================ SECTION 4: load (Airtable -> item_master)
_load_lock = threading.Lock()
_hooks = {}                                  # filled by init() from app.py (SECTION 8)


def save_summary(summary):
    """Last load result -> app_settings 'item_master' (shown on the page, survives a restart)."""
    conn = _hooks["connect"]()
    try:
        cur = conn.cursor()
        cur.execute(SETTINGS_CREATE)
        cur.execute("""INSERT INTO app_settings (key, value, updated_by, updated_at) VALUES (%s, %s, %s, NOW())
                       ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_by = EXCLUDED.updated_by,
                       updated_at = NOW()""", (SETTING_KEY, json.dumps(summary), summary.get("by")))
        conn.commit()
    finally:
        conn.close()


def read_summary(cur):
    """Last load result from app_settings, or {} when it never ran."""
    cur.execute(SETTINGS_CREATE)
    cur.execute("SELECT value FROM app_settings WHERE key = %s", (SETTING_KEY,))
    row = cur.fetchone()
    try:
        return json.loads((row["value"] if isinstance(row, dict) else row[0]) or "{}") if row else {}
    except ValueError:
        return {}


def load_all(by="auto", only_brands=None):
    """Copy EVERY French Inventories record (all fields) from Airtable into item_master.
    1. brand record id -> brand name (Brand is a linked field)
    2. all records, all fields (Airtable only sends fields that are not empty)
    3. find the real field name for each column (FIELDS), list the ones not found
    4. save 500 at a time (new = insert, existing = update); records gone from Airtable are deleted
    Returns the summary (also saved in app_settings 'item_master'). Only one load at a time.
    only_brands = list of brand names -> only those brands' products are saved, nothing is deleted
    (Item Master -> Brands -> Refresh one brand)."""
    # database v2 step 6 (2026-12-03, user's choice for production: Airtable -> Item Master "off"): once Item Master
    # is in the new tables there is no Airtable load into it (design open decision "Airtable after migration").
    conn = _hooks["connect"]()
    try:
        import newdb
        moved = newdb.item_master_moved(conn.cursor())
    finally:
        conn.close()
    if moved:
        log("[ITEM-MASTER] Load from Airtable is OFF: Item Master is in the new tables (database v2)")
        return {"skipped": "Load from Airtable is off: Item Master moved to the new tables (database v2)"}
    if not _load_lock.acquire(blocking=False):
        log("[ITEM-MASTER] A load is already running -> not started again")
        return {"error": "already running"}
    started = time.time()
    summary = {"by": by, "started": datetime.utcnow().isoformat(timespec="seconds") + "Z", "running": True}
    try:
        h = _hooks
        log(f"[ITEM-MASTER] Load from Airtable started (by {by})")
        brand_names = {}
        for r in h["read_airtable"](h["brands_table"], {"fields[]": [h["brands_name_field"]]}):
            name = to_text(r.get("fields", {}).get(h["brands_name_field"]))
            if name:
                brand_names[r["id"]] = name
        log(f"[ITEM-MASTER] {len(brand_names)} brand names read")

        recs = h["read_airtable"](h["fi_table"], {})          # no fields[] -> every field
        log(f"[ITEM-MASTER] {len(recs)} French Inventories records downloaded")
        if not recs:
            raise RuntimeError("Airtable returned 0 records - nothing changed")

        seen = set()
        for rec in recs:
            seen.update(rec.get("fields", {}).keys())
        found, missing = pick_fields(seen)

        # linked fields -> real values: {column: {record id: value}}
        linked = {}
        for col, (table, field) in LINKED_COLS.items():
            if col not in found:
                continue
            if table is None:                                  # links to other French Inventories products
                linked[col] = {r["id"]: to_text(r.get("fields", {}).get(field)) for r in recs}
            else:
                try:
                    linked[col] = {r["id"]: to_text(r.get("fields", {}).get(field))
                                   for r in h["read_airtable"](table, {"fields[]": [field]})}
                except Exception as ex:                        # table missing / no access -> ids are kept
                    log(f"[ITEM-MASTER] Could not read Airtable table '{table}' ({str(ex)[:120]}) -> {col} keeps record ids")
                    linked[col] = {}
            log(f"[ITEM-MASTER] {col}: {len(linked[col])} linked records read to turn ids into values")
        log("[ITEM-MASTER] Fields used: " + ", ".join(f"{c}<-'{n}'" for c, n in found.items()))
        optional = [c for c in missing if c in NOT_FROM_AIRTABLE]
        if optional:
            log(f"[ITEM-MASTER] Not in Airtable (normal - come from Shopify / Item Master): {', '.join(optional)}")
        missing = [c for c in missing if c not in NOT_FROM_AIRTABLE]
        if missing:
            log(f"[ITEM-MASTER] NOT FOUND in Airtable: {', '.join(missing)} -> add the real field name in "
                f"item_master.py FIELDS. Airtable field names seen: {', '.join(sorted(seen))}")

        cols = [c for c, _, _, _ in FIELDS]
        rows, linked_warned = [], set()
        for rec in recs:
            f = rec.get("fields", {})
            vals = []
            for col in cols:
                v = f.get(found[col]) if col in found else None
                if col == "brand" and isinstance(v, list) and v and is_record_id(v[0]):
                    v = [brand_names.get(b, b) for b in v]            # linked brand -> brand name
                elif col in LINKED_COLS:                                # image links / gift items: one per line
                    items = v if isinstance(v, list) else ([] if v in (None, "") else [v])
                    items = [linked.get(col, {}).get(x) or x if is_record_id(x) else to_text(x) for x in items]
                    vals.append("\n".join(i for i in items if i) or None)
                    continue
                elif isinstance(v, list) and v and is_record_id(v[0]) and col not in linked_warned:
                    linked_warned.add(col)
                    log(f"[ITEM-MASTER] '{found[col]}' is a linked field -> record ids saved, not names")
                vals.append(to_number(v) if col in NUMBER_COLS else to_text(v))
            b = f.get("Brand")                            # linked Brand record id (brand_sku.py), no raw copy
            brand_rec = b[0] if isinstance(b, list) and b and is_record_id(b[0]) else None
            rows.append((rec["id"], brand_rec, *vals))

        if only_brands:                               # Brands page -> Refresh one brand: only its products
            wanted = {b.strip().lower() for b in only_brands}
            bi = 2 + cols.index("brand")                 # row = (record id, brand record id, *columns)
            rows = [r for r in rows if (r[bi] or "").strip().lower() in wanted]
            log(f"[ITEM-MASTER] Only brands {sorted(wanted)}: {len(rows)} products to save")
        conn = h["connect"]()
        try:
            cur = conn.cursor()
            create_table(cur)
            cur.execute(DELETED_CREATE)                  # deleted on the Item Master page -> NOT loaded again
            cur.execute("SELECT fi_record_id FROM item_master_deleted")
            gone = {r[0] for r in cur.fetchall()}
            if gone:
                before = len(rows)
                rows = [r for r in rows if r[0] not in gone]
                log(f"[ITEM-MASTER] {before - len(rows)} products skipped: deleted on the Item Master page")
            conn.commit()
            sql = (f"INSERT INTO item_master (fi_record_id, brand_airtable_id, {', '.join(cols)}, loaded_at) VALUES %s "
                   f"ON CONFLICT (fi_record_id) DO UPDATE SET brand_airtable_id = EXCLUDED.brand_airtable_id, "
                   + ", ".join(f"{c} = {WEBSITE_COLS_SQL.get(c, 'EXCLUDED.' + c)}" for c in cols) + ", loaded_at = NOW()")
            template = "(" + ", ".join(["%s"] * (len(cols) + 2)) + ", NOW())"
            for i in range(0, len(rows), 500):
                execute_values(cur, sql, rows[i:i + 500], template=template)
                conn.commit()
                log(f"[ITEM-MASTER] Saved {min(i + 500, len(rows))}/{len(rows)}")
            # products deleted in Airtable -> deleted here too (only after a full download of ALL brands)
            deleted = 0
            if not only_brands:
                cur.execute("DELETE FROM item_master WHERE NOT (fi_record_id = ANY(%s)) "
                            "AND COALESCE(source, '') <> 'website'", ([r[0] for r in rows],))   # our own new items stay
                deleted = cur.rowcount
            conn.commit()
        finally:
            conn.close()

        summary.update(products=len(rows), deleted=deleted, missing=missing, found=found,
                       seconds=round(time.time() - started, 1))
        log(f"[ITEM-MASTER] Done: {len(rows)} products saved, {deleted} deleted (gone from Airtable), "
            f"{summary['seconds']}s")
    except Exception as ex:
        summary["error"] = str(ex)[:300]
        log(f"[ITEM-MASTER] ERROR: {summary['error']}")
    finally:
        summary["running"] = False
        summary["finished"] = datetime.utcnow().isoformat(timespec="seconds") + "Z"
        try:
            save_summary(summary)
        except Exception as ex:
            log(f"[ITEM-MASTER] Could not save the summary: {ex}")
        _load_lock.release()
    return summary


def start_load(by):
    """Run load_all() in the background. False when a load is already running."""
    if _load_lock.locked():
        return False
    threading.Thread(target=load_all, args=(by,), daemon=True, name="item-master-load").start()
    return True


# ============================================================ SECTION 5: no automatic load
# Loading happens ONLY from the admin button or /item-master/load?secret=... (no daily background load).


# ============================================================ SECTION 6: page HTML
IM_HTML = """<!doctype html><html><head><title>Item Master - Competitors</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
{# Same look as the Competitor table cards (competitors_page.py SECTION 6a) #}
<style>
 :root{--bg:#1c1b19;--card:#252420;--line:#3a3833;--text:#f2efe9;--muted:#a9a397;--gold:#d8b76e;--grey:#8b877f}
 *{box-sizing:border-box}
 body{margin:0;background:var(--bg);color:var(--text);font-family:Roboto,-apple-system,Segoe UI,Arial,sans-serif}
 .page{max-width:none;margin:0 auto;padding:22px 18px 40px}   /* FULL WIDTH (2026-12-18, user: "i want to change the whole competitor system's with as full size"): no 920px limit */
 h1{font-size:26px;margin:4px 0 18px}
 .topbar{display:flex;justify-content:space-between;align-items:baseline;gap:12px;flex-wrap:wrap}
 .who{color:var(--muted);font-size:14px} .who b{color:var(--text)} .who a{color:var(--gold)}
 {{ nav_css|safe }}
 .bar{display:flex;gap:8px;margin:14px 0 6px;flex-wrap:wrap}
 .bar input{flex:1;min-width:0;background:var(--card);color:var(--text);border:1px solid var(--line);
            border-radius:12px;padding:13px 14px;font-size:16px}
 /* only the Go button is gold (the Filter panel has its own buttons) */
 .bar > button[type=submit]{background:#f2d675;color:#1c1b19;border:0;border-radius:12px;padding:0 18px;
            font-size:16px;font-weight:600;cursor:pointer;min-height:48px}
 .bar select{max-width:100%}
 /* Filter button + panel: same as the Competitor table (competitors_page.FILTER_CSS) */
@@FILTER_CSS@@
 .info{color:var(--muted);font-size:14px;margin:6px 2px 14px;display:flex;justify-content:space-between;
       align-items:center;gap:12px;flex-wrap:wrap}
 .info b{color:var(--text)} .warn{color:#e0a36c} .err{color:#e0806c} .ok{color:#8cc58c}
 /* ---- product card ---- */
 .card{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:16px 18px;margin-bottom:12px}
 .title{font-size:18px;font-weight:600;margin-bottom:6px;line-height:1.35}
 /* title left, our fragrantsouq.com link right (link from competitor_table.our_link) */
 .titlerow{display:flex;justify-content:space-between;align-items:flex-start;gap:16px}
 .titlerow .title{flex:1 1 auto;min-width:0}               /* title takes all the free space on the left */
 .ourlink{text-align:right;font-size:15px;font-weight:500;flex:0 0 auto;white-space:nowrap}
 .ourlink a{color:var(--gold);text-underline-offset:3px}
 .ourlink .nolink{color:var(--muted);font-size:14px}
 .ourlink .out{color:#e0806c;font-size:13px;margin-bottom:3px}
 .ourlink .stockqty{color:var(--muted);font-size:13px;margin-top:3px}     /* "Stock 7" under the fragrantsouq.com link */
 @media (max-width:640px){ .titlerow{flex-direction:column} .ourlink{max-width:100%;text-align:left} }
 .meta{color:var(--muted);font-size:14px;margin-top:4px}
 .meta b{color:var(--text);font-weight:600}
 /* gold box: product type | type | category | size | perfume name (like the least-price box) */
 .facts{display:flex;flex-wrap:wrap;gap:10px 28px;margin:12px 0 2px;padding:10px 14px;border:1px solid #f2d675;border-radius:12px}
 .plabel{color:var(--muted);font-size:13px}
 .pval{font-size:17px;font-weight:600;margin-top:2px}
 .pval.gold{color:#f2d675}
 /* prices row: UAE | Asia | Kuwait | America | Qatar */
 .prices{display:flex;flex-wrap:wrap;gap:10px 28px;margin:10px 0 2px;padding:8px 14px;border:1px solid var(--line);border-radius:12px}
@@SP_CSS@@
 .prices .cmp{margin-top:6px;font-size:12px} .prices .cmpval{font-size:14px;font-weight:500;color:var(--muted)}
 /* one section per line: notes, description (like one competitor shop) */
 .shop{border-top:1px solid var(--line);margin-top:12px;padding-top:10px}
 .notes{display:grid;grid-template-columns:repeat(3,1fr);gap:12px}
 .notes .pval{font-size:15px;font-weight:500;line-height:1.4}
 @media (max-width:640px){ .notes{grid-template-columns:1fr} }
@@DESC_CSS@@
@@WEB_CSS@@
@@EDIT_CSS@@
@@STOCK_CSS@@
 /* button row: Create in website first (left), Create product description (right), messages on their own line */
 .btnrow{display:flex;flex-wrap:wrap;justify-content:flex-end;align-items:center;gap:8px;margin-top:8px}
 .btnrow .desc-btn{margin:0}
 .btnrow .web-btn{order:1}
 .btnrow .desc-btn:not(.web-btn){order:2}
 .btnrow .desc-msg{order:3;flex-basis:100%;text-align:right;margin-top:0}
 .btnrow .desc-msg:empty{display:none}
 @media (max-width:640px){ .btnrow{justify-content:flex-start} .btnrow .desc-msg{text-align:left} }
 .none{color:var(--grey)}
 .date{color:var(--grey);font-size:13px;margin-top:10px}
 .empty{background:var(--card);border:1px dashed var(--line);border-radius:16px;padding:28px 20px;text-align:center;color:var(--muted)}
 .pager{display:flex;justify-content:space-between;align-items:center;margin-top:16px;color:var(--muted)}
 .pbtn{background:#f2d675;color:#1c1b19;text-decoration:none;border-radius:12px;padding:12px 18px;font-weight:600}
 .pbtn.off{visibility:hidden}
@@SORT_CSS@@
</style></head><body><div class="page">
<div class="topbar"><h1>Item Master</h1>
  {% if g.user %}<span class="who">Logged in as <b>{{ g.user }}</b> · <a href="/logout">Log out</a></span>{% endif %}</div>
{{ nav_html|safe }}

<form class="bar" method="get" action="/item-master">
  <input name="q" value="{{ q }}" placeholder="Filter by SKU, brand, perfume name, product name, barcode">
  {# Sort by: sort_option.py SORT_HTML #}
  {# Filter: same button + panel as the Competitor table (competitors_page.FILTER_PANEL / FILTER_JS) #}
  <button type="button" class="fbtn {% if conds %}on{% endif %}" onclick="toggleFilter()">
    &#9776; {% if conds %}{{ filt_labels }}{% else %}Filter{% endif %}
  </button>
  @@SORT_HTML@@
  <button type="submit">Go</button>
  {% if q or conds or sorts %}<a class="clear" href="/item-master">Clear</a>{% endif %}
@@FILTER_PANEL@@
  <datalist id="brandlist">{% for b in brands %}<option value="{{ b }}">{% endfor %}</datalist>
  <datalist id="complist">{% for c in competitors %}<option value="{{ c }}">{% endfor %}</datalist>
</form>

<div class="info">
  <span><b>{{ total }}</b> products{% if q %} matching "{{ q }}"{% endif %}{% if conds %} that match this filter{% endif %}.
    {% if last.finished %}Last loaded from Airtable {{ last.finished|replace('T', ' ')|replace('Z', ' UTC') }}
      ({{ last.by }}){% elif not last.running %}Never loaded from Airtable yet.{% endif %}
    {% if running %}<span class="ok">Loading from Airtable now ... reload this page in a minute.</span>{% endif %}
    {% if last.error %}<span class="err">Last load failed: {{ last.error }}</span>{% endif %}
    {% if msg %}<span class="ok">{{ msg }}</span>{% endif %}</span>
  @@SP_BUTTON@@
  {# "Load from Airtable now" button REMOVED - load only with /item-master/load?secret=XXX #}
</div>
{% set warn_missing = (last.missing or [])|reject('in', not_from_airtable)|list %}
{% if warn_missing %}<div class="info warn">Not found in Airtable (left empty): {{ warn_missing|join(', ') }}
  - tell Claude the real Airtable field names.</div>{% endif %}

{# one card per product. Stock qty is NOT on the page (database only); comparison prices are under the prices #}
{% for r in rows %}
<div class="card">
  <div class="titlerow">
    <div class="title">{{ r.product_name or r.perfume_name or r.sku or r.fi_record_id }}</div>
    {# our product page on fragrantsouq.com - same link as on the Competitor table card #}
    <div class="ourlink">
      {% if r.our_link and r.our_stock == false %}<div class="out">Out of stock</div>{% endif %}
      {% if r.our_link %}<a href="{{ r.our_link }}" target="_blank" title="{{ r.our_title or r.our_link }}">View on fragrantsouq.com &#8599;</a>
      {# stock NUMBER on our website (same as the Competitor table card; from Shopify admin via load-our-links / Refresh) #}
      @@STOCK_HTML@@
      {% else %}<span class="nolink">Not on fragrantsouq.com</span>{% endif %}
      {# admins: the 2 buttons on ONE line - [Create in website] [Create product description], messages below #}
      <div class="btnrow">
      {# Edit - every field except product title + SKU (item_edit.py EDIT_BTN) #}
      @@EDIT_BTN@@
      {# Create product description (description_gen.py DESC_HTML) #}
      @@DESC_HTML@@
      {# Create in website - only ON when there is a description (shopify_create.py WEB_HTML) #}
      @@WEB_HTML@@
      </div>
      {# QA FIX M6 (2026-12-02): who changed this product, when, old -> new (audit.py, page /history) #}
      {% if can('history.view') %}<a href="/history?record={{ r.fi_record_id|urlencode }}" target="_blank" style="font-size:13px">Change history</a>{% endif %}
    </div>
  </div>
  <div class="meta">{% if r.brand %}Brand <b>{{ r.brand }}</b>{% endif %}{% if r.brand and r.sku %} · {% endif %}{% if r.sku %}SKU <b>{{ r.sku }}</b>{% endif %}{% if r.barcode and (r.brand or r.sku) %} · {% endif %}{% if r.barcode %}Barcode <b>{{ r.barcode }}</b>{% endif %}</div>

  <div class="facts">
    <div><div class="plabel">Perfume name</div><div class="pval gold">{{ r.perfume_name or '-' }}</div></div>
    <div><div class="plabel">Product type</div><div class="pval">{{ r.product_type or '-' }}</div></div>
    <div><div class="plabel">Type</div><div class="pval">{{ r.type or '-' }}</div></div>
    <div><div class="plabel">Category</div><div class="pval">{{ r.category or '-' }}</div></div>
    <div><div class="plabel">Size</div><div class="pval">{{ r.size or '-' }}</div></div>
  </div>

  {# our prices (Shopify markets). UAE = competitor_table price when there is one (automatic prices) #}
  <div class="prices">
    {% for c in ['uae_price', 'asia_price', 'kuwait_price', 'america_price', 'qatar_price'] %}
    {% set cc = c.replace('_price', '_comparison_price') %}
    <div><div class="plabel">{{ labels[c] }}</div><div class="pval">{% if r[c] is not none %}{{ '{:,.2f}'.format(r[c]) }}{% else %}<span class="none">-</span>{% endif %}</div>
      {# its comparison price (Shopify "compare at"), under the price #}
      <div class="plabel cmp">{{ labels[cc] }}</div><div class="pval cmpval">{% if r[cc] is not none %}{{ '{:,.2f}'.format(r[cc]) }}{% else %}<span class="none">-</span>{% endif %}</div></div>
    {% endfor %}
  </div>

  <div class="shop notes">
    <div><div class="plabel">Top notes</div><div class="pval">{{ r.top_notes or '' }}{% if not r.top_notes %}<span class="none">-</span>{% endif %}</div></div>
    <div><div class="plabel">Middle notes</div><div class="pval">{{ r.middle_notes or '' }}{% if not r.middle_notes %}<span class="none">-</span>{% endif %}</div></div>
    <div><div class="plabel">Base notes</div><div class="pval">{{ r.base_notes or '' }}{% if not r.base_notes %}<span class="none">-</span>{% endif %}</div></div>
  </div>

  {# the Edit boxes, hidden until Edit is clicked (item_edit.py EDIT_FORM) #}
  @@EDIT_FORM@@
  {# Airtable record id (fi_record_id) is NOT shown - it is only in the database #}
  {% if r.loaded_at %}<div class="date">Loaded {{ r.loaded_at.strftime('%d %b, %H:%M') }}</div>{% endif %}
</div>
{% endfor %}
{% if not rows %}<div class="empty">No products{% if not total and not q %} - load from Airtable first{% endif %}.</div>{% endif %}

{% if pages > 1 %}
<div class="pager">
  <a class="pbtn {{ '' if page > 1 else 'off' }}" href="?q={{ q|urlencode }}&{{ filt_qs }}{{ sort_qs }}&page={{ page - 1 }}">&larr; Previous</a>
  <span>Page {{ page }} of {{ pages }}</span>
  <a class="pbtn {{ '' if page < pages else 'off' }}" href="?q={{ q|urlencode }}&{{ filt_qs }}{{ sort_qs }}&page={{ page + 1 }}">Next &rarr;</a>
</div>
{% endif %}
@@EDIT_OPTS@@
<script>
@@DESC_JS@@
@@WEB_JS@@
@@EDIT_JS@@
@@STOCK_JS@@
@@SP_JS@@
@@SORT_JS@@
@@FILTER_JS@@
</script>
</div></body></html>"""
# card parts from description_gen.py (button, its look and its script)
IM_HTML = (IM_HTML.replace("@@DESC_HTML@@", description_gen.DESC_HTML).replace("@@DESC_CSS@@", description_gen.DESC_CSS)
           .replace("@@DESC_JS@@", description_gen.DESC_JS)
           .replace("@@WEB_HTML@@", shopify_create.WEB_HTML).replace("@@WEB_CSS@@", shopify_create.WEB_CSS)
           .replace("@@WEB_JS@@", shopify_create.WEB_JS)
           .replace("@@EDIT_BTN@@", item_edit.EDIT_BTN).replace("@@EDIT_FORM@@", item_edit.EDIT_FORM)
           .replace("@@EDIT_CSS@@", item_edit.EDIT_CSS).replace("@@EDIT_JS@@", item_edit.EDIT_JS)
           # Edit our stock -> Shopify (stock_edit.py SECTION 2)
           .replace("@@STOCK_CSS@@", stock_edit.STOCK_CSS).replace("@@STOCK_JS@@", stock_edit.STOCK_JS)
           .replace("@@STOCK_HTML@@", stock_edit.stock_html("r.fi_record_id", "stockqty"))
           .replace("@@EDIT_OPTS@@", item_edit.EDIT_OPTS)
           # Load prices from Shopify (shopify_prices.py SECTION 5)
           .replace("@@SP_BUTTON@@", shopify_prices.SP_BUTTON).replace("@@SP_CSS@@", shopify_prices.SP_CSS)
           .replace("@@SP_JS@@", shopify_prices.SP_JS)
           # Sort by (sort_option.py)
           .replace("@@SORT_HTML@@", sort_option.SORT_HTML).replace("@@SORT_CSS@@", sort_option.SORT_CSS)
           .replace("@@SORT_JS@@", sort_option.SORT_JS)
           # Filter: same as the Competitor table (competitors_page.py FILTER_CSS / FILTER_PANEL / FILTER_JS)
           .replace("@@FILTER_CSS@@", competitors_page.FILTER_CSS).replace("@@FILTER_JS@@", competitors_page.FILTER_JS)
           .replace("@@FILTER_PANEL@@", competitors_page.FILTER_PANEL.replace("@@BASE@@", "?")))


# ============================================================ SECTION 7: routes
_table_ready = False


def ensure_table(conn):
    """Create item_master / add new columns ONCE after each start (not on every page view: ALTER TABLE locks it)."""
    global _table_ready
    if not _table_ready:
        old = create_table(conn.cursor())
        conn.commit()
        _table_ready = True
        log("[ITEM-MASTER] Table item_master ready" if old else
            "[ITEM-MASTER] Item Master uses the NEW tables (core.products ...; old table = item_master_old)")


@item_master_bp.route("/item-master")
def item_master_page():
    """The Item Master page: search + 50 per page. Stock qty is not selected at all."""
    q = request.args.get("q", "").strip()
    conds = competitors_page.read_filters(request.args, IM_FILTER_FIELDS)   # Filter panel rows (like Competitor table)
    sorts = sort_option.read_sort(request.args)            # Sort box levels (sort_option.py)
    order = sort_option.order_sql(sorts, {"sku": "im.sku", "brand": "im.brand", "perfume": "im.perfume_name",
                                                   "name": "im.product_name"},
                                  "LOWER(im.brand), LOWER(im.product_name)")   # default = brand, then name
    try:
        page = max(1, int(request.args.get("page", "1")))
    except ValueError:
        page = 1
    rows, total, last, counts, edit_opts, brands = [], 0, {}, {}, {}, []
    conn = _hooks["connect"]()
    try:
        cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        ensure_table(conn)
        counts = competitors_page.tab_counts(cur)          # numbers in the Competitors menu
        where, params = "", []
        if q:
            # EVERY typed word must be somewhere in SKU / brand / names / barcode, any order (2026-11-04: the whole
            # sentence had to match exactly -> 'Abdul Samad Al Qurashi Body Oud Berries' missed the 30 ml CPO product)
            terms = competitors_page.multi_terms(q)
            if terms:                                      # "SKU1, SKU2, ..." -> any of them (2026-11-23)
                w_sql, params = competitors_page.multi_where(terms, SEARCH_COLS, prefix="im.")
                where = "WHERE " + w_sql
                print(f"[ITEM-MASTER] search: {len(terms)} SKUs / words separated by commas", flush=True)
            else:
                words = q.split()[:8]
                allcols = "CONCAT_WS(' ', " + ", ".join(f"im.{c}" for c in SEARCH_COLS) + ")"
                where = "WHERE " + " AND ".join(f"{allcols} ILIKE %s" for _ in words)
                params = [f"%{w}%" for w in words]
        # our fragrantsouq.com link comes from competitor_table (same product = same Airtable record id)
        cur.execute("SELECT to_regclass('competitor_table') IS NOT NULL AS ok")
        has_ct = cur.fetchone()["ok"]
        # Filter panel (2026-12-25, like the Competitor table): needs competitor_table for its price / shop fields
        if conds and has_ct:
            fw, fp = competitors_page.filter_sql(conds, IM_FILTER_FIELDS, prefix="ct.")
            if fw:
                where = (where + " AND " if where else "WHERE ") + " AND ".join(fw)
                params = list(params) + fp
        elif conds:
            log("[ITEM-MASTER] Filter ignored: competitor_table does not exist yet")
            conds = []
        cur.execute("SELECT DISTINCT brand FROM item_master WHERE brand IS NOT NULL AND brand <> '' ORDER BY brand")
        brands = [r["brand"] for r in cur.fetchall()]       # suggestions in the filter's Brand box
        # competitor_table has one row per product (unique fi_record_id) -> joining it never changes the count
        count_join = "LEFT JOIN competitor_table ct ON ct.fi_record_id = im.fi_record_id" if has_ct and conds else ""
        cur.execute(f"SELECT COUNT(*) AS n FROM item_master im {count_join} {where}", params)
        total = cur.fetchone()["n"]
        if has_ct:
            link_cols = "ct.our_link, ct.our_title, ct.our_stock"
            # stock NUMBER on fragrantsouq.com (competitor_table.our_stock_qty, Shopify admin) - column made by load-our-links
            cur.execute("SELECT COUNT(*) AS n FROM information_schema.columns "
                        "WHERE table_name = 'competitor_table' AND column_name = 'our_stock_qty'")
            link_cols += ", ct.our_stock_qty" if cur.fetchone()["n"] else ", NULL AS our_stock_qty"
            link_join = "LEFT JOIN competitor_table ct ON ct.fi_record_id = im.fi_record_id"
        else:                                              # competitor table not created yet -> no links
            link_cols, link_join = "NULL AS our_link, NULL AS our_title, NULL AS our_stock, NULL AS our_stock_qty", ""
        cols = ["im." + c for c in SHOWN]
        if link_join:                                      # our current UAE price: automatic prices change
            cols[SHOWN.index("uae_price")] = "COALESCE(ct.uae_price, im.uae_price) AS uae_price"   # competitor_table
        cur.execute(f"SELECT im.fi_record_id, im.loaded_at, {', '.join(cols)}, "
                    f"(COALESCE(im.shopify_description, '') <> '') AS has_desc, "     # button asks before replacing
                    f"(TRIM(CONCAT(im.top_notes, im.middle_notes, im.base_notes)) <> '') AS has_notes, "  # no notes -> description button off
                    f"{link_cols} FROM item_master im {link_join} {where} "
                    f"ORDER BY {order} LIMIT %s OFFSET %s",
                    params + [PER_PAGE, (page - 1) * PER_PAGE])
        rows = cur.fetchall()
        last = read_summary(cur)
        if can("items.edit") and rows:                            # pick lists of the Edit boxes (item_edit.py)
            edit_opts = item_edit.load_options(cur)
    finally:
        conn.close()
    pages = max(1, math.ceil(total / PER_PAGE))
    log(f"[ITEM-MASTER] Page shown to {g.get('user')}: search {q!r}, page {page}/{pages}, {total} products")
    return render_template_string(
        IM_HTML, nav_html=competitors_page.render_nav("item", "im-list", counts), nav_css=competitors_page.NAV_CSS,
        rows=rows, total=total, q=q, page=page, pages=pages, shown=SHOWN, labels=LABELS, last=last, not_from_airtable=sorted(NOT_FROM_AIRTABLE),
        running=_load_lock.locked(), admin=can("items.edit"), msg=request.args.get("msg"), edit_opts=edit_opts,
        sorts=sorts, sort_fields=sort_option.SORT_FIELDS, sort_qs=sort_option.sort_qs(sorts),
        # Filter panel (same as the Competitor table)
        conds=conds, brands=brands, competitors=list(competitors_page.COMPETITORS),
        field_list=list(IM_FILTER_FIELDS.items()), ops=competitors_page.FILTER_OPS,
        filt_labels=competitors_page.describe_filters(conds, IM_FILTER_FIELDS),
        filt_qs=urlencode([(k, x) for f, o, v in conds for k, x in (("ff", f), ("fo", o), ("fv", v))]))


@item_master_bp.post(item_edit.SAVE_URL)
def item_master_edit():
    """Admin 'Edit' -> Save: changed fields -> item_master (+ brand / barcode -> competitor_table), Shopify (box
    ticked) and Airtable (item_edit.py SECTION 7, 2026-11-06)."""
    if not can("items.edit"):
        log(f"[ITEM-EDIT] Refused: {g.get('user')} is not an admin")
        return jsonify({"ok": False, "error": "Your role does not allow this."}), 403
    body = request.get_json(silent=True) or {}
    fid = (body.get("fi_record_id") or "").strip()
    if not fid.startswith(("rec", "new")):            # rec = from Airtable, new = Create a new item
        return jsonify({"ok": False, "error": "no product given"}), 400
    conn = _hooks["connect"]()
    try:
        ensure_table(conn)
        import audit                                    # QA FIX M6: change history (Item Master + card)
        acur = conn.cursor()
        ch_im = audit.track(acur, "item_master", "fi_record_id", fid)
        ch_ct = audit.track(acur, "competitor_table", "fi_record_id", fid)
        changed, added, err = item_edit.save_edit(conn, fid, body.get("fields") or {}, g.get("user"))
        if not err:
            ch_im.done()
            ch_ct.done()
            conn.commit()
        shopify = airtable = None
        if not err and body.get("to_shopify"):          # "Update in shopify" ticked (item_edit.py SECTION 5)
            shopify = item_edit.shopify_update(conn, fid, changed)   # changed prices only are sent
        if not err and changed:                         # also Airtable (user's choice 2026-11-06)
            try:
                airtable = item_edit.airtable_update(conn, fid, changed, _hooks.get("write_airtable"),
                                                     _hooks.get("find_brand"))
            except Exception as ex:                     # never undoes our database / Shopify
                log(f"[ITEM-AIRTABLE] {fid}: ERROR {ex}")
                airtable = {"ok": False, "error": f"Airtable not updated ({str(ex)[:120]})"}
    except Exception as ex:
        conn.rollback()
        log(f"[ITEM-EDIT] {fid}: ERROR {ex}")
        return jsonify({"ok": False, "error": str(ex)[:200]}), 500
    finally:
        conn.close()
    if err:
        return jsonify({"ok": False, "error": err}), 400
    return jsonify({"ok": True, "changed": changed, "new_options": added, "shopify": shopify, "airtable": airtable})


# ============================================================ SECTION 7a: rename / delete a pick-list option (2026-12-25)
# User: "need options to edit the selections in item master" (pencil / cross in the Edit pick lists, item_edit.py
# SECTION 2b). Rename = items.edit, Delete = items.delete.
def _after_option_rename(done, user):
    """Background: products renamed -> Shopify title (only those whose product name changed) + Airtable (as Save)."""
    conn = _hooks["connect"]()
    bad = 0
    try:
        for fid, changed in done.items():
            if "product_name" in changed:
                sh = item_edit.shopify_update(conn, fid, ["product_name"])
                if not sh.get("ok"):
                    bad += 1
                    log(f"[ITEM-OPTION] {fid}: Shopify title NOT updated: {sh.get('error')}")
            try:
                item_edit.airtable_update(conn, fid, changed, _hooks.get("write_airtable"), _hooks.get("find_brand"))
            except Exception as ex:
                log(f"[ITEM-AIRTABLE] {fid}: ERROR {ex}")
    except Exception as ex:
        log(f"[ITEM-OPTION] background ERROR {ex}")
    finally:
        conn.close()
    log(f"[ITEM-OPTION] Shopify titles done for {user}: {len(done)} products, {bad} not updated")


@item_master_bp.get(item_edit.OPTION_URL)
def item_master_option_usage():
    """How many products have this option (asked before Rename)."""
    if not (can("items.edit") or can("items.delete")):
        return jsonify({"ok": False, "error": "Your role does not allow this."}), 403
    col, value = request.args.get("field", ""), request.args.get("value", "")
    if col not in item_edit.RENAME_COLS or not value.strip():
        return jsonify({"ok": False, "error": "unknown list"}), 400
    conn = _hooks["connect"]()
    try:
        return jsonify({"ok": True, "count": item_edit.option_usage(conn.cursor(), col, value)})
    finally:
        conn.close()


@item_master_bp.post(item_edit.OPTION_URL)
def item_master_option_change():
    """Rename (everywhere) or delete (only when unused) one option of Product type / Type / Size (not Category, 2026-12-25)."""
    body = request.get_json(silent=True) or {}
    action, col = body.get("action"), body.get("field") or ""
    need = "items.edit" if action == "rename" else "items.delete" if action == "delete" else None
    if not need:
        return jsonify({"ok": False, "error": "unknown action"}), 400
    if not can(need):
        log(f"[ITEM-OPTION] Refused: {g.get('user')} has no {need}")
        return jsonify({"ok": False, "error": "Your role does not allow this."}), 403
    user = g.get("user")
    conn = _hooks["connect"]()
    try:
        ensure_table(conn)
        if action == "delete":
            err = item_edit.delete_option(conn, col, body.get("value"), user)
            if err:
                return jsonify({"ok": False, "error": err}), 400
            return jsonify({"ok": True})
        done, err = item_edit.rename_option(conn, col, body.get("old"), body.get("new"), user)
    except Exception as ex:
        conn.rollback()
        log(f"[ITEM-OPTION] ERROR {ex}")
        return jsonify({"ok": False, "error": str(ex)[:200]}), 500
    finally:
        conn.close()
    if err:
        return jsonify({"ok": False, "error": err}), 400
    titles = sum(1 for c in done.values() if "product_name" in c)
    if done:
        threading.Thread(target=_after_option_rename, args=(done, user), daemon=True).start()
    msg = f"Renamed. {len(done)} product{'s' if len(done) != 1 else ''} changed"
    msg += f"; Shopify titles of {titles} being updated in the background." if titles else "."
    return jsonify({"ok": True, "message": msg, "products": len(done)})


# ============================================================ SECTION 7b: DELETE (2026-11-06, user's choice)
# "add an option to delete from item master" -> item_master + (user, later the same day: "delete from competitor table
# also") the Competitor table card. NOT Airtable, NOT Shopify.
# The id is remembered in table item_master_deleted -> a later Load from Airtable does NOT bring the card back
# (load_all skips those ids). To bring one back: DELETE FROM item_master_deleted WHERE fi_record_id = '...' + load.
DELETED_CREATE = """
CREATE TABLE IF NOT EXISTS item_master_deleted (
    fi_record_id  TEXT PRIMARY KEY,
    sku           TEXT,
    product_name  TEXT,
    deleted_by    TEXT,
    deleted_at    TIMESTAMP DEFAULT NOW()
);
"""


@item_master_bp.post("/item-master/delete")
def item_master_delete():
    """Admin 'Delete' (in the Edit box): remove ONE product from item_master only."""
    # 2026-12-19, user: "seperate options for create ,edit ,delete": own permission items.delete (was items.edit)
    if not can("items.delete"):
        log(f"[ITEM-DELETE] Refused: {g.get('user')} is not an admin")
        return jsonify({"ok": False, "error": "Your role does not allow this."}), 403
    fid = ((request.get_json(silent=True) or {}).get("fi_record_id") or "").strip()
    if not fid.startswith(("rec", "new")):
        return jsonify({"ok": False, "error": "no product given"}), 400
    conn = _hooks["connect"]()
    try:
        cur = conn.cursor()
        cur.execute(DELETED_CREATE)
        import audit                                    # QA FIX M6: change history (what was deleted)
        ch = audit.track(cur, "item_master", "fi_record_id", fid)
        ch_ct = None                                    # 2026-12-02: the Competitor table card removed with it too
        cur.execute("SELECT to_regclass('competitor_table') IS NOT NULL")
        if cur.fetchone()[0]:
            ch_ct = audit.track(cur, "competitor_table", "fi_record_id", fid)
        cur.execute("DELETE FROM item_master WHERE fi_record_id = %s RETURNING sku, product_name", (fid,))
        row = cur.fetchone()
        if not row:
            conn.rollback()
            return jsonify({"ok": False, "error": "product not in Item Master any more"}), 404
        cur.execute("SELECT to_regclass('competitor_table') IS NOT NULL")
        ct_deleted = 0
        if cur.fetchone()[0]:                       # the Competitor table card too (load_fi skips it from now on)
            cur.execute("DELETE FROM competitor_table WHERE fi_record_id = %s", (fid,))
            ct_deleted = cur.rowcount
        cur.execute("INSERT INTO item_master_deleted (fi_record_id, sku, product_name, deleted_by) VALUES (%s, %s, %s, %s) "
                    "ON CONFLICT (fi_record_id) DO UPDATE SET deleted_by = EXCLUDED.deleted_by, deleted_at = NOW()",
                    (fid, row[0], row[1], g.get("user")))
        ch.done()
        if ch_ct:
            ch_ct.done()
        conn.commit()
    finally:
        conn.close()
    log(f"[ITEM-DELETE] {g.get('user')} deleted {fid} ({row[0]} / {row[1]}) from Item Master + Competitor table "
        f"({ct_deleted} row) - Airtable / Shopify untouched")
    return jsonify({"ok": True})



@item_master_bp.get("/item-master/load")
def item_master_load_url():
    """/item-master/load?secret=XXX -> background load (the only way to load - no page button)."""
    secret = _hooks.get("run_secret")
    if not g.get("user") and (not secret or request.args.get("secret") != secret):
        return jsonify({"error": "unauthorized"}), 401
    conn = _hooks["connect"]()
    try:
        import newdb
        moved = newdb.item_master_moved(conn.cursor())
    finally:
        conn.close()
    if moved:                                            # database v2 step 6: Airtable load is off
        return jsonify({"started": False, "error": "Load from Airtable is off: Item Master moved to the new tables "
                                                   "(database v2)"}), 409
    started = start_load("url")
    return jsonify({"started": started, "check_status": "/item-master/status"}), 202 if started else 409


@item_master_bp.get("/item-master/status")
def item_master_status():
    """Last / current load result."""
    conn = _hooks["connect"]()
    try:
        last = read_summary(conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor))
    finally:
        conn.close()
    return jsonify({"running": _load_lock.locked(), "last": last})


# ============================================================ SECTION 8: hooks (called once from app.py)
def init(connect, read_airtable, fi_table, brands_table, brands_name_field, run_secret=""):
    """connect()                     -> new Postgres connection (app.pg_conn)
    read_airtable(table, params)  -> list of Airtable records (app.at_list, handles paging + 429)"""
    _hooks.update(connect=connect, read_airtable=read_airtable, fi_table=fi_table, brands_table=brands_table,
                  brands_name_field=brands_name_field, run_secret=run_secret)
    log(f"[ITEM-MASTER] Linked to app.py (table {fi_table} -> item_master) - loads only from the button or "
        f"/item-master/load?secret=...")
