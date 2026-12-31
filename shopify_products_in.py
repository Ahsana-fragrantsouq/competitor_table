"""
Product changes made in Shopify come into the competitor system by themselves              TEST SITE, 2026-12-25
=================================================================================================================
User (2026-12-25): "When anything (like title,size,price etc ...) updates/changes in shopify automatically update in
competitor system. first do in test". The user chose:
  - Store: the store this site is connected to (SHOPIFY_SHOP = the DEV store devfragrantsouq on the test site).
    Only READS Shopify; nothing is ever sent to Shopify from here.
  - Title: the Shopify title is saved as the product name and STAYS until someone changes a name part (brand, perfume
    name, size, type, category, product type) with Edit; only then is the name rebuilt (item_edit.save_edit).
  - Deleted / archived in Shopify: MARK only. The product stays in Item Master and the Competitor table; its website
    status becomes draft / paused (archived), and after a delete the Shopify ID is removed. Written in Change history.
  - Timing: Shopify tells the site straight away (webhooks the site creates in the store by itself) + a check every
    45 seconds (was 15 minutes; 2026-12-25 user: "update instantly or within 1-2 minutes") that catches anything
    Shopify's message did not bring.

What comes in (Shopify -> Item Master column; the same product on the Competitor table follows):
  title                      -> product_name   (+ Competitor table name, code line, our_title)
  metafield custom.brands    -> brand          (vendor when the metafield is empty; only a brand we already have)
  product type               -> type           (EDP, EDT ...)
  tag Men / Women / Unisex   -> category       (only when exactly one of them is in the tags)
  metafield custom.size      -> size
  description                -> shopify_description
  variant barcode            -> barcode        (only 8-14 digits, the new tables' rule)
  UAE catalog price + compare-at (else the normal price) -> uae_price / uae_comparison_price (+ Competitor table:
                                least / suggested price follow by the database trigger)
  Asia / Kuwait / America / Qatar catalog prices          -> their columns (only when the product is in that list)
  stock (all locations)      -> stock_qty      (+ Competitor table "Stock N" / Out of stock)
  Shopify product id         -> shopify_id     (filled when missing)
  status active/draft/archived -> website status of the product's listings (active / draft / paused)
Empty values in Shopify never wipe ours (except a removed compare-at price). A product Shopify has but Item Master
has not (SKU unknown) is NOT created here: it is only written in the log.

How it works:
  1. Shopify sends a message to POST /shopify-products/webhook (products create / update / delete, stock change).
     The signature is checked; a message from another store is not used. The product is put on a waiting list
     (ops.run_state 'shopify_products_in'); a delete is marked at once.
     Deleted products are ALSO asked every 45 seconds (deleted_since), for when Shopify's message is refused.
  2. Every 30 seconds one website process takes the products that waited at least WAIT_SECONDS (so the Edit button's
     own changes to Shopify have all arrived), reads each one FRESH from Shopify and saves what is different.
     So our own Edit / Update price coming back from Shopify finds nothing new and changes nothing.
  3. Every 45 seconds it also asks Shopify which products (or variants: stock, price) changed since the last check, and
     reads those whose last change is at least WAIT_SECONDS old. So a change arrives within about 1-2 minutes even
     when Shopify's message is refused. Refused messages are counted on /shopify-products/status ('refused').
     The very first check starts from "now": the store is never imported all at once.
Not caught: a price changed ONLY in a Markets catalog (Asia, Kuwait ...) without any other change to the product
(Shopify sends no message for that and does not mark the product changed). It comes in with the next change.

Switch: Render env SHOPIFY_PRODUCTS_IN=off stops it on the test site.
PRODUCTION (2026-12-25, user: "push shopify product sync to production (Shopify product changes should arrive within
1-2 minutes)"): on the live site it starts ONLY when Render env SHOPIFY_PRODUCTS_IN=on is added, so /shopify-products/
test?sku=XXX can first show what WOULD change for a few products (nothing saved). There the store's webhooks are created
only when SHOPIFY_PRODUCTS_WEBHOOK_SECRET (the app's API secret key) is set - without it Shopify's messages would all be
refused (as on the test site) and Shopify warns about failing webhooks; the 45-second check alone brings changes in
1-2 minutes. Reading is gentle on every site: it waits while less than half of Shopify's allowance is left, so the
price pushes (Run 2 / Update price) never find Shopify busy because of it.
Links (with ?secret=RUN_SECRET): /shopify-products/status, /shopify-products/run (check now),
  /shopify-products/test?sku=XXX (reads that product from Shopify and shows what WOULD change; nothing saved).

Where things are:
  SECTION 1  settings
  SECTION 2  reading Shopify          -> read_product(), market_prices(), find_product_id()
  SECTION 3  what is different        -> wanted_values(), differences()
  SECTION 4  save                     -> apply_product(), mark_deleted()
  SECTION 5  waiting list + 45-second check + webhooks in the store -> tick(), catch_up(), ensure_webhooks()
  SECTION 6  routes                   -> webhook, status, run, test
"""
import base64
import hashlib
import hmac
import json
import os
import re
import threading
import time
import traceback
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

import psycopg2
import psycopg2.extras
from flask import Blueprint, jsonify, request

import audit

shopify_products_in_bp = Blueprint("shopify_products_in", __name__)


def log(*a):
    """Print to the Render log (lines start with [SHOPIFY-PRODUCTS])."""
    print(*a, flush=True)


# ============================================================ SECTION 1: settings
WEBHOOK_PATH = "/shopify-products/webhook"
RUN_CODE = "shopify_products_in"         # ops.run_state row: waiting list, last check, last results
BY = "shopify"                           # "who" in Change history and edited_fields
WAIT_SECONDS = 45                        # a product is read only when its last Shopify change is this old (the Edit
                                         # button's title + prices have all reached Shopify by then)
