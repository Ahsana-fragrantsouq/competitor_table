"""
Login for the Competitor Table app (several users, each with a username + password).

All users live ONLY in the database (table app_users in french_fragrance_db), managed on the page
Settings -> User management. Passwords are saved hashed (never readable). Role = admin or user.
    admin -> everything + User management
    user  -> everything except User management
ROLE MANAGEMENT (test site, 2026-12-11): after /newdb-users/run the logins are in ops.users (database v2) and each
role (Settings -> Role management, roles.py) has its own ticked permissions; every page / button checks its permission
with can("...") (PATH_PERMISSIONS below + the check in each button's own file). Before that run: admin = all, user =
see competitor table + Update price (same as before).
There is always at least one active admin: the last admin cannot be removed, disabled or made a user.

One-time move from Render: if Render -> Environment still has USERS (name:pass;name2:pass2) and the
app_users table is EMPTY, those users are copied into the database as admins (passwords hashed) at start-up.
After the first deploy, delete USERS from Render - it is not used any more.

EMERGENCY reset (when every admin is locked out / forgot the password):
  Render -> Environment add  RESET_ADMIN = ashref:NewPassword123   -> deploy
  At start-up that user gets the new password, becomes an ACTIVE ADMIN and is unlocked (see the logs).
  Then DELETE RESET_ADMIN from Render (while it is set, every deploy resets that password again).

Wrong passwords: after 5 wrong tries the username is locked for 15 minutes
(an admin can unlock it at once by setting a new password, or with Enable).
  SECRET_KEY  = any long random text (keeps people logged in after a deploy; without it everyone must log in again)

What is protected: every page and button (/competitors, Update price, OK / Not OK, Update all ...).
Not protected:
  /           health check for Render
  /login, /logout
  ONLY the run / status / test links (RUN_PATH below) opened with the correct ?secret=...
  (the secret no longer opens the competitor table, Update price, Settings ...)

Plugged into app.py:
  from auth import auth_bp, init_auth
  app.register_blueprint(auth_bp)
  init_auth(app)
"""

import os
import re
import hashlib
import hmac
import time
import secrets
from datetime import timedelta
from urllib.parse import urlparse, quote, urlencode

import psycopg2
import psycopg2.extras
from flask import Blueprint, request, session, redirect, jsonify, render_template_string, g, current_app
from werkzeug.security import generate_password_hash, check_password_hash

auth_bp = Blueprint("auth", __name__)

OPEN_PATHS = {"/", "/login", "/logout", "/favicon.ico"}     # pages anyone can open


def auth_log(*args):
    print(*args, flush=True)


def env_users():
    """OLD Render USERS env var 'name:pass;name2:pass2' -> {"name": "pass"}.
    Only used ONCE to copy those users into the database (import_env_users). Not used for login."""
    users = {}
    for part in (os.environ.get("USERS") or "").replace("\n", ";").split(";"):
        if ":" in part:
            name, pw = part.split(":", 1)
            if name.strip() and pw:
                users[name.strip().lower()] = pw
    return users


# ---------------------------------------------------------------- users saved in the database (User management)
USERS_CREATE = """
CREATE TABLE IF NOT EXISTS app_users (
    username       TEXT PRIMARY KEY,            -- lower case, e.g. 'rayhaan'
    password_hash  TEXT NOT NULL,               -- hashed password (the real password is never saved)
    role           TEXT NOT NULL DEFAULT 'user',-- 'admin' or 'user'
    active         BOOLEAN NOT NULL DEFAULT TRUE,  -- FALSE = disabled, cannot log in
    created_by     TEXT,
    created_at     TIMESTAMP DEFAULT NOW(),
    last_login     TIMESTAMP
);
ALTER TABLE app_users ADD COLUMN IF NOT EXISTS failed_logins INT NOT NULL DEFAULT 0;   -- wrong passwords in a row
ALTER TABLE app_users ADD COLUMN IF NOT EXISTS locked_until  TIMESTAMP;                -- locked until this time
"""
ROLES = ("admin", "user")                         # roles BEFORE the logins move (after it: ops.roles, any role)
NAME_RE = re.compile(r"^[a-z0-9._-]{2,30}$")      # allowed usernames
# MAIN ADMIN (owner): always an active admin. Other admins cannot change its password, make it a user,
# disable it or remove it - only the main admin can change its own password. Change the name here if needed.
MAIN_ADMIN = "ashref"
MIN_PASSWORD = 8                                  # for new / changed passwords (old ones keep working)
# QA FIX QA-7 (PRODUCTION 2026-12-19, user: "yes start step 1 login and security"; same as the test site): before, any 8 characters were enough ("password" was
# accepted). New / changed passwords now also need a letter AND a number, must not be a well-known password and must
# not contain the username. Passwords saved before keep working.
COMMON_PASSWORDS = {"password", "password1", "password12", "password123", "passw0rd", "12345678", "123456789",
                    "1234567890", "qwerty123", "qwertyui", "abc12345", "abcd1234", "11111111", "00000000",
                    "iloveyou1", "welcome1", "welcome123", "admin123", "admin1234", "letmein1", "fragrant1",
                    "fragrantsouq", "fragrantsouq1", "perfume1", "perfume123", "dubai123", "uae12345"}


def password_problem(pw, username=""):
    """None when the new password is good enough, else the message shown to the admin (QA-7)."""
    if len(pw) < MIN_PASSWORD:
        return f"Password must have at least {MIN_PASSWORD} characters."
    if not re.search(r"[A-Za-z]", pw) or not re.search(r"[0-9]", pw):
        return "Password must have at least one letter and one number."
    if pw.lower() in COMMON_PASSWORDS:
        return "This password is too easy to guess. Please choose another one."
    if username and len(username) >= 3 and username.lower() in pw.lower():
        return "The password must not contain the username."
    return None


MAX_TRIES = 5                                     # wrong passwords in a row ...
LOCK_MINUTES = 15                                 # ... -> username locked for this long

# Links that may be opened with ?secret=... (or header X-Run-Secret) WITHOUT logging in:
#   /samawa/run, /ounass/status, /vperfumes/test, /essenzi/load ...  and  /competitor/match-xx, load-fi,
#   load-our-links, update-least. Everything else (pages, Update price, Settings ...) needs a login.
#   /whatsapp/incoming (production 2026-12-22, same as the test site): the WhatsApp bot saves a chat summary here
#   (whatsapp.py SECTION 3, header X-Run-Secret = RUN_SECRET; a login alone is not enough).
RUN_PATH = re.compile(r"^/([a-z-]+/(run|status|test|load)|whatsapp/incoming"
                      r"|competitor/(load-fi|load-our-links|update-least|match-[a-z]+))$")


