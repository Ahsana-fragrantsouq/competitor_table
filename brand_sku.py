"""
Brand SKU prefix + next SKU number  (DATABASE ONLY - not shown on any page)
======================================================================================
OUR copy (table brand_sku) of the Airtable "brands" table fields "SKU Prefix" and "Next sku number",
so new SKUs can later be made from our database instead of Airtable.
  brand_sku: brand (as written in Airtable) · sku_prefix (e.g. AAK) · next_sku_number (e.g. 1005)
Filled from Airtable ONCE (done). The Automate page button was removed - our table is the master now; it is
changed by Create a new item (Next SKU number + 1). Re-copy from Airtable only if ever needed: /brand-sku/load?secret=XXX
Every load copies ALL brands again - safe to repeat. Next SKU number: the HIGHER of ours / Airtable's is kept
(Create a new item raises ours when it makes a SKU - an older Airtable number never brings it back down).
Read it with:  python sql.py "SELECT * FROM brand_sku ORDER BY brand"
NEW brands are made on our website: Item Master -> Brands -> "Create new" (Brand name + SKU prefix, both must be NEW,
any capitals / spaces). Next SKU number starts at FIRST_SKU_NUMBER. Those rows have no airtable_id (created_by = admin).

Where things are (change them here):
  SECTION 1  settings      -> Airtable field names (F_PREFIX, F_NEXT)
  SECTION 2  table         -> BRAND_SKU_CREATE
  SECTION 3  load + read   -> load_from_airtable(), get_map() (brand -> prefix / next; not used by a page any more)
  SECTION 4  routes        -> GET /brand-sku/load?secret= (no page button), POST /brand-sku/create (Create new brand)
  SECTION 5  hooks         -> init(): database + Airtable reader from app.py
"""

import re
import time

from flask import Blueprint, request, jsonify, g

from auth import can            # role management (2026-12-11): was "admins only"; each button checks its permission


brand_sku_bp = Blueprint("brand_sku", __name__)


def log(*a):
    """Print to the Render log (lines start with [BRAND-SKU])."""
    print(*a, flush=True)


# ============================================================ SECTION 1: settings
F_PREFIX = "SKU Prefix"              # Airtable "brands" table field names
F_NEXT = "Next sku number"
FIRST_SKU_NUMBER = 1001              # Next SKU number of a brand made with "Create new" (first SKU = prefix + 1001)


# ============================================================ SECTION 2: table
BRAND_SKU_CREATE = """
CREATE TABLE IF NOT EXISTS brand_sku (
    brand            TEXT PRIMARY KEY,      -- brand name as written in Airtable "brands"
    sku_prefix       TEXT,                  -- e.g. 'AAK'
    next_sku_number  INTEGER,               -- e.g. 1005 -> the next new SKU is AAK1005
    airtable_id      TEXT,                  -- Airtable brands record id (rec...)
    updated_at       TIMESTAMP DEFAULT NOW()
);
CREATE UNIQUE INDEX IF NOT EXISTS brand_sku_lower ON brand_sku (LOWER(brand));
ALTER TABLE brand_sku ADD COLUMN IF NOT EXISTS created_by TEXT;     -- admin who made it on our website (Create new)
ALTER TABLE brand_sku ALTER COLUMN next_sku_number SET DEFAULT 1001;  -- new brand: first SKU = prefix + 1001
"""
_hooks = {}


# ============================================================ SECTION 3: load + read
def _number(v):
    """Airtable number / lookup / text '1,005' -> int, or None."""
    if isinstance(v, list):
        v = v[0] if v else None
    try:
        return int(float(re.sub(r"[^0-9.\-]", "", str(v)))) if v not in (None, "") else None
    except ValueError:
        return None


def _text(v):
    if isinstance(v, list):
        v = v[0] if v else None
    v = str(v).strip() if v is not None else ""
    return v or None


