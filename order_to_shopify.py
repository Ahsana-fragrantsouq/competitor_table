"""
CRM -> Orders -> Create new order -> "Also create in Shopify"              PRODUCTION, 2027-01-01
=========================================================================================================
User (2027-01-01): "i created this in system but it doesnt got created in shopify" + "yes build also create in shopify, do
in test first" + "yes prepare also create in shopify for live". Same code as the test site.

A tick box in the form, only for the sales channel fragrantsouq.com (on at first; take it off = saved here only).
  - Shopify first: when it refuses, nothing is saved here. Then the order is saved here with Shopify's order id, so Mark as
    fulfilled, Edit tracking, Cancel order and Notify customer work for it like for every website order.
  - Shopify's stock goes down by itself (Cancel order puts it back). NO email or message goes to the customer.
  - The TEST SITE only writes to the DEV store (fulfillment._closed).
  - Never twice: every form has its own key, kept in Shopify as the order's source identifier. Two clicks, an answer that got
    lost, or Shopify's own message about the new order (shopify_in.save_order) all find the same order with it.
  - Not possible (a clear text is shown, nothing is saved): a bundle, a product that is not in Shopify or has too little
    stock, another payment status than Pending / Paid, another shipping status than New, another order date than today
    (Shopify gives a new order today's date).
  - VAT: prices are WITH VAT, like the website's own orders: 5% is inside the total, nothing is added.

The Shopify app needs the scopes write_orders and write_customers (the customer is found or added by phone / mail id).
Who: permission orders.create.
"""
import re
import time
from decimal import Decimal, ROUND_HALF_UP

import fulfillment
import shopify_create

SCOPES = "write_orders and write_customers"
KEY = re.compile(r"cs-[0-9a-z]{16,40}")          # made by the form (crm_new.py ORDER_HTML)
LOOK_TRIES = 4                                   # answer lost: look for the order this often, 2 seconds apart
VAT = Decimal("0.05")
EMIRATES = {"abudhabi": "AZ", "dubai": "DU", "sharjah": "SH", "ajman": "AJ", "ummalquwain": "UQ", "rasalkhaimah": "RK",
            "fujairah": "FU"}
STOCK = """query($q: String!) { productVariants(first: 20, query: $q) { nodes { id sku inventoryQuantity inventoryPolicy
  inventoryItem { tracked } product { status } } } }"""
ORDER = "id legacyResourceId name sourceIdentifier totalPriceSet { shopMoney { amount } }"
FIND = "query($q: String!) { orders(first: 5, query: $q) { nodes { " + ORDER + " } } }"
CREATE = """mutation($o: OrderCreateOrderInput!, $p: OrderCreateOptionsInput) { orderCreate(order: $o, options: $p) {
  order { """ + ORDER + " } userErrors { field message } } }"


WHO = "query($i: CustomerIdentifierInput!) { customerByIdentifier(identifier: $i) { id } }"
ADD = "mutation($c: CustomerInput!) { customerCreate(input: $c) { customer { id } userErrors { field message } } }"


def log(*a):
    """Print to the Render log (lines start with [TO-SHOPIFY]). Never the customer's details."""
    print(*a, flush=True)


def possible():
    """True when this website may write to its Shopify store: then the form shows the tick box."""
    return not fulfillment._closed()


def lock(cur, key):
    """One at a time for this key, until saved. shopify_in.save_order waits for it too, so it finds the saved order."""
    cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", ("order-to-shopify " + key,))


def aed(n):
    return {"shopMoney": {"amount": f"{n:.2f}", "currencyCode": "AED"}}


def variant(sku, qty):
    """Shopify's variant id of our SKU; a clear text when it cannot be sold there."""
    from crm_new import Wrong
    q = sku.replace("\\", "").replace('"', "")
    found = [v for v in fulfillment._ask(STOCK, {"q": f'sku:"{q}"'}, "read_products").get("productVariants", {}).get("nodes") or []
             if (v["sku"] or "").strip().upper() == sku.strip().upper() and v["product"]["status"] != "ARCHIVED"]
    live = [v for v in found if v["product"]["status"] == "ACTIVE"] or found
    if not live:
        raise Wrong(f"{sku} is not in Shopify. Create it in the website first, or take the tick off Also create in Shopify.")
    if len(live) > 1:
        raise Wrong(f"{sku} is on more than one product in Shopify, so it is not clear which one to sell. Please correct it in "
                    "Shopify, or take the tick off Also create in Shopify.")
    v = live[0]
    if v["inventoryItem"]["tracked"] and v["inventoryPolicy"] == "DENY" and (v["inventoryQuantity"] or 0) < qty:
        raise Wrong(f"{sku}: only {max(v['inventoryQuantity'] or 0, 0)} in stock in Shopify, this order needs {qty}.")
    return v["id"]


def shop_customer(cur, cid, c, name):
    """Shopify's id of our customer: known from an order before, or the same phone or mail id, else added there. None = no
    phone and no mail id. (2027-01-01: orderCreate itself cannot find or add a customer by phone.)"""
    from crm_new import Wrong
    cur.execute("SELECT external_id FROM crm.customer_identities WHERE channel_code = 'web_uae' AND customer_id = %s", (cid,))
    tries = [{"id": "gid://shopify/Customer/" + r["external_id"]} for r in cur.fetchall() if (r["external_id"] or "").isdigit()]
    tries += [{k: v} for k, v in (("phoneNumber", c["phone"]), ("emailAddress", c["email"])) if v]
    for t in tries:
        found = fulfillment._ask(WHO, {"i": t}, SCOPES).get("customerByIdentifier")
        if found:
            return found["id"]
    who = {k: c[k] for k in ("phone", "email") if c[k]}
    if not who:
        return None
    a = fulfillment._ask(ADD, {"c": {**name, **who}}, SCOPES).get("customerCreate") or {}
    if a.get("userErrors") or not a.get("customer"):
        why = "; ".join(e["message"] for e in a.get("userErrors") or [])
        log(f"[TO-SHOPIFY] customer {cid} refused: {why[:300]}")
        raise Wrong(f"Shopify does not accept this customer: {why[:200] or 'no reason given'}. Please check the contact number and "
                    "mail id of the customer. Nothing was saved.")
    log(f"[TO-SHOPIFY] customer {cid} added in {shopify_create.SHOP}")
    return a["customer"]["id"]