_table_ready = False          # set to True after the table was created / updated once

# ---------------------------------------------------------------- ROLE MANAGEMENT (database v2)
# TEST SITE (2026-12-11, user: "add role management in test site"; chosen: "Yes, fully" = the permissions ticked
# for a role control every page and button; "Move to design table" = logins in ops.users; User role "Same as today").
# Before /newdb-users/run: logins in app_users, role admin = every permission, user = USER_TODAY.
# After it (app_users renamed app_users_old): logins in ops.users, each role's permissions in ops.role_permissions,
# set on Settings -> Role management (roles.py). Code checks a permission with can("items.edit").
# PRODUCTION (2026-12-19, user: "in role management Need option to select create, edit, delete separately at access
# management. seperate options for create ,edit ,delete ( checkbox near heading to view)"): Item Master, Bundles and
# CRM each have View (the tick next to the heading on Role management) + Create + Edit + Delete.
# TEST SITE (2026-12-31, user: "add crm ,photo extractor and all the options that present in competitor syestem  in role
# management"): every page of the menu has its own ticks. crm.view / create / edit / delete became orders.* + customers.* +
# whatsapp.view, extractor.use became extractor.view / create / edit / delete (RETIRED: not used or shown any more).
ALL_PERMISSIONS = ("competitor.view", "competitor.match", "pricing.update", "shops.view", "brandstore.view",
                   "settings.view", "settings.pricing", "settings.automate", "settings.orders", "users.manage",
                   "items.view", "items.create", "items.edit", "items.delete", "runs.view", "history.view",
                   "brands.view", "brands.create", "brands.edit",
                   "bundles.view", "bundles.create", "bundles.edit", "bundles.delete",
                   "orders.view", "orders.create", "orders.edit", "orders.delete",
                   "customers.view", "customers.create", "customers.edit", "customers.delete",
                   "whatsapp.view", "crm.campaigns",
                   "extractor.view", "extractor.create", "extractor.edit", "extractor.delete", "purchasing.edit")
# PRODUCTION (2027-01-01, user: "start role management in live"): same as the test site.
RETIRED = {"crm.view", "crm.create", "crm.edit", "crm.delete", "extractor.use"}
# what a 'user' could do before role management (competitor.view also opened Item Master + Bundles -> their View)
# PRODUCTION (2026-12-14, user: "add ... role management step by step in production without ... creating any problems"):
# on production Update price is admins only since 2026-12-08, so a 'user' can only look (same as today). Tick
# "pricing.update" for the User role on Settings -> Role management to allow Update price again.
USER_TODAY = ("competitor.view", "items.view", "bundles.view", "shops.view", "brandstore.view",
              "settings.view", "runs.view", "brands.view")   # without "pricing.update", see above
_moved = {"ok": False}

# The new ticks (2026-12-19). The first time the website starts with this code they are added to ops.permissions and
# every role that had one of the "from" permissions gets the new one too -> nobody can do less (or more) than before:
#   View   <- the old page rule (Item Master / Bundles pages opened with competitor.view or the old edit permission)
#   Create, Delete <- the old edit permission (which was "Create / Edit / Delete")
# This is done ONCE per new permission (only when it was not there yet), so a tick removed later is never put back.
SPLIT_PERMISSIONS = [
    ("items.view", "See the Item Master pages", ("competitor.view", "items.edit")),
    ("items.create", "Create new Item Master products and brands, Create in website", ("items.edit",)),
    ("items.delete", "Delete Item Master products", ("items.edit",)),
    ("bundles.view", "See the Bundles pages", ("competitor.view", "bundles.edit")),
    ("bundles.create", "Create bundles, load bundles from Airtable, Create in website", ("bundles.edit",)),
    ("bundles.delete", "Delete bundles", ("bundles.edit",)),
    ("crm.create", "Create new orders and customers", ("crm.edit",)),
    ("crm.delete", "Remove orders and customers", ("crm.edit",)),
    # 2026-12-31: a tick for every page of the menu (from = the permission that opened it before)
    ("shops.view", "See the Competitors pages", ("competitor.view",)),
    ("brandstore.view", "See the Brands Store pages", ("competitor.view",)),
    ("settings.view", "See the Settings pages", ("competitor.view", "settings.pricing", "crm.edit")),
    ("settings.automate", "Change Automate and automatic brands", ("settings.pricing",)),
    ("settings.orders", "Change shipping carriers", ("crm.edit",)),
    ("runs.view", "See Run history", ("items.view",)),
    ("history.view", "See Change history", ("items.edit",)),
    ("brands.view", "See the Brands page", ("items.view",)),
    ("brands.create", "Create new brands", ("items.create",)),
    ("brands.edit", "Refresh brands", ("items.edit",)),
    ("orders.view", "See the Orders page", ("crm.view",)),
    ("orders.create", "Create new orders", ("crm.create",)),
    ("orders.edit", "Edit orders", ("crm.edit",)),
    ("orders.delete", "Remove orders", ("crm.delete",)),
    ("customers.view", "See the Customers pages", ("crm.view",)),
    ("customers.create", "Create new customers", ("crm.create",)),
    ("customers.edit", "Edit customers", ("crm.edit",)),
    ("customers.delete", "Remove customers", ("crm.delete",)),
    ("whatsapp.view", "See the WhatsApp messages page", ("crm.view",)),
    ("extractor.view", "See the Photo extractor pages", ("extractor.use",)),
    ("extractor.create", "Upload photos and save items", ("extractor.use",)),
    ("extractor.edit", "Generate and change SKUs", ("extractor.use",)),
    ("extractor.delete", "Delete saved items", ("extractor.use",)),
]
SPLIT_DESCRIPTIONS = {"items.edit": "Edit Item Master products", "items.create": "Create new products, Create in website", "bundles.edit": "Edit bundles",
                      "competitor.view": "See the Competitor table page",
                      "settings.pricing": "Change the discount rate and brand rates"}
_split = {"done": False}


