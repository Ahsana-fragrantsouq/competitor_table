"""
CRM -> Customers  (/customers, /customers/<id>)        TEST SITE 2026-12-15, PRODUCTION 2026-12-18
====================================================================================================
User (2026-12-11): "2) customers - customer name, WhatsApp no, contact number 2, mail id, address, linked to order
history, loyalty points, acquired sales channel, tag, sales channel customer id".

Shows the customers copied from Airtable by /newdb-orders/run (newdb.py SECTION 3m). Design tables: crm.customers,
crm.customer_identities (the customer's id on Amazon / Trendyol / eBay), sales.orders (order history).
On the list (2026-12-17, user: "in customers add chat link (by clicking that opens to corresponding customer's chat card) and
now while clicking customer name opens order history change that to clicking order history link"): the name is plain text,
"Order history" opens /customers/<id>, "Chat" opens the customer's card on the WhatsApp messages page. A customer without
orders / without WhatsApp messages does not get that link.
"Create new customer" opens crm_new.py (2026-12-17). Other details of customers from Airtable cannot be changed here:
copying from Airtable again writes over them.
"Edit name" (2026-12-31, user: "add edit customer name option in customers.first do in test"): button next to the name on
the list and on the details page; saved by crm_new.py (POST /customers/name). Copying from Airtable keeps a changed name.
A customer without orders shows "0 orders" (2027-01-01, user: "for the customers from whatsapp if they have no orders
show zero orders").
Edit name: PRODUCTION 2027-01-01 (user: "now do these changes in live step by step"), same code as the test site.
"Edit number" (PRODUCTION 2027-01-01, user: "it is working in test, prepare it for live"): next to the WhatsApp number, for
both numbers; saved by crm_new.py (POST /customers/number), which also checks that a number is complete. customers.edit.

PRODUCTION (2026-12-18, user: "yes start stage 2 customers"): step 2 of the CRM on the live site (step 1 = Orders,
step 3 = WhatsApp messages). Same code as the test site.
The "Chat" link is only shown when the WhatsApp messages page is installed (orders.has_page, step 3).

Who: permission customers.view (Settings -> Role management); Edit name = customers.edit.

Where things are:
  SECTION 1  read customers -> find_customers() (search, 2 filters), one_customer() (details + order history)
  SECTION 2  list page      -> LIST_HTML, GET /customers
  SECTION 3  details page   -> ONE_HTML, GET /customers/<id>
The look (colours, cards) is CRM_CSS in orders.py, the same for all CRM pages.
"""

import re
from urllib.parse import urlencode

import psycopg2.extras
from flask import Blueprint, g, render_template_string, request

from orders import CRM_CSS, PAYMENT, SHIPPING, has_page, like

customers_bp = Blueprint("customers", __name__)
_hooks = {}
PER_PAGE = 50


def log(*a):
    """Print to the Render log (lines start with [CUSTOMERS])."""
    print(*a, flush=True)


# ============================================================ SECTION 1: read customers
# every customer detail the pages show ("ids" = [[channel name, the customer's id there], ...])
DETAILS = """c.id, c.name, c.phone_e164 AS phone, c.phone2_e164 AS phone2, c.email::text AS email,
       concat_ws(', ', c.address_line, c.city, c.emirate_state, c.country_code) AS address,
       c.loyalty_points, c.tags, c.notes, ach.name AS acquired,
       (SELECT json_agg(json_build_array(ch.name, i.external_id) ORDER BY ch.name, i.external_id)
          FROM crm.customer_identities i JOIN core.channels ch ON ch.code = i.channel_code
         WHERE i.customer_id = c.id) AS ids"""


def where_sql(q, channel, tag):
    """(WHERE ..., values) for the search box and the 2 filters."""
    where, params = [], []
    q = q.strip()
    if q:
        parts = ["c.name ILIKE %s", "c.email::text ILIKE %s", "c.address_line ILIKE %s", "c.notes ILIKE %s",
                 "EXISTS (SELECT 1 FROM crm.customer_identities i WHERE i.customer_id = c.id AND i.external_id ILIKE %s)"]
        params += [like(q)] * 5
        digits = re.sub(r"\D", "", q).lstrip("0")            # 050 123 4567 finds +971501234567
        if len(digits) >= 6 and re.match(r"^[\d\s()+-]+$", q):
            parts.append("c.phone_e164 LIKE %s OR c.phone2_e164 LIKE %s")
            params += ["%" + digits] * 2
        where.append("(" + " OR ".join(parts) + ")")
    if channel:
        where.append("c.acquired_channel = %s")
        params.append(channel)
    if tag:
        where.append("%s = ANY(c.tags)")
        params.append(tag)
    return ("WHERE " + " AND ".join(where)) if where else "", params


