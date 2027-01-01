"""
CRM -> Create new order / Create new customer  (/orders/new, /customers/new)        TEST SITE 2026-12-17, PRODUCTION 2026-12-18
=====================================================================================================================
User (2026-12-17): "add create new buttons in both orders and customers to create new order and new customer".

The fields are the ones of the user's lists for the Orders and Customers pages (2026-12-11) + a shipping charge (the
order total = products + shipping charge, the same as the Airtable copy).
Saves ONLY into our database: sales.orders / order_lines / payments and crm.customers / customer_identities, and one
row in the Change history. It does NOT create anything in Shopify or Airtable and does NOT change the stock.
PRODUCTION (2027-01-01, user: "yes prepare also create in shopify for live"): a fragrantsouq.com order is also created in Shopify
when "Also create in Shopify" is ticked (order_to_shopify.py).

Order number: PRODUCTION (2026-12-29, user: "is new orders in competitor system depending on airtable . no need of
airtable" + "give order serial number for any order"): every new order (made here, WhatsApp or straight from Shopify)
gets the NEXT PLAIN NUMBER after the highest one (2880 -> 2881 ...); Airtable no longer gives order numbers. Was: N-1,
N-2 ... until Airtable's Order # was joined. Orders still called N-... get a plain number by themselves
(number_waiting_orders, every 15 minutes in newdb.py).

PRODUCTION (2026-12-18, user: "yes start stage 2 customers"): step 2 of the CRM on the live site (step 1 = Orders,
step 3 = WhatsApp messages). Same code as the test site.

Who: permission orders.create / customers.create = Create new, orders.delete / customers.delete = Remove, customers.edit = Edit name, Edit number (Settings -> Role management;
2026-12-19, user: "seperate options for create ,edit ,delete", one permission for all before).

Where things are:
  SECTION 1  small helpers  -> text, money, errors, save()
  SECTION 2  new customer   -> CUSTOMER_HTML, GET + POST /customers/new, POST /customers/remove, POST /customers/name + /number
  SECTION 3  new order      -> ORDER_HTML, GET + POST /orders/new, POST /orders/remove, GET /orders/find (search)
"""

import re
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

import psycopg2
import psycopg2.errors
import psycopg2.extras
from flask import Blueprint, g, jsonify, request

import audit
import order_to_shopify
from auth import can
from customers import TOP_HTML, show
from orders import PAYMENT, SHIPPING, like

crm_new_bp = Blueprint("crm_new", __name__)
_hooks = {}


def log(*a):
    """Print to the Render log (lines start with [CRM-NEW])."""
    print(*a, flush=True)


# ============================================================ SECTION 1: small helpers
class Wrong(Exception):
    """Something in the form is not right; the text is shown to the user."""


class AskFirst(Exception):
    """QA FIX QA-4 (2026-12-18): the page must ask the user first (OK = save anyway); nothing is saved yet."""


def txt(body, key, most=200):
    return str(body.get(key) or "").strip()[:most] or None


def money(v, what):
    try:
        n = Decimal(str(v if v not in (None, "") else 0).replace(",", "").strip())
        if not n.is_finite() or n < 0 or n > 1000000:
            raise InvalidOperation
        return n.quantize(Decimal("0.01"))
    except InvalidOperation:
        raise Wrong(f"{what} is not a correct amount.")


def day(v, what):
    try:
        return datetime.strptime(str(v), "%Y-%m-%d").date() if v else None
    except ValueError:
        raise Wrong(f"{what} is not a correct date.")


def whole(v):
    """Whole number from the page, or None"""
    s = str(v if v is not None else "").strip()
    return int(s) if re.fullmatch(r"[0-9]{1,18}", s) else None


# Sales channels in both forms (2026-12-17, user's screenshot of the new order: "just keep these marked only", then
# "same four in customer form too"). fragrantsouq.com = web_uae, the channel of all website orders from Airtable
CHANNELS = [("amazon_ae", "Amazon"), ("web_uae", "fragrantsouq.com"), ("trendyol", "Trendyol"), ("whatsapp", "WhatsApp")]


def channel_of(code):
    if code and code not in dict(CHANNELS):
        raise Wrong("Please choose a sales channel from the list.")
    return code


def save(work, perm):
    """Runs work(cur, body) and saves. Everything is saved together, or nothing. perm = the permission needed."""
    if not can(perm):
        return jsonify({"ok": False, "error": "Your role does not allow this."}), 403
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify({"ok": False, "error": "Nothing was sent."}), 400
    conn = _hooks["connect"]()
    try:
        cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        answer = work(cur, body)
        conn.commit()
        return jsonify({"ok": True, **answer})
    except AskFirst as ex:                                       # QA-4: the page asks, then sends again with confirmed
        conn.rollback()
        return jsonify({"ok": False, "confirm": str(ex)}), 409
    except Wrong as ex:
        conn.rollback()
        return jsonify({"ok": False, "error": str(ex)}), 400
    except psycopg2.errors.UniqueViolation:                      # two people saved the same one at the same moment
        conn.rollback()
        return jsonify({"ok": False, "error": "This was saved already by someone else. Please check the list."}), 409
    except Exception as ex:
        conn.rollback()
        log(f"[CRM-NEW] ERROR {type(ex).__name__}: {ex}")
        return jsonify({"ok": False, "error": "Could not save, nothing was changed. " + str(ex)[:150]}), 500
    finally:
        conn.close()