def ensure_split_permissions(cur=None):
    """Adds the Create / Delete / View permissions (2026-12-19) to ops.permissions once, see SPLIT_PERMISSIONS.
    Uses its OWN database connection (so it never saves half of someone else's change)."""
    if _split["done"]:
        return
    try:
        conn, own = users_db()
        try:
            _ensure_split(own)
            conn.commit()
            _split["done"] = True
        finally:
            own.close()
            conn.close()
    except Exception as ex:                                # page still works; tried again at the next click
        auth_log(f"[ROLES] Could not add the Create / Edit / Delete permissions: {ex}")


def _ensure_split(cur):
    cur.execute("SELECT to_regclass('ops.permissions') IS NOT NULL AND to_regclass('ops.role_permissions') IS NOT NULL")
    r = cur.fetchone()
    if not (list(r.values())[0] if isinstance(r, dict) else r[0]):
        return
    for code, desc, sources in SPLIT_PERMISSIONS:
        cur.execute("INSERT INTO ops.permissions (code, description) VALUES (%s, %s) ON CONFLICT (code) DO NOTHING "
                    "RETURNING code", (code, desc))
        if cur.fetchone():                                   # new -> same roles as before get it
            cur.execute("""INSERT INTO ops.role_permissions (role_code, permission_code)
                           SELECT DISTINCT role_code, %s FROM ops.role_permissions WHERE permission_code = ANY(%s)
                           ON CONFLICT DO NOTHING RETURNING role_code""", (code, list(sources)))
            got = [(x["role_code"] if isinstance(x, dict) else x[0]) for x in cur.fetchall()]
            auth_log(f"[ROLES] New permission {code} added; given to roles that had {'/'.join(sources)}: {got}")
    for code, desc in SPLIT_DESCRIPTIONS.items():
        cur.execute("UPDATE ops.permissions SET description = %s WHERE code = %s AND description <> %s",
                    (desc, code, desc))


def logins_moved(cur):
    """True after /newdb-users/run: the logins are in ops.users (old table renamed app_users_old)."""
    if _moved["ok"]:
        return True
    cur.execute("SELECT to_regclass('ops.users') IS NOT NULL AND to_regclass('public.app_users') IS NULL "
                "AND to_regclass('public.app_users_old') IS NOT NULL AS ok")
    r = cur.fetchone()
    if r and (r["ok"] if isinstance(r, dict) else r[0]):
        _moved["ok"] = True
        auth_log("[USERS] Logins are in ops.users (role management on)")
    return _moved["ok"]


def utab():
    """(table, role column, 'now' in that table's time type) of the logins table in use."""
    return ("ops.users", "role_code", "now()") if _moved["ok"] else ("app_users", "role", "LOCALTIMESTAMP")


def role_permissions(cur, role):
    """Set of permission codes of a role."""
    if not role:
        return set()
    if not _moved["ok"]:
        return set(ALL_PERMISSIONS) if role == "admin" else set(USER_TODAY)
    ensure_split_permissions(cur)                          # 2026-12-19: Create / Edit / Delete ticks (once)
    cur.execute("SELECT permission_code FROM ops.role_permissions WHERE role_code = %s", (role,))
    return {r["permission_code"] for r in cur.fetchall()}


def can(code):
    """True when the logged-in user's role has this permission (e.g. can("items.edit")). Also usable in pages:
    {% if can('items.edit') %}."""
    try:
        return code in (g.get("perms") or ())
    except RuntimeError:                                   # outside a web request (background job)
        return False


def list_roles():
    """[(code, name)] of the roles a user can be given (main admin is only for the main admin user)."""
    try:
        conn, cur = users_db()
        try:
            if not _moved["ok"]:
                return [("user", "User"), ("admin", "Admin")]
            cur.execute("SELECT code, name FROM ops.roles WHERE code <> 'main_admin' ORDER BY "
                        "CASE code WHEN 'admin' THEN 0 WHEN 'user' THEN 1 WHEN 'viewer' THEN 2 ELSE 3 END, name")
            return [(r["code"], r["name"]) for r in cur.fetchall()]
        finally:
            cur.close()
            conn.close()
    except Exception as ex:
        auth_log(f"[USERS] Could not list roles: {ex}")
        return []


# Pages / job links that have no permission check of their own (the buttons check theirs in their own file).
# First matching line wins. Run links opened with the right ?secret= are not checked (no user).
PATH_PERMISSIONS = [
    ("POST", re.compile(r"^/competitor/update-prices?$"), "pricing.update"),      # Update price (card / all)
    ("GET", re.compile(r"^/competitor/update-least$"), "pricing.update"),
    ("GET", re.compile(r"^/shopify-prices/(run|test)$"), "pricing.update"),
    ("GET", re.compile(r"^/(item-master|brand-sku)/load$"), "items.edit"),
    ("GET", re.compile(r"^/bundle/airtable/preview$"), "bundles.create"),
    # QA FIX D9 (PRODUCTION 2026-12-19, user: "yes start step 1 login and security"; same as the test site): these pages show our prices. Before, every login could open
    # them (e.g. a role with only the photo extractor). Several permissions = one of them is enough.
    # 2026-12-19: these pages now need their own View tick (Role management: the tick next to the heading)
    # 2026-12-31: Run history, Change history, Brands, Competitors, Brands Store and Settings have their own ticks
    ("GET", re.compile(r"^/item-master/history$"), "runs.view"),
    ("GET", re.compile(r"^/history$"), "history.view"),
    ("GET", re.compile(r"^/(item-master|settings)/brands$"), "brands.view"),
    ("GET", re.compile(r"^/settings/(users|roles)$"), "users.manage"),
    ("GET", re.compile(r"^/settings/(discount|automate|orders)$"), "settings.view"),
    ("GET", re.compile(r"^/settings$"), ("settings.view", "users.manage")),
    ("GET", re.compile(r"^/item-master(/|$)"), "items.view"),
    ("GET", re.compile(r"^/bundle(/|$)"), "bundles.view"),
    ("GET", re.compile(r"^/competitor/(match-[a-z]+|load-fi|load-our-links)$"), "competitor.match"),
    ("GET", re.compile(r"^/(?!newdb)[a-z0-9-]+/(run|test|load|check)$"), "competitor.match"),   # shop downloads
    ("POST", re.compile(r"^/samawa/run$"), "competitor.match"),
    # which tab of /competitors: checked again in competitors_page.py (the tab is not part of the path)
    ("GET", re.compile(r"^/competitors$"), ("competitor.view", "shops.view", "brandstore.view")),
    ("GET", re.compile(r"^/(ff-catalog|samawa-catalog)$"), "shops.view"),
    ("GET", re.compile(r"^/extractor(/|$)"), "extractor.view"),
    ("POST", re.compile(r"^/extractor/(extract|discard|record)$"), "extractor.create"),
    ("POST", re.compile(r"^/extractor/admin/(update-sku|create-in-airtable)$"), "extractor.edit"),
    ("POST", re.compile(r"^/extractor/admin/export-excel$"), "extractor.view"),
    ("POST", re.compile(r"^/extractor/"), "extractor.delete"),
    ("GET", re.compile(r"^/orders$"), "orders.view"),                      # CRM -> Orders (orders.py, 2026-12-15)
    # 2026-12-19: Create / Edit / Delete separately (the routes check theirs too)
    ("POST", re.compile(r"^/orders/new$"), "orders.create"),
    ("POST", re.compile(r"^/customers/new$"), "customers.create"),
    ("POST", re.compile(r"^/orders/remove$"), "orders.delete"),
    ("POST", re.compile(r"^/customers/remove$"), "customers.delete"),
    ("POST", re.compile(r"^/orders/"), "orders.edit"),
    ("GET", re.compile(r"^/orders/(new|find)$"), "orders.create"),
    ("GET", re.compile(r"^/customers/new$"), "customers.create"),   # Create new order / customer (crm_new.py, 2026-12-17)
    ("POST", re.compile(r"^/customers/"), "customers.edit"),
    ("GET", re.compile(r"^/customers(/|$)"), "customers.view"),               # CRM -> Customers (customers.py, 2026-12-15)
    ("GET", re.compile(r"^/whatsapp$"), "whatsapp.view"),                    # CRM -> WhatsApp messages (whatsapp.py, 2026-12-17)
]



