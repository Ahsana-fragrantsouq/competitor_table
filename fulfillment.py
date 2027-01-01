"""
CRM -> Orders -> "Mark as fulfilled"  (POST /orders/fulfill)                          TEST SITE 2026-12-29, PRODUCTION 2026-12-31
=============================================================================================================
PRODUCTION (2026-12-31, user: "yes prepare the first four for live without notify customer"): moved from the test site.
PRODUCTION (2027-01-01, user: "message received in whatsapp, prepare notify customer for live"): Notify customer (order_notify.py).
User (2026-12-29, 2 screenshots of a Shopify order): "Add fulfillment option in orders like in shopify (include tracking
number and shipping carrier ) currently for shipping carrier add aramex,professional and other to add other carriers.
first do in test".

An order that is New or Partly shipped gets the button "Mark as fulfilled". It opens the same form as in Shopify: tick the
products + how many of each, tracking number(s), shipping carrier. Everything sent -> the order is Shipped; only a part ->
Partly shipped, and the button stays for the rest. Tracking number and carrier may be empty (same as Shopify).
Shipping carriers: the list of Settings -> Orders (order_settings.py). User (2026-12-30): "in settings add "Orders " option
. in that option to create shipping carriers with options carrier name and tracking link.and remove others from shipping
carrier in order". Before that "Other" had a box to type a name.

User (2026-12-29): "add a button to to undo a fulfillment or correct a wrong tracking number and Edit tracking": every
shipment on the card has "Edit tracking" (carrier + tracking numbers) and "Cancel fulfillment" (its products are to be sent
again; the shipment stays on the card as cancelled). Both are done in Shopify too, only for shipments made on this page.

Saves into our database (sales.orders: shipping status, courier, tracking number, shipped date; every shipment in
raw -> 'shipments') + one row in the Change history.
User (2026-12-29): "update in shopify also": an order of fragrantsouq.com is marked as fulfilled in Shopify too (same
products, tracking numbers, carrier; Shopify only
tells the customer when "Notify customer" is on, order_notify.py). Shopify first: when it refuses, nothing is
saved here either. The TEST SITE only writes to the DEV store (SHOPIFY_SHOP): an order that is not in that store (the live
store's orders) is saved here only, and the card says so. Amazon and the other channels are never changed.
The Shopify app needs the scopes read_orders and write_merchant_managed_fulfillment_orders (read_all_orders for orders
older than 60 days).
A later message from Shopify / Amazon that still says "not shipped" does not undo it (keep_status, used by
shopify_in.py and amazon_in.py).

Who: permission orders.edit.

Where things are:
  SECTION 1  carriers     -> carrier_urls() (tracking links; the list itself is in order_settings.py)
  SECTION 2  shipments    -> remaining() (what is still to send), keep_status()
  SECTION 3  Shopify      -> send_to_shopify()
  SECTION 3b save         -> POST /orders/fulfill, /orders/edit-tracking, /orders/cancel-fulfillment
  SECTION 4  form         -> FORM_HTML (inside each order card), FORM_CSS, FORM_JS (used by orders.py)
"""

import json
from datetime import datetime, timezone

from flask import Blueprint, g

import audit
import shopify_create
from order_settings import carriers, find, track_url

fulfillment_bp = Blueprint("fulfillment", __name__)
OPEN = ("unfulfilled", "partial")              # only these orders can be marked as fulfilled


def log(*a):
    """Print to the Render log (lines start with [FULFILL])."""
    print(*a, flush=True)


# ============================================================ SECTION 1: carriers
def carrier_urls(known, carrier, numbers):
    """One tracking page per number (Shopify needs both lists in the same order), [] when the carrier has no link."""
    urls = [track_url(known, carrier, n) for n in numbers]
    return urls if all(urls) else []


# ============================================================ SECTION 2: shipments
def _key(row):
    """Shopify / Amazon messages write an order's products again (new ids), so a shipment remembers SKU or name."""
    return (row.get("sku") or row.get("title") or "").strip().upper()


def active(shipments):
    """The shipments that are not cancelled."""
    return [s for s in shipments or [] if not s.get("cancelled")]


def remaining(lines, shipments):
    """How many pieces of each order line are still to send, in the order of the lines."""
    sent = {}
    for s in active(shipments):
        for it in s.get("items") or []:
            sent[_key(it)] = sent.get(_key(it), 0) + it["qty"]
    left = []
    for ln in lines:
        gone = min(ln["qty"], sent.get(_key(ln), 0))
        if gone:
            sent[_key(ln)] -= gone
        left.append(ln["qty"] - gone)
    return left


