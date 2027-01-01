"""
MCP endpoint (Model Context Protocol) - READ + CHANGES  (2026-11-20, changes added 2026-11-23)
================================================================
User: "required MCP endpoint for our competitor table system (live)". Choices: READ ONLY for now (changes later if
needed), client = claude.ai / Claude Desktop (custom connector), login = SECRET KEY, straight to live.

Connector address (claude.ai -> Settings -> Connectors -> Add custom connector):
    https://competitor-table.onrender.com/mcp/<MCP_TOKEN>
claude.ai custom connectors cannot send a header, so the secret key is the LAST PART OF THE ADDRESS.
Other apps may instead call /mcp with the header  Authorization: Bearer <MCP_TOKEN>.
Render -> Environment: MCP_TOKEN = a long random text (not set = endpoint OFF). New value = old address stops at once.

CHANGES (2026-11-23, user: "change read only to read + all changes"; choices: prices + stock, LOP / MOP + Skip auto,
competitor links, bundles + Item Master; done AS user 'claude'; ask before every change):
  Render env MCP_WRITE=on (anything else / not set = change tools NOT offered, read only as before) and a website user
  MCP_USER (default 'claude', role ADMIN, made in Settings -> User management). Every change tool calls the SAME route as
  the website button (Update price, stock Edit, LOP/MOP Save, Skip automatic price, OK / Not OK, Edit / Remove link,
  Add new link, Bundles, Item Master Edit) as that user -> same checks, Shopify / Airtable steps and logs ([MCP-WRITE]).
  Disable user 'claude' or set MCP_WRITE=off = no more changes at once. Change tools are marked readOnlyHint false +
  destructiveHint true -> claude.ai asks the person before each call (keep 'Ask' in the connector's Permissions tab).
SIGN-IN WITH REFRESH TOKEN (2026-12-16, user: "implement refresh token for MSP connector"): a 2nd way to connect, next to
the key address (which keeps working exactly as before). Connector address WITHOUT the key:
      https://competitor-table.onrender.com/mcp
  claude.ai opens our 'Allow' page, a website ADMIN logs in and presses Allow. claude.ai then gets an access token (1 hour)
  + a refresh token, and swaps the refresh token for a new pair by itself -> nobody has to sign in again (only after
  REFRESH_DAYS days without any use). Saved (hashed, never readable) in table mcp_oauth_tokens, so a deploy does not
  sign anyone out. Everything stops at once when: MCP_TOKEN gets a new value, or the admin who pressed Allow is disabled,
  removed or no longer admin.
OWN LOGIN PER PERSON (2026-12-16, user: "login competitor table connector using user's or admin's corresponding login
credentials in competitor system"): that page is now a login form. EVERY active website user can connect with their own
username + password, sees only the tools their role allows (TOOL_PERMISSION, ticks in Settings -> Role management, checked
again at every question) and changes are done and recorded under THEIR name. The key address still works as user MCP_USER.
Where the text above says 'admin', read 'the person who signed in'.
CHATGPT (2026-12-17, user: "why this error coming while connecting in chatgpt"): the sign-in only accepted Claude's own
return addresses; ChatGPT's are now allowed too (_app_of). Same address, same login form, same roles.
MORE TOOLS (2026-12-21, user: "connect photoextractor ,crm everything in competitor system"): CRM, Photo extractor, Item
Master and the histories are in mcp_tools.py. Only for people who signed in, never through the key address.
Safety (reading): every question runs in a READ-ONLY database session (the database itself refuses any change), results are
capped (MAX_ROWS), the token is compared in constant time and never written to our log (log tag [MCP]).
Transport: MCP "Streamable HTTP", plain JSON answers (no SSE stream): POST JSON-RPC -> initialize, tools/list,
tools/call, ping; notifications -> 202. GET -> 405 (no server-sent events).

Where things are (change them here):
  SECTION 1  settings   -> MCP_TOKEN, MAX_ROWS, PROTOCOLS, SERVER_INFO
  SECTION 2  database   -> ro_cursor() (read-only session), shop list from competitors_page.SOURCES
  SECTION 3  tools      -> search_products, get_product, price_gaps, list_shops, search_shop, list_bundles,
                           run_status  (TOOLS = name -> description, input schema, function)
  SECTION 4  JSON-RPC   -> POST /mcp and /mcp/<token>
  SECTION 4b sign-in    -> /mcp/oauth/register, /authorize, /token (access + refresh tokens)
  SECTION 5  hooks      -> init(connect)
"""

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
from datetime import date, datetime
from decimal import Decimal
from html import unescape
from urllib.parse import parse_qs, urlencode, urlparse

import psycopg2.extras
from flask import Blueprint, request, jsonify, Response, current_app, g, redirect, render_template_string, session

mcp_bp = Blueprint("mcp_server", __name__)


def log(*a):
    """Print to the Render log (lines start with [MCP]). The token is never printed."""
    print(*a, flush=True)


# ============================================================ SECTION 1: settings
MCP_TOKEN = os.environ.get("MCP_TOKEN", "")
MCP_WRITE = os.environ.get("MCP_WRITE", "off").strip().lower() in ("on", "1", "true", "yes")   # change tools on/off
MCP_USER = os.environ.get("MCP_USER", "claude").strip().lower() or "claude"   # usernames are lower case       # website user the changes are made as
MAX_ROWS = 50                                    # most rows one tool answer gives back
PROTOCOLS = ["2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05"]   # MCP versions we answer (first = newest)
SERVER_INFO = {"name": "fragrant-souq-competitor-table", "title": "Fragrant Souq competitor table", "version": "1.0"}
INSTRUCTIONS = ("Read-only access to Fragrant Souq's competitor price tracker (perfumes, UAE, prices in AED). "
                "Our products: search_products / get_product (our UAE price, least competitor price, suggested "
                "price, LOP/MOP, stock, competitor prices per shop). price_gaps = where we are more expensive or "
                "cheapest. list_shops / search_shop = competitor and brand-store product lists. list_bundles, "
                "run_status. When offered: CRM (list_orders, list_customers, get_customer, whatsapp_messages), Photo "
                "extractor (extractor_...), change_history, price_history, stock_differences." + (" CHANGE tools (update_price, set_stock, set_lop_mop, set_skip_auto, "
                "answer_suggestion, set_link, remove_link, add_new_link, create_bundle, update_bundle, delete_bundle, "
                "edit_item, and every create_, remove_, delete_, set_ and extractor_ save / SKU tool) do exactly what the website buttons do - prices / stock change in the LIVE Shopify store. "
                "Always show the person what will change and get their OK first." if MCP_WRITE else
                " Nothing can be changed through this connector."))
ADMIN_ROLES = ("admin", "main_admin")             # roles user MCP_USER (key address) may have; main_admin = Super admin
_hooks = {}


# ============================================================ SECTION 2: database (read only)
def ro_cursor():
    """(connection, dict cursor) in a READ-ONLY session: Postgres itself refuses any INSERT / UPDATE / DELETE."""
    conn = _hooks["connect"]()
    conn.set_session(readonly=True, autocommit=False)
    return conn, conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)


