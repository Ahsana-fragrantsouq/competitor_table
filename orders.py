"""
CRM -> Orders  (/orders)                               TEST SITE 2026-12-15, PRODUCTION 2026-12-18
=====================================================================================================
User (2026-12-11): "1) orders - order number, orderid, channel Order id, shopify order no, orderline items, customer,
order date, shipping date, order packing slip, payment status, shipping status, payment reference, sales channel";
(2026-12-15): "build the orders page".

Shows the orders copied from Airtable by /newdb-orders/run (newdb.py SECTION 3m). Design tables: sales.orders,
sales.order_lines, sales.payments (payment reference), crm.customers. Newest order first, search + 3 filters.
Packing slip: taken off the page 2026-12-15 (user: "remove packing slip from orders"); the files are deleted too
(newdb.py delete_packing_slips).
Changed here: the payment reference (Airtable has none filled in, so it is typed here) and, 2026-12-29, the shipping
status with the button "Mark as fulfilled" (carrier + tracking number, fulfillment.py); 2026-12-30: Cancel order
(order_cancel.py).
Copying from Airtable again keeps the payment references typed here.

PRODUCTION (2026-12-18, user: "now move the whole crm to live step by step like we do in test 1)orders
2)customer 3) whatsapp messages"): the CRM comes in 3 steps. A link to a page of a later step (customer name ->
Customers page, "+ Create new order", Remove) is only shown when that page is installed (has_page()), so every step
works on its own and the later steps only add their files.

PRODUCTION (2026-12-31, user: "yes prepare the first four for live without notify customer"): Mark as fulfilled, Cancel
order, shipping status colours + shipping mode and Settings -> Orders come from the test site. 2027-01-01: Notify customer too.

Who: permission orders.view = see the page, orders.edit = type a payment reference / Mark as fulfilled, orders.create = Create new order,
orders.delete = Remove (Settings -> Role management; 2026-12-19, user: "seperate options for create ,edit ,delete").

Where things are:
  SECTION 1  words          -> the names shown for each status
  SECTION 2  read orders    -> find_orders() (search, filters, lines, payment reference)
  SECTION 3  page           -> ORDERS_HTML, GET /orders
  SECTION 4  save           -> POST /orders/payment-reference
"""

import re
from datetime import datetime, timedelta
from urllib.parse import urlencode

import psycopg2.extras
from flask import Blueprint, current_app, g, jsonify, render_template_string, request

import fulfillment
import order_cancel
import order_notify
import order_settings
import shopify_create
from auth import can

orders_bp = Blueprint("orders", __name__)
_hooks = {}
PER_PAGE = 50


def log(*a):
    """Print to the Render log (lines start with [ORDERS])."""
    print(*a, flush=True)


# ============================================================ SECTION 1: words
# CRM menu (competitors_page.py NAV_HTML): (key, link, text)
CRM_OPTIONS = [("crm-orders", "/orders", "Orders"), ("crm-customers", "/customers", "Customers"),
               ("crm-whatsapp", "/whatsapp", "WhatsApp messages")]

# page name (Blueprint) of each CRM menu line: a line is shown only when its page is installed (see has_page)
CRM_PAGES = {"crm-orders": "orders", "crm-customers": "customers", "crm-whatsapp": "whatsapp"}


def has_page(name):
    """True when the Blueprint 'name' (orders / customers / whatsapp / crm_new) is installed in this website."""
    try:
        return name in current_app.blueprints
    except RuntimeError:                                     # outside a web request
        return False


def crm_menu():
    """CRM menu lines of the pages that are installed (competitors_page.render_nav)."""
    return [o for o in CRM_OPTIONS if has_page(CRM_PAGES[o[0]])]


# value in the database -> (word on the page, colour)
PAYMENT = {"pending": ("Pending", "gold"), "paid": ("Paid", "green"), "partially_paid": ("Partially paid", "gold"),
           "refunded": ("Refunded", "red"), "partially_refunded": ("Partially refunded", "red"),
           "voided": ("Cancelled / failed", "red")}
# PRODUCTION 2026-12-31, from the test site (2026-12-29, user: "in orders add add shipping status (new,shipped etc different status with different colours)
# near order number and shipping mode near payment status (standard or expedited)"): every status has its own colour
SHIPPING = {"unfulfilled": ("New", "gold"), "partial": ("Partly shipped", "orange"), "fulfilled": ("Shipped", "blue"),
            "delivered": ("Delivered", "green"), "returned": ("Returned", "purple"), "cancelled": ("Cancelled", "red")}