def keep_status(old, new, shipped_here, cancelled_here=None):
    """Shipping status after a Shopify / Amazon message. An order marked as fulfilled HERE stays so while the shop still
    says it is not (or only partly) shipped; delivered, returned, cancelled ... from the shop are used as before."""
    if cancelled_here and new in OPEN:                 # Cancel order on our page (order_cancel.py)
        return "cancelled"
    step = {"unfulfilled": 0, "partial": 1, "fulfilled": 2, "delivered": 3, "returned": 3}
    if active(shipped_here) and new in OPEN and step.get(old, 0) > step[new]:
        return old
    return new


def keep_tracking(old, new, shipped_here):
    """Shopify's messages give only ONE tracking number: ours ("111, 112") stays when that one is already in it."""
    return old if active(shipped_here) and old and new in old.split(", ") else new


# ============================================================ SECTION 3: Shopify
ONE = "fulfillments(first: 50) { id status fulfillmentLineItems(first: 50) { nodes { quantity lineItem { sku name title } } } }"
FIND_ORDER = """query($id: ID!) { order(id: $id) { name cancelledAt displayFulfillmentStatus """ + ONE + """
  fulfillmentOrders(first: 20) { nodes { id status supportedActions { action }
    lineItems(first: 50) { nodes { id remainingQuantity sku lineItem { name title } } } } } } }"""
CREATE = """mutation($f: FulfillmentInput!) { fulfillmentCreate(fulfillment: $f) { fulfillment { id status }
  userErrors { field message } } }"""
STATES = "query($ids: [ID!]!) { nodes(ids: $ids) { ... on Fulfillment { id status } } }"
RETRACK = """mutation($id: ID!, $t: FulfillmentTrackingInput!, $n: Boolean) { fulfillmentTrackingInfoUpdate(fulfillmentId: $id,
  trackingInfoInput: $t, notifyCustomer: $n) { fulfillment { id } userErrors { field message } } }"""
CANCEL = "mutation($id: ID!) { fulfillmentCancel(id: $id) { fulfillment { id } userErrors { field message } } }"
BY_HAND = "not updated (please change it in Shopify too)"


def _ask(query, variables, scopes="read_orders and write_merchant_managed_fulfillment_orders"):
    """One Shopify question; every problem becomes a text for the user."""
    from crm_new import Wrong
    try:
        d = shopify_create.shopify_graphql(query, variables)
    except Exception as ex:
        log(f"[FULFILL] Shopify: {type(ex).__name__}: {ex}")
        raise Wrong("Shopify did not answer, nothing was saved here. Please try again.")
    if d.get("errors"):
        log(f"[FULFILL] Shopify: {d['errors']}")
        if "access denied" in str(d["errors"]).lower() or "ACCESS_DENIED" in str(d["errors"]):
            raise Wrong(f"Shopify does not allow this. Add the scopes {scopes} to the Shopify app. Nothing was saved.")
        raise Wrong("Shopify refused: " + str(d["errors"])[:150] + ". Nothing was saved here.")
    return d.get("data") or {}


def _change(query, name, variables):
    """One Shopify change -> its fulfillment; a refusal is shown to the user."""
    from crm_new import Wrong
    a = _ask(query, variables).get(name) or {}
    if a.get("userErrors") or not a.get("fulfillment"):
        log(f"[FULFILL] Shopify {name}: {a}")
        raise Wrong("Shopify refused: " + "; ".join(e["message"] for e in a.get("userErrors") or [])[:200]
                    + " (nothing was saved here)")
    return a["fulfillment"]


def _closed():
    """Why Shopify may not be changed from this website, or None when it may. TEST SITE: only the dev store."""
    if not (shopify_create.SHOP and shopify_create.TOKEN):
        return "not updated (Shopify is not connected)"
    if shopify_create.TEST_SITE and "dev" not in shopify_create.SHOP.lower():
        return "not updated (the test site never changes the live store)"
    return None


def _made_before(o, send, known_ids):
    """The answer of the first try got lost: Shopify's fulfillments that hold exactly these pieces and belong to no other
    shipment here. Nothing is guessed: [] when they do not fit exactly."""
    ids, total = [], {}
    for f in o["fulfillments"]:
        items = [(_key({"sku": x["lineItem"]["sku"], "title": x["lineItem"]["name"] or x["lineItem"]["title"]}), x["quantity"])
                 for x in f["fulfillmentLineItems"]["nodes"]]
        if f["status"] == "SUCCESS" and f["id"] not in known_ids and all(k in send for k, _ in items):
            ids.append(f["id"])
            for k, n in items:
                total[k] = total.get(k, 0) + n
    return ids if total == {k: n for k, n in send.items() if n} else []