def load_from_airtable():
    """Copy SKU Prefix + Next sku number of every Airtable brand into brand_sku. Returns a summary dict."""
    started = time.time()
    name_f = _hooks["brands_name_field"]
    try:
        recs = _hooks["read_airtable"](_hooks["brands_table"], {"fields[]": [name_f, F_PREFIX, F_NEXT]})
    except Exception as ex:                       # AIRTABLE=off (2026-11-24): brand_sku in our database is the list
        log(f"[BRAND-SKU] not loaded from Airtable: {ex}")
        return {"error": str(ex)[:200]}
    rows, seen = [], set()
    for r in recs:
        f = r.get("fields", {})
        brand = _text(f.get(name_f))
        if not brand or brand.lower() in seen:          # empty / same brand twice (any case) -> skip
            continue
        seen.add(brand.lower())
        rows.append((brand, _text(f.get(F_PREFIX)), _number(f.get(F_NEXT)), r["id"]))
    conn = _hooks["connect"]()
    try:
        cur = conn.cursor()
        cur.execute(BRAND_SKU_CREATE)
        for brand, prefix, nxt, rid in rows:
            cur.execute("""INSERT INTO brand_sku (brand, sku_prefix, next_sku_number, airtable_id, updated_at)
                           VALUES (%s, %s, %s, %s, NOW())
                           ON CONFLICT ((LOWER(brand))) DO UPDATE SET brand = EXCLUDED.brand,
                               sku_prefix = EXCLUDED.sku_prefix,
                               -- keep the HIGHER number: our website already raised it when it made SKUs
                               next_sku_number = GREATEST(brand_sku.next_sku_number, EXCLUDED.next_sku_number),
                               airtable_id = EXCLUDED.airtable_id, updated_at = NOW()""", (brand, prefix, nxt, rid))
        conn.commit()
    finally:
        conn.close()
    summary = {"brands": len(rows), "with_prefix": sum(1 for r in rows if r[1]),
               "with_next_number": sum(1 for r in rows if r[2] is not None), "seconds": round(time.time() - started, 1)}
    log(f"[BRAND-SKU] Loaded from Airtable '{_hooks['brands_table']}': {summary}")
    return summary


def _vals(r):
    return list(r.values()) if isinstance(r, dict) else list(r)


def get_map(cur):
    """{brand lower case: (sku_prefix, next_sku_number, airtable_name)} for the Automate page ({} = never loaded).
    1. by NAME (brand_sku.brand = competitor_table.brand, any case)          -> airtable_name None
    2. name not found (brand renamed in Airtable after the last load-fi, e.g. "Al Majed for Oud" -> "Al Majed Oud"):
       by the Airtable BRAND RECORD ID, which never changes: competitor_table product -> item_master.brand_airtable_id
       (record id) -> brand_sku.airtable_id                       -> airtable_name = the current Airtable name"""
    cur.execute("SELECT to_regclass('brand_sku') IS NOT NULL AS a, to_regclass('item_master') IS NOT NULL AS b, "
                "to_regclass('competitor_table') IS NOT NULL AS c")       # named: a dict cursor needs names
    has_sku, has_im, has_ct = _vals(cur.fetchone())
    if not has_sku:
        return {}
    cur.execute("SELECT LOWER(brand) AS k, sku_prefix, next_sku_number FROM brand_sku")
    out = {v[0]: (v[1], v[2], None) for v in map(_vals, cur.fetchall())}
    if has_im and has_ct:
        cur.execute("""SELECT DISTINCT ON (LOWER(ct.brand)) LOWER(ct.brand) AS k, bs.sku_prefix, bs.next_sku_number,
                              bs.brand AS at_name
                       FROM competitor_table ct
                       JOIN item_master im ON im.fi_record_id = ct.fi_record_id
                       -- 2026-12-25: brand_airtable_id (airtable_fields is gone since Item Master moved to the new
                       -- tables -> this query failed and the Brands page showed '-' for every SKU prefix)
                       JOIN brand_sku bs ON bs.airtable_id = im.brand_airtable_id
                       WHERE COALESCE(ct.brand, '') <> ''
                       ORDER BY LOWER(ct.brand), bs.brand""")
        renamed = 0
        for key, prefix, nxt, at_name in map(_vals, cur.fetchall()):
            if key not in out:
                out[key] = (prefix, nxt, at_name)
                renamed += 1
        if renamed:
            log(f"[BRAND-SKU] {renamed} brand(s) found by Airtable record id (name changed in Airtable since load-fi)")
    return out


