"""
CRM -> Orders -> "Notify customer"  (POST /orders/notify)              TEST SITE 2026-12-30, PRODUCTION 2027-01-01
=========================================================================================================
PRODUCTION (2027-01-01, user: "message received in whatsapp, prepare notify customer for live"): same code as the test site.
Here the WhatsApp message goes to the customer of the order. Without the MSG91 settings only Shopify's email is sent.
User (2026-12-30, screenshot of Shopify's "Notify customer" switch): "in oprders add a button "Notify customer"when
someone click that automatically on Notify customer in shopify and sent whatsapp message to corresponding whatsapp number
... in the place of link add corresponding tracking link.do in test . if direct message is not possible then use MSG91".

Where: a switch in the Mark as fulfilled form (as in Shopify) and a button on every shipment that was not notified yet.
  - Shopify: sends its own shipping email (only for orders of the connected store; the TEST SITE only uses the DEV store).
  - WhatsApp: through MSG91. The WhatsApp bot can only read chats and is not touched (no direct message possible).
    WhatsApp only lets a business start a chat with an APPROVED template, so the text below must be made as a template in
    MSG91 first, with the variables {{tracking}} and {{link}}. MESSAGE is only what we keep in the customer's messages.
  - Each part is sent once: when one of them fails, the button stays and sends only the missing part. A changed carrier or
    tracking number (Edit tracking) makes it possible to notify again.
  - THE TEST SITE NEVER WRITES TO A CUSTOMER ON WHATSAPP (its database has the real customers' numbers): every message goes
    to WHATSAPP_TEST_NUMBER; without that setting nothing is sent.

Render -> Environment: MSG91_AUTHKEY, MSG91_NUMBER (our WhatsApp number in MSG91), MSG91_NAMESPACE (of the template),
MSG91_SHIPPED_TEMPLATE (its name, default order_shipped), MSG91_LANG (default en), WHATSAPP_TEST_NUMBER (test site).
Kept in the shipment (sales.orders raw -> 'shipments' -> 'notified') + crm.messages + Change history. Who: orders.edit.
"""
import os
import re
from datetime import datetime, timezone

import requests
from flask import Blueprint, g

import fulfillment
import shopify_create
from order_settings import carriers

order_notify_bp = Blueprint("order_notify", __name__)
MSG91_URL = "https://api.msg91.com/api/v5/whatsapp/whatsapp-outbound-message/bulk/"
MESSAGE = """Hello, this is Mohammed from Fragrantsouq.com.

Your perfume has been shipped. The tracking number is {tracking}. You can track your order here:
{link}

Thank you for shopping with us. Please feel free to contact me if you need any assistance. \U0001F60A"""


def log(*a):
    """Print to the Render log (lines start with [NOTIFY]). Never the whole phone number, never the MSG91 key."""
    print(*a, flush=True)


def env(name, default=""):
    return os.environ.get(name, default).strip()


def message_parts(known, s):
    """(tracking numbers, tracking links) for the message; a clear text when something is missing."""
    from crm_new import Wrong
    if not s.get("tracking"):
        raise Wrong("There is no tracking number yet. Please add it with Edit tracking first.")
    if not s.get("carrier"):
        raise Wrong("No shipping carrier is chosen for this shipment. Please click Edit tracking, choose the carrier and "
                    "Save, then click Notify customer again.")
    urls = fulfillment.carrier_urls(known, s["carrier"], s["tracking"])
    if not urls:
        raise Wrong(f"{s['carrier']} has no tracking link. Please add it in Settings, Orders.")
    return ", ".join(s["tracking"]), " , ".join(dict.fromkeys(urls))


# ============================================================ SECTION 1: Shopify
def notify_shopify(s, urls):
    """(sent?, words). Shopify sends its shipping email for this fulfillment. True + words when there is nothing to do."""
    ids = s.get("shopify_ids") or []
    if not ids:
        return True, "no Shopify email (this shipment is not in the connected store)"
    if fulfillment._closed():
        return True, "no Shopify email: " + fulfillment._closed()
    t = {"numbers": s["tracking"], "urls": urls}
    if s.get("carrier"):
        t["company"] = s["carrier"]
    for i in ids:
        fulfillment._change(fulfillment.RETRACK, "fulfillmentTrackingInfoUpdate", {"id": i, "t": t, "n": True})
    return True, "Shopify notified"


