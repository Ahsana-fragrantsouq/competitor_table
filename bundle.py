r"""
Bundle menu: list of bundles + Create bundle form (2026-11-12/13)
=================================================================
User: menu "Bundle" after Item Master with "Create bundle form"; then the form:
  1. pick products: minimum 2, up to 5 (prod1 + prod2 + ...), each with a QUANTITY (user's choice: "yes, with quantity")
  2. Bundle title - default "1st + 2nd + ..." (product names), can be edited
  3. Bundle discount - an AMOUNT (AED) or a %
  4. Auto SKU - the product SKUs joined together, e.g. AFN1057ARFM1002 (user: "for now ... can change later")
  5. Add - ONLY when EVERY product has enough stock in SHOPIFY (live check at Add; out of stock -> not added)
  Saved in OUR database (table `bundles`), shown in the list "Bundles" like Item Master (user's choice).
  Since 2026-12-07 (SECTION 9) a bundle can ALSO be sent to Shopify ('Create in website' on its card) as a Shopify
  native bundle, with its own price in all 5 markets (UAE, Asia, Kuwait, America, Qatar).
  Price = sum of each product's UAE price x quantity (user's choice: UAE price), minus the discount.

Menu Item Master ▾ -> Bundles (/bundle) with Create bundle form (/bundle/new) under it (2026-12-31; own menu before). Creating = admins only; everyone logged in sees the list.

Where things are (change them here):
  SECTION 1  settings        -> BUNDLE_OPTIONS (menu), MIN_ITEMS / MAX_ITEMS / MAX_QTY, SKU_JOIN
  SECTION 2  table           -> BUNDLES_CREATE (bundles) - the OLD table
  SECTION 2b new tables      -> database v2 (2026-12-03 on production): sales.bundles + sales.bundle_items once
                                /newdb-bundles/run has copied the old bundles and NEWDB_BUNDLES=on (use_new)
  SECTION 3  products        -> product_rows(), GET /bundle/products?q= (search for the form)
  SECTION 4  Shopify stock   -> shopify_stock() (live 'available' of one SKU)
  SECTION 5  create / edit   -> POST /bundle/create, POST /bundle/update (same checks, _save_bundle)
  SECTION 6  pages           -> FORM_HTML (/bundle/new, /bundle/edit/<id>), LIST_HTML (/bundle)
  SECTION 7  hooks           -> init(): database connection from app.py
  SECTION 8  Airtable import -> 'Load bundles from Airtable' button (Bundle offers table): preview + load
  SECTION 9  Shopify         -> 'Create / Update in website' (POST /bundle/shopify): shopify_push(), market_prices(),
                                _set_components() (native bundle), shopify_hide() (Delete -> Draft)
  SECTION 10 description     -> 'Create description' (POST /bundle/description): make_description() from the
                                perfumes' notes in Item Master, same format as the Airtable bundle descriptions
"""

import json
import os
import re
from datetime import date, datetime
from zoneinfo import ZoneInfo
from decimal import Decimal, ROUND_HALF_UP

import psycopg2.extras
from flask import Blueprint, render_template_string, request, jsonify, g, redirect

from auth import can            # role management (2026-12-11): was "admins only"; each button checks its permission

bundle_bp = Blueprint("bundle", __name__)


def log(*a):
    """Print to the Render log (lines start with [BUNDLE])."""
    print(*a, flush=True)


# ============================================================ SECTION 1: settings
# Lines in the Item Master dropdown (2026-12-31): (key = cur_key of that page, link, text). New pages = one more line here.
BUNDLE_OPTIONS = [
    ("bundle-list", "/bundle", "Bundles"),
    ("bundle-new", "/bundle/new", "Create bundle form"),
]
MIN_ITEMS, MAX_ITEMS = 2, 5          # products in one bundle
MAX_QTY = 20                         # quantity of one product in a bundle
SKU_JOIN = ""                        # AFN1057 + ARM1002 -> "AFN1057ARM1002" (change to "-" / "+" later if wanted)
# Airtable import buttons on the Bundles list (2026-11-19, user: "remove these" after the 149 bundles were loaded).
# False = buttons hidden; the routes stay (/bundle/airtable/preview still opens for admins). True = buttons back.
AT_BUTTONS = False
PICK_LIMIT = 50                      # products listed in the "Select products" popup (search narrows it down)


# ============================================================ SECTION 2: table
BUNDLES_CREATE = """
CREATE TABLE IF NOT EXISTS bundles (
    id              SERIAL PRIMARY KEY,
    title           TEXT NOT NULL,
    sku             TEXT NOT NULL,
    items           JSONB NOT NULL,          -- [{fi, sku, name, qty, price, image}] in the order picked
    total_price     NUMERIC(10,2),           -- sum of UAE price x qty
    discount_type   TEXT,                    -- 'amount' (AED) or 'percent'
    discount_value  NUMERIC(10,2),
    discount_aed    NUMERIC(10,2),           -- the discount in AED
    bundle_price    NUMERIC(10,2),           -- total_price - discount_aed
    stock_check     JSONB,                   -- Shopify stock of every product at Add: {sku: available}
    created_by      TEXT,
    created_at      TIMESTAMP DEFAULT NOW()
);
ALTER TABLE bundles ADD COLUMN IF NOT EXISTS updated_by TEXT;       -- Edit (2026-11-13): last change by
ALTER TABLE bundles ADD COLUMN IF NOT EXISTS updated_at TIMESTAMP;  -- and when
ALTER TABLE bundles ADD COLUMN IF NOT EXISTS active_until DATE;
ALTER TABLE bundles ADD COLUMN IF NOT EXISTS airtable_id TEXT;      -- Airtable import (2026-11-18): Bundle offers rec id
ALTER TABLE bundles ADD COLUMN IF NOT EXISTS description TEXT;      -- Airtable 'Description' (HTML), kept for later
CREATE UNIQUE INDEX IF NOT EXISTS bundles_airtable_id ON bundles (airtable_id) WHERE airtable_id IS NOT NULL;     -- listing period (2026-11-13): last day; NULL = no end
ALTER TABLE bundles ADD COLUMN IF NOT EXISTS shopify_id TEXT;       -- SECTION 9 (2026-12-07): the bundle's Shopify product
"""


def money(x):
    """Decimal with 2 places (AED)."""
    return Decimal(str(x)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


# ============================================================ SECTION 2b: NEW tables (database v2, step 6)
# 2026-11-30 (user: "start step 6"; design step 6 "Move bundles and Item Master pages").
# Once /newdb-bundles/run has copied the old bundles (newdb.py SECTION 3h), this page reads and saves
#   sales.bundles       one row per bundle (SKU, title, discount, active until ...)
#   sales.bundle_items  its products (core.products) + quantity, in the order picked
# The old table `bundles` is then left as it was (a backup, not changed any more).
# User's choice: the bundle price is worked out LIVE = products' current UAE price x qty - discount (not saved).
# Product name / SKU / UAE price / picture / stock still come from Item Master + Competitor table (live) until the
# Item Master page moves too - until then the new core tables are the copy made by step 2 (/newdb/run).
# To go back to the old table: BUNDLES_NEW_TABLES = False.
BUNDLES_NEW_TABLES = True
NEW_DONE_SQL = """SELECT to_regclass('sales.bundles') IS NOT NULL
                     AND to_regclass('public.newdb_reports') IS NOT NULL
                     AND EXISTS (SELECT 1 FROM public.newdb_reports
                                  WHERE report->>'job' = 'step 6: bundles -> sales.bundles'
                                    AND report->>'result' = 'SAVED') AS ok"""


class BundleError(Exception):
    """A problem to show the person (not a crash)."""


def use_new(cur):
    """True = this page uses sales.bundles (copy saved; on production only when switched on in Render)."""
    import newdb
    if not BUNDLES_NEW_TABLES or newdb.production_locked():
        return False
    # 2026-12-03 (production plan, user OK): on the production database the Bundles page (and the claude.ai
    # connector's "list bundles") use the new tables only when Render -> Environment also has NEWDB_BUNDLES=on.
    # Remove it = back to the old table at once.
    if newdb.db_name() == newdb.PRODUCTION_DB and not newdb.env_on("NEWDB_BUNDLES"):
        return False
    cur.execute(NEW_DONE_SQL)
    r = cur.fetchone()
    return bool(r["ok"] if isinstance(r, dict) else r[0])


def new_load(cur, bid=None, q=None):
    """Bundles from the new tables, in the SAME shape the page used before (items list, total_price,
    discount_aed, bundle_price ...), prices worked out live. bid = one bundle, q = search title / SKU."""
    where, params = "", []
    if bid is not None:
        where, params = "WHERE b.id = %s", [bid]
    elif q:
        where, params = "WHERE b.title ILIKE %s OR b.sku ILIKE %s", [f"%{q}%", f"%{q}%"]
    cur.execute(f"SELECT b.* FROM sales.bundles b {where} ORDER BY b.id DESC LIMIT 500", params)
    rows = [dict(r) for r in cur.fetchall()]
    if not rows:
        return []
    # last_price: our UAE price kept in the new tables even after an Item Master delete (M5 below)
    cur.execute("""SELECT bi.bundle_id, bi.qty, p.legacy_id AS fi, p.sku, p.product_name,
                          (SELECT pl.price FROM core.product_listings pl
                            WHERE pl.product_id = p.id AND pl.channel_code = 'web_uae') AS last_price
                     FROM sales.bundle_items bi JOIN core.products p ON p.id = bi.product_id
                    WHERE bi.bundle_id = ANY(%s) ORDER BY bi.bundle_id, bi.position""", ([r["id"] for r in rows],))
    lines = cur.fetchall()
    now = {r["fi"]: r for r in product_rows(cur, " WHERE im.fi_record_id = ANY(%s)",
                                            [list({l["fi"] for l in lines})], limit=len(lines) + 1)}
    by_bundle = {}
    for l in lines:
        p = now.get(l["fi"]) or {}
        # QA FIX M5 (2026-12-02, user: "no need to delete or change price"): a product deleted from Item Master
        # keeps its last UAE price, so the bundle price does not change (it was counted as AED 0 before).
        price = p.get("price") if p else (float(l["last_price"]) if l["last_price"] is not None else None)
        by_bundle.setdefault(l["bundle_id"], []).append(
            {"fi": l["fi"], "sku": p.get("sku") or l["sku"], "name": p.get("name") or l["product_name"],
             "qty": int(l["qty"]), "price": price or 0.0, "image": p.get("image")})
    for b in rows:
        b["items"] = by_bundle.get(b["id"], [])
        total = sum(money(it["price"]) * it["qty"] for it in b["items"])
        dval = money(b["discount_value"] or 0)
        disc = money(total * dval / 100) if b["discount_type"] == "percent" else dval
        b.update(total_price=total, discount_aed=disc, bundle_price=max(Decimal("0"), total - disc))
        if not b.get("updated_by"):                         # never changed after it was made
            b["updated_at"] = None
    return rows


def new_write(cur, bid, fields, items, user):
    """Save one bundle in the new tables. fields = sales.bundles column -> value; items = [(fi, qty)] in order.
    bid None = new bundle. Returns the bundle id. BundleError = tell the person why it was not saved."""
    fis = [fi for fi, _ in items]
    cur.execute("SELECT legacy_id, id FROM core.products WHERE legacy_id = ANY(%s)", (fis,))
    pid = {r["legacy_id"]: r["id"] for r in cur.fetchall()}
    missing = [fi for fi in fis if fi not in pid]
    if missing:
        raise BundleError("product not in the new tables yet (made in Item Master after the step 2 copy): "
                          + ", ".join(missing))
    if "sku" in fields:
        cur.execute("SELECT id FROM sales.bundles WHERE upper(sku) = upper(%s) AND id <> %s",
                    (fields["sku"], bid if bid is not None else -1))
        other = cur.fetchone()
        if other:
            raise BundleError(f"bundle #{other['id']} already has SKU {fields['sku']} - edit that bundle instead")
    cols = list(fields)
    vals = [psycopg2.extras.Json(v) if isinstance(v, (dict, list)) else v for v in fields.values()]
    if bid is None:
        cur.execute(f"INSERT INTO sales.bundles ({', '.join(cols)}, created_by) "
                    f"VALUES ({', '.join(['%s'] * len(cols))}, %s) RETURNING id", vals + [user])
    else:
        cur.execute(f"UPDATE sales.bundles SET {', '.join(c + ' = %s' for c in cols)}, updated_by = %s, "
                    f"updated_at = now() WHERE id = %s RETURNING id", vals + [user, bid])
    got = cur.fetchone()
    if not got:
        raise BundleError("bundle not found (removed?)")
    bid = got["id"]
    cur.execute("DELETE FROM sales.bundle_items WHERE bundle_id = %s", (bid,))
    psycopg2.extras.execute_values(cur, "INSERT INTO sales.bundle_items (bundle_id, product_id, qty, position) VALUES %s",
                                   [(bid, pid[fi], q, n) for n, (fi, q) in enumerate(items, 1)])
    return bid


# ---- LISTING PERIOD (2026-11-13, user: "if date given the stock will be zero after the date, otherwise infinity")
LISTING_TZ = ZoneInfo("Asia/Dubai")        # the day changes at midnight UAE time


def today_ae():
    return datetime.now(LISTING_TZ).date()


def bundle_key(items, price):
    """What makes two bundles 'the same' (user 2026-12-02: same products, price, SKU): products + quantities + price.
    (The SKU is made from the products, so same products = same SKU.)"""
    if isinstance(items, str):
        items = json.loads(items or "[]")
    return (tuple(sorted((str(it.get("fi") or ""), int(it.get("qty") or 1)) for it in items or [])),
            money(price or 0))


def same_bundle(items_a, price_a, items_b, price_b):
    return bundle_key(items_a, price_a) == bundle_key(items_b, price_b)


def audit_view(conn, bid):
    """QA FIX M6 (2026-12-02): one bundle as shown in the Change history (title, SKU, products, discount, price),
    from the new or the old table. None = no such bundle."""
    if bid is None:
        return None
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    try:
        if use_new(cur):
            b = (new_load(cur, bid=bid) or [None])[0]
        else:
            cur.execute("SELECT * FROM bundles WHERE id = %s", (bid,))
            b = cur.fetchone()
            if b and isinstance(b["items"], str):
                b = dict(b, items=json.loads(b["items"] or "[]"))
        if not b:
            return None
        return {"title": b["title"], "sku": b["sku"],
                "products": ", ".join(f"{it.get('qty') or 1} x {it.get('sku') or it.get('fi')}" for it in b["items"] or []),
                "discount": f"{float(b['discount_value'] or 0):g}{' %' if b['discount_type'] == 'percent' else ' AED'}",
                "bundle_price": float(b["bundle_price"] or 0),
                "active_until": b["active_until"].isoformat() if b.get("active_until") else None,
                "shopify_id": str(b["shopify_id"]) if b.get("shopify_id") else None,    # SECTION 9
                # SECTION 11: typed prices ("Kuwait 25.00 / was 30.00"), None = all automatic
                "typed_prices": "; ".join(
                    f"{c.replace('_price', '').capitalize()} {p if p is not None else 'auto'} / was "
                    f"{t if t is not None else 'auto'}" for c, (p, t) in sorted(typed_prices(cur, [bid]).get(bid, {}).items()))
                or None,
                # SECTION 10: the description as plain text, shortened (the Change history shows it changed)
                "description": (re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", b.get("description") or "")).strip()[:300]
                                or None)}
    finally:
        cur.close()


def bundle_stock(items, stock_of, active_until, today=None):
    """How many bundles can be sold: 0 after active_until (that day itself still counts), else the
    smallest (product stock // qty) over its products, from OUR database (our_stock_qty). None = a stock not known."""
    if active_until and (today or today_ae()) > active_until:
        return 0
    n = None
    for it in items or []:
        st = stock_of.get(it.get("fi"))
        if st is None:
            return None
        k = max(0, int(st)) // max(1, int(it.get("qty") or 1))
        n = k if n is None else min(n, k)
    return n


# ============================================================ SECTION 3: products
_hooks = {}

PRODUCT_SQL = """
SELECT im.fi_record_id AS fi, im.sku, COALESCE(NULLIF(im.product_name, ''), ct.product_name) AS name, im.brand,
       COALESCE(ct.uae_price, im.uae_price) AS price, im.image_urls, im.shopify_id,
       ct.our_stock_qty AS stock, ct.our_link
  FROM item_master im LEFT JOIN competitor_table ct ON ct.fi_record_id = im.fi_record_id
"""


def first_image(urls):
    """First link of image_urls (one link per line) or None."""
    for line in (urls or "").splitlines():
        if line.strip().startswith("http"):
            return line.strip()
    return None


def product_rows(cur, where, params, limit=15):
    cur.execute(PRODUCT_SQL + where + " LIMIT %s", (*params, limit))
    out = []
    for r in cur.fetchall():
        out.append({"fi": r["fi"], "sku": (r["sku"] or "").strip(), "name": r["name"] or r["sku"] or r["fi"],
                    "brand": r["brand"], "price": float(r["price"]) if r["price"] is not None else None,
                    "image": first_image(r["image_urls"]), "shopify_id": (r["shopify_id"] or "").strip(),
                    "stock": float(r["stock"]) if r["stock"] is not None else None, "on_site": bool(r["our_link"])})
    return out


@bundle_bp.get("/bundle/products")
def bundle_products():
    """?q=words -> up to PICK_LIMIT products for the "Select products" popup (every word in SKU / brand / name /
    perfume / barcode, like the Item Master search). Empty q -> the first products (popup opens with a list)."""
    q = (request.args.get("q") or "").strip()
    words = [w for w in re.split(r"\s+", q) if w][:6]
    where = (" WHERE " + " AND ".join(
        "(COALESCE(im.sku,'') || ' ' || COALESCE(im.brand,'') || ' ' || COALESCE(im.product_name,'') || ' ' || "
        "COALESCE(im.perfume_name,'') || ' ' || COALESCE(im.barcode,'')) ILIKE %s" for _ in words)) if words else ""
    where += " ORDER BY (ct.our_link IS NULL), im.brand, im.product_name"
    conn = _hooks["connect"]()
    try:
        items = product_rows(conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor), where,
                             [f"%{w}%" for w in words], limit=PICK_LIMIT)
    finally:
        conn.close()
    log(f"[BUNDLE] search {q!r}: {len(items)} products")
    return jsonify({"ok": True, "items": items})


# ============================================================ SECTION 4: Shopify stock
def shopify_stock(sku, shopify_id):
    """Live Shopify 'available' of this SKU (all locations) -> (number, None) or (None, reason)."""
    import shopify_create as sc
    import item_edit
    if not (sc.SHOP and sc.TOKEN):
        return None, "Shopify is not set up (SHOPIFY_SHOP / token missing in Render)"
    found = item_edit._find_in_shopify(sc, sku.upper(), shopify_id)
    if not found:
        return None, "not found in Shopify"
    _, vid, _ = found
    r = sc.shopify_rest("GET", f"variants/{vid}.json?fields=id,sku,inventory_quantity")
    if not r.ok:
        return None, f"Shopify answered HTTP {r.status_code}"
    return int((r.json().get("variant") or {}).get("inventory_quantity") or 0), None