def send_to_shopify(channel, ext, lines, left, want, numbers, carrier, known_ids=(), urls=(), notify=False):
    """Marks the same pieces as fulfilled in Shopify. Returns (words shown on the card - None = not a Shopify order -,
    Shopify's fulfillment ids, needed for Edit tracking / Cancel fulfillment).
    It sends only what Shopify still has more to send than we have after this shipment, so a second try (the answer got
    lost the first time) never ships twice."""
    from crm_new import Wrong
    from shopify_in import CHANNEL
    shop = shopify_create.SHOP
    if channel != CHANNEL or not str(ext or "").isdigit():
        return None, []
    if _closed():
        return _closed(), []
    o = _ask(FIND_ORDER, {"id": f"gid://shopify/Order/{ext}"}).get("order")
    if not o:
        return f"not updated (order not found in {shop})", []
    if o["cancelledAt"]:
        raise Wrong(f"Order {o['name']} is cancelled in Shopify. Nothing was saved.")
    boxes = o["fulfillmentOrders"]["nodes"]
    if not boxes and o["displayFulfillmentStatus"] != "FULFILLED":
        raise Wrong("Shopify does not show what is still to send. Add the scope write_merchant_managed_fulfillment_orders "
                    "to the Shopify app. Nothing was saved.")
    shop_left, known = {}, set()                                   # product -> pieces Shopify still has to send
    for box in boxes:
        box["open"] = box["status"] not in ("CLOSED", "CANCELLED")
        for li in box["lineItems"]["nodes"]:
            li["key"] = _key({"sku": li["sku"], "title": li["lineItem"]["name"] or li["lineItem"]["title"]})
            known.add(li["key"])
            if box["open"]:
                shop_left[li["key"]] = shop_left.get(li["key"], 0) + li["remainingQuantity"]
    if lines:
        after, wanted, pieces = {}, set(), {}
        for ln in lines:
            after[_key(ln)] = after.get(_key(ln), 0) + left[ln["id"]] - want.get(ln["id"], 0)
            if ln["id"] in want:
                wanted.add(_key(ln))
                pieces[_key(ln)] = pieces.get(_key(ln), 0) + want[ln["id"]]
        gone = wanted - known
        if gone and boxes:
            raise Wrong(f"{', '.join(sorted(gone))} is not on order {o['name']} in Shopify. Nothing was saved.")
        send = {k: max(0, shop_left.get(k, 0) - after[k]) for k in wanted}
    else:                                                          # no products saved here: the whole order
        send, pieces = dict(shop_left), {}
    missing = {k: n - send.get(k, 0) for k, n in pieces.items()}      # shipped in Shopify already
    ids = _made_before(o, missing, known_ids) if any(n > 0 for n in missing.values()) else []
    linked = not any(n > 0 for n in missing.values()) or bool(ids)
    jobs = []
    for box in boxes:
        if not box["open"] or "CREATE_FULFILLMENT" not in [a["action"] for a in box["supportedActions"]]:
            continue
        items = []
        for li in box["lineItems"]["nodes"]:
            n = min(li["remainingQuantity"], send.get(li["key"], 0))
            if n > 0:
                send[li["key"]] -= n
                items.append({"id": li["id"], "quantity": n})
        if items:
            jobs.append({"fulfillmentOrderId": box["id"], "fulfillmentOrderLineItems": items})
    if any(send.values()):
        raise Wrong(f"Order {o['name']} cannot be fulfilled in Shopify now (on hold, or handled by another service). "
                    "Nothing was saved.")
    tracking = {k: v for k, v in (("company", carrier), ("numbers", numbers), ("urls", urls)) if v}
    for job in jobs:                                               # one call per Shopify location
        f = {"lineItemsByFulfillmentOrder": [job], "notifyCustomer": notify}
        if tracking:
            f["trackingInfo"] = tracking
        ids.append(_change(CREATE, "fulfillmentCreate", {"f": f})["id"])
    log(f"[FULFILL] Shopify {shop} order {o['name']}: {len(jobs)} fulfillment(s) made")
    return (f"updated ({o['name']})" if jobs else f"was already fulfilled ({o['name']})"), ids if linked else []


