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
Nothing can be changed on the page.

Directly from WhatsApp (2026-12-21, user: "whenever a message comes in whatsapp instead of update in airtable directly
update in competitor system whatsapp messages ... for now dont disable airtable's update"; what to save: "everything
present in that card"). The WhatsApp bot (separate Render service whatsapp-airtable-sync) waits until a chat is quiet
(INACTIVITY_MINUTES on its Render service), writes the summary and sends it to POST /whatsapp/incoming. Airtable has no
part in this (user, same day: "without depending airtable work directly in test site"): the bot saves there separately.
/newdb-leads/run does not write over a card that has a newer chat from the bot.

PRODUCTION (2026-12-18, user: "yes start stage 3 whatsapp messages"): step 3 of the CRM on the live site.
PRODUCTION (2026-12-22, user: "do whatsapp connection in production without interfering others works and making any
errors"): the chats from the bot (SECTION 3, same code as the test site incl. QA fixes D2 + D6 of 2026-12-22).
PRODUCTION (2027-01-01, user: "start customers from whatsapp in live"): names and details of customers (wa_names.py).

Who: permission whatsapp.view (Settings -> Role management).

Where things are:
  SECTION 1  read messages -> find_messages() (search, interested products)
  SECTION 2  page          -> MESSAGES_HTML, GET /whatsapp
  SECTION 3  from the bot  -> save_chat(), add_details(), POST /whatsapp/incoming (header X-Run-Secret = RUN_SECRET)
  SECTION 4  names         -> /whatsapp-names/test and /run (?secret=RUN_SECRET): customer names out of the saved chats
Customer names (2026-12-31, user: "add customer names from whatsapp messages to customers do in test first"): a customer
without a real name (Unknown, phone number, a dot ...) gets the name from WhatsApp or from the chats; rules: wa_names.py.
New customers (same day, user: "whenever new messages come if the customer is not there in customers then automatically add
there with other available details"): made with name, WhatsApp no and acquired sales channel WhatsApp; the address, mail id
and contact number 2 are added when the customer gives them in a chat.
The look is CRM_CSS in orders.py, the top of the page TOP_HTML / show() in customers.py.
"""

import hmac
import os
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

import psycopg2.extras
from flask import Blueprint, g, jsonify, request

import audit
import wa_names
import wa_products
import wa_repeats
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


def newest_first(all_time):
    """All time summary for the page with the latest chat at the top (2026-12-21, user: "latest message at top").
    Each chat starts on a new line with [day/month/year]. Only the page: saved text keeps the oldest first."""
    return "\n\n".join(reversed(wa_repeats.entries(all_time)))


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
        r["all_time_summary"] = newest_first(r["all_time_summary"])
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
  <div class="title">{% if can('customers.view') %}<a href="/customers/{{ m.customer_id }}">{{ m.customer or '(no name)' }}</a>{% else %}{{ m.customer or '(no name)' }}{% endif %}</div>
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


# ============================================================ SECTION 3: from the WhatsApp bot
DUBAI = timezone(timedelta(hours=4))


def save_chat(cur, phone, name, summary, at):
    """One finished chat -> the customer's card. Same rules as the bot's Airtable save: one card per customer, the latest
    summary is replaced, "[day/month/year] summary" is added at the end of the all time summary. A new number becomes a
    new customer; a real name of a saved customer is not changed (without a real name: add_details() below).
    Repeated chats are taken out of the all time summary (2026-12-21, user: "delete duplicates"; rules: wa_repeats.py)."""
    line = f"[{at.astimezone(DUBAI):%d/%m/%Y}] {summary}"
    cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", ("whatsapp " + phone,))      # one save per number at a time
    # TEST SITE (2026-12-22, QA D6, user: "for this case no need of duplicate customer"): the second number counts too
    cur.execute("SELECT id FROM crm.customers WHERE phone_e164 = %s OR phone2_e164 = %s "
                "ORDER BY (phone_e164 = %s) DESC, id LIMIT 1", (phone, phone, phone))
    r = cur.fetchone()
    if r:
        cid = r["id"]
    else:
        name = name or "Unknown (WhatsApp)"
        cur.execute("""INSERT INTO crm.customers (name, phone_e164, acquired_channel, created_by)
                       VALUES (%s, %s, 'whatsapp', 'whatsapp') RETURNING id""", (name, phone))
        cid = cur.fetchone()["id"]
        audit.write(cur, "crm.customers", cid, None, {"name": name, "phone_e164": phone, "acquired_channel": "whatsapp"},
                    by="whatsapp")
    cur.execute("""SELECT id, all_time_summary FROM crm.leads WHERE customer_id = %s AND source = 'whatsapp'
                    ORDER BY last_contact_at DESC NULLS LAST, id DESC LIMIT 1 FOR UPDATE""", (cid,))
    lead = cur.fetchone()
    if not lead:
        cur.execute("""INSERT INTO crm.leads (customer_id, source, created_at, last_contact_at, last_summary,
                                              all_time_summary, created_by)
                       VALUES (%s, 'whatsapp', %s, %s, %s, %s, 'whatsapp') RETURNING id""",
                    (cid, at, at, summary, line))
        return cur.fetchone()["id"], "new"
    before = (lead["all_time_summary"] or "").rstrip()
    if before.endswith(line):                                # the bot sent it again (it got no answer the first time)
        return lead["id"], "already saved"
    cur.execute("""UPDATE crm.leads SET last_summary = %s, all_time_summary = %s, last_contact_at = %s
                    WHERE id = %s""",
                (summary, wa_repeats.without_repeats(f"{before}\n\n{line}" if before else line), at, lead["id"]))
    return lead["id"], "updated"


def add_details(cur, lead, profile):
    """After a chat is saved: a customer without a real name gets one, and a customer made from WhatsApp gets the details
    they gave in the chat (wa_names.py, 2026-12-31). A problem here never stops the chat from being saved."""
    cur.execute("SAVEPOINT add_details")
    try:
        cur.execute("SELECT customer_id, all_time_summary FROM crm.leads WHERE id = %s", (lead,))
        r = cur.fetchone()
        if wa_names.give_name(cur, r["customer_id"], r["all_time_summary"], profile):
            log(f"[WHATSAPP] customer {r['customer_id']} got a name")
        filled = wa_names.give_details(cur, r["customer_id"], r["all_time_summary"])
        if filled:
            log(f"[WHATSAPP] customer {r['customer_id']}: added {', '.join(filled)}")
        cur.execute("RELEASE SAVEPOINT add_details")
    except Exception as ex:
        cur.execute("ROLLBACK TO SAVEPOINT add_details")
        log(f"[WHATSAPP] message {lead}: customer details not added ({str(ex)[:150]}) - the chat itself is saved")


@whatsapp_bp.post("/whatsapp/incoming")
def whatsapp_incoming():
    """JSON from the bot: phone, name, summary, at (time of the last message)."""
    from newdb import phone_e164                             # the same reading of numbers as the Airtable copy
    secret = os.environ.get("RUN_SECRET", "")
    given = request.headers.get("X-Run-Secret") or ""
    if not secret or not hmac.compare_digest(given.encode(), secret.encode()):       # a login alone is not enough
        return jsonify({"ok": False, "error": "Wrong or missing secret"}), 401
    b = request.get_json(silent=True)
    b = b if isinstance(b, dict) else {}

    def txt(key, most):
        return str(b.get(key) or "").replace("\x00", "").strip()[:most]
    phone = phone_e164("+" + re.sub(r"\D", "", txt("phone", 40)))    # WhatsApp always gives the country code
    summary = txt("summary", 5000)
    try:
        at = datetime.fromisoformat(txt("at", 40).replace("Z", "+00:00"))
        at = at if at.tzinfo else at.replace(tzinfo=timezone.utc)
    except ValueError:
        at = None
    if not phone or not summary or not at:
        log(f"[WHATSAPP] from the bot: not saved, phone {txt('phone', 40)!r}, summary {len(summary)} letters, at {txt('at', 40)!r}")
        return jsonify({"ok": False, "error": "phone, summary and at are needed"}), 400
    # TEST SITE (2026-12-22, QA D2, user: "yes fix all four ... only make changes in test competitor code"): when Claude
    # could not write a summary the bot sends "Summary unavailable" and keeps those messages for its next summary. Saving
    # it would put an empty line in the all time summary and the same chat again later, so it is not saved (answer 200,
    # so the bot does not try again).
    if summary.rstrip(". ").lower() == "summary unavailable":
        log(f"[WHATSAPP] from the bot: {phone} had no summary (Claude failed) - not saved, the bot summarizes it next time")
        return jsonify({"ok": True, "id": None, "result": "no summary, not saved"})
    conn = _hooks["connect"]()
    try:
        cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        lead, what = save_chat(cur, phone, txt("name", 200), summary, at)
        add_details(cur, lead, txt("name", 200))
        conn.commit()
        log(f"[WHATSAPP] from the bot: message {lead} {what}")
        return jsonify({"ok": True, "id": lead, "result": what})
    finally:
        conn.close()


# ============================================================ SECTION 4: names of the customers saved before
def names_job(save):
    from newdb import secret_ok
    if not secret_ok():
        return jsonify({"ok": False, "error": "wrong secret"}), 403
    conn = _hooks["connect"]()
    try:
        cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        report = wa_names.fill_names(cur)
        if save:
            conn.commit()
        else:
            conn.rollback()
        log(f"[WHATSAPP] names {'saved' if save else 'test'}: {report['names_found_in_the_chats']} found")
        return jsonify({"ok": True, "result": "SAVED" if save else "TEST - nothing saved. Open /whatsapp-names/run to save.",
                        **report})
    finally:
        conn.close()


@whatsapp_bp.get("/whatsapp-names/test")
def names_test():
    """Shows which names would be added; saves nothing."""
    return names_job(save=False)


@whatsapp_bp.get("/whatsapp-names/run")
def names_run():
    """Adds them. Safe to repeat."""
    return names_job(save=True)


def init(connect):
    """app.py gives the database connection."""
    _hooks["connect"] = connect
