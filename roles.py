"""
Settings -> Role management  (/settings/roles)          TEST SITE, 2026-12-11
================================================================================
User: "add role management in test site". Chosen: "Yes, fully" (what is ticked for a role controls what its users
can see and press), "Move to design table" (logins in ops.users), User role "Same as today".

A ROLE = a name + the permissions ticked for it (design tables ops.roles, ops.permissions, ops.role_permissions).
Each user gets ONE role on Settings -> User management. Every page and button checks its permission with
auth.can("...") - which button needs which permission is listed on the page (PERMISSION_HELP below).

Rules:
  - Super admin (code main_admin; renamed from "Main admin" 2026-12-14, user: "instead of main admin change to
    super admin"): always everything, cannot be changed or removed (only the main admin user has it).
  - You cannot take "Manage users" away from your own role (you would lock yourself out).
  - A role that users still have cannot be removed (give them another role first). Main admin, Admin and User
    are never removed (User is the role a new user starts with).
  - Works after /newdb-users/run?secret=... (logins moved to ops.users). Before that the page says so and saves nothing.
  - Every change is written to Change history (ops.audit_log, table "ops.roles").
  - PRODUCTION (2026-12-19, user: "in role management Need option to select create, edit, delete separately at access
    management. seperate options for create ,edit ,delete ( checkbox near heading to view)"): Item Master, Bundles
    and CRM have View (tick next to the heading) + Create + Edit + Delete. Ticking Create / Edit / Delete also ticks
    View (you cannot change what you cannot see); unticking View unticks them. Competitor table: View = its heading tick.

  - TEST SITE (2026-12-31, user: "add crm ,photo extractor and all the options that present in competitor syestem  in role
    management"): every page of the menu has its own box, CRM is split into Orders, Customers and WhatsApp messages, and
    the Photo extractor has View + Create + Edit + Delete. The menu shows only the pages a role may see.

Where things are:
  SECTION 1  PERMISSION_HELP  -> what each permission opens (shown under its tick box)
  SECTION 2  render_box()     -> the page (inserted into Settings, competitors_page.py SECTION 8b2)
  SECTION 3  routes           -> POST /settings/roles/add | /save | /delete
"""

import re
from urllib.parse import quote

from flask import Blueprint, request, redirect, g, render_template_string

import auth

roles_bp = Blueprint("roles", __name__)


def log(*a):
    print(*a, flush=True)


# ============================================================ SECTION 1: what each permission opens
# 2026-12-31 (user: "add crm ,photo extractor and all the options that present in competitor syestem  in role management"):
# one box for every page of the menu, in the order of the menu
GROUPS = [("competitor", "Competitor table"), ("pricing", "Competitor table: prices"), ("shops", "Competitors"),
          ("brandstore", "Brands Store"), ("settings", "Settings"), ("users", "Settings: users and roles"),
          ("items", "Item Master"), ("runs", "Item Master: Run history"), ("history", "Item Master: Change history"),
          ("brands", "Item Master: Brands"), ("bundles", "Item Master: Bundles"), ("orders", "CRM: Orders"),
          ("customers", "CRM: Customers"), ("whatsapp", "CRM: WhatsApp messages"), ("crm", "CRM: campaigns"),
          ("extractor", "Photo extractor"), ("purchasing", "Purchasing")]
