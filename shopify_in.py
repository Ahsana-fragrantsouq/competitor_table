"""
Website customers and orders straight from Shopify  (POST /shopify-in/webhook)        TEST SITE + PRODUCTION, 2026-12-22
=========================================================================================================
User (2026-12-22): "like this i want to directly connect customers (i think shopify and competitor system)" - like the
WhatsApp messages (whatsapp.py), without going through Airtable. What to bring (user chose): "Customers + their orders"
= every new website order finds or adds the customer (phone, then email) and adds the order with its products; changes
(paid, fulfilled, delivered, cancelled) update it; people who sign up without ordering come in too. Which store (user
chose): "Live store, read only" = the live fragrantsouq.com store sends its webhooks here; this page only RECEIVES and
never changes anything in any Shopify store.

The Airtable copy keeps running (/newdb-orders/run, newdb.py SECTION 3m) until production: an Airtable order with the same
Shopify order id is JOINED to the order made here (same as the WhatsApp cards). The Airtable copy then gives only its
Order # and fills empty payment mode / courier / tracking / ship by; amounts, statuses, customer and products stay as
Shopify sent them.

Set up once in the LIVE Shopify admin (Settings -> Notifications -> Webhooks), all with the same URL
https://competitor-table-test.onrender.com/shopify-in/webhook (test site) or
https://competitor-table.onrender.com/shopify-in/webhook (production), format JSON: Order creation, Order update, Order
cancellation, Order fulfillment, Fulfillment update, Customer creation, Customer update. The signing key shown under
that list goes in Render env SHOPIFY_WEBHOOK_SECRET of this site (the same key the combined codes app uses).

How things are saved:
  - customer: same Shopify customer id (crm.customer_identities, web_uae) -> same WhatsApp/phone number -> same email (only
    when exactly one customer has it) -> else a new customer (created_by 'shopify', acquired channel fragrantsouq.com).
    A saved customer's details are never written over: only empty ones are filled.
  - order: one per Shopify order id (sales.orders web_uae + external_order_id; Shopify's #number in shopify_order_no; our
    number N-... like the orders made on the website). The products are matched by SKU (Item Master, else Bundles).
    The full Shopify order is kept in raw -> 'shopify'. An older message that arrives late is ignored (updated_at).
  - an order or customer removed with the Remove button is not added again.

Where things are:
  SECTION 1  reading Shopify's order    -> statuses, amounts, products
  SECTION 2  customer                   -> save_customer()
  SECTION 3  order                      -> save_order(), save_fulfillment()
  SECTION 4  the webhook                -> POST /shopify-in/webhook (signature X-Shopify-Hmac-Sha256)
"""
import base64
import hashlib
import hmac
import json
import os
import re
from decimal import Decimal, InvalidOperation

import psycopg2.extras
from flask import Blueprint, jsonify, request

import audit
import order_to_shopify
from fulfillment import keep_status, keep_tracking

shopify_in_bp = Blueprint("shopify_in", __name__)
_hooks = {}
CHANNEL = "web_uae"                    # fragrantsouq.com (core.channels)
BY = "shopify"


def log(*a):
    """Print to the Render log (lines start with [SHOPIFY-IN])."""
    print(*a, flush=True)


# ============================================================ SECTION 1: reading Shopify's order
# Same meaning as the live Airtable sync (combined codes shopify_sync.py), in the new tables' words
PAYMENT = {"pending": "pending", "authorized": "pending", "partially_paid": "partially_paid", "paid": "paid",
           "partially_refunded": "partially_refunded", "refunded": "refunded", "voided": "voided", "expired": "voided"}


def money(v):
    try:
        return Decimal(str(v)).quantize(Decimal("0.01")) if v not in (None, "") else Decimal("0")
    except InvalidOperation:
        return Decimal("0")


def txt(v, most=300):
    v = str(v or "").replace("\x00", "").strip()
    return v[:most] or None