def allowed(need):
    """True when the logged-in role has the needed permission (one of them, when several are given)."""
    return not need or any(can(p) for p in ((need,) if isinstance(need, str) else need))


def needed_permission(method, path):
    m = "GET" if method in ("GET", "HEAD") else method
    for meth, rx, perm in PATH_PERMISSIONS:
        if meth == m and rx.match(path):
            return perm
    return None


NO_RIGHT_HTML = """<!doctype html><html><head><title>Not allowed</title>
<meta name="viewport" content="width=device-width, initial-scale=1"><style>
 body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;background:#1c1b19;color:#f2efe9;
      font-family:Roboto,-apple-system,Segoe UI,Arial,sans-serif;padding:20px}
 div{max-width:420px;background:#252420;border:1px solid #3a3833;border-radius:16px;padding:28px}
 a{color:#f2d675}</style></head><body><div><h2 style="margin-top:0">Not allowed</h2>
<p>Your role does not allow this page. Ask an admin (Settings &rarr; Role management).</p>
<p>@@LINKS@@<a href="/logout">Log out</a></p></div></body></html>"""


def my_pages():
    """[(link, name)] of the pages this role can open, in the order of the menu."""
    # 2026-12-31: every page has its own tick -> all of them are offered here
    from competitors_page import shop_tab_permission, SOURCES                  # here = no import loop
    links, seen = [], set()
    for s in SOURCES:                                       # Competitor table, first competitor, first brands store
        need = shop_tab_permission(s)
        if need not in seen and can(need):
            links.append((f"/competitors?tab={s['key']}", {"competitor.view": "Competitor table", "shops.view": "Competitors",
                                                           "brandstore.view": "Brands Store"}[need]))
        seen.add(need)
    pages = [("/item-master", "Item Master"), ("/item-master/brands", "Brands"), ("/item-master/history", "Run history"),
             ("/history", "Change history"), ("/bundle", "Bundles"), ("/orders", "Orders"), ("/customers", "Customers"),
             ("/whatsapp", "WhatsApp messages"), ("/extractor/", "Photo extractor"), ("/settings", "Settings")]
    return links + [(u, name) for u, name in pages if allowed(needed_permission("GET", u))]


def no_right_page():
    """'Not allowed' page with links only to pages this role can open (QA FIX D9)."""
    links = my_pages()
    return NO_RIGHT_HTML.replace("@@LINKS@@", "".join(f'<a href="{u}">{name}</a> &middot; ' for u, name in links))


def users_db():
    url = os.environ.get("FF_DATABASE_URL")
    if not url:
        raise RuntimeError("FF_DATABASE_URL is not set")
    conn = psycopg2.connect(url, sslmode="require")
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    global _table_ready
    if not logins_moved(cur) and not _table_ready:
        # create / update the table ONCE (ALTER TABLE locks the table, so it must not run on every connection).
        # Never after the logins move (it would bring back an empty app_users).
        cur.execute(USERS_CREATE)
        _table_ready = True
        auth_log("[USERS] Table app_users ready")
    conn.commit()
    return conn, cur


def db_user(username):
    """One user from app_users (dict) or None."""
    try:
        conn, cur = users_db()
        try:
            t, rc, now = utab()
            cur.execute(f"SELECT *, {rc} AS role, GREATEST(0, CEIL(EXTRACT(EPOCH FROM (locked_until - {now})) / 60))::int "
                        f"AS lock_left FROM {t} WHERE username = %s", (username,))
            row = cur.fetchone()
            if row is not None:
                row = dict(row)
                row["perms"] = role_permissions(cur, row["role"])
            conn.commit()
            return row
        finally:
            cur.close()
            conn.close()
    except Exception as ex:
        auth_log(f"[USERS] Could not read user '{username}' from the database: {ex}")
        return None


def import_env_users():
    """ONE-TIME move: copy Render USERS into app_users (as admins, passwords hashed) when the table is empty.
    After this has run once, USERS can be deleted from Render."""
    old = env_users()
    try:
        conn, cur = users_db()
        try:
            t, rc, _ = utab()
            cur.execute(f"SELECT COUNT(*) AS n FROM {t}")
            n = cur.fetchone()["n"]
            if n:
                auth_log(f"[USERS] {n} users in the database"
                         + (" - USERS in Render is NOT used any more, you can delete it" if old else ""))
            elif old:
                for name, pw in old.items():
                    cur.execute(f"INSERT INTO {t} (username, password_hash, {rc}, created_by) "
                                "VALUES (%s, %s, 'admin', 'moved from Render USERS') ON CONFLICT DO NOTHING",
                                (name, generate_password_hash(pw)))
                auth_log(f"[USERS] Moved {len(old)} users from Render USERS into the database as admins: "
                         f"{', '.join(old)}. Now delete USERS from Render -> Environment.")
            else:
                auth_log("[USERS] WARNING: no users in the database and no USERS in Render -> nobody can log in. "
                         "Add USERS=name:password in Render once, deploy, then remove it.")
            conn.commit()
        finally:
            cur.close()
            conn.close()
    except Exception as ex:
        auth_log(f"[USERS] Could not check / import users: {ex}")