# ============================================================ SECTION 4: routes
@brand_sku_bp.get("/brand-sku/load")
def brand_sku_load_url():
    """/brand-sku/load?secret=XXX -> same load (for scripts)."""
    secret = _hooks.get("run_secret")
    if not g.get("user") and (not secret or request.args.get("secret") != secret):
        return jsonify({"error": "unauthorized"}), 401
    return jsonify(load_from_airtable())


_table_ready = False


def ensure_table(conn):
    """Create brand_sku / add new columns ONCE after each start (ALTER TABLE on every request would wait on locks)."""
    global _table_ready
    if not _table_ready:
        conn.cursor().execute(BRAND_SKU_CREATE)
        conn.commit()
        _table_ready = True
        log("[BRAND-SKU] Table brand_sku ready")


def _key(s):
    """Compare names without capitals / extra spaces: ' Al  Majed ' == 'al majed'."""
    return " ".join((s or "").split()).lower()


def create_brand(conn, name, prefix, user):
    """New brand in brand_sku. Returns (row dict, None) or (None, reason). Refused when:
    - name or prefix is empty / prefix is not letters + digits
    - the brand name already exists (brand_sku, or products in item_master / competitor_table) - any capitals / spaces
    - the SKU prefix already belongs to another brand, or SKUs like PREFIX1234 are already used in item_master"""
    name = " ".join((name or "").split())
    prefix = (prefix or "").strip().upper()
    if not name or not prefix:
        return None, "Brand name and SKU prefix are both needed"
    if not re.fullmatch(r"[A-Z0-9]{2,10}", prefix):
        return None, "SKU prefix: 2-10 letters / digits only (e.g. AFN)"
    ensure_table(conn)
    cur = conn.cursor()
    # two admins creating at the same moment -> the 2nd waits here until the 1st is saved (no table lock)
    cur.execute("SELECT pg_advisory_xact_lock(hashtext('brand_sku_create'))")
    # 1. brand name must be new (brand_sku + brands already used by products)
    sql = "SELECT brand FROM brand_sku WHERE LOWER(REGEXP_REPLACE(TRIM(brand), '\\s+', ' ', 'g')) = %s"
    for t in ("item_master", "competitor_table"):
        cur.execute("SELECT to_regclass(%s) IS NOT NULL", (t,))
        if cur.fetchone()[0]:
            sql += f" UNION SELECT brand FROM {t} WHERE LOWER(REGEXP_REPLACE(TRIM(brand), '\\s+', ' ', 'g')) = %s"
    cur.execute(sql + " LIMIT 1", [_key(name)] * sql.count("%s"))
    row = cur.fetchone()
    if row:
        conn.rollback()
        log(f"[BRAND-SKU] Create refused: brand '{name}' already exists as '{row[0]}'")
        return None, f"Brand '{row[0]}' already exists"
    # 2. SKU prefix must be new
    cur.execute("SELECT brand FROM brand_sku WHERE UPPER(TRIM(sku_prefix)) = %s LIMIT 1", (prefix,))
    row = cur.fetchone()
    if row:
        conn.rollback()
        log(f"[BRAND-SKU] Create refused: prefix {prefix} already belongs to '{row[0]}'")
        return None, f"SKU prefix {prefix} already belongs to brand '{row[0]}'"
    cur.execute("SELECT to_regclass('item_master') IS NOT NULL")
    if cur.fetchone()[0]:
        cur.execute("SELECT sku FROM item_master WHERE UPPER(TRIM(sku)) ~ %s LIMIT 1", (f"^{prefix}[0-9]+$",))
        row = cur.fetchone()
        if row:
            conn.rollback()
            log(f"[BRAND-SKU] Create refused: SKUs with prefix {prefix} already used (e.g. {row[0]})")
            return None, f"SKU prefix {prefix} is already used by products (e.g. {row[0]})"
    cur.execute("INSERT INTO brand_sku (brand, sku_prefix, next_sku_number, created_by, updated_at) "
                "VALUES (%s, %s, %s, %s, NOW())", (name, prefix, FIRST_SKU_NUMBER, user))
    # QA FIX D5 (PRODUCTION 2026-12-19, user: "yes start step 3", same as the test site): also in the new Brands table, so the brand is in the Photo extractor's
    # brand list at once (before: only after its first product). Same save: both tables or none.
    # The new table takes prefixes of 3-4 capital letters that are still free; another prefix is left empty there.
    cur.execute("SELECT to_regclass('core.brands') IS NOT NULL")
    if cur.fetchone()[0]:
        cur.execute("""INSERT INTO core.brands (name, sku_prefix, next_sku_number, created_by)
                       SELECT %s, CASE WHEN %s ~ '^[A-Z]{3,4}$' AND NOT EXISTS (
                                           SELECT 1 FROM core.brands WHERE sku_prefix = %s) THEN %s END, %s, %s
                       ON CONFLICT (name) DO NOTHING""",
                    (name, prefix, prefix, prefix, FIRST_SKU_NUMBER, user))
    conn.commit()
    log(f"[BRAND-SKU] {user} created brand '{name}' prefix {prefix}, next SKU {prefix}{FIRST_SKU_NUMBER}")
    return {"brand": name, "sku_prefix": prefix, "next_sku_number": FIRST_SKU_NUMBER}, None