def _shops():
    """[(key, label, table, cols, menu)] from competitors_page.SOURCES (the shop tabs of the website)."""
    import competitors_page
    return [(s["key"], s["label"], s["table"], s.get("cols") or {}, s.get("menu") or "competitors")
            for s in competitors_page.SOURCES if s.get("key") != "competitor"]


def _card_shops():
    """[(label, prefix)] of the shops shown on the Competitor table cards (linked to our products)."""
    import competitors_page
    return list(competitors_page.SOURCES[0]["shops"])


def _clean(v):
    """Database value -> JSON value."""
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    if isinstance(v, dict):
        return {k: _clean(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_clean(x) for x in v]
    return v


def _limit(args, default=20):
    try:
        return max(1, min(MAX_ROWS, int(args.get("limit") or default)))
    except (TypeError, ValueError):
        return default


def _words(q):
    return [w for w in re.split(r"\s+", str(q or "").strip()) if w][:6]


# ============================================================ SECTION 3: tools
OUR_COLS = """ct.fi_record_id, ct.sku, ct.product_name, ct.brand, ct.barcode, ct.uae_price AS our_uae_price,
              ct.least_price, ct.least_priced_website, ct.suggested_price, ct.lop, ct.mop,
              ct.our_stock_qty AS our_stock_qty, ct.no_auto AS skip_automatic_price, ct.our_link"""


def _with_auto(cur, rows):
    """Adds brand_on_auto (Item Master -> Brands 'Auto' tick) to every row; table missing -> False."""
    cur.execute("SELECT to_regclass('brand_automation') IS NOT NULL AS ok")
    auto = set()
    if cur.fetchone()["ok"]:
        cur.execute("SELECT LOWER(brand) AS b FROM brand_automation WHERE auto")
        auto = {r["b"] for r in cur.fetchall()}
    for r in rows:
        r["brand_on_auto"] = (r.get("brand") or "").lower() in auto
    return rows


def t_search_products(a):
    words, brand = _words(a.get("query")), (a.get("brand") or "").strip()
    where, params = [], []
    for w in words:                                   # every word somewhere in SKU / name / brand / barcode
        where.append("(COALESCE(ct.sku,'') || ' ' || COALESCE(ct.product_name,'') || ' ' || COALESCE(ct.brand,'') "
                     "|| ' ' || COALESCE(ct.barcode,'')) ILIKE %s")
        params.append(f"%{w}%")
    if brand:
        where.append("LOWER(TRIM(ct.brand)) = LOWER(TRIM(%s))")
        params.append(brand)
    if not where:
        return {"error": "give a query (words of the name / SKU / barcode) or a brand"}
    conn, cur = ro_cursor()
    try:
        cur.execute(f"SELECT {OUR_COLS} FROM competitor_table ct WHERE {' AND '.join(where)} "
                    f"ORDER BY ct.brand, ct.product_name LIMIT %s", params + [_limit(a)])
        rows = _with_auto(cur, cur.fetchall())
    finally:
        conn.close()
    return {"count": len(rows), "products": _clean(rows)}


def t_get_product(a):
    key = (a.get("sku") or a.get("barcode") or a.get("fi_record_id") or "").strip()
    if not key:
        return {"error": "give sku, barcode or fi_record_id"}
    conn, cur = ro_cursor()
    try:
        cur.execute(f"SELECT {OUR_COLS}, ct.* FROM competitor_table ct WHERE UPPER(ct.sku) = UPPER(%s) "
                    f"OR ct.barcode = %s OR ct.fi_record_id = %s LIMIT 1", (key, key, key))
        r = cur.fetchone()
        if r:
            _with_auto(cur, [r])
    finally:
        conn.close()
    if not r:
        return {"error": f"no product with SKU / barcode / id '{key}'"}
    comps = []
    for label, p in _card_shops():                    # only shops linked (or suggested) to this product
        link, sug = r.get(f"{p}_link"), r.get(f"{p}_suggestion")
        if not (link or sug):
            continue
        comps.append({"shop": label, "linked": bool(link), "link": link or None, "suggestion": None if link else sug,
                      "title": r.get(f"{p}_title"), "price": r.get(f"{p}_price"),
                      "in_stock": r.get(f"{p}_stock"), "confirmed_by_admin": r.get(f"{p}_confirmed")})
    keep = [c.strip().split(" AS ")[-1].split(".")[-1] for c in OUR_COLS.replace("\n", " ").split(",")]
    out = {k: r.get(k) for k in keep + ["brand_on_auto"] if k in r}
    out["competitors"] = comps
    return _clean(out)


def t_price_gaps(a):
    mode = a.get("mode") or "more_expensive"
    brand = (a.get("brand") or "").strip()
    where = ["ct.uae_price IS NOT NULL", "ct.least_price IS NOT NULL"]
    params = []
    if mode == "cheapest":
        where.append("ct.uae_price <= ct.least_price")
        order = "ct.least_price - ct.uae_price DESC"
    else:                                             # we are MORE expensive than the cheapest in-stock competitor
        where.append("ct.uae_price > ct.least_price")
        order = "ct.uae_price - ct.least_price DESC"
        try:
            gap = float(a.get("min_gap_aed") or 0)
        except (TypeError, ValueError):
            gap = 0
        if gap > 0:
            where.append("ct.uae_price - ct.least_price >= %s")
            params.append(gap)
    if brand:
        where.append("LOWER(TRIM(ct.brand)) = LOWER(TRIM(%s))")
        params.append(brand)
    conn, cur = ro_cursor()
    try:
        cur.execute(f"SELECT {OUR_COLS}, ct.uae_price - ct.least_price AS gap_aed FROM competitor_table ct "
                    f"WHERE {' AND '.join(where)} ORDER BY {order} LIMIT %s", params + [_limit(a)])
        rows = _with_auto(cur, cur.fetchall())
        cur.execute(f"SELECT COUNT(*) AS n FROM competitor_table ct WHERE {' AND '.join(where)}", params)
        total = cur.fetchone()["n"]
    finally:
        conn.close()
    return {"mode": mode, "total_matching": total, "shown": len(rows), "products": _clean(rows)}


def _may_see(menu):
    """2027-01-01: may the person see this kind of shop? (ticks Competitors / Brands Store; key address: all, as before)"""
    return not g.get("mcp_user") or ("brandstore.view" if menu == "brands" else "shops.view") in (g.get("mcp_perms") or ())


def t_list_shops(a):
    conn, cur = ro_cursor()
    out = []
    try:
        for key, label, table, cols, menu in _shops():
            if not _may_see(menu):
                continue
            cur.execute("SELECT to_regclass(%s) IS NOT NULL AS ok", (table,))
            if not cur.fetchone()["ok"]:
                continue
            upd = cols.get("updated")
            cur.execute(f"SELECT COUNT(*) AS n{', MAX(' + upd + ') AS last' if upd else ''} FROM {table}")
            row = cur.fetchone()
            out.append({"key": key, "shop": label, "menu": "Brands Store" if menu == "brands" else "Competitors",
                        "products": row["n"], "last_updated": row.get("last")})
    finally:
        conn.close()
    return {"shops": _clean(out)}


def t_search_shop(a):
    want = (a.get("shop") or "").strip().lower()
    shop = next((s for s in _shops() if want in (s[0].lower(), s[1].lower())), None)
    if not shop:
        return {"error": f"unknown shop '{a.get('shop')}' - use list_shops for the keys / names"}
    key, label, table, cols, menu = shop
    if not _may_see(menu):
        return {"error": f"your role does not allow the product list of {label}"}
    fields = [(n, cols.get(n)) for n in ("name", "brand", "price", "stock", "volume", "gtin", "url", "updated")]
    sel = ", ".join(f"{sql} AS {n}" for n, sql in fields if sql)
    words = _words(a.get("query"))
    text = " || ' ' || ".join(f"COALESCE(({sql})::text,'')" for n, sql in fields if sql and n in ("name", "brand", "gtin"))
    where = " AND ".join(f"({text}) ILIKE %s" for _ in words) or "TRUE"
    conn, cur = ro_cursor()
    try:
        cur.execute("SELECT to_regclass(%s) IS NOT NULL AS ok", (table,))
        if not cur.fetchone()["ok"]:
            return {"error": f"{label}: its product list is not downloaded yet"}
        cur.execute(f"SELECT {sel} FROM {table} WHERE {where} LIMIT %s", [f"%{w}%" for w in words] + [_limit(a)])
        rows = cur.fetchall()
    finally:
        conn.close()
    return {"shop": label, "count": len(rows), "products": _clean(rows)}


def t_list_bundles(a):
    words = _words(a.get("query"))
    where = " AND ".join("(title || ' ' || sku) ILIKE %s" for _ in words) or "TRUE"
    conn, cur = ro_cursor()
    try:
        # DATABASE v2 (2026-12-03, user: "may I include a small change so 'list bundles' reads the new bundle
        # tables?" -> "yes"): once the Bundles page uses the new tables (bundle.use_new: step 6 bundles copy saved
        # and NEWDB_BUNDLES=on in Render), the bundles come from sales.bundles, with the same fields as before and the
        # bundle price worked out live like on the page. Still a READ-ONLY session.
        import bundle
        if bundle.use_new(cur):
            keep = ("id", "title", "sku", "items", "total_price", "discount_type", "discount_value", "discount_aed",
                    "bundle_price", "active_until", "created_by", "created_at")
            rows = [{k: b.get(k) for k in keep} for b in bundle.new_load(cur)
                    if all(w.lower() in f"{b.get('title') or ''} {b.get('sku') or ''}".lower() for w in words)]
            rows = rows[:_limit(a)]
            for b in rows:
                b["items"] = [{k: it.get(k) for k in ("qty", "sku", "name", "price")} for it in (b.get("items") or [])]
            return {"count": len(rows), "bundles": _clean(rows)}
        cur.execute("SELECT to_regclass('bundles') IS NOT NULL AS ok")
        if not cur.fetchone()["ok"]:
            return {"count": 0, "bundles": []}
        cur.execute(f"SELECT id, title, sku, items, total_price, discount_type, discount_value, discount_aed, "
                    f"bundle_price, active_until, created_by, created_at FROM bundles WHERE {where} "
                    f"ORDER BY id DESC LIMIT %s", [f"%{w}%" for w in words] + [_limit(a)])
        rows = cur.fetchall()
    finally:
        conn.close()
    for b in rows:                                   # keep items short: qty x sku name @ price
        b["items"] = [{k: it.get(k) for k in ("qty", "sku", "name", "price")} for it in (b.get("items") or [])]
    return {"count": len(rows), "bundles": _clean(rows)}


def t_run_status(a):
    conn, cur = ro_cursor()
    try:
        cur.execute("SELECT key, value, updated_at FROM app_settings WHERE key IN ('daily_update', 'full_lists')")
        rows = cur.fetchall()
    finally:
        conn.close()
    out = {}
    for r in rows:
        try:
            v = json.loads(r["value"] or "{}")
        except ValueError:
            v = r["value"]
        out["run1_pc" if r["key"] == "daily_update" else "run2_render"] = {"saved_at": r["updated_at"], "state": v}
    text = json.dumps(_clean(out), default=str)
    return json.loads(text[:20000]) if len(text) <= 20000 else {"note": "cut to 20000 characters", "raw": text[:20000]}


def _schema(props, required=()):
    return {"type": "object", "properties": props, "required": list(required), "additionalProperties": False}


LIMIT = {"type": "integer", "minimum": 1, "maximum": MAX_ROWS, "description": f"max rows (1-{MAX_ROWS}, default 20)"}
TOOLS = {
    "search_products": ("Search OUR products (Competitor table). Every word must appear in SKU / name / brand / "
                        "barcode. Gives our UAE price, least competitor price + shop, suggested price, LOP/MOP, stock.",
                        _schema({"query": {"type": "string", "description": "words, e.g. 'armaf club 105'"},
                                 "brand": {"type": "string", "description": "exact brand name (optional)"},
                                 "limit": LIMIT}), t_search_products),
    "get_product": ("One of OUR products with every competitor linked to it (shop, price, stock, link).",
                    _schema({"sku": {"type": "string"}, "barcode": {"type": "string"},
                             "fi_record_id": {"type": "string"}}), t_get_product),
    "price_gaps": ("Our products where we are MORE EXPENSIVE than the cheapest in-stock competitor (mode "
                   "more_expensive, biggest gap first) or where we are the CHEAPEST (mode cheapest).",
                   _schema({"mode": {"type": "string", "enum": ["more_expensive", "cheapest"]},
                            "brand": {"type": "string"},
                            "min_gap_aed": {"type": "number", "description": "only gaps of at least this many AED"},
                            "limit": LIMIT}), t_price_gaps),
    "list_shops": ("All competitor shops and brand stores we track, with product counts and last update.",
                   _schema({}), t_list_shops),
    "search_shop": ("Search ONE competitor shop's / brand store's own product list (name, brand, price, stock, "
                    "size, barcode, link). shop = key or name from list_shops.",
                    _schema({"shop": {"type": "string"}, "query": {"type": "string"}, "limit": LIMIT}, ["shop"]),
                    t_search_shop),
    "list_bundles": ("Our bundles (Bundle menu): products, total, discount, bundle price, active until.",
                     _schema({"query": {"type": "string"}, "limit": LIMIT}), t_list_bundles),
    "run_status": ("Status of the automatic downloads: Run 1 (PC) and Run 2 (Render, per shop).",
                   _schema({}), t_run_status),
}


# ============================================================ SECTION 3b: CHANGE tools (MCP_WRITE=on)
def _fi_of(a):
    """Our product's fi_record_id from sku / barcode / fi_record_id (read-only lookup) -> (fi, name) or (None, error)."""
    key = str(a.get("sku") or a.get("barcode") or a.get("fi_record_id") or "").strip()
    if not key:
        return None, "give sku (or barcode / fi_record_id) of OUR product"
    conn, cur = ro_cursor()
    try:
        cur.execute("SELECT fi_record_id, product_name FROM competitor_table WHERE UPPER(sku) = UPPER(%s) "
                    "OR barcode = %s OR fi_record_id = %s LIMIT 2", (key, key, key))
        rows = cur.fetchall()
    finally:
        conn.close()
    if not rows:
        return None, f"no product with SKU / barcode / id '{key}'"
    if len(rows) > 1:
        return None, f"'{key}' matches more than one product - use the sku"
    return rows[0]["fi_record_id"], rows[0]["product_name"]


def _call(path, body, what, how="json"):
    """how: json / form = POST, get = read (body = the ?a=b part). POST the website's own route AS the signed-in person (key address: MCP_USER), with the same checks / Shopify /
    logs as the button -> answer dict."""
    import auth                                             # 2026-11-23 live: 'session expired' = user not accepted
    me = g.get("mcp_user")                                  # 2026-12-16: the person who signed in (None = key address)
    who = me or MCP_USER
    u = auth.db_user(who)                                   # -> say exactly why, before anything is tried
    why = (f"website user '{who}' does not exist - create it in Settings -> User management"
           if not u else f"website user '{who}' is disabled - enable it in Settings -> User management"
           if not u.get("active") else f"website user '{who}' has role '{u.get('role')}' - it must be Admin"
           if not me and u.get("role") not in ADMIN_ROLES else None)   # signed in: the button itself checks the role
    if why:
        log(f"[MCP-WRITE] {what} -> NOT done: {why}")
        return {"ok": False, "error": why, "done_as_user": who}
    client = current_app.test_client()
    with client.session_transaction() as sess:              # logged in as that user
        sess["user"] = who
        sess.permanent = False
    r = (client.get(path, query_string=body) if how == "get" else client.post(path, data=body) if how == "form"
         else client.post(path, json=body))
    try:
        data = r.get_json(silent=True)
    except Exception:
        data = None
    if how == "form" and data is None:                      # 2026-12-21: a form answers with a page, not with JSON
        msg = parse_qs(urlparse(r.headers.get("Location") or "").query).get("msg")
        wrong = re.search(r'class="err">Not saved:<ul>(.*?)</ul>', r.get_data(as_text=True), re.S)
        if r.status_code == 302 and msg:
            data = {"ok": True, "message": msg[0]}
        elif wrong:
            data = {"ok": False, "error": "; ".join(unescape(x) for x in re.findall(r"<li>(.*?)</li>", wrong.group(1), re.S))}
    if isinstance(data, dict):                              # 2026-12-21: photo extractor routes answer without "ok"
        data.setdefault("ok", r.status_code < 400)
        if data.get("confirm") and not data["ok"]:          # the website asks a question first (crm_new.AskFirst)
            data["error"] = f"{data['confirm']} Nothing is saved yet: ask the person, then call again with confirmed = true."
    if data is None:                                        # login page / HTML error
        data = {"ok": False, "error": f"HTTP {r.status_code}" + (f" - website user '{who}' missing, disabled "
                "or not allowed (Settings -> User management)" if r.status_code in (302, 401, 403) else "")}
    if r.status_code in (401, 403) and isinstance(data, dict) and not data.get("ok"):
        data["error"] = f"{data.get('error')} (acting as website user '{who}')"
    log(f"[MCP-WRITE] {who}: {what} -> HTTP {r.status_code} ok={data.get('ok') if isinstance(data, dict) else '?'}")
    return {"http_status": r.status_code, "done_as_user": who, **(data if isinstance(data, dict) else {"answer": data})}


def _with_fi(a, path, body, what):
    fi, info = _fi_of(a)
    if not fi:
        return {"error": info}
    return {"product": info, **_call(path, {"fi_record_id": fi, **body}, f"{what} {a.get('sku') or fi}")}


def w_update_price(a):
    return _with_fi(a, "/competitor/update-price", {"price": a.get("price")}, f"update_price {a.get('price')}")


def w_set_stock(a):
    return _with_fi(a, "/stock/edit", {"qty": a.get("qty")}, f"set_stock {a.get('qty')}")


def w_set_lop_mop(a):
    return _with_fi(a, "/competitor/limits", {"lop": a.get("lop"), "mop": a.get("mop")},
                    f"set_lop_mop {a.get('lop')}/{a.get('mop')}")


def w_set_skip_auto(a):
    return _with_fi(a, "/competitor/no-auto", {"no_auto": a.get("skip") is True}, f"set_skip_auto {a.get('skip')}")


def w_answer_suggestion(a):
    return _with_fi(a, "/competitor/suggestion", {"shop": a.get("shop"), "action": "ok" if a.get("accept") else "notok"},
                    f"answer_suggestion {a.get('shop')} {'OK' if a.get('accept') else 'Not OK'}")


def w_set_link(a):
    return _with_fi(a, "/competitor/link", {"shop": a.get("shop"), "action": "save", "url": a.get("url")},
                    f"set_link {a.get('shop')}")


def w_remove_link(a):
    return _with_fi(a, "/competitor/link", {"shop": a.get("shop"), "action": "remove"}, f"remove_link {a.get('shop')}")


def w_add_new_link(a):
    body = {"url": a.get("url"), "shop": a.get("shop") or None}
    if a.get("name") or a.get("price") is not None:        # site blocks reading -> name / price / stock typed
        body["manual"] = {"name": a.get("name"), "price": a.get("price"), "in_stock": a.get("in_stock", True)}
    return _with_fi(a, "/competitor/new-link", body, "add_new_link")


def _bundle_body(a):
    items, problems = [], []
    for it in a.get("items") or []:
        fi, info = _fi_of({"sku": (it or {}).get("sku")})
        if not fi:
            problems.append(info)
        items.append({"fi": fi, "qty": (it or {}).get("qty") or 1})
    body = {"items": items, "title": a.get("title") or "", "discount_type": a.get("discount_type") or "amount",
            "discount_value": a.get("discount_value") or 0, "active_until": a.get("active_until") or ""}
    return body, problems


def w_create_bundle(a):
    body, problems = _bundle_body(a)
    return {"error": "; ".join(problems)} if problems else _call("/bundle/create", body, "create_bundle")


def w_update_bundle(a):
    body, problems = _bundle_body(a)
    if problems:
        return {"error": "; ".join(problems)}
    return _call("/bundle/update", {"id": a.get("id"), **body}, f"update_bundle #{a.get('id')}")


def w_delete_bundle(a):
    return _call("/bundle/delete", {"id": a.get("id")}, f"delete_bundle #{a.get('id')}")


def w_edit_item(a):
    import item_edit
    fields = a.get("fields") or {}
    bad = [k for k in fields if k not in item_edit.EDITABLE]
    if bad:
        return {"error": f"cannot edit {bad}; allowed: {item_edit.EDITABLE}"}
    return _with_fi(a, "/item-master/edit", {"fields": fields, "to_shopify": a.get("update_shopify", True) is not False},
                    f"edit_item {sorted(fields)}")


PRODUCT = {"sku": {"type": "string", "description": "SKU of OUR product (or give barcode / fi_record_id)"},
           "barcode": {"type": "string"}, "fi_record_id": {"type": "string"}}
SHOP = {"type": "string", "description": "shop prefix: samawa, ff, vp, aj, on, am, ng, pd, mh, ep, an, kh, oe, aq, ao, "
                                         "jz, jm, ah, rf (bp / es follow ff)"}
BUNDLE = {"items": {"type": "array", "description": "2-5 products", "items": {"type": "object", "properties": {
              "sku": {"type": "string"}, "qty": {"type": "integer", "minimum": 1, "maximum": 20}}, "required": ["sku"]}},
          "title": {"type": "string", "description": "empty = product names joined with +"},
          "discount_type": {"type": "string", "enum": ["amount", "percent"]},
          "discount_value": {"type": "number"},
          "active_until": {"type": "string", "description": "YYYY-MM-DD last day, empty = no end date"}}
WRITE_TOOLS = {
    "update_price": ("CHANGES LIVE SHOPIFY: set OUR UAE price (= 'Update price' button: Shopify variant price + UAE "
                     "price list, then our database + least price).",
                     _schema({**PRODUCT, "price": {"type": "number", "description": "new UAE price in AED"}}, ["price"]),
                     w_update_price),
    "set_stock": ("CHANGES LIVE SHOPIFY: set OUR stock quantity (= stock 'Edit' on the card).",
                  _schema({**PRODUCT, "qty": {"type": "integer", "minimum": 0}}, ["qty"]), w_set_stock),
    "set_lop_mop": ("Set LOP / MOP (lowest / highest allowed price) of OUR product (= LOP/MOP Save). Empty = clear.",
                    _schema({**PRODUCT, "lop": {"type": ["number", "null"]}, "mop": {"type": ["number", "null"]}}),
                    w_set_lop_mop),
    "set_skip_auto": ("Tick (skip=true) / untick 'Skip automatic price' of OUR product.",
                      _schema({**PRODUCT, "skip": {"type": "boolean"}}, ["skip"]), w_set_skip_auto),
    "answer_suggestion": ("OK (accept=true: suggestion becomes the CONFIRMED link) / Not OK (accept=false: never "
                          "suggested again) for a competitor suggestion on OUR product.",
                          _schema({**PRODUCT, "shop": SHOP, "accept": {"type": "boolean"}}, ["shop", "accept"]),
                          w_answer_suggestion),
    "set_link": ("Edit link: link OUR product to this competitor product URL (must be in that shop's list).",
                 _schema({**PRODUCT, "shop": SHOP, "url": {"type": "string"}}, ["shop", "url"]), w_set_link),
    "remove_link": ("Remove link: take this competitor's link off OUR product (kept out of the next matching).",
                    _schema({**PRODUCT, "shop": SHOP}, ["shop"]), w_remove_link),
    "add_new_link": ("Add new link: paste a competitor product URL for OUR product (shop found from the URL). If the "
                     "site blocks reading, give name + price (+ in_stock).",
                     _schema({**PRODUCT, "url": {"type": "string"}, "shop": SHOP, "name": {"type": "string"},
                              "price": {"type": "number"}, "in_stock": {"type": "boolean"}}, ["url"]), w_add_new_link),
    "create_bundle": ("Create a bundle (= Create bundle form; every product needs enough LIVE Shopify stock).",
                      _schema(BUNDLE, ["items"]), w_create_bundle),
    "update_bundle": ("Change a bundle (id from list_bundles): send the FULL new product list + discount.",
                      _schema({"id": {"type": "integer"}, **BUNDLE}, ["id", "items"]), w_update_bundle),
    "delete_bundle": ("Remove a bundle (our list only, Shopify not touched).",
                      _schema({"id": {"type": "integer"}}, ["id"]), w_delete_bundle),
    "edit_item": ("Item Master Edit of OUR product: fields like barcode, perfume_name, size, uae_price, "
                  "uae_comparison_price ... (product name is rebuilt). update_shopify (default true) also sends changed "
                  "barcode / name / prices to LIVE Shopify; Airtable is updated like the website Edit.",
                  _schema({**PRODUCT, "fields": {"type": "object", "description": "column -> new value"},
                           "update_shopify": {"type": "boolean"}}, ["fields"]), w_edit_item),
}
import mcp_tools                                            # 2026-12-21: CRM, Photo extractor ... (needs the helpers above)
TOOLS.update(mcp_tools.READ)
WRITE_TOOLS.update(mcp_tools.CHANGE)
if MCP_WRITE:
    TOOLS.update(WRITE_TOOLS)

# 2026-12-16: permission (Settings -> Role management) a signed-in person needs per tool = same as the website button / page.
# Only decides what Claude is offered; the website button checks it again. Not in the list = nobody who signed in.
TOOL_PERMISSION = {
    **{n: "competitor.view" for n in ("search_products", "get_product", "price_gaps")},
    # 2027-01-01 (user: "start role management in live"): own ticks for Competitors, Brands Store and Settings, like the
    # website. Several = one of them is enough; each shop is checked again in the tool (_may_see).
    "list_shops": ("shops.view", "brandstore.view"), "search_shop": ("shops.view", "brandstore.view"),
    "run_status": "settings.view",
    # PRODUCTION (2026-12-19, user: "seperate options for create ,edit ,delete"): same ticks as the website
    "list_bundles": "bundles.view", "create_bundle": "bundles.create", "update_bundle": "bundles.edit",
    "delete_bundle": "bundles.delete",
    **{n: "pricing.update" for n in ("update_price", "set_lop_mop", "set_skip_auto")},
    **{n: "competitor.match" for n in ("answer_suggestion", "set_link", "remove_link", "add_new_link")},
    **{n: "items.edit" for n in ("set_stock", "edit_item")},
    **mcp_tools.PERMISSION,
}


def _tool_allowed(name):
    """Key address: the first 19 tools, as before (not the ones of mcp_tools.py: they show customers' details). Signed in:
    only what the person's role allows right now."""
    if not g.get("mcp_user"):
        return name not in mcp_tools.PERMISSION
    need = TOOL_PERMISSION.get(name) or ()
    return any(p in (g.get("mcp_perms") or ()) for p in ((need,) if isinstance(need, str) else need))


# ============================================================ SECTION 4: JSON-RPC over HTTP (Streamable HTTP, JSON only)
def _authorized(path_token):
    """Token from the address (/mcp/<token>) or the Authorization: Bearer header (the key, or an access token from the
    sign-in, SECTION 4b). Endpoint OFF when not set."""
    if not MCP_TOKEN:
        return False
    given = path_token or ""
    h = request.headers.get("Authorization") or ""
    if not given and h.lower().startswith("bearer "):
        given = h[7:].strip()
    if given and hmac.compare_digest(given.encode(), MCP_TOKEN.encode()):
        return True
    return not path_token and _access_ok(given)       # 2026-12-16: signed in (access token), header only


def _result(mid, result):
    return {"jsonrpc": "2.0", "id": mid, "result": result}


def _error(mid, code, msg):
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": msg}}


def _handle(msg):
    """One JSON-RPC message -> answer dict, or None for notifications."""
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or "method" not in msg:
        return _error(msg.get("id") if isinstance(msg, dict) else None, -32600, "Invalid Request")
    mid, method, params = msg.get("id"), msg["method"], msg.get("params") or {}
    if "id" not in msg:                               # notification (e.g. notifications/initialized)
        return None
    if method == "initialize":
        asked = params.get("protocolVersion")
        log(f"[MCP] initialize from {(params.get('clientInfo') or {}).get('name', '?')} (protocol {asked})")
        return _result(mid, {"protocolVersion": asked if asked in PROTOCOLS else PROTOCOLS[0],
                             "capabilities": {"tools": {"listChanged": False}},
                             "serverInfo": SERVER_INFO, "instructions": INSTRUCTIONS})
    if method == "ping":
        return _result(mid, {})
    if method == "tools/list":
        return _result(mid, {"tools": [{"name": n, "description": d, "inputSchema": s,
                                        "annotations": ({"readOnlyHint": False, "destructiveHint": True,
                                                         "idempotentHint": False, "openWorldHint": True}
                                                        if n in WRITE_TOOLS else
                                                        {"readOnlyHint": True, "openWorldHint": False})}
                                       for n, (d, s, _) in TOOLS.items() if _tool_allowed(n)]})
    if method == "tools/call":
        name, args = params.get("name"), params.get("arguments") or {}
        if name not in TOOLS:
            return _error(mid, -32602, f"Unknown tool: {name}")
        if not _tool_allowed(name):
            me = g.get("mcp_user")
            log(f"[MCP] {name} refused: {me or 'key address'} has no '{TOOL_PERMISSION.get(name)}'")
            return _result(mid, {"content": [{"type": "text", "text": f"The role of '{me}' does not allow this." if me else
                                              "This tool needs a sign-in with your own username (address without the key)."}],
                                 "isError": True})
        try:
            out = TOOLS[name][2](args)
            err = isinstance(out, dict) and (("error" in out and len(out) == 1) or out.get("ok") is False)
            private = name in mcp_tools.PERMISSION      # customers' details never go to the log: only the names of the boxes
            log(f"[MCP] {name} {sorted(args) if private else json.dumps(args)[:150]} -> "
                + ("ok" if not err else "ERROR" if private else f"ERROR {out.get('error')}"))
        except Exception as ex:                       # tool failure = MCP tool error (not a protocol error)
            log(f"[MCP] {name} FAILED: {type(ex).__name__ if name in mcp_tools.PERMISSION else ex}")
            out, err = {"error": f"{type(ex).__name__}: {str(ex).splitlines()[0][:200]}"}, True
        return _result(mid, {"content": [{"type": "text", "text": json.dumps(out, ensure_ascii=False, default=str)}],
                             "isError": bool(err)})
    return _error(mid, -32601, f"Method not found: {method}")


@mcp_bp.route("/mcp", methods=["GET", "POST", "DELETE"])
@mcp_bp.route("/mcp/<token>", methods=["GET", "POST", "DELETE"])
def mcp_endpoint(token=None):
    if not _authorized(token):
        log(f"[MCP] refused {request.method}: {'MCP_TOKEN not set in Render' if not MCP_TOKEN else 'wrong / no key'}")
        resp = jsonify({"error": "unauthorized"})
        if MCP_TOKEN and token is None:               # 2026-12-16: tells claude.ai where to sign in / refresh
            resp.headers["WWW-Authenticate"] = f'Bearer resource_metadata="{_base()}{RESOURCE_META}"'
        return resp, 401
    if request.method != "POST":                      # no server-sent event stream / sessions
        return Response(status=405, headers={"Allow": "POST"})
    body = request.get_json(silent=True)
    if body is None:
        return jsonify(_error(None, -32700, "Parse error")), 400
    if isinstance(body, list):                        # batch
        answers = [x for x in (_handle(m) for m in body) if x is not None]
        return (jsonify(answers), 200) if answers else Response(status=202)
    ans = _handle(body)
    return (jsonify(ans), 200) if ans is not None else Response(status=202)


# ============================================================ SECTION 4b: sign-in with access + refresh token (OAuth)
# 2026-12-16 (user: "implement refresh token for MSP connector"). Standard MCP sign-in: OAuth 2.1 code + PKCE.
# All addresses are under /mcp/ or /.well-known/, which auth.py / app.py already leave to this file. The general
# /.well-known/oauth-... addresses stay 404 on purpose: the old connector (/mcp/<key>) must keep seeing "no sign-in".
ACCESS_SECONDS = 3600                            # access token: 1 hour
REFRESH_DAYS = 60                                # refresh token: days without use before a new sign-in is needed
CODE_SECONDS = 300                               # time between pressing Allow and claude.ai picking up the tokens
REUSE_GRACE = 60                                 # seconds an already used refresh token may be repeated (lost answer)
ISSUER_PATH = "/mcp/oauth"
RESOURCE_META = "/.well-known/oauth-protected-resource/mcp"
REDIRECTS = ("https://claude.ai/api/mcp/auth_callback", "https://claude.com/api/mcp/auth_callback")   # only Claude
# ChatGPT: one fixed address, or one per connector (https://developers.openai.com/apps-sdk/build/auth)
CHATGPT_REDIRECT = re.compile(r"https://chatgpt\.com/(connector_platform_oauth_redirect|connector/oauth/[A-Za-z0-9_-]{1,100})")
CLIENT_RE = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
TOKENS_CREATE = """
CREATE TABLE IF NOT EXISTS mcp_oauth_tokens (
    token_hash  TEXT PRIMARY KEY,               -- the token itself is never saved
    kind        TEXT NOT NULL,                  -- 'code', 'access' or 'refresh'
    family      TEXT NOT NULL,                  -- one sign-in = one family (all its tokens can be stopped together)
    client_id   TEXT NOT NULL,
    username    TEXT NOT NULL,                  -- website user who signed in
    redirect_uri TEXT,                          -- code only
    challenge   TEXT,                           -- code only (PKCE)
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    expires_at  TIMESTAMPTZ NOT NULL,
    used_at     TIMESTAMPTZ                     -- code / refresh: when it was swapped
)"""
_table_lock = threading.Lock()
_table_ready = False


def _app_of(uri):
    """'Claude' / 'ChatGPT' = whose return address this is, '' = not allowed."""
    if not isinstance(uri, str):
        return ""
    return "Claude" if uri in REDIRECTS else "ChatGPT" if CHATGPT_REDIRECT.fullmatch(uri) else ""


def _base():
    """https://our-site (Render passes the request on as http, the real scheme is in X-Forwarded-Proto)."""
    proto = (request.headers.get("X-Forwarded-Proto") or request.scheme).split(",")[0].strip()
    return f"{proto}://{request.host}"


def _oauth_db():
    """(connection, dict cursor) that may write; makes the table once."""
    global _table_ready
    conn = _hooks["connect"]()
    try:
        cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        with _table_lock:
            if not _table_ready:
                cur.execute(TOKENS_CREATE)
                conn.commit()
                _table_ready = True
        return conn, cur
    except Exception:
        conn.close()
        raise


def _hash(token):
    """Hash with MCP_TOKEN as key -> a new MCP_TOKEN makes every saved token worthless."""
    return hmac.new(MCP_TOKEN.encode(), token.encode(), hashlib.sha256).hexdigest()


def _new_token(cur, kind, seconds, family, client_id, username, redirect_uri=None, challenge=None):
    token = f"fs_{kind}_{secrets.token_urlsafe(32)}"
    cur.execute("INSERT INTO mcp_oauth_tokens (token_hash, kind, family, client_id, username, redirect_uri, challenge, "
                "expires_at) VALUES (%s, %s, %s, %s, %s, %s, %s, NOW() + %s * INTERVAL '1 second')",
                (_hash(token), kind, family, client_id, username, redirect_uri, challenge, seconds))
    return token


def _person(username):
    """The website user who signed in (dict with role + perms), False = disabled, None = not found / database not read."""
    import auth                                       # its own lookup: works before and after the logins move
    u = auth.db_user(username)
    return (u if u.get("active") else False) if u else None


def _access_ok(token):
    """True when this is a valid, not expired access token of a sign-in. Remembers who it is for this request."""
    if not token.startswith("fs_access_"):            # anything else: no database question at all
        return False
    conn, cur = _oauth_db()
    try:
        cur.execute("SELECT username FROM mcp_oauth_tokens WHERE token_hash = %s AND kind = 'access' "
                    "AND expires_at > NOW()", (_hash(token),))
        t = cur.fetchone()
    finally:
        conn.close()
    u = _person(t["username"]) if t else None
    if not u:
        return False
    g.mcp_user, g.mcp_perms = u["username"], set(u.get("perms") or ())
    return True


def _oauth_json(data, status=200):
    resp = jsonify(data)
    resp.status_code = status
    resp.headers["Cache-Control"] = "no-store"
    return resp


def _oauth_error(code, why, status=400):
    log(f"[MCP-LOGIN] {request.path}: {code} - {why}")
    return _oauth_json({"error": code, "error_description": why}, status)


def _resource_ok(value):
    return not value or value.rstrip("/") == _base() + "/mcp"


@mcp_bp.route(RESOURCE_META)
def oauth_resource_meta():
    if not MCP_TOKEN:
        return jsonify({"error": "not found"}), 404
    return _oauth_json({"resource": _base() + "/mcp", "authorization_servers": [_base() + ISSUER_PATH],
                        "bearer_methods_supported": ["header"]})


@mcp_bp.route("/.well-known/oauth-authorization-server" + ISSUER_PATH)
def oauth_server_meta():
    if not MCP_TOKEN:
        return jsonify({"error": "not found"}), 404
    iss = _base() + ISSUER_PATH
    return _oauth_json({"issuer": iss, "authorization_endpoint": iss + "/authorize", "token_endpoint": iss + "/token",
                        "registration_endpoint": iss + "/register", "response_types_supported": ["code"],
                        "grant_types_supported": ["authorization_code", "refresh_token"],
                        "token_endpoint_auth_methods_supported": ["none"],
                        "code_challenge_methods_supported": ["S256"]})


@mcp_bp.route(ISSUER_PATH + "/register", methods=["POST"])
def oauth_register():
    """claude.ai introduces itself and gets a client id. Nothing is saved: only Claude's and ChatGPT's own addresses can
    ever receive a code, and a website user still has to log in."""
    if not MCP_TOKEN:
        return _oauth_error("temporarily_unavailable", "MCP is off", 503)
    body = request.get_json(silent=True)
    uris = body.get("redirect_uris") if isinstance(body, dict) else None
    if not isinstance(uris, list) or not uris or not all(_app_of(u) for u in uris):
        return _oauth_error("invalid_redirect_uri", "only the callback addresses of Claude and ChatGPT are allowed")
    return _oauth_json({"client_id": "fs-" + secrets.token_urlsafe(16), "redirect_uris": uris,
                        "client_name": str(body.get("client_name") or _app_of(uris[0]))[:100],
                        "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"],
                        "token_endpoint_auth_method": "none"}, 201)