TICK_SECONDS = 15                        # how often the waiting list is looked at
# 2026-12-25 (user: "update instantly or within 1-2 minutes"): the check runs every 45 seconds (was 15 minutes)
CHECK_SECONDS = 45                       # "which products changed in Shopify?" - one small query each time
OVERLAP_SECONDS = 180                    # each check looks back this far (Shopify's search can show a change late)
MAX_PER_CHECK = 500                      # most products read in one check
KEEP_RESULTS = 40                        # last results shown on /shopify-products/status
TOPICS = ["PRODUCTS_CREATE", "PRODUCTS_UPDATE", "PRODUCTS_DELETE", "INVENTORY_LEVELS_UPDATE"]
WEBSITE_STATUS = {"ACTIVE": "active", "DRAFT": "draft", "ARCHIVED": "paused"}   # Shopify -> core.product_listings
GENDERS = {"men": "Men", "women": "Women", "unisex": "Unisex"}
CT_COLS = ["brand", "barcode", "uae_price", "product_name"]     # also on the Competitor table (as item_edit.CT_SYNC)

TEST_SITE = os.environ.get("TEST_SITE", "off").lower() in ("on", "1", "true", "yes")
SWITCH = os.environ.get("SHOPIFY_PRODUCTS_IN", "on").lower() not in ("off", "0", "false", "no")
SWITCHED_ON = os.environ.get("SHOPIFY_PRODUCTS_IN", "").lower() in ("on", "1", "true", "yes")   # set on purpose
KEEP_FREE = 0.5                          # leave at least half of Shopify's allowance for the other jobs
_hooks = {}
_webhooks_done = {"at": 0.0, "ok": False}
_next_check = {"at": 0.0}                # after a failed check: wait before the next try


def on():
    """True when this website may run it. Test site: unless SHOPIFY_PRODUCTS_IN=off (never on the production database).
    Live site (2026-12-25): only when SHOPIFY_PRODUCTS_IN=on is set in Render."""
    import shopify_create as sc
    if not (sc.SHOP and sc.TOKEN and os.environ.get("FF_DATABASE_URL")):
        return False
    if not TEST_SITE:
        return SWITCHED_ON
    if not SWITCH:
        return False
    try:
        from newdb import db_name, PRODUCTION_DB
        return db_name() != PRODUCTION_DB
    except Exception:
        return False


def webhooks_wanted():
    """Test site: always. Live site: only with SHOPIFY_PRODUCTS_WEBHOOK_SECRET (see the top of this file)."""
    return TEST_SITE or bool(os.environ.get("SHOPIFY_PRODUCTS_WEBHOOK_SECRET"))


def money(v):
    """Shopify money (text, number or {"amount"}) -> Decimal with 2 places; None when empty or 0 (= no price)."""
    if isinstance(v, dict):
        v = v.get("amount")
    try:
        d = Decimal(str(v)).quantize(Decimal("0.01"))
    except (InvalidOperation, TypeError, ValueError):
        return None
    return d if d > 0 else None


def now_text(plus_seconds=0):
    """UTC time as text that sorts in time order (always with microseconds)."""
    return (datetime.now(timezone.utc) + timedelta(seconds=plus_seconds)).isoformat(timespec="microseconds")


def sku_key(s):
    return "".join(str(s or "").split()).upper()


# ============================================================ SECTION 2: reading Shopify
def gql(query, variables=None):
    """GraphQL with waits when Shopify is busy. Returns data; raises on real errors.
    2026-12-25 (production): after each answer, when less than half of Shopify's allowance is left, it waits until half
    is back, so the price pushes running at the same time always have room."""
    import shopify_create as sc
    for attempt in range(6):
        res = sc.shopify_graphql(query, variables)
        errs = res.get("errors") or []
        if any("THROTTLED" in str(e) for e in errs):
            time.sleep(4)
            continue
        if errs:
            raise RuntimeError(f"Shopify: {str(errs)[:300]}")
        try:
            t = ((res.get("extensions") or {}).get("cost") or {}).get("throttleStatus") or {}
            have, most, rate = float(t["currentlyAvailable"]), float(t["maximumAvailable"]), float(t["restoreRate"])
            if have < most * KEEP_FREE and rate > 0:
                time.sleep(min(20.0, (most * KEEP_FREE - have) / rate))
        except (KeyError, TypeError, ValueError):
            pass
        return res.get("data") or {}
    raise RuntimeError("Shopify stayed busy (THROTTLED)")


PRODUCT = """query($id: ID!) { product(id: $id) {
  legacyResourceId title status vendor productType tags descriptionHtml updatedAt
  size: metafield(namespace: "custom", key: "size") { value }
  brands: metafield(namespace: "custom", key: "brands") { value }
  variants(first: 20) { nodes { legacyResourceId sku barcode price compareAtPrice inventoryQuantity title
                                selectedOptions { value } inventoryItem { tracked } } } } }"""


def read_product(pid):
    """Shopify product id -> product dict, or None when Shopify no longer has it (deleted)."""
    return gql(PRODUCT, {"id": f"gid://shopify/Product/{pid}"}).get("product")


_catalogs = {"at": 0.0, "lists": {}}


def catalogs():
    """{catalog title: price list id} of the ACTIVE market catalogs (kept 10 minutes)."""
    if time.time() - _catalogs["at"] > 600:
        q = "{ catalogs(first: 50, type: MARKET) { nodes { title status priceList { id } } } }"
        _catalogs["lists"] = {c["title"]: c["priceList"]["id"]
                              for c in (gql(q).get("catalogs") or {}).get("nodes") or []
                              if c.get("status") == "ACTIVE" and c.get("priceList")}
        _catalogs["at"] = time.time()
    return _catalogs["lists"]


