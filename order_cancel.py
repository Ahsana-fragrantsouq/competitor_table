"""
CRM -> Orders -> "Cancel order"  (POST /orders/cancel)                                TEST SITE 2026-12-30, PRODUCTION 2026-12-31
=============================================================================================================
PRODUCTION (2026-12-31, user: "yes prepare the first four for live without notify customer"): moved from the test site.
User (2026-12-30): "in orders add a button to cancel order near to remove button .do in test first".

Only an order that is New has the button (a shipped one: first "Cancel fulfillment"). The order stays in the list as
Cancelled. It cannot be undone (Shopify has no undo either), so the page asks first.
  - An order of fragrantsouq.com is cancelled in Shopify too (same rules as Mark as fulfilled, fulfillment.py: the TEST
    SITE only writes to the DEV store; an order that is not in that store is cancelled here only and the card says so).
    Shopify puts the stock back. NO refund is made and NO message goes to the customer: refund a paid order in Shopify.
    Shopify first: when it refuses, nothing is saved here. The Shopify app needs the scope write_orders.
  - Other channels: cancelled here only; Amazon, Trendyol and the stock are not changed.
  - A later Shopify / Amazon message that still says "not shipped" does not undo it (fulfillment.keep_status).
Kept in sales.orders: fulfillment_status 'cancelled' and raw -> 'cancelled_here' {at, by, shopify}; + Change history.

Who: permission orders.edit.
"""
import json
import time
from datetime import datetime, timezone

from flask import Blueprint, g

import audit
import fulfillment
import shopify_create

order_cancel_bp = Blueprint("order_cancel", __name__)
SCOPES = "read_orders and write_orders"
WAIT_TRIES = 8                                   # Shopify cancels in the background: look this often, 1 second apart
STATE = "query($id: ID!) { order(id: $id) { name cancelledAt } }"
CANCEL = """mutation($id: ID!) { orderCancel(orderId: $id, reason: OTHER, restock: true, notifyCustomer: false,
  refundMethod: {originalPaymentMethodsRefund: false}, staffNote: "Cancelled in the competitor system") {
  job { id } orderCancelUserErrors { message } } }"""


def log(*a):
    """Print to the Render log (lines start with [CANCEL])."""
    print(*a, flush=True)


def cancel_in_shopify(channel, ext):
    """Cancels the order in Shopify. Returns the words for the card (None = not a Shopify order)."""
    from crm_new import Wrong
    from shopify_in import CHANNEL
    if channel != CHANNEL or not str(ext or "").isdigit():
        return None
    if fulfillment._closed():
        return fulfillment._closed()
    gid = {"id": f"gid://shopify/Order/{ext}"}

    def now():
        return fulfillment._ask(STATE, gid, SCOPES).get("order")
    o = now()
    if not o:
        return f"not updated (order not found in {shopify_create.SHOP})"
    if o["cancelledAt"]:                         # cancelled there before, or by a first try whose answer got lost
        return f"was already cancelled ({o['name']})"
    a = fulfillment._ask(CANCEL, gid, SCOPES).get("orderCancel") or {}
    if a.get("orderCancelUserErrors") or not a.get("job"):
        log(f"[CANCEL] Shopify {o['name']}: {a}")
        raise Wrong("Shopify refused: " + "; ".join(e["message"] for e in a.get("orderCancelUserErrors") or [])[:200]
                    + " (nothing was saved here)")
    for _ in range(WAIT_TRIES):
        time.sleep(1)
        o = now() or o
        if o["cancelledAt"]:
            return f"cancelled ({o['name']})"
    raise Wrong("Shopify is still working on the cancellation, so nothing was saved here yet. Please try again in a minute.")


def cancel_order(cur, b):
    """Body {"id": 12}"""
    from crm_new import Wrong, customer_totals
    o, _ = fulfillment.read_order(cur, b)
    if o["fulfillment_status"] == "cancelled":
        raise Wrong("This order is cancelled already. Please refresh the page.")
    if o["fulfillment_status"] != "unfulfilled":
        raise Wrong("Only a New order can be cancelled. Please click Cancel fulfillment first.")
    shopify = cancel_in_shopify(o["channel_code"], o["external_order_id"])
    note = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "by": g.get("user"), "shopify": shopify}
    cur.execute("""UPDATE sales.orders SET fulfillment_status = 'cancelled', updated_at = now(),
                          raw = COALESCE(raw, '{}'::jsonb) || jsonb_build_object('cancelled_here', %s::jsonb)
                    WHERE id = %s RETURNING customer_id""", (json.dumps(note), o["id"]))
    customer_totals(cur, cur.fetchone()["customer_id"])
    audit.write(cur, "sales.orders", o["id"], {"fulfillment_status": o["fulfillment_status"]},
                {"fulfillment_status": "cancelled", "shopify": shopify})
    log(f"[CANCEL] {g.get('user')}: order {o['order_number']} (id {o['id']}) cancelled, Shopify: {shopify or '-'}")
    return {"id": o["id"], "status": "cancelled", "shopify": shopify}


@order_cancel_bp.post("/orders/cancel")
def order_cancel():
    from crm_new import save                     # permission check, database, error texts of the CRM forms
    return save(cancel_order, "orders.edit")


# ============================================================ the button on the order card (used by orders.py)
BUTTON_HTML = """{% if can('orders.edit') and o.fulfillment_status == 'unfulfilled' %}<button type="button" class="cancelorder" data-id="{{ o.id }}"
      data-name="{{ o.order_number or '(no number)' }}" data-total="{{ '{:,.2f}'.format(o.total) }} {{ o.currency }}"
      data-shopify="{{ '1' if o.channel_code == 'web_uae' and o.external_order_id else '' }}">Cancel order</button>{% endif %}"""

BUTTON_JS = """
  document.querySelectorAll(".cancelorder").forEach(function (b) {      // Cancel order (order_cancel.py, 2026-12-30)
    b.onclick = function () {
      if (!confirm("Cancel order " + b.dataset.name + " (" + b.dataset.total + ")? This cannot be undone.\\n\\n"
                   + (b.dataset.shopify ? "It is cancelled in Shopify too when the order is in the connected store, and the stock is put "
                      + "back there. No refund is made and the customer gets no message."
                      : "It is cancelled only here. The sales channel and the stock are not changed."))) return;
      b.disabled = true; b.textContent = "Cancelling...";
      fetch("/orders/cancel", {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({id: b.dataset.id})})
        .then(function (r) { return r.json(); })
        .then(function (x) { if (!x.ok) throw new Error(x.error); location.reload(); })
        .catch(function (x) { alert("Not cancelled: " + x.message); b.disabled = false; b.textContent = "Cancel order"; });
    };
  });
"""