def reset_admin_from_env():
    """EMERGENCY: Render env RESET_ADMIN=name:newpassword -> that user gets the new password,
    becomes an active admin and is unlocked. Remove RESET_ADMIN from Render afterwards."""
    raw = (os.environ.get("RESET_ADMIN") or "").strip()
    if not raw:
        return
    if ":" not in raw:
        auth_log("[RESET-ADMIN] Ignored: RESET_ADMIN must look like name:newpassword")
        return
    name, pw = raw.split(":", 1)
    name = name.strip().lower()
    if not NAME_RE.match(name) or len(pw) < MIN_PASSWORD:
        auth_log(f"[RESET-ADMIN] Ignored: username must be 2-30 letters/numbers/._- and password "
                 f"at least {MIN_PASSWORD} characters")
        return
    try:
        conn, cur = users_db()
        t, rc, _ = utab()
        role = "main_admin" if (_moved["ok"] and name == MAIN_ADMIN) else "admin"
        cur.execute(f"""INSERT INTO {t} (username, password_hash, {rc}, active, created_by)
                       VALUES (%s, %s, %s, TRUE, 'RESET_ADMIN')
                       ON CONFLICT (username) DO UPDATE SET password_hash = EXCLUDED.password_hash,
                           {rc} = EXCLUDED.{rc}, active = TRUE, failed_logins = 0, locked_until = NULL""",
                    (name, generate_password_hash(pw), role))
        conn.commit()
        cur.close()
        conn.close()
        auth_log(f"[RESET-ADMIN] '{name}' now has the new password and is an active admin. "
                 f"DELETE RESET_ADMIN from Render -> Environment now.")
    except Exception as ex:
        auth_log(f"[RESET-ADMIN] Failed: {ex}")


def active_admins(cur):
    """How many active users can manage users (used so the LAST one can never be removed)."""
    if _moved["ok"]:
        cur.execute("""SELECT COUNT(*) AS n FROM ops.users u WHERE u.active AND EXISTS (
                         SELECT 1 FROM ops.role_permissions p WHERE p.role_code = u.role_code
                                                                AND p.permission_code = 'users.manage')""")
    else:
        cur.execute("SELECT COUNT(*) AS n FROM app_users WHERE role = 'admin' AND active")
    return cur.fetchone()["n"]


def manages_users(cur, role):
    """True when this role has 'users.manage' (Admin / Main admin, or a role it was ticked for)."""
    return "users.manage" in role_permissions(cur, role)


def lock_minutes_left(row):
    """Minutes until a locked username can try again (0 = not locked). Worked out in the database
    (lock_left), so the server clock / time zone does not matter."""
    return (row or {}).get("lock_left") or 0


def check_login(username, password):
    """(role, error). role = 'admin' / 'user' when the username + password are right (database users only).
    5 wrong passwords in a row -> the username is locked for 15 minutes."""
    username = (username or "").strip().lower()
    row = db_user(username)
    if not row:
        auth_log(f"[AUTH] '{username}' not found in app_users")
        return None, None
    if not row["active"]:
        auth_log(f"[AUTH] '{username}' is disabled -> login refused")
        return None, None
    left = lock_minutes_left(row)
    if left:
        auth_log(f"[LOCK] '{username}' is locked for {left} more minute(s) -> login refused")
        return None, f"Too many wrong passwords. Try again in {left} minute{'s' if left != 1 else ''}."
    conn, cur = users_db()
    t, rc, now = utab()
    try:
        if not check_password_hash(row["password_hash"], password or ""):
            tries = (row["failed_logins"] or 0) + 1
            if tries >= MAX_TRIES:                         # lock now, start counting again afterwards
                cur.execute(f"UPDATE {t} SET failed_logins = 0, locked_until = {now} + %s * INTERVAL '1 minute' "
                            "WHERE username = %s", (LOCK_MINUTES, username))
                auth_log(f"[LOCK] '{username}': {tries} wrong passwords -> locked for {LOCK_MINUTES} minutes")
                return None, f"Too many wrong passwords. Try again in {LOCK_MINUTES} minutes."
            cur.execute(f"UPDATE {t} SET failed_logins = %s WHERE username = %s", (tries, username))
            auth_log(f"[LOCK] '{username}': wrong password {tries}/{MAX_TRIES}")
            return None, None
        cur.execute(f"UPDATE {t} SET last_login = {now}, failed_logins = 0, locked_until = NULL "
                    "WHERE username = %s", (username,))
        return row["role"], None
    finally:
        conn.commit()
        cur.close()
        conn.close()


def password_mark(row):
    """Short code made from the user's saved password hash. QA FIX D2 (PRODUCTION 2026-12-19, user: "yes start step 1 login and security"; same as the test site):
    it is kept in the login cookie; a new password gives another code, so every older login of that user stops working.
    The password or its hash cannot be read back from it."""
    return hmac.new(str(current_app.secret_key).encode(), (row.get("password_hash") or "").encode(),
                    hashlib.sha256).hexdigest()[:32]


# QA FIX QA-6 (PRODUCTION 2026-12-19, user: "yes start step 1 login and security"; same as the test site): Log out really ends THAT login.
# Before, the login lived only in the browser cookie: a copy of the cookie taken before "Log out" (e.g. on a shared
# computer) kept working for up to 30 days. Now every login gets its own random number (session "sid"); Log out writes
# that number into the small table ended_logins and a cookie with an ended number is logged out at once.
# Only that one login ends (the same user on the phone or another computer stays logged in).
ENDED_CREATE = """CREATE TABLE IF NOT EXISTS ended_logins (
    sid       TEXT PRIMARY KEY,                 -- the random number of one login (never the password)
    username  TEXT,
    ended_at  TIMESTAMPTZ NOT NULL DEFAULT NOW())"""
_ended_ready = {"ok": False}