def change_in_shopify(s, numbers=None, carrier=None, cancel=False, urls=()):
    """Edit tracking / Cancel fulfillment of one shipment in Shopify. Returns the words for the card."""
    from crm_new import Wrong
    note, ids = s.get("shopify"), s.get("shopify_ids") or []
    if not ids:                                    # never in Shopify: nothing to change; in Shopify but not known which one
        return BY_HAND if (note or "").startswith(("updated", "was already")) else note
    if _closed():
        return _closed()
    found = {n["id"]: n["status"] for n in _ask(STATES, {"ids": ids}).get("nodes") or [] if n and n.get("id")}
    if len(found) < len(ids):
        raise Wrong("Shopify does not find this fulfillment. Nothing was saved.")
    alive = [i for i in ids if found[i] != "CANCELLED"]
    if cancel:
        for i in alive:                            # cancelled in Shopify already (or by a first try): only here then
            _change(CANCEL, "fulfillmentCancel", {"id": i})
        return "cancelled"
    if len(alive) < len(ids):
        raise Wrong("This fulfillment is cancelled in Shopify. Please click Cancel fulfillment here too.")
    t = {"numbers": numbers}
    if carrier:
        t["company"] = carrier
    if urls or s.get("linked"):                    # an empty list takes the link of the carrier before away
        t["urls"] = list(urls)
    for i in alive:
        _change(RETRACK, "fulfillmentTrackingInfoUpdate", {"id": i, "t": t, "n": False})
    return note if (note or "").startswith("updated") else "updated"


# ============================================================ SECTION 3b: save
def read_order(cur, b):
    """The order (locked until saved) and its products."""
    from crm_new import Wrong, whole
    cur.execute("""SELECT id, channel_code, external_order_id, order_number, fulfillment_status, courier, tracking_number,
                          fulfilled_at, raw->'shipments' AS shipments FROM sales.orders WHERE id = %s FOR UPDATE""",
                (whole(b.get("id")),))
    o = cur.fetchone()
    if not o:
        raise Wrong("This order is not in the list any more. Please refresh the page.")
    cur.execute("SELECT id, sku, title, qty FROM sales.order_lines WHERE order_id = %s ORDER BY id", (o["id"],))
    return o, cur.fetchall()


def read_tracking(cur, b, before=None):
    """(tracking numbers, carrier, tracking links) of the form. before = the shipment's carrier now: it may stay when it was
    taken off the list in Settings -> Orders."""
    from crm_new import Wrong
    given = b.get("tracking")
    numbers = []
    for t in given if isinstance(given, list) else []:
        t = str(t or "").replace("\x00", "").strip()
        if len(t) > 100:
            raise Wrong("A tracking number is too long (100 letters at most).")
        if t and t not in numbers:
            numbers.append(t)
    if len(numbers) > 20:
        raise Wrong("Too many tracking numbers (20 at most).")
    carrier = " ".join(str(b.get("carrier") or "").replace("\x00", "").split())
    known = carriers(cur)
    if carrier and carrier != before:
        row = find(known, carrier)
        if not row:
            raise Wrong("This shipping carrier is not in the list. Add it in Settings, Orders, then refresh this page.")
        carrier = row["name"]
    return numbers, carrier or None, carrier_urls(known, carrier, numbers)


def store(cur, o, shipments, new, history):
    """Order + its shipments + Change history. new = the order's changed columns, history = extra words (old, new)."""
    cur.execute("UPDATE sales.orders SET " + ", ".join(f"{k} = %({k})s" for k in new) + """, updated_at = now(),
                          raw = COALESCE(raw, '{}'::jsonb) || jsonb_build_object('shipments', %(shipments)s::jsonb)
                    WHERE id = %(id)s""", {**new, "shipments": json.dumps(shipments), "id": o["id"]})
    audit.write(cur, "sales.orders", o["id"], {**{k: o[k] for k in new}, **history[0]}, {**new, **history[1]})


def words(items):
    return "; ".join(f"{i['qty']} x {i['sku'] or i['title']}" for i in items) or None


def carrier_and_tracking(shipments):
    """The order's carrier (last shipment that has one) and all tracking numbers, cancelled shipments left out."""
    live = active(shipments)
    return {"courier": next((s["carrier"] for s in reversed(live) if s.get("carrier")), None),
            "tracking_number": ", ".join(dict.fromkeys(t for s in live for t in s.get("tracking") or [])) or None}