ALLOW_HTML = """<!doctype html><html><head><title>Connect {{ app }}</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
 body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;background:#1c1b19;
      color:#f2efe9;font-family:Roboto,-apple-system,Segoe UI,Arial,sans-serif}
 .box{max-width:400px;margin:20px;background:#252420;border:1px solid #3a3833;border-radius:16px;padding:28px}
 h1{font-size:22px;margin:0 0 10px} p{color:#a9a397;font-size:14px;line-height:1.5}
 button{width:100%;margin-top:12px;border:0;border-radius:10px;padding:13px;font-size:16px;font-weight:700;cursor:pointer;
        background:#3a3833;color:#f2efe9}
 label{display:block;font-size:14px;color:#a9a397;margin:14px 0 6px}
 input{width:100%;box-sizing:border-box;background:#1c1b19;color:#f2efe9;border:1px solid #3a3833;border-radius:10px;
       padding:12px 14px;font-size:16px}
 .err{color:#e0806c}
 button.yes{background:#f2d675;color:#1c1b19}
</style></head><body><div class="box">
{% if error %}<h1>Cannot connect</h1><p>{{ error }}</p>{% else %}
<h1>Connect {{ app }}</h1>
<p>Log in with your own Competitor table username and password. {{ app }} can then do what <b>your</b> role allows{% if write %},
including changes in the LIVE store if your role has them{% endif %}. Changes are recorded under your name.</p>
<p>Only continue if you have just added this connector in {{ app }} yourself.</p>
<form method="post" action="{{ action }}">
{% for k, v in fields.items() %}<input type="hidden" name="{{ k }}" value="{{ v }}">{% endfor %}
<label for="u">Username</label>
<input id="u" name="username" value="{{ username }}" autocomplete="username" autofocus required>
<label for="p">Password</label>
<input id="p" name="password" type="password" autocomplete="current-password" required>
{% if wrong %}<p class="err">{{ wrong }}</p>{% endif %}
<button class="yes" name="answer" value="allow">Log in and allow</button>
<button name="answer" value="cancel" formnovalidate>Cancel</button>
</form>{% endif %}
</div></body></html>"""