# ============================================================ SECTION 2: WhatsApp (MSG91)
def send_whatsapp(phone, tracking, link):
    """(sent?, words, MSG91's id). phone = the customer's number (+9715...)."""
    test = shopify_create.TEST_SITE
    to = re.sub(r"\D", "", env("WHATSAPP_TEST_NUMBER") if test else phone or "")
    missing = [n for n in ("MSG91_AUTHKEY", "MSG91_NUMBER", "MSG91_NAMESPACE") if not env(n)]
    if test and not to:
        missing.append("WHATSAPP_TEST_NUMBER")
    if missing:
        return False, "WhatsApp not sent (not set up yet: add " + ", ".join(missing) + " in Render)", None
    if not phone:
        return False, "WhatsApp not sent (the customer has no phone number)", None
    if not 10 <= len(to) <= 15:
        return False, "WhatsApp not sent (the phone number is not correct)", None
    body = {"integrated_number": env("MSG91_NUMBER"), "content_type": "template", "payload": {
        "messaging_product": "whatsapp", "type": "template", "template": {
            "name": env("MSG91_SHIPPED_TEMPLATE", "order_shipped"),
            "language": {"code": env("MSG91_LANG", "en"), "policy": "deterministic"},
            "namespace": env("MSG91_NAMESPACE"),
            "to_and_components": [{"to": [to], "components": {
                "body_tracking": {"type": "text", "value": tracking, "parameter_name": "tracking"},
                "body_link": {"type": "text", "value": link, "parameter_name": "link"}}}]}}}
    try:
        r = requests.post(MSG91_URL, headers={"authkey": env("MSG91_AUTHKEY")}, json=body, timeout=20)
    except requests.ConnectTimeout:
        return False, "WhatsApp not sent (MSG91 did not answer, please try again)", None
    except requests.RequestException as ex:
        log(f"[NOTIFY] MSG91: {type(ex).__name__}")
        return False, "WhatsApp: no answer from MSG91, it may have been sent. Check MSG91 before trying again", None
    try:
        a = r.json()
    except ValueError:
        a = {}
    a = a if isinstance(a, dict) else {}
    log(f"[NOTIFY] MSG91 to ...{to[-4:]}: HTTP {r.status_code} {r.text[:300]}")
    if not r.ok or a.get("hasError") or str(a.get("status") or a.get("type") or "").lower() in ("fail", "failed", "error"):
        why = a.get("errors") or a.get("message") or a.get("data") or f"HTTP {r.status_code}"
        return False, f"WhatsApp not sent (MSG91: {str(why)[:150]})", None
    d = a.get("data") if isinstance(a.get("data"), dict) else {}
    return True, "WhatsApp sent to MSG91" + (f" for the test number ...{to[-4:]}" if test else ""), \
        str(a.get("request_id") or d.get("message_uuid") or "") or None


# ============================================================ SECTION 3: save
def notify(cur, b):
    """Body {"id": 12, "shipment": 0, "at": "..."}"""
    from crm_new import Wrong
    o, _ = fulfillment.read_order(cur, b)                              # locked: two clicks never send twice
    if o["fulfillment_status"] not in ("fulfilled", "partial"):
        raise Wrong("Only a shipped order can be notified. Please refresh the page.")
    shipments, s, name = fulfillment.pick_shipment(o, b)
    old = s.get("notified") or {}
    if old.get("shopify_done") and old.get("whatsapp_done"):
        raise Wrong("The customer is notified already. Please refresh the page.")
    known = carriers(cur)
    tracking, link = message_parts(known, s)
    cur.execute("""SELECT c.id, c.phone_e164 AS phone FROM sales.orders o JOIN crm.customers c ON c.id = o.customer_id
                    WHERE o.id = %s""", (o["id"],))
    customer = cur.fetchone() or {"id": None, "phone": None}

    new = {**old, "at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "by": g.get("user")}
    if not old.get("shopify_done"):
        try:
            new["shopify_done"], new["shopify"] = notify_shopify(s, fulfillment.carrier_urls(known, s["carrier"], s["tracking"]))
        except Wrong as ex:                                            # the WhatsApp message must not wait for Shopify
            new["shopify_done"], new["shopify"] = False, "Shopify not notified: " + str(ex)
    if not old.get("whatsapp_done"):
        new["whatsapp_done"], new["whatsapp"], mid = send_whatsapp(customer["phone"], tracking, link)
        if new["whatsapp_done"] and not shopify_create.TEST_SITE:      # test site: it did not go to this customer
            cur.execute("""INSERT INTO crm.messages (customer_id, channel, direction, body, template_name, provider_message_id,
                                                     delivery_status, sent_by)
                           VALUES (%s, 'whatsapp', 'out', %s, %s, %s, 'queued',
                                   (SELECT username FROM ops.users WHERE username = %s)) ON CONFLICT DO NOTHING""",
                        (customer["id"], MESSAGE.format(tracking=tracking, link=link),
                         env("MSG91_SHIPPED_TEMPLATE", "order_shipped"), mid, g.get("user")))
    s["notified"] = new
    text = f"{new['shopify']}; {new['whatsapp']}"
    fulfillment.store(cur, o, shipments, {"fulfillment_status": o["fulfillment_status"]}, ({}, {"customer_notified": f"{name}: {text}"}))
    log(f"[NOTIFY] {g.get('user')}: order {o['order_number']} (id {o['id']}) {name}: {text}")
    return {"id": o["id"], "done": bool(new["shopify_done"] and new["whatsapp_done"]), "text": text}


@order_notify_bp.post("/orders/notify")
def order_notify():
    from crm_new import save                     # permission check, database, error texts of the CRM forms
    return save(notify, "orders.edit")


# ============================================================ SECTION 4: the button (html in fulfillment.py FORM_HTML)
NOTIFY_JS = """
  function notifyCustomer(id, shipment, at) {                           // Notify customer (order_notify.py, 2026-12-30)
    return fetch("/orders/notify", {method: "POST", headers: {"Content-Type": "application/json"},
                                    body: JSON.stringify({id: id, shipment: shipment, at: at})})
      .then(function (r) { return r.json(); })
      .then(function (x) { if (!x.ok) throw new Error(x.error); if (!x.done) alert("Customer not fully notified. " + x.text); })
      .catch(function (x) { alert("Customer not notified: " + x.message); });
  }
  document.querySelectorAll(".act.notify").forEach(function (b) {
    b.onclick = function () {
      if (!confirm("Notify the customer that this shipment is on the way? Shopify sends its email and the customer gets a "
                   + "WhatsApp message with the tracking number and link." + (b.dataset.test ? "\\n\\nTEST SITE: the WhatsApp "
                   + "message goes only to the test number." : ""))) return;
      b.disabled = true; b.textContent = "Notifying...";
      notifyCustomer(b.dataset.id, b.dataset.n, b.dataset.at).then(function () { location.reload(); });
    };
  });
"""