def fulfill(cur, b):
    """Body {"id": 12, "items": [{"line": 5, "qty": 1}], "tracking": ["123"], "carrier": "Aramex"}"""
    from crm_new import Wrong, whole
    o, lines = read_order(cur, b)
    if o["fulfillment_status"] not in OPEN:
        raise Wrong("This order is already shipped or cancelled. Please refresh the page.")
    shipments = o["shipments"] or []
    left = dict(zip([ln["id"] for ln in lines], remaining(lines, shipments)))
    want, given = {}, b.get("items")
    for it in given if isinstance(given, list) else []:
        it = it if isinstance(it, dict) else {}
        lid, qty = whole(it.get("line")), whole(it.get("qty"))
        if lid not in left:
            raise Wrong("The products of this order have changed. Please refresh the page.")
        if not qty or lid in want or qty > left[lid]:
            raise Wrong("The quantity is not correct (another user may have shipped it already). Please refresh the page.")
        want[lid] = qty
    if any(left.values()) and not want:
        raise Wrong("Please tick at least one product.")
    numbers, carrier, urls = read_tracking(cur, b)
    notify = b.get("notify") is True                  # Notify customer (order_notify.py, 2026-12-30)
    if notify and not urls:
        raise Wrong("To notify the customer, please type the tracking number and choose a carrier that has a tracking link "
                    "(Settings, Orders).")
    known = [x for s in shipments for x in s.get("shopify_ids") or []]
    shopify, ids = send_to_shopify(o["channel_code"], o["external_order_id"], lines, left, want, numbers, carrier, known,
                                   urls, notify)

    now = datetime.now(timezone.utc)
    items = [{"sku": ln["sku"], "title": ln["title"], "qty": want[ln["id"]]} for ln in lines if ln["id"] in want]
    shipments = shipments + [{"at": now.isoformat(timespec="seconds"), "by": g.get("user"), "carrier": carrier,
                              "tracking": numbers, "items": items, "shopify": shopify,
                              "shopify_ids": ids, "linked": bool(urls)}]
    if notify and ids and (shopify or "").startswith("updated"):       # Shopify sent its email with this fulfillment
        shipments[-1]["notified"] = {"shopify_done": True, "shopify": "Shopify notified"}
    done = sum(left.values()) == sum(want.values())
    new = {k: v or o[k] for k, v in carrier_and_tracking(shipments).items()}
    new.update(fulfillment_status="fulfilled" if done else "partial", fulfilled_at=now if done else o["fulfilled_at"])
    store(cur, o, shipments, new, ({}, {"shipped_products": words(items), "shopify": shopify}))
    log(f"[FULFILL] {g.get('user')}: order {o['order_number']} (id {o['id']}) -> {new['fulfillment_status']}, "
        f"{sum(want.values())} pieces, carrier {carrier or '-'}, {len(numbers)} tracking numbers, Shopify: {shopify or '-'}")
    return {"id": o["id"], "status": new["fulfillment_status"], "shopify": shopify, "shipment": len(shipments) - 1,
            "at": shipments[-1]["at"]}


def pick_shipment(o, b):
    """The shipment whose button was clicked: its place in the list + its time (another user may have changed the list)."""
    from crm_new import Wrong, whole
    shipments, n = o["shipments"] or [], whole(b.get("shipment"))
    if n is None or n >= len(shipments) or shipments[n]["at"] != b.get("at") or shipments[n].get("cancelled"):
        raise Wrong("This shipment has changed. Please refresh the page.")
    return shipments, shipments[n], f"Shipment {n + 1}"


def edit_tracking(cur, b):
    """Body {"id": 12, "shipment": 0, "at": "...", "tracking": ["123"], "carrier": "Aramex"}. Empty = taken away."""
    from crm_new import Wrong
    o, _ = read_order(cur, b)
    if o["fulfillment_status"] == "cancelled":
        raise Wrong("This order is cancelled.")
    shipments, s, name = pick_shipment(o, b)
    numbers, carrier, urls = read_tracking(cur, b, s["carrier"])
    if numbers == s["tracking"] and carrier == s["carrier"] and not (urls and s.get("shopify_ids")):
        return {"id": o["id"]}
    before = " ".join([s["carrier"] or ""] + s["tracking"]).strip() or None
    if numbers != s["tracking"] or carrier != s["carrier"]:
        s.pop("notified", None)                       # the customer has the old number: Notify customer comes back
    s["shopify"] = change_in_shopify(s, numbers, carrier, urls=urls)
    s["carrier"], s["tracking"], s["linked"] = carrier, numbers, bool(urls)
    store(cur, o, shipments, carrier_and_tracking(shipments),
          ({"shipment": before and f"{name}: {before}"},
           {"shipment": f"{name}: " + (" ".join([s["carrier"] or ""] + numbers).strip() or "no carrier or tracking number"),
            "shopify": s["shopify"]}))
    log(f"[FULFILL] {g.get('user')}: order {o['order_number']} (id {o['id']}) {name}: tracking changed, Shopify: {s['shopify'] or '-'}")
    return {"id": o["id"], "shopify": s["shopify"]}