def find_customers(cur, q="", channel="", tag="", page=1):
    """(customers of this page, how many were found, page number really shown). Latest order first, then the
    customers without an order, newest first."""
    w, params = where_sql(q, channel, tag)
    cur.execute(f"SELECT count(*) AS n FROM crm.customers c {w}", params)
    total = cur.fetchone()["n"]
    page = min(page, max(1, -(-total // PER_PAGE)))
    cur.execute(f"""
        SELECT {DETAILS}, COALESCE(o.n, 0) AS orders, (o.last AT TIME ZONE 'Asia/Dubai')::date AS last_order,
               EXISTS (SELECT 1 FROM crm.leads l WHERE l.customer_id = c.id AND l.source = 'whatsapp') AS has_chat
          FROM crm.customers c
          LEFT JOIN core.channels ach ON ach.code = c.acquired_channel
          LEFT JOIN (SELECT customer_id, count(*) AS n, max(order_date) AS last FROM sales.orders GROUP BY 1) o
                 ON o.customer_id = c.id
          {w} ORDER BY o.last DESC NULLS LAST, c.created_at DESC, c.id DESC LIMIT %s OFFSET %s""",
                params + [PER_PAGE, (page - 1) * PER_PAGE])
    return cur.fetchall(), total, page


def one_customer(cur, cid):
    """(customer, their orders newest first with the order lines), or (None, [])"""
    cur.execute(f"""SELECT {DETAILS} FROM crm.customers c
                    LEFT JOIN core.channels ach ON ach.code = c.acquired_channel WHERE c.id = %s""", (cid,))
    cust = cur.fetchone()
    if not cust:
        return None, []
    cur.execute("""
        SELECT o.id, o.order_number, o.external_order_id, o.currency, o.total, o.payment_status, o.fulfillment_status,
               ch.name AS channel, (o.order_date AT TIME ZONE 'Asia/Dubai')::date AS order_day,
               o.raw->'order'->>'Payment Status' AS airtable_payment,
               (SELECT json_agg(json_build_array(l.qty, l.title) ORDER BY l.id) FROM sales.order_lines l
                 WHERE l.order_id = o.id) AS items
          FROM sales.orders o JOIN core.channels ch ON ch.code = o.channel_code
         WHERE o.customer_id = %s ORDER BY o.order_date DESC, o.id DESC""", (cid,))
    orders = [dict(r) for r in cur.fetchall()]
    for r in orders:
        r["pay_word"], r["pay_colour"] = PAYMENT[r["payment_status"]]
        if r["payment_status"] == "voided" and r["airtable_payment"]:     # Cancelled or Failed, as on the Orders page
            r["pay_word"] = r["airtable_payment"]
        r["ship_word"], r["ship_colour"] = SHIPPING[r["fulfillment_status"]]
    return cust, orders


# ============================================================ SECTION 2: list page
TOP_HTML = """<!doctype html><html><head><title>{{ title }} - CRM</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>{{ crm_css|safe }} {{ nav_css|safe }}</style></head><body><div class="page">
<div class="topbar"><h1>{{ title }}</h1>
  {% if g.user %}<span class="who">Logged in as <b>{{ g.user }}</b> · <a href="/logout">Log out</a></span>{% endif %}</div>
{{ nav_html|safe }}
{% macro facts(c) %}
  <dl class="facts">
    <div><dt>WhatsApp no</dt><dd>{{ c.phone or '-' }}{% if can('customers.edit') %} <button type="button" class="editname editphone" aria-label="Edit number of {{ c.name or '(no name)' }}">Edit number</button>{% endif %}</dd></div>
    <div><dt>Contact number 2</dt><dd>{{ c.phone2 or '-' }}</dd></div>
    <div><dt>Mail id</dt><dd>{{ c.email or '-' }}</dd></div>
    <div><dt>Acquired sales channel</dt><dd>{{ c.acquired or '-' }}</dd></div>
    <div><dt>Sales channel customer id</dt><dd>{% for ch, ext in c.ids or [] %}<div>{{ ch }}: {{ ext }}</div>{% else %}-{% endfor %}</dd></div>
    <div><dt>Loyalty points</dt><dd>{{ c.loyalty_points }}</dd></div>
    <div><dt>Tag</dt><dd>{{ c.tags|join(', ') or '-' }}</dd></div>
    <div><dt>Address</dt><dd>{{ c.address or '-' }}</dd></div>
    {% if c.notes %}<div><dt>Notes</dt><dd>{{ c.notes }}</dd></div>{% endif %}
  </dl>
  {% if can('customers.edit') %}<form class="phoneform" data-id="{{ c.id }}" hidden>
    <label>WhatsApp no<input name="phone" maxlength="30" inputmode="tel" autocomplete="off" value="{{ c.phone or '' }}" placeholder="050 123 4567 or +91..."></label>
    <label>Contact number 2<input name="phone2" maxlength="30" inputmode="tel" autocomplete="off" value="{{ c.phone2 or '' }}"></label>
    <div class="ref"><button type="submit">Save</button><button type="button" class="stop">Cancel</button></div>
    <div class="said" role="status"></div></form>{% endif %}
{% endmacro %}
"""

# "Edit name" next to the customer's name (2026-12-31, user: "add edit customer name option in customers.first do in
# test"): the name becomes a text box with Save / Cancel. Only for roles with customers.edit. List page and details page.
NAME_HTML = """
{% macro name_box(c) %}<div class="namebox" data-id="{{ c.id }}">
  <div class="nameshow"><span class="title">{{ c.name or '(no name)' }}</span>
    {% if can('customers.edit') %}<button type="button" class="editname" aria-label="Edit name of {{ c.name or '(no name)' }}">Edit name</button>{% endif %}</div>
  {% if can('customers.edit') %}<form class="ref nameform" hidden><input name="name" maxlength="200" autocomplete="off" required
      aria-label="Customer name" value="{{ c.name or '' }}"><button type="submit">Save</button><button type="button" class="stop">Cancel</button></form>
  <div class="said" role="status"></div>{% endif %}</div>{% endmacro %}
<style>
 .namebox{min-width:0;flex:1 1 300px} .nameshow{display:flex;align-items:baseline;gap:6px 12px;flex-wrap:wrap}
 .editname{background:none;border:0;color:var(--gold);font-size:14px;padding:4px 0;cursor:pointer;white-space:nowrap}
 .editname:hover{text-decoration:underline} .nameform{max-width:520px} .nameform button{min-height:36px}
 .nameshow[hidden],.nameform[hidden],.phoneform[hidden]{display:none}
 .phoneform{display:flex;flex-wrap:wrap;align-items:flex-end;gap:10px 12px;margin-top:12px} .phoneform .said{flex-basis:100%}
 .phoneform label{color:var(--muted);font-size:13px;flex:0 1 240px} .phoneform .ref button{min-height:40px}
 .phoneform input{display:block;width:100%;box-sizing:border-box;margin-top:4px;min-height:40px;background:var(--bg);color:var(--text);
   border:1px solid var(--line);border-radius:8px;padding:0 10px;font-size:15px}
</style>
"""
NAME_JS = """
<script>
  document.querySelectorAll(".phoneform").forEach(function (form) {     // Edit number (crm_new.py, 2027-01-01)
    var open = form.parentNode.querySelector(".editphone"), said = form.querySelector(".said"), input = form.elements.phone,
        save = form.querySelector("[type=submit]"), stop = form.querySelector(".stop");
    function edit(on) {
      form.hidden = !on; open.hidden = on; said.className = "said"; said.textContent = "";
      if (on) { form.reset(); input.focus(); input.select(); } else open.focus();
    }
    function bad(t) { said.className = "said bad"; said.textContent = t; save.disabled = stop.disabled = false; }
    function send(confirmed) {
      save.disabled = stop.disabled = true; said.className = "said"; said.textContent = "Saving...";
      fetch("/customers/number", {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(
              {id: form.dataset.id, phone: input.value, phone2: form.elements.phone2.value, confirmed: confirmed})})
        .then(function (r) { return r.json(); })
        .then(function (x) {
          if (x.confirm) { if (confirm(x.confirm + "\\n\\nOK = save anyway, Cancel = do not save")) send("1"); else bad("Not saved."); return; }
          if (!x.ok) throw new Error(x.error);
          location.reload();
        })
        .catch(function (x) { bad("Not saved: " + x.message); });
    }
    open.onclick = function () { edit(true); };
    stop.onclick = function () { edit(false); };
    form.onkeydown = function (e) { if (e.key === "Escape" && !save.disabled) edit(false); };
    form.onsubmit = function (e) { e.preventDefault(); send(""); };
  });
  document.querySelectorAll(".namebox").forEach(function (box) {         // Edit name (crm_new.py, 2026-12-31)
    var open = box.querySelector(".editname"); if (!open) return;
    var shown = box.querySelector(".nameshow"), form = box.querySelector(".nameform"), said = box.querySelector(".said"),
        input = form.elements.name, save = form.querySelector("[type=submit]"), stop = form.querySelector(".stop");
    function edit(on) {
      shown.hidden = on; form.hidden = !on; said.className = "said"; said.textContent = "";
      if (on) { input.value = input.defaultValue; input.focus(); input.select(); } else open.focus();
    }
    open.onclick = function () { edit(true); };
    stop.onclick = function () { edit(false); };
    input.onkeydown = function (e) { if (e.key === "Escape" && !save.disabled) edit(false); };
    form.onsubmit = function (e) {
      e.preventDefault();
      save.disabled = stop.disabled = true; said.className = "said"; said.textContent = "Saving...";
      fetch("/customers/name", {method: "POST", headers: {"Content-Type": "application/json"},
                                body: JSON.stringify({id: box.dataset.id, name: input.value})})
        .then(function (r) { return r.json(); })
        .then(function (x) { if (!x.ok) throw new Error(x.error); location.reload(); })
        .catch(function (x) { said.className = "said bad"; said.textContent = "Not saved: " + x.message;
                              save.disabled = stop.disabled = false; });
    };
  });
</script>
"""

LIST_HTML = TOP_HTML + NAME_HTML + """
<style>/* 2026-12-17, user (screenshots): links at the bottom of the card, Chat on the right (beside Remove) */
 .links{display:flex;align-items:center;gap:20px;margin:12px 0 0;font-size:15px} .links a{color:var(--gold);padding:4px 0}
 .links .right{display:flex;align-items:center;gap:20px;margin-left:auto}</style>
<form class="bar" method="get" action="/customers">
  <input name="q" value="{{ q }}" aria-label="Search customers"
         placeholder="Search name, phone, email, address, sales channel customer id">
  <select name="channel" aria-label="Acquired sales channel" onchange="this.form.submit()">
    <option value="">All acquired sales channels</option>
    {% for k, v in channels %}<option value="{{ k }}"{{ ' selected' if k == channel }}>{{ v }}</option>{% endfor %}</select>
  <select name="tag" aria-label="Tag" onchange="this.form.submit()"><option value="">All tags</option>
    {% for t in all_tags %}<option{{ ' selected' if t == tag }}>{{ t }}</option>{% endfor %}</select>
  <button type="submit">Go</button>
</form>
<div class="info inforow"><span><b>{{ '{:,}'.format(total) }}</b> customer{{ '' if total == 1 else 's' }}, latest order first.
  {% if q or channel or tag %}<a href="/customers">Show all</a>{% endif %}</span>
  {# 2026-12-19, user: "seperate options for create ,edit ,delete": Create = customers.create, Remove = customers.delete #}
  {% if can('customers.create') %}<a class="pbtn" href="/customers/new">+ Create new customer</a>{% endif %}</div>
{% for c in rows %}
<div class="card">
  <div class="titlerow">{{ name_box(c) }}
    <div class="cust">{% if c.orders %}{{ c.orders }} order{{ '' if c.orders == 1 else 's' }}, last {{ c.last_order.strftime('%d %b %Y') }}{% else %}0 orders{% endif %}</div></div>
  {{ facts(c) }}
  {% if c.orders or (c.has_chat and has_page('whatsapp') and can('whatsapp.view')) or can('customers.delete') %}<div class="links">
    {% if c.orders %}<a href="/customers/{{ c.id }}">Order history</a>{% endif %}
    <span class="right">{% if c.has_chat and has_page('whatsapp') and can('whatsapp.view') %}<a href="/whatsapp?customer={{ c.id }}">Chat</a>{% endif %}
    {% if can('customers.delete') %}<button type="button" class="remove" data-id="{{ c.id }}" data-name="{{ c.name or '(no name)' }}"
      data-orders="{{ c.orders }}" data-chat="{{ 1 if c.has_chat else '' }}">Remove</button>{% endif %}</span></div>{% endif %}
</div>
{% else %}<div class="empty">No customers found.</div>
{% endfor %}
{% if pages > 1 %}<div class="pager">
  <a class="pbtn {{ '' if page > 1 else 'off' }}" href="{{ link(page - 1) }}">← Back</a>
  <span>Page {{ page }} of {{ pages }}</span>
  <a class="pbtn {{ '' if page < pages else 'off' }}" href="{{ link(page + 1) }}">Next →</a>
</div>{% endif %}
<script>
  document.querySelectorAll(".remove").forEach(function (b) {            // Remove a customer (crm_new.py, 2026-12-17)
    b.onclick = function () {
      var d = b.dataset, n = Number(d.orders);
      if (n) { alert(d.name + " has " + n + (n === 1 ? " order" : " orders") + ", so it cannot be removed."); return; }
      if (!confirm("Remove the customer " + d.name + "?" + (d.chat ? " Their WhatsApp messages are removed too." : "")
                   + " This cannot be undone. Airtable is not changed.")) return;
      b.disabled = true; b.textContent = "Removing...";
      fetch("/customers/remove", {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({id: d.id})})
        .then(function (r) { return r.json(); })
        .then(function (x) { if (!x.ok) throw new Error(x.error); location.reload(); })
        .catch(function (x) { alert("Not removed: " + x.message); b.disabled = false; b.textContent = "Remove"; });
    };
  });
</script>""" + NAME_JS + """
</div></body></html>"""


def show(html, cur, title, menu="crm-customers", **values):
    import competitors_page                                  # here = no import loop
    nav = competitors_page.render_nav("crm", menu, competitors_page.tab_counts(cur))
    return render_template_string(html, title=title, nav_html=nav, nav_css=competitors_page.NAV_CSS,
                                  crm_css=CRM_CSS, has_page=has_page, **values)


@customers_bp.get("/customers")
def customers_page():
    f = {k: (request.args.get(k) or "").strip() for k in ("q", "channel", "tag")}
    try:
        page = max(1, int(request.args.get("page", "1")))
    except ValueError:
        page = 1

    def link(p):
        return "/customers?" + urlencode({**{k: v for k, v in f.items() if v}, "page": p})
    conn = _hooks["connect"]()
    try:
        cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        cur.execute("""SELECT code, name FROM core.channels
                       WHERE code IN (SELECT acquired_channel FROM crm.customers) ORDER BY name""")
        channels = [(r["code"], r["name"]) for r in cur.fetchall()]
        cur.execute("SELECT DISTINCT unnest(tags) AS t FROM crm.customers ORDER BY 1")
        all_tags = [r["t"] for r in cur.fetchall()]
        rows, total, page = find_customers(cur, page=page, **f)
        log(f"[CUSTOMERS] list shown to {g.get('user')}: {total} customers, page {page}")
        return show(LIST_HTML, cur, "Customers", rows=rows, total=total, page=page, link=link, channels=channels,
                    all_tags=all_tags, pages=max(1, -(-total // PER_PAGE)), **f)
    finally:
        conn.close()


# ============================================================ SECTION 3: details page
ONE_HTML = TOP_HTML + NAME_HTML + """
<div class="info"><a href="/customers">← All customers</a></div>
{% if not c %}<div class="empty">This customer does not exist.</div>{% else %}
<div class="card"><div class="titlerow">{{ name_box(c) }}</div>{{ facts(c) }}</div>
<h2>Order history ({{ orders|length }})</h2>
{% for o in orders %}
<div class="card">
  <div class="titlerow">
    <div><div class="title">{% if can('orders.view') %}<a href="/orders?{{ {'q': o.external_order_id or o.order_number or ''}|urlencode }}">Order {{ o.order_number or '(no number)' }}</a>{% else %}Order {{ o.order_number or '(no number)' }}{% endif %}</div>
      <div class="cust">{{ o.order_day.strftime('%d %b %Y') }}{% if o.external_order_id %} · {{ o.external_order_id }}{% endif %}</div></div>
    <div class="total">{{ '{:,.2f}'.format(o.total) }} {{ o.currency }}</div>
  </div>
  <div class="tags"><span class="tag">{{ o.channel }}</span>
    <span class="tag {{ o.pay_colour }}">Payment: {{ o.pay_word }}</span>
    <span class="tag {{ o.ship_colour }}">Shipping: {{ o.ship_word }}</span></div>
  {% for qty, name in o['items'] or [] %}<div>{{ qty }} × {{ name }}</div>{% else %}<div class="cust">No order lines in Airtable.</div>{% endfor %}
</div>
{% else %}<div class="empty">No orders.</div>
{% endfor %}{% endif %}""" + NAME_JS + """
</div></body></html>"""


@customers_bp.get("/customers/<int:cid>")
def customer_page(cid):
    conn = _hooks["connect"]()
    try:
        cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        cust, orders = one_customer(cur, cid) if cid < 2 ** 63 else (None, [])
        log(f"[CUSTOMERS] customer {cid} shown to {g.get('user')}: " + (f"{len(orders)} orders" if cust else "not found"))
        title = (cust["name"] or "(no name)") if cust else "Customer not found"
        return show(ONE_HTML, cur, title, c=cust, orders=orders), 200 if cust else 404
    finally:
        conn.close()


def init(connect):
    """app.py gives the database connection."""
    _hooks["connect"] = connect