def _prefix_taken(cur, prefix, has_item_master):
    """True when the prefix belongs to a brand in brand_sku, or SKUs like PREFIX1234 are already used in item_master."""
    cur.execute("SELECT 1 FROM brand_sku WHERE UPPER(TRIM(sku_prefix)) = %s LIMIT 1", (prefix,))
    if cur.fetchone():
        return True
    if has_item_master:
        cur.execute("SELECT 1 FROM item_master WHERE UPPER(TRIM(sku)) ~ %s LIMIT 1", (f"^{prefix}[0-9]+$",))
        if cur.fetchone():
            return True
    return False


def _prefix_candidates(name):
    """Prefix ideas for a brand name, best first. 1st = first 3 letters in capitals (Afnan -> AFN), then
    first 2 letters + a later letter (AFA ...), first letter + 2 later letters, then first 2 letters + a digit."""
    chars = re.sub(r"[^A-Z0-9]", "", (name or "").upper())
    if len(chars) < 2:
        return []
    seen, out = set(), []

    def add(p):
        if p not in seen and re.fullmatch(r"[A-Z0-9]{2,10}", p):
            seen.add(p)
            out.append(p)

    add(chars[:3])
    for c in chars[2:]:
        add(chars[:2] + c)
    for i in range(1, len(chars)):
        for j in range(i + 1, len(chars)):
            add(chars[0] + chars[i] + chars[j])
    for d in "123456789":
        add(chars[:2] + d)
    for d in range(1, 100):
        add(chars[:3] + str(d))
    return out


def suggest_prefix(conn, name):
    """First unused prefix for this brand name ('' when the name has fewer than 2 letters / digits)."""
    ensure_table(conn)
    cur = conn.cursor()
    cur.execute("SELECT to_regclass('item_master') IS NOT NULL")
    has_im = cur.fetchone()[0]
    for p in _prefix_candidates(name):
        if not _prefix_taken(cur, p, has_im):
            return p
    return ""


@brand_sku_bp.get("/brand-sku/suggest-prefix")
def brand_sku_suggest_prefix():
    """Item Master -> Brands -> Create new: ?brand=Afnan -> {"prefix": "AFN"} (a prefix that is not used yet)."""
    if not can("brands.create"):                     # role management: same permission as "Create new" brand
        return jsonify({"ok": False, "error": "Your role does not allow this."}), 403
    name = request.args.get("brand", "")
    conn = _hooks["connect"]()
    try:
        p = suggest_prefix(conn, name)
    except Exception as ex:
        log(f"[BRAND-SKU] Suggest prefix ERROR: {ex}")
        return jsonify({"ok": False, "error": str(ex)[:200]}), 500
    finally:
        conn.close()
    return jsonify({"ok": True, "prefix": p})