def cancel_fulfillment(cur, b):
    """Body {"id": 12, "shipment": 0, "at": "..."}: the products of this shipment are to be sent again."""
    from crm_new import Wrong
    o, lines = read_order(cur, b)
    if o["fulfillment_status"] not in ("fulfilled", "partial"):
        raise Wrong("Only an order that is Shipped or Partly shipped can be undone.")
    shipments, s, name = pick_shipment(o, b)
    s["shopify"] = change_in_shopify(s, cancel=True)
    s["cancelled"] = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "by": g.get("user")}
    left = active(shipments)
    status = "unfulfilled" if not left else "partial" if any(remaining(lines, shipments)) else "fulfilled"
    store(cur, o, shipments, {**carrier_and_tracking(shipments), "fulfillment_status": status,
                              "fulfilled_at": o["fulfilled_at"] if status == "fulfilled" else None},
          ({}, {"shipment": f"{name} cancelled: {words(s['items']) or 'whole order'}", "shopify": s["shopify"]}))
    log(f"[FULFILL] {g.get('user')}: order {o['order_number']} (id {o['id']}) {name} cancelled -> {status}, "
        f"Shopify: {s['shopify'] or '-'}")
    return {"id": o["id"], "status": status, "shopify": s["shopify"]}


@fulfillment_bp.post("/orders/edit-tracking")
def order_edit_tracking():
    from crm_new import save
    return save(edit_tracking, "orders.edit")


@fulfillment_bp.post("/orders/cancel-fulfillment")
def order_cancel_fulfillment():
    from crm_new import save
    return save(cancel_fulfillment, "orders.edit")


@fulfillment_bp.post("/orders/fulfill")
def order_fulfill():
    from crm_new import save                                  # permission check, database, error texts of the CRM forms
    return save(fulfill, "orders.edit")


# ============================================================ SECTION 4: the form in the order card (orders.py)
FORM_CSS = """
 .copy{background:none;border:1px solid var(--line);border-radius:6px;color:var(--gold);font-size:12px;min-height:26px;
      padding:0 8px;margin-left:4px;cursor:pointer} .copy:hover{border-color:var(--gold)}
 .shipbtn,.ship button.go{background:#f2d675;color:#1c1b19;border:0;border-radius:10px;padding:0 18px;min-height:42px;
      font-size:15px;font-weight:600;cursor:pointer} .shipbtn{margin-top:14px}
 .ship{margin-top:14px;border:1px solid var(--line);border-radius:12px;padding:14px;background:var(--bg)}
 .ship[hidden],.ship [hidden],.shipbtn[hidden],.act[hidden]{display:none!important}
 .ship .it{display:flex;align-items:center;gap:12px;padding:8px 0;border-bottom:1px solid var(--line);flex-wrap:wrap}
 .ship .it label{display:flex;align-items:center;gap:12px;flex:1 1 220px;min-width:0;cursor:pointer;overflow-wrap:anywhere}
 .ship .it input[type=checkbox]{width:20px;height:20px;flex:none;accent-color:#f2d675}
 .ship .it small{display:block;color:var(--muted);font-size:13px}
 .ship .two{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:12px 18px;margin-top:14px}
 .ship .lab{display:block;color:var(--muted);font-size:14px}
 .ship .two input,.ship select,.ship .qty{background:var(--card);color:var(--text);border:1px solid var(--line);
      border-radius:10px;padding:10px 12px;font-size:16px;font-family:inherit}
 .ship .two input,.ship select{width:100%;margin-top:5px} .ship .qty{width:80px}
 .ship button.plain{background:none;color:var(--text);border:1px solid var(--line);border-radius:10px;padding:0 14px;
      min-height:42px;font-size:15px;cursor:pointer}
 .ship button.more{margin-top:8px;min-height:36px;font-size:14px}
 .notifybox{display:flex;align-items:center;gap:10px;margin-top:14px;cursor:pointer;flex-wrap:wrap} .notifybox small{color:var(--muted)}
 .notifybox input{width:20px;height:20px;accent-color:#f2d675}
 .ship .end{display:flex;justify-content:flex-end;gap:8px;margin-top:14px} .ship .said{margin-top:8px;text-align:right}
 .sent{list-style:none;margin:12px 0 0;padding:0;font-size:14px;color:var(--muted)} .sent li{margin-top:8px;overflow-wrap:anywhere}
 .sent a{color:var(--gold)} .sent .gone{text-decoration:line-through} .sent .acts{margin-top:6px} .sent .ship{margin-top:8px}
 .act{background:none;border:1px solid var(--line);border-radius:8px;color:var(--gold);font-size:14px;min-height:36px;
      padding:0 12px;margin-right:6px;cursor:pointer} .act.undo{color:var(--red)}
"""