def market_prices(pid):
    """{price column: {variant id: (price, compare at)}} from the market catalogs (item_edit.MARKET_NAMES), one call.
    Same reading as "Load prices from Shopify" (shopify_prices.py)."""
    import item_edit
    lists = catalogs()
    wanted = [(col, lists[t]) for col, t in item_edit.MARKET_NAMES.items() if t in lists]
    if not wanted:
        return {}
    parts = [f'm{i}: priceList(id: "{pl}") {{ prices(first: 20, query: "product_id:{int(pid)}") {{ nodes {{ '
             f'variant {{ legacyResourceId }} price {{ amount }} compareAtPrice {{ amount }} }} }} }}'
             for i, (col, pl) in enumerate(wanted)]
    data = gql("{ " + " ".join(parts) + " }")
    out = {}
    for i, (col, pl) in enumerate(wanted):
        for n in (((data.get(f"m{i}") or {}).get("prices") or {}).get("nodes") or []):
            vid = str((n.get("variant") or {}).get("legacyResourceId") or "")
            if vid:
                out.setdefault(col, {})[vid] = (money(n.get("price")), money(n.get("compareAtPrice")))
    return out


def find_product_id(sku=None, inventory_item=None):
    """SKU or inventory item id -> Shopify product id (text) or None."""
    if inventory_item:
        d = gql("query($id: ID!) { inventoryItem(id: $id) { variant { product { legacyResourceId } } } }",
                {"id": f"gid://shopify/InventoryItem/{int(inventory_item)}"})
        return str(((((d.get("inventoryItem") or {}).get("variant") or {}).get("product") or {})
                    .get("legacyResourceId")) or "") or None
    d = gql("query($q: String!) { productVariants(first: 10, query: $q) { nodes { sku product { legacyResourceId } } } }",
            {"q": f"sku:'{sku}'"})
    for n in (d.get("productVariants") or {}).get("nodes") or []:
        if sku_key(n.get("sku")) == sku_key(sku):
            return str(n["product"]["legacyResourceId"])
    return None


# ============================================================ SECTION 3: what is different
def variant_size(v):
    """A variant's own size from its option / title, e.g. '50 ml' or '50ML' -> '50 ml'. None when it is not a size."""
    for t in [o.get("value") for o in v.get("selectedOptions") or []] + [v.get("title")]:
        m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*ml\.?\s*", str(t or ""), re.I)
        if m:
            n = m.group(1)
            return (n.rstrip("0").rstrip(".") if "." in n else n) + " ml"
    return None


def wanted_values(cur, p, v, prices, notes):
    """Shopify product p + its variant v -> {item_master column: value} (only what Shopify really has).
    QA FIX H1 (2026-12-25, user: "fix H1 and M1 now"): a Shopify product that holds SEVERAL sizes (variants, e.g. 30 /
    50 / 90 ml) has only ONE title, size, type, tags and description for all of them. Those are no longer copied onto
    every size (30 ml and 90 ml became "50 ml" before). For such a product each size takes only its own details: price
    + compare-at, market prices, stock, barcode, its size from the variant (option "50 ml"), plus the brand. Product
    name, type, category and description stay as they are in Item Master."""
    new = {"shopify_id": str(p["legacyResourceId"])}
    several = len((p.get("variants") or {}).get("nodes") or []) > 1
    if several:
        notes.append(f"Shopify product has {len((p.get('variants') or {}).get('nodes') or [])} sizes: only this size's "
                     "own price, stock, barcode and size are taken (name, type, category, description kept)")
        vs = variant_size(v)
        if vs:
            new["size"] = vs
    title = (p.get("title") or "").strip()
    if title and not several:
        new["product_name"] = title
    brand = (((p.get("brands") or {}).get("value")) or p.get("vendor") or "").strip()
    if brand:
        cur.execute("SELECT name::text FROM core.brands WHERE lower(name::text) = lower(%s)", (brand,))
        r = cur.fetchone()
        if r:
            new["brand"] = r[0]
        else:
            notes.append(f"brand '{brand}' is not in our brand list - brand not changed")
    if not several:                                           # these are the product's, not one size's
        if (p.get("productType") or "").strip():
            new["type"] = p["productType"].strip()
        genders = {GENDERS[t.strip().lower()] for t in p.get("tags") or [] if t.strip().lower() in GENDERS}
        if len(genders) == 1:
            new["category"] = genders.pop()
        size = ((p.get("size") or {}).get("value") or "").strip()
        if size:
            new["size"] = size
        desc = p.get("descriptionHtml") or ""
        if desc.strip():
            new["shopify_description"] = desc
    bc = re.sub(r"\s", "", v.get("barcode") or "")
    if re.fullmatch(r"\d{8,14}", bc):
        new["barcode"] = bc
    elif bc:
        notes.append(f"barcode '{bc}' is not 8-14 digits - barcode not changed")
    import item_edit
    vid = str(v["legacyResourceId"])
    for col in item_edit.PRICE_COLS:
        got = (prices.get(col) or {}).get(vid)
        if got is None and col == "uae_price":                 # UAE catalog without it -> the normal store price
            got = (money(v.get("price")), money(v.get("compareAtPrice")))
        if got is not None and got[0] is not None:
            new[col], new[item_edit.COMPARE_OF[col]] = got
    if (v.get("inventoryItem") or {}).get("tracked") and v.get("inventoryQuantity") is not None:
        new["stock_qty"] = Decimal(int(v["inventoryQuantity"]))
    return new


def same(a, b):
    if isinstance(a, (Decimal, int, float)) or isinstance(b, (Decimal, int, float)):
        try:
            return a is not None and b is not None and Decimal(str(a)) == Decimal(str(b))
        except InvalidOperation:
            return False
    norm = lambda x: re.sub(r"\s+", " ", str(x)).strip() if x not in (None, "") else None
    return norm(a) == norm(b)


def differences(old, new):
    """{column: (old, new)} for what really changed."""
    return {c: (old.get(c), v) for c, v in new.items() if not same(old.get(c), v)}


# ============================================================ SECTION 4: save
def website_status(cur, fid):
    """(core product id, current website status of its Shopify listing) or (None, None)."""
    cur.execute("SELECT id FROM core.products WHERE legacy_id = %s OR 'p' || id = %s LIMIT 1", (fid, fid))
    r = cur.fetchone()
    if not r:
        return None, None
    cur.execute("""SELECT status FROM core.product_listings WHERE product_id = %s AND channel_code LIKE 'web\\_%%'
                      AND external_id IS NOT NULL ORDER BY channel_code = 'web_uae' DESC LIMIT 1""", (r[0],))
    s = cur.fetchone()
    return r[0], s and s[0]


def set_website_status(cur, fid, status):
    """Shopify active / draft / archived -> the product's listings. Returns (old, new) when it changed."""
    pid, old = website_status(cur, fid)
    if pid is None or old is None or old == status:
        return None
    cur.execute("""UPDATE core.product_listings SET status = %s, updated_by = %s, updated_at = now()
                    WHERE product_id = %s AND channel_code LIKE 'web\\_%%' AND external_id IS NOT NULL
                      AND (price IS NOT NULL OR %s <> 'active')""", (status, BY, pid, status))
    audit.write(cur, "item_master", fid, {"website_status": old}, {"website_status": status}, by=BY)
    return old, status


def save_changes(cur, fid, diff):
    """Write the changed columns into item_master (+ Competitor table)."""
    cols = list(diff)
    stamp = json.dumps({c: BY for c in cols if c != "shopify_id"})
    cur.execute(f"UPDATE item_master SET {', '.join(c + ' = %s' for c in cols)}, "
                f"edited_fields = COALESCE(edited_fields, '{{}}'::jsonb) || %s::jsonb WHERE fi_record_id = %s",
                [diff[c][1] for c in cols] + [stamp, fid])
    sets, vals = [], []
    for c in CT_COLS:
        if c in diff:
            sets.append(f"{c} = %s")
            vals.append(diff[c][1])
    if "uae_price" in diff:
        sets.append("uae_price_website = TRUE")             # app.py: an Airtable load keeps it
    if "product_name" in diff:
        name = diff["product_name"][1]
        sets += ["french_inventory_code = CASE WHEN COALESCE(sku, '') <> '' THEN sku || '/' || %s ELSE %s END",
                 "our_title = CASE WHEN our_link IS NOT NULL THEN %s ELSE our_title END"]
        vals += [name, name, name]
    kept = [c for c in ("product_name", "brand", "barcode") if c in diff]
    if kept:                                                  # a later Airtable load / Brands Refresh keeps them
        sets.append("website_edits = COALESCE(website_edits, '{}'::jsonb) || %s::jsonb")
        vals.append(json.dumps({c: BY for c in kept}))
    if "stock_qty" in diff:
        qty = int(diff["stock_qty"][1])
        sets += ["our_stock_qty = %s", "our_stock = %s"]
        vals += [qty, qty > 0]
    if sets:
        cur.execute(f"UPDATE competitor_table SET {', '.join(sets)}, updated_at = NOW() WHERE fi_record_id = %s",
                    vals + [fid])


def our_rows(cur, p):
    """[(variant, fi_record_id)] of Item Master products for this Shopify product: by SKU, else by Shopify ID."""
    out = []
    variants = (p.get("variants") or {}).get("nodes") or []
    for v in variants:
        k = sku_key(v.get("sku"))
        if not k:
            continue
        cur.execute("SELECT fi_record_id FROM item_master WHERE upper(regexp_replace(COALESCE(sku, ''), '\\s', '', 'g')) = %s "
                    "LIMIT 1", (k,))
        r = cur.fetchone()
        if r:
            out.append((v, r[0]))
    if not out and len(variants) == 1:
        cur.execute("SELECT fi_record_id FROM item_master WHERE shopify_id = %s LIMIT 1", (str(p["legacyResourceId"]),))
        r = cur.fetchone()
        if r:
            out.append((variants[0], r[0]))
    return out


def apply_product(conn, pid, save=True):
    """Read Shopify product pid fresh and save what is different. Returns a result dict (for the log / status)."""
    conn.commit()                                            # no open transaction while Shopify answers
    p = read_product(pid)
    if p is None:
        return mark_deleted(conn, pid, save)
    prices = market_prices(pid)
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    res = {"shopify_product": str(pid), "title": p.get("title"), "products": []}
    rows = our_rows(conn.cursor(), p)
    if not rows:
        res["result"] = "not in Item Master (SKU " + ", ".join(sku_key(v.get("sku")) or "-" for v in
                                                              (p.get("variants") or {}).get("nodes") or []) + ")"
        conn.rollback()
        return res
    import item_edit
    cols = ["product_name", "brand", "type", "category", "size", "shopify_description", "barcode", "stock_qty",
            "shopify_id"] + list(item_edit.MONEY_COLS)
    for v, fid in rows:
        notes = []
        cur.execute(f"SELECT sku, {', '.join(cols)} FROM item_master WHERE fi_record_id = %s", (fid,))
        old = cur.fetchone()
        plain = conn.cursor()
        new = wanted_values(plain, p, v, prices, notes)
        diff = differences(old, new)
        status = WEBSITE_STATUS.get(p.get("status") or "")
        one = {"fi_record_id": fid, "sku": old["sku"],
               "changes": {c: [str(a) if a is not None else None, str(b) if b is not None else None]
                           for c, (a, b) in diff.items()}}
        if notes:
            one["notes"] = notes
        if save:
            plain.execute("SET LOCAL lock_timeout = '15s'")       # a long job holding the row -> try again later
            ch_im = audit.track(plain, "item_master", "fi_record_id", fid)
            ch_ct = audit.track(plain, "competitor_table", "fi_record_id", fid)
            if diff:
                save_changes(plain, fid, diff)
            ch_im.done(by=BY)
            ch_ct.done(by=BY)
            if status:
                st = set_website_status(plain, fid, status)
                if st:
                    one["changes"]["website_status"] = list(st)
        else:
            _, old_st = website_status(plain, fid)
            if status and old_st and old_st != status:
                one["changes"]["website_status"] = [old_st, status]
        one["result"] = ("changed" if save else "would change") if one["changes"] else "same"
        res["products"].append(one)
    if save:
        conn.commit()
    else:
        conn.rollback()
    res["result"] = "; ".join(f"{x['sku']}: {x['result']}" + (f" ({', '.join(x['changes'])})" if x["changes"] else "")
                              for x in res["products"])
    return res


def mark_deleted(conn, pid, save=True):
    """Product deleted in Shopify: keep it, mark it not on the website and remove the Shopify ID (user's choice)."""
    cur = conn.cursor()
    cur.execute("SELECT fi_record_id, sku FROM item_master WHERE shopify_id = %s", (str(pid),))
    rows = cur.fetchall()
    res = {"shopify_product": str(pid), "deleted_in_shopify": True,
           "products": [{"fi_record_id": f, "sku": s} for f, s in rows]}
    if not rows:
        res["result"] = "deleted in Shopify - not linked to any Item Master product"
        conn.rollback()
        return res
    if save:
        cur.execute("SET LOCAL lock_timeout = '15s'")
        for fid, _ in rows:
            set_website_status(cur, fid, "not_listed")
            ch = audit.track(cur, "item_master", "fi_record_id", fid)
            cur.execute("UPDATE item_master SET shopify_id = NULL WHERE fi_record_id = %s", (fid,))
            ch.done(by=BY)
        conn.commit()
    else:
        conn.rollback()
    res["result"] = ("marked: not on the website, Shopify ID removed" if save else "would mark as deleted") + \
        " - " + ", ".join(s or f for f, s in rows)
    return res


# ============================================================ SECTION 5: waiting list + 45-second check + webhooks
def _state(cur, lock=False):
    cur.execute("SELECT state FROM ops.run_state WHERE run_code = %s" + (" FOR UPDATE" if lock else ""), (RUN_CODE,))
    r = cur.fetchone()
    return dict(r[0] or {}) if r else {}


def _save_state(cur, state):
    cur.execute("""INSERT INTO ops.run_state (run_code, state, updated_by) VALUES (%s, %s, %s)
                   ON CONFLICT (run_code) DO UPDATE SET state = EXCLUDED.state, updated_by = EXCLUDED.updated_by,
                                                        updated_at = now()""",
                (RUN_CODE, psycopg2.extras.Json(state), BY))


def wait_list_add(conn, keys, when=None):
    """Put Shopify products ('p<id>') or stock items ('i<inventory item id>') on the waiting list."""
    cur = conn.cursor()
    when = when or now_text()
    cur.execute("SELECT pg_advisory_xact_lock(hashtext('shopify_products_in state'))")
    state = _state(cur, lock=True)
    waiting = state.get("waiting") or {}
    for k in keys:
        waiting[k] = when                                   # the LAST message counts (waits WAIT_SECONDS after it)
    state["waiting"] = waiting
    _save_state(cur, state)
    conn.commit()


def remember(conn, results=(), done=None, **fields):
    """Take finished keys off the waiting list (only when no newer message came meanwhile) + keep the last results."""
    cur = conn.cursor()
    cur.execute("SELECT pg_advisory_xact_lock(hashtext('shopify_products_in state'))")
    state = _state(cur, lock=True)
    waiting = state.get("waiting") or {}
    for k, seen in (done or {}).items():
        if waiting.get(k) == seen:
            waiting.pop(k, None)
    state["waiting"] = waiting
    if results:
        stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
        state["last_results"] = ([dict(r, at=stamp) for r in results] + (state.get("last_results") or []))[:KEEP_RESULTS]
    state.update(fields)
    _save_state(cur, state)
    conn.commit()


def run_one(conn, pid, why):
    try:
        r = apply_product(conn, pid)
    except Exception as ex:
        conn.rollback()
        r = {"shopify_product": str(pid), "result": f"NOT SAVED - {type(ex).__name__}: {str(ex)[:200]}"}
    r["why"] = why
    log(f"[SHOPIFY-PRODUCTS] {why} product {pid}: {r.get('result')}")
    return r


def process_waiting(conn):
    """Read and save every product that waited WAIT_SECONDS since Shopify's last message."""
    cur = conn.cursor()
    state = _state(cur)
    conn.commit()
    limit = now_text(-WAIT_SECONDS)
    due = {k: t for k, t in (state.get("waiting") or {}).items() if t <= limit}
    if not due:
        return 0
    results, done = [], {}
    for k, t in due.items():
        pid = k[1:]
        if k.startswith("i"):                               # stock change -> which product
            try:
                pid = find_product_id(inventory_item=pid)
            except Exception as ex:
                log(f"[SHOPIFY-PRODUCTS] stock item {k[1:]}: product not found ({str(ex)[:150]}) - will try again")
                continue
            if not pid:
                done[k] = t
                continue
        r = run_one(conn, pid, "message from Shopify")
        results.append(r)
        if not str(r.get("result", "")).startswith("NOT SAVED") or t < now_text(-86400):
            done[k] = t                                     # a failed one tries again next time (at most a day)
    remember(conn, results, done)
    return len(results)


CHANGED_PRODUCTS = """query($q: String!, $after: String) { products(first: 100, after: $after, query: $q) {
  pageInfo { hasNextPage endCursor } nodes { legacyResourceId updatedAt } } }"""
# a stock or price change of a variant: its product id + the variant's own change time
CHANGED_VARIANTS = """query($q: String!, $after: String) { productVariants(first: 100, after: $after, query: $q) {
  pageInfo { hasNextPage endCursor } nodes { updatedAt product { legacyResourceId } } } }"""