@brand_sku_bp.post("/brand-sku/create")
def brand_sku_create():
    """Item Master -> Brands -> Create new (admins). Body: {brand, sku_prefix}."""
    if not can("brands.create"):                    # 2026-12-19, user: "seperate options for create ,edit ,delete"
        log(f"[BRAND-SKU] Create refused: {g.get('user')} is not an admin")
        return jsonify({"ok": False, "error": "Your role does not allow this."}), 403
    body = request.get_json(silent=True) or {}
    conn = _hooks["connect"]()
    try:
        row, err = create_brand(conn, body.get("brand"), body.get("sku_prefix"), g.get("user"))
        if not err:                                      # 2026-12-02: the new brand in the Change history (audit.py)
            import audit
            audit.write(conn.cursor(), "brand_sku", row["brand"], None, row)
            conn.commit()
    except Exception as ex:
        conn.rollback()
        log(f"[BRAND-SKU] Create ERROR: {ex}")
        return jsonify({"ok": False, "error": str(ex)[:200]}), 500
    finally:
        conn.close()
    if err:
        return jsonify({"ok": False, "error": err}), 409
    return jsonify({"ok": True, **row})


# ============================================================ SECTION 4b: change a brand's SKU prefix (super admin)
# 2026-12-25 (made on the test site first, user: "add SKU prefix and edit option for sku prefix only for superadmin. if a brand ABC has
# 3 products ABC001,ABC002,ABC003 then if superadmin changes to XYZ then only change that ABC so those products change
# like XYZ001,XYZ002,XYZ003"). Item Master -> Brands -> pencil next to the prefix (super admins only):
#   - only that brand's products whose SKU is OLD prefix + digits change (ABC1001 -> XYZ1001); the digits stay
#   - saved in: Item Master (= core.products), Competitor table (sku + French inventory code), brand_sku, core.brands
#   - then, in the background, the same new SKU is written on the Shopify variant (connected store)
#   - not changed: old order lines (what was sold, as it was sold) and Change history
#   - the new prefix: 3-4 capital letters (the rule of the new Brands table), not used by another brand, and no
#     product already has a SKU starting with it. Next SKU number stays the same.
PREFIX_RE = re.compile(r"^[A-Z]{3,4}$")
_rename = {"running": False}                      # Shopify part of the last prefix change (GET /brand-sku/prefix/status)


def _brand_row(cur, brand):
    """(brand_sku name, prefix) of the brand shown on the Brands page, or (None, None). Same lookup as get_map()."""
    m = get_map(cur)
    info = m.get((brand or "").lower()) or m.get(_key(brand))
    if not info or not (info[0] or "").strip():
        return None, None
    return (info[2] or brand), info[0].strip().upper()