# tracking numbers, clickable when the carrier has a tracking link; at the top of the Orders page. Copy button: user
# (2026-12-30): "add copy button near tracking number" (a carrier's page may not take the number from the link)
TRACK_MACRO = """{% macro track_links(track, copy=true) %}{% for t, url in track %}{% if url %}<a href="{{ url }}" target="_blank" rel="noopener noreferrer">{{ t }}</a>{% else %}{{ t }}{% endif %}{% if copy %} <button type="button" class="copy" data-copy="{{ t }}" aria-label="Copy tracking number {{ t }}">Copy</button>{% endif %}{{ '' if loop.last else ', ' }}{% endfor %}{% endmacro %}"""

# o = the order (o.lines each with .left = pieces still to send), carriers = names for the list
FORM_HTML = """
{% macro track_fields(numbers, chosen) %}<div class="two">
    <div><label class="lab">Tracking number<input name="tracking" maxlength="100" value="{{ numbers[0] if numbers else '' }}"></label>
      {% for t in numbers[1:] %}<input name="tracking" maxlength="100" value="{{ t }}" aria-label="Another tracking number">{% endfor %}
      <button type="button" class="plain more">+ Tracking number</button></div>
    <div><label class="lab">Shipping carrier<select name="carrier"><option value=""></option>
        {% for c in carriers %}<option{{ ' selected' if c == chosen }}>{{ c }}</option>{% endfor %}
        {% if chosen and chosen not in carriers %}<option selected>{{ chosen }}</option>{% endif %}</select></label></div>
  </div>{% endmacro %}
{% if o.shipments %}<ul class="sent">
  {% for s in o.shipments %}<li><span{% if s.cancelled %} class="gone"{% endif %}>Shipment {{ loop.index }} ({{ s.day }}): {{ s.carrier or '' }}{% if s.tracking %} {{ track_links(s.track, not s.cancelled) }}{% elif not s.carrier %}no carrier or tracking number{% endif %}
    {%- for i in s['items'] %}{{ ' - ' if loop.first else ', ' }}{{ i.qty }} x {{ i.sku or i.title }}{% endfor %}</span>{% if s.cancelled %} - Cancelled{% endif %}{% if s.shopify %} - Shopify: {{ s.shopify }}{% endif %}{% if s.notified %}<br>Customer: {{ [s.notified.shopify, s.notified.whatsapp]|select|join('; ') }}{% endif %}
    {% if can('orders.edit') and not s.cancelled and o.fulfillment_status != 'cancelled' %}<div class="acts">
      {% if o.fulfillment_status in ('fulfilled', 'partial') %}<button type="button" class="act undo" data-id="{{ o.id }}" data-n="{{ loop.index0 }}" data-at="{{ s.at }}">Cancel fulfillment</button>{% endif %}
      {% if o.fulfillment_status in ('fulfilled', 'partial') and not (s.notified and s.notified.shopify_done and s.notified.whatsapp_done) %}<button type="button" class="act notify" data-id="{{ o.id }}" data-n="{{ loop.index0 }}" data-at="{{ s.at }}" data-test="{{ '1' if test_site else '' }}">Notify customer</button>{% endif %}
      <button type="button" class="act edit" aria-expanded="false">Edit tracking</button>
      <form class="ship" data-url="/orders/edit-tracking" data-id="{{ o.id }}" data-n="{{ loop.index0 }}" data-at="{{ s.at }}" autocomplete="off" hidden>
        {{ track_fields(s.tracking, s.carrier) }}
        <div class="end"><button type="button" class="plain cancel">Cancel</button><button type="submit" class="go">Save</button></div>
        <div class="said" role="status"></div></form></div>{% endif %}</li>{% endfor %}</ul>{% endif %}
{% if can('orders.edit') and o.fulfillment_status in ('unfulfilled', 'partial') %}
<button type="button" class="shipbtn" aria-expanded="false">Mark as fulfilled</button>
<form class="ship" data-url="/orders/fulfill" data-id="{{ o.id }}" autocomplete="off" hidden>
  {% for l in o.lines if l.left %}<div class="it"><label><input type="checkbox" data-line="{{ l.id }}" checked>
      <span>{{ l.title }}<small>{{ l.sku or '-' }}</small></span></label>
    <span><input class="qty" type="number" min="1" max="{{ l.left }}" step="1" value="{{ l.left }}" required
      aria-label="Quantity of {{ l.sku or l.title }}"> of {{ l.left }}</span></div>{% endfor %}
  {{ track_fields([], '') }}
  <label class="notifybox"><input type="checkbox" name="notify"> Notify customer <small>(Shopify email + WhatsApp{{ ', test site: WhatsApp only to the test number' if test_site }})</small></label>
  <div class="end"><button type="button" class="plain cancel">Cancel</button><button type="submit" class="go">Mark as fulfilled</button></div>
  <div class="said" role="status"></div>
</form>{% endif %}
"""