def fulfillment_status(o):
    """Cancelled -> cancelled; a shipment delivered -> delivered; fulfilled / shipped -> fulfilled; partly -> partial."""
    if o.get("cancelled_at"):
        return "cancelled"
    fs = [f for f in (o.get("fulfillments") or []) if (f.get("status") or "") not in ("cancelled", "error", "failure")]
    if any((f.get("shipment_status") or "").lower() == "delivered" for f in fs):
        return "delivered"
    st = (o.get("fulfillment_status") or "").lower()
    if st == "partial":
        return "partial"
    if st == "fulfilled" or any((f.get("status") or "") == "success" for f in fs):
        return "fulfilled"
    return "unfulfilled"


def order_lines(o):
    """Shopify line items -> (sku, title, qty, unit price, discount, tax, line total). A product taken out of the order
    later (current quantity 0) is left out, except on a cancelled order (it keeps what was ordered)."""
    rows = []
    for li in o.get("line_items") or []:
        qty = li.get("quantity") or 0
        if not o.get("cancelled_at") and li.get("current_quantity") is not None:
            qty = li["current_quantity"]
        if not qty or qty <= 0:
            continue
        price = money(li.get("price"))
        disc = sum((money(d.get("amount")) for d in li.get("discount_allocations") or []), Decimal("0"))
        tax = sum((money(t.get("price")) for t in li.get("tax_lines") or []), Decimal("0"))
        rows.append((txt(li.get("sku"), 100), txt(li.get("name") or li.get("title"), 500) or "(no name in Shopify)",
                     int(qty), price, disc, tax, price * qty - disc))
    return rows


def order_values(o):
    """The sales.orders columns Shopify gives."""
    fs = [f for f in (o.get("fulfillments") or []) if (f.get("status") or "") not in ("cancelled", "error", "failure")]
    fs.sort(key=lambda f: f.get("created_at") or "")
    tracked = [f for f in fs if f.get("tracking_number")]
    ship = fulfillment_status(o)
    shipping = (((o.get("total_shipping_price_set") or {}).get("shop_money") or {}).get("amount")
                or sum((money(s.get("price")) for s in o.get("shipping_lines") or []), Decimal("0")))
    return {
        "shopify_order_no": txt(o.get("name"), 50) or (f"#{o['order_number']}" if o.get("order_number") else None),
        "order_date": o.get("created_at") or o.get("processed_at"),
        "currency": (txt(o.get("currency"), 3) or "AED").upper(),
        "subtotal": money(o.get("subtotal_price")),
        "discount": money(o.get("total_discounts")),
        "shipping_charged": money(shipping),
        "tax": money(o.get("total_tax")),
        "total": money(o.get("total_price")),
        "payment_status": PAYMENT.get((o.get("financial_status") or "pending").lower(), "pending"),
        "payment_mode": txt(", ".join(o.get("payment_gateway_names") or []), 100),
        "fulfillment_status": ship,
        "ship_by": (fs[0].get("created_at") or "")[:10] or None if fs else None,       # same as the Airtable sync
        "fulfilled_at": fs[-1].get("created_at") if fs and ship in ("fulfilled", "delivered") else None,
        "courier": txt(tracked[-1].get("tracking_company"), 100) if tracked else None,
        "tracking_number": txt(tracked[-1].get("tracking_number"), 100) if tracked else None,
    }


# ============================================================ SECTION 2: customer
def removed_customer(cur, shop_id, phone, email):
    """A customer removed with the Remove button (Change history) is not added again by Shopify."""
    cur.execute("""SELECT 1 FROM ops.audit_log WHERE table_name = 'crm.customers' AND action = 'delete'
                      AND (old_values->>'phone_e164' = %s OR lower(old_values->>'email') = lower(%s)
                           OR old_values->>'shopify_id' = %s) LIMIT 1""", (phone or "", email or "", shop_id or ""))
    return bool(cur.fetchone())