def prefix_change(conn, brand, new_prefix, user, save=False):
    """Change one brand's SKU prefix. save=False = only say what WOULD change. Returns (result dict, None) or
    (None, reason). result: brand, old, new, count, examples [(old sku, new sku)], shopify [(fid, old, new, shopify_id)]."""
    new = (new_prefix or "").strip().upper()
    if not PREFIX_RE.match(new):
        return None, "New SKU prefix: 3 or 4 capital letters (e.g. XYZ)"
    ensure_table(conn)
    cur = conn.cursor()
    if save:                                      # two changes at the same moment -> the 2nd waits for the 1st
        cur.execute("SELECT pg_advisory_xact_lock(hashtext('brand_sku_create'))")
    bs_name, old = _brand_row(cur, brand)
    if not old:
        return None, f"Brand '{brand}' has no SKU prefix yet"
    if old == new:
        return None, f"The SKU prefix is already {old}"
    names = list({_key(brand), _key(bs_name)})    # the brand as shown + as written in brand_sku
    # 1. the new prefix must be free
    cur.execute("SELECT brand FROM brand_sku WHERE UPPER(TRIM(sku_prefix)) = %s "
                "AND LOWER(REGEXP_REPLACE(TRIM(brand), '\\s+', ' ', 'g')) <> ALL(%s) LIMIT 1", (new, names))
    row = cur.fetchone()
    if row:
        return None, f"SKU prefix {new} already belongs to brand '{row[0]}'"
    cur.execute("SELECT to_regclass('core.brands') IS NOT NULL")
    has_core = cur.fetchone()[0]
    if has_core:
        cur.execute("SELECT name FROM core.brands WHERE sku_prefix = %s "
                    "AND LOWER(REGEXP_REPLACE(TRIM(name), '\\s+', ' ', 'g')) <> ALL(%s) LIMIT 1", (new, names))
        row = cur.fetchone()
        if row:
            return None, f"SKU prefix {new} already belongs to brand '{row[0]}'"
    pat_new, pat_old = f"^{new}[0-9]+$", f"^{old}[0-9]+$"
    for t in ("item_master", "competitor_table"):
        cur.execute(f"SELECT sku FROM {t} WHERE UPPER(TRIM(sku)) ~ %s LIMIT 1", (pat_new,))
        row = cur.fetchone()
        if row:
            return None, f"SKU prefix {new} is already used by products (e.g. {row[0]})"
    # 2. this brand's products with SKU = old prefix + digits
    same_brand = "LOWER(REGEXP_REPLACE(TRIM(COALESCE(brand, '')), '\\s+', ' ', 'g')) = ANY(%s)"
    cur.execute(f"SELECT fi_record_id, UPPER(TRIM(sku)), shopify_id FROM item_master "
                f"WHERE {same_brand} AND UPPER(TRIM(sku)) ~ %s ORDER BY 2" + (" FOR UPDATE" if save else ""),
                (names, pat_old))
    items = [(fid, sku, new + sku[len(old):], sid) for fid, sku, sid in cur.fetchall()]
    fids = [i[0] for i in items]
    cur.execute(f"SELECT fi_record_id, UPPER(TRIM(sku)) FROM competitor_table "
                f"WHERE UPPER(TRIM(sku)) ~ %s AND ({same_brand} OR fi_record_id = ANY(%s))", (pat_old, names, fids))
    ct = [(fid, sku, new + sku[len(old):]) for fid, sku in cur.fetchall()]
    res = {"brand": bs_name, "old": old, "new": new, "count": len(items), "competitor_rows": len(ct),
           "examples": [(i[1], i[2]) for i in items[:5]],
           "shopify": [(i[0], i[1], i[2], (str(i[3]).strip() if i[3] else "")) for i in items]}
    if not save:
        conn.rollback()
        return res, None
    # 3. save everything in ONE go (all or nothing)
    import audit
    for fid, sku, nsku, _ in items:               # the view's trigger writes core.products
        cur.execute("UPDATE item_master SET sku = %s WHERE fi_record_id = %s", (nsku, fid))
    for fid, sku, nsku in ct:
        cur.execute("""UPDATE competitor_table SET sku = %s,
                           french_inventory_code = CASE WHEN UPPER(COALESCE(french_inventory_code, '')) LIKE %s
                               THEN %s || SUBSTRING(french_inventory_code FROM %s) ELSE french_inventory_code END,
                           updated_at = NOW()
                       WHERE fi_record_id = %s AND UPPER(TRIM(sku)) = %s""",
                    (nsku, sku + "%", nsku, len(sku) + 1, fid, sku))
    cur.execute("UPDATE brand_sku SET sku_prefix = %s, updated_at = NOW() "
                "WHERE LOWER(REGEXP_REPLACE(TRIM(brand), '\\s+', ' ', 'g')) = ANY(%s)", (new, names))
    if has_core:
        cur.execute("UPDATE core.brands SET sku_prefix = %s, updated_by = %s, updated_at = NOW() "
                    "WHERE LOWER(REGEXP_REPLACE(TRIM(name), '\\s+', ' ', 'g')) = ANY(%s)", (new, user, names))
    audit.write(cur, "brand_sku", bs_name, {"sku_prefix": old}, {"sku_prefix": new}, by=user)
    audit.write_many(cur, "item_master", [(fid, {"sku": sku}, {"sku": nsku}) for fid, sku, nsku, _ in items], by=user)
    conn.commit()
    log(f"[BRAND-SKU] {user} changed the SKU prefix of '{bs_name}' {old} -> {new}: {len(items)} Item Master products, "
        f"{len(ct)} Competitor table rows")
    return res, None