def _allow_page(status=200, **kw):
    resp = Response(render_template_string(ALLOW_HTML, **kw), status=status, mimetype="text/html")
    resp.headers["Cache-Control"] = "no-store"
    # like app.SECURITY_HEADERS but without form-action: after Allow the browser must be able to go on to claude.ai
    resp.headers["Content-Security-Policy"] = "frame-ancestors 'none'; object-src 'none'; base-uri 'self'"
    return resp


@mcp_bp.route(ISSUER_PATH + "/authorize", methods=["GET", "POST"])
def oauth_authorize():
    """The 'Connect Claude' login page. Always asks for username + password (also when the browser is already logged in to
    the website), so it is clear WHOSE account Claude gets. Does not log the browser in to the website."""
    if not MCP_TOKEN:
        return _allow_page(503, app="", error="The connector is switched off (MCP_TOKEN is not set in Render).")
    src = request.form if request.method == "POST" else request.args
    a = {k: src.get(k) or "" for k in ("response_type", "client_id", "redirect_uri", "state", "code_challenge",
                                       "code_challenge_method", "resource")}
    app = _app_of(a["redirect_uri"])
    if not app or not CLIENT_RE.match(a["client_id"]):
        return _allow_page(400, app="", error="This request does not come from Claude or ChatGPT.")

    def back(**out):                                  # back to claude.ai with the code or an error
        if a["state"]:
            out["state"] = a["state"]
        return redirect(a["redirect_uri"] + "?" + urlencode(out))

    if a["response_type"] != "code":
        return back(error="unsupported_response_type")
    if a["code_challenge_method"] != "S256" or not re.match(r"^[A-Za-z0-9_-]{43}$", a["code_challenge"]):
        return back(error="invalid_request", error_description="PKCE S256 is required")
    if not _resource_ok(a["resource"]):
        return back(error="invalid_target")

    def form(**kw):
        session["mcp_allow"] = secrets.token_urlsafe(24)   # proves that the button was pressed on OUR page
        return _allow_page(app=app, write=MCP_WRITE, action=request.path, fields={**a, "check": session["mcp_allow"]}, **kw)

    if request.method == "GET":
        return form()
    check = session.pop("mcp_allow", None)
    if not check or not hmac.compare_digest(check.encode(), (src.get("check") or "").encode()):
        return _allow_page(400, app=app, error=f"This page is too old. Please start again from {app}.")
    if src.get("answer") == "cancel":
        log("[MCP-LOGIN] Cancel pressed")
        return back(error="access_denied")
    import auth
    user = (src.get("username") or "").strip().lower()
    role, locked = auth.check_login(user, src.get("password"))   # website login: 5 wrong passwords = locked 15 minutes
    if not role:
        time.sleep(1)                                 # slows down password guessing
        log(f"[MCP-LOGIN] login FAILED for '{user[:30]}'")
        return form(username=user, wrong=locked or "Wrong username or password.")
    conn, cur = _oauth_db()
    try:
        code = _new_token(cur, "code", CODE_SECONDS, secrets.token_hex(16), a["client_id"], user,
                          a["redirect_uri"], a["code_challenge"])
        conn.commit()
    finally:
        conn.close()
    log(f"[MCP-LOGIN] {user} ({role}) logged in and allowed {app}")
    return back(code=code)