def _ended_table(cur):
    if not _ended_ready["ok"]:
        cur.execute(ENDED_CREATE)
        _ended_ready["ok"] = True


def login_ended(sid):
    """True when this login was ended with Log out. A database problem -> False (the other checks still run)."""
    if not sid:
        return False
    try:
        conn, cur = users_db()
        try:
            _ended_table(cur)
            cur.execute("SELECT 1 FROM ended_logins WHERE sid = %s", (sid,))
            ended = cur.fetchone() is not None
            conn.commit()
            return ended
        finally:
            cur.close()
            conn.close()
    except Exception as ex:
        auth_log(f"[AUTH] Could not check ended logins: {ex}")
        return False


def end_login(sid, username):
    """Log out: this login's number is written down, so a copy of the cookie no longer works.
    Numbers older than 31 days are removed (a login lasts 30 days at most)."""
    if not sid:
        return
    try:
        conn, cur = users_db()
        try:
            _ended_table(cur)
            cur.execute("INSERT INTO ended_logins (sid, username) VALUES (%s, %s) ON CONFLICT (sid) DO NOTHING",
                        (sid, username))
            cur.execute("DELETE FROM ended_logins WHERE ended_at < NOW() - INTERVAL '31 days'")
            conn.commit()
        finally:
            cur.close()
            conn.close()
    except Exception as ex:
        auth_log(f"[AUTH] Logout of '{username}': could not write down the ended login ({ex})")


def current_role(username, mark=None):
    """(role, permissions) of a logged-in user right now (so a disabled / removed user is logged out at once,
    and a role change works at the next click). role None = no longer allowed.
    mark None = a login from before QA FIX D2 (no password code yet): allowed, require_login gives it the code."""
    row = db_user(username)
    if not row or not row["active"]:
        return None, set()
    if mark is not None and not hmac.compare_digest(str(mark), password_mark(row)):   # QA FIX D2: new password
        auth_log(f"[AUTH] '{username}': password changed after this login -> log in again")
        return None, set()
    return row["role"], row["perms"]


def is_super_admin():
    """True for a super admin (role main_admin). 2026-12-25, user: "edit option for sku prefix only for superadmin"."""
    try:
        return g.get("role") == "main_admin" and bool(g.get("user"))
    except RuntimeError:                                   # outside a web request
        return False


def is_admin():
    """True for users who may manage users (role Admin / Main admin). Other buttons check their own permission
    with can(...)."""
    return can("users.manage")


def list_users():
    """All users for the User management page (from the database)."""
    out = []
    try:
        conn, cur = users_db()
        try:
            t, rc, now = utab()
            cur.execute(f"SELECT *, {rc} AS role, GREATEST(0, CEIL(EXTRACT(EPOCH FROM (locked_until - {now})) / 60))::int "
                        f"AS lock_left FROM {t} ORDER BY username")
            out += [{**r, "fixed": False, "locked": lock_minutes_left(r), "main": r["username"] == MAIN_ADMIN}
                    for r in cur.fetchall()]
            conn.commit()
        finally:
            cur.close()
            conn.close()
    except Exception as ex:
        auth_log(f"[USERS] Could not list users: {ex}")
    auth_log(f"[USERS] {len(out)} users in the database")
    return out


def init_auth(app):
    """Turn on the login check for every request."""
    app.secret_key = os.environ.get("SECRET_KEY") or secrets.token_hex(32)
    app.jinja_env.globals["can"] = can                       # pages: {% if can('items.edit') %} (role management)
    app.jinja_env.globals["is_super_admin"] = is_super_admin  # pages: {% if is_super_admin() %} (2026-12-25)
    if not os.environ.get("SECRET_KEY"):
        auth_log("[AUTH] SECRET_KEY not set -> everyone has to log in again after each deploy")
    import_env_users()                                        # one-time move of old Render USERS
    auth_log(f"[USERS] Main admin: '{MAIN_ADMIN}' (protected - other admins cannot change it)")
    reset_admin_from_env()                                    # emergency reset (only when RESET_ADMIN is set)
    app.permanent_session_lifetime = timedelta(days=30)      # stay logged in for 30 days
    app.config["SESSION_COOKIE_HTTPONLY"] = True
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
    app.config["SESSION_COOKIE_SECURE"] = os.environ.get("RENDER") is not None   # https on Render

    @app.before_request
    def require_login():
        g.user = session.get("user")
        g.role = None
        g.perms = set()
        if g.user:
            g.role, g.perms = current_role(g.user, session.get("pw"))   # checked every time: disabled/removed users are logged out
            if g.role is None:
                auth_log(f"[AUTH] '{g.user}' is disabled, removed or has a new password -> logged out")
                session.clear()
                g.user = None
            elif login_ended(session.get("sid")):                       # QA-6: this login was ended with Log out
                auth_log(f"[AUTH] '{g.user}': this login was ended with Log out (copied cookie?) -> logged out")
                session.clear()
                g.user, g.role, g.perms = None, None, set()
            else:
                if session.get("role") != g.role:
                    session["role"] = g.role
                # D2 + QA-6 (PRODUCTION 2026-12-19, user: "yes start step 1 login and security"): a login from before this change is NOT logged out (the test site
                # logged everyone out once); it gets its password code and its own number now.
                if not session.get("pw"):
                    session["pw"] = password_mark(db_user(g.user) or {})
                if not session.get("sid"):
                    session["sid"] = secrets.token_urlsafe(24)
        if request.path in OPEN_PATHS:
            return None
        if request.path == "/mcp" or request.path.startswith("/mcp/"):   # MCP endpoint: own secret key (mcp_server.py)
            return None
        if request.path.startswith("/.well-known/"):   # 2026-11-30: Claude connector asks for OAuth info here ->
            return None                                 # plain 404 (= "no sign-in"), not the login page
        # ONLY run / status / test links work with the right secret (?secret=... or header X-Run-Secret)
        run_secret = os.environ.get("RUN_SECRET", "")
        given = request.args.get("secret") or request.headers.get("X-Run-Secret") or ""
        if run_secret and given and hmac.compare_digest(given, run_secret):
            if RUN_PATH.match(request.path):
                auth_log(f"[AUTH] Run link with secret: {request.method} {request.path}")
                return None
            auth_log(f"[AUTH] Secret used on {request.path} -> not a run link, login needed")
        if g.user:
            if request.method == "POST":
                auth_log(f"[AUTH] {g.user} -> {request.method} {request.path}")   # who changed what
            # QA FIX F2 (2026-12-31, user: "fix the landing page"): log in opens /competitors (the Competitor table). A role
            # without that page saw "Not allowed" first; now it goes to the first page it may open (e.g. Orders).
            if (request.method == "GET" and request.path == "/competitors" and "tab" not in request.args
                    and not can("competitor.view")):
                mine = my_pages()
                if mine:
                    auth_log(f"[ROLES] {g.user} ({g.role}) has no Competitor table -> first page {mine[0][0]}")
                    return redirect(mine[0][0])
            need = needed_permission(request.method, request.path)      # role management (2026-12-11)
            if not allowed(need):                                       # QA FIX D9: one of several is enough
                auth_log(f"[ROLES] Refused: {g.user} ({g.role}) has no '{need}' for {request.method} {request.path}")
                if request.method == "GET" and not request.is_json:
                    return no_right_page(), 403
                return jsonify({"ok": False, "error": "Your role does not allow this."}), 403
            return None
        if request.method != "GET" or request.is_json:
            return jsonify({"ok": False, "error": "Please log in again (session expired)"}), 401
        # back to this page after login (the secret is dropped so it never shows in the login link)
        args = [(k, v) for k, v in request.args.items(multi=True) if k != "secret"]
        nxt = request.path + ("?" + urlencode(args) if args else "")
        return redirect("/login?next=" + quote(nxt, safe="/"))