def shipping_mode(name):
    """Shipping method the customer chose, as Shopify / Amazon call it -> (word, colour). "Expedited Shipping" ->
    Expedited, "Standard Shipping" -> Standard; any other name (Europe Shipping ...) is shown as it is. None = not known
    raw 'ship_method' = read once from the live store for website orders that came through Airtable (2026-12-29).
    (orders copied from Airtable and orders made by hand have none): nothing is shown."""
    name = " ".join(str(name or "").split())
    if not name:
        return None
    low = name.lower()
    if "expedited" in low or "express" in low:
        return "Expedited", "teal"
    if "standard" in low:
        return "Standard", ""
    return re.sub(r"(?<=[a-z])(?=[A-Z])", " ", name)[:60], ""            # Amazon: NextDay -> Next Day


# ============================================================ SECTION 2: read orders
def orders_ready(cur):
    """True when the orders table has the two extra columns (db_v2/004_order_extras on production, 003 on the
    test copy; added by /newdb-orders/run)."""
    cur.execute("""SELECT count(*) AS n FROM information_schema.columns
                   WHERE table_schema = 'sales' AND table_name = 'orders'
                     AND column_name IN ('shopify_order_no', 'packing_slip_url')""")
    return cur.fetchone()["n"] == 2


def like(q):
    """Text for ILIKE: found anywhere; % and _ typed by the user are normal characters."""
    return "%" + re.sub(r"([\\%_])", r"\\\1", q) + "%"


def where_sql(q, channel, payment, shipping):
    """(WHERE ..., values) for the search box and the 3 filters."""
    where, params = [], []
    q = q.lstrip("#").strip()
    if q:
        parts = ["o.order_number ILIKE %s", "o.external_order_id ILIKE %s", "o.shopify_order_no ILIKE %s",
                 "c.name ILIKE %s", "c.email::text ILIKE %s",
                 "o.tracking_number ILIKE %s",             # QA FIX D5 (2026-12-30, user: "fix d4,d5")
                 """EXISTS (SELECT 1 FROM sales.order_lines l WHERE l.order_id = o.id
                                       AND (l.sku ILIKE %s OR l.title ILIKE %s))""",
                 "EXISTS (SELECT 1 FROM sales.payments p WHERE p.order_id = o.id AND p.reference ILIKE %s)"]
        params += [like(q)] * 9
        digits = re.sub(r"\D", "", q).lstrip("0")            # 050 123 4567 finds +971501234567
        if len(digits) >= 6 and re.match(r"^[\d\s()+-]+$", q):
            parts.append("c.phone_e164 LIKE %s")
            params.append("%" + digits)
        where.append("(" + " OR ".join(parts) + ")")
    for col, v in (("o.channel_code", channel), ("o.payment_status", payment), ("o.fulfillment_status", shipping)):
        if v:
            where.append(col + " = %s")
            params.append(v)
    return ("WHERE " + " AND ".join(where)) if where else "", params