PERMISSION_HELP = {
    "competitor.view": "Competitor table page",
    "competitor.match": "OK / Not OK, Edit link, Add new link, Manual sync, Run again, shop downloads and matching",
    "pricing.update": "LOP / MOP, Update price (the button is only for admins), Skip automatic price, Load prices from Shopify",
    "shops.view": "Every shop in the Competitors menu",
    "brandstore.view": "Every shop in the Brands Store menu",
    "settings.view": "Auto discount rate, Automate and Orders pages in Settings",
    "settings.pricing": "Save on Auto discount rate, brand rates, Automatic price history page",
    "settings.automate": "Run 1 brands a day (Automate), Auto ticks on the Brands page",
    "settings.orders": "Settings -> Orders: add, change and remove shipping carriers",
    "users.manage": "Settings -> User management and Role management",
    # 2026-12-19: Create / Edit / Delete separately, View = the tick next to the heading
    "items.view": "Item Master page",
    "items.create": "Create a new item, Create in website",
    "items.edit": "Edit, barcode, stock, description, Load from Airtable, Sync the stock",
    "items.delete": "Delete (Item Master card)",
    "runs.view": "Run history page",
    "history.view": "Change history page and the Change history links on the cards (all lists, who changed what)",
    "brands.view": "Brands page",
    "brands.create": "Create new (brand)",
    "brands.edit": "Refresh all, Refresh one brand",
    "bundles.view": "Bundles pages",
    "bundles.create": "Create bundle, Preview / Load bundles from Airtable, Create / Update in website",
    "bundles.edit": "Edit, Create product description",
    "bundles.delete": "Delete (bundle card)",
    "orders.view": "Orders page",
    "orders.create": "Create new order",
    "orders.edit": "Payment reference, Mark as fulfilled, Edit tracking, Cancel fulfillment, Cancel order",
    "orders.delete": "Remove (order card)",
    "customers.view": "Customers page and the customer's details with order history",
    "customers.create": "Create new customer",
    "customers.edit": "Edit name, Edit number",
    "customers.delete": "Remove (customer card), also removes their WhatsApp messages",
    "whatsapp.view": "WhatsApp messages page, Chat link on the customer card",
    "crm.campaigns": "(not built yet)",
    "extractor.view": "Saved data, Search, Export Excel",
    "extractor.create": "Upload / take a photo, Extract items, Save selected items",
    "extractor.edit": "Generate SKU, Update SKUs",
    "extractor.delete": "Delete selected (deleting ALL its data at once also needs Manage users)",
    "purchasing.edit": "(Purchasing pages are not built yet)",
}
FIXED_ROLE = "main_admin"                     # always everything, never changed
SPLIT_GROUPS = ("settings", "items", "brands", "bundles", "orders", "customers", "extractor")    # Create / Edit / Delete need View (2026-12-19)


def back(msg=None, error=None):
    return redirect("/settings/roles?" + ("msg=" + quote(msg) if msg else "error=" + quote(error or "")))


# ============================================================ SECTION 2: the page
ROLES_CSS = """
 .rlist{display:flex;flex-direction:column;gap:14px;margin-top:16px}
 .rcard{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:16px 18px}
 .rhead{display:flex;justify-content:space-between;align-items:baseline;gap:10px;flex-wrap:wrap}
 .rhead b{font-size:18px} .rhead .umeta{margin:0}
 .rgroups{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(100%,330px),1fr));gap:12px;margin-top:14px}
 .rgroup{border:1px solid var(--line);border-radius:12px;padding:10px 14px}
 .rgtitle{display:flex;align-items:center;gap:14px;flex-wrap:wrap}
 .rgtitle>span{color:var(--muted);font-size:12px;text-transform:uppercase;letter-spacing:.04em}
 .rview{display:flex;align-items:center;gap:6px;font-size:14px;cursor:pointer}
 .rview input{width:16px;height:16px;accent-color:#f2d675}
 .rgroup.split .rperm{padding-left:4px}
 .rperm{display:flex;gap:10px;align-items:flex-start;padding:6px 0;font-size:15px}
 .rperm input{width:18px;height:18px;margin-top:2px;accent-color:#f2d675;flex-shrink:0}
 .rperm small{display:block;color:var(--muted);font-size:13px;margin-top:2px}
 .rwhat{padding:0 0 0 4px} .rwhat small{margin:4px 0 0}
 .ract{display:flex;gap:8px;margin-top:12px;flex-wrap:wrap}
 .ract .save{background:#f2d675;color:#1c1b19;border:0;border-radius:10px;padding:9px 18px;font-size:15px;font-weight:700;cursor:pointer}
"""

