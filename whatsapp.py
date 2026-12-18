"""
CRM -> WhatsApp messages  (/whatsapp)                  TEST SITE 2026-12-17, PRODUCTION 2026-12-18
===================================================================================================
User (2026-12-17): "whatsapp messages - customer (when click that need to get customer's full details), last
communicated date, summary of latest communication, interested products, message created date, all time summary".

Interested products (2026-12-17, user: "take interested product from all time summary instead of airtable (no need of
sku)"): the names are read out of the all time summary each time the page opens (rules: wa_products.py). The products
linked in Airtable (crm.lead_products) are still copied, but not shown here.

Shows the Airtable "Lead table" copied by /newdb-leads/run (newdb.py SECTION 3n). Design table: crm.leads. The customer's name opens their details page (customers.py). Latest communication first.
Only leads with Lead Source = Whatsapp (2026-12-17, user: "yes show all whatsapp leads"): about half of the Airtable
table is Abandoned cart / Notify me / Online store. Those are saved in crm.leads too, but not shown on this page.
/whatsapp?customer=<id> shows only that customer's card: the "Chat" link on the Customers page (2026-12-17).
Nothing can be changed here: copying from Airtable again writes over it.

PRODUCTION (2026-12-18, user: "yes start stage 3 whatsapp messages"): step 3 of the CRM on the live site. Same code
as the test site.

Who: permission crm.view (Settings -> Role management).

Where things are:
  SECTION 1  read messages -> find_messages() (search, interested products)
  SECTION 2  page          -> MESSAGES_HTML, GET /whatsapp
The look is CRM_CSS in orders.py, the top of the page TOP_HTML / show() in customers.py.
"""

import re
from urllib.parse import urlencode

import psycopg2.extras
from flask import Blueprint, g, request

import wa_products
from customers import TOP_HTML, show
from orders import like

whatsapp_bp = Blueprint("whatsapp", __name__)
_hooks = {}
PER_PAGE = 50


def log(*a):
    """Print to the Render log (lines start with [WHATSAPP])."""
    print(*a, flush=True)


# ============================================================ SECTION 1: read messages
def where_sql(q, customer=None):
    """(WHERE ..., values): WhatsApp leads only, + one customer (Chat link), + the search box."""
    only, first = "WHERE l.source = 'whatsapp'", []
    if customer is not None:
        only, first = only + " AND l.customer_id = %s", [customer]
    q = q.strip()
    if not q:
        return only, first
    parts = ["c.name ILIKE %s", "c.email::text ILIKE %s", "l.last_summary ILIKE %s", "l.all_time_summary ILIKE %s"]
    params = first + [like(q)] * 4
    digits = re.sub(r"\D", "", q).lstrip("0")                # 050 123 4567 finds +971501234567
    if len(digits) >= 6 and re.match(r"^[\d\s()+-]+$", q):
        parts.append("c.phone_e164 LIKE %s OR c.phone2_e164 LIKE %s")
        params += ["%" + digits] * 2
    return only + " AND (" + " OR ".join(parts) + ")", params