def shopify_check(perfumes):
    """2026-12-07: {fi: (sku, shopify_id)} of perfumes with no website link yet -> {fi: (status, stock)} of the
    ones Shopify still has (status = active / draft / archived; stock = the SKU's variant stock, None if not
    known). A perfume missing from the answer is gone from Shopify. None = Shopify could not be asked.
    Read only: one GET of up to 250 products, never changes anything."""
    import shopify_create as sc
    if _shop_ok(sc):
        return None
    ids = {}
    for fi, (sku, sid) in perfumes.items():
        num = re.sub(r"\D", "", str(sid or "").rsplit("/", 1)[-1])   # "123" or "gid://shopify/Product/123"
        if num:
            ids.setdefault(num, []).append((fi, (sku or "").strip().upper()))
    if not ids:
        return {}
    try:
        r = sc.shopify_rest("GET", "products.json?limit=250&fields=id,status,variants&ids="
                            + ",".join(list(ids)[:250]))
        if not r.ok:
            log(f"[BUNDLE] Shopify check: HTTP {r.status_code}")
            return None
        out = {}
        for p in r.json().get("products") or []:
            for fi, sku in ids.get(str(p.get("id")), []):
                vs = p.get("variants") or []
                v = next((v for v in vs if (v.get("sku") or "").strip().upper() == sku), vs[0] if vs else None)
                qty = v.get("inventory_quantity") if v else None
                out[fi] = ((p.get("status") or "").lower(), int(qty) if qty is not None else None)
        log(f"[BUNDLE] Shopify check: {len(out)} of {len(perfumes)} perfumes without a website link are in Shopify")
        return out
    except Exception as ex:
        log(f"[BUNDLE] Shopify check failed: {ex}")
        return None


# ============================================================ SECTION 5: create / edit
@bundle_bp.post("/bundle/create")
def bundle_create():
    """Add bundle (Create bundle form)."""
    return _save_bundle(None)


@bundle_bp.post("/bundle/update")
def bundle_update():
    """Save changes (Edit on the Bundles list, 2026-11-13). Body = create's + "id". SAME checks as Add
    (live Shopify stock too); title / SKU / prices made again from the products now picked."""
    try:
        bid = int((request.get_json(silent=True) or {}).get("id"))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "no bundle given"}), 400
    resp = _save_bundle(bid)
    # SECTION 9 (2026-12-07): a bundle already in Shopify -> its title, perfumes and prices are updated there too
    if isinstance(resp, tuple) or not (resp.get_json() or {}).get("ok"):
        return resp                                          # not saved -> nothing for Shopify
    d = resp.get_json()
    sid = _bundle_sid(bid)
    # 2026-12-07 Edit inside the card: 'Update in shopify' tick box (like Item Master); not sent = ticked
    if sid and (request.get_json(silent=True) or {}).get("to_shopify", True):
        d["shopify"] = shopify_push(bid, g.get("user"))
    return jsonify(d)


def _save_bundle(bid):
    """Body: {items: [{fi, qty}], title, discount_type: 'amount'|'percent', discount_value}.
    Prices / SKUs / names come from OUR database (not from the page). Every product must have stock in Shopify
    (>= its quantity), else nothing is saved and the answer lists the products that block it.
    bid None = INSERT a new bundle, else UPDATE bundle bid."""
    # 2026-12-19, user: "seperate options for create ,edit ,delete": new bundle = bundles.create, change one = bundles.edit
    if not can("bundles.create" if bid is None else "bundles.edit"):
        return jsonify({"ok": False, "error": "Your role does not allow this."}), 403
    body = request.get_json(silent=True) or {}
    what = "Add" if bid is None else f"Edit #{bid}"
    lines = body.get("items") or []
    # ---- check what was sent
    picked, seen = [], set()
    for it in lines:
        fi = str((it or {}).get("fi") or "").strip()
        try:
            qty = int((it or {}).get("qty") or 0)
        except (TypeError, ValueError):
            qty = 0
        if not fi:
            continue
        if fi in seen:
            return jsonify({"ok": False, "error": "The same product is picked twice - use its quantity instead"}), 400
        if not 1 <= qty <= MAX_QTY:
            return jsonify({"ok": False, "error": f"Quantity must be 1 - {MAX_QTY}"}), 400
        seen.add(fi)
        picked.append((fi, qty))
    if not MIN_ITEMS <= len(picked) <= MAX_ITEMS:
        return jsonify({"ok": False, "error": f"Pick {MIN_ITEMS} to {MAX_ITEMS} products"}), 400
    dtype = body.get("discount_type") if body.get("discount_type") in ("amount", "percent") else "amount"
    until_txt = str(body.get("active_until") or "").strip()            # 'YYYY-MM-DD' or '' = no end date
    try:
        until = date.fromisoformat(until_txt) if until_txt else None
    except ValueError:
        return jsonify({"ok": False, "error": "Active until: not a valid date"}), 400
    if until and bid is None and until < today_ae():
        return jsonify({"ok": False, "error": "Active until cannot be a past date"}), 400
    try:
        dval = money(body.get("discount_value") or 0)
    except Exception:
        return jsonify({"ok": False, "error": "Discount must be a number"}), 400
    if dval < 0 or (dtype == "percent" and dval > 100):
        return jsonify({"ok": False, "error": "Discount must be 0 - 100 %" if dtype == "percent"
                        else "Discount cannot be below 0"}), 400

    conn = _hooks["connect"]()
    try:
        cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        cur.execute(BUNDLES_CREATE)
        rows = {r["fi"]: r for r in product_rows(cur, " WHERE im.fi_record_id = ANY(%s)",
                                                 [[fi for fi, _ in picked]], limit=MAX_ITEMS)}
        conn.commit()
        problems, items = [], []
        for fi, qty in picked:
            r = rows.get(fi)
            if not r:
                problems.append(f"{fi}: not in Item Master")
                continue
            if not r["sku"]:
                problems.append(f"{r['name']}: has no SKU")
            if r["price"] is None or r["price"] <= 0:
                problems.append(f"{r['name']}: has no UAE price")
            items.append({"fi": fi, "sku": r["sku"], "name": r["name"], "qty": qty, "price": r["price"],
                          "image": r["image"], "shopify_id": r["shopify_id"]})
        if problems:
            return jsonify({"ok": False, "error": "Cannot add: " + "; ".join(problems)}), 400
        # ---- 5. every product must have stock in SHOPIFY (>= quantity)
        stock, out = {}, []
        for it in items:
            try:
                avail, why = shopify_stock(it["sku"], it["shopify_id"])
            except Exception as ex:
                avail, why = None, f"Shopify error: {str(ex)[:120]}"
            stock[it["sku"]] = avail
            if avail is None:
                out.append(f"{it['name']} ({it['sku']}): {why}")
            elif avail < it["qty"]:
                out.append(f"{it['name']} ({it['sku']}): only {avail} in stock in Shopify, bundle needs {it['qty']}")
        log(f"[BUNDLE] {g.get('user')} {what}: Shopify stock {stock}")
        if out:
            log(f"[BUNDLE] {what} NOT saved - out of stock: {out}")
            return jsonify({"ok": False, "error": ("Not added" if bid is None else "Not saved")
                            + " - out of stock in Shopify: " + "; ".join(out),
                            "stock": stock}), 409
        # ---- price, title, SKU
        total = sum(money(it["price"]) * it["qty"] for it in items)
        disc = money(total * dval / 100) if dtype == "percent" else dval
        if disc >= total:
            return jsonify({"ok": False, "error": f"Discount (AED {disc}) must be smaller than the total (AED {total})"}), 400
        default_title = " + ".join(it["name"] for it in items)
        title = re.sub(r"\s+", " ", str(body.get("title") or "")).strip()[:300] or default_title
        sku = SKU_JOIN.join(it["sku"].upper() for it in items)
        for it in items:
            it.pop("shopify_id", None)
        import audit                                         # QA FIX M6: change history
        before = audit_view(conn, bid)
        if use_new(cur):                                     # database v2 (SECTION 2b): sales.bundles
            try:
                bid = new_write(cur, bid, {"title": title, "sku": sku, "discount_type": dtype, "discount_value": dval,
                                           "active_until": until, "stock_check": stock},
                                [(it["fi"], it["qty"]) for it in items], g.get("user"))
                if "prices" in body:                         # SECTION 11: Edit's price boxes (empty = automatic)
                    save_typed_prices(cur, bid, body["prices"], g.get("user"))
            except BundleError as ex:
                conn.rollback()
                return jsonify({"ok": False, "error": ("Not added: " if what == "Add" else "Not saved: ") + str(ex)}), 400
            audit.write(cur, "bundles", bid, before, audit_view(conn, bid))
            conn.commit()
            log(f"[BUNDLE] {what} saved #{bid} in sales.bundles '{title}' SKU {sku}: total {total} - {disc} = "
                f"{total - disc}, active until {until or 'no end date'}")
            return jsonify({"ok": True, "id": bid, "sku": sku, "title": title, "bundle_price": float(total - disc)})
        # Duplicate bundles (2026-12-02 on test, brought to production 2026-12-03 - user: "if there are 2 bundle with
        # same product, price, sku neglect one"): a bundle with the SAME SKU, the SAME products (and quantities) and
        # the SAME bundle price as another bundle is not saved again. (The new tables above already refuse any second
        # bundle with the same SKU.)
        cur.execute("SELECT id, items, bundle_price FROM bundles WHERE upper(sku) = upper(%s) AND id <> %s",
                    (sku, bid if bid is not None else -1))
        twin = next((r["id"] for r in cur.fetchall() if same_bundle(r["items"], r["bundle_price"], items, total - disc)),
                    None)
        if twin:
            log(f"[BUNDLE] {what} NOT saved - same products, SKU and price as bundle #{twin}")
            return jsonify({"ok": False, "error": ("Not added" if bid is None else "Not saved")
                            + f" - bundle #{twin} already has the same products, SKU {sku} and price"}), 409
        vals = (title, sku, json.dumps(items), total, dtype, dval, disc, total - disc, json.dumps(stock), until,
                g.get("user"))
        if bid is None:
            cur.execute("""INSERT INTO bundles (title, sku, items, total_price, discount_type, discount_value, discount_aed,
                                                bundle_price, stock_check, active_until, created_by)
                           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id""", vals)
        else:
            cur.execute("""UPDATE bundles SET title = %s, sku = %s, items = %s, total_price = %s, discount_type = %s,
                                              discount_value = %s, discount_aed = %s, bundle_price = %s,
                                              stock_check = %s, active_until = %s, updated_by = %s, updated_at = NOW()
                           WHERE id = %s RETURNING id""", vals + (bid,))
        got = cur.fetchone()
        if not got:
            conn.rollback()
            return jsonify({"ok": False, "error": "bundle not found (removed?)"}), 404
        bid = got["id"]
        audit.write(cur, "bundles", bid, before, audit_view(conn, bid))
        conn.commit()
    except Exception as ex:
        conn.rollback()
        log(f"[BUNDLE] ERROR {ex}")
        return jsonify({"ok": False, "error": str(ex)[:200]}), 500
    finally:
        conn.close()
    log(f"[BUNDLE] {what} saved #{bid} '{title}' SKU {sku}: total {total} - {disc} = {total - disc}, "
        f"active until {until or 'no end date'}")
    return jsonify({"ok": True, "id": bid, "sku": sku, "title": title, "bundle_price": float(total - disc)})


# ============================================================ SECTION 6: pages
PAGE_HEAD = """<!doctype html><html><head><title>@@TITLE@@ - Bundle</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
 :root{--bg:#1c1b19;--card:#252420;--line:#3a3833;--text:#f2efe9;--muted:#a9a397;--gold:#d8b76e;--yellow:#f2d675}
 *{box-sizing:border-box}
 body{margin:0;background:var(--bg);color:var(--text);font-family:Roboto,-apple-system,Segoe UI,Arial,sans-serif}
 .page{max-width:none;margin:0 auto;padding:22px 18px 40px}   /* FULL WIDTH (2026-12-18, user: "i want to change the whole competitor system's with as full size"): no 920px limit */
 h1{font-size:26px;margin:4px 0 18px}
 .topbar{display:flex;justify-content:space-between;align-items:baseline;gap:12px;flex-wrap:wrap}
 .who{color:var(--muted);font-size:14px} .who b{color:var(--text)} .who a{color:var(--gold)}
 {{ nav_css|safe }}
 .card{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:20px 22px;margin-top:14px}
 .card h2{font-size:20px;margin:0 0 4px}
 .sub{color:var(--muted);font-size:14px;margin:0 0 14px}
 input,select{background:var(--bg);color:var(--text);border:1px solid var(--line);border-radius:10px;padding:10px 12px;
              font-size:15px;font-family:inherit}
 .btn{background:var(--yellow);color:#1c1b19;border:0;border-radius:10px;padding:11px 20px;font-weight:700;font-size:15px;cursor:pointer}
 .btn:disabled{opacity:.5;cursor:default}
 .ghost{background:none;color:var(--text);border:1px solid var(--line);border-radius:10px;padding:9px 14px;cursor:pointer;font-size:14px}
 .thumb{width:46px;height:46px;border-radius:8px;object-fit:cover;background:#111;flex:0 0 46px;display:flex;align-items:center;
        justify-content:center;color:var(--muted);font-size:20px}
 .muted{color:var(--muted)} .ok{color:#8fd19e} .err{color:#e0806c}
</style>"""