ROLES_HTML = """
{% if msg %}<p class="ok">{{ msg }}</p>{% endif %}
{% if error %}<p class="err">{{ error }}</p>{% endif %}
{% if not allowed %}
<div class="empty"><b>Only users who can manage users can change roles.</b><br>Ask an admin.</div>
{% elif not moved %}
<div class="empty"><b>Role management is not switched on yet.</b><br>The logins are still in the old table.
  Open <code>/newdb-users/test?secret=...</code> and then <code>/newdb-users/run?secret=...</code> to move them;
  after that the roles below can be changed.</div>
{% endif %}
{% if allowed %}
{% if moved %}
<form class="dform" method="post" action="/settings/roles/add"
      onsubmit="console.log('[ROLES] Add role: ' + this.name.value)">
  <label>Add a role</label>
  <div class="urow">
    <input name="name" placeholder="Role name (e.g. Pricing team)" required maxlength="40" autocomplete="off">
    <input name="description" placeholder="What is it for? (optional)" maxlength="120" autocomplete="off" style="flex:1;min-width:220px">
    <button type="submit">Add role</button>
  </div>
  <p class="hint">A new role starts with nothing ticked. Tick what its users may see and press, then Save.</p>
</form>
{% endif %}
<div class="rlist">
  {% for r in roles %}
  <form class="rcard" method="post" action="/settings/roles/save"
        onsubmit="console.log('[ROLES] Save {{ r.code }}: ' + Array.from(this.querySelectorAll('input[name=perm]:checked')).map(function (i) { return i.value; }).join(', '))">
    <input type="hidden" name="code" value="{{ r.code }}">
    <div class="rhead"><b>{{ r.name }}</b>
      <span class="umeta">{{ r.users }} user{{ '' if r.users == 1 else 's' }}{% if r.description %} · {{ r.description }}{% endif %}</span></div>
    <div class="rgroups">
    {% for gkey, glabel in groups %}{% set ps = r.perms_in[gkey] %}{% if ps %}
    {# 2026-12-19: the group's ".view" permission = the tick next to the heading; Create / Edit / Delete below #}
    {% set vcode = gkey ~ '.view' %}{% set v = ps|selectattr('code', 'equalto', vcode)|list|first %}
    <div class="rgroup{{ ' split' if gkey in split_groups else '' }}" data-group="{{ gkey }}">
      <div class="rgtitle"><span>{{ glabel }}</span>
      {% if v %}<label class="rview" title="{{ help.get(v.code, v.description) }}"><input type="checkbox" name="perm" class="viewbox" value="{{ v.code }}"{{ ' checked' if v.on else '' }}{{ ' disabled' if r.fixed or not moved else '' }}> View</label>{% endif %}
      </div>
      {% if v %}<div class="rperm rwhat"><small>{{ help.get(v.code, '') }}</small></div>{% endif %}
      {% for p in ps if p.code != vcode %}
      <label class="rperm"><input type="checkbox" name="perm" value="{{ p.code }}"{{ ' checked' if p.on else '' }}{{ ' disabled' if r.fixed or not moved else '' }}>
        <span>{{ p.description }}<small>{{ help.get(p.code, '') }}</small></span></label>
      {% endfor %}
    </div>
    {% endif %}{% endfor %}
    </div>
    {% if r.fixed %}<p class="hint">Super admin always has everything and cannot be changed.</p>
    {% elif moved %}
    <div class="ract"><button type="submit" class="save">Save</button>
      {% if r.code not in ('admin', 'user') %}
      <button type="submit" class="sbtn red" formaction="/settings/roles/delete" formnovalidate
              onclick="if ({{ r.users }} > 0) { alert('{{ r.users }} user(s) still have this role. Give them another role first (User management).'); return false; } return confirm('Remove the role {{ r.name }}?');">Remove role</button>
      {% endif %}</div>
    {% endif %}
  </form>
  {% endfor %}
</div>
<script>
console.log("[ROLES] Page: {{ roles|length }} roles, role management {{ 'on' if moved else 'not switched on yet' }}");
// 2026-12-19: boxes with View + other ticks - ticking Create / Edit / Delete ticks View; unticking View unticks them
document.querySelectorAll(".rgroup.split").forEach(function (grp) {
  var view = grp.querySelector(".viewbox");
  if (!view) return;
  var others = grp.querySelectorAll(".rperm input[name=perm]");
  view.addEventListener("change", function () {
    if (!view.checked) others.forEach(function (i) { if (i.checked) { i.checked = false; console.log("[ROLES] View off -> " + i.value + " off"); } });
  });
  others.forEach(function (i) {
    i.addEventListener("change", function () {
      if (i.checked && !view.checked) { view.checked = true; console.log("[ROLES] " + i.value + " on -> " + view.value + " on"); }
    });
  });
});
</script>
{% endif %}
"""