FORM_CSS = """<style>
 .form{display:grid;grid-template-columns:repeat(auto-fill,minmax(240px,1fr));gap:14px 18px}
 .form label,.lab{display:block;color:var(--muted);font-size:14px} .wide{grid-column:1/-1}
 .form input,.form select,.form textarea,.find input,.line input{width:100%;margin-top:5px;background:var(--bg);color:var(--text);
   border:1px solid var(--line);border-radius:10px;padding:11px 12px;font-size:16px;font-family:inherit;color-scheme:dark}
 .card h2{margin:0 0 12px;font-size:18px} .card button.x{background:none;border:0;color:var(--gold);cursor:pointer;font-size:15px;padding:10px 0}
 .hits{border:1px solid var(--line);border-radius:10px;margin-top:6px;max-height:300px;overflow:auto} .hits:empty{display:none}
 .hits button{display:block;width:100%;text-align:left;background:none;color:var(--text);border:0;border-bottom:1px solid var(--line);
   padding:11px 12px;font-size:15px;cursor:pointer} .hits button:hover,.hits button:focus{background:var(--line)}
 .hits div{padding:11px 12px;color:var(--muted)}
 .line{display:grid;grid-template-columns:1fr 80px 120px 100px 70px;gap:10px;align-items:end;border-top:1px solid var(--line);padding:12px 0}
 .line .name{align-self:center;overflow-wrap:anywhere} .line .sum{padding-bottom:12px;text-align:right}
 @media(max-width:640px){.line{grid-template-columns:1fr 1fr} .line .name{grid-column:1/-1}}
 .toshop{display:flex;align-items:center;gap:10px;margin-top:16px;cursor:pointer;flex-wrap:wrap} .toshop[hidden]{display:none}
 .toshop small{color:var(--muted)} .toshop input{width:20px;height:20px;accent-color:#f2d675}
 .save{display:flex;gap:16px;align-items:center;flex-wrap:wrap} .save button{border:0;cursor:pointer;font-size:16px;min-height:48px}
 .save button:disabled{opacity:.6} #said{overflow-wrap:anywhere} #said.bad{color:var(--red)}
 .save a.cancel{margin-left:auto;color:var(--text);text-decoration:none;border:1px solid var(--line);border-radius:12px;
   padding:12px 22px;font-weight:600;min-height:48px;box-sizing:border-box;display:inline-flex;align-items:center}
 .save a.cancel:hover,.save a.cancel:focus{border-color:var(--gold);color:var(--gold)}
</style>"""

# CANCEL (2026-12-18, user: "add cancel button opposite to save in both orders and customers"): a Cancel button at the
# other end of the Save row of both forms; it goes back to the list (or to the new order) and saves nothing.

# used by both forms: send the form, show the answer
SEND_JS = """
  function send(url, body, button, done) {
    var said = document.getElementById("said");
    button.disabled = true; said.className = ""; said.textContent = "Saving...";
    fetch(url, {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)})
      .then(function (r) { return r.json(); })
      .then(function (d) {
        // QA FIX QA-4 (2026-12-18): the server asks first (e.g. same mail id as another customer) -> OK = send again
        if (!d.ok && d.confirm) {
          if (window.confirm(d.confirm + "\\n\\nOK = save anyway, Cancel = do not save")) {
            body.confirmed = "1"; console.log("[CRM-NEW] confirmed:", d.confirm); send(url, body, button, done);
          } else { said.className = "bad"; said.textContent = "Not saved."; button.disabled = false; }
          return;
        }
        if (!d.ok) throw new Error(d.error); said.textContent = "Saved"; console.log("[CRM-NEW] saved", d); done(d); })
      .catch(function (x) { said.className = "bad"; said.textContent = "Not saved: " + x.message; button.disabled = false; });
  }
"""


# ============================================================ SECTION 2: new customer
CUSTOMER_HTML = TOP_HTML + FORM_CSS + """
<div class="info"><a href="{{ '/orders/new' if for_order else '/customers' }}">← {{ 'Back to the new order' if for_order else 'All customers' }}</a></div>
<form id="f">
<div class="card"><div class="form">
  <label>Customer name *<input name="name" maxlength="200" required autocomplete="off"></label>
  <label>WhatsApp no<input name="phone" maxlength="30" inputmode="tel" autocomplete="off" placeholder="050 123 4567 or +44..."></label>
  <label>Contact number 2<input name="phone2" maxlength="30" inputmode="tel" autocomplete="off"></label>
  <label>Mail id<input name="email" type="email" maxlength="200" autocomplete="off"></label>
  <label class="wide">Address<textarea name="address" rows="2" maxlength="500"></textarea></label>
  <label>Acquired sales channel<select name="acquired"><option value="">-</option>
    {% for k, v in channels %}<option value="{{ k }}">{{ v }}</option>{% endfor %}</select></label>
  <label>Loyalty points<input name="points" type="number" min="0" max="10000000" step="1" value="0"></label>
  <label>Tag (several: put a comma between)<input name="tags" maxlength="200" autocomplete="off" list="taglist"></label>
  <label>Sales channel customer id<input name="channel_id" maxlength="200" autocomplete="off"></label>
</div><datalist id="taglist">{% for t in all_tags %}<option value="{{ t }}">{% endfor %}</datalist></div>
<div class="save"><button class="pbtn" type="submit">Save customer</button><span id="said" role="status"></span>
  <a class="cancel" href="{{ '/orders/new' if for_order else '/customers' }}">Cancel</a></div>
</form>
<script>""" + SEND_JS + """
  document.getElementById("f").addEventListener("submit", function (e) {
    e.preventDefault();
    var body = {}; new FormData(this).forEach(function (v, k) { body[k] = v; });
    send("/customers/new", body, this.querySelector("button"), function (d) {
      location.href = {{ 'true' if for_order else 'false' }} ? "/orders/new?customer=" + d.id : "/customers/" + d.id;
    });
  });
</script></div></body></html>"""