def save_customer(cur, c, address=None, phones=(), email=None, removed_ok=False):
    """Shopify customer (from a customer message or an order) -> crm.customers id. Returns (id, 'new' / 'updated' /
    'same' / 'removed before' / 'nothing to save')."""
    from newdb import phone_e164                              # the same reading of numbers as the Airtable copy
    c = c or {}
    address = address or c.get("default_address") or {}
    shop_id = str(c["id"]) if c.get("id") else None
    phone = next((p for p in (phone_e164(x) for x in [c.get("phone")] + list(phones) if x) if p), None)
    email = txt(c.get("email") or email, 200)
    email = email.lower() if email and "@" in email else None
    name = txt(" ".join(x for x in (c.get("first_name"), c.get("last_name")) if x), 200) \
        or txt(address.get("name"), 200)
    if not (shop_id or phone or email):
        return None, "nothing to save"
    row = {"name": name, "email": email,
           "address_line": txt(", ".join(x for x in (address.get("address1"), address.get("address2")) if x), 500),
           "city": txt(address.get("city"), 100), "emirate_state": txt(address.get("province"), 100),
           "country_code": (address.get("country_code") or "").upper()[:2] or None}
    cur.execute("SELECT pg_advisory_xact_lock(hashtext('shopify-in customer'))")       # one customer save at a time
    cid = None
    if shop_id:
        cur.execute("SELECT customer_id FROM crm.customer_identities WHERE channel_code = %s AND external_id = %s",
                    (CHANNEL, shop_id))
        r = cur.fetchone()
        cid = r and r["customer_id"]
    if not cid and phone:
        # TEST SITE (2026-12-22, QA D6, user: "for this case no need of duplicate customer"): the second number counts too
        cur.execute("SELECT id FROM crm.customers WHERE phone_e164 = %s OR phone2_e164 = %s "
                    "ORDER BY (phone_e164 = %s) DESC, id LIMIT 1", (phone, phone, phone))
        r = cur.fetchone()
        cid = r and r["id"]
    if not cid and email:
        cur.execute("SELECT id FROM crm.customers WHERE lower(email::text) = %s LIMIT 2", (email,))
        r = cur.fetchall()
        cid = r[0]["id"] if len(r) == 1 else None
    if not cid:
        if not removed_ok and removed_customer(cur, shop_id, phone, email):
            return None, "removed before"
        cur.execute("""INSERT INTO crm.customers (name, phone_e164, email, address_line, city, emirate_state, country_code,
                                                  acquired_channel, created_by)
                       VALUES (%(name)s, %(phone)s, %(email)s, %(address_line)s, %(city)s, %(emirate_state)s,
                               %(country_code)s, %(ch)s, %(by)s) RETURNING id""",
                    {**row, "name": name or email or "Unknown (website)", "phone": phone, "ch": CHANNEL, "by": BY})
        cid, what = cur.fetchone()["id"], "new"
        audit.write(cur, "crm.customers", cid, None, {**row, "phone_e164": phone, "shopify_id": shop_id}, by=BY)
    else:
        cur.execute("""SELECT name, phone_e164, email::text AS email, address_line, city, emirate_state, country_code
                         FROM crm.customers WHERE id = %s FOR UPDATE""", (cid,))
        old = dict(cur.fetchone())
        new = {k: (old[k] if old[k] not in (None, "") else v) for k, v in row.items()}
        if (old["name"] or "").startswith("Unknown (") and name:              # name the WhatsApp bot did not know
            new["name"] = name
        new["phone_e164"] = old["phone_e164"]
        if not old["phone_e164"] and phone:
            cur.execute("SELECT 1 FROM crm.customers WHERE phone_e164 = %s OR phone2_e164 = %s", (phone, phone))
            if not cur.fetchone():                                            # not someone else's number
                new["phone_e164"] = phone
        changed = {k: v for k, v in new.items() if v != old[k]}
        what = "same"
        if changed:
            cur.execute("UPDATE crm.customers SET " + ", ".join(f"{k} = %({k})s" for k in changed) +
                        ", updated_at = now() WHERE id = %(id)s", {**changed, "id": cid})
            audit.write(cur, "crm.customers", cid, {k: old[k] for k in changed}, changed, by=BY)
            what = "updated"
    if shop_id:
        cur.execute("""INSERT INTO crm.customer_identities (customer_id, channel_code, external_id) VALUES (%s, %s, %s)
                       ON CONFLICT (channel_code, external_id) DO NOTHING""", (cid, CHANNEL, shop_id))
    return cid, what