LOGIN_HTML = """
<!doctype html><html><head><title>Log in - Competitors</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
 :root{--bg:#1c1b19;--card:#252420;--line:#3a3833;--text:#f2efe9;--muted:#a9a397;--red:#e0806c}
 *{box-sizing:border-box}
 body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;background:var(--bg);
      color:var(--text);font-family:Roboto,-apple-system,Segoe UI,Arial,sans-serif;padding:20px}
 form{width:100%;max-width:380px;background:var(--card);border:1px solid var(--line);border-radius:16px;padding:28px}
 h1{font-size:24px;margin:0 0 6px} p{color:var(--muted);margin:0 0 20px;font-size:14px}
 label{display:block;font-size:14px;color:var(--muted);margin:14px 0 6px}
 input{width:100%;background:var(--bg);color:var(--text);border:1px solid var(--line);border-radius:10px;
       padding:12px 14px;font-size:16px}
 button{width:100%;margin-top:22px;background:#f2d675;color:#1c1b19;border:0;border-radius:10px;padding:13px;
        font-size:16px;font-weight:700;cursor:pointer}
 .pw{position:relative}
 .pw input{padding-right:48px}
 .eye{position:absolute;right:6px;top:50%;transform:translateY(-50%);width:38px;height:38px;margin:0;padding:0;
      background:none;border:0;border-radius:8px;font-size:20px;cursor:pointer;color:var(--muted)}
 .eye:hover{background:var(--line)}
 .err{color:var(--red);font-size:14px;margin-top:14px}
</style></head><body>
<form method="post">
  <h1>Competitor table</h1>
  <p>Log in to continue</p>
  <input type="hidden" name="next" value="{{ next }}">
  <label for="u">Username</label>
  <input id="u" name="username" autocomplete="username" autofocus required>
  <label for="p">Password</label>
  <div class="pw">
    <input id="p" name="password" type="password" autocomplete="current-password" required>
    {# eye button: show / hide the password #}
    <button type="button" class="eye" id="eye" onclick="togglePw()" aria-label="Show password" title="Show password">&#128065;</button>
  </div>
  <button type="submit">Log in</button>
  {% if error %}<div class="err">{{ error }}</div>{% endif %}
</form>
<script>
  function togglePw() {
    var p = document.getElementById("p"), e = document.getElementById("eye");
    var show = p.type === "password";
    p.type = show ? "text" : "password";
    e.innerHTML = show ? "&#128584;" : "&#128065;";              // see-no-evil monkey = hide, eye = show
    e.title = show ? "Hide password" : "Show password";
    e.setAttribute("aria-label", e.title);
    p.focus();
  }
</script>
</body></html>
"""


def safe_next(url):
    """Only go back to a page of THIS site after login (never to another website)."""
    p = urlparse(url or "")
    return url if url and not p.scheme and not p.netloc and url.startswith("/") else "/competitors"


@auth_bp.route("/login", methods=["GET", "POST"])
def login():
    nxt = safe_next(request.values.get("next"))
    error = None
    if request.method == "POST":
        user = (request.form.get("username") or "").strip().lower()
        role, lock_error = check_login(user, request.form.get("password"))
        if role:
            session.clear()
            session.permanent = True
            session["user"] = user
            session["role"] = role
            session["pw"] = password_mark(db_user(user) or {})        # QA FIX D2: login ends when the password changes
            session["sid"] = secrets.token_urlsafe(24)                 # QA-6: own number of this login (Log out ends it)
            auth_log(f"[AUTH] Login OK: {user} ({role})")
            return redirect(nxt)
        time.sleep(1)                                         # slows down password guessing
        auth_log(f"[AUTH] Login FAILED for '{user}' from {request.headers.get('X-Forwarded-For', request.remote_addr)}")
        error = lock_error or "Wrong username or password."
    return render_template_string(LOGIN_HTML, next=nxt, error=error)


@auth_bp.route("/logout")
def logout():
    auth_log(f"[AUTH] Logout: {session.get('user')}")
    end_login(session.get("sid"), session.get("user"))           # QA-6: a copy of this cookie stops working too
    session.clear()
    return redirect("/login")


# ---------------------------------------------------------------- User management actions (admins only)
# The page itself is Settings -> User management (/settings/users in competitors_page.py).
# Every action goes back to that page with ?msg=... or ?error=...
def back(msg=None, error=None):
    q = "msg=" + quote(msg) if msg else "error=" + quote(error or "")
    return redirect("/settings/users?" + q)


def admin_only():
    if not is_admin():
        auth_log(f"[USERS] '{g.user}' tried to manage users but is not an admin")
        return back(error="Only admins can manage users.")
    return None


def editable(name, action="change"):
    """Error text when this user cannot be changed on the page, else None.
    The main admin can only change its own password - nothing else, by nobody."""
    if name == MAIN_ADMIN and not (action == "password" and g.user == MAIN_ADMIN):
        auth_log(f"[USERS] Refused: {g.user} tried to {action} the main admin '{MAIN_ADMIN}'")
        return f"'{name}' is the super admin and cannot be changed by other users."
    if not db_user(name):
        return f"User '{name}' not found."
    return None