@crm_new_bp.get("/customers/new")
def customer_form():
    conn = _hooks["connect"]()
    try:
        cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        cur.execute("SELECT DISTINCT unnest(tags) AS t FROM crm.customers ORDER BY 1")
        tags = [r["t"] for r in cur.fetchall()]
        return show(CUSTOMER_HTML, cur, "Create new customer", channels=CHANNELS, all_tags=tags,
                    for_order=request.args.get("for") == "order")
    finally:
        conn.close()


# PRODUCTION (2027-01-01, user: "for phone numbers cant we do anything for this error" + "yes build number check and edit number
# in test"): 9744089283 typed without +91 was saved as the Qatar number +974 4089283 and Shopify refused it ("Phone is invalid").
# country code -> (country, the digits after the code). Other countries: only the general length (newdb.phone_e164).
NUMBERS = {"971": ("UAE", r"5\d{8}|[234679]\d{7}"), "974": ("Qatar", r"\d{8}"), "965": ("Kuwait", r"\d{8}"),
           "968": ("Oman", r"\d{8}"), "973": ("Bahrain", r"\d{8}"), "966": ("Saudi Arabia", r"\d{9}"), "91": ("India", r"\d{10}")}


def read_number(b, key, what, old=None):
    """A phone number typed in a form -> +971501234567, None when empty; a clear text when it is not a full number.
    Only for numbers typed here: orders, WhatsApp and the Airtable copy keep reading numbers as before."""
    from newdb import ARABIC_DIGITS, phone_e164                   # the same reading of numbers as the Airtable copy
    raw = txt(b, key, 30)
    p = phone_e164(raw)
    if not raw or raw == old:                                     # not changed: an old number is not checked again
        return p
    typed = raw.translate(ARABIC_DIGITS)
    digits = re.sub(r"\D", "", typed)
    like = f"+91 {digits[:5]} {digits[5:]}" if re.fullmatch(r"[6-9]\d{9}", digits) else "+91 98765 43210"
    help_ = f"For a number outside the UAE type + and the country code, for example {like} (India)."
    if not p:
        raise Wrong(f"{what} cannot be read. Write it like 050 123 4567. {help_}")
    if p == "+" + digits and len(digits) <= 10 and not typed.startswith(("+", "00")):
        raise Wrong(f"{what} {raw} has no country code. {help_}")
    for code, (country, rest) in NUMBERS.items():
        if p.startswith("+" + code) and not re.fullmatch(rest, p[len(code) + 1:]):
            raise Wrong(f"{what} {p} is not a full {country} number. Please check the digits. {help_}")
    return p


def number_is_free(cur, p, cid=None):
    """One WhatsApp number = one customer."""
    cur.execute("SELECT name FROM crm.customers WHERE phone_e164 = %s AND id IS DISTINCT FROM %s", (p, cid))
    r = cur.fetchone()
    if r:
        raise Wrong(f"{p} already belongs to the customer {r['name'] or '(no name)'}.")


def add_customer(cur, b):
    name = txt(b, "name")
    if not name:
        raise Wrong("Please type the customer name.")
    p1, p2 = read_number(b, "phone", "WhatsApp no"), read_number(b, "phone2", "Contact number 2")
    if p1:
        number_is_free(cur, p1)
    email = txt(b, "email")
    if email and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        raise Wrong("Mail id is not a correct email address.")
    # QA FIX QA-4 (2026-12-18, user: "fix QA-3 and QA-2 and qa 4"): the same mail id as another customer is not saved
    # silently any more - the page asks first (OK = save anyway, e.g. a family sharing one mail id)
    if email and str(b.get("confirmed")) != "1":
        cur.execute("SELECT name FROM crm.customers WHERE lower(email::text) = lower(%s) ORDER BY id LIMIT 1", (email,))
        r = cur.fetchone()
        if r:
            log(f"[CRM-NEW] {g.get('user')}: mail id {email} already belongs to {r['name']!r} -> asking first")
            raise AskFirst(f"The mail id {email} already belongs to the customer {r['name'] or '(no name)'}.")
    points = whole(b.get("points") or 0)
    if points is None or points > 10000000:
        raise Wrong("Loyalty points must be a whole number.")
    tags = list(dict.fromkeys(t.strip() for t in (txt(b, "tags") or "").split(",") if t.strip()))
    # 2026-12-17, user: "why 2 sales channel" -> one list only: the id belongs to the acquired sales channel
    ext, ext_ch = txt(b, "channel_id"), channel_of(txt(b, "acquired"))
    if ext and not ext_ch:
        raise Wrong("Please choose the acquired sales channel: the sales channel customer id belongs to it.")
    if ext:
        cur.execute("""SELECT c.name FROM crm.customer_identities i JOIN crm.customers c ON c.id = i.customer_id
                       WHERE i.channel_code = %s AND i.external_id = %s""", (ext_ch, ext))
        r = cur.fetchone()
        if r:
            raise Wrong(f"The sales channel customer id {ext} already belongs to {r['name'] or '(no name)'}.")
    row = {"name": name, "phone_e164": p1, "phone2_e164": p2, "email": email, "address_line": txt(b, "address", 500),
           "acquired_channel": ext_ch, "loyalty_points": points, "tags": tags}
    cur.execute("""INSERT INTO crm.customers (name, phone_e164, phone2_e164, email, address_line, acquired_channel,
                                              loyalty_points, tags, created_by)
                   VALUES (%(name)s, %(phone_e164)s, %(phone2_e164)s, %(email)s, %(address_line)s, %(acquired_channel)s,
                           %(loyalty_points)s, %(tags)s::text[], %(by)s) RETURNING id""", {**row, "by": g.get("user")})
    cid = cur.fetchone()["id"]
    if ext:
        cur.execute("INSERT INTO crm.customer_identities (customer_id, channel_code, external_id) VALUES (%s, %s, %s)",
                    (cid, ext_ch, ext))
    audit.write(cur, "crm.customers", cid, None, {**row, "tags": ", ".join(tags),
                                                  "sales_channel_customer_id": f"{ext_ch}: {ext}" if ext else None})
    log(f"[CRM-NEW] {g.get('user')} created customer {cid}")
    return {"id": cid}