@mcp_bp.route(ISSUER_PATH + "/token", methods=["POST"])
def oauth_token():
    """code -> access + refresh token, and refresh token -> NEW access + refresh token."""
    if not MCP_TOKEN:
        return _oauth_error("temporarily_unavailable", "MCP is off", 503)
    try:
        return _swap(request.form)
    except Exception as ex:                           # database away: NOT invalid_grant, or Claude drops its token
        return _oauth_error("temporarily_unavailable", f"try again ({type(ex).__name__})", 503)


def _swap(f):
    kind = {"authorization_code": "code", "refresh_token": "refresh"}.get(f.get("grant_type"))
    if not kind:
        return _oauth_error("unsupported_grant_type", "use authorization_code or refresh_token")
    if not _resource_ok(f.get("resource")):
        return _oauth_error("invalid_target", "wrong resource")
    given = f.get("code" if kind == "code" else "refresh_token") or ""
    conn, cur = _oauth_db()
    try:
        # FOR UPDATE: two requests with the same token wait for each other
        cur.execute("SELECT *, expires_at <= NOW() AS expired, EXTRACT(EPOCH FROM NOW() - used_at) AS used_ago "
                    "FROM mcp_oauth_tokens WHERE token_hash = %s AND kind = %s FOR UPDATE",
                    (_hash(given), kind))
        t = cur.fetchone()
        if not t or t["expired"] or t["client_id"] != f.get("client_id"):
            return _oauth_error("invalid_grant", f"{kind} token unknown or expired - sign in again")
        person = _person(t["username"])
        if person is None:                            # could be a database hiccup -> Claude keeps its token and retries
            return _oauth_error("temporarily_unavailable", f"could not read user '{t['username']}'", 503)
        if not person:
            return _oauth_error("invalid_grant", f"'{t['username']}' is disabled")
        if t["used_at"] is not None and (kind == "code" or t["used_ago"] > REUSE_GRACE):
            # an old token comes back = maybe stolen -> stop the whole sign-in
            cur.execute("DELETE FROM mcp_oauth_tokens WHERE family = %s", (t["family"],))
            conn.commit()
            return _oauth_error("invalid_grant", f"{kind} token was already used - sign-in stopped, sign in again")
        if kind == "code":
            made = base64.urlsafe_b64encode(hashlib.sha256((f.get("code_verifier") or "").encode()).digest())
            if f.get("redirect_uri") != t["redirect_uri"] or not hmac.compare_digest(made.rstrip(b"="),
                                                                                     t["challenge"].encode()):
                return _oauth_error("invalid_grant", "redirect_uri or code_verifier does not match")
        cur.execute("UPDATE mcp_oauth_tokens SET used_at = COALESCE(used_at, NOW()) WHERE token_hash = %s",
                    (t["token_hash"],))
        who = (t["family"], t["client_id"], t["username"])
        access = _new_token(cur, "access", ACCESS_SECONDS, *who)
        refresh = _new_token(cur, "refresh", REFRESH_DAYS * 86400, *who)
        cur.execute("DELETE FROM mcp_oauth_tokens WHERE expires_at < NOW() - INTERVAL '1 day'")      # tidy up
        conn.commit()
    finally:
        conn.close()                                  # not committed = nothing changed
    log(f"[MCP-LOGIN] new tokens for {t['username']} ({'sign-in' if kind == 'code' else 'refresh'})")
    return _oauth_json({"access_token": access, "token_type": "Bearer", "expires_in": ACCESS_SECONDS,
                        "refresh_token": refresh})


# ============================================================ SECTION 5: hooks
def init(connect):
    """connect() -> new Postgres connection (app.pg_conn)."""
    _hooks["connect"] = connect
    state = ("OFF - set MCP_TOKEN in Render -> Environment" if not MCP_TOKEN else
             f"ON (read + CHANGES as user '{MCP_USER}')" if MCP_WRITE else "ON (read only)")
    log(f"[MCP] endpoint /mcp/<key> {state}, {len(TOOLS)} tools")