FORM_HTML = PAGE_HEAD.replace("@@TITLE@@", "Create bundle") + r"""
<style>
 .lines{display:flex;flex-direction:column;gap:10px}
 .line{display:flex;gap:10px;align-items:center;border:1px solid var(--line);border-radius:12px;padding:10px;position:relative}
 .line .num{width:24px;height:24px;border-radius:50%;background:var(--line);display:flex;align-items:center;justify-content:center;
            font-size:13px;flex:0 0 24px}
 .chosen{flex:1;display:flex;gap:10px;align-items:center;min-width:0}
 .chosen .t{flex:1;min-width:0} .chosen .t b{display:block;font-size:14px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
 .chosen small{color:var(--muted)}
 .qty{display:flex;align-items:center;gap:6px} .qty input{width:64px;text-align:center}
 .x{background:none;border:0;color:var(--muted);font-size:20px;cursor:pointer;padding:4px 8px}
 .x:hover{color:#e0806c}
 .row2{display:grid;grid-template-columns:1fr;gap:6px;margin-top:6px}
 label.l{font-weight:600;font-size:14px}
 .title-in{width:100%}
 .reset{background:none;border:0;color:var(--gold);cursor:pointer;font-size:13px;padding:0;text-decoration:underline}
 .seg{display:inline-flex;border:1px solid var(--line);border-radius:10px;overflow:hidden}
 .seg button{background:none;border:0;color:var(--text);padding:9px 16px;cursor:pointer;font-weight:600}
 .seg button.on{background:var(--yellow);color:#1c1b19}
 .disc{display:flex;gap:10px;align-items:center;flex-wrap:wrap}
 .disc input{width:130px}
 .sum{display:grid;grid-template-columns:1fr auto;gap:6px 18px;font-size:15px;max-width:380px}
 .sum .big{font-size:22px;font-weight:700;color:var(--yellow)}
 .skubox{font-family:ui-monospace,Consolas,monospace;background:var(--bg);border:1px solid var(--line);border-radius:10px;
         padding:10px 12px;word-break:break-all}
 .msg{margin-top:12px;font-size:14px}
 .empty{color:var(--muted);font-size:14px;padding:14px;border:1px dashed var(--line);border-radius:12px;text-align:center}
 /* "Select products" popup (like Shopify's) */
 .pick-bg{position:fixed;inset:0;background:rgba(0,0,0,.6);z-index:200;display:flex;align-items:center;justify-content:center;padding:16px}
 .pick-bg[hidden]{display:none}
 .pick-box{background:var(--card);border:1px solid var(--line);border-radius:16px;width:min(760px,100%);max-height:88vh;
           display:flex;flex-direction:column;box-shadow:0 20px 60px rgba(0,0,0,.6)}
 .pick-head{display:flex;justify-content:space-between;align-items:center;padding:16px 20px;font-size:18px}
 .pclose{background:none;border:1px solid var(--line);color:var(--text);width:34px;height:34px;border-radius:50%;font-size:20px;cursor:pointer}
 .pick-search{padding:0 20px 12px} .pick-search input{width:100%}
 .pcols,.prow{display:grid;grid-template-columns:28px 52px 1fr 90px 110px;gap:10px;align-items:center}
 .pcols{padding:8px 20px;border-top:1px solid var(--line);border-bottom:1px solid var(--line);color:var(--muted);font-size:13px}
 .pick-list{overflow:auto;flex:1;min-height:200px}
 .prow{padding:10px 20px;border-bottom:1px solid var(--line);cursor:pointer}
 .prow:hover{background:#2d2b26} .prow.off{opacity:.45;cursor:default}
 .prow input{width:18px;height:18px;padding:0;accent-color:#f2d675}
 .pname span{display:block;font-size:14px} .pname small{color:var(--muted);font-size:12px}
 .pavail{font-size:14px} .pavail.zero{color:#f0a35e}
 .pprice{text-align:right;font-size:14px;white-space:nowrap}
 .pempty{padding:24px 20px;color:var(--muted);text-align:center}
 .pick-foot{display:flex;justify-content:space-between;align-items:center;gap:10px;padding:12px 20px;border-top:1px solid var(--line)}
 .pcount{background:var(--bg);border-radius:20px;padding:6px 12px;color:var(--muted);font-size:13px}
 @media (max-width:600px){ .pcols,.prow{grid-template-columns:24px 44px 1fr 70px} .pprice,.pcols span:last-child{display:none} }
</style></head><body><div class="page">
<div class="topbar"><h1>{{ 'Edit bundle' if edit else 'Create bundle' }}</h1>
  {% if g.user %}<span class="who">Logged in as <b>{{ g.user }}</b> · <a href="/logout">Log out</a></span>{% endif %}</div>
{{ nav_html|safe }}
{% if not admin %}
<div class="card"><p class="sub">Your role does not allow creating or editing bundles. <a href="/bundle" style="color:var(--gold)">See the bundles</a></p></div>
{% else %}
<div class="card">
  <h2>1. Products</h2>
  <p class="sub">Pick {{ min_items }} to {{ max_items }} products and set each quantity.</p>
  <div class="lines" id="lines"></div>
  <div style="margin-top:10px"><button type="button" class="ghost" id="openPick" onclick="openPicker()">Select products</button>
    <span class="muted" id="lineInfo" style="font-size:13px;margin-left:8px"></span></div>
</div>
{# "Select products" popup like Shopify's (search, tick, picture, Available, Price; N/5 selected; Cancel / Add) #}
<div class="pick-bg" id="pickBg" hidden onclick="if (event.target === this) closePicker()">
  <div class="pick-box" role="dialog" aria-label="Select products">
    <div class="pick-head"><b>Select products</b><button type="button" class="pclose" onclick="closePicker()" aria-label="Close">&times;</button></div>
    <div class="pick-search"><input id="pickSearch" placeholder="Search products (name, brand, SKU, barcode)" oninput="loadPick(this.value)"
         onkeydown="if (event.key === 'Escape') closePicker()"></div>
    <div class="pcols"><span></span><span></span><span>Product</span><span>Available</span><span style="text-align:right">Price</span></div>
    <div class="pick-list" id="pickList"></div>
    <div class="pick-foot"><span class="pcount" id="pickN"></span>
      <span><button type="button" class="ghost" onclick="closePicker()">Cancel</button>
            <button type="button" class="btn" id="pickAdd" onclick="pickDone()">Add</button></span></div>
  </div>
</div>
<div class="card">
  <h2>2. Bundle title</h2>
  <div class="row2">
    <input class="title-in" id="title" placeholder="Pick products first" oninput="titleTouched=true; refresh()">
    <span><button type="button" class="reset" onclick="titleTouched=false; refresh()">Use the default title</button>
      <span class="muted" style="font-size:13px"> (product names joined with +)</span></span>
  </div>
</div>
<div class="card">
  <h2>3. Bundle discount</h2>
  <div class="disc">
    <div class="seg"><button type="button" id="segAmt" class="on" onclick="setType('amount')">Amount (AED)</button>
      <button type="button" id="segPct" onclick="setType('percent')">Percent (%)</button></div>
    <input type="number" id="dval" min="0" step="0.01" value="0" oninput="refresh()">
  </div>
  <div class="sum" style="margin-top:14px">
    <span class="muted">Products total (UAE price x qty)</span><span id="sTotal">AED 0.00</span>
    <span class="muted">Discount</span><span id="sDisc">- AED 0.00</span>
    <span>Bundle price</span><span class="big" id="sPrice">AED 0.00</span>
  </div>
</div>
<div class="card">
  <h2>4. Auto SKU</h2>
  <div class="skubox" id="sku">-</div>
</div>
<div class="card">
  <h2>5. Listing period</h2>
  <p class="sub">Last day the bundle is sold. After this date its stock becomes 0. Empty = no end date.</p>
  <div class="row2">
    <span class="muted">Active until</span>
    <input type="date" id="until" min="{{ today }}" oninput="refresh()" style="max-width:200px">
    <button type="button" class="reset" onclick="document.getElementById('until').value=''; refresh()">No end date</button>
    <span class="muted" id="untilInfo" style="font-size:13px"></span>
  </div>
</div>
<div class="card">
  <h2>6. {{ 'Save' if edit else 'Add' }}</h2>
  <p class="sub">The bundle is {{ 'saved' if edit else 'added' }} only when EVERY product has enough stock in Shopify ({{ shop or 'Shopify not set up' }}).</p>
  <button type="button" class="btn" id="addBtn" onclick="addBundle()" disabled>{{ 'Save changes' if edit else 'Add bundle' }}</button>
  {% if edit %}<a class="ghost" href="/bundle" style="text-decoration:none;margin-left:8px">Cancel</a>{% endif %}
  <div class="msg" id="msg"></div>
</div>
<script>
  // ---- Create bundle form (bundle.py): pick products -> title / discount / SKU follow -> Add (Shopify stock check) ----
  var MIN = {{ min_items }}, MAX = {{ max_items }}, MAXQ = {{ max_qty }}, JOIN = {{ sku_join|tojson }};
  var lines = [], titleTouched = false, dtype = "amount", timer = null;
  var EDIT = {{ edit|tojson }};                        // Edit (2026-11-13): saved bundle, else null = new bundle
  function el(t, c, txt) { var e = document.createElement(t); if (c) e.className = c; if (txt != null) e.textContent = txt; return e; }
  function aed(n) { return "AED " + (Math.round(n * 100) / 100).toFixed(2); }
  function thumb(src) {
    if (src) { var i = el("img", "thumb"); i.src = src; i.alt = ""; i.loading = "lazy"; return i; }
    return el("div", "thumb", "□");
  }
  // ---- chosen products (lines) ----
  function removeLine(i) { console.log("[BUNDLE] removed " + lines[i].p.sku); lines.splice(i, 1); draw(); }
  function draw() {
    var box = document.getElementById("lines"); box.innerHTML = "";
    if (!lines.length) box.appendChild(el("div", "empty", "No products yet - click “Select products”."));
    lines.forEach(function (ln, i) {
      var row = el("div", "line"); row.appendChild(el("span", "num", String(i + 1)));
      var c = el("div", "chosen"); c.appendChild(thumb(ln.p.image));
      var t = el("div", "t"); t.appendChild(el("b", "", ln.p.name));
      t.appendChild(el("small", "", (ln.p.sku || "no SKU") + " · " + (ln.p.price != null ? aed(ln.p.price) : "no UAE price") +
                       " · Available " + (ln.p.stock != null ? ln.p.stock : "-")));
      c.appendChild(t); row.appendChild(c);
      var q = el("div", "qty"); q.appendChild(el("span", "muted", "Qty"));
      var qi = el("input"); qi.type = "number"; qi.min = 1; qi.max = MAXQ; qi.value = ln.qty;
      qi.oninput = function () { ln.qty = Math.max(1, Math.min(MAXQ, parseInt(qi.value || "1", 10))); refresh(); };
      q.appendChild(qi); row.appendChild(q);
      var x = el("button", "x", "×"); x.type = "button"; x.title = "Remove"; x.onclick = function () { removeLine(i); };
      row.appendChild(x); box.appendChild(row);
    });
    document.getElementById("lineInfo").textContent = lines.length + " of " + MAX + " products" +
        (lines.length < MIN ? " · pick at least " + MIN : "");
    refresh();
  }
  // ---- "Select products" popup (like Shopify's): search + list with tick, picture, Available, Price ----
  var pickSel = {};                                    // fi -> product, ticked in the popup
  function openPicker() {
    pickSel = {}; lines.forEach(function (l) { pickSel[l.p.fi] = l.p; });   // already chosen = ticked
    document.getElementById("pickBg").hidden = false;
    var s = document.getElementById("pickSearch"); s.value = ""; s.focus();
    loadPick(""); pickCount();
    console.log("[BUNDLE] Select products opened");
  }
  function closePicker() { document.getElementById("pickBg").hidden = true; }
  function pickCount() {
    var n = Object.keys(pickSel).length;
    document.getElementById("pickN").textContent = n + "/" + MAX + " products selected";
    document.getElementById("pickAdd").disabled = n === 0;
    document.querySelectorAll("#pickList input[type=checkbox]").forEach(function (cb) {
      cb.disabled = !cb.checked && n >= MAX;                 // 5 ticked -> the others are locked
      cb.closest(".prow").classList.toggle("off", cb.disabled);
    });
  }
  function loadPick(q) {
    clearTimeout(timer);
    timer = setTimeout(async function () {
      var list = document.getElementById("pickList"); list.innerHTML = "";
      list.appendChild(el("div", "pempty", "Loading ..."));
      try {
        var r = await fetch("/bundle/products?q=" + encodeURIComponent(q)), d = await r.json();
        list.innerHTML = "";
        if (!d.items.length) { list.appendChild(el("div", "pempty", "No product found")); return; }
        d.items.forEach(function (p) {
          var row = el("label", "prow"), cb = el("input");
          cb.type = "checkbox"; cb.checked = !!pickSel[p.fi];
          cb.onchange = function () { if (cb.checked) pickSel[p.fi] = p; else delete pickSel[p.fi]; pickCount(); };
          row.appendChild(cb); row.appendChild(thumb(p.image));
          var t = el("div", "pname"); t.appendChild(el("span", "", p.name));
          t.appendChild(el("small", "", (p.sku || "no SKU") + (p.on_site ? "" : " · not on fragrantsouq.com")));
          row.appendChild(t);
          var av = el("div", "pavail" + (p.stock != null && p.stock <= 0 ? " zero" : ""),
                      (p.stock != null && p.stock <= 0 ? "⚠ " : "") + (p.stock != null ? p.stock : "-"));
          row.appendChild(av);
          row.appendChild(el("div", "pprice", p.price != null ? aed(p.price) : "-"));
          list.appendChild(row);
        });
        pickCount();
      } catch (e) { list.innerHTML = ""; list.appendChild(el("div", "pempty", "Could not load: " + e.message)); }
    }, q ? 250 : 0);
  }
  function pickDone() {                               // Add: ticked products become the bundle lines (order kept)
    var keep = {}; lines.forEach(function (l) { keep[l.p.fi] = l; });
    var next = [];
    lines.forEach(function (l) { if (pickSel[l.p.fi]) next.push(l); });          // still ticked: keep qty
    Object.keys(pickSel).forEach(function (fi) { if (!keep[fi]) next.push({p: pickSel[fi], qty: 1}); });
    lines = next.slice(0, MAX);
    console.log("[BUNDLE] products: " + lines.map(function (l) { return l.p.sku; }).join(", "));
    closePicker(); draw();
  }
  function setType(t) {
    dtype = t;
    document.getElementById("segAmt").className = t === "amount" ? "on" : "";
    document.getElementById("segPct").className = t === "percent" ? "on" : "";
    refresh();
  }
  function refresh() {
    var chosen = lines.filter(function (l) { return l.p; });
    var total = chosen.reduce(function (s, l) { return s + (l.p.price || 0) * l.qty; }, 0);
    var v = parseFloat(document.getElementById("dval").value || "0") || 0;
    var disc = dtype === "percent" ? total * v / 100 : v;
    document.getElementById("sTotal").textContent = aed(total);
    document.getElementById("sDisc").textContent = "- " + aed(disc);
    document.getElementById("sPrice").textContent = aed(Math.max(0, total - disc));
    var ti = document.getElementById("title");
    if (!titleTouched) ti.value = chosen.map(function (l) { return l.p.name; }).join(" + ");
    document.getElementById("sku").textContent = chosen.length ? chosen.map(function (l) { return (l.p.sku || "?").toUpperCase(); }).join(JOIN) : "-";
    var bad = chosen.some(function (l) { return !l.p.sku || l.p.price == null; });
    var okDisc = v >= 0 && (dtype === "amount" ? disc < total : v <= 100 && disc < total);
    document.getElementById("addBtn").disabled = chosen.length < MIN || bad || !okDisc || !ti.value.trim();
    var u = document.getElementById("until").value;                  // listing period text
    document.getElementById("untilInfo").textContent = u ? "Stock 0 from the day after " + u : "No end date (always active)";
    var m = document.getElementById("msg");
    if (!m.dataset.keep) m.textContent = chosen.length < MIN ? "Pick at least " + MIN + " products." :
        bad ? "A product has no SKU or no UAE price." : !okDisc ? "The discount must be smaller than the total." : "";
    m.className = "msg muted";
  }
  async function addBundle() {
    var btn = document.getElementById("addBtn"), m = document.getElementById("msg");
    var items = lines.filter(function (l) { return l.p; }).map(function (l) { return {fi: l.p.fi, qty: l.qty}; });
    btn.disabled = true; m.dataset.keep = "1"; m.className = "msg"; m.textContent = "Checking the stock in Shopify ...";
    try {
      var r = await fetch(EDIT ? "/bundle/update" : "/bundle/create", {method: "POST", headers: {"Content-Type": "application/json"},
        body: JSON.stringify({id: EDIT ? EDIT.id : null, items: items, title: document.getElementById("title").value,
                              discount_type: dtype, discount_value: document.getElementById("dval").value,
                              active_until: document.getElementById("until").value})});
      var d = await r.json().catch(function () { return {ok: false, error: "HTTP " + r.status}; });
      if (!d.ok) throw new Error(d.error || ("HTTP " + r.status));
      m.className = "msg ok"; m.textContent = (EDIT ? "Saved: " : "Bundle added: ") + d.title + " (SKU " + d.sku + ", " + aed(d.bundle_price) + "). ";
      if (d.shopify) {                                // SECTION 9: bundle already in Shopify -> updated there too
        m.textContent += d.shopify.ok ? "Shopify updated" + (d.shopify.note ? " (" + d.shopify.note + ")" : "") + ". "
                                      : "Saved here, but Shopify NOT updated: " + d.shopify.error + ". ";
        if (!d.shopify.ok) m.className = "msg err";
      }
      var a = el("a", "", "See all bundles"); a.href = "/bundle"; a.style.color = "var(--gold)"; m.appendChild(a);
      console.log("[BUNDLE] " + (EDIT ? "saved" : "added") + " #" + d.id + " " + d.sku);
      if (EDIT) btn.disabled = false;                 // Edit: can save again
    } catch (e) {
      m.className = "msg err"; m.textContent = e.message; btn.disabled = false;
      console.log("[BUNDLE] not added: " + e.message);
    }
    setTimeout(function () { delete m.dataset.keep; }, 0);
  }
  if (EDIT) {                                           // Edit: fill the form with the saved bundle
    lines = EDIT.lines;
    document.getElementById("title").value = EDIT.title; titleTouched = EDIT.title_touched;
    document.getElementById("dval").value = EDIT.discount_value; setType(EDIT.discount_type);
    document.getElementById("until").value = EDIT.active_until || "";
    console.log("[BUNDLE] editing #" + EDIT.id);
  }
  draw();
</script>
{% endif %}
</div></body></html>
"""