def changed_since(since):
    """{Shopify product id: newest change time} of products / variants Shopify changed after `since`."""
    out = {}
    for q, key in ((CHANGED_PRODUCTS, "products"), (CHANGED_VARIANTS, "productVariants")):
        after = None
        while len(out) < MAX_PER_CHECK:
            d = gql(q, {"q": f"updated_at:>'{since}'", "after": after}).get(key) or {}
            for n in d.get("nodes") or []:
                pid = str(n.get("legacyResourceId") or (n.get("product") or {}).get("legacyResourceId") or "")
                if pid:
                    out[pid] = max(out.get(pid, ""), n.get("updatedAt") or "")
            if not (d.get("pageInfo") or {}).get("hasNextPage"):
                break
            after = d["pageInfo"]["endCursor"]
    return out


# QA FIX D2 (2026-12-30, user: "fix d1,d2,d3"): a product deleted in Shopify was only noticed through Shopify's own message.
# On the test site those messages are refused, so the item kept its dead Shopify ID and stayed "active".
# Only products that Shopify's own list of events says were DELETED are used. "Not found in the store" is never taken as
# deleted: the test database is a copy and has Shopify IDs of the live store, which the dev store does not know.
DELETED_PRODUCTS = """query($q: String!, $after: String) { events(first: 100, after: $after, sortKey: CREATED_AT, query: $q) {
  pageInfo { hasNextPage endCursor } nodes { action ... on BasicEvent { subjectId subjectType } } } }"""


def deleted_since(since):
    """[Shopify product ids] deleted in Shopify after `since`."""
    out, after = [], None
    while True:
        d = gql(DELETED_PRODUCTS, {"q": f"subject_type:PRODUCT action:destroy created_at:>'{since}'",
                                   "after": after}).get("events") or {}
        for n in d.get("nodes") or []:
            gid = str(n.get("subjectId") or "")
            pid = gid.rsplit("/", 1)[-1]
            if n.get("action") == "destroy" and gid.startswith("gid://shopify/Product/") and pid.isdigit():
                out.append(pid)
        if not (d.get("pageInfo") or {}).get("hasNextPage"):
            return list(dict.fromkeys(out))
        after = d["pageInfo"]["endCursor"]