# ============================================================ SECTION 3: order
def product_ids(cur, skus):
    """SKU -> (product id, bundle id): Item Master first, then Bundles."""
    skus = sorted({s for s in skus if s})
    found = {}
    if skus:
        cur.execute("""SELECT DISTINCT ON (upper(sku)) upper(sku) AS k, id FROM core.products
                        WHERE upper(sku) = ANY(%s) AND deleted_at IS NULL ORDER BY upper(sku), id""",
                    ([s.upper() for s in skus],))
        found = {r["k"]: (r["id"], None) for r in cur.fetchall()}
        rest = [s.upper() for s in skus if s.upper() not in found]
        if rest:
            cur.execute("SELECT DISTINCT ON (upper(sku)) upper(sku) AS k, id FROM sales.bundles WHERE upper(sku) = ANY(%s) "
                        "ORDER BY upper(sku), id", (rest,))
            found.update({r["k"]: (None, r["id"]) for r in cur.fetchall()})
    return found


SAVED = ["order_number", "customer_id", "shopify_order_no", "order_date", "currency", "subtotal", "discount",
         "shipping_charged", "tax", "total", "payment_status", "payment_mode", "fulfillment_status", "ship_by",
         "fulfilled_at", "courier", "tracking_number"]


def save_order(cur, o):
    """Shopify order (orders/create, updated, cancelled, fulfilled) -> sales.orders + sales.order_lines.
    Returns (order id, 'new' / 'updated' / 'older message, not used' / 'removed before')."""
    from crm_new import customer_totals, next_order_number
    ext = str(o["id"])
    cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", ("shopify-in order " + ext,))
    cur.execute("SELECT id, raw, " + ", ".join(SAVED) + """ FROM sales.orders
                    WHERE channel_code = %s AND external_order_id = %s FOR UPDATE""", (CHANNEL, ext))
    old = cur.fetchone()
    key = str(o.get("source_identifier") or "")
    if old is None and order_to_shopify.KEY.fullmatch(key):
        # PRODUCTION (2027-01-01, order_to_shopify.py): made with "Also create in Shopify" and perhaps being saved right now:
        # wait for that, then look again, so the order is never in the list twice
        order_to_shopify.lock(cur, key)
        cur.execute("SELECT id, raw, " + ", ".join(SAVED) + """ FROM sales.orders
                        WHERE channel_code = %s AND external_order_id = %s FOR UPDATE""", (CHANNEL, ext))
        old = cur.fetchone()
    if old is None:
        cur.execute("""SELECT 1 FROM ops.audit_log WHERE table_name = 'sales.orders' AND action = 'delete'
                          AND old_values->>'external_order_id' = %s LIMIT 1""", (ext,))
        if cur.fetchone():
            return None, "removed before"
    seen = ((old or {}).get("raw") or {}).get("shopify") or {}
    if seen.get("updated_at") and o.get("updated_at") and o["updated_at"] < seen["updated_at"]:
        return old["id"], "older message, not used"                 # Shopify sent an older change after a newer one
    ship = o.get("shipping_address") or {}
    bill = o.get("billing_address") or {}
    cid, _ = save_customer(cur, o.get("customer"), ship or bill,
                           phones=[o.get("phone"), ship.get("phone"), bill.get("phone"), (o.get("customer") or {}).get("phone")],
                           email=o.get("email") or o.get("contact_email"), removed_ok=True)   # has an order -> comes back
    v = order_values(o)
    raw = psycopg2.extras.Json({"shopify": o}, dumps=lambda x: json.dumps(x, default=str))
    if old is None:
        v.update(order_number=next_order_number(cur), customer_id=cid)
        cur.execute("""INSERT INTO sales.orders (channel_code, external_order_id, order_number, shopify_order_no, customer_id,
                                                 order_date, currency, subtotal, discount, shipping_charged, tax, total,
                                                 payment_status, payment_mode, fulfillment_status, ship_by, fulfilled_at,
                                                 courier, tracking_number, raw)
                       VALUES (%(ch)s, %(ext)s, %(order_number)s, %(shopify_order_no)s, %(customer_id)s, %(order_date)s,
                               %(currency)s, %(subtotal)s, %(discount)s, %(shipping_charged)s, %(tax)s, %(total)s,
                               %(payment_status)s, %(payment_mode)s, %(fulfillment_status)s, %(ship_by)s, %(fulfilled_at)s,
                               %(courier)s, %(tracking_number)s, %(raw)s) RETURNING id""",
                    {**v, "ch": CHANNEL, "ext": ext, "raw": raw})
        oid, what = cur.fetchone()["id"], "new"
    else:
        oid, what = old["id"], "updated"
        v["customer_id"] = old["customer_id"] or cid
        for k in ("payment_mode", "ship_by", "fulfilled_at", "courier", "tracking_number"):   # Shopify has none -> keep
            v[k] = v[k] or old[k]
        # TEST SITE (2026-12-22, QA D4, user: "yes fix all four"): Shopify tells "delivered" only in a fulfillment message;
        # a later order message (refund, edit, tag) says just "fulfilled". Delivered stays delivered then
        # (cancelled or partly fulfilled still change it).
        if old["fulfillment_status"] == "delivered" and v["fulfillment_status"] == "fulfilled":
            v["fulfillment_status"] = "delivered"
        # 2026-12-31 (from test): marked as fulfilled on our Orders page -> Shopify's "unfulfilled" does not undo it
        v["fulfillment_status"] = keep_status(old["fulfillment_status"], v["fulfillment_status"],
                                              (old["raw"] or {}).get("shipments"), (old["raw"] or {}).get("cancelled_here"))
        v["tracking_number"] = keep_tracking(old["tracking_number"], v["tracking_number"], (old["raw"] or {}).get("shipments"))
        cur.execute("UPDATE sales.orders SET " + ", ".join(f"{k} = %({k})s" for k in v) +
                    ", raw = COALESCE(raw, '{}'::jsonb) || %(raw)s, updated_at = now() WHERE id = %(id)s RETURNING "
                    + ", ".join(SAVED), {**v, "raw": raw, "id": oid})
        now = cur.fetchone()
    lines = order_lines(o)
    ids = product_ids(cur, [x[0] for x in lines])
    cur.execute("DELETE FROM sales.order_lines WHERE order_id = %s", (oid,))
    if lines:
        psycopg2.extras.execute_values(cur, """INSERT INTO sales.order_lines (order_id, product_id, bundle_id, sku, title, qty,
                                                   unit_price, discount, tax, line_total) VALUES %s""",
                                       [(oid,) + ids.get((x[0] or "").upper(), (None, None)) + x for x in lines])
    for c in {cid, old and old["customer_id"]} - {None}:
        customer_totals(cur, c)
    products = "; ".join(f"{x[2]} x {x[0] or x[1]} at {x[3]}" for x in lines)
    if old is None:
        audit.write(cur, "sales.orders", oid, None, {**v, "external_order_id": ext, "products": products}, by=BY)
    else:
        audit.write(cur, "sales.orders", oid, {k: old[k] for k in SAVED}, {k: now[k] for k in SAVED}, by=BY)
    return oid, what


def save_fulfillment(cur, f):
    """fulfillments/create or /update: tracking and 'delivered' on an order saved before (Shopify sends delivered only
    this way). An order not saved yet waits for its order message."""
    if not f.get("order_id") or (f.get("status") or "") in ("cancelled", "error", "failure"):
        return None, "not used"
    cur.execute("""SELECT id, fulfillment_status, courier, tracking_number, ship_by, fulfilled_at,
                          raw->'shipments' AS shipments FROM sales.orders
                    WHERE channel_code = %s AND external_order_id = %s FOR UPDATE""", (CHANNEL, str(f["order_id"])))
    old = cur.fetchone()
    if not old:
        return None, "order not saved yet"
    old = dict(old)
    shipped_here = old.pop("shipments")
    if any(s.get("cancelled") and f"gid://shopify/Fulfillment/{f.get('id')}" in (s.get("shopify_ids") or []) for s in shipped_here or []):
        return old["id"], "cancelled here, not used"               # a late message about a shipment undone on our page
    new = dict(old)
    if (f.get("shipment_status") or "").lower() == "delivered" and old["fulfillment_status"] != "cancelled":
        new["fulfillment_status"] = "delivered"
    elif f.get("status") == "success" and old["fulfillment_status"] == "unfulfilled":
        new["fulfillment_status"] = "fulfilled"
    if f.get("tracking_number"):
        new["courier"] = txt(f.get("tracking_company"), 100) or old["courier"]
        new["tracking_number"] = keep_tracking(old["tracking_number"], txt(f.get("tracking_number"), 100), shipped_here)
    new["ship_by"] = old["ship_by"] or ((f.get("created_at") or "")[:10] or None)
    if new["fulfillment_status"] in ("fulfilled", "delivered") and not old["fulfilled_at"]:
        new["fulfilled_at"] = f.get("created_at")
    changed = {k: v for k, v in new.items() if k != "id" and str(v) != str(old[k])}
    if not changed:
        return old["id"], "same"
    cur.execute("UPDATE sales.orders SET " + ", ".join(f"{k} = %({k})s" for k in changed) +
                ", updated_at = now() WHERE id = %(id)s", {**changed, "id": old["id"]})
    audit.write(cur, "sales.orders", old["id"], {k: old[k] for k in changed}, changed, by=BY)
    return old["id"], "updated"