LIST_HTML = PAGE_HEAD.replace("@@TITLE@@", "Bundles") + r"""
{# 2026-12-07 (user: "i want to change bundles design same as item master"): same card as Item Master (item_master.py
   IM_HTML) - title with the right column (Shopify link, stock, buttons, history links), meta line, gold facts box,
   the 5 market prices with the crossed-out price under each, then the products and the description #}
<style>
 .bar{display:flex;gap:8px;margin:14px 0 6px;flex-wrap:wrap}
 .bar input{flex:1;min-width:0;background:var(--card);color:var(--text);border:1px solid var(--line);
            border-radius:12px;padding:13px 14px;font-size:16px}
 .bar button{background:#f2d675;color:#1c1b19;border:0;border-radius:12px;padding:0 18px;
            font-size:16px;font-weight:600;cursor:pointer;min-height:48px}
 .info{color:var(--muted);font-size:14px;margin:6px 2px 14px;display:flex;justify-content:space-between;
       align-items:center;gap:12px;flex-wrap:wrap}
 .info b{color:var(--text)}
 .tools{display:flex;gap:8px;flex-wrap:wrap}
 .tool{background:#f2d675;color:#1c1b19;border:0;border-radius:10px;padding:8px 14px;font-weight:600;font-size:14px;
       cursor:pointer;text-decoration:none;font-family:inherit}
 .tool.line{background:transparent;color:#f2d675;border:1px solid #f2d675;padding:7px 14px}
 .tool:disabled{opacity:.6;cursor:wait}
 /* ---- bundle card (Item Master card) ---- */
 .card{border-radius:16px;padding:16px 18px;margin:0 0 12px}
 .title{font-size:18px;font-weight:600;margin-bottom:6px;line-height:1.35}
 .titlerow{display:flex;justify-content:space-between;align-items:flex-start;gap:16px}
 .titlerow .title{flex:1 1 auto;min-width:0}
 .ourlink{text-align:right;font-size:15px;font-weight:500;flex:0 0 auto;max-width:60%}
 .ourlink a{color:var(--gold);text-underline-offset:3px}
 .ourlink .nolink{color:var(--muted);font-size:14px}
 .ourlink .stockqty{color:var(--muted);font-size:13px;margin-top:3px}
 .ourlink .stockqty.out{color:#e0806c}
 .ourlink .hist{font-size:13px;margin-top:6px;font-weight:400}
 @media (max-width:640px){ .titlerow{flex-direction:column} .ourlink{max-width:100%;text-align:left} }
 .meta{color:var(--muted);font-size:14px;margin-top:4px}
 .meta b{color:var(--text);font-weight:600}
 /* gold box: bundle price | was | discount | products | listing (like Item Master's facts box) */
 .facts{display:flex;flex-wrap:wrap;gap:10px 28px;margin:12px 0 2px;padding:10px 14px;border:1px solid #f2d675;border-radius:12px}
 .plabel{color:var(--muted);font-size:13px}
 .pval{font-size:17px;font-weight:600;margin-top:2px}
 .pval.gold{color:#f2d675} .pval.on{color:#8cc58c} .pval.off{color:#e0806c}
 /* prices row: UAE | Asia | Kuwait | America | Qatar, the crossed-out price (perfumes' total) under each */
 .prices{display:flex;flex-wrap:wrap;gap:10px 28px;margin:10px 0 2px;padding:8px 14px;border:1px solid var(--line);border-radius:12px}
 .prices .cmp{margin-top:6px;font-size:12px} .prices .cmpval{font-size:14px;font-weight:500;color:var(--muted)}
 .none{color:#8b877f}
 /* one section per line: products, description (like the notes on Item Master) */
 .shop{border-top:1px solid var(--line);margin-top:12px;padding-top:10px}
 .items{margin:4px 0 0;padding:0;list-style:none;font-size:15px}
 .items li{padding:5px 0;display:flex;justify-content:space-between;gap:10px}
 .items li+li{border-top:1px solid var(--line)}
 .sku{font-family:ui-monospace,Consolas,monospace;font-size:13px;color:var(--muted)}
 .gone{color:#e5484d;font-weight:600}
 .warnline{color:#e5484d;font-size:14px;margin:6px 0 0}
 .desc summary{cursor:pointer;color:var(--muted);font-size:13px}
 .desc-body{font-size:15px;line-height:1.45}
 .desc-body h5{font-size:15px;margin:10px 0 4px} .desc-body p{margin:6px 0}
 /* buttons: Edit / Delete outlined, Create description / Create in website yellow (like Item Master) */
 .btnrow{display:flex;flex-wrap:wrap;justify-content:flex-end;align-items:center;gap:8px;margin-top:8px}
 .b-btn{background:#f2d675;color:#1c1b19;border:0;border-radius:10px;padding:8px 14px;font-weight:600;font-size:14px;
        cursor:pointer;font-family:inherit}
 .b-btn:disabled{opacity:.6;cursor:wait}
 .edit-btn{background:transparent;color:#f2d675;border:1px solid #f2d675;border-radius:10px;padding:7px 14px;
           font-weight:600;font-size:14px;cursor:pointer;text-decoration:none}
 .rm{background:transparent;color:#e8836f;border:1px solid #e8836f;border-radius:10px;padding:7px 14px;font-weight:600;
     font-size:14px;cursor:pointer;font-family:inherit}
 .rm:disabled{opacity:.6;cursor:wait}
 @media (max-width:640px){ .btnrow{justify-content:flex-start} }
 .rmmsg{font-size:13px;margin-top:6px;white-space:pre-line} .rmmsg.ok{color:#8cc58c} .rmmsg.err{color:#e0806c}
 .rmmsg:empty{display:none}
 .date{color:#8b877f;font-size:13px;margin-top:10px}
 .empty{background:var(--card);border:1px dashed var(--line);border-radius:16px;padding:28px 20px;text-align:center;color:var(--muted)}
 .b-btn:disabled[title]{opacity:.45;cursor:not-allowed}     /* Create in website: no description yet */
 /* messages right under the buttons (Item Master .desc-msg) */
 .bmsg{flex-basis:100%;text-align:right;font-size:13px;font-weight:400;white-space:pre-line}
 .bmsg:empty{display:none} .bmsg.ok{color:#8cc58c} .bmsg.err{color:#e0806c}
 @media (max-width:640px){ .bmsg{text-align:left} }
 /* Edit boxes inside the card (same look as Item Master, item_edit.EDIT_CSS) */
 .editbox{border-top:1px solid var(--line);margin-top:12px;padding-top:12px}
 .editgrid{display:grid;grid-template-columns:repeat(3,1fr);gap:10px 14px}
 .editgrid .wide{grid-column:1 / -1}
 .editgrid label{display:block;color:var(--muted);font-size:13px}
 .editbox input,.editbox select{width:100%;box-sizing:border-box;margin-top:3px;background:var(--bg);color:var(--text);
         border:1px solid var(--line);border-radius:8px;padding:8px 10px;font-size:15px;font-family:inherit}
 .dline{display:flex;gap:6px} .dline select{width:auto}
 .elines{list-style:none;margin:6px 0 0;padding:0}
 .elines li{display:flex;align-items:center;gap:10px;padding:6px 0;border-top:1px solid var(--line);font-size:15px}
 .elines li:first-child{border-top:0}
 .elines input{width:64px;margin:0;padding:6px 8px}
 .elines .nm{flex:1;min-width:0} .elines .pr{color:var(--muted);white-space:nowrap}
 .elines .x{background:none;border:1px solid var(--line);color:#e8836f;border-radius:8px;width:30px;height:30px;cursor:pointer;font-size:16px}
 .eadd{position:relative;margin-top:8px}
 .epop{position:absolute;left:0;right:0;top:100%;margin-top:4px;z-index:50;background:#fff;color:#1c1b19;border-radius:10px;
       box-shadow:0 8px 28px rgba(0,0,0,.45);max-height:260px;overflow:auto;padding:4px 0}
 .epop div{padding:7px 12px;cursor:pointer;font-size:14px} .epop div:hover{background:#eef2fb}
 .epop small{color:#666} .epop .no{color:#888;cursor:default}
 .esum{margin-top:10px;font-size:15px;color:var(--muted)} .esum b{color:#f2d675}
 .editbtns{display:flex;gap:8px;justify-content:flex-end;align-items:center;margin-top:10px;flex-wrap:wrap}
 .editbtns .save{background:#f2d675;color:#1c1b19;border:0;border-radius:10px;padding:8px 18px;font-weight:600;cursor:pointer}
 .editbtns .cancel{background:transparent;color:var(--muted);border:1px solid var(--line);border-radius:10px;padding:8px 14px;cursor:pointer}
 .editbtns .save:disabled{opacity:.6;cursor:wait}
 .editmsg{font-size:13px;margin-right:auto;color:var(--muted)} .editmsg.err{color:#e0806c}
 .toshop{flex-basis:100%;display:flex;justify-content:flex-end;align-items:center;gap:7px;font-size:14px;cursor:pointer}
 .toshop input{width:17px;height:17px;accent-color:#f2d675;margin:0}
 /* SECTION 11 prices block: 5 columns (UAE Asia Kuwait America Qatar), price box over its crossed-out box (Item Master) */
 .editprices{display:grid;grid-template-rows:auto auto;grid-auto-flow:column;grid-auto-columns:minmax(110px,1fr);
             gap:10px 14px;margin-top:6px;overflow-x:auto}
 .editprices label{display:block;color:var(--muted);font-size:13px}
 .editprices input{padding:7px 9px;font-size:14px}
 .editprices input::placeholder{color:#7d786e}
 .fixed{font-size:11px;color:#1c1b19;background:#f2d675;border-radius:6px;padding:0 5px;margin-left:3px;vertical-align:1px}
 @media (max-width:640px){ .editgrid{grid-template-columns:1fr} }
 /* "Create this bundle ...?" box (same as Item Master's Create in website, shopify_create.WEB_CSS) */
 .webask-bg{position:fixed;inset:0;background:rgba(0,0,0,.55);display:flex;align-items:center;justify-content:center;z-index:1000}
 .webask{background:#fff;color:#1c1b19;border-radius:14px;padding:22px 24px;width:min(440px,calc(100vw - 32px));
         box-shadow:0 10px 40px rgba(0,0,0,.4);font-size:15px}
 .webask p{margin:0 0 14px}
 .webask label{display:flex;gap:8px;align-items:center;font-weight:600;cursor:pointer}
 .webask label input{width:18px;height:18px}
 .webask .btns{display:flex;justify-content:flex-end;gap:10px;margin-top:18px}
 .webask button{border:0;border-radius:18px;padding:8px 20px;font-weight:600;font-size:14px;cursor:pointer}
 .webask .ok{background:#0b57d0;color:#fff} .webask .ok:disabled{opacity:.4;cursor:not-allowed}
 .webask .no{background:#dfe5f3;color:#0b57d0}
</style></head><body><div class="page">
<div class="topbar"><h1>Bundles</h1>
  {% if g.user %}<span class="who">Logged in as <b>{{ g.user }}</b> · <a href="/logout">Log out</a></span>{% endif %}</div>
{{ nav_html|safe }}

<form class="bar" method="get" action="/bundle">
  <input name="q" value="{{ q }}" placeholder="Filter by bundle title or SKU">
  <button type="submit">Go</button>
</form>

<div class="info">
  <span id="bcount"><b>{{ rows|length }}</b> bundle{{ '' if rows|length == 1 else 's' }}{% if q %} matching "{{ q }}"{% endif %}.</span>
  {# 2026-12-19, user: "seperate options for create ,edit ,delete": Create bundle + Airtable = bundles.create #}
  {% if can('bundles.create') %}<span class="tools"><a class="tool" href="/bundle/new">+ Create bundle</a>
    {# Airtable import (SECTION 8): Preview = nothing saved; Load = add / update every Airtable bundle. AT_BUTTONS #}
    {% if at_buttons %}<a class="tool line" href="/bundle/airtable/preview" target="_blank">Preview Airtable</a>
    <button type="button" class="tool line" id="atLoad" onclick="loadAirtable(this)">Load bundles from Airtable</button>{% endif %}</span>{% endif %}
</div>
<div class="rmmsg" id="atmsg" style="font-size:14px;margin:0 0 10px"></div>

{% for b in rows %}
<div class="card bcard" id="bundle-{{ b.id }}">
  <div class="titlerow">
    <div class="title">{{ b.title }}</div>
    <div class="ourlink">
      {# SECTION 9: the bundle's product in Shopify (admin page) #}
      {% if b.shopify_id %}<a href="https://{{ shop }}/admin/products/{{ b.shopify_id }}" target="_blank">View in Shopify &#8599;</a>
      {% else %}<span class="nolink">Not on fragrantsouq.com</span>{% endif %}
      {# bundle stock = smallest (perfume stock / qty); 0 after Active until or when a perfume was deleted #}
      <div class="stockqty{{ ' out' if b.stock == 0 else '' }}">Stock {{ b.stock if b.stock is not none else '-' }}</div>
      {% if can('bundles.create') or can('bundles.edit') or can('bundles.delete') %}
      {# 2026-12-07 (user: "not only delete edit, create description, update in website everything like item master"):
         same buttons, order and messages as Item Master: Edit | Delete | Create in website | Create product description,
         the messages right under the buttons #}
      <div class="btnrow">
        {# Edit -> the edit boxes INSIDE this card (form below); Delete: confirm box -> POST /bundle/delete #}
        {# 2026-12-19, user: "seperate options for create ,edit ,delete": Edit + description = bundles.edit, Delete = bundles.delete, website = bundles.create #}
        {% if can('bundles.edit') %}<button type="button" class="edit-btn" onclick="bEditOpen({{ b.id }})">Edit</button>{% endif %}
        {% if can('bundles.delete') %}<button type="button" class="rm" data-id="{{ b.id }}" data-title="{{ b.title }}" data-in="{{ 1 if b.shopify_id else 0 }}" onclick="removeBundle(this)">Delete</button>{% endif %}
        {% if can('bundles.create') %}
        {# SECTION 9: Create in website (only ON when there is a description, like Item Master) / Update in website #}
        <button type="button" class="b-btn" id="webbtn-{{ b.id }}" data-id="{{ b.id }}" data-in="{{ 1 if b.shopify_id else 0 }}"
                {% if not b.shopify_id and not b.description %}disabled title="Create the product description first"{% endif %}
                onclick="toShopify(this)">{{ 'Update in website' if b.shopify_id else 'Create in website' }}</button>{% endif %}
        {# SECTION 10: Create product description (asks before replacing one) #}
        {% if can('bundles.edit') %}<button type="button" class="b-btn" data-id="{{ b.id }}" data-has="{{ 1 if b.description else 0 }}" data-in="{{ 1 if b.shopify_id else 0 }}" onclick="bundleDesc(this)">Create product description</button>{% endif %}
        <div class="bmsg" id="shmsg-{{ b.id }}"></div>
        <div class="bmsg" id="dsmsg-{{ b.id }}"></div>
      </div>
      <div class="hist">{% if can('history.view') %}<a href="/history?table=bundles&record={{ b.id }}" target="_blank">Change history</a>{% endif %}{% if b.shopify_id and can('runs.view') %}{% if can('history.view') %} · {% endif %}<a href="/item-master/history?fi=bundle-{{ b.id }}" target="_blank">Run history</a>{% endif %}</div>
      {% endif %}
    </div>
  </div>
  <div class="meta">SKU <b>{{ b.sku }}</b> · Discount <b>{% if b.discount_type == 'percent' %}{{ '%g' % b.discount_value }}%{% else %}AED {{ '{:,.2f}'.format(b.discount_value) }}{% endif %}</b></div>

  <div class="facts">
    {# SECTION 11: the UAE price as sold (a typed UAE price wins over the automatic one) #}
    {% set u = b.markets.get('uae_price') or (b.bundle_price, b.total_price, false, false) %}
    {% set uwas = u[1] if u[1] is not none else u[0] %}
    <div><div class="plabel">Bundle price{% if u[2] %} <span class="fixed">fixed</span>{% endif %}</div><div class="pval gold">AED {{ '{:,.2f}'.format(u[0]) }}</div></div>
    <div><div class="plabel">Was</div><div class="pval">AED {{ '{:,.2f}'.format(uwas) }}</div></div>
    <div><div class="plabel">Discount</div><div class="pval">AED {{ '{:,.2f}'.format([uwas - u[0], 0]|max) }}</div></div>
    <div><div class="plabel">Products</div><div class="pval">{{ b['items']|sum(attribute='qty') }}</div></div>
    <div><div class="plabel">Listing</div><div class="pval {{ 'off' if b.ended else 'on' }}">{% if b.ended %}Ended {{ b.active_until.strftime('%d %b %Y') }}{% elif b.active_until %}Until {{ b.active_until.strftime('%d %b %Y') }}{% else %}Active · no end date{% endif %}</div></div>
  </div>

  {# the bundle's price in every market (SECTION 9 market_prices): the perfumes' market prices x qty minus the same
     discount %, the crossed-out price = the perfumes' total. '-' = a perfume has no price in that market #}
  <div class="prices">
    {% for c in markets %}
    {% set mp = b.markets.get(c) %}
    {# mp = (price, crossed-out, price typed?, crossed-out typed?) - typed ones say "fixed" (SECTION 11) #}
    <div><div class="plabel">{{ labels[c] }}{% if mp and mp[2] %} <span class="fixed">fixed</span>{% endif %}</div><div class="pval">{% if mp %}{{ '{:,.2f}'.format(mp[0]) }}{% else %}<span class="none">-</span>{% endif %}</div>
      <div class="plabel cmp">{{ labels[c].replace(' price', '') }} comparison{% if mp and mp[3] %} <span class="fixed">fixed</span>{% endif %}</div><div class="pval cmpval">{% if mp and mp[1] is not none %}{{ '{:,.2f}'.format(mp[1]) }}{% else %}<span class="none">-</span>{% endif %}</div></div>
    {% endfor %}
  </div>

  <div class="shop">
    <div class="plabel">Products</div>
    <ul class="items">
      {% for it in b['items'] %}<li><span>{{ it.qty }} x {{ it.name }} <span class="sku">({{ it.sku }})</span>{% if it.deleted %} <span class="gone">{{ it.deleted }}</span>{% endif %}</span>
        <span class="muted">AED {{ '{:,.2f}'.format(it.price * it.qty) }}</span></li>{% endfor %}
    </ul>
    {% if b.deleted_items %}<p class="warnline">Warning: {{ b.deleted_items|length }} product{{ '' if b.deleted_items|length == 1 else 's' }} in this bundle {{ 'is' if b.deleted_items|length == 1 else 'are' }} deleted or not on the website, so the bundle stock is 0. The bundle price is unchanged.</p>{% endif %}
  </div>

  {# SECTION 10: the description (opens on click) #}
  <details class="shop desc" id="desc-{{ b.id }}"{% if not b.description %} hidden{% endif %}><summary>Description</summary>
    <div class="desc-body" id="descbody-{{ b.id }}">{{ (b.description or '')|safe }}</div></details>

  {# Edit boxes INSIDE the card, hidden until Edit is clicked (like Item Master's item_edit.EDIT_FORM).
     data-b = the bundle as saved (put back on Cancel); the products rows are drawn by bEditDraw() #}
  {% if can('bundles.edit') %}
  <form class="editbox" id="bedit-{{ b.id }}" hidden data-b='{{ b.edit|tojson }}' onsubmit="bEditSave({{ b.id }}, this); return false;">
    <div class="editgrid">
      <div class="wide"><label>Bundle title</label><input name="title" maxlength="300" oninput="this.dataset.touched = '1'; bEditSum({{ b.id }})"></div>
      <div><label>Discount</label>
        <div class="dline"><input name="discount_value" type="number" step="0.01" min="0" inputmode="decimal" oninput="bEditSum({{ b.id }})">
          <select name="discount_type" onchange="bEditSum({{ b.id }})"><option value="amount">AED</option><option value="percent">%</option></select></div></div>
      <div><label>Active until (empty = no end date)</label><input name="active_until" type="date"></div>
    </div>
    <div class="plabel" style="margin-top:12px">Products ({{ min_items }} to {{ max_items }}, each with its quantity)</div>
    <ul class="elines" id="belines-{{ b.id }}"></ul>
    <div class="eadd"><input placeholder="+ Add product: search SKU, brand, name ..." autocomplete="off"
                             oninput="bEditFind({{ b.id }}, this)" onblur="setTimeout(function () { bEditHide({{ b.id }}); }, 200)">
      <div class="epop" id="bepop-{{ b.id }}" hidden></div></div>
    {# SECTION 11: prices like Item Master - one column per market, crossed-out price UNDER its price.
       EMPTY box = automatic (grey = the automatic value); a typed number stays fixed until the box is emptied #}
    {% if typed_ok %}
    <div class="plabel" style="margin-top:12px">Prices (empty box = automatic: the perfumes' prices minus the discount)</div>
    <div class="editprices">
      {% for c in markets %}{% set cc = c.replace('_price', '_comparison_price') %}
      <div><label>{{ labels[c] }}</label><input name="{{ c }}" type="number" step="0.01" min="0" inputmode="decimal" oninput="bEditSum({{ b.id }})"></div>
      <div><label>{{ labels[cc] }}</label><input name="{{ cc }}" type="number" step="0.01" min="0" inputmode="decimal"></div>
      {% endfor %}
    </div>
    {% endif %}
    <div class="esum" id="besum-{{ b.id }}"></div>
    <div class="editbtns">
      {# ticked = after Save also update the bundle in Shopify (only shown when it is in Shopify) #}
      {% if b.shopify_id %}<label class="toshop"><input type="checkbox" class="toshop-box" checked> Update in shopify</label>{% endif %}
      <span class="editmsg" id="beditmsg-{{ b.id }}">SKU = the products' SKUs joined. Every product needs stock in Shopify.</span>
      <button type="button" class="cancel" onclick="bEditClose({{ b.id }})">Cancel</button>
      <button type="submit" class="save">Save</button>
    </div>
  </form>
  {% endif %}
  <div class="date">Added by {{ b.created_by or '-' }} on {{ b.created_at.strftime('%d %b %Y, %H:%M') }}{% if b.updated_at %} · changed by {{ b.updated_by or '-' }} on {{ b.updated_at.strftime('%d %b %Y, %H:%M') }}{% endif %}</div>
</div>
{% else %}
<div class="empty">No bundles{% if q %} matching "{{ q }}"{% endif %}.{% if can('bundles.create') and not q %} <a href="/bundle/new" style="color:var(--gold)">Create the first one</a>.{% endif %}</div>
{% endfor %}
<script>
  // ---- Load bundles from Airtable (admins, bundle.py SECTION 8): add new / update same ones, then reload ----
  async function loadAirtable(btn) {
    var m = document.getElementById("atmsg");
    if (!confirm("Load all bundles from Airtable 'Bundle offers'?\n\nNew ones are added, ones loaded before are updated." +
                 "\nNo Shopify stock check. Nothing changes in Airtable or Shopify.")) return;
    btn.disabled = true; btn.textContent = "Loading ..."; m.className = "rmmsg"; m.textContent = "Reading Airtable ...";
    try {
      var r = await fetch("/bundle/airtable/load", {method: "POST", headers: {"Content-Type": "application/json"}, body: "{}"});
      var d = await r.json().catch(function () { return {ok: false, error: "HTTP " + r.status}; });
      if (!d.ok) throw new Error(d.error || ("HTTP " + r.status));
      m.className = "rmmsg ok";
      m.textContent = "Airtable: " + d.read + " bundles read - " + d.added + " added, " + d.updated + " updated, " +
                      d.skipped.length + " skipped." +
                      (d.skipped.length ? "\nSkipped: " + d.skipped.slice(0, 15).join("; ") + (d.skipped.length > 15 ? " ..." : "") : "") +
                      (d.warnings.length ? "\nNote: " + d.warnings.slice(0, 10).join("; ") + (d.warnings.length > 10 ? " ..." : "") : "") +
                      "\nReloading the list ...";
      console.log("[BUNDLE-AT] " + JSON.stringify(d).slice(0, 500));
      setTimeout(function () { location.reload(); }, d.skipped.length || d.warnings.length ? 8000 : 2000);
    } catch (e) {
      m.className = "rmmsg err"; m.textContent = "Not loaded: " + e.message;
      btn.disabled = false; btn.textContent = "Load bundles from Airtable";
    }
  }
  // ---- 2026-12-07 (user: "everything like item master"): the buttons work like Item Master's ----
  // message right under the buttons + " · View run" (Run history), like description_gen / shopify_create
  function bMsg(id, kind, cls, text, runId) {
    var m = document.getElementById(kind + "msg-" + id);
    m.className = "bmsg" + (cls ? " " + cls : ""); m.textContent = text;
    if (runId) {
      var a = document.createElement("a");
      a.href = "/item-master/history?run=" + runId; a.target = "_blank"; a.textContent = "View run";
      a.style.color = "inherit";
      m.appendChild(document.createTextNode(" · ")); m.appendChild(a);
    }
  }
  // ---- Create product description (admins, bundle.py SECTION 10): from the perfumes' notes in Item Master ----
  async function bundleDesc(btn) {
    var id = btn.dataset.id;
    if (btn.dataset.has === "1" &&
        !confirm("This bundle already has a description. Replace it with a new one made from the perfumes' notes?")) {
      console.log("[BUNDLE] description #" + id + ": cancelled (kept the old description)");
      return;
    }
    btn.disabled = true; btn.textContent = "Creating ..."; bMsg(id, "ds", "", "");
    try {
      var r = await fetch("/bundle/description", {method: "POST", headers: {"Content-Type": "application/json"},
                                                  body: JSON.stringify({id: parseInt(id, 10)})});
      var d = await r.json().catch(function () { return {ok: false, error: "HTTP " + r.status}; });
      if (!d.ok) throw new Error(d.error || ("HTTP " + r.status));
      document.getElementById("descbody-" + id).innerHTML = d.description;
      var box = document.getElementById("desc-" + id); box.hidden = false; box.open = true;
      btn.dataset.has = "1";
      bMsg(id, "ds", "ok", "Description created (" + d.description.length + " characters) and saved in the database." +
           (d.note ? " " + d.note + "." : "") +
           (btn.dataset.in === "1" ? " Press 'Update in website' to send it to Shopify." : ""));
      var web = document.getElementById("webbtn-" + id);   // 'Create in website' needs a description -> now on
      if (web) { web.disabled = false; web.title = ""; }
      console.log("[BUNDLE] description #" + id + ": " + d.description.length + " characters");
    } catch (e) {
      bMsg(id, "ds", "err", "Not created: " + e.message);
      console.log("[BUNDLE] description #" + id + " failed: " + e.message);
    }
    btn.disabled = false; btn.textContent = "Create product description";
  }
  // ---- Create / Update in website (admins, bundle.py SECTION 9): the same white box as Item Master ----
  // Create: OK only works after "Perfume images uploaded" is ticked (the bundle uses the perfumes' pictures)
  function bAsk(update) {
    return new Promise(function (done) {
      var bg = document.createElement("div");
      bg.className = "webask-bg";
      bg.innerHTML = '<div class="webask" role="dialog"><p>' + (update
          ? "Update this bundle on {{ shop }} (Shopify) now? Title, description, perfumes and the 5 market prices are sent again."
          : "Create this bundle on {{ shop }} (Shopify) now? It is linked to its perfumes, so its stock follows theirs.") +
        '</p>' + (update ? '' : '<label><input type="checkbox" class="imgs"> Perfume images uploaded</label>') +
        '<div class="btns"><button type="button" class="ok"' + (update ? '' : ' disabled') + '>OK</button>' +
        '<button type="button" class="no">Cancel</button></div></div>';
      var box = bg.querySelector(".imgs"), ok = bg.querySelector(".ok");
      if (box) box.onchange = function () { ok.disabled = !box.checked; };     // OK on/off with the checkbox
      function close(v) { document.removeEventListener("keydown", esc); bg.remove(); done(v); }
      function esc(e) { if (e.key === "Escape") close(false); }
      ok.onclick = function () { if (!box || box.checked) close(true); };
      bg.querySelector(".no").onclick = function () { close(false); };
      bg.onclick = function (e) { if (e.target === bg) close(false); };   // click outside = Cancel
      document.addEventListener("keydown", esc);
      document.body.appendChild(bg);
      (box || ok).focus();
    });
  }
  async function toShopify(btn) {
    var id = btn.dataset.id, upd = btn.dataset.in === "1", was = btn.textContent;
    if (!(await bAsk(upd))) { console.log("[BUNDLE] Shopify #" + id + ": cancelled"); return; }
    btn.disabled = true; btn.textContent = (upd ? "Updating" : "Creating") + " ... (up to 1 min)"; bMsg(id, "sh", "", "");
    try {
      var r = await fetch("/bundle/shopify", {method: "POST", headers: {"Content-Type": "application/json"},
                                              body: JSON.stringify({id: parseInt(id, 10)})});
      var d = await r.json().catch(function () { return {ok: false, error: "HTTP " + r.status}; });
      if (d.shopify_id) {                             // product made in Shopify (even if a later step failed)
        was = "Update in website";
        document.querySelectorAll('[data-id="' + id + '"]').forEach(function (b) { b.dataset.in = "1"; });
      }
      if (!d.ok) { var er = new Error(d.error || ("HTTP " + r.status)); er.run = d.run_id; throw er; }
      bMsg(id, "sh", "ok", (upd ? "Updated" : "Created") + " on the website - Shopify ID " + d.shopify_id + "." +
           (d.note ? " " + d.note + "." : ""), d.run_id);
      console.log("[BUNDLE] Shopify #" + id + ": " + JSON.stringify(d));
    } catch (e) {
      bMsg(id, "sh", "err", "Not " + (upd ? "updated" : "created") + ": " + e.message, e.run);
      console.log("[BUNDLE] Shopify #" + id + " failed: " + e.message);
    }
    btn.disabled = false; btn.textContent = was;
  }
  // ---- Delete a bundle (admins; was 'Remove' until 2026-12-07, user: "instead of remove button in bundle make
  //      that delete button"): from our list; one in Shopify is set to Draft there (hidden, not deleted) ----
  async function removeBundle(btn) {
    var id = btn.dataset.id;
    if (!confirm("Delete this bundle?\n\n" + btn.dataset.title + "\n\nIt is deleted from the Bundles list" +
                 (btn.dataset.in === "1" ? " and set to Draft (hidden) in Shopify - not deleted there."
                                         : ". It is not in Shopify."))) return;
    btn.disabled = true; btn.textContent = "Deleting ...";
    try {
      var r = await fetch("/bundle/delete", {method: "POST", headers: {"Content-Type": "application/json"},
                                             body: JSON.stringify({id: parseInt(id, 10)})});
      var d = await r.json().catch(function () { return {ok: false, error: "HTTP " + r.status}; });
      if (!d.ok) throw new Error(d.error || ("HTTP " + r.status));
      if (d.shopify_error) alert("Deleted from our list, but NOT set to Draft in Shopify: " + d.shopify_error +
                                 "\nHide it in Shopify by hand (product " + d.shopify_id + ").");
      document.getElementById("bundle-" + id).remove();
      var c = document.getElementById("bcount"), n = document.querySelectorAll(".bcard").length;
      if (c) c.innerHTML = "<b>" + n + "</b> bundle" + (n === 1 ? "" : "s") + ".";
      console.log("[BUNDLE] deleted #" + id);
    } catch (e) {
      alert("Not deleted: " + e.message);
      console.log("[BUNDLE] delete #" + id + " failed: " + e.message);
      btn.disabled = false; btn.textContent = "Delete";
    }
  }
  // ---- Edit INSIDE the card (admins, like Item Master): title, discount, active until, products + quantities.
  //      Save = POST /bundle/update (same checks as the Create bundle form: 2-5 products, Shopify stock) ----
  var BE = {};                                        // bundle id -> {lines: [{fi, sku, name, price, qty}]}
  function bDefTitle(lines) { return lines.map(function (l) { return l.name || l.sku || ""; }).join(" + "); }
  function bEditOpen(id) {
    var f = document.getElementById("bedit-" + id), b = JSON.parse(f.dataset.b);   // as saved (Cancel = drop changes)
    BE[id] = {lines: b.items.map(function (it) {
      return {fi: it.fi, sku: it.sku, name: it.name, price: it.price, qty: it.qty}; })};
    f.elements.title.value = b.title;
    f.elements.title.dataset.touched = b.title === bDefTitle(BE[id].lines) ? "" : "1";  // own title = kept
    f.elements.discount_value.value = b.discount_value;
    f.elements.discount_type.value = b.discount_type;
    f.elements.active_until.value = b.active_until || "";
    // SECTION 11 price boxes: typed value in the box, the automatic value in grey (empty box = automatic)
    Object.keys(b.auto || {}).concat(Object.keys(b.typed || {})).forEach(function (c) {
      var t = (b.typed || {})[c] || [null, null], a = (b.auto || {})[c];
      var cc = c.replace("_price", "_comparison_price");
      if (!f.elements[c]) return;
      f.elements[c].value = t[0] != null ? t[0] : "";
      f.elements[cc].value = t[1] != null ? t[1] : "";
      f.elements[c].placeholder = a ? Number(a[0]).toFixed(2) + " auto" : "no auto price";
      f.elements[cc].placeholder = a ? Number(a[1]).toFixed(2) + " auto" : "";
    });
    var m = document.getElementById("beditmsg-" + id);
    m.dataset.hint = m.dataset.hint || m.textContent; m.className = "editmsg"; m.textContent = m.dataset.hint;
    f.hidden = false;
    bEditDraw(id);
    console.log("[BUNDLE-EDIT] #" + id + ": edit opened");
  }
  function bEditClose(id) {
    document.getElementById("bedit-" + id).hidden = true;
    delete BE[id];
    console.log("[BUNDLE-EDIT] #" + id + ": cancelled");
  }
  function bEditDraw(id) {
    var ul = document.getElementById("belines-" + id);
    ul.textContent = "";
    BE[id].lines.forEach(function (l, i) {
      var li = document.createElement("li");
      var q = document.createElement("input");
      q.type = "number"; q.min = 1; q.max = {{ max_qty }}; q.value = l.qty; q.title = "Quantity";
      q.oninput = function () { l.qty = parseInt(q.value, 10) || 0; bEditSum(id); };
      var nm = document.createElement("span"); nm.className = "nm";
      nm.textContent = "x " + (l.name || "") + " (" + (l.sku || "no SKU") + ")";
      var pr = document.createElement("span"); pr.className = "pr";
      pr.textContent = l.price != null ? "AED " + Number(l.price).toFixed(2) + " each" : "no UAE price";
      var x = document.createElement("button");
      x.type = "button"; x.className = "x"; x.textContent = "×"; x.title = "Take out of the bundle";
      x.onclick = function () { BE[id].lines.splice(i, 1); bEditDraw(id); };
      li.appendChild(q); li.appendChild(nm); li.appendChild(pr); li.appendChild(x);
      ul.appendChild(li);
    });
    bEditSum(id);
  }
  function bEditSum(id) {                             // live: products total, discount, bundle price (+ auto title)
    var f = document.getElementById("bedit-" + id), s = document.getElementById("besum-" + id), st = BE[id];
    if (!st) return;
    var total = st.lines.reduce(function (t, l) { return t + (Number(l.price) || 0) * (l.qty || 0); }, 0);
    var v = parseFloat(f.elements.discount_value.value) || 0;
    var disc = f.elements.discount_type.value === "percent" ? Math.round(total * v) / 100 : v;
    if (!f.elements.title.dataset.touched) f.elements.title.value = bDefTitle(st.lines);
    var auto = Math.max(0, total - disc), uae = f.elements.uae_price;    // SECTION 11: a typed UAE price wins
    if (uae) {
      uae.placeholder = auto.toFixed(2) + " auto";
      if (f.elements.uae_comparison_price) f.elements.uae_comparison_price.placeholder = total.toFixed(2) + " auto";
    }
    var typed = uae && uae.value.trim() !== "" ? parseFloat(uae.value) : null;
    s.textContent = st.lines.length + " product" + (st.lines.length === 1 ? "" : "s") + " · Products total AED " +
                    total.toFixed(2) + " · discount AED " + disc.toFixed(2) + " · ";
    var b = document.createElement("b");
    b.textContent = typed != null && !isNaN(typed) ? "Bundle price AED " + typed.toFixed(2) + " (typed, fixed)"
                                                   : "Bundle price AED " + auto.toFixed(2);
    s.appendChild(b);
  }
  var bFindT = {};
  function bEditFind(id, inp) {                       // + Add product: search like the Create bundle form
    clearTimeout(bFindT[id]);
    var pop = document.getElementById("bepop-" + id), q = inp.value.trim();
    if (!q) { pop.hidden = true; return; }
    bFindT[id] = setTimeout(async function () {
      try {
        var r = await fetch("/bundle/products?q=" + encodeURIComponent(q));
        var d = await r.json();
        var have = BE[id].lines.map(function (l) { return l.fi; });
        pop.textContent = "";
        (d.items || []).filter(function (p) { return have.indexOf(p.fi) < 0; }).slice(0, 30).forEach(function (p) {
          var o = document.createElement("div");
          o.textContent = (p.name || p.sku) + " ";
          var sm = document.createElement("small");
          sm.textContent = "(" + (p.sku || "no SKU") + ") · " +
                           (p.price != null ? "AED " + Number(p.price).toFixed(2) : "no UAE price") +
                           (p.stock != null ? " · stock " + p.stock : "");
          o.appendChild(sm);
          o.onmousedown = function (e) {
            e.preventDefault();
            if (BE[id].lines.length >= {{ max_items }}) { alert("A bundle has at most {{ max_items }} products."); return; }
            BE[id].lines.push({fi: p.fi, sku: p.sku, name: p.name, price: p.price, qty: 1});
            inp.value = ""; pop.hidden = true; bEditDraw(id);
            console.log("[BUNDLE-EDIT] #" + id + ": added " + p.sku);
          };
          pop.appendChild(o);
        });
        if (!pop.children.length) {
          var n = document.createElement("div"); n.className = "no"; n.textContent = "No product found"; pop.appendChild(n);
        }
        pop.hidden = false;
      } catch (e) {
        console.log("[BUNDLE-EDIT] search failed: " + e.message);
      }
    }, 250);
  }
  function bEditHide(id) { var p = document.getElementById("bepop-" + id); if (p) p.hidden = true; }
  async function bEditSave(id, f) {
    var m = document.getElementById("beditmsg-" + id), btn = f.querySelector(".save"), st = BE[id];
    if (st.lines.length < {{ min_items }} || st.lines.length > {{ max_items }}) {
      m.className = "editmsg err"; m.textContent = "Pick {{ min_items }} to {{ max_items }} products."; return;
    }
    btn.disabled = true; btn.textContent = "Saving ... (checks Shopify stock)"; m.className = "editmsg"; m.textContent = "";
    var tb = f.querySelector(".toshop-box"), prices = null;
    if (f.elements.uae_price) {                       // SECTION 11: the 10 price boxes (empty = automatic)
      prices = {};
      f.querySelectorAll(".editprices input").forEach(function (i) { prices[i.name] = i.value.trim(); });
    }
    try {
      var r = await fetch("/bundle/update", {method: "POST", headers: {"Content-Type": "application/json"},
                          body: JSON.stringify({id: id,
                                                items: st.lines.map(function (l) { return {fi: l.fi, qty: l.qty}; }),
                                                title: f.elements.title.value,
                                                discount_type: f.elements.discount_type.value,
                                                discount_value: f.elements.discount_value.value,
                                                active_until: f.elements.active_until.value,
                                                to_shopify: tb ? tb.checked : false,
                                                prices: prices || undefined})});
      var d = await r.json().catch(function () { return {ok: false, error: "HTTP " + r.status}; });
      if (!d.ok) throw new Error(d.error || ("HTTP " + r.status));
      console.log("[BUNDLE-EDIT] #" + id + ": saved" + (d.shopify ? " | shopify: " + JSON.stringify(d.shopify) : ""));
      if (d.shopify && !d.shopify.ok) {               // saved here, but Shopify did not take it -> say so, no reload
        m.className = "editmsg err"; m.textContent = "Saved in our database, but NOT in Shopify: " + d.shopify.error;
        btn.disabled = false; btn.textContent = "Save";
        return;
      }
      location.reload();                              // card shows the new values
    } catch (e) {
      m.className = "editmsg err"; m.textContent = "Not saved: " + e.message;
      console.log("[BUNDLE-EDIT] #" + id + ": ERROR " + e.message);
      btn.disabled = false; btn.textContent = "Save";
    }
  }
</script>
</div></body></html>
"""