def find_orders(cur, q="", channel="", payment="", shipping="", page=1):
    """(orders of this page with their lines, how many orders were found, page number really shown)"""
    w, params = where_sql(q, channel, payment, shipping)
    cur.execute(f"SELECT count(*) AS n FROM sales.orders o LEFT JOIN crm.customers c ON c.id = o.customer_id {w}", params)
    total = cur.fetchone()["n"]
    page = min(page, max(1, -(-total // PER_PAGE)))
    cur.execute(f"""
        SELECT o.id, o.channel_code, o.raw->'cancelled_here' AS cancelled_here, o.customer_id, o.order_number, o.external_order_id, o.shopify_order_no, o.currency, o.total, o.payment_status,
               o.fulfillment_status, o.ship_by, o.courier, o.tracking_number, o.raw->'shipments' AS shipments, ch.name AS channel,
               COALESCE(o.raw->'shopify'->'shipping_lines'->0->>'title',
                        o.raw->'amazon'->>'ShipmentServiceLevelCategory',
                        o.raw->>'ship_method') AS ship_method,
               (o.order_date AT TIME ZONE 'Asia/Dubai')::date AS order_day,
               c.name AS customer, c.phone_e164 AS phone,
               o.raw->'order'->>'Payment Status' AS airtable_payment,
               o.raw->'order'->'Product Name (from Item SKU)' AS airtable_products,
               (SELECT p.reference FROM sales.payments p WHERE p.order_id = o.id
                 ORDER BY (p.reference IS NULL), p.id DESC LIMIT 1) AS payment_reference
          FROM sales.orders o
          JOIN core.channels ch ON ch.code = o.channel_code
          LEFT JOIN crm.customers c ON c.id = o.customer_id
          {w} ORDER BY o.order_date DESC, o.id DESC LIMIT %s OFFSET %s""",
                params + [PER_PAGE, (page - 1) * PER_PAGE])
    rows = [dict(r) for r in cur.fetchall()]
    lines = {}
    if rows:
        cur.execute("""SELECT id, order_id, sku, title, qty, unit_price, line_total FROM sales.order_lines
                       WHERE order_id = ANY(%s) ORDER BY id""", ([r["id"] for r in rows],))
        for ln in cur.fetchall():
            lines.setdefault(ln["order_id"], []).append(ln)
    known = order_settings.carriers(cur)                     # tracking links (Settings -> Orders, 2026-12-30)
    for r in rows:
        r["lines"] = lines.get(r["id"], [])
        for ln, left in zip(r["lines"], fulfillment.remaining(r["lines"], r["shipments"])):
            ln["left"] = left                                # pieces still to send (Mark as fulfilled)
        for s in r["shipments"] or []:
            s["day"] = datetime.strptime(s["at"][:19], "%Y-%m-%dT%H:%M:%S") + timedelta(hours=4)      # UTC -> Dubai
            s["day"] = s["day"].strftime("%d %b %Y")
            s["track"] = [(t, order_settings.track_url(known, s["carrier"], t)) for t in s["tracking"] or []]
        urls = dict(x for s in fulfillment.active(r["shipments"]) for x in s["track"])     # each shipment has its own carrier
        r["track"] = [(t, urls[t] if t in urls else order_settings.track_url(known, r["courier"], t))
                      for t in (r["tracking_number"] or "").split(", ") if t]
        names = r["airtable_products"]                       # old orders: a product on the order itself, no lines
        r["airtable_products"] = [n for n in names if isinstance(n, str)] if isinstance(names, list) else []
        r["pieces"] = sum(ln["qty"] for ln in r["lines"])
        r["pay_word"], r["pay_colour"] = PAYMENT[r["payment_status"]]
        # Cancelled and Failed are both saved as 'voided' -> show the word Airtable had
        if r["payment_status"] == "voided" and r["airtable_payment"]:
            r["pay_word"] = r["airtable_payment"]
        r["ship_word"], r["ship_colour"] = SHIPPING[r["fulfillment_status"]]
        r["ship_mode"] = shipping_mode(r["ship_method"])
    return rows, total, page


# ============================================================ SECTION 3: page
# the look of all CRM pages (customers.py uses it too)
CRM_CSS = """
 :root{--bg:#1c1b19;--card:#252420;--line:#3a3833;--text:#f2efe9;--muted:#a9a397;--gold:#d8b76e;
       --green:#8cc58c;--red:#e0806c;--blue:#8fb8de;
       --orange:#e8a05c;--purple:#bda2e6;--teal:#6fd0c0}
 *{box-sizing:border-box}
 body{margin:0;background:var(--bg);color:var(--text);font-family:Roboto,-apple-system,Segoe UI,Arial,sans-serif}
 .page{max-width:none;margin:0 auto;padding:22px 18px 40px}   /* FULL WIDTH (2026-12-18, user: "i want to change the whole competitor system's with as full size"): no 920px limit */
 h1{font-size:26px;margin:4px 0 18px} h2{font-size:20px;margin:24px 0 12px}
 .topbar{display:flex;justify-content:space-between;align-items:baseline;gap:12px;flex-wrap:wrap}
 .who{color:var(--muted);font-size:14px} .who b{color:var(--text)} .who a{color:var(--gold)}
 .bar{display:flex;gap:8px;margin:14px 0 6px;flex-wrap:wrap}
 .bar input,.bar select{min-width:0;background:var(--card);color:var(--text);border:1px solid var(--line);
            border-radius:12px;padding:13px 14px;font-size:16px}
 .bar input{flex:1 1 100%} .bar select{flex:1 1 170px}
 .bar button{background:#f2d675;color:#1c1b19;border:0;border-radius:12px;padding:0 22px;font-size:16px;
            font-weight:600;cursor:pointer;min-height:48px}
 .info{color:var(--muted);font-size:14px;margin:10px 2px 14px} .info b{color:var(--text)} .info a{color:var(--gold)}
 .card{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:16px 18px;margin-bottom:12px}
 .titlerow{display:flex;justify-content:space-between;align-items:flex-start;gap:8px 16px;flex-wrap:wrap}
 .title{font-size:18px;font-weight:600;line-height:1.35;min-width:0;overflow-wrap:anywhere}
 .title a{color:var(--text)}
 .total{font-size:18px;font-weight:600;white-space:nowrap}
 .cust{color:var(--muted);font-size:14px;margin-top:3px;overflow-wrap:anywhere}
 .cust a{color:var(--gold)} .titlerow+.facts{margin-top:12px}
 .tags{display:flex;gap:8px;flex-wrap:wrap;margin:10px 0 12px}
 .tag{font-size:13px;font-weight:600;border-radius:999px;padding:4px 12px;border:1px solid;color:var(--muted)}
 .tag.gold{color:var(--gold)} .tag.green{color:var(--green)} .tag.red{color:var(--red)} .tag.blue{color:var(--blue)}
 .tag.orange{color:var(--orange)} .tag.purple{color:var(--purple)} .tag.teal{color:var(--teal)}
 .title .tag{display:inline-block;margin-left:8px;vertical-align:2px;white-space:nowrap}
 .facts{display:grid;grid-template-columns:repeat(auto-fill,minmax(190px,1fr));gap:10px 18px;margin:0}
 .facts dt{color:var(--muted);font-size:13px} .facts dd{margin:2px 0 0;font-size:15px;overflow-wrap:anywhere}
 .facts a{color:var(--gold)}
 .ref{display:flex;gap:6px} .ref input{min-width:0;flex:1;background:var(--bg);color:var(--text);
      border:1px solid var(--line);border-radius:8px;padding:7px 9px;font-size:15px}
 .ref button{background:none;color:var(--text);border:1px solid var(--line);border-radius:8px;padding:0 12px;cursor:pointer}
 .said{font-size:13px;color:var(--muted)} .said.bad{color:var(--red)}
 details.items{margin-top:12px;border-top:1px solid var(--line);padding-top:10px}
 details.items summary{cursor:pointer;color:var(--gold);font-size:15px}
 .scroll{overflow-x:auto} table{width:100%;border-collapse:collapse;margin-top:8px;font-size:15px}
 th{color:var(--muted);font-size:13px;font-weight:400;text-align:left} th,td{padding:7px 12px 7px 0;vertical-align:top}
 tr+tr td{border-top:1px solid var(--line)} .num{text-align:right;white-space:nowrap}
 .empty{background:var(--card);border:1px dashed var(--line);border-radius:16px;padding:28px 20px;text-align:center;color:var(--muted)}
 .pager{display:flex;justify-content:space-between;align-items:center;margin-top:16px;color:var(--muted)}
 .pbtn{background:#f2d675;color:#1c1b19;text-decoration:none;border-radius:12px;padding:12px 18px;font-weight:600}
 .pbtn.off{visibility:hidden}
 .remove{background:none;border:1px solid var(--line);border-radius:8px;color:var(--red);font-size:14px;padding:6px 14px;cursor:pointer}
 .remove:hover{border-color:var(--red)}
 .foot{position:relative} .foot>.btns{position:absolute;right:0;top:8px;display:flex;gap:8px}
 .cancelorder{background:none;border:1px solid var(--line);border-radius:8px;color:var(--gold);font-size:14px;padding:6px 14px;cursor:pointer}
 .cancelorder:hover{border-color:var(--gold)} .foot summary{min-height:28px;padding-top:4px}
 .foot>p.cust{min-height:36px;margin:12px 210px 0 0;padding-top:4px}
 /* 2026-12-17, user (screenshot): "move to marked area" = Create new button on the right, above the first card */
 .inforow{display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap} .info a.pbtn{color:#1c1b19}
"""

# 2026-12-17, user: "in orders remove email id and add heading for sales channel" (searching by email still works)
ORDERS_HTML = """<!doctype html><html><head><title>Orders - CRM</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>{{ crm_css|safe }} {{ nav_css|safe }}</style></head><body><div class="page">
<div class="topbar"><h1>Orders</h1>
  {% if g.user %}<span class="who">Logged in as <b>{{ g.user }}</b> · <a href="/logout">Log out</a></span>{% endif %}</div>
{{ nav_html|safe }}
""" + fulfillment.TRACK_MACRO + """
{% macro filter(name, label, all, options, chosen) %}
  <select name="{{ name }}" aria-label="{{ label }}" onchange="this.form.submit()"><option value="">{{ all }}</option>
  {% for k, v in options %}<option value="{{ k }}"{{ ' selected' if k == chosen }}>{{ v }}</option>{% endfor %}</select>
{% endmacro %}
{% if not ready %}
<div class="empty"><b>The orders are not copied from Airtable yet.</b><br>
  They appear here after <code>/newdb-orders/run</code> has finished.</div>
{% else %}
<form class="bar" method="get" action="/orders">
  <input name="q" value="{{ q }}" aria-label="Search orders"
         placeholder="Search order no, channel order id, customer, phone, email, SKU, product, tracking number, payment reference">
  {{ filter('channel', 'Sales channel', 'All sales channels', channels, channel) }}
  {{ filter('payment', 'Payment status', 'All payment statuses', payments, payment) }}
  {{ filter('shipping', 'Shipping status', 'All shipping statuses', shippings, shipping) }}
  <button type="submit">Go</button>
</form>
<div class="info inforow"><span><b>{{ '{:,}'.format(total) }}</b> order{{ '' if total == 1 else 's' }}, newest first.
  {% if q or channel or payment or shipping %}<a href="/orders">Show all</a>{% endif %}</span>
  {% if can('orders.create') and has_page('crm_new') %}<a class="pbtn" href="/orders/new">+ Create new order</a>{% endif %}</div>

{% for o in rows %}
<div class="card">
  <div class="titlerow">
    <div><div class="title">Order {{ o.order_number or '(no number)' }}
        <span class="tag {{ o.ship_colour }}">{{ o.ship_word }}</span></div>
      <div class="cust">{% if o.customer_id %}{% if has_page('customers') and can('customers.view') %}<a href="/customers/{{ o.customer_id }}">{{ o.customer or '(no name)' }}</a>{% else %}{{ o.customer or '(no name)' }}{% endif %}{% if o.phone %} · {{ o.phone }}{% endif %}{% else %}No customer{% endif %}</div></div>
    <div class="total">{{ '{:,.2f}'.format(o.total) }} {{ o.currency }}</div>
  </div>
  <div class="tags"><span class="tag">Sales channel: {{ o.channel }}</span>
    <span class="tag {{ o.pay_colour }}">Payment: {{ o.pay_word }}</span>
    {% if o.ship_mode %}<span class="tag {{ o.ship_mode[1] }}">Shipping mode: {{ o.ship_mode[0] }}</span>{% endif %}</div>
  <dl class="facts">
    <div><dt>Order date</dt><dd>{{ o.order_day.strftime('%d %b %Y') }}</dd></div>
    <div><dt>Shipping date (ship by)</dt><dd>{{ o.ship_by.strftime('%d %b %Y') if o.ship_by else '-' }}</dd></div>
    <div><dt>Order ID</dt><dd>{{ o.id }}</dd></div>
    <div><dt>Channel order ID</dt><dd>{{ o.external_order_id or '-' }}</dd></div>
    <div><dt>Shopify order no</dt><dd>{{ o.shopify_order_no or '-' }}</dd></div>
    <div><dt>Shipping carrier</dt><dd>{{ o.courier or '-' }}</dd></div>
    <div><dt>Tracking number</dt><dd>{% if o.track %}{{ track_links(o.track) }}{% else %}-{% endif %}</dd></div>
    <div><dt>Payment reference</dt><dd>
      {% if can('orders.edit') %}<form class="ref" data-id="{{ o.id }}"><input name="reference" maxlength="200" autocomplete="off"
        aria-label="Payment reference of order {{ o.order_number or o.id }}" value="{{ o.payment_reference or '' }}"><button type="submit">Save</button></form>
        <div class="said" role="status"></div>
      {% else %}{{ o.payment_reference or '-' }}{% endif %}</dd></div>
  </dl>
  """ + fulfillment.FORM_HTML + """
  {% if o.cancelled_here %}<p class="cust" style="margin-top:12px">Cancelled here by {{ o.cancelled_here.by }}{% if o.cancelled_here.shopify %} - Shopify: {{ o.cancelled_here.shopify }}{% endif %}</p>{% endif %}
  <div class="foot"><div class="btns">""" + order_cancel.BUTTON_HTML + """
  {% if can('orders.delete') and has_page('crm_new') %}<button type="button" class="remove" data-id="{{ o.id }}" data-name="{{ o.order_number or '(no number)' }}"
    data-total="{{ '{:,.2f}'.format(o.total) }} {{ o.currency }}">Remove</button>{% endif %}</div>
  {% if o.lines %}
  <details class="items"><summary>{{ o.pieces }} item{{ '' if o.pieces == 1 else 's' }}</summary>
    <div class="scroll"><table><tr><th>SKU</th><th>Product</th><th class="num">Qty</th><th class="num">Price</th><th class="num">Total</th></tr>
    {% for l in o.lines %}<tr><td>{{ l.sku or '-' }}</td><td>{{ l.title }}</td><td class="num">{{ l.qty }}</td>
      <td class="num">{{ '{:,.2f}'.format(l.unit_price) }}</td><td class="num">{{ '{:,.2f}'.format(l.line_total) }}</td></tr>{% endfor %}
    </table></div></details>
  {% else %}<p class="cust">No order lines in Airtable.{% if o.airtable_products %} Product: {{ o.airtable_products|join(', ') }}{% endif %}</p>{% endif %}
  </div>
</div>
{% else %}
<div class="empty">No orders found.</div>
{% endfor %}

{% if pages > 1 %}<div class="pager">
  <a class="pbtn {{ '' if page > 1 else 'off' }}" href="{{ link(page - 1) }}">← Newer</a>
  <span>Page {{ page }} of {{ pages }}</span>
  <a class="pbtn {{ '' if page < pages else 'off' }}" href="{{ link(page + 1) }}">Older →</a>
</div>{% endif %}
<script>
  console.log("[ORDERS] {{ rows|length }} of {{ total }} orders shown, page {{ page }}");
  document.querySelectorAll(".remove").forEach(function (b) {            // Remove an order (crm_new.py, 2026-12-17)
    b.onclick = function () {
      if (!confirm("Remove order " + b.dataset.name + " (" + b.dataset.total + ")? This cannot be undone. "
                   + "Airtable, Shopify and the stock are not changed.")) return;
      b.disabled = true; b.textContent = "Removing...";
      fetch("/orders/remove", {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({id: b.dataset.id})})
        .then(function (r) { return r.json(); })
        .then(function (x) { if (!x.ok) throw new Error(x.error); location.reload(); })
        .catch(function (x) { alert("Not removed: " + x.message); b.disabled = false; b.textContent = "Remove"; });
    };
  });
  document.querySelectorAll("form.ref").forEach(function (f) {          // Save a payment reference
    f.addEventListener("submit", function (e) {
      e.preventDefault();
      var said = f.nextElementSibling, b = f.querySelector("button");
      b.disabled = true; said.className = "said"; said.textContent = "Saving...";
      fetch("/orders/payment-reference", {method: "POST", headers: {"Content-Type": "application/json"},
            body: JSON.stringify({id: Number(f.dataset.id), reference: f.reference.value})})
        .then(function (r) { return r.json(); })
        .then(function (d) {
          if (!d.ok) throw new Error(d.error);
          said.textContent = "Saved"; console.log("[ORDERS] Payment reference saved, order " + f.dataset.id);
        })
        .catch(function (x) { said.className = "said bad"; said.textContent = "Not saved: " + x.message; })
        .then(function () { b.disabled = false; });
    });
  });
""" + fulfillment.FORM_JS + order_cancel.BUTTON_JS + order_notify.NOTIFY_JS + """
</script>
{% endif %}
</div></body></html>"""


@orders_bp.get("/orders")
def orders_page():
    import competitors_page                                  # here = no import loop
    f = {k: (request.args.get(k) or "").strip() for k in ("q", "channel", "payment", "shipping")}
    try:
        page = max(1, int(request.args.get("page", "1")))
    except ValueError:
        page = 1
    rows, total, channels, carriers = [], 0, [], []
    conn = _hooks["connect"]()
    try:
        cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        counts = competitors_page.tab_counts(cur)
        ready = orders_ready(cur)
        if ready:
            cur.execute("""SELECT code, name FROM core.channels c
                           WHERE EXISTS (SELECT 1 FROM sales.orders o WHERE o.channel_code = c.code) ORDER BY name""")
            channels = [(r["code"], r["name"]) for r in cur.fetchall()]
            rows, total, page = find_orders(cur, page=page, **f)
            carriers = [c["name"] for c in order_settings.carriers(cur)]
    finally:
        conn.close()

    def link(p):
        return "/orders?" + urlencode({**{k: v for k, v in f.items() if v}, "page": p})
    log(f"[ORDERS] page shown to {g.get('user')}: {total} orders, page {page}" + ("" if ready else " (not copied yet)"))
    return render_template_string(
        ORDERS_HTML, nav_html=competitors_page.render_nav("crm", "crm-orders", counts), nav_css=competitors_page.NAV_CSS,
        crm_css=CRM_CSS + fulfillment.FORM_CSS, carriers=carriers, test_site=shopify_create.TEST_SITE,
        ready=ready, rows=rows, total=total, page=page, pages=max(1, -(-total // PER_PAGE)), link=link, can=can,
        has_page=has_page,
        channels=channels, payments=[(k, v[0]) for k, v in PAYMENT.items()],
        shippings=[(k, v[0]) for k, v in SHIPPING.items()], **f)


# ============================================================ SECTION 4: save
@orders_bp.post("/orders/payment-reference")
def save_payment_reference():
    """Body {"id": 12, "reference": "TAP-123"}. The design keeps it in sales.payments, which also needs a method, an
    amount and a date: a new row gets the order's payment mode (or 'unknown'), its total and its order date (same as
    the Airtable copy). An empty reference clears it."""
    if not can("orders.edit"):
        return jsonify({"ok": False, "error": "Your role does not allow this."}), 403
    body = request.get_json(silent=True) or {}
    try:
        oid = int(body.get("id"))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "no order given"}), 400
    ref = str(body.get("reference") or "").strip()[:200] or None
    import audit
    conn = _hooks["connect"]()
    try:
        cur = conn.cursor()
        cur.execute("SELECT 1 FROM sales.orders WHERE id = %s FOR UPDATE", (oid,))
        if not cur.fetchone():
            return jsonify({"ok": False, "error": "order not found"}), 404
        # the same payment the page shows: the newest one with a reference, else the newest one
        cur.execute("""SELECT id, reference FROM sales.payments WHERE order_id = %s
                       ORDER BY (reference IS NULL), id DESC LIMIT 1""", (oid,))
        pay = cur.fetchone()
        old = pay[1] if pay else None
        if old == ref:
            return jsonify({"ok": True, "reference": ref})
        if pay:
            cur.execute("UPDATE sales.payments SET reference = %s, created_by = %s WHERE id = %s",
                        (ref, g.get("user"), pay[0]))       # own name = the next Airtable copy leaves it alone
        else:
            cur.execute("""INSERT INTO sales.payments (order_id, method, amount, paid_at, reference, created_by)
                           SELECT id, COALESCE(payment_mode, 'unknown'), total, order_date, %s, %s
                             FROM sales.orders WHERE id = %s""", (ref, g.get("user"), oid))
        audit.write(cur, "sales.orders", oid, {"payment_reference": old}, {"payment_reference": ref})
        conn.commit()
    except Exception as ex:
        conn.rollback()
        log(f"[ORDERS] payment reference of order {oid}: ERROR {ex}")
        return jsonify({"ok": False, "error": str(ex)[:200]}), 500
    finally:
        conn.close()
    log(f"[ORDERS] {g.get('user')} saved the payment reference of order {oid}")
    return jsonify({"ok": True, "reference": ref})


def init(connect):
    """connect() -> new Postgres connection (app.pg_conn)."""
    _hooks["connect"] = connect