@crm_new_bp.post("/customers/new")
def customer_save():
    return save(add_customer, "customers.create")


def remove_customer(cur, b):
    """Remove button on a customer card (2026-12-17, user: "add remove button in each customer card").
    A customer with orders is not removed (the orders would lose their customer). The WhatsApp messages of the customer
    are removed too. The Change history row keeps the details; copying from Airtable reads it and does not bring the
    customer back (newdb.copy_customers), unless the customer has an order there."""
    cid = whole(b.get("id"))
    cur.execute("""SELECT name, phone_e164, phone2_e164, email::text AS email, address_line, acquired_channel, loyalty_points,
                          array_to_string(tags, ', ') AS tags, notes, airtable_id
                     FROM crm.customers WHERE id = %s FOR UPDATE""", (cid,))
    r = cur.fetchone()
    if not r:
        raise Wrong("This customer is not in the list any more. Please refresh the page.")
    cur.execute("SELECT count(*) AS n FROM sales.orders WHERE customer_id = %s", (cid,))
    n = cur.fetchone()["n"]
    if n:
        raise Wrong(f"{r['name'] or 'This customer'} has {n} order{'' if n == 1 else 's'}, so it cannot be removed.")
    cur.execute("SELECT count(*) AS n FROM crm.leads WHERE customer_id = %s", (cid,))
    chats = cur.fetchone()["n"]
    if not audit.write(cur, "crm.customers", cid, {**r, "messages_removed": chats}, None):
        raise Wrong("The change history could not be written, so nothing was removed. Please try again.")
    cur.execute("DELETE FROM crm.customers WHERE id = %s", (cid,))
    log(f"[CRM-NEW] {g.get('user')} removed customer {cid} and {chats} messages")
    return {"id": cid}


@crm_new_bp.post("/customers/remove")
def customer_remove():
    return save(remove_customer, "customers.delete")


def rename_customer(cur, b):
    """"Edit name" on the Customers page (2026-12-31, user: "add edit customer name option in customers.first do in test").
    Only the name in our database changes, not in Shopify / Airtable. The Change history row also tells the Airtable copy
    to keep this name (newdb.copy_customers), so without that row nothing is saved."""
    cid, name = whole(b.get("id")), " ".join((txt(b, "name") or "").split())
    if not name:
        raise Wrong("Please type the customer name.")
    cur.execute("SELECT name FROM crm.customers WHERE id = %s FOR UPDATE", (cid,))
    r = cur.fetchone()
    if not r:
        raise Wrong("This customer is not in the list any more. Please refresh the page.")
    if name != r["name"]:
        cur.execute("UPDATE crm.customers SET name = %s, updated_at = now() WHERE id = %s", (name, cid))
        if not audit.write(cur, "crm.customers", cid, {"name": r["name"]}, {"name": name}):
            raise Wrong("The change history could not be written, so the name was not changed. Please try again.")
        log(f"[CRM-NEW] {g.get('user')} changed the name of customer {cid}")
    return {"id": cid, "name": name}


@crm_new_bp.post("/customers/name")
def customer_rename():
    return save(rename_customer, "customers.edit")


def change_number(cur, b):
    """"Edit number" on the Customers page (2027-01-01, user: "yes build number check and edit number in test"): WhatsApp no and
    Contact number 2. Only in our database, not in Shopify / Airtable. As with the name, the Change history row tells the
    Airtable copy to keep these numbers (newdb.copy_customers), so without that row nothing is saved."""
    cid = whole(b.get("id"))
    cur.execute("SELECT name, phone_e164, phone2_e164 FROM crm.customers WHERE id = %s FOR UPDATE", (cid,))
    r = cur.fetchone()
    if not r:
        raise Wrong("This customer is not in the list any more. Please refresh the page.")
    old = {k: r[k] for k in ("phone_e164", "phone2_e164")}
    new = {"phone_e164": read_number(b, "phone", "WhatsApp no", old["phone_e164"]),
           "phone2_e164": read_number(b, "phone2", "Contact number 2", old["phone2_e164"])}
    if new == old:
        return {"id": cid}
    if new["phone_e164"] != old["phone_e164"]:
        if new["phone_e164"]:
            number_is_free(cur, new["phone_e164"], cid)
        # the WhatsApp bot finds the customer by number: a new message from the old one would make a second customer
        cur.execute("SELECT 1 FROM crm.leads WHERE customer_id = %s AND source = 'whatsapp' LIMIT 1", (cid,))
        if old["phone_e164"] and old["phone_e164"] != new["phone2_e164"] and cur.fetchone() and str(b.get("confirmed")) != "1":
            raise AskFirst(f"{r['name'] or 'This customer'} has written on WhatsApp from {old['phone_e164']}. A new message from that "
                           "number will make a new customer. (To keep it, type it as Contact number 2.)")
    cur.execute("UPDATE crm.customers SET phone_e164 = %s, phone2_e164 = %s, updated_at = now() WHERE id = %s",
                (new["phone_e164"], new["phone2_e164"], cid))
    if not audit.write(cur, "crm.customers", cid, old, new):
        raise Wrong("The change history could not be written, so the number was not changed. Please try again.")
    log(f"[CRM-NEW] {g.get('user')} changed the number of customer {cid}")
    return {"id": cid}


@crm_new_bp.post("/customers/number")
def customer_number():
    return save(change_number, "customers.edit")