def _nav(cur_key):
    """Menu bar + its counts (the page still opens when the counts cannot be read)."""
    import competitors_page                                  # imported here = no import loop
    counts = {}
    try:
        conn = _hooks["connect"]()
        try:
            counts = competitors_page.tab_counts(conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor))
        finally:
            conn.close()
    except Exception as ex:
        log(f"[BUNDLE] menu counts not read: {ex}")
    return competitors_page.render_nav("bundle", cur_key, counts), competitors_page.NAV_CSS


@bundle_bp.get("/bundle/new")
def bundle_new():
    """Create bundle form."""
    import shopify_create as sc
    nav_html, nav_css = _nav("bundle-new")
    log(f"[BUNDLE] {g.get('user')} opened Create bundle form")
    return render_template_string(FORM_HTML, nav_html=nav_html, nav_css=nav_css, admin=can("bundles.create"),
                                  min_items=MIN_ITEMS, max_items=MAX_ITEMS, max_qty=MAX_QTY, sku_join=SKU_JOIN,
                                  shop=sc.SHOP, edit=None, today=today_ae().isoformat())


@bundle_bp.get("/bundle/edit/<int:bid>")
def bundle_edit(bid):
    """Edit button on the Bundles list: the Create bundle form filled with bundle bid. Products show their
    CURRENT price / stock from our database (a product no longer in Item Master keeps its saved values)."""
    import shopify_create as sc
    edit = None
    if can("bundles.edit"):
        conn = _hooks["connect"]()
        try:
            cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
            cur.execute(BUNDLES_CREATE)
            conn.commit()
            if use_new(cur):                                 # database v2 (SECTION 2b)
                b = (new_load(cur, bid=bid) or [None])[0]
            else:
                cur.execute("SELECT * FROM bundles WHERE id = %s", (bid,))
                b = cur.fetchone()
            if not b:
                return redirect("/bundle")
            saved = b["items"] or []
            now = {r["fi"]: r for r in product_rows(cur, " WHERE im.fi_record_id = ANY(%s)",
                                                    [[it.get("fi") for it in saved]], limit=MAX_ITEMS)}
        finally:
            conn.close()
        lines = []
        for it in saved:
            p = now.get(it.get("fi")) or {"fi": it.get("fi"), "sku": it.get("sku"), "name": it.get("name"),
                                          "price": it.get("price"), "image": it.get("image"), "stock": None}
            p = {k: (float(v) if k == "price" and v is not None else v) for k, v in p.items() if k != "shopify_id"}
            lines.append({"p": p, "qty": int(it.get("qty") or 1)})
        default_title = " + ".join(l["p"]["name"] or "" for l in lines)
        edit = {"id": b["id"], "lines": lines, "title": b["title"], "title_touched": b["title"] != default_title,
                "discount_type": b["discount_type"] or "amount", "discount_value": float(b["discount_value"] or 0),
                "active_until": b["active_until"].isoformat() if b.get("active_until") else ""}
    nav_html, nav_css = _nav("bundle-list")
    log(f"[BUNDLE] {g.get('user')} opened Edit #{bid}")
    return render_template_string(FORM_HTML, nav_html=nav_html, nav_css=nav_css, admin=can("bundles.edit"),
                                  min_items=MIN_ITEMS, max_items=MAX_ITEMS, max_qty=MAX_QTY, sku_join=SKU_JOIN,
                                  shop=sc.SHOP, edit=edit, today="")