def find_messages(cur, q="", page=1, customer=None):
    """(messages of this page, how many were found, page number really shown)"""
    w, params = where_sql(q, customer)
    cur.execute(f"SELECT count(*) AS n FROM crm.leads l JOIN crm.customers c ON c.id = l.customer_id {w}", params)
    total = cur.fetchone()["n"]
    page = min(page, max(1, -(-total // PER_PAGE)))
    cur.execute(f"""
        SELECT l.id, l.customer_id, c.name AS customer, c.phone_e164 AS phone, l.last_summary, l.all_time_summary,
               (l.last_contact_at AT TIME ZONE 'Asia/Dubai')::date AS last_day,
               (l.created_at AT TIME ZONE 'Asia/Dubai')::date AS created_day
          FROM crm.leads l JOIN crm.customers c ON c.id = l.customer_id
          {w} ORDER BY l.last_contact_at DESC NULLS LAST, l.created_at DESC, l.id DESC LIMIT %s OFFSET %s""",
                params + [PER_PAGE, (page - 1) * PER_PAGE])
    rows = [dict(r) for r in cur.fetchall()]
    find = wa_products.from_database(cur)
    for r in rows:
        r["products"] = find(r["all_time_summary"])
    return rows, total, page


# ============================================================ SECTION 2: page
MESSAGES_HTML = TOP_HTML + """
<style>.bar input{flex:1 1 200px} .said-text{white-space:pre-line;overflow-wrap:anywhere;font-size:15px;line-height:1.5;margin:4px 0 0}
 .lbl{color:var(--muted);font-size:13px;margin-top:12px}</style>
<form class="bar" method="get" action="/whatsapp">
  <input name="q" value="{{ q }}" aria-label="Search WhatsApp messages"
         placeholder="Search customer, phone, email, product, summary">
  <button type="submit">Go</button>
</form>
<div class="info"><b>{{ '{:,}'.format(total) }}</b> WhatsApp message{{ '' if total == 1 else 's' }}, latest communication first.
  {% if q or customer is not none %}<a href="/whatsapp">Show all</a>{% endif %}</div>
{% for m in rows %}
<div class="card">
  <div class="title"><a href="/customers/{{ m.customer_id }}">{{ m.customer or '(no name)' }}</a></div>
  {% if m.phone %}<div class="cust">{{ m.phone }}</div>{% endif %}
  <dl class="facts" style="margin-top:12px">
    <div><dt>Last communicated date</dt><dd>{{ m.last_day.strftime('%d %b %Y') if m.last_day else '-' }}</dd></div>
    <div><dt>Message created date</dt><dd>{{ m.created_day.strftime('%d %b %Y') }}</dd></div>
  </dl>
  <div class="lbl">Interested products</div>
  {% for name in m.products[:8] %}<div class="said-text">{{ name }}</div>{% else %}<div class="said-text">-</div>{% endfor %}
  {% if m.products|length > 8 %}<details class="items"><summary>{{ m.products|length - 8 }} more products</summary>
    {% for name in m.products[8:] %}<div class="said-text">{{ name }}</div>{% endfor %}</details>{% endif %}
  <div class="lbl">Summary of latest communication</div>
  <p class="said-text">{{ m.last_summary or '-' }}</p>
  {% if m.all_time_summary %}<details class="items"><summary>All time summary</summary>
    <p class="said-text">{{ m.all_time_summary }}</p></details>{% endif %}
</div>
{% else %}<div class="empty">{% if q or customer is not none %}No WhatsApp messages found.{% else %}<b>The WhatsApp messages are not copied from Airtable yet.</b><br>
  They appear here after <code>/newdb-leads/run</code> has finished.{% endif %}</div>
{% endfor %}
{% if pages > 1 %}<div class="pager">
  <a class="pbtn {{ '' if page > 1 else 'off' }}" href="{{ link(page - 1) }}">← Newer</a>
  <span>Page {{ page }} of {{ pages }}</span>
  <a class="pbtn {{ '' if page < pages else 'off' }}" href="{{ link(page + 1) }}">Older →</a>
</div>{% endif %}
</div></body></html>"""


@whatsapp_bp.get("/whatsapp")
def whatsapp_page():
    q = (request.args.get("q") or "").strip()
    try:
        page = max(1, int(request.args.get("page", "1")))
    except ValueError:
        page = 1
    customer = request.args.get("customer") or ""
    customer = int(customer) if re.fullmatch(r"[0-9]{1,18}", customer) else None

    def link(p):
        return "/whatsapp?" + urlencode({**({"q": q} if q else {}), **({"customer": customer} if customer is not None else {}), "page": p})
    conn = _hooks["connect"]()
    try:
        cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        rows, total, page = find_messages(cur, q, page, customer)
        log(f"[WHATSAPP] page shown to {g.get('user')}: {total} messages, page {page}")
        return show(MESSAGES_HTML, cur, "WhatsApp messages", "crm-whatsapp", rows=rows, total=total, page=page,
                    link=link, q=q, customer=customer, pages=max(1, -(-total // PER_PAGE)))
    finally:
        conn.close()


def init(connect):
    """app.py gives the database connection."""
    _hooks["connect"] = connect