@auth_bp.route("/settings/users/add", methods=["POST"])
def users_add():
    if (r := admin_only()):
        return r
    name = (request.form.get("username") or "").strip().lower()
    pw = request.form.get("password") or ""
    codes = [c for c, _ in list_roles()]                    # main admin is never given here
    role = request.form.get("role") if request.form.get("role") in codes else "user"
    auth_log(f"[USERS] {g.user} -> add '{name}' ({role})")
    if not NAME_RE.match(name):
        return back(error="Username: 2-30 characters, only letters, numbers, . _ -")
    if (bad := password_problem(pw, name)):                     # QA-7: letter + number, not too easy
        return back(error=bad)
    if db_user(name):
        return back(error=f"User '{name}' already exists.")
    conn, cur = users_db()
    t, rc, _ = utab()
    import audit                                            # QA FIX M6: change history (password never written)
    ch = audit.track(cur, t, "username", name)
    cur.execute(f"INSERT INTO {t} (username, password_hash, {rc}, created_by) VALUES (%s, %s, %s, %s)",
                (name, generate_password_hash(pw), role, g.user))
    ch.done()
    conn.commit()
    cur.close()
    conn.close()
    auth_log(f"[USERS] Added '{name}' as {role}")
    return back(msg=f"User '{name}' added ({role}).")


@auth_bp.route("/settings/users/<name>/password", methods=["POST"])
def users_password(name):
    if (r := admin_only()):
        return r
    if (err := editable(name, "password")):
        return back(error=err)
    pw = request.form.get("password") or ""
    if (bad := password_problem(pw, name)):                     # QA-7: letter + number, not too easy
        return back(error=bad)
    conn, cur = users_db()
    t, rc, _ = utab()
    cur.execute(f"UPDATE {t} SET password_hash = %s, failed_logins = 0, locked_until = NULL "
                "WHERE username = %s", (generate_password_hash(pw), name))         # new password also unlocks
    import audit                                            # QA FIX M6: only "password changed", never the password
    audit.write(cur, t, name, {"password": "(old)"}, {"password": "changed"})
    conn.commit()
    cur.close()
    conn.close()
    if name == g.user:                                      # QA FIX D2: own password -> this login stays, others end
        session["pw"] = password_mark(db_user(name) or {})
    auth_log(f"[USERS] {g.user} changed the password of '{name}' -> its other logins are ended")
    return back(msg=f"Password of '{name}' changed. Its older logins are logged out.")


@auth_bp.route("/settings/users/<name>/role", methods=["POST"])
def users_role(name):
    if (r := admin_only()):
        return r
    if (err := editable(name)):
        return back(error=err)
    role = request.form.get("role")
    names = dict(list_roles())                              # any role from Role management (not main admin)
    if role not in names:
        return back(error="Unknown role.")
    conn, cur = users_db()
    t, rc, _ = utab()
    if name == g.user and not manages_users(cur, role):
        cur.close(); conn.close()
        return back(error="You cannot take User management away from yourself.")
    if (not manages_users(cur, role) and manages_users(cur, db_user(name)["role"])
            and active_admins(cur) <= 1):
        cur.close(); conn.close()
        auth_log(f"[USERS] Refused: '{name}' is the last admin")
        return back(error=f"'{name}' is the last admin - make another admin first.")
    import audit                                            # QA FIX M6: change history
    ch = audit.track(cur, t, "username", name)
    cur.execute(f"UPDATE {t} SET {rc} = %s WHERE username = %s", (role, name))
    ch.done()
    conn.commit()
    cur.close()
    conn.close()
    auth_log(f"[USERS] {g.user} set '{name}' role -> {role}")
    return back(msg=f"'{name}' is now {names[role]}.")


@auth_bp.route("/settings/users/<name>/active", methods=["POST"])
def users_active(name):
    if (r := admin_only()):
        return r
    if (err := editable(name)):
        return back(error=err)
    active = request.form.get("active") == "1"
    if name == g.user and not active:
        return back(error="You cannot disable yourself.")
    conn, cur = users_db()
    t, rc, _ = utab()
    u = db_user(name)
    if not active and "users.manage" in u["perms"] and u["active"] and active_admins(cur) <= 1:
        cur.close(); conn.close()
        auth_log(f"[USERS] Refused: '{name}' is the last admin")
        return back(error=f"'{name}' is the last admin - make another admin first.")
    import audit                                            # QA FIX M6: change history
    ch = audit.track(cur, t, "username", name)
    cur.execute(f"UPDATE {t} SET active = %s, failed_logins = 0, locked_until = NULL "
                "WHERE username = %s", (active, name))                             # Enable also unlocks
    ch.done()
    conn.commit()
    cur.close()
    conn.close()
    auth_log(f"[USERS] {g.user} {'enabled' if active else 'disabled'} '{name}'")
    return back(msg=f"'{name}' {'enabled' if active else 'disabled (cannot log in)'}.")


@auth_bp.route("/settings/users/<name>/delete", methods=["POST"])
def users_delete(name):
    if (r := admin_only()):
        return r
    if (err := editable(name)):
        return back(error=err)
    if name == g.user:
        return back(error="You cannot remove yourself.")
    conn, cur = users_db()
    t, rc, _ = utab()
    u = db_user(name)
    if "users.manage" in u["perms"] and u["active"] and active_admins(cur) <= 1:
        cur.close(); conn.close()
        auth_log(f"[USERS] Refused: '{name}' is the last admin")
        return back(error=f"'{name}' is the last admin - make another admin first.")
    import audit                                            # QA FIX M6: change history
    ch = audit.track(cur, t, "username", name)
    try:
        cur.execute(f"DELETE FROM {t} WHERE username = %s", (name,))
    except psycopg2.IntegrityError:
        # ops.users: saved work points at the user (e.g. photos in the photo extractor) -> keep it, disable instead
        conn.rollback(); cur.close(); conn.close()
        auth_log(f"[USERS] '{name}' not removed: saved work points at this user")
        return back(error=f"'{name}' has saved work (e.g. photo extractor) and cannot be removed - use Disable.")
    ch.done()
    conn.commit()
    cur.close()
    conn.close()
    auth_log(f"[USERS] {g.user} removed '{name}'")
    return back(msg=f"User '{name}' removed.")