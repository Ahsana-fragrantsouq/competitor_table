"""
Settings -> Orders  (/settings/orders)  = the shipping carriers                          TEST SITE 2026-12-30, PRODUCTION 2026-12-31
=============================================================================================================
PRODUCTION (2026-12-31, user: "yes prepare the first four for live without notify customer"): moved from the test site.
User (2026-12-30): "in settings add "Orders " option . in that option to create shipping carriers with options carrier
name and tracking link.and remove others from shipping carrier in order".

The carriers made here are the "Shipping carrier" list of Mark as fulfilled / Edit tracking on the Orders page (there is no
"Other" there any more). Until the first change the list is Aramex + Professional without a link.
Tracking link: {tracking} is replaced by the tracking number; a link that ends with "=" gets the number behind it; any
other link opens as it is. With a link the tracking number can be clicked on the order card, and the link goes to
Shopify with the shipment (Shopify does not know Aramex / Professional in the UAE and makes no link by itself).
Removing or renaming a carrier does not change orders that were shipped before.

Saved in app_settings 'shipping_carriers' (JSON list of {"name", "link"}) + Change history. Who: permission settings.orders.
"""
import json
import re
from urllib.parse import quote, urlsplit

from flask import Blueprint, g, render_template_string

import audit

order_settings_bp = Blueprint("order_settings", __name__)
KEY = "shipping_carriers"
FIRST = [{"name": "Aramex", "link": ""}, {"name": "Professional", "link": ""}]


def log(*a):
    """Print to the Render log (lines start with [CARRIERS])."""
    print(*a, flush=True)


# ============================================================ SECTION 1: the list (also used by fulfillment.py, orders.py)
def carriers(cur):
    """[{"name": "Aramex", "link": "https://...{tracking}"}, ...] in the order they were made."""
    cur.execute("SELECT to_regclass('app_settings') AS t")
    if not cur.fetchone()["t"]:
        return [dict(c) for c in FIRST]
    cur.execute("SELECT value FROM app_settings WHERE key = %s", (KEY,))
    r = cur.fetchone()
    try:
        saved = json.loads(r["value"]) if r and r["value"] else None
    except ValueError:
        saved = None
    if not isinstance(saved, list):
        return [dict(c) for c in FIRST]
    typed = [{"name": n, "link": ""} for n in saved if isinstance(n, str)]       # typed under "Other" before 2026-12-30
    return ([dict(c) for c in FIRST] + typed if typed else []) + [c for c in saved if isinstance(c, dict)]


def find(known, name):
    """The carrier with this name (small / capital letters do not matter), or None."""
    return next((c for c in known if c["name"].lower() == (name or "").lower()), None)


def track_url(known, carrier, number):
    """The page that follows this tracking number, or None when the carrier has no tracking link."""
    link = (find(known, carrier) or {}).get("link")
    if not link:
        return None
    n = quote(number, safe="")
    return link.replace("{tracking}", n) if "{tracking}" in link else link + n if link.endswith("=") else link


# ============================================================ SECTION 2: save
def read_link(v):
    from crm_new import Wrong
    link = re.sub(r"\{[^{}]*\}", "{tracking}", str(v or "").strip())             # {Tracking Number} is fine too
    if not link:
        return ""
    if len(link) > 500:
        raise Wrong("The tracking link is too long (500 letters at most).")
    try:
        u = urlsplit(link)
        good = u.scheme in ("http", "https") and "." in (u.hostname or "") and "{" not in u.netloc
    except ValueError:
        good = False
    if not good or re.search(r"[\s\x00-\x1f<>\"'\\^`|]", link) or re.search(r"[{}]", link.replace("{tracking}", "")):
        raise Wrong("The tracking link is not correct. It must be a full link that starts with https://")
    return link


def save_carrier(cur, b):
    """Body {"old": "", "name": "Aramex", "link": "https://..."}. old = the carrier to change (empty = a new one);
    "remove": true takes it off the list."""
    from crm_new import Wrong
    cur.execute("SELECT pg_advisory_xact_lock(hashtext('shipping carriers'))")   # two people at once: both changes are kept
    known = carriers(cur)
    before = [dict(c) for c in known]
    row = None
    if b.get("old"):
        row = find(known, str(b["old"]))
        if not row:
            raise Wrong("This carrier is not in the list any more. Please refresh the page.")
    if b.get("remove"):
        if not row:
            raise Wrong("Please choose a carrier.")
        known.remove(row)
    else:
        name = " ".join(str(b.get("name") or "").replace("\x00", "").split())
        if not name:
            raise Wrong("Please type the carrier name.")
        if len(name) > 60:
            raise Wrong("The carrier name is too long (60 letters at most).")
        same = find(known, name)
        if same and same is not row:
            raise Wrong(f"{same['name']} is in the list already.")
        link = read_link(b.get("link"))
        if row:
            row.update(name=name, link=link)
        else:
            known.append({"name": name, "link": link})
    if known != before:
        cur.execute("""INSERT INTO app_settings (key, value, updated_by) VALUES (%s, %s, %s)
                       ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_by = EXCLUDED.updated_by,
                                                       updated_at = NOW()""", (KEY, json.dumps(known), g.get("user")))

        def words(cs):
            return "; ".join(" ".join([c["name"], c["link"]]).strip() for c in cs)
        audit.write(cur, "app_settings", KEY, {"value": words(before)}, {"value": words(known)})
        log(f"[CARRIERS] {g.get('user')}: {words(before)} -> {words(known)}")
    return {}


@order_settings_bp.post("/settings/orders/carrier")
def settings_carrier():
    from crm_new import save                     # permission check, database, error texts of the CRM forms
    return save(save_carrier, "settings.orders")


# ============================================================ SECTION 3: the page (inside Settings, competitors_page.py 8b3)
BOX_HTML = """
{% if not allowed %}
<div class="empty"><b>Your role cannot change the shipping carriers.</b><br>Ask an admin (Role management: Settings, Change shipping carriers).</div>
{% else %}
<style>
 .cform input{min-width:0} .cform .cname{flex:1 1 180px} .cform .clink{flex:3 1 320px}
 .cform .csaid{flex:1 1 100%;margin:0;font-size:14px;color:var(--muted)} .cform .csaid:empty{display:none} .cform .csaid.bad{color:#e0806c}
 .crow{padding:14px 18px;border-top:1px solid var(--line)} .crow:first-child{border-top:0} .crow .sbtn{min-height:42px}
</style>
<form class="dform cform" data-old="" autocomplete="off">
  <label for="newcarrier">Add a shipping carrier</label>
  <div class="urow">
    <input class="cname" id="newcarrier" name="name" placeholder="Carrier name" aria-label="Carrier name" required maxlength="60">
    <input class="clink" name="link" type="url" placeholder="Tracking link (optional), e.g. https://carrier.com/track?no={tracking}"
           aria-label="Tracking link" maxlength="500">
    <button type="submit">Add carrier</button>
    <p class="csaid" role="status"></p>
  </div>
  <p class="hint">In the tracking link, write <b>{tracking}</b> where the tracking number must go. The tracking number on the
    order can then be clicked.</p>
</form>
{% if carriers %}<div class="ulist">
  {% for c in carriers %}<form class="cform crow" data-old="{{ c.name }}" autocomplete="off"><div class="urow">
    <input class="cname" name="name" value="{{ c.name }}" aria-label="Carrier name" required maxlength="60">
    <input class="clink" name="link" type="url" value="{{ c.link }}" placeholder="No tracking link" aria-label="Tracking link of {{ c.name }}" maxlength="500">
    <button type="submit" class="csave">Save</button>
    <button type="button" class="sbtn red cremove">Remove</button>
    <p class="csaid" role="status"></p></div></form>{% endfor %}
</div>{% else %}<div class="empty" style="margin-top:16px">No shipping carriers yet.</div>{% endif %}
<p class="hint">These carriers are the Shipping carrier list on the Orders page. Changing or removing one does not change orders
  that were shipped before.</p>
<script>
  document.querySelectorAll(".cform").forEach(function (f) {
    var said = f.querySelector(".csaid"), old = f.dataset.old, buttons = f.querySelectorAll("button");
    function send(body) {
      buttons.forEach(function (b) { b.disabled = true; });
      said.className = "csaid"; said.textContent = "Saving...";
      fetch("/settings/orders/carrier", {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)})
        .then(function (r) { return r.json(); })
        .then(function (x) { if (!x.ok) throw new Error(x.error); location.reload(); })
        .catch(function (x) { said.className = "csaid bad"; said.textContent = "Not saved: " + x.message;
                              buttons.forEach(function (b) { b.disabled = false; }); });
    }
    f.addEventListener("submit", function (e) {
      e.preventDefault(); send({old: old, name: f.elements.name.value, link: f.elements.link.value});
    });
    var r = f.querySelector(".cremove");
    if (r) r.onclick = function () {
      if (confirm("Remove " + old + " from the shipping carriers? Orders shipped with it stay as they are.")) send({old: old, remove: true});
    };
  });
</script>
{% endif %}
"""


def render_box(cur):
    import auth
    return render_template_string(BOX_HTML, allowed=auth.can("settings.orders"), carriers=carriers(cur))