@bundle_bp.get("/bundle")
def bundle_list():
    """List of all bundles (newest first), search by title / SKU."""
    q = (request.args.get("q") or "").strip()
    conn = _hooks["connect"]()
    try:
        cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        cur.execute(BUNDLES_CREATE)
        conn.commit()
        new = use_new(cur)
        if new:                                              # database v2 (SECTION 2b), prices worked out live
            rows = new_load(cur, q=q)
        elif q:
            cur.execute("SELECT * FROM bundles WHERE title ILIKE %s OR sku ILIKE %s ORDER BY id DESC LIMIT 500",
                        (f"%{q}%", f"%{q}%"))
            rows = cur.fetchall()
        else:
            cur.execute("SELECT * FROM bundles ORDER BY id DESC LIMIT 500")
            rows = cur.fetchall()
        # Duplicate bundles (2026-12-02 on test, brought to production 2026-12-03 - user: "if there are 2 bundle with
        # same product, price, sku neglect one"): when 2+ bundles have the same SKU, products (quantities) and bundle
        # price, only the first one (lowest id) is shown; the copies are left out. Nothing is deleted from the table.
        first, dupes, kept = {}, [], []
        for b in sorted(rows, key=lambda r: r["id"]):
            k = ((b.get("sku") or "").upper(),) + bundle_key(b["items"], b["bundle_price"])
            if k in first:
                dupes.append(f"#{b['id']} (same as #{first[k]})")
            else:
                first[k] = b["id"]
                kept.append(b["id"])
        if dupes:
            log(f"[BUNDLE] list: {len(dupes)} duplicate bundle(s) left out: {', '.join(dupes)}")
            rows = [b for b in rows if b["id"] in set(kept)]
        fis = sorted({it.get("fi") for b in rows for it in (b["items"] or []) if it.get("fi")})
        stock_of = {}
        if fis:                                              # our stock of every product in the bundles
            cur.execute("SELECT fi_record_id, our_stock_qty FROM competitor_table WHERE fi_record_id = ANY(%s)", (fis,))
            stock_of = {r["fi_record_id"]: r["our_stock_qty"] for r in cur.fetchall()}
        # QA FIX M5 (2026-12-02, user: "if a product in bundle delete or its stock become zero, bundle stock be zero
        # ... if an item from a bundle is deleted, then show a flag that item is deleted"; deleted = "Either place").
        # A product counts as DELETED when it is
        #   - deleted in Item Master (no longer in item_master), or
        #   - deleted on the website: it has a Shopify id in Item Master but was NOT found on the website at the last
        #     "load our links" refresh (competitor_table.our_link empty).
        # Either way: flag on the item + bundle stock 0. The bundle price is not changed. Old and new tables.
        gone = {}
        if fis:
            cur.execute("""SELECT f.fi, im.fi_record_id IS NOT NULL AS in_im, im.sku, im.shopify_id,
                                  COALESCE(TRIM(im.shopify_id), '') <> '' AND ct.our_link IS NULL AS off_site
                             FROM unnest(%s::text[]) AS f(fi)
                             LEFT JOIN item_master im ON im.fi_record_id = f.fi
                             LEFT JOIN competitor_table ct ON ct.fi_record_id = f.fi""", (fis,))
            suspects = {}
            for r in cur.fetchall():
                if not r["in_im"]:
                    gone[r["fi"]] = "DELETED in Item Master"
                elif r["off_site"]:
                    suspects[r["fi"]] = (r["sku"], r["shopify_id"])
            # 2026-12-07 (user: "yes do the fix in test site"): a perfume created in Shopify AFTER the last
            # "load our links" refresh has no website link yet and was wrongly shown as DELETED. Now such a
            # perfume is first checked in Shopify itself (read only): Active there = not deleted (stock from Shopify).
            if suspects:
                live = shopify_check(suspects)
                for fi in suspects:
                    if live is None:                         # Shopify could not be asked -> milder message
                        gone[fi] = "not on the website at the last refresh"
                    elif fi not in live:
                        gone[fi] = "DELETED from the website"
                    elif live[fi][0] != "active":
                        gone[fi] = f"NOT on the website ({live[fi][0].capitalize()} in Shopify)"
                    elif stock_of.get(fi) is None and live[fi][1] is not None:
                        stock_of[fi] = live[fi][1]
        # 2026-12-07 (Item Master design): every bundle's price in the 5 markets, same rule as 'Create in website'
        have = market_rows(cur, fis)
        typed = typed_prices(cur, [b["id"] for b in rows]) if new else {}     # SECTION 11
        # production (2026-12-08): the price boxes show only once sales.bundle_prices exists (db_v2/003)
        cur.execute("SELECT to_regclass('sales.bundle_prices') IS NOT NULL AS ok")
        prices_ok = bool(new and cur.fetchone()["ok"])
        for b in rows:
            try:
                auto = market_prices_from(b, have)[0]
                b["auto"] = {c: (float(p), float(t)) for c, (p, t) in auto.items()}
                b["typed"] = {c: tuple(float(v) if v is not None else None for v in pt)
                              for c, pt in typed.get(b["id"], {}).items()}
                b["markets"] = {c: (float(p), float(t) if t is not None else None, tp, tc)
                                for c, (p, t, tp, tc) in effective_prices(auto, typed.get(b["id"])).items()}
            except Exception as ex:                          # the page still opens
                log(f"[BUNDLE] list: market prices of #{b['id']} not worked out: {ex}")
                b["auto"], b["typed"], b["markets"] = {}, {}, {}
    finally:
        conn.close()
    today = today_ae()
    for b in rows:
        for it in b["items"] or []:
            it["deleted"] = gone.get(it.get("fi"))
        b["deleted_items"] = [it.get("name") for it in b["items"] or [] if it["deleted"]]
        b["ended"] = bool(b.get("active_until") and today > b["active_until"])
        b["stock"] = 0 if b["deleted_items"] else bundle_stock(b["items"], stock_of, b.get("active_until"), today)
    for b in rows:                                           # numbers for the template
        for k in ("total_price", "discount_value", "discount_aed", "bundle_price"):
            b[k] = float(b[k] or 0)
        # 2026-12-07 Edit inside the card (like Item Master): the bundle as saved, read by bEditOpen()
        b["edit"] = {"title": b["title"], "discount_type": b["discount_type"] or "amount",
                     "discount_value": b["discount_value"],
                     "active_until": b["active_until"].isoformat() if b.get("active_until") else "",
                     "items": [{"fi": it.get("fi"), "sku": it.get("sku"), "name": it.get("name"),
                                "price": float(it["price"]) if it.get("price") is not None else None,
                                "qty": int(it.get("qty") or 1)} for it in b["items"] or []],
                     # SECTION 11: typed prices (box values) + automatic ones (grey placeholders)
                     "typed": b.get("typed") or {}, "auto": b.get("auto") or {}}
    nav_html, nav_css = _nav("bundle-list")
    log(f"[BUNDLE] list: {len(rows)} bundles{f' for {q!r}' if q else ''} "
        f"(from {'sales.bundles - new tables' if new else 'old table bundles'})")
    import shopify_create as sc                              # SECTION 9: store name for the Shopify links
    import item_edit
    return render_template_string(LIST_HTML, nav_html=nav_html, nav_css=nav_css, rows=rows, q=q, admin=can("bundles.edit"),
                                  shop=sc.SHOP, markets=item_edit.PRICE_COLS, labels=item_edit.EDIT_LABELS,
                                  min_items=MIN_ITEMS, max_items=MAX_ITEMS, max_qty=MAX_QTY,
                                  typed_ok=prices_ok, at_buttons=AT_BUTTONS)


@bundle_bp.post("/bundle/delete")
def bundle_delete():
    """Delete button on the Bundles list (admins). Body {"id": 12}. Deletes the bundle row; one in Shopify -> Draft there."""
    if not can("bundles.delete"):   # 2026-12-19: own permission
        return jsonify({"ok": False, "error": "Your role does not allow this."}), 403
    try:
        bid = int((request.get_json(silent=True) or {}).get("id"))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "no bundle given"}), 400
    conn = _hooks["connect"]()
    try:
        cur = conn.cursor()
        new = use_new(cur)                                   # database v2: its products go with it (ON DELETE CASCADE)
        import audit                                         # QA FIX M6: change history (what was removed)
        before = audit_view(conn, bid)
        cur.execute(f"DELETE FROM {'sales.bundles' if new else 'bundles'} WHERE id = %s RETURNING title, sku", (bid,))
        row = cur.fetchone()
        if row:
            audit.write(cur, "bundles", bid, before, None)
        conn.commit()
    except Exception as ex:
        conn.rollback()
        log(f"[BUNDLE] remove #{bid}: ERROR {ex}")
        return jsonify({"ok": False, "error": str(ex)[:200]}), 500
    finally:
        conn.close()
    if not row:
        return jsonify({"ok": False, "error": "bundle not found (already removed?)"}), 404
    log(f"[BUNDLE] {g.get('user')} removed #{bid} '{row[0]}' SKU {row[1]}")
    # SECTION 9 (2026-12-07): a bundle in Shopify is set to Draft there (hidden from customers, not deleted)
    sid = (before or {}).get("shopify_id")
    if sid:
        err = shopify_hide(sid)
        return jsonify({"ok": True, "id": bid, "shopify_id": sid, "shopify_error": err})
    return jsonify({"ok": True, "id": bid})


# ============================================================ SECTION 7: hooks
def init(connect, read_airtable=None):
    """connect() -> new Postgres connection (app.pg_conn); read_airtable(table, params) -> records (app.at_list)."""
    _hooks["connect"] = connect
    _hooks["read_airtable"] = read_airtable
    try:
        conn = connect()
        try:
            conn.cursor().execute(BUNDLES_CREATE)
            conn.commit()
            ensure_prices_table(conn)                        # SECTION 11: sales.bundle_prices (once)
        finally:
            conn.close()
    except Exception as ex:
        log(f"[BUNDLE] table bundles not checked at start: {ex}")
    log("[BUNDLE] Linked to app.py: menu Bundle -> Bundles (/bundle) + Create bundle form (/bundle/new), table bundles")


# ============================================================ SECTION 8: Airtable import (2026-11-18)
# User: "bring these bundles to competitor table" (Airtable base -> 'Bundle offers', 149 rows) -> Bundles list,
# ONE button (run again any time), NO Shopify stock check. Airtable / Shopify are never changed.
# Each Airtable row -> one bundle, matched on airtable_id (loaded again = UPDATED, never a 2nd copy; a bundle made with
# the form that has the same SKU is taken over). Fields are FOUND, not hard-coded (preview shows what was used):
#   products : linked-record fields whose rec ids are our products (item_master.fi_record_id = French Inventories id);
#              none -> the SKUs inside 'Bundle SKU' (RYN1042RYN1045 -> RYN1042 + RYN1045). Same product twice = qty 2.
#   title    : AT_TITLE_FIELDS (first one with text)      sku: AT_SKU_FIELDS, else our SKUs joined
#   price    : a bundle / offer price field -> discount = our total - that price; else a discount % / amount field
AT_BUNDLE_TABLE = "tblrLoQBAs143vvDn"                     # Airtable 'Bundle offers' (same base as French Inventories)
AT_TITLE_FIELDS = ["Bundle name", "Bundle Name", "Name", "Title"]
AT_SKU_FIELDS = ["Bundle SKU", "SKU"]
AT_DESC_FIELDS = ["Description", "Shopify Description"]
# Live preview 2026-11-19: Airtable 'UAE Price' (221) = the BUNDLE's selling price, 'Bundle Compare price' (255) = sum of
# the products' UAE prices (= our total) -> discount = our total - UAE Price; compare price only CHECKED (warning when
# it differs from our total, i.e. a product price changed since the bundle was made in Airtable)
AT_PRICE_FIELDS = ["UAE Price"]
AT_COMPARE_FIELDS = ["Bundle Compare price"]
AT_SKU_RE = re.compile(r"[A-Z]{2,5}\d{3,5}")               # one product SKU inside 'Bundle SKU' (RYN1042)
AT_BY = "Airtable import"                                  # created_by / updated_by of imported bundles


def _at_text(v):
    """Airtable value -> plain text (formula errors / lists / objects handled)."""
    if v is None:
        return ""
    if isinstance(v, list):
        return " ".join(_at_text(x) for x in v).strip()
    if isinstance(v, dict):                                 # {'specialValue': 'NaN'} / {'error': ...} / attachment
        return str(v.get("name") or v.get("text") or "")
    return str(v).strip()


def _at_number(v):
    if isinstance(v, list):
        v = v[0] if v else None
    try:
        return money(v) if v not in (None, "") else None
    except Exception:
        return None


def _at_first(fields, names):
    for n in names:
        t = _at_text(fields.get(n))
        if t:
            return n, t
    return None, ""


def _at_price_field(fields):
    """(kind, field, value): 'price' = the bundle's own price, 'percent' / 'amount' = discount; None = not found."""
    for k in AT_PRICE_FIELDS:                               # named price field first (Airtable 'UAE Price')
        n = _at_number(fields.get(k))
        if n and n > 0:
            return "price", k, n
    nums = {k: _at_number(v) for k, v in fields.items()}
    low = {k: k.lower() for k in fields}
    for k, n in nums.items():                               # bundle / offer / sale price (not compare / total / regular)
        if n and n > 0 and "price" in low[k] and any(w in low[k] for w in ("bundle", "offer", "sale", "final", "special")) \
                and not any(w in low[k] for w in ("compare", "total", "regular", "original", "before")):
            return "price", k, n
    for k, n in nums.items():
        if n is not None and n >= 0 and "discount" in low[k] and ("%" in low[k] or "percent" in low[k]):
            return "percent", k, (n * 100 if 0 < n < 1 else n)    # Airtable percent fields come as 0.1 = 10 %
    for k, n in nums.items():
        if n is not None and n >= 0 and "discount" in low[k]:
            return "amount", k, n
    return None, None, None