FORM_JS = """
  document.querySelectorAll(".copy").forEach(function (b) {             // Copy the tracking number (2026-12-30)
    function say(t) { b.textContent = t; setTimeout(function () { b.textContent = "Copy"; }, 1500); }
    b.onclick = function () {
      if (!navigator.clipboard) { prompt("Copy the tracking number:", b.dataset.copy); return; }
      navigator.clipboard.writeText(b.dataset.copy).then(function () { say("Copied"); },
        function () { prompt("Copy the tracking number:", b.dataset.copy); });
    };
  });
  document.querySelectorAll("form.ship").forEach(function (f) {         // Mark as fulfilled (fulfillment.py, 2026-12-29)
    var open = f.previousElementSibling, said = f.querySelector(".said"), go = f.querySelector(".go"),
        first = f.querySelector("[name=tracking]");
    function show(on) { f.hidden = !on; open.hidden = on; open.setAttribute("aria-expanded", on); (on ? first : open).focus(); }
    open.onclick = function () { show(true); };
    f.querySelector(".cancel").onclick = function () { show(false); };
    f.querySelectorAll("[data-line]").forEach(function (c) {
      c.onchange = function () { c.closest(".it").querySelector(".qty").disabled = !c.checked; };
      c.onchange();                                                     // the browser may remember a tick after a refresh
    });
    f.querySelector(".more").onclick = function () {
      var n = document.createElement("input"); n.name = "tracking"; n.maxLength = 100;
      n.setAttribute("aria-label", "Another tracking number");
      this.parentNode.insertBefore(n, this); n.focus();
    };
    f.addEventListener("submit", function (e) {
      e.preventDefault();
      var items = [];
      f.querySelectorAll("[data-line]").forEach(function (c) {
        if (c.checked) items.push({line: c.dataset.line, qty: c.closest(".it").querySelector(".qty").value});
      });
      go.disabled = true; said.className = "said"; said.textContent = "Saving...";
      fetch(f.dataset.url, {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({
            id: f.dataset.id, shipment: f.dataset.n, at: f.dataset.at, items: items, carrier: f.carrier.value,
            notify: !!(f.notify && f.notify.checked),
            tracking: Array.from(f.querySelectorAll("[name=tracking]")).map(function (t) { return t.value; })})})
        .then(function (r) { return r.json(); })
        .then(function (x) {
          if (!x.ok) throw new Error(x.error);
          if (!(f.notify && f.notify.checked)) return location.reload();
          said.textContent = "Saved. Notifying the customer...";
          return notifyCustomer(f.dataset.id, x.shipment, x.at).then(function () { location.reload(); });
        })
        .catch(function (x) { said.className = "said bad"; said.textContent = "Not saved: " + x.message; go.disabled = false; });
    });
  });
  document.querySelectorAll(".act.undo").forEach(function (b) {         // Cancel fulfillment (undo)
    b.onclick = function () {
      if (!confirm("Cancel this fulfillment? Its products will be waiting to be shipped again, also in Shopify when the "
                   + "shipment is there.")) return;
      b.disabled = true; b.textContent = "Cancelling...";
      fetch("/orders/cancel-fulfillment", {method: "POST", headers: {"Content-Type": "application/json"},
            body: JSON.stringify({id: b.dataset.id, shipment: b.dataset.n, at: b.dataset.at})})
        .then(function (r) { return r.json(); })
        .then(function (x) { if (!x.ok) throw new Error(x.error); location.reload(); })
        .catch(function (x) { alert("Not cancelled: " + x.message); b.disabled = false; b.textContent = "Cancel fulfillment"; });
    };
  });
"""