# ============================================================ SECTION 3: new order
ORDER_HTML = TOP_HTML + FORM_CSS + """
<div class="info"><a href="/orders">← All orders</a></div>
<form id="f">
<div class="card"><h2>Customer</h2>
  <div id="cust" hidden><b id="custname"></b> &nbsp; <button type="button" class="x" id="change">Change</button></div>
  <div class="find" id="custfind"><label class="lab">Search name or phone<input id="cq" autocomplete="off"></label>
    <div class="hits" id="chits"></div>
    {% if can('customers.create') %}<p class="cust">Not in the list? <a href="/customers/new?for=order">Create new customer</a></p>{% endif %}</div>
</div>
<div class="card"><h2>Products *</h2>
  <div class="find"><label class="lab">Search SKU, product or bundle<input id="pq" autocomplete="off"></label>
    <div class="hits" id="phits"></div></div>
  <div id="lines" style="margin-top:12px"></div>
</div>
<div class="card"><h2>Order details</h2><div class="form">
  <label>Sales channel *<select name="channel" required><option value="">Choose...</option>
    {% for k, v in channels %}<option value="{{ k }}">{{ v }}</option>{% endfor %}</select></label>
  <label>Order date *<input name="order_date" type="date" required value="{{ today }}"></label>
  <label>Shipping date (ship by)<input name="ship_by" type="date"></label>
  <label>Channel order ID<input name="external_id" maxlength="100" autocomplete="off"></label>
  <label>Shopify order no<input name="shopify_no" maxlength="50" autocomplete="off"></label>
  <label>Payment status<select name="payment">{% for k, v in payments %}<option value="{{ k }}">{{ v }}</option>{% endfor %}</select></label>
  <label>Payment reference<input name="reference" maxlength="200" autocomplete="off"></label>
  <label>Shipping status<select name="shipping">{% for k, v in shippings %}<option value="{{ k }}">{{ v }}</option>{% endfor %}</select></label>
  <label>Shipping charge (AED)<input name="ship_charge" id="ship" type="number" min="0" step="0.01" value="0"></label>
</div>
{% if to_shopify %}<label class="toshop" id="toshop" hidden><input type="checkbox" id="shopbox" checked> Also create in Shopify
  <small>({{ store }}: the stock goes down, no email to the customer)</small></label>{% endif %}
</div>
<div class="save"><button class="pbtn" type="submit">Save order</button>
  <span class="total">Total <span id="total">0.00</span> AED</span><span id="said" role="status"></span>
  <a class="cancel" href="/orders">Cancel</a></div>
<p class="cust" id="where">Saved on this website only: nothing is created in Shopify and the stock does not change.</p>
</form>
<script>""" + SEND_JS + """
  var customer = null, lines = [], $ = function (id) { return document.getElementById(id); };
  function el(tag, cls, text) { var e = document.createElement(tag); if (cls) e.className = cls; if (text) e.textContent = text; return e; }
  function choose(c) {
    customer = c; $("cust").hidden = !c; $("custfind").hidden = !!c; $("chits").textContent = "";
    if (c) $("custname").textContent = c.label;
  }
  $("change").onclick = function () { choose(null); $("cq").focus(); };
  function finder(input, box, what, pick) {                  // search while typing
    var wait, last = 0;
    input.addEventListener("keydown", function (e) { if (e.key === "Enter") e.preventDefault(); });
    input.addEventListener("input", function () {
      clearTimeout(wait); var q = input.value.trim(), mine = ++last;
      if (q.length < 2) { box.textContent = ""; return; }
      wait = setTimeout(function () {
        fetch("/orders/find?what=" + what + "&q=" + encodeURIComponent(q)).then(function (r) { return r.json(); }).then(function (d) {
          if (mine !== last) return;
          box.textContent = "";
          if (!d.found.length) box.appendChild(el("div", "", "Nothing found."));
          d.found.forEach(function (x) {
            var b = el("button", "", x.label + (x.price ? "  -  " + x.price + " AED" : "")); b.type = "button";
            b.onclick = function () { box.textContent = ""; input.value = ""; pick(x); };
            box.appendChild(b);
          });
        }).catch(function () { if (mine === last) { box.textContent = ""; box.appendChild(el("div", "", "Search did not work, please try again.")); } });
      }, 250);
    });
  }
  function sums() {
    var t = Number($("ship").value) || 0;
    lines.forEach(function (l) { var s = (Number(l.q.value) || 0) * (Number(l.p.value) || 0); l.s.textContent = s.toFixed(2); t += s; });
    $("total").textContent = t.toFixed(2);
  }
  finder($("cq"), $("chits"), "customer", choose);
  finder($("pq"), $("phits"), "product", function (p) {
    var same = lines.filter(function (l) { return l.kind === p.kind && l.id === p.id; })[0];
    if (same) { same.q.value = Number(same.q.value) + 1; sums(); return; }       // the same product again = 1 more
    var l = {kind: p.kind, id: p.id}, row = el("div", "line");
    function box(label, value, step, min) {
      var w = el("label", "lab", label), i = el("input"); i.type = "number"; i.min = min; i.step = step; i.required = true;
      i.value = value; i.oninput = sums; w.appendChild(i); row.appendChild(w); return i;
    }
    row.appendChild(el("div", "name", p.label));
    l.q = box("Qty", 1, 1, 1); l.p = box("Price (AED)", p.price || "", 0.01, 0);
    l.s = row.appendChild(el("div", "sum"));
    var x = row.appendChild(el("button", "x", "Remove")); x.type = "button";
    x.onclick = function () { lines.splice(lines.indexOf(l), 1); row.remove(); sums(); };
    lines.push(l); $("lines").appendChild(row); sums();
  });
  $("ship").oninput = sums;
  // Also create in Shopify (order_to_shopify.py, 2027-01-01): only for fragrantsouq.com. key = this order is never made twice
  var key, form = $("f");
  function newKey() { key = "cs-" + Date.now().toString(36) + (Math.random().toString(36) + "00000000000").slice(2, 13); }
  newKey();
  window.addEventListener("pageshow", function (e) { if (e.persisted) newKey(); });      // Back button = a new order
  function toShopify() { return !!$("toshop") && !$("toshop").hidden && $("shopbox").checked; }
  function where() {
    if ($("toshop")) $("toshop").hidden = form.channel.value !== "web_uae" || !!(form.external_id.value.trim() || form.shopify_no.value.trim());
    $("where").textContent = toShopify() ? "Created in Shopify first, then saved on this website."
      : "Saved on this website only: nothing is created in Shopify and the stock does not change.";
  }
  form.addEventListener("input", where); form.addEventListener("change", where); where();
  {% if chosen %}choose({{ chosen|tojson }});{% endif %}
  $("f").addEventListener("submit", function (e) {
    e.preventDefault();
    var body = {}; new FormData(this).forEach(function (v, k) { body[k] = v; });
    body.customer = customer && customer.id;
    body.lines = lines.map(function (l) { return {kind: l.kind, id: l.id, qty: l.q.value, price: l.p.value}; });
    if (!lines.length) { $("said").className = "bad"; $("said").textContent = "Please add a product."; $("pq").focus(); return; }
    if (toShopify()) { body.to_shopify = true; body.key = key; }
    if (!customer && !confirm("No customer is chosen. Save the order without a customer?")) return;
    send("/orders/new", body, this.querySelector("button[type=submit]"), function (d) {
      location.href = "/orders?q=" + encodeURIComponent(d.order_number);
    });
  });
</script></div></body></html>"""


def customer_label(r):
    return " · ".join(x for x in (r["name"] or "(no name)", r["phone"]) if x)


@crm_new_bp.get("/orders/new")
def order_form():
    conn = _hooks["connect"]()
    try:
        cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        chosen, cid = None, whole(request.args.get("customer"))
        if cid is not None:
            cur.execute("SELECT id, name, phone_e164 AS phone FROM crm.customers WHERE id = %s", (cid,))
            r = cur.fetchone()
            chosen = {"id": r["id"], "label": customer_label(r)} if r else None
        return show(ORDER_HTML, cur, "Create new order", "crm-orders", channels=CHANNELS, chosen=chosen,
                    to_shopify=order_to_shopify.possible(), store="fragrantsouq.com",
                    today=datetime.now(timezone(timedelta(hours=4))).date().isoformat(),        # UAE day
                    payments=[(k, v[0]) for k, v in PAYMENT.items()], shippings=[(k, v[0]) for k, v in SHIPPING.items()])
    finally:
        conn.close()


@crm_new_bp.get("/orders/find")
def order_find():
    """?what=customer|product&q=... -> the first 20 found. Product: every typed word must be in the SKU or name."""
    q, found = (request.args.get("q") or "").strip()[:100], []
    if len(q) < 2:
        return jsonify({"found": []})
    conn = _hooks["connect"]()
    try:
        cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        if request.args.get("what") == "customer":
            digits = re.sub(r"\D", "", q).lstrip("0") if re.fullmatch(r"[\d\s()+-]+", q) else ""
            cur.execute("""SELECT id, name, phone_e164 AS phone FROM crm.customers
                           WHERE name ILIKE %s OR (%s <> '' AND phone_e164 LIKE %s)
                           ORDER BY last_order_at DESC NULLS LAST, id DESC LIMIT 20""", (like(q), digits, "%" + digits + "%"))
            found = [{"id": r["id"], "label": customer_label(r)} for r in cur.fetchall()]
        else:
            ws = q.split()[:8]
            cur.execute(f"""
                SELECT * FROM (
                  SELECT 'product' AS kind, p.id, p.sku, p.product_name AS title, pl.price FROM core.products p
                    LEFT JOIN core.product_listings pl ON pl.product_id = p.id AND pl.channel_code = 'web_uae'
                   WHERE p.deleted_at IS NULL
                  UNION ALL SELECT 'bundle', b.id, b.sku, b.title, NULL FROM sales.bundles b) x
                WHERE {' AND '.join(["(sku || ' ' || title) ILIKE %s"] * len(ws))}
                ORDER BY (lower(sku) = lower(%s)) DESC, title LIMIT 20""", [like(w) for w in ws] + [q])
            found = [{"kind": r["kind"], "id": r["id"], "label": f"{r['sku']} · {r['title']}",
                      "price": f"{r['price']:.2f}" if r["price"] else ""} for r in cur.fetchall()]
    finally:
        conn.close()
    return jsonify({"found": found})


def customer_totals(cur, cid):
    """Number of orders, spent, first and last order of one customer: same rule as the Airtable copy."""
    if cid:
        cur.execute("""UPDATE crm.customers c SET first_order_at = s.first_at, last_order_at = s.last_at, orders_count = s.n,
                              total_spent = s.spent
                         FROM (SELECT min(order_date) first_at, max(order_date) last_at, count(*) n, COALESCE(sum(total), 0) spent
                                 FROM sales.orders WHERE customer_id = %s AND payment_status <> 'voided'
                                  AND fulfillment_status <> 'cancelled') s WHERE c.id = %s""", (cid, cid))


def next_order_number(cur):
    """Next plain order number (highest number + 1, also counting removed orders, so a number is never used twice).
    Also used by the orders that come straight from Shopify (shopify_in.py). 2026-12-29: was N-1, N-2 ..."""
    cur.execute("SELECT pg_advisory_xact_lock(hashtext('crm-new-order-number'))")      # one at a time = no number twice
    cur.execute("""SELECT COALESCE(max(no::bigint), 0) + 1 AS n
                     FROM (SELECT order_number AS no FROM sales.orders
                           UNION ALL SELECT old_values->>'order_number' FROM ops.audit_log      -- number of a removed order
                                      WHERE table_name = 'sales.orders' AND action = 'delete') x
                    WHERE no ~ '^[0-9]{1,9}$'""")
    r = cur.fetchone()
    return str(r["n"] if isinstance(r, dict) else r[0])


def number_waiting_orders(cur):
    """2026-12-29 (user: "no need of airtable"): orders still called N-... (made before this change, or a
    Shopify order that waited for Airtable's Order #) get the next plain number, oldest first. Written in Change history.
    Runs with the 15-minute automatic copy (newdb.py); nothing to do once no N- order is left."""
    cur.execute("SELECT id, order_number FROM sales.orders WHERE order_number ~ '^N-[0-9]+$' ORDER BY id")
    rows = [(r["id"], r["order_number"]) if isinstance(r, dict) else (r[0], r[1]) for r in cur.fetchall()]
    done = []
    for oid, old in rows:
        new = next_order_number(cur)
        cur.execute("UPDATE sales.orders SET order_number = %s, updated_at = now() WHERE id = %s", (new, oid))
        audit.write(cur, "sales.orders", oid, {"order_number": old}, {"order_number": new}, by="automatic")
        done.append(f"{old} -> {new}")
    return {"renumbered": done} if done else {"renumbered": 0}


def in_shopify(cur, b, channel, ext, ordered, pay, shipping, cid, lines, ship_charge, subtotal):
    """"Also create in Shopify" is ticked (order_to_shopify.py, 2027-01-01) -> {"ext", "name", "note"} of the new Shopify order,
    or {"id", "order_number"} when this order is saved already (a second click)."""
    key = str(b.get("key") or "")
    if not order_to_shopify.KEY.fullmatch(key):
        raise Wrong("Please refresh the page and try again.")
    if channel != "web_uae":
        raise Wrong("Only orders of fragrantsouq.com can be created in Shopify.")
    if ext or txt(b, "shopify_no"):
        raise Wrong("This order has a Shopify number already, so it is not created in Shopify again. Please take the tick off "
                    "Also create in Shopify.")
    order_to_shopify.lock(cur, key)
    cur.execute("""SELECT id, order_number FROM sales.orders WHERE created_at > now() - interval '2 days'
                      AND (raw->'to_shopify'->>'key' = %s OR raw->'shopify'->>'source_identifier' = %s)""", (key, key))
    r = cur.fetchone()
    if r:
        return {"id": r["id"], "order_number": r["order_number"]}
    if ordered != datetime.now(timezone(timedelta(hours=4))).date():
        raise Wrong("Shopify gives a new order today's date. Please choose today as the order date, or take the tick off Also "
                    "create in Shopify.")
    if pay not in ("pending", "paid"):
        raise Wrong("For an order in Shopify the payment status must be Pending or Paid.")
    if shipping != "unfulfilled":
        raise Wrong("For an order in Shopify please leave the shipping status on New, then click Mark as fulfilled on the order.")
    for x in lines:
        if x[1]:
            raise Wrong(f"{x[2]} is a bundle. An order with a bundle cannot be created in Shopify from here. Please take the tick "
                        "off Also create in Shopify.")
    need = {}                                                    # the same product twice = the stock of both together
    for x in lines:
        need[x[2]] = need.get(x[2], 0) + x[4]
    if len(need) < len(lines):
        raise Wrong("The same product is in this order twice. Please use one line with the full quantity.")
    oid, name = order_to_shopify.create(cur, key, cid, [(x[2], x[4], x[5]) for x in lines], ship_charge, subtotal + ship_charge, pay)
    # Shopify's own message may have saved it after a first try whose answer got lost
    cur.execute("SELECT id, order_number FROM sales.orders WHERE channel_code = %s AND external_order_id = %s", (channel, oid))
    r = cur.fetchone()
    if r:
        return {"id": r["id"], "order_number": r["order_number"]}
    return {"ext": oid, "name": name, "note": {"key": key, "by": g.get("user"),
                                               "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}}


def add_order(cur, b):
    channel = txt(b, "channel")
    if channel not in dict(CHANNELS):
        raise Wrong("Please choose the sales channel.")
    ordered, ship_by = day(b.get("order_date"), "Order date"), day(b.get("ship_by"), "Shipping date")
    if not ordered or ordered < date(2015, 1, 1):
        raise Wrong("Please choose the order date.")
    pay, shipping = str(b.get("payment")), str(b.get("shipping"))
    if pay not in PAYMENT or shipping not in SHIPPING:
        raise Wrong("Please choose the payment status and the shipping status.")
    cid = whole(b.get("customer"))
    if b.get("customer"):
        cur.execute("SELECT 1 FROM crm.customers WHERE id = %s", (cid,))
        if not cur.fetchone():
            raise Wrong("This customer does not exist any more.")
    lines, given = [], b.get("lines")
    if not isinstance(given, list) or not 1 <= len(given) <= 100:
        raise Wrong("Please add a product.")
    for ln in given:
        ln = ln if isinstance(ln, dict) else {}
        pid, qty, bundle = whole(ln.get("id")), whole(ln.get("qty")), ln.get("kind") == "bundle"
        if bundle:
            cur.execute("SELECT sku, title FROM sales.bundles WHERE id = %s", (pid,))
        else:
            cur.execute("SELECT sku, product_name AS title FROM core.products WHERE id = %s AND deleted_at IS NULL", (pid,))
        r = cur.fetchone()
        if not r:
            raise Wrong("A product of this order does not exist any more.")
        if not qty or qty > 10000:
            raise Wrong(f"Qty of {r['sku']} must be a whole number, 1 or more.")
        if ln.get("price") is None or str(ln["price"]).strip() == "":
            raise Wrong(f"Please type the price of {r['sku']}.")
        price = money(ln["price"], f"Price of {r['sku']}")
        lines.append((None if bundle else pid, pid if bundle else None, r["sku"], r["title"], qty, price, price * qty))
    ext = txt(b, "external_id", 100)
    if ext:
        cur.execute("SELECT order_number FROM sales.orders WHERE channel_code = %s AND external_order_id = %s", (channel, ext))
        r = cur.fetchone()
        if r:
            raise Wrong(f"Channel order ID {ext} is already on order {r['order_number']}.")
    ship_charge = money(b.get("ship_charge"), "Shipping charge")
    subtotal = sum(x[6] for x in lines)
    if subtotal + ship_charge >= 10 ** 9:
        raise Wrong("The order total is too high.")
    made = {}
    if b.get("to_shopify") is True:                               # order_to_shopify.py, 2027-01-01 (before the order number is
        made = in_shopify(cur, b, channel, ext, ordered, pay, shipping, cid, lines, ship_charge, subtotal)   # taken: others need not wait)
        if "order_number" in made:
            return made
        ext = made["ext"]
    number = next_order_number(cur)
    row = {"order_number": number, "channel_code": channel, "external_order_id": ext, "shopify_order_no": made.get("name") or txt(b, "shopify_no", 50),
           "customer_id": cid, "order_date": f"{ordered} 00:00:00+04", "ship_by": ship_by, "subtotal": subtotal,
           "shipping_charged": ship_charge, "total": subtotal + ship_charge, "payment_status": pay, "fulfillment_status": shipping}
    cur.execute("""INSERT INTO sales.orders (order_number, channel_code, external_order_id, shopify_order_no, customer_id, order_date,
                                             ship_by, subtotal, shipping_charged, total, payment_status, fulfillment_status, raw)
                   VALUES (%(order_number)s, %(channel_code)s, %(external_order_id)s, %(shopify_order_no)s, %(customer_id)s,
                           %(order_date)s, %(ship_by)s, %(subtotal)s, %(shipping_charged)s, %(total)s, %(payment_status)s,
                           %(fulfillment_status)s, %(raw)s) RETURNING id""",
                {**row, "raw": psycopg2.extras.Json({"to_shopify": made["note"]}) if made else None})
    oid = cur.fetchone()["id"]
    psycopg2.extras.execute_values(cur, """INSERT INTO sales.order_lines (order_id, product_id, bundle_id, sku, title, qty,
                                                                          unit_price, line_total) VALUES %s""",
                                   [(oid,) + x for x in lines])
    ref = txt(b, "reference")
    if ref:                                                       # kept like on the Orders page (save_payment_reference)
        cur.execute("""INSERT INTO sales.payments (order_id, method, amount, paid_at, reference, created_by)
                       SELECT id, 'unknown', total, order_date, %s, %s FROM sales.orders WHERE id = %s""", (ref, g.get("user"), oid))
    customer_totals(cur, cid)
    audit.write(cur, "sales.orders", oid, None, {**row, "payment_reference": ref,
                                                 "products": "; ".join(f"{x[4]} x {x[2]} at {x[5]}" for x in lines)})
    log(f"[CRM-NEW] {g.get('user')} created order {number} (id {oid}), {len(lines)} lines")
    return {"id": oid, "order_number": number}


@crm_new_bp.post("/orders/new")
def order_save():
    return save(add_order, "orders.create")


def remove_order(cur, b):
    """Remove button on an order card (2026-12-17, user: "add remove button in each order card too"). Its product lines,
    charges and payment reference go too; the customer stays. The Change history row keeps the details; copying from
    Airtable reads it and does not bring the order back (newdb.copy_orders). Shopify, Airtable and stock: not changed."""
    oid = whole(b.get("id"))
    cur.execute("""SELECT order_number, channel_code, external_order_id, shopify_order_no, customer_id, order_date, ship_by, subtotal,
                          shipping_charged, total, payment_status, payment_mode, fulfillment_status, airtable_id
                     FROM sales.orders WHERE id = %s FOR UPDATE""", (oid,))
    r = cur.fetchone()
    if not r:
        raise Wrong("This order is not in the list any more. Please refresh the page.")
    cur.execute("""SELECT (SELECT string_agg(qty || ' x ' || COALESCE(sku, title) || ' at ' || unit_price, '; ' ORDER BY id)
                             FROM sales.order_lines WHERE order_id = %s) AS products,
                          (SELECT string_agg(reference, '; ' ORDER BY id) FROM sales.payments WHERE order_id = %s) AS payment_reference""",
                (oid, oid))
    if not audit.write(cur, "sales.orders", oid, {**r, **cur.fetchone()}, None):
        raise Wrong("The change history could not be written, so nothing was removed. Please try again.")
    cur.execute("DELETE FROM sales.payments WHERE order_id = %s", (oid,))
    cur.execute("UPDATE crm.leads SET converted_order_id = NULL WHERE converted_order_id = %s", (oid,))
    cur.execute("DELETE FROM sales.orders WHERE id = %s", (oid,))          # its lines and charges go with it
    customer_totals(cur, r["customer_id"])
    log(f"[CRM-NEW] {g.get('user')} removed order {r['order_number']} (id {oid})")
    return {"id": oid}


@crm_new_bp.post("/orders/remove")
def order_remove():
    return save(remove_order, "orders.delete")


def init(connect):
    """app.py gives the database connection."""
    _hooks["connect"] = connect