# ============================================================ SECTION 4: the webhook
TOPICS = {"orders/create": "order", "orders/updated": "order", "orders/cancelled": "order", "orders/fulfilled": "order",
          "orders/paid": "order", "orders/partially_fulfilled": "order",
          "fulfillments/create": "fulfillment", "fulfillments/update": "fulfillment",
          "customers/create": "customer", "customers/update": "customer"}


def signed(body):
    """Shopify signs every message with the store's webhook key: a message without the right signature is refused."""
    key = os.environ.get("SHOPIFY_WEBHOOK_SECRET", "")
    given = request.headers.get("X-Shopify-Hmac-Sha256") or ""
    if not key or not given:
        return False
    want = base64.b64encode(hmac.new(key.encode(), body, hashlib.sha256).digest()).decode()
    return hmac.compare_digest(want, given)


@shopify_in_bp.post("/shopify-in/webhook")
def shopify_webhook():
    body = request.get_data(cache=True)
    topic = (request.headers.get("X-Shopify-Topic") or "").strip().lower()
    if not signed(body):
        log(f"[SHOPIFY-IN] {topic or 'no topic'}: wrong or missing signature - not saved")
        return jsonify({"ok": False, "error": "Wrong or missing signature"}), 401
    kind = TOPICS.get(topic)
    try:
        data = json.loads(body or b"{}")
    except ValueError:
        data = None
    if not kind or not isinstance(data, dict) or not data.get("id"):
        log(f"[SHOPIFY-IN] {topic}: not used")
        return jsonify({"ok": True, "result": "not used"})           # 200, so Shopify does not send it again
    conn = _hooks["connect"]()
    try:
        cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        if kind == "order":
            rid, what = save_order(cur, data)
        elif kind == "fulfillment":
            rid, what = save_fulfillment(cur, data)
        else:
            rid, what = save_customer(cur, data)
        conn.commit()
        label = data.get("name") or data.get("id")
        log(f"[SHOPIFY-IN] {topic} {label}: {kind} {rid} {what}")
        return jsonify({"ok": True, "id": rid, "result": what})
    except Exception as e:
        conn.rollback()
        log(f"[SHOPIFY-IN] {topic} {data.get('name') or data.get('id')}: NOT SAVED - {type(e).__name__}: {e}")
        return jsonify({"ok": False, "error": "not saved"}), 500     # Shopify tries again later
    finally:
        conn.close()


def init(connect):
    """app.py gives the database connection."""
    _hooks["connect"] = connect