def people(cur, cid):
    """(customer, address) for Shopify of our customer; None = not known."""
    if not cid:
        return None, None
    cur.execute("""SELECT name, phone_e164 AS phone, email::text AS email, address_line, city, emirate_state, country_code
                     FROM crm.customers WHERE id = %s""", (cid,))
    c = cur.fetchone()
    first, _, last = " ".join((c["name"] or "").split()).partition(" ")
    name = {k: v for k, v in (("firstName", first), ("lastName", last)) if v}
    sid = shop_customer(cur, cid, c, name)
    customer = {"toAssociate": {"id": sid}} if sid else None
    if not (c["address_line"] or c["city"]):
        return customer, None
    country = (c["country_code"] or "").strip().upper() or ("AE" if (c["phone"] or "").startswith("+971") else None)
    state = EMIRATES.get(re.sub("[^a-z]", "", (c["emirate_state"] or "").lower())) if country == "AE" else None
    address = {**name, "address1": c["address_line"], "city": c["city"], "phone": c["phone"], "countryCode": country,
               "provinceCode": state}
    return customer, {k: v for k, v in address.items() if v}


def find_made(key):
    """The Shopify order that was made with this key before, or None."""
    for o in fulfillment._ask(FIND, {"q": f'source_identifier:"{key}"'}, SCOPES).get("orders", {}).get("nodes") or []:
        if o.get("sourceIdentifier") == key:
            return o
    return None


def build(cur, key, cid, lines, ship_charge, total, pay):
    """What is sent to Shopify. lines = [(sku, qty, price)]"""
    tax = (total * VAT / (1 + VAT)).quantize(Decimal("0.01"), ROUND_HALF_UP)
    o = {"sourceIdentifier": key, "currency": "AED", "taxesIncluded": True,
         "financialStatus": "PAID" if pay == "paid" else "PENDING",
         "lineItems": [{"variantId": variant(sku, qty), "quantity": qty, "priceSet": aed(price), "requiresShipping": True}
                       for sku, qty, price in lines]}
    if tax:
        o["taxLines"] = [{"title": "VAT", "rate": str(VAT), "priceSet": aed(tax)}]
    if ship_charge:
        o["shippingLines"] = [{"title": "Shipping", "priceSet": aed(ship_charge)}]
    if pay == "paid" and total:
        o["transactions"] = [{"kind": "SALE", "status": "SUCCESS", "gateway": "manual", "amountSet": aed(total)}]
    customer, address = people(cur, cid)        # last: a product problem must not leave a new customer in Shopify
    if customer:
        o["customer"] = customer
    if address:
        o["shippingAddress"] = address
    return o


def create(cur, key, cid, lines, ship_charge, total, pay):
    """Makes the order in Shopify -> (Shopify's order id, its number like #1077). Raises Wrong when nothing was made."""
    from crm_new import Wrong
    if fulfillment._closed():
        raise Wrong("The order cannot be created in Shopify from here. Please take the tick off Also create in Shopify.")
    made = find_made(key)                                          # a try before this one, whose answer got lost
    if not made:
        order = build(cur, key, cid, lines, ship_charge, total, pay)
        try:
            d = shopify_create.shopify_graphql(CREATE, {"o": order, "p": {
                "inventoryBehaviour": "DECREMENT_OBEYING_POLICY", "sendReceipt": False, "sendFulfillmentReceipt": False}})
        except Exception as ex:                                    # perhaps made, perhaps not: look for it
            log(f"[TO-SHOPIFY] {type(ex).__name__}: {str(ex)[:200]}")
            for _ in range(LOOK_TRIES):
                time.sleep(2)
                made = find_made(key)
                if made:
                    break
            else:
                raise Wrong("Shopify did not answer, so nothing was saved here. Please look in Shopify first: if the order is "
                            "there, it comes into this list by itself. If not, click Save order again.")
        else:
            a = (d.get("data") or {}).get("orderCreate") or {}
            if "access denied" in str(d.get("errors")).lower() or "ACCESS_DENIED" in str(d.get("errors")):
                log(f"[TO-SHOPIFY] {d['errors']}")
                raise Wrong(f"Shopify does not allow this. Add the scopes {SCOPES} to the Shopify app. Nothing was saved.")
            if d.get("errors") or a.get("userErrors") or not a.get("order"):
                why = "; ".join(str(e.get("message")) for e in a.get("userErrors") or d.get("errors") or [] if isinstance(e, dict))
                log(f"[TO-SHOPIFY] refused: {why[:300]}")
                raise Wrong(f"Shopify refused: {why[:200] or 'no reason given'}. Nothing was saved.")
            made = a["order"]
    if Decimal(made["totalPriceSet"]["shopMoney"]["amount"]) != total:    # the form was changed after a lost answer
        raise Wrong(f"Shopify made order {made['name']} already, with another total. It comes into this list by itself. "
                    "Please open a new form for another order.")
    log(f"[TO-SHOPIFY] order {made['name']} made in {shopify_create.SHOP}")
    return str(made["legacyResourceId"]), made["name"]