def _shopify_rename(job, user):
    """Background: the new SKU on each Shopify variant (product found by shopify_id, else by the OLD SKU)."""
    import item_edit
    import shopify_create as sc
    st = _rename
    try:
        if not (sc.SHOP and sc.TOKEN):
            st["error"] = "SHOPIFY_SHOP / SHOPIFY_API_TOKEN not set -> Shopify SKUs not changed"
            return
        for fid, old_sku, new_sku, sid in job:
            try:
                found = item_edit._find_in_shopify(sc, old_sku, sid)
                if not found:
                    found = item_edit._find_in_shopify(sc, new_sku, "")       # already changed (e.g. 2nd try)
                    if found:
                        st["done"] += 1
                        continue
                    st["not_found"].append(old_sku)
                    continue
                r = sc.shopify_rest("PUT", f"variants/{found[1]}.json", {"variant": {"id": found[1], "sku": new_sku}})
                if r.ok:
                    st["done"] += 1
                else:
                    st["failed"].append(f"{old_sku}: HTTP {r.status_code} {r.text[:80]}")
            except Exception as ex:
                st["failed"].append(f"{old_sku}: {str(ex)[:80]}")
            time.sleep(0.6)                                                   # Shopify: 2 calls a second
    finally:
        st["running"] = False
        st["finished"] = time.strftime("%Y-%m-%d %H:%M:%S")
        log(f"[BRAND-SKU] Shopify SKUs {st.get('old')} -> {st.get('new')}: {st['done']} changed, "
            f"{len(st['not_found'])} not in Shopify, {len(st['failed'])} failed")


@brand_sku_bp.post("/brand-sku/prefix")
def brand_sku_prefix():
    """Item Master -> Brands -> pencil (super admins). Body: {brand, sku_prefix, save}. save false = preview only."""
    from auth import is_super_admin
    if not is_super_admin():
        log(f"[BRAND-SKU] Prefix change refused: {g.get('user')} is not a super admin")
        return jsonify({"ok": False, "error": "Only a super admin can change an SKU prefix."}), 403
    body = request.get_json(silent=True) or {}
    save = bool(body.get("save"))
    if save and _rename.get("running"):
        return jsonify({"ok": False, "error": "The last prefix change is still being sent to Shopify - "
                                              "try again in a few minutes."}), 409
    conn = _hooks["connect"]()
    try:
        res, err = prefix_change(conn, body.get("brand"), body.get("sku_prefix"), g.get("user"), save)
    except Exception as ex:
        conn.rollback()
        log(f"[BRAND-SKU] Prefix change ERROR: {ex}")
        return jsonify({"ok": False, "error": str(ex)[:200]}), 500
    finally:
        conn.close()
    if err:
        return jsonify({"ok": False, "error": err}), 409
    job = res.pop("shopify")
    if save and job:
        import threading
        _rename.clear()
        _rename.update(running=True, brand=res["brand"], old=res["old"], new=res["new"], total=len(job), done=0,
                       not_found=[], failed=[], started=time.strftime("%Y-%m-%d %H:%M:%S"), by=g.get("user"))
        threading.Thread(target=_shopify_rename, args=(job, g.get("user")), daemon=True).start()
    return jsonify({"ok": True, "saved": save, **res})


@brand_sku_bp.get("/brand-sku/prefix/status")
def brand_sku_prefix_status():
    """Shopify part of the last SKU prefix change."""
    if not can("brands.view"):
        return jsonify({"error": "Your role does not allow this."}), 403
    return jsonify(_rename)


# ============================================================ SECTION 5: hooks (called once from app.py)
def init(connect, read_airtable, brands_table, brands_name_field, run_secret=""):
    """connect() -> Postgres connection; read_airtable(table, params) -> Airtable records (app.at_list)."""
    _hooks.update(connect=connect, read_airtable=read_airtable, brands_table=brands_table,
                  brands_name_field=brands_name_field, run_secret=run_secret)
    log(f"[BRAND-SKU] Linked to app.py: Airtable '{brands_table}' ({brands_name_field}, {F_PREFIX}, {F_NEXT}) "
        f"-> table brand_sku")