def render_box():
    """Role management box for Settings (competitors_page.py SECTION 8b2)."""
    allowed = auth.can("users.manage")
    roles, moved = [], False
    auth.ensure_split_permissions()                       # 2026-12-19: Create / Edit / Delete ticks exist
    try:
        conn, cur = auth.users_db()
        try:
            moved = auth.logins_moved(cur)
            if allowed:
                cur.execute("SELECT code, description FROM ops.permissions")
                pdesc = {r["code"]: r["description"] for r in cur.fetchall() if r["code"] not in auth.RETIRED}
                order = [c for c in auth.ALL_PERMISSIONS if c in pdesc] + sorted(set(pdesc) - set(auth.ALL_PERMISSIONS))
                cur.execute("""SELECT r.code, r.name, r.description,
                                      (SELECT count(*) FROM ops.users u WHERE u.role_code = r.code) AS users,
                                      ARRAY(SELECT permission_code FROM ops.role_permissions p
                                             WHERE p.role_code = r.code) AS perms
                                 FROM ops.roles r
                                ORDER BY CASE r.code WHEN 'main_admin' THEN 0 WHEN 'admin' THEN 1 WHEN 'user' THEN 2
                                                     WHEN 'viewer' THEN 3 ELSE 4 END, r.name""")
                for r in cur.fetchall():
                    on = set(r["perms"] or [])
                    perms_in = {k: [] for k, _ in GROUPS}
                    for c in order:
                        gk = c.split(".")[0]
                        perms_in.setdefault(gk, []).append({"code": c, "description": pdesc[c], "on": c in on})
                    roles.append({**r, "fixed": r["code"] == FIXED_ROLE, "perms_in": perms_in})
        finally:
            cur.close()
            conn.close()
    except Exception as ex:
        log(f"[ROLES] Page could not be loaded: {ex}")
        return f'<p class="err">Role management could not be loaded: {ex}</p>'
    log(f"[ROLES] Page opened by {g.get('user')}: {len(roles)} roles, moved={moved}")
    return render_template_string(ROLES_HTML, roles=roles, groups=GROUPS, help=PERMISSION_HELP, moved=moved,
                                  split_groups=SPLIT_GROUPS, allowed=allowed, msg=request.args.get("msg"), error=request.args.get("error"))


# ============================================================ SECTION 3: routes
def guard(cur):
    """Error text when this change is not allowed now, else None."""
    if not auth.can("users.manage"):
        log(f"[ROLES] Refused: {g.get('user')} cannot manage users")
        return "Only users who can manage users can change roles."
    if not auth.logins_moved(cur):
        return "Role management is not switched on yet (open /newdb-users/run first)."
    return None


@roles_bp.post("/settings/roles/add")
def roles_add():
    name = (request.form.get("name") or "").strip()
    desc = (request.form.get("description") or "").strip() or None
    code = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")[:40]
    if not name or not code:
        return back(error="Type a role name (letters or numbers).")
    import audit
    conn, cur = auth.users_db()
    try:
        if (err := guard(cur)):
            return back(error=err)
        cur.execute("SELECT 1 FROM ops.roles WHERE code = %s OR lower(name) = lower(%s)", (code, name))
        if cur.fetchone():
            return back(error=f"A role called '{name}' already exists.")
        cur.execute("INSERT INTO ops.roles (code, name, description) VALUES (%s, %s, %s)", (code, name, desc))
        audit.write(cur, "ops.roles", code, None, {"name": name, "description": desc, "permissions": []})
        conn.commit()
        log(f"[ROLES] {g.get('user')} added role '{name}' ({code})")
        return back(msg=f"Role '{name}' added. Tick its permissions and press Save.")
    finally:
        cur.close()
        conn.close()