def at_build(rec, known, by_sku):
    """One Airtable record -> (bundle dict, None) or (None, why skipped). known = our fi ids, by_sku = SKU -> fi."""
    f = rec.get("fields") or {}
    fis, used = [], []
    for k in sorted(f, key=lambda x: [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", x)]):
        v = f[k]
        if isinstance(v, list) and v and all(isinstance(x, str) for x in v):   # linked records = lists of ids
            ours = [x for x in v if x in known]
            if ours:
                fis += ours
                used.append(k)
    title_f, title = _at_first(f, AT_TITLE_FIELDS)
    sku_f, at_sku = _at_first(f, AT_SKU_FIELDS)
    if not fis and at_sku:                                  # no linked products -> SKUs inside 'Bundle SKU'
        fis = [by_sku[x] for x in AT_SKU_RE.findall(at_sku.upper()) if x in by_sku]
        used = [f"{sku_f} (SKUs)"] if fis else []
    if not fis:
        return None, "no product of ours found (no linked products, no known SKU in the Bundle SKU)"
    qty = {}
    for fi in fis:                                          # same product twice = quantity 2 (order kept)
        qty[fi] = qty.get(fi, 0) + 1
    return {"airtable_id": rec.get("id"), "title": title, "title_field": title_f, "at_sku": at_sku,
            "description": _at_first(f, AT_DESC_FIELDS)[1], "items": list(qty.items()), "product_fields": used,
            "price": _at_price_field(f),
            "compare": next((n for n in (_at_number(f.get(k)) for k in AT_COMPARE_FIELDS) if n), None)}, None


def at_read():
    """All Airtable 'Bundle offers' records + our products (fi ids, SKU -> fi)."""
    if not _hooks.get("read_airtable"):
        raise RuntimeError("Airtable reading not linked (app.py bundle.init read_airtable)")
    recs = _hooks["read_airtable"](AT_BUNDLE_TABLE, {"pageSize": 100})
    log(f"[BUNDLE-AT] Airtable 'Bundle offers': {len(recs)} records read")
    conn = _hooks["connect"]()
    try:
        cur = conn.cursor()
        cur.execute("SELECT fi_record_id, UPPER(TRIM(sku)) FROM item_master")
        rows = cur.fetchall()
    finally:
        conn.close()
    known = {r[0] for r in rows}
    by_sku = {r[1]: r[0] for r in rows if r[1]}
    return recs, known, by_sku


def at_make(cur, b):
    """Built Airtable bundle -> row values from OUR products (names / SKUs / UAE prices / pictures), + warnings."""
    rows = {r["fi"]: r for r in product_rows(cur, " WHERE im.fi_record_id = ANY(%s)", [[fi for fi, _ in b["items"]]],
                                             limit=50)}
    items, warn = [], []
    for fi, q in b["items"]:
        r = rows.get(fi)
        if not r:
            continue
        if r["price"] is None:
            warn.append(f"{r['name']}: no UAE price")
        items.append({"fi": fi, "sku": r["sku"], "name": r["name"], "qty": q, "price": r["price"] or 0.0,
                      "image": r["image"]})
    total = sum(money(it["price"]) * it["qty"] for it in items)
    if b.get("compare") and b["compare"] != total:          # product price changed since Airtable made the bundle
        warn.append(f"Airtable compare price {b['compare']} but our total now {total}")
    kind, field, val = b["price"]
    dtype, dval, disc = "amount", Decimal("0"), Decimal("0")
    if kind == "price":
        disc = max(Decimal("0"), total - val)
        dval = disc
        if val > total:
            warn.append(f"Airtable price {val} above our total {total} -> no discount")
    elif kind == "percent":
        dtype, dval = "percent", min(Decimal("100"), val)
        disc = money(total * dval / 100)
    elif kind == "amount":
        dval = disc = min(val, total)
    sku = b["at_sku"] or SKU_JOIN.join((it["sku"] or "").upper() for it in items)
    title = re.sub(r"\s+", " ", b["title"] or " + ".join(it["name"] for it in items)).strip()[:300]
    return {"title": title, "sku": sku, "items": items, "total": total, "dtype": dtype, "dval": dval, "disc": disc,
            "price": total - disc, "description": b["description"]}, warn


@bundle_bp.get("/bundle/airtable/preview")
def bundle_airtable_preview():
    """Admins: what 'Load bundles from Airtable' WOULD do - field names, how fields are used, first rows. Saves nothing."""
    if not can("bundles.create"):   # 2026-12-19: own permission
        return jsonify({"ok": False, "error": "Your role does not allow this."}), 403
    try:
        recs, known, by_sku = at_read()
    except Exception as ex:
        log(f"[BUNDLE-AT] preview failed: {ex}")
        return jsonify({"ok": False, "error": str(ex)[:300]}), 502
    fields = sorted({k for r in recs for k in (r.get("fields") or {})})
    out, skipped = [], []
    conn = _hooks["connect"]()
    try:
        cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        for rec in recs:
            b, why = at_build(rec, known, by_sku)
            if not b:
                skipped.append({"airtable": _at_first(rec.get("fields") or {}, AT_TITLE_FIELDS)[1] or rec.get("id"),
                                "why": why})
                continue
            if len(out) < 5:
                v, warn = at_make(cur, b)
                out.append({"title": v["title"], "sku": v["sku"], "products": [f"{i['qty']} x {i['sku']} {i['name']}"
                                                                          for i in v["items"]],
                            "products_from": b["product_fields"], "price_from": b["price"][1],
                            "our_total": float(v["total"]), "discount_aed": float(v["disc"]),
                            "bundle_price": float(v["price"]), "warnings": warn})
    finally:
        conn.close()
    log(f"[BUNDLE-AT] preview by {g.get('user')}: {len(recs)} read, {len(skipped)} would be skipped")
    return jsonify({"ok": True, "saved": "NOTHING (preview)", "airtable_records": len(recs), "airtable_fields": fields,
                    "would_load": len(recs) - len(skipped), "would_skip": len(skipped), "skipped": skipped[:30],
                    "first_bundles": out,
                    "raw_first_record": (recs[0].get("fields") if recs else None)})


@bundle_bp.post("/bundle/airtable/load")
def bundle_airtable_load():
    """Admins: every Airtable 'Bundle offers' row -> table bundles (added, or updated when loaded before)."""
    if not can("bundles.create"):   # 2026-12-19: own permission
        return jsonify({"ok": False, "error": "Your role does not allow this."}), 403
    try:
        recs, known, by_sku = at_read()
    except Exception as ex:
        log(f"[BUNDLE-AT] load failed: {ex}")
        return jsonify({"ok": False, "error": str(ex)[:300]}), 502
    added = updated = 0
    skipped, warnings = [], []
    conn = _hooks["connect"]()
    try:
        cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        cur.execute(BUNDLES_CREATE)
        new = use_new(cur)                                   # database v2 (SECTION 2b): load into sales.bundles
        for rec in recs:
            b, why = at_build(rec, known, by_sku)
            name = _at_first(rec.get("fields") or {}, AT_TITLE_FIELDS)[1] or rec.get("id")
            if not b:
                skipped.append(f"{name}: {why}")
                continue
            v, warn = at_make(cur, b)
            if not v["items"]:
                skipped.append(f"{name}: products not found in Item Master")
                continue
            warnings += [f"{v['sku']}: {w}" for w in warn]
            if new:                                         # database v2: into sales.bundles (price worked out live)
                cur.execute("SELECT id FROM sales.bundles WHERE airtable_id = %s", (b["airtable_id"],))
                row = cur.fetchone()
                if not row:                                 # a form bundle with the same SKU -> take it over
                    cur.execute("SELECT id FROM sales.bundles WHERE airtable_id IS NULL AND upper(sku) = upper(%s) "
                                "ORDER BY id LIMIT 1", (v["sku"],))
                    row = cur.fetchone()
                rid = row["id"] if row else None
                # 2026-11-30 (user: "instead of -2 in bundle remove one from duplicate bundle"): an Airtable row whose
                # SKU another bundle already has = the same bundle entered twice -> not loaded (no "-2" copy)
                cur.execute("SELECT id FROM sales.bundles WHERE upper(sku) = upper(%s) AND id <> %s",
                            (v["sku"], rid if rid is not None else -1))
                if cur.fetchone():
                    skipped.append(f"{name}: same SKU {v['sku']} as a bundle already in the list - duplicate not loaded")
                    continue
                before = audit_view(conn, rid)               # 2026-12-02: Change history (audit.py)
                try:
                    new_write(cur, rid, {"title": v["title"], "sku": v["sku"],
                                         "discount_type": v["dtype"], "discount_value": v["dval"],
                                         "description": v["description"] or None, "airtable_id": b["airtable_id"]},
                              [(it["fi"], it["qty"]) for it in v["items"]], f"{AT_BY} ({g.get('user')})")
                except BundleError as ex:
                    skipped.append(f"{name}: {ex}")
                    continue
                import audit
                bid = rid
                if bid is None:
                    cur.execute("SELECT id FROM sales.bundles WHERE airtable_id = %s", (b["airtable_id"],))
                    got = cur.fetchone()
                    bid = got["id"] if got else None
                if bid is not None:
                    audit.write(cur, "bundles", bid, before, audit_view(conn, bid))
                if rid:
                    updated += 1
                else:
                    added += 1
                continue
            vals = (v["title"], v["sku"], json.dumps(v["items"]), v["total"], v["dtype"], v["dval"], v["disc"],
                    v["price"], v["description"])
            cur.execute("SELECT id FROM bundles WHERE airtable_id = %s", (b["airtable_id"],))
            row = cur.fetchone()
            if not row:                                     # a form bundle with the same SKU -> take it over
                cur.execute("SELECT id FROM bundles WHERE airtable_id IS NULL AND UPPER(sku) = UPPER(%s) "
                            "ORDER BY id LIMIT 1", (v["sku"],))
                row = cur.fetchone()
            import audit                                    # 2026-12-02: Change history (audit.py)
            before = audit_view(conn, row["id"]) if row else None
            if row:
                cur.execute("""UPDATE bundles SET title = %s, sku = %s, items = %s, total_price = %s, discount_type = %s,
                                   discount_value = %s, discount_aed = %s, bundle_price = %s, description = %s,
                                   airtable_id = %s, updated_by = %s, updated_at = NOW() WHERE id = %s""",
                            vals + (b["airtable_id"], f"{AT_BY} ({g.get('user')})", row["id"]))
                audit.write(cur, "bundles", row["id"], before, audit_view(conn, row["id"]))
                updated += 1
            else:
                cur.execute("""INSERT INTO bundles (title, sku, items, total_price, discount_type, discount_value,
                                   discount_aed, bundle_price, description, airtable_id, created_by)
                               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
                            vals + (b["airtable_id"], f"{AT_BY} ({g.get('user')})"))
                new_id = cur.fetchone()["id"]
                audit.write(cur, "bundles", new_id, None, audit_view(conn, new_id))
                added += 1
        conn.commit()
    except Exception as ex:
        conn.rollback()
        log(f"[BUNDLE-AT] load ERROR, nothing saved: {ex}")
        return jsonify({"ok": False, "error": f"nothing saved: {str(ex)[:200]}"}), 500
    finally:
        conn.close()
    log(f"[BUNDLE-AT] load by {g.get('user')}: {len(recs)} read, {added} added, {updated} updated, "
        f"{len(skipped)} skipped {skipped[:5]}, {len(warnings)} warnings {warnings[:5]}")
    return jsonify({"ok": True, "read": len(recs), "added": added, "updated": updated, "skipped": skipped,
                    "warnings": warnings})


# ============================================================ SECTION 9: Shopify (2026-12-07)
# User: "in item master, we can edit or update uae price, kuwait price etc like that how can i update kuwait price
# in bundle" -> "do option 3 in test site first" (option 3 = a bundle becomes a real Shopify product, with its own
# price in every market). User's choices (2026-12-07):
#   prices  : AUTOMATIC per market (UAE, Asia, Kuwait, America, Qatar) = each perfume's price in that market x qty,
#             minus the SAME discount %. An AED amount discount counts as the same % of the UAE total
#             (AED 50 off AED 500 = 10 % off in every market). A market where a perfume has no price is left out
#             (the answer says which one) - Shopify then shows its own converted price there.
#   compare : the crossed-out "was" price = the perfumes' total before the discount, per market
#   stock   : Shopify NATIVE bundle ("variant fixed bundle", productVariantRelationshipBulkUpdate): the bundle's
#             variant is linked to its perfumes' variants -> Shopify works out the bundle stock from theirs, and
#             selling a bundle lowers the perfumes' stock. Every perfume must already be in Shopify.
#   when    : 'Create in website' button on each bundle card (Bundles list). Once in Shopify: 'Update in website'
#             sends it again (e.g. after a perfume's price changed), and Save on the bundle form updates Shopify too.
#             Delete = the Shopify product is set to Draft (hidden from customers, not deleted).
# A new bundle is made as Draft and only shown (BUNDLE_STATUS) after the perfumes and ALL prices were set, so
# customers never see it half made. Active until passed -> Draft at its next Update / Save (no daily job yet).
# Test site: refused unless SHOPIFY_SHOP is the dev store (same guard as shopify_create.py).
# Every click is saved in the Run history: /item-master/history?fi=bundle-<id>  ("Run history" link on the card).
BUNDLE_PRODUCT_TYPE = "Bundle"         # Shopify product type + tag of every bundle
BUNDLE_VENDOR = "Fragrant Souq"        # vendor when the perfumes are of different brands
BUNDLE_STATUS = "active"               # after a successful Create: "active" (customers see it) or "draft"
MAX_IMAGES = 5                         # the first picture of each perfume

REL_READ = """query($id: ID!) { productVariant(id: $id) { id requiresComponents
  productVariantComponents(first: 30) { nodes { quantity productVariant { id sku } } } } }"""
REL_SET = """mutation($input: [ProductVariantRelationshipUpdateInput!]!) {
  productVariantRelationshipBulkUpdate(input: $input) {
    parentProductVariants { id requiresComponents productVariantComponents(first: 30) { nodes { quantity productVariant { id sku } } } }
    userErrors { code field message } } }"""
# 2026-12-07 first test on the dev store: linking the perfumes does NOT switch on requiresComponents (it is a separate
# variant setting, default off). It is switched on here: the bundle product can then only be sold as a bundle.
REQUIRE_SET = """mutation($pid: ID!, $variants: [ProductVariantsBulkInput!]!) {
  productVariantsBulkUpdate(productId: $pid, variants: $variants) {
    productVariants { id requiresComponents } userErrors { field message } } }"""


def _load_bundle(cur, bid):
    """One bundle (new or old table) with its items, prices worked out, shopify_id. None = not found."""
    if use_new(cur):
        return (new_load(cur, bid=bid) or [None])[0]
    cur.execute("SELECT * FROM bundles WHERE id = %s", (bid,))
    b = cur.fetchone()
    if not b:
        return None
    b = dict(b)
    if isinstance(b["items"], str):
        b["items"] = json.loads(b["items"] or "[]")
    return b


def _bundle_sid(bid):
    """Shopify product id of bundle bid, or None (not in Shopify)."""
    conn = _hooks["connect"]()
    try:
        return (audit_view(conn, bid) or {}).get("shopify_id")
    finally:
        conn.close()


def _positive(v):
    try:
        return v is not None and float(v) > 0
    except (TypeError, ValueError):
        return False


def market_prices(cur, b):
    """-> ({price column: (bundle price, perfumes' total)}, [markets left out + why]).
    UAE = the bundle price shown on our page; other markets = their perfume prices x qty minus the same discount %."""
    return market_prices_from(b, market_rows(cur, [it["fi"] for it in b["items"] or []]))


def market_rows(cur, fis):
    """{fi: row with asia_price, kuwait_price, america_price, qatar_price} from Item Master."""
    import item_edit
    others = [c for c in item_edit.PRICE_COLS if c != "uae_price"]
    if not fis:
        return {}
    cur.execute(f"SELECT fi_record_id AS fi, {', '.join(others)} FROM item_master WHERE fi_record_id = ANY(%s)",
                (list(fis),))
    return {r["fi"]: r for r in cur.fetchall()}


def market_prices_from(b, have):
    """market_prices() without the database: have = market_rows() (the Bundles list reads them once for all)."""
    import item_edit
    items = b["items"] or []
    others = [c for c in item_edit.PRICE_COLS if c != "uae_price"]
    total_uae, disc_uae = money(b["total_price"] or 0), money(b["discount_aed"] or 0)
    if b["discount_type"] == "percent":
        rate = money(b["discount_value"] or 0) / 100
    else:                                                    # AED amount -> the same % of the UAE total
        rate = disc_uae / total_uae if total_uae else Decimal(0)
    out, left_out = {"uae_price": (total_uae - disc_uae, total_uae)}, []
    for col in others:
        lacking = [it.get("sku") or it["fi"] for it in items if not _positive((have.get(it["fi"]) or {}).get(col))]
        if lacking:
            left_out.append(f"{item_edit.MARKET_NAMES[col]} (no {col.replace('_', ' ')} for {', '.join(lacking)})")
            continue
        total = sum(money(have[it["fi"]][col]) * int(it.get("qty") or 1) for it in items)
        out[col] = (total - money(total * rate), total)
    return out, left_out


def _set_components(sc, sid, vid, comps):
    """Link the perfumes to the bundle's variant vid (product sid). comps = {perfume variant gid: qty}. Only the
    differences are sent (added / quantity changed / removed), then requiresComponents is switched on.
    Raises RuntimeError when Shopify refuses or the perfumes are not linked afterwards."""
    gid = f"gid://shopify/ProductVariant/{vid}"
    res = sc.shopify_graphql(REL_READ, {"id": gid})
    if res.get("errors"):
        raise RuntimeError(f"could not read the bundle's perfumes in Shopify: {res['errors']}")
    node = (res.get("data") or {}).get("productVariant") or {}
    now = {n["productVariant"]["id"]: n["quantity"]
           for n in (node.get("productVariantComponents") or {}).get("nodes") or []}
    inp = {"parentProductVariantId": gid}
    create = [{"id": v, "quantity": q} for v, q in comps.items() if v not in now]
    update = [{"id": v, "quantity": q} for v, q in comps.items() if v in now and now[v] != q]
    remove = [v for v in now if v not in comps]
    if create:
        inp["productVariantRelationshipsToCreate"] = create
    if update:
        inp["productVariantRelationshipsToUpdate"] = update
    if remove:
        inp["productVariantRelationshipsToRemove"] = remove
    out = {"added": create, "quantity_changed": update, "removed": remove}
    if len(inp) > 1:
        res = sc.shopify_graphql(REL_SET, {"input": [inp]})
        data = (res.get("data") or {}).get("productVariantRelationshipBulkUpdate") or {}
        errs = data.get("userErrors") or res.get("errors")
        if errs:
            raise RuntimeError(f"perfumes not linked to the bundle: {errs}")
        parent = (data.get("parentProductVariants") or [{}])[0]
        now = {n["productVariant"]["id"]: n["quantity"]
               for n in (parent.get("productVariantComponents") or {}).get("nodes") or []}
    if now != comps:                                         # check what Shopify now has linked
        raise RuntimeError(f"perfumes not linked as asked - Shopify has {now}, we asked for {comps}")
    out["linked"] = now
    if not node.get("requiresComponents"):                   # sold ONLY as a bundle (see REQUIRE_SET)
        res = sc.shopify_graphql(REQUIRE_SET, {"pid": f"gid://shopify/Product/{sid}",
                                               "variants": [{"id": gid, "requiresComponents": True}]})
        data = (res.get("data") or {}).get("productVariantsBulkUpdate") or {}
        errs = data.get("userErrors") or res.get("errors")
        if errs:
            raise RuntimeError(f"perfumes linked, but 'sold only as a bundle' not switched on: {errs}")
        out["requiresComponents"] = [v.get("requiresComponents") for v in data.get("productVariants") or []]
    return out


def _save_sid(bid, sid):
    """Shopify product id -> sales.bundles.shopify_id (or the old table) + Change history."""
    import audit
    conn = _hooks["connect"]()
    try:
        cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        before = audit_view(conn, bid)
        cur.execute(f"UPDATE {'sales.bundles' if use_new(cur) else 'bundles'} SET shopify_id = %s WHERE id = %s",
                    (str(sid), bid))
        n = cur.rowcount
        audit.write(cur, "bundles", bid, before, audit_view(conn, bid))
        conn.commit()
        return n
    finally:
        conn.close()


def _shop_ok(sc):
    """None = we may talk to this Shopify store, else why not."""
    if not (sc.SHOP and sc.TOKEN):
        return "SHOPIFY_SHOP / SHOPIFY_API_TOKEN are not set in Render -> Environment"
    # production (2026-12-08): production's shopify_create.py has no TEST_SITE (it always uses the LIVE store),
    # so it is read from Render -> Environment here; off / missing = not the test site.
    test_site = getattr(sc, "TEST_SITE", os.environ.get("TEST_SITE", "off").lower() in ("on", "1", "true", "yes"))
    if test_site and "dev" not in sc.SHOP.lower():              # test site: never the LIVE store
        return f"TEST SITE: SHOPIFY_SHOP is '{sc.SHOP}', not the dev store - nothing was sent"
    return None


def shopify_hide(sid):
    """Delete button: the bundle's Shopify product -> Draft (hidden, not deleted). None = done, else the error."""
    import shopify_create as sc
    why = _shop_ok(sc)
    if why:
        return why
    try:
        r = sc.shopify_rest("PUT", f"products/{sid}.json", {"product": {"id": int(sid), "status": "draft"}})
    except Exception as ex:
        return str(ex)[:200]
    log(f"[BUNDLE-SHOPIFY] product {sid} set to Draft: HTTP {r.status_code}")
    return None if r.ok else f"HTTP {r.status_code}: {r.text[:150]}"


def shopify_push(bid, user):
    """Create bundle bid in Shopify (no Shopify id yet) or update it there (title, SKU, perfumes, 5 market prices).
    -> {"ok": True, "shopify_id", "note"} or {"ok": False, "error", "shopify_id"}."""
    import shopify_create as sc
    import item_edit
    import run_history
    from html import escape
    run = run_history.Run("bundle", f"bundle-{bid}", user)
    sid, created, was_draft = None, False, False
    try:
        with run.step("Read the bundle and its perfumes (our database)", input={"bundle": bid}) as st:
            conn = _hooks["connect"]()
            try:
                cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
                b = _load_bundle(cur, bid)
                if not b:
                    raise RuntimeError("bundle not found (removed?)")
                prods = {r["fi"]: r for r in product_rows(cur, " WHERE im.fi_record_id = ANY(%s)",
                                                          [[it["fi"] for it in b["items"]]], limit=MAX_ITEMS + 1)}
                prices, left_out = market_prices(cur, b)
                # SECTION 11: typed prices win; a market with a typed price is no longer "left out"
                eff = effective_prices(prices, typed_prices(cur, [bid]).get(bid) if use_new(cur) else None)
                left_out = [m for m in left_out if not any(m.startswith(item_edit.MARKET_NAMES[c]) for c in eff)]
                prices = {c: (p, t if t is not None else p) for c, (p, t, _, _) in eff.items()}
                conn.commit()
            finally:
                conn.close()
            run.product = b["title"]
            sid = str(b.get("shopify_id") or "").strip() or None
            st["output"] = {"title": b["title"], "sku": b["sku"], "shopify_id": sid,
                            "perfumes": [f"{it.get('qty')} x {it.get('sku')}" for it in b["items"]],
                            "prices": {c: [str(p), str(t)] for c, (p, t) in prices.items()}, "left_out": left_out}

        with run.step("Check: Shopify settings, perfumes, price") as st:
            why = _shop_ok(sc)
            if why:
                raise RuntimeError(why)
            gone = [it.get("name") or it["fi"] for it in b["items"] if it["fi"] not in prods]
            if gone:
                raise RuntimeError("deleted in Item Master: " + ", ".join(gone))
            if prices["uae_price"][0] <= 0:
                raise RuntimeError("the bundle price is 0")
            st["output"] = {"shop": sc.SHOP, "action": "update" if sid else "create"}

        with run.step("Find the perfumes in Shopify") as st:
            comps, missing = {}, []
            for it in b["items"]:
                p = prods[it["fi"]]
                found = item_edit._find_in_shopify(sc, p["sku"].upper(), p["shopify_id"]) if p["sku"] else None
                if not found:
                    missing.append(f"{p['name']} ({p['sku'] or 'no SKU'})")
                    continue
                comps[f"gid://shopify/ProductVariant/{found[1]}"] = int(it.get("qty") or 1)
                if not p.get("image"):                       # 2026-12-07: no picture link in Item Master ->
                    try:                                     # the perfume's first picture in Shopify
                        r = sc.shopify_rest("GET", f"products/{found[0]}/images.json?fields=src")
                        imgs = r.json().get("images") or [] if r.ok else []
                        p["image"] = imgs[0]["src"] if imgs else None
                    except Exception as ex:
                        log(f"[BUNDLE-SHOPIFY] picture of {p['sku']} not read: {ex}")
            st["output"] = {"found": comps, "missing": missing,
                            "pictures": [prods[it["fi"]].get("image") for it in b["items"]]}
            if missing:
                raise RuntimeError("not in Shopify - create these perfumes on the website first: " + "; ".join(missing))

        ended = bool(b.get("active_until") and today_ae() > b["active_until"])
        price, compare = prices["uae_price"]
        variant = {"sku": b["sku"], "price": str(price), "compare_at_price": str(compare) if compare > price else None}
        brands = {(prods[it["fi"]].get("brand") or "").strip() for it in b["items"]}
        images = []
        for it in b["items"]:
            u = prods[it["fi"]].get("image")
            if u and u not in images:
                images.append(u)
        if not sid:
            with run.step("Check the bundle SKU is not in Shopify yet", input={"sku": b["sku"]}) as st:
                twin = item_edit._find_in_shopify(sc, b["sku"].upper(), None)
                st["output"] = {"found": list(twin[:2]) if twin else None}
                if twin:
                    raise RuntimeError(f"SKU {b['sku']} is already in Shopify (product {twin[0]}) - nothing created")
            desc = b.get("description") or ("<p>This bundle contains:</p><ul>" + "".join(
                f"<li>{int(it.get('qty') or 1)} x {escape(prods[it['fi']]['name'] or '')}</li>" for it in b["items"])
                + "</ul>")
            body_ = {"product": {"title": b["title"], "body_html": desc,
                                 "vendor": brands.pop() if len(brands) == 1 and "" not in brands else BUNDLE_VENDOR,
                                 "product_type": BUNDLE_PRODUCT_TYPE, "tags": BUNDLE_PRODUCT_TYPE,
                                 "status": "draft",          # shown only at the end, when everything is set
                                 "published": True,          # Online Store sales channel (hidden while Draft)
                                 "category": sc.SHOPIFY_CATEGORY, "variants": [variant],
                                 "images": [{"src": u} for u in images[:MAX_IMAGES]]}}
            with run.step("Create the product in Shopify (Draft)", input=body_) as st:
                r = sc.shopify_rest("POST", "products.json", body_)
                if r.status_code != 201:
                    st["output"] = {"status": r.status_code, "answer": r.text[:2000]}
                    raise RuntimeError(f"Shopify did not create the product ({r.status_code}): {r.text[:200]}")
                product = r.json().get("product") or {}
                sid, vid, created = str(product["id"]), product["variants"][0]["id"], True
                st["output"] = {"shopify_id": sid, "variant_id": vid, "images": len(product.get("images") or [])}
            with run.step("Save the Shopify ID in our database", input={"shopify_id": sid}) as st:
                st["output"] = {"rows_updated": _save_sid(bid, sid)}    # right away: never a 2nd product
        else:
            with run.step("Update the product in Shopify (title, description, SKU, UAE price)", input={"shopify_id": sid}) as st:
                r = sc.shopify_rest("GET", f"products/{sid}.json?fields=id,status,variants,images,published_at")
                if r.status_code == 404:
                    raise RuntimeError(f"product {sid} is no longer in Shopify (deleted there?)")
                if not r.ok:
                    raise RuntimeError(f"could not read product {sid} ({r.status_code}): {r.text[:150]}")
                vid = r.json()["product"]["variants"][0]["id"]
                was_draft = r.json()["product"].get("status") == "draft"
                # 2026-12-07 dev store test: the first bundle was Active but NOT on the Online Store (only Point of
                # Sale) and had no pictures -> Update puts it on the Online Store and adds pictures when it has none
                online = bool(r.json()["product"].get("published_at"))
                no_pics = not r.json()["product"].get("images")
                upd = {"product": {"id": int(sid), "title": b["title"], "variants": [dict(variant, id=vid)]}}
                if (b.get("description") or "").strip():     # SECTION 10: the bundle's description too
                    upd["product"]["body_html"] = b["description"]
                if no_pics and images:
                    upd["product"]["images"] = [{"src": u} for u in images[:MAX_IMAGES]]
                if ended:
                    upd["product"]["status"] = "draft"
                elif not online and BUNDLE_STATUS == "active":
                    upd["product"]["published"] = True       # Online Store sales channel
                r = sc.shopify_rest("PUT", f"products/{sid}.json", upd)
                st["output"] = {"status": r.status_code, "sent": upd}
                if not r.ok:
                    raise RuntimeError(f"product not updated ({r.status_code}): {r.text[:200]}")

        with run.step("Link the perfumes to the bundle (Shopify native bundle)", input={"perfumes": comps}) as st:
            st["output"] = _set_components(sc, sid, vid, comps)

        with run.step("Set the market prices + crossed-out prices",
                      input={c: [str(p), str(t)] for c, (p, t) in prices.items()}) as st:
            bad = item_edit._send_prices(sc, f"bundle-{bid}", vid, {c: p for c, (p, _) in prices.items()},
                                         {c: (t if t > p else None) for c, (p, t) in prices.items()})
            # 2026-12-07 dev store test: a market catalog the store does not have (dev store: no 'Asia Price', no
            # 'Qatar') is only a note - the other markets still get their price. Any other Shopify error = failed.
            no_cat = [e for e in bad if "not found in Shopify" in e]
            bad = [e for e in bad if e not in no_cat]
            st["output"] = {"errors": bad, "no_catalog": no_cat, "left_out": left_out}
            if bad:
                raise RuntimeError("prices not set: " + "; ".join(bad))
            left_out += [e.split(": ", 1)[1] for e in no_cat]

        notes = []
        # Update: a Draft bundle is shown too (e.g. an earlier Create stopped before this step), unless ended
        if (created or was_draft) and BUNDLE_STATUS == "active" and not ended:
            with run.step("Show it to customers (status Active)") as st:
                r = sc.shopify_rest("PUT", f"products/{sid}.json", {"product": {"id": int(sid), "status": "active",
                                                                                "published": True}})
                st["output"] = {"status": r.status_code}
                if not r.ok:
                    raise RuntimeError(f"made, but still Draft ({r.status_code}): {r.text[:150]}")
        if not ended and BUNDLE_STATUS == "active":
            with run.step("Check: on the Online Store (customers can find it)") as st:
                r = sc.shopify_rest("GET", f"products/{sid}.json?fields=id,status,published_at")
                p_ = r.json().get("product") or {} if r.ok else {}
                st["output"] = {"status": p_.get("status"), "published_at": p_.get("published_at")}
                if not p_.get("published_at"):
                    raise RuntimeError("it is in Shopify but NOT on the Online Store - in Shopify open the product, "
                                       "Sales channels, and tick Online Store")
        if ended:
            notes.append("Active until has passed, so it is Draft (hidden) in Shopify")
        if left_out:
            notes.append("No bundle price set for: " + "; ".join(left_out))
        if was_draft and not ended and BUNDLE_STATUS == "active":
            notes.append("It was Draft in Shopify - now Active (customers see it)")
        run.finish("success")
        log(f"[BUNDLE-SHOPIFY] #{bid} {b['sku']} -> Shopify product {sid}"
            + (f" | {' | '.join(notes)}" if notes else ""))
        return {"ok": True, "shopify_id": sid, "note": ". ".join(notes), "run_id": run.id}
    except Exception as ex:
        run.finish("failed", ex)
        log(f"[BUNDLE-SHOPIFY] #{bid}: " + (f"product {sid}, but a step failed - {ex}" if sid else f"NOT sent - {ex}"))
        return {"ok": False, "shopify_id": sid, "error": str(ex)[:300] + (f" (Shopify product {sid})" if sid else ""),
                "run_id": run.id}


@bundle_bp.post("/bundle/shopify")
def bundle_shopify():
    """'Create in website' / 'Update in website' on a bundle card (admins). Body {"id": 12}."""
    if not can("bundles.create"):   # 2026-12-19: own permission
        return jsonify({"ok": False, "error": "Your role does not allow this."}), 403
    try:
        bid = int((request.get_json(silent=True) or {}).get("id"))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "no bundle given"}), 400
    log(f"[BUNDLE-SHOPIFY] {g.get('user')} -> bundle #{bid} to Shopify")
    res = shopify_push(bid, g.get("user"))
    return jsonify(res), (200 if res["ok"] else 502)


# ============================================================ SECTION 10: description (2026-12-07)
# User: "add create description for bundle". 'Create description' button on each bundle card (admins). The
# description is made from the perfumes' notes in Item Master (top / middle / base), in the SAME format as the
# bundle descriptions loaded from Airtable:
#   <p>This bundle contains</p>
#   <h5><strong>1. perfume name</strong></h5><p><strong>Notes</strong><br>Top Notes - ...<br>Middle Notes - ...<br>Base Notes - ...</p>
#   <h5><strong>2. ...
# (quantity 2+ -> "1. 2 x perfume name"). No outside service is called, so it is instant. Saved in the bundle's
# description (sales.bundles / old table); a bundle already in Shopify gets it with 'Update in website'.
# A perfume without notes is listed by name only (the answer says which). No notes at all -> nothing saved.
NOTE_COLS = [("Top Notes", "top_notes"), ("Middle Notes", "middle_notes"), ("Base Notes", "base_notes")]


def make_description(cur, b):
    """-> (description HTML, [perfumes without notes])."""
    from html import escape
    items = b["items"] or []
    cur.execute(f"SELECT fi_record_id AS fi, product_name, {', '.join(c for _, c in NOTE_COLS)} "
                f"FROM item_master WHERE fi_record_id = ANY(%s)", ([it["fi"] for it in items],))
    have = {r["fi"]: r for r in cur.fetchall()}
    parts, no_notes = ["<p>This bundle contains</p>"], []
    for n, it in enumerate(items, 1):
        r = have.get(it["fi"]) or {}
        name = (r.get("product_name") or it.get("name") or it.get("sku") or "").strip()
        qty = int(it.get("qty") or 1)
        parts.append(f"<h5><strong>{n}. {f'{qty} x ' if qty > 1 else ''}{escape(name)}</strong></h5>")
        lines = [f"{label} - {escape(str(r[col]).strip())}" for label, col in NOTE_COLS
                 if str(r.get(col) or "").strip()]
        if lines:
            parts.append("<p><strong>Notes</strong><br>" + "<br>".join(lines) + "</p>")
        else:
            no_notes.append(name)
    return "".join(parts), no_notes


@bundle_bp.post("/bundle/description")
def bundle_description():
    """'Create description' on a bundle card (admins). Body {"id": 12} -> {"ok", "description", "note"}."""
    if not can("bundles.edit"):
        return jsonify({"ok": False, "error": "Your role does not allow this."}), 403
    try:
        bid = int((request.get_json(silent=True) or {}).get("id"))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "no bundle given"}), 400
    import audit
    conn = _hooks["connect"]()
    try:
        cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        b = _load_bundle(cur, bid)
        if not b:
            return jsonify({"ok": False, "error": "bundle not found (removed?)"}), 404
        desc, no_notes = make_description(cur, b)
        if len(no_notes) == len(b["items"] or []):
            return jsonify({"ok": False, "error": "none of its perfumes has notes in Item Master - add the notes "
                                                  "(top / middle / base) first"}), 400
        before = audit_view(conn, bid)
        cur.execute(f"UPDATE {'sales.bundles' if use_new(cur) else 'bundles'} SET description = %s, updated_by = %s, "
                    f"updated_at = now() WHERE id = %s", (desc, g.get("user"), bid))
        audit.write(cur, "bundles", bid, before, audit_view(conn, bid))
        conn.commit()
    except Exception as ex:
        conn.rollback()
        log(f"[BUNDLE] description #{bid}: ERROR {ex}")
        return jsonify({"ok": False, "error": str(ex)[:200]}), 500
    finally:
        conn.close()
    note = ("No notes in Item Master for: " + ", ".join(no_notes) + " (listed by name only)") if no_notes else ""
    log(f"[BUNDLE] {g.get('user')} created the description of #{bid} ({len(desc)} characters)"
        + (f" | {note}" if note else ""))
    return jsonify({"ok": True, "id": bid, "description": desc, "note": note})


# ============================================================ SECTION 11: typed prices (2026-12-07)
# User: "how to edit prices in bundle" -> "yes add price boxes like item master". The bundle's Edit (inside the card)
# gets Item Master's 5 market columns, each = price box over its crossed-out price box. The owner chose a NEW TABLE
# sales.bundle_prices (db_v2/002_bundle_prices.sql), one row per bundle per market:
#   * EMPTY box = AUTOMATIC (SECTION 9 market_prices: perfumes' market prices x qty minus the discount %; the
#     crossed-out price = the perfumes' total). The box shows that automatic value in grey.
#   * a TYPED price stays fixed (also when perfume prices or the discount change) until the box is emptied again.
# Used everywhere a bundle price is shown or sent: the card (marked "fixed"), Edit's live price, Shopify.
# Only with the new tables (sales.bundles); the old table `bundles` has no typed prices.
CHANNEL_OF = {"uae_price": "web_uae", "asia_price": "web_asia", "kuwait_price": "web_kuwait",
              "america_price": "web_america", "qatar_price": "web_qatar"}     # = newdb.MARKETS
PRICES_FILE = "003_bundle_prices.sql"        # production: 002 is 002_ounass_95.sql (test copy: 002_bundle_prices.sql)


def ensure_prices_table(conn):
    """Test database with the new tables: run db_v2 files not run yet (= 002_bundle_prices.sql) ONCE, with a lock so
    two website workers starting together cannot both run it. Never on the production database."""
    import newdb
    if newdb.db_name() == newdb.PRODUCTION_DB:
        return
    cur = conn.cursor()
    cur.execute("SELECT to_regclass('sales.bundles') IS NOT NULL, to_regclass('sales.bundle_prices') IS NOT NULL")
    has_sales, has_prices = cur.fetchone()
    if not has_sales or has_prices:
        return
    cur.execute("SELECT pg_advisory_xact_lock(2026120701)")
    report = {}
    newdb.apply_migrations(cur, report)
    conn.commit()
    log(f"[BUNDLE] database v2 files applied for typed bundle prices: {report.get('step1_new_files')}")


def typed_prices(cur, bids):
    """{bundle id: {price column: (price or None, crossed-out or None)}} - only what was typed."""
    cur.execute("SELECT to_regclass('sales.bundle_prices') IS NOT NULL AS ok")
    r = cur.fetchone()
    if not (r["ok"] if isinstance(r, dict) else r[0]) or not bids:
        return {}
    col_of = {v: k for k, v in CHANNEL_OF.items()}
    cur.execute("SELECT bundle_id, channel_code, price, compare_at_price FROM sales.bundle_prices "
                "WHERE bundle_id = ANY(%s)", (list(bids),))
    out = {}
    for row in cur.fetchall():
        bid, ch, p, c = (row["bundle_id"], row["channel_code"], row["price"], row["compare_at_price"]) \
            if isinstance(row, dict) else row
        if ch in col_of:
            out.setdefault(bid, {})[col_of[ch]] = (p, c)
    return out


def effective_prices(auto, typed):
    """auto = market_prices() {col: (price, total)}; typed = typed_prices()[bid].
    -> {col: (price, crossed-out or None, price typed?, crossed-out typed?)} - a market with no price is left out."""
    out = {}
    for col in CHANNEL_OF:
        a, (tp, tc) = auto.get(col), (typed or {}).get(col, (None, None))
        price = money(tp) if tp is not None else (a[0] if a else None)
        if price is None:
            continue
        cmp_ = money(tc) if tc is not None else (a[1] if a else None)
        out[col] = (price, cmp_, tp is not None, tc is not None)
    return out


def save_typed_prices(cur, bid, prices, user):
    """prices = {uae_price: "25", uae_comparison_price: "", ...} from Edit. Empty = automatic (row removed).
    BundleError when a box is not a number / not above 0."""
    rows = []
    for col, ch in CHANNEL_OF.items():
        vals = []
        for key in (col, col.replace("_price", "_comparison_price")):
            txt = str((prices or {}).get(key) or "").strip().replace(",", "")
            if not txt:
                vals.append(None)
                continue
            try:
                v = money(txt)
            except Exception:
                raise BundleError(f"{key.replace('_', ' ')}: '{txt}' is not a number")
            if v < 0 or (key == col and v == 0):
                raise BundleError(f"{key.replace('_', ' ')} must be above 0 (empty = automatic)")
            vals.append(v)
        rows.append((ch, vals[0], vals[1]))
    cur.execute("SELECT to_regclass('sales.bundle_prices') IS NOT NULL AS ok")
    if not cur.fetchone()["ok"]:
        if any(p is not None or c is not None for _, p, c in rows):
            raise BundleError(f"typed prices are not set up on this database yet (db_v2/{PRICES_FILE})")
        return
    for ch, p, c in rows:
        if p is None and c is None:
            cur.execute("DELETE FROM sales.bundle_prices WHERE bundle_id = %s AND channel_code = %s", (bid, ch))
        else:
            cur.execute("""INSERT INTO sales.bundle_prices (bundle_id, channel_code, price, compare_at_price, updated_by)
                           VALUES (%s, %s, %s, %s, %s)
                           ON CONFLICT (bundle_id, channel_code) DO UPDATE SET price = EXCLUDED.price,
                               compare_at_price = EXCLUDED.compare_at_price, updated_by = EXCLUDED.updated_by,
                               updated_at = now()""", (bid, ch, p, c, user))