def check_deleted(conn, state, now):
    """Mark the products deleted in Shopify since the last look. It has its own "last look" time: after a problem the
    next check starts from the same moment again, and the normal check of changed products goes on."""
    start = state.get("last_deleted_check") or state.get("last_check")
    since = (datetime.fromisoformat(start) - timedelta(seconds=OVERLAP_SECONDS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        results = []
        for pid in deleted_since(since):
            r = mark_deleted(conn, pid)
            if r["products"]:                              # none = not one of ours, or already marked before
                r["why"] = "check every 45 s"
                results.append(r)
                log(f"[SHOPIFY-PRODUCTS] deleted in Shopify {pid}: {r['result']}")
        remember(conn, results, last_deleted_check=now.isoformat(timespec="seconds"), deleted_check_error=None)
    except Exception as ex:
        conn.rollback()
        log(f"[SHOPIFY-PRODUCTS] check of deleted products failed (will try again): {str(ex)[:300]}")
        if state.get("deleted_check_error") != str(ex)[:300]:
            remember(conn, deleted_check_error=str(ex)[:300])


def catch_up(conn, force=False):
    """Every CHECK_SECONDS: products Shopify changed since the last check.
    TEST SITE (2026-12-25, user: "the shopify product change sync is not updating in competitor system instantly its
    taking long time so update instantly or within 1-2 minutes"): was every 15 minutes, now every 45 seconds, so a change
    comes in within about 1-2 minutes even when Shopify's own message does not arrive. A product already read at this same
    Shopify change time is not read again (the overlap only catches what Shopify's search showed late)."""
    cur = conn.cursor()
    state = _state(cur)
    conn.commit()
    now = datetime.now(timezone.utc)
    last = state.get("last_check")
    if last and not force and datetime.fromisoformat(last) > now - timedelta(seconds=CHECK_SECONDS):
        return None
    if not last:                                            # first time: start from now (no import of the store)
        remember(conn, last_check=now.isoformat(timespec="seconds"), first_check=now.isoformat(timespec="seconds"))
        log("[SHOPIFY-PRODUCTS] first check: changes are followed from now on")
        return 0
    check_deleted(conn, state, now)                        # QA FIX D2
    since = (datetime.fromisoformat(last) - timedelta(seconds=OVERLAP_SECONDS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    found = changed_since(since)
    seen = {k: v for k, v in (state.get("seen") or {}).items() if v >= since}     # forget what is older than the window
    settled = (now - timedelta(seconds=WAIT_SECONDS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    todo = [pid for pid, at in found.items() if seen.get(pid) != at and at <= settled]   # younger: next check
    results = []
    for pid in todo[:MAX_PER_CHECK]:
        r = run_one(conn, pid, "check every 45 s")
        results.append(r)
        if not str(r.get("result", "")).startswith("NOT SAVED"):
            seen[pid] = found[pid]                          # a failed one is read again next minute
    changed = [r for r in results if "chang" in str(r.get("result", "")) or r.get("deleted_in_shopify")]
    report = {"changed_in_shopify_since": since, "products_changed_in_shopify": len(found),
              "products_read": len(results), "products_changed_here": len(changed)}
    remember(conn, changed, last_check=now.isoformat(timespec="seconds"), seen=seen,
             **({"last_check_report": report} if results else {}))
    if results:
        log(f"[SHOPIFY-PRODUCTS] check: {len(results)} products changed in Shopify since {since}, "
            f"{len(changed)} changed here")
    return len(results)


def site_url():
    return (os.environ.get("RENDER_EXTERNAL_URL") or "").rstrip("/")


def ensure_webhooks():
    """Create the 4 webhooks in the store (once; again every hour while it failed). Returns a short report."""
    if not webhooks_wanted():
        return {"skipped": "live site without SHOPIFY_PRODUCTS_WEBHOOK_SECRET: only the 45-second check"}
    url = site_url()
    if not url:
        return {"skipped": "RENDER_EXTERNAL_URL not set (not on Render)"}
    target = url + WEBHOOK_PATH
    report = {}
    q = """{ webhookSubscriptions(first: 100) { nodes { topic endpoint { __typename
             ... on WebhookHttpEndpoint { callbackUrl } } } } }"""
    have = {n["topic"] for n in (gql(q).get("webhookSubscriptions") or {}).get("nodes") or []
            if ((n.get("endpoint") or {}).get("callbackUrl") or "") == target}
    m = """mutation($topic: WebhookSubscriptionTopic!, $sub: WebhookSubscriptionInput!) {
             webhookSubscriptionCreate(topic: $topic, webhookSubscription: $sub) {
               userErrors { field message } webhookSubscription { id } } }"""
    import shopify_create as sc
    for topic in TOPICS:
        if topic in have:
            report[topic] = "already there"
            continue
        res = sc.shopify_graphql(m, {"topic": topic, "sub": {"callbackUrl": target, "format": "JSON"}})
        if res.get("errors") and "callbackUrl" in str(res["errors"]):            # newer API versions call it uri
            res = sc.shopify_graphql(m, {"topic": topic, "sub": {"uri": target, "format": "JSON"}})
        errs = res.get("errors") or ((res.get("data") or {}).get("webhookSubscriptionCreate") or {}).get("userErrors")
        report[topic] = f"NOT created: {str(errs)[:200]}" if errs else "created"
    return report


def tick():
    """One look: webhooks set up, waiting products saved, 45-second check. Only one website process at a time."""
    conn = psycopg2.connect(os.environ["FF_DATABASE_URL"], sslmode="require")   # quiet: no log line every 30 s
    try:
        cur = conn.cursor()
        cur.execute("SELECT to_regclass('ops.run_state') IS NOT NULL")
        if not cur.fetchone()[0]:
            return
        cur.execute("SELECT pg_try_advisory_lock(hashtext('shopify_products_in'))")
        if not cur.fetchone()[0]:
            conn.rollback()
            return                                          # another website process is on it
        conn.commit()
        try:
            if not _webhooks_done["ok"] and time.time() - _webhooks_done["at"] > 3600:
                _webhooks_done["at"] = time.time()
                try:
                    rep = ensure_webhooks()
                    _webhooks_done["ok"] = (all(v in ("already there", "created") for v in rep.values()) and bool(rep)
                                            or "skipped" in rep)
                except Exception as ex:
                    rep = {"error": str(ex)[:200]}
                log(f"[SHOPIFY-PRODUCTS] webhooks in the store: {rep}")
                remember(conn, webhooks=rep)
            process_waiting(conn)
            if time.time() >= _next_check["at"]:
                try:
                    catch_up(conn)
                except Exception as ex:             # Shopify / database problem: next try in 2 minutes
                    conn.rollback()
                    _next_check["at"] = time.time() + 120
                    log(f"[SHOPIFY-PRODUCTS] check failed (next try in 2 min): {str(ex)[:300]}")
        finally:
            cur = conn.cursor()
            cur.execute("SELECT pg_advisory_unlock(hashtext('shopify_products_in'))")
            conn.commit()
    finally:
        conn.close()


def loop():
    time.sleep(90)                                          # let the website start first
    while True:
        try:
            tick()
        except Exception as ex:                             # never stops the website; tries again
            log(f"[SHOPIFY-PRODUCTS] ERROR (will try again): {type(ex).__name__}: {str(ex)[:300]}")
        time.sleep(TICK_SECONDS)


# ============================================================ SECTION 6: routes
def signed(body):
    """Shopify signs every message: with the app's secret (webhooks the site created) or the store's webhook key."""
    given = request.headers.get("X-Shopify-Hmac-Sha256") or ""
    keys = [os.environ.get(k, "") for k in ("SHOPIFY_PRODUCTS_WEBHOOK_SECRET", "SHOPIFY_CLIENT_SECRET",
                                            "SHOPIFY_WEBHOOK_SECRET")]
    for key in keys:
        if key and given:
            want = base64.b64encode(hmac.new(key.encode(), body, hashlib.sha256).digest()).decode()
            if hmac.compare_digest(want, given):
                return True
    return False


@shopify_products_in_bp.post(WEBHOOK_PATH)
def products_webhook():
    import shopify_create as sc
    body = request.get_data(cache=True)
    topic = (request.headers.get("X-Shopify-Topic") or "").strip().lower()
    shop = (request.headers.get("X-Shopify-Shop-Domain") or "").strip().lower()
    if not signed(body):
        log(f"[SHOPIFY-PRODUCTS] {topic or 'no topic'} from {shop or '?'}: wrong or missing signature - not used")
        if topic and shop == sc.SHOP.strip().lower():          # Shopify's own message: shown on the status page
            try:
                conn = _hooks["connect"]()
                try:
                    cur = conn.cursor()
                    cur.execute("SELECT pg_advisory_xact_lock(hashtext('shopify_products_in state'))")
                    state = _state(cur, lock=True)
                    ref = state.get("refused") or {}
                    ref.update(count=int(ref.get("count") or 0) + 1, last_at=now_text(), last_topic=topic)
                    state["refused"] = ref
                    _save_state(cur, state)
                    conn.commit()
                finally:
                    conn.close()
            except Exception as ex:
                log(f"[SHOPIFY-PRODUCTS] refused message not counted: {ex}")
        return jsonify({"ok": False, "error": "Wrong or missing signature"}), 401
    if not on():
        return jsonify({"ok": True, "result": "switched off here"})
    if shop != sc.SHOP.strip().lower():                    # only the store this site is connected to
        log(f"[SHOPIFY-PRODUCTS] {topic} from {shop}: not this site's store ({sc.SHOP}) - not used")
        return jsonify({"ok": True, "result": "other store, not used"})
    try:
        data = json.loads(body or b"{}")
    except ValueError:
        data = {}
    conn = _hooks["connect"]()
    try:
        if topic == "products/delete" and data.get("id"):
            r = mark_deleted(conn, data["id"])
            r["why"] = "deleted in Shopify"
            remember(conn, [r])
            log(f"[SHOPIFY-PRODUCTS] products/delete {data['id']}: {r['result']}")
            return jsonify({"ok": True, "result": r["result"]})
        if topic in ("products/create", "products/update") and data.get("id"):
            key = f"p{data['id']}"
        elif topic == "inventory_levels/update" and data.get("inventory_item_id"):
            key = f"i{data['inventory_item_id']}"
        else:
            return jsonify({"ok": True, "result": "not used"})
        wait_list_add(conn, [key])
        return jsonify({"ok": True, "result": "waiting"})
    except Exception as ex:
        conn.rollback()
        log(f"[SHOPIFY-PRODUCTS] {topic}: NOT SAVED - {type(ex).__name__}: {ex}")
        return jsonify({"ok": False, "error": "not saved"}), 500    # Shopify tries again later
    finally:
        conn.close()


def _secret_ok():
    secret = os.environ.get("RUN_SECRET", "")
    return bool(secret) and hmac.compare_digest(request.args.get("secret") or "", secret)


@shopify_products_in_bp.get("/shopify-products/status")
def products_status():
    if not _secret_ok():
        return jsonify({"ok": False, "error": "wrong secret"}), 403
    import shopify_create as sc
    conn = _hooks["connect"]()
    try:
        state = _state(conn.cursor())
        conn.rollback()
    finally:
        conn.close()
    access = ("fixed token (SHOPIFY_API_TOKEN)" if os.environ.get("SHOPIFY_API_TOKEN")
              else "client id + secret" if os.environ.get("SHOPIFY_CLIENT_ID") else "none")
    keys = [k for k in ("SHOPIFY_PRODUCTS_WEBHOOK_SECRET", "SHOPIFY_CLIENT_SECRET", "SHOPIFY_WEBHOOK_SECRET")
            if os.environ.get(k)]                                       # names only, never the values
    return jsonify({"running_here": on(), "store": sc.SHOP, "webhook_url": site_url() + WEBHOOK_PATH,
                    "webhooks_wanted": webhooks_wanted(),
                    "check_every_seconds": CHECK_SECONDS, "shopify_access": access, "signature_keys_set": keys,
                    "refused_messages": state.get("refused"),
                    "waiting": state.get("waiting") or {}, "last_check": state.get("last_check"),
                    "last_check_report": state.get("last_check_report"), "webhooks": state.get("webhooks"),
                    "last_deleted_check": state.get("last_deleted_check"),
                    "deleted_check_error": state.get("deleted_check_error"),
                    "last_results": state.get("last_results") or []})


@shopify_products_in_bp.get("/shopify-products/run")
def products_run():
    """Check now: the waiting list + every product changed in Shopify since the last check (in the background)."""
    if not _secret_ok():
        return jsonify({"ok": False, "error": "wrong secret"}), 403
    if not on():
        return jsonify({"ok": False, "error": "not running on this site (live site: needs SHOPIFY_PRODUCTS_IN=on)"})

    def job():
        conn = _hooks["connect"]()
        try:
            _webhooks_done.update(ok=False, at=0.0)        # also set up the webhooks again if one is missing
            rep = ensure_webhooks()
            remember(conn, webhooks=rep)
            process_waiting(conn)
            catch_up(conn, force=True)
        except Exception as ex:
            log(f"[SHOPIFY-PRODUCTS] run ERROR: {ex}\n{traceback.format_exc()[-800:]}")
        finally:
            conn.close()
    threading.Thread(target=job, daemon=True, name="shopify-products-run").start()
    return jsonify({"ok": True, "started": True, "see": "/shopify-products/status?secret=..."})


@shopify_products_in_bp.get("/shopify-products/test")
def products_test():
    """?sku=XXX or ?product=<Shopify id>: what WOULD change from Shopify (nothing saved)."""
    if not _secret_ok():
        return jsonify({"ok": False, "error": "wrong secret"}), 403
    import shopify_create as sc
    if not (sc.SHOP and sc.TOKEN):
        return jsonify({"ok": False, "error": "Shopify is not set up on this site"})
    pid = (request.args.get("product") or "").strip()
    sku = (request.args.get("sku") or "").strip()
    try:
        if not pid and sku:
            pid = find_product_id(sku=sku)
            if not pid:
                return jsonify({"ok": False, "error": f"SKU {sku} not found in {sc.SHOP}"})
        if not pid.isdigit():
            return jsonify({"ok": False, "error": "give ?sku=XXX or ?product=<Shopify product id>"})
        conn = _hooks["connect"]()
        try:
            r = apply_product(conn, pid, save=False)
        finally:
            conn.close()
    except Exception as ex:
        return jsonify({"ok": False, "error": f"{type(ex).__name__}: {str(ex)[:300]}"})
    return jsonify({"ok": True, "store": sc.SHOP, "nothing_saved": True, **r})


def init(connect):
    """app.py gives the database connection; starts the background checks when this site may run it."""
    _hooks["connect"] = connect
    if on():
        threading.Thread(target=loop, daemon=True, name="shopify-products-in").start()
        log(f"[SHOPIFY-PRODUCTS] started: product changes in {__import__('shopify_create').SHOP} come in "
            f"(messages + a check every {CHECK_SECONDS} s)")
    else:
        log("[SHOPIFY-PRODUCTS] not started (live site: needs SHOPIFY_PRODUCTS_IN=on; or Shopify / database setup)")