@roles_bp.post("/settings/roles/save")
def roles_save():
    code = request.form.get("code") or ""
    wanted = set(request.form.getlist("perm"))
    import audit
    conn, cur = auth.users_db()
    try:
        if (err := guard(cur)):
            return back(error=err)
        if code == FIXED_ROLE:
            return back(error="Super admin always has everything and cannot be changed.")
        cur.execute("SELECT name FROM ops.roles WHERE code = %s", (code,))
        row = cur.fetchone()
        if not row:
            return back(error="Role not found.")
        cur.execute("SELECT code FROM ops.permissions")
        known = {r["code"] for r in cur.fetchall()}
        wanted &= known
        for gk in SPLIT_GROUPS:                     # 2026-12-19: Create / Edit / Delete need View (same as the page)
            if any(p.startswith(gk + ".") and p != gk + ".view" for p in wanted) and gk + ".view" in known:
                wanted.add(gk + ".view")
        cur.execute("SELECT permission_code FROM ops.role_permissions WHERE role_code = %s", (code,))
        before = {r["permission_code"] for r in cur.fetchall()}
        wanted = (wanted - auth.RETIRED) | (before & auth.RETIRED)     # not shown on the page: stay as they are
        if code == g.get("role") and "users.manage" not in wanted:
            return back(error="You cannot take 'Manage users' away from your own role (you would be locked out).")
        if before == wanted:
            return back(msg=f"'{row['name']}': nothing changed.")
        cur.execute("DELETE FROM ops.role_permissions WHERE role_code = %s", (code,))
        for p in sorted(wanted):
            cur.execute("INSERT INTO ops.role_permissions (role_code, permission_code) VALUES (%s, %s)", (code, p))
        audit.write(cur, "ops.roles", code, {"permissions": sorted(before)}, {"permissions": sorted(wanted)})
        conn.commit()
        log(f"[ROLES] {g.get('user')} saved role '{code}': +{sorted(wanted - before)} -{sorted(before - wanted)}")
        return back(msg=f"'{row['name']}' saved. Its users see the change at their next click.")
    finally:
        cur.close()
        conn.close()


@roles_bp.post("/settings/roles/delete")
def roles_delete():
    code = request.form.get("code") or ""
    import audit
    conn, cur = auth.users_db()
    try:
        if (err := guard(cur)):
            return back(error=err)
        if code in (FIXED_ROLE, "admin", "user"):             # User = the role new users start with
            return back(error="Super admin, Admin and User cannot be removed (their ticks can be changed).")
        cur.execute("SELECT name FROM ops.roles WHERE code = %s", (code,))
        row = cur.fetchone()
        if not row:
            return back(error="Role not found.")
        cur.execute("SELECT count(*) AS n FROM ops.users WHERE role_code = %s", (code,))
        n = cur.fetchone()["n"]
        if n:
            return back(error=f"{n} user(s) still have the role '{row['name']}'. Give them another role first.")
        cur.execute("SELECT permission_code FROM ops.role_permissions WHERE role_code = %s", (code,))
        before = sorted(r["permission_code"] for r in cur.fetchall())
        cur.execute("DELETE FROM ops.roles WHERE code = %s", (code,))         # its ticks go with it (ON DELETE CASCADE)
        audit.write(cur, "ops.roles", code, {"name": row["name"], "permissions": before}, None)
        conn.commit()
        log(f"[ROLES] {g.get('user')} removed role '{code}'")
        return back(msg=f"Role '{row['name']}' removed.")
    finally:
        cur.close()
        conn.close()
