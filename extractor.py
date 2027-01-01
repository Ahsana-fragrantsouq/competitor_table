"""
Perfume photo extractor - inside this website (database v2, step 6c)
===================================================================
(2026-12-10, user: "next do perfume photo extractor" ... "i want that exact perfume extractor to bring without
 changing anything in that" ... "same app (your first option). but i want also to bring all the datas saved in
 perfume extractor")

This is the separate "Perfume Photo Extractor" app (GitHub Perfume_Photo_Extractor) moved into this website.
The screens, buttons and steps are the same (camera page on the phone, items list with corrections, Saved data,
Search, Generate SKU, Export Excel, "Install app"). What changed is only where things are saved - the design's
new tables (design "FragrantSouq Platform Database v2", 25 Nov 2026, area "extractor"):

    old app table        new table
    (one photo)          extractor.batches       one uploaded shelf photo: shop, photo link, AI model, who
    recorded_items       extractor.items.raw     what the AI read, kept next to the corrected values
    master_table         extractor.items         saved = TRUE: the corrected values, match to our products
    corrections          extractor.corrections   every field a person fixed (fed back into the AI prompt)
    shop name (text)     competitor.shops        kind 'physical': "Shop 3" and "Shop3" are ONE shop

  - Concentration uses the Item Master "Type" choices (core.option_values, field 'type') with their synonyms,
    so "Edp" / "Eau de Parfum" are saved as EDP. Condition uses field 'condition' (Sealed, Tester, Used, Unknown).
  - Each saved item is checked against our products (core.products): "in catalog" or "new".
  - Generate SKU (user 2026-12-10: "Same as Create a new item"): the SKU comes from Brand SKU (one counter for the
    whole website) and the product is saved exactly like Item Master -> "Create a new item" (item_create.py):
    it shows in Item Master, gets a Competitor table row and a Change history entry. Source = photo_extractor.
    Admins only, like "Create a new item".
  - Logins: the website's own login (no separate extractor users any more).

Pages (log in first):
  /extractor/            computer page (upload photos, correct, save)    phones go to /extractor/m/
  /extractor/m/          phone camera app (can be installed like an app)
  /extractor/data        Saved data (Master Table, Recorded Items, Corrections Log, Export Excel)
  /extractor/m/data      Saved data on the phone
  /extractor/search      search saved items                              /extractor/m/search on the phone

Render settings needed: ANTHROPIC_API_KEY (the AI that reads the photos), CLOUDINARY_CLOUD_NAME,
CLOUDINARY_API_KEY, CLOUDINARY_API_SECRET (where the photos are kept). EXTRACTOR_MODEL changes the AI model.
The one-time copy of the old app's data is in newdb.py SECTION 3j (/newdb-extractor/test|run).
"""
import base64
import hashlib
import io
import json
import os
import re
import threading
import time
import unicodedata
from datetime import datetime, timezone
from functools import wraps

import psycopg2
import psycopg2.extras
import requests
from flask import Blueprint, g, jsonify, redirect, render_template, request, send_file

extractor_bp = Blueprint("extractor", __name__, url_prefix="/extractor",
                         template_folder="extractor_templates",
                         static_folder="extractor_static", static_url_path="/static")

_hooks = {}                                   # filled by init(connect=...) at the end of app.py

# same model as the old app (it worked there); Render env EXTRACTOR_MODEL changes it
MODEL = os.environ.get("EXTRACTOR_MODEL", "claude-sonnet-5")
ALLOWED_EXTENSIONS = {"png", "jpg", "jpeg", "webp"}
FIELDS = ["brand", "name", "size", "concentration", "gender", "condition"]
# item field on the screen -> column in extractor.items
COLUMN = {"brand": "brand_text", "name": "name", "size": "size_label", "concentration": "concentration",
          "gender": "gender", "condition": "condition"}
GENDERS = {"men": "Men", "male": "Men", "women": "Women", "female": "Women", "w": "Women", "unisex": "Unisex"}
CONDITIONS = ["Sealed", "Tester", "Used", "Unknown"]


def log(*a):
    """Print to the Render log (lines start with [EXTRACTOR])."""
    print(*a, flush=True)


def init(connect):
    _hooks["connect"] = connect


def _conn():
    return _hooks["connect"]()


def is_phone():
    """True when the request comes from a phone (Android / iPhone / iPod)."""
    ua = (request.headers.get("User-Agent") or "").lower()
    return any(k in ua for k in ("android", "iphone", "ipod")) and "ipad" not in ua


def is_admin():
    """Role management (2026-12-11; 2026-12-31: View / Create / Edit / Delete separately): every page needs
    'extractor.view'; uploading = extractor.create, SKUs = extractor.edit, deleting = extractor.delete (auth.PATH_PERMISSIONS).
    (Admin / Main admin have it; tick it for other roles on Settings -> Role management)."""
    from auth import can
    return can("extractor.view")


@extractor_bp.before_request
def admins_only_everywhere():
    """TEST SITE (2026-12-11, user: "perfume extractor visible only for admins"): every extractor page and
    button is for admins only. The login check (auth.py) runs first; the phone-app files (OPEN_PATHS) stay open
    because the phone fetches them without the login cookie."""
    if request.path in OPEN_PATHS or is_admin():
        return None
    log(f"[EXTRACTOR] Refused: {g.get('user')} is not an admin ({request.path})")
    if request.method == "GET" and "/api/" not in request.path and "/admin/" not in request.path:
        return ("<!doctype html><meta name='viewport' content='width=device-width, initial-scale=1'>"
                "<body style='font-family:system-ui,sans-serif;padding:30px'><h2>Photo extractor</h2>"
                "<p>Your role does not allow the photo extractor. Ask an admin (Settings &rarr; Role management).</p><p><a href='/'>Back</a></p></body>", 403)
    return jsonify({"error": "Your role does not allow the photo extractor."}), 403


def admin_only(view):
    @wraps(view)
    def wrapped(*a, **k):
        if not is_admin():
            log(f"[EXTRACTOR] Refused: {g.get('user')} is not an admin ({request.path})")
            return jsonify({"error": "Your role does not allow this."}), 403
        return view(*a, **k)
    return wrapped


def current_user(cur):
    """Logged-in user if it is in ops.users (uploaded_by / saved_by point there), else None."""
    user = g.get("user")
    if not user:
        return None
    cur.execute("SELECT username FROM ops.users WHERE username = %s", (user,))
    row = cur.fetchone()
    return row[0] if row else None


# ============================================================ SECTION 2: cleaning values (design rules)
def text(v):
    v = (v if v is not None else "")
    v = str(v).strip()
    return v or None


def shop_key(name):
    """'Shop 3' and 'Shop3' and 'shop-3' -> 'shop3' (design: one physical shop)."""
    return re.sub(r"[^a-z0-9]", "", (name or "").lower())


def shop_code(cur, name):
    """The competitor.shops row (kind 'physical') for this shop name; made on first use. Returns its code."""
    name = text(name)
    if not name:
        return None
    key = shop_key(name)
    cur.execute("""SELECT code FROM competitor.shops
                   WHERE kind = 'physical' AND regexp_replace(lower(name), '[^a-z0-9]', '', 'g') = %s
                   ORDER BY code LIMIT 1""", (key,))
    row = cur.fetchone()
    if row:
        return row[0]
    code = ("ph_" + (key or "shop"))[:40]
    cur.execute("""INSERT INTO competitor.shops (code, name, kind, refresh_method, used_for_pricing, has_gtin, sort_order)
                   VALUES (%s, %s, 'physical', 'manual', FALSE, FALSE, 900)
                   ON CONFLICT (code) DO NOTHING""", (code, name))
    log(f"[EXTRACTOR] New physical shop '{name}' -> competitor.shops code {code}")
    return code


class Options:
    """Item Master choices with their synonyms (core.option_values), read once per request."""

    def __init__(self, cur):
        self.map = {}
        cur.execute("SELECT field, value, synonyms FROM core.option_values WHERE active")
        for field, value, synonyms in cur.fetchall():
            for s in [value] + list(synonyms or []):
                self.map.setdefault((field, s.strip().lower()), value)

    def concentration(self, v):
        v = text(v)
        return self.map.get(("type", v.lower()), v) if v else None

    def known_concentration(self, v):
        """The Item Master Type for what the photo says (EDP, EDT, Parfum ...), or None when it is empty or not one
        of the Item Master choices (e.g. "Cologne Concentree") - then the catalog check does not use it."""
        v = text(v)
        return self.map.get(("type", v.lower())) if v else None

    def gender(self, v):
        v = text(v)
        if not v:
            return None
        return GENDERS.get(v.lower()) or GENDERS.get((self.map.get(("category", v.lower())) or "").lower())

    def condition(self, v):
        v = text(v)
        if not v:
            return None
        hit = self.map.get(("condition", v.lower())) or next((c for c in CONDITIONS if c.lower() == v.lower()), None)
        return hit if hit in CONDITIONS else None


def size_ml(label):
    """'100ml' / '100 ml' / '7.5 ML' -> number; anything else (sets, grams) -> None."""
    m = re.fullmatch(r"\s*([0-9]+(?:\.[0-9]+)?)\s*ml\.?\s*", label or "", re.I)
    return float(m.group(1)) if m and 0 < float(m.group(1)) < 100000 else None


def brand_of(cur, brand_text):
    """core.brands (id, name) for a brand as typed: by name or by one of its aliases (case ignored)."""
    b = text(brand_text)
    if not b:
        return None, None
    cur.execute("""SELECT id, name FROM core.brands
                   WHERE name = %s OR lower(%s) = ANY (SELECT lower(a) FROM unnest(aliases) a)
                   ORDER BY (name = %s) DESC LIMIT 1""", (b, b, b))
    row = cur.fetchone()
    if not row:
        # TEST SITE (2026-12-11, user: "even the brand is available why its showing brands not available"):
        # "Penhaligon's" in the photo = "Penhaligons" in Brands. Second try with only letters and digits
        # (apostrophes, spaces, dots, dashes, accents-free text ignored), by name or alias.
        cur.execute("""SELECT id, name FROM core.brands
                       WHERE regexp_replace(lower(name), '[^a-z0-9]', '', 'g') = regexp_replace(lower(%s), '[^a-z0-9]', '', 'g')
                          OR regexp_replace(lower(%s), '[^a-z0-9]', '', 'g') = ANY (
                               SELECT regexp_replace(lower(a), '[^a-z0-9]', '', 'g') FROM unnest(aliases) a)
                       ORDER BY id LIMIT 1""", (b, b))
        row = cur.fetchone() if re.sub(r"[^a-z0-9]", "", b.lower()) else None
    return (row[0], row[1]) if row else (None, None)


def clean_fields(cur, opts, item):
    """Screen item {brand, name, ...} -> column values for extractor.items (design rules applied)."""
    brand_id, _ = brand_of(cur, item.get("brand"))
    size = text(item.get("size"))
    return {"brand_text": text(item.get("brand")), "brand_id": brand_id, "name": text(item.get("name")),
            "size_label": size, "size_ml": size_ml(size), "concentration": opts.concentration(item.get("concentration")),
            "gender": opts.gender(item.get("gender")), "condition": opts.condition(item.get("condition"))}


# ============================================================ SECTION 3: "already in our catalog?"
def _norm(v):
    return (v or "").strip().lower()


def _norm_size(v):
    return (v or "").replace(" ", "").lower()


def _key(v):
    """Letters and digits only, small letters, accents removed: "Angels' Share" = "Angels Share",
    "Delina La Rosée" = "Delina La Rosee", "Moonlight" = "Moon Light", "Kologne, Shield" = "Kologne Shield"."""
    v = unicodedata.normalize("NFKD", v or "")
    v = "".join(ch for ch in v if not unicodedata.combining(ch))
    return re.sub(r"[^a-z0-9]", "", v.lower())


def _name_key(name, brand_words):
    """Perfume name for the catalog check: words of the brand at the START are left out (at least one word stays),
    so "De Marly Pegasus" (brand Parfums de Marly) = "Pegasus" and "Afnan 9pm" (brand Afnan) = "9pm"."""
    words = (name or "").split()
    while len(words) > 1 and _key(words[0]) in brand_words:
        words = words[1:]
    return _key(" ".join(words))


# Same concentration written in different ways in our catalog / by the AI (compared with _key)
SAME_CONCENTRATION = {"eaudeparfum": "edp", "eaudetoilette": "edt", "eaudecologne": "edc", "cologne": "edc",
                      "cologn": "edc", "extrait": "extraitdeparfum", "parfumextrait": "extraitdeparfum"}


def _conc_key(v):
    k = _key(v)
    return SAME_CONCENTRATION.get(k, k)


def find_match(cur, brand, name, size, condition=None, concentration=None):
    """Brand + perfume name + size (+ concentration), tester picked by condition, against core.products.
    Returns (product id, sku, product name) or (None, None, None).
    TEST SITE (2026-12-14, user: "fix H3 and H4 in the extractor matching"):
      H4: names are compared on letters and digits only (apostrophes, commas, spaces, accents and the brand's own
          words at the start ignored), so "Angels' Share" finds our "Angels Share".
      H3: concentration counts too. `concentration` = the Item Master Type the photo shows (EDP / EDT / Parfum ...,
          None when not known). Known: only products with that concentration (or with none in our catalog) match,
          so an EDT photo is never linked to our EDP SKU. Not known: when our products with this name + size have
          different concentrations, nothing is picked (it would be a guess)."""
    if not brand or not name or not size:
        return None, None, None
    brand_id, brand_name = brand_of(cur, brand)
    if not brand_id:
        return None, None, None
    cur.execute("""SELECT id, sku, product_name, perfume_name, size_label, is_tester, concentration FROM core.products
                   WHERE brand_id = %s AND status <> 'deleted'""", (brand_id,))
    brand_words = {_key(w) for b in (brand_name, brand) for w in (b or "").split()} - {""}
    target, hits = _name_key(name, brand_words), []
    if not target:
        return None, None, None
    for pid, sku, pname, perfume, size_label, tester, conc in cur.fetchall():
        if _name_key(perfume, brand_words) == target and _norm_size(size_label) == _norm_size(size):
            is_tester = bool(tester) or (sku or "").upper().endswith("T") or "tester" in (pname or "").lower()
            hits.append((pid, sku, pname, is_tester, _conc_key(conc)))
    if not hits:
        return None, None, None
    wanted = _conc_key(concentration)
    if wanted:
        same = [h for h in hits if h[4] == wanted] or [h for h in hits if not h[4]]
        if not same:
            log(f"[EXTRACTOR] Not linked: {brand} {name} {size} is {concentration} in the photo, "
                f"our products with this name + size are {sorted({h[1] for h in hits})} (other concentration)")
            return None, None, None
        hits = same
    elif len({h[4] for h in hits if h[4]}) > 1:
        log(f"[EXTRACTOR] Not linked: {brand} {name} {size} - concentration not known and our products "
            f"{sorted({h[1] for h in hits})} have different ones")
        return None, None, None
    wants_tester = _norm(condition) == "tester"
    # QA FIX D8 (PRODUCTION 2026-12-19, user: "yes start step 3", same as the test site): a tester and a sealed bottle are two different products. Before,
    # a tester in the photo got our SEALED product's SKU when we have no tester of it (and the other way round).
    # Now it stays "new" and Generate SKU can make the right one. Used / Unknown: as before (normal product first).
    chosen = next((h for h in hits if h[3] == wants_tester), None)
    if not chosen and _norm(condition) in ("tester", "sealed"):
        log(f"[EXTRACTOR] Not linked: {brand} {name} {size} is {condition} in the photo, we only have "
            f"{sorted({h[1] for h in hits if h[1]})} ({'sealed' if wants_tester else 'tester'})")
        return None, None, None
    chosen = chosen or hits[0]
    return chosen[0], chosen[1], chosen[2]


def build_fallback_product_name(item):
    """Name shown for an item that is not in our catalog (same as the old app)."""
    parts = [item.get("brand"), item.get("name"), item.get("size"), item.get("concentration"), item.get("gender")]
    parts = [p.strip() for p in parts if p and str(p).strip()]
    if not parts:
        return None
    suffix = "Tester" if (item.get("condition") or "").strip().lower() == "tester" else "Perfume"
    return " ".join(parts + [suffix])


# ============================================================ SECTION 4: saving into the new tables
def save_batch(cur, shop_name, photo_url, items, user, opts, uploaded_at=None, status="extracted"):
    """One photo = one batch; each item the AI read = one row in extractor.items (raw = exactly what it read).
    Returns (batch id, [item ids])."""
    cur.execute("""INSERT INTO extractor.batches (shop_code, shop_name_raw, photo_url, ai_model, status, uploaded_by,
                                                  uploaded_at)
                   VALUES (%s, %s, %s, %s, %s, %s, COALESCE(%s, now())) RETURNING id""",
                (shop_code(cur, shop_name), text(shop_name), photo_url or "", MODEL, status, user, uploaded_at))
    batch_id = cur.fetchone()[0]
    ids = []
    for item in items:
        ids.append(insert_item(cur, batch_id, item, clean_fields(cur, opts, item)))
    return batch_id, ids


def insert_item(cur, batch_id, raw, f):
    cur.execute("""INSERT INTO extractor.items (batch_id, raw, brand_text, brand_id, name, size_label, size_ml,
                                                concentration, gender, condition)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
                (batch_id, psycopg2.extras.Json(raw), f["brand_text"], f["brand_id"], f["name"], f["size_label"],
                 f["size_ml"], f["concentration"], f["gender"], f["condition"]))
    return cur.fetchone()[0]


# Copied items whose old SKU is not (yet) in Item Master (the old app made those products in the PRODUCTION
# database) are 'unchecked' and still show the old SKU / name, like the old app did (raw _old_sku / _old_product_name).
# im_sku = the shown SKU, only when that product is in Item Master (for the "View link" button, 2026-12-16).
OLD_SKU = "CASE WHEN i.match_status = 'unchecked' THEN i.raw->>'{}' END"
SAVED_SQL = """
SELECT i.id, COALESCE(s.name, b.shop_name_raw) AS shop_name, i.brand_text AS brand, i.name, i.size_label AS size,
       i.concentration, i.gender, i.condition, COALESCE(pm.sku, pc.sku, OLD_SKU) AS sku,
       COALESCE(pm.product_name, pc.product_name, OLD_NAME) AS product_name, NULLIF(b.photo_url, '') AS image_url,
       i.saved_at AS updated_at,
       (SELECT p.sku FROM core.products p WHERE p.sku = COALESCE(pm.sku, pc.sku, OLD_SKU) AND p.status <> 'deleted'
         LIMIT 1) AS im_sku
  FROM extractor.items i
  JOIN extractor.batches b ON b.id = i.batch_id
  LEFT JOIN competitor.shops s ON s.code = b.shop_code
  LEFT JOIN core.products pm ON pm.id = i.matched_product_id
  LEFT JOIN core.products pc ON pc.id = i.created_product_id
 WHERE i.saved {where}
 ORDER BY i.saved_at DESC, i.id DESC
 LIMIT %s""".replace("OLD_SKU", OLD_SKU.format("_old_sku")).replace("OLD_NAME", OLD_SKU.format("_old_product_name"))


def _with_names(rows):
    out = []
    for r in rows:
        r = dict(r)
        if not r.get("product_name"):
            r["product_name"] = build_fallback_product_name(r)
        out.append(r)
    return out


def get_master_items(cur, limit=500):
    """Saved items, shaped like the old master_table rows (the screens did not change)."""
    cur.execute(SAVED_SQL.format(where=""), (limit,))
    return _with_names(cur.fetchall())


def search_master_items(cur, query, limit=100):
    like = f"%{query}%"
    cur.execute(SAVED_SQL.format(where=f"""AND (i.brand_text ILIKE %s OR i.name ILIKE %s
                                          OR COALESCE(pm.sku, pc.sku, {OLD_SKU.format('_old_sku')}) ILIKE %s
                                          OR COALESCE(pm.product_name, pc.product_name,
                                                      {OLD_SKU.format('_old_product_name')}) ILIKE %s)"""),
                (like, like, like, like, limit))
    return _with_names(cur.fetchall())


def get_recorded_items(cur, limit=500):
    """Everything the AI read (raw), shaped like the old recorded_items rows."""
    cur.execute("""SELECT i.id, COALESCE(s.name, b.shop_name_raw) AS shop_name, i.raw->>'brand' AS brand,
                          i.raw->>'name' AS name, i.raw->>'size' AS size, i.raw->>'concentration' AS concentration,
                          i.raw->>'gender' AS gender, i.raw->>'condition' AS condition, b.uploaded_at AS created_at
                     FROM extractor.items i
                     JOIN extractor.batches b ON b.id = i.batch_id
                     LEFT JOIN competitor.shops s ON s.code = b.shop_code
                    WHERE NOT (i.raw ? '_copy_of')
                    ORDER BY b.uploaded_at DESC, i.id
                    LIMIT %s""", (limit,))
    return [dict(r) for r in cur.fetchall()]


def get_all_corrections(cur, limit=500):
    cur.execute("""SELECT c.id, COALESCE(s.name, b.shop_name_raw) AS shop_name,
                          trim(COALESCE(i.brand_text, '') || ' ' || COALESCE(i.name, '')) AS item_context,
                          c.field AS field_name, c.original_value, c.corrected_value, c.corrected_at AS created_at
                     FROM extractor.corrections c
                     JOIN extractor.items i ON i.id = c.item_id
                     JOIN extractor.batches b ON b.id = i.batch_id
                     LEFT JOIN competitor.shops s ON s.code = b.shop_code
                    ORDER BY c.corrected_at DESC, c.id DESC
                    LIMIT %s""", (limit,))
    return [dict(r) for r in cur.fetchall()]


# ============================================================ SECTION 5: the AI (same as the old app)
EXTRACTION_PROMPT_BASE = """You are looking at a photo of perfumes/fragrances taken inside a shop.

Identify every distinct perfume/fragrance bottle or box you can see in the image.
For each item, extract as much of the following as you can confidently determine from the image:

- brand (e.g. "Dior", "Chanel")
- name (e.g. "Sauvage", "Bleu de Chanel")
- size (e.g. "100ml", "50ml") — include unit
- concentration (e.g. "EDP", "EDT", "Parfum", "Cologne") — null if not visible/unclear
- gender ("Men", "Women", "Unisex") — null if unclear
- condition ("Sealed", "Tester", "Used", "Unknown") — best guess from packaging/visual cues
- confidence — your confidence in this item's identification: "high", "medium", or "low"

Respond with ONLY valid JSON, no markdown code fences, no explanation text, in this exact structure:

{
  "items": [
    {
      "brand": "...",
      "name": "...",
      "size": "...",
      "concentration": "...",
      "gender": "...",
      "condition": "...",
      "confidence": "..."
    }
  ]
}

If you cannot identify any items at all, return {"items": []}.
Do not guess wildly — if a field is not determinable from the image, use null for that field rather than inventing a value.
"""


def build_correction_examples_text(shop_name, limit=15):
    """Recent corrections at this shop, added to the AI prompt as examples (design: corrections feed the prompt)."""
    conn = _conn()
    try:
        cur = conn.cursor()
        key = shop_key(shop_name)
        cur.execute("""SELECT trim(COALESCE(i.brand_text, '') || ' ' || COALESCE(i.name, '')), c.field,
                              c.original_value, c.corrected_value
                         FROM extractor.corrections c
                         JOIN extractor.items i ON i.id = c.item_id
                         JOIN extractor.batches b ON b.id = i.batch_id
                         JOIN competitor.shops s ON s.code = b.shop_code
                        WHERE regexp_replace(lower(s.name), '[^a-z0-9]', '', 'g') = %s
                          AND c.original_value IS DISTINCT FROM c.corrected_value
                        ORDER BY c.corrected_at DESC LIMIT %s""", (key, limit))
        rows = cur.fetchall()
    finally:
        conn.close()
    if not rows:
        return ""
    lines = [f'- For item "{ctx}", field "{field}": previously misread as "{orig}", correct value is "{corr}".'
             for ctx, field, orig, corr in rows]
    return ("\n\nHere are corrections from past photos at this shop — use these as guidance for "
            "similar items, wording, or naming conventions this shop uses:\n" + "\n".join(lines))


def build_extraction_prompt(shop_name):
    try:
        return EXTRACTION_PROMPT_BASE + build_correction_examples_text(shop_name)
    except Exception as e:
        log(f"[EXTRACTOR] Could not load past corrections: {e}")
        return EXTRACTION_PROMPT_BASE


# Two versions of every uploaded photo (same as the old app):
#  - the "AI" copy sent to Claude: 1568px is the most detail Claude can use anyway
#  - the "storage" copy saved to Cloudinary and shown under "View photo": high resolution to zoom into labels
AI_MAX_DIMENSION = 1568
AI_START_QUALITY = 85
STORAGE_MAX_DIMENSION = 4000
STORAGE_START_QUALITY = 95
STORAGE_MAX_BYTES = 9 * 1024 * 1024          # under Cloudinary's 10MB free-plan file limit
MAX_BASE64_BYTES = 10 * 1024 * 1024


def compress_image(image_bytes, max_dimension, start_quality, max_bytes=None):
    """Fix phone rotation, shrink to max_dimension (never enlarge), save as JPEG; lower quality only if too big."""
    from PIL import Image, ImageOps
    import pillow_heif
    pillow_heif.register_heif_opener()       # iPhone HEIC photos, also when they are named .jpg
    img = Image.open(io.BytesIO(image_bytes))
    img = ImageOps.exif_transpose(img)
    img = img.convert("RGB")
    if max(img.size) > max_dimension:
        img.thumbnail((max_dimension, max_dimension), Image.LANCZOS)
    quality = start_quality
    while True:
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=quality, optimize=True)
        data = buf.getvalue()
        if not (max_bytes is not None and len(data) > max_bytes) or quality <= 60:
            log(f"[EXTRACTOR] Photo {img.size[0]}x{img.size[1]}, quality {quality}, {len(data) / 1024:.0f} KB")
            return data, "image/jpeg"
        quality -= 5


def extract_json(raw_text):
    raw_text = raw_text.strip()
    raw_text = re.sub(r"^```(json)?", "", raw_text).strip()
    raw_text = re.sub(r"```$", "", raw_text).strip()
    return json.loads(raw_text)


def upload_photo(image_bytes, folder="perfume_extractor"):
    """Photo -> Cloudinary (same folder as the old app). Returns the https link, or None (never blocks saving)."""
    cloud, key, secret = (os.environ.get(k) for k in ("CLOUDINARY_CLOUD_NAME", "CLOUDINARY_API_KEY",
                                                       "CLOUDINARY_API_SECRET"))
    if not (cloud and key and secret):
        log("[EXTRACTOR] Cloudinary not set up on Render -> photo not kept, image_url empty")
        return None
    ts = str(int(time.time()))
    signature = hashlib.sha1(f"folder={folder}&timestamp={ts}{secret}".encode()).hexdigest()
    try:
        r = requests.post(f"https://api.cloudinary.com/v1_1/{cloud}/image/upload",
                          data={"api_key": key, "timestamp": ts, "folder": folder, "signature": signature},
                          files={"file": ("photo.jpg", image_bytes, "image/jpeg")}, timeout=60)
        r.raise_for_status()
        url = r.json().get("secure_url")
        log(f"[EXTRACTOR] Photo saved: {url}")
        return url
    except Exception as e:
        log(f"[EXTRACTOR] Photo upload failed: {e}")
        return None


# QA FIX D13 (2026-12-16, user: "deleted photos no need to save in cloudinary"): when the last item of a photo is
# deleted (Saved data -> Recorded Items, or the Cancel button), the photo is deleted from Cloudinary too.
# ONLY photos uploaded on THIS website. Never the photos copied from the old app (batches.uploaded_by is empty): the
# old app is still in use and shows the same files.
def photo_public_id(url, uploaded_at):
    """Cloudinary name of a photo this website may delete, else None: our account, folder perfume_extractor, and
    uploaded to Cloudinary at the time the photo was saved here (the number after /v in the link, 1 day margin)."""
    m = re.fullmatch(r"https://res\.cloudinary\.com/([^/]+)/image/upload/v(\d+)/(perfume_extractor/[\w-]+)\.\w+", url or "")
    if not m or m.group(1) != os.environ.get("CLOUDINARY_CLOUD_NAME"):
        return None
    return m.group(3) if abs(int(m.group(2)) - uploaded_at.timestamp()) <= 86400 else None


def remove_empty_batches(cur, batch_ids):
    """Photos (batches) uploaded here that have no item left -> row deleted. Returns the Cloudinary names to delete
    AFTER the commit. A photo another batch still uses is kept."""
    cur.execute("""DELETE FROM extractor.batches b
                    WHERE b.id = ANY(%s) AND b.uploaded_by IS NOT NULL
                      AND NOT EXISTS (SELECT 1 FROM extractor.items i WHERE i.batch_id = b.id)
                RETURNING b.photo_url, b.uploaded_at""", (list(batch_ids),))
    gone = cur.fetchall()
    cur.execute("SELECT photo_url FROM extractor.batches WHERE photo_url = ANY(%s)", ([u for u, _ in gone],))
    still_used = {r[0] for r in cur.fetchall()}
    return sorted({pid for pid in (photo_public_id(u, t) for u, t in gone if u not in still_used) if pid})


def delete_photos(public_ids):
    """Delete photos from Cloudinary in the background (the page does not wait). A failure is only logged."""
    cloud, key, secret = (os.environ.get(k) for k in ("CLOUDINARY_CLOUD_NAME", "CLOUDINARY_API_KEY",
                                                       "CLOUDINARY_API_SECRET"))
    if not public_ids or not (cloud and key and secret):
        return

    def job():
        for pid in public_ids:
            ts = str(int(time.time()))
            sign = hashlib.sha1(f"invalidate=true&public_id={pid}&timestamp={ts}{secret}".encode()).hexdigest()
            try:
                r = requests.post(f"https://api.cloudinary.com/v1_1/{cloud}/image/destroy",
                                  data={"public_id": pid, "invalidate": "true", "timestamp": ts, "api_key": key,
                                        "signature": sign}, timeout=30)
                r.raise_for_status()
                log(f"[EXTRACTOR] Photo {pid} deleted from Cloudinary: {r.json().get('result')}")
            except Exception as e:
                log(f"[EXTRACTOR] Photo {pid} NOT deleted from Cloudinary: {type(e).__name__}")
    threading.Thread(target=job, daemon=True, name="extractor-photos").start()


def list_cloudinary_photos(folder="perfume_extractor"):
    """Every photo in the Cloudinary folder: [(https link, upload time)]. Read only. [] if Cloudinary is not set up."""
    cloud, key, secret = (os.environ.get(k) for k in ("CLOUDINARY_CLOUD_NAME", "CLOUDINARY_API_KEY",
                                                       "CLOUDINARY_API_SECRET"))
    if not (cloud and key and secret):
        return None
    out, cursor = [], None
    while True:
        params = {"prefix": folder + "/", "max_results": 500, "type": "upload"}
        if cursor:
            params["next_cursor"] = cursor
        r = requests.get(f"https://api.cloudinary.com/v1_1/{cloud}/resources/image", params=params,
                         auth=(key, secret), timeout=60)
        r.raise_for_status()
        data = r.json()
        for res in data.get("resources", []):
            t = datetime.fromisoformat(res["created_at"].replace("Z", "+00:00"))
            out.append((res["secure_url"], t))
        cursor = data.get("next_cursor")
        if not cursor:
            return out


# ============================================================ SECTION 6: pages
# TEST SITE (2026-12-14, user: "change the theme as competitor system"): the 3 computer screens (upload, Search,
# Saved items) get the Competitor table's dark colours (extractor_templates/extractor/_theme.html) and its menu bar.
def _nav():
    """Menu bar of the Competitor table pages + its CSS (the page still opens when the menu numbers cannot be read)."""
    import competitors_page                                  # imported here = no import loop
    counts = {}
    try:
        conn = _conn()
        try:
            counts = competitors_page.tab_counts(conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor))
        finally:
            conn.close()
    except Exception as e:
        log(f"[EXTRACTOR] menu counts not read: {e}")
    return {"nav_html": competitors_page.render_nav("extractor", None, counts), "nav_css": competitors_page.NAV_CSS}


@extractor_bp.route("/")
def index():
    # 2026-12-31: a role that may not upload photos starts at the saved data
    from auth import can
    if not can("extractor.create"):
        return redirect("/extractor/m/data" if is_phone() else "/extractor/data")
    # Phones open the camera-first app; add ?desktop=1 to force the normal page.
    if is_phone() and request.args.get("desktop") != "1":
        return redirect("/extractor/m/")
    return render_template("extractor/index.html", **_nav())


@extractor_bp.route("/m/")
def phone_app():
    from auth import can
    if not can("extractor.create"):                         # 2026-12-31: no camera page without the Create tick
        return redirect("/extractor/m/data")
    return render_template("extractor/m_app.html")


@extractor_bp.route("/m/search")
def phone_search():
    return render_template("extractor/m_search.html")


@extractor_bp.route("/search")
def search_page():
    return render_template("extractor/search.html", **_nav())


@extractor_bp.route("/m/data")
def phone_data():
    import auth
    conn = _conn()
    try:
        master_items = get_master_items(conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor))
    except Exception as e:
        return f"Database error: {e}", 502
    finally:
        conn.close()
    # PRODUCTION (2026-12-19, user: "in mobile photo extractor app view link is not there"): can_view -> View link (same rule as /data)
    return render_template("extractor/m_data.html", master_items=master_items,
                           can_view=auth.allowed(auth.needed_permission("GET", "/item-master")))


@extractor_bp.route("/data")
def admin_data():
    import auth
    conn = _conn()
    try:
        cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        master_items, recorded_items, corrections = (get_master_items(cur), get_recorded_items(cur),
                                                     get_all_corrections(cur))
    except Exception as e:
        return f"Database error: {e}", 502
    finally:
        conn.close()
    return render_template("extractor/admin_data.html", master_items=master_items, recorded_items=recorded_items,
                           corrections=corrections, can_view=auth.allowed(auth.needed_permission("GET", "/item-master")),   # D9: same rule as the page
                           **_nav())


# ============================================================ SECTION 7: actions behind the buttons
@extractor_bp.route("/api/field-options")
def api_field_options():
    """Choices for Concentration / Gender / Condition: Item Master choices + every value used before.
    Brand: every brand of our Brands list (core.brands)."""
    conn = _conn()
    try:
        cur = conn.cursor()
        out = {}
        for field, column, fixed in (("concentration", "concentration", None), ("gender", "gender", ["Men", "Women", "Unisex"]),
                                     ("condition", "condition", CONDITIONS)):
            values = set(fixed or [])
            if field == "concentration":
                cur.execute("SELECT value FROM core.option_values WHERE field = 'type' AND active")
                values |= {r[0] for r in cur.fetchall()}
            cur.execute(f"SELECT DISTINCT {column} FROM extractor.items WHERE COALESCE({column}, '') <> ''")
            values |= {r[0] for r in cur.fetchall()}
            out[field] = sorted(values, key=str.lower)[:200]
        # (2026-12-15, user: "in photo extractor scanning result before saving add Option for selecting
        # brand from list instead of typing"): all our brands, for the list next to the Brand box
        cur.execute("SELECT name::text FROM core.brands WHERE btrim(name::text) <> ''")
        out["brand"] = sorted((r[0] for r in cur.fetchall()), key=str.lower)
        return jsonify(out), 200
    except Exception as e:
        return jsonify({"error": str(e)}), 502
    finally:
        conn.close()


@extractor_bp.route("/api/shop-names")
def api_shop_names():
    """Physical shops, most recently used first (upload page's Shop name list)."""
    conn = _conn()
    try:
        cur = conn.cursor()
        cur.execute("""SELECT s.name FROM competitor.shops s LEFT JOIN extractor.batches b ON b.shop_code = s.code
                        WHERE s.kind = 'physical' GROUP BY s.code, s.name
                        ORDER BY max(b.uploaded_at) DESC NULLS LAST LIMIT 200""")
        return jsonify({"shop_names": [r[0] for r in cur.fetchall()]}), 200
    except Exception as e:
        return jsonify({"error": str(e)}), 502
    finally:
        conn.close()


@extractor_bp.route("/extract", methods=["POST"])
def extract():
    """Photo + shop name -> Claude reads the perfumes -> saved as a batch (raw) -> items back to the screen."""
    if "photo" not in request.files:
        return jsonify({"error": "No photo file provided. Use form field name 'photo'."}), 400
    photo = request.files["photo"]
    shop_name = request.form.get("shop_name", "").strip()
    if photo.filename == "":
        return jsonify({"error": "No photo selected."}), 400
    if not shop_name:
        return jsonify({"error": "shop_name is required."}), 400
    if "." not in photo.filename or photo.filename.rsplit(".", 1)[1].lower() not in ALLOWED_EXTENSIONS:
        return jsonify({"error": f"Unsupported file type. Allowed: {', '.join(ALLOWED_EXTENSIONS)}"}), 400

    # PRODUCTION (2026-12-14, user showed "Error: 'typing.Union' object has no attribute '__discriminator__'"):
    # the production server runs Python 3.14, which the old Claude library 0.40.0 cannot handle -> requirements
    # now pin anthropic==0.72.1 (first version with the Python 3.14 fix). Nothing else changed here.
    import anthropic
    raw_text = None
    try:
        image_bytes = photo.read()
        try:
            compressed, media_type = compress_image(image_bytes, AI_MAX_DIMENSION, AI_START_QUALITY,
                                                    MAX_BASE64_BYTES * 3 // 4)
            storage_bytes, _ = compress_image(image_bytes, STORAGE_MAX_DIMENSION, STORAGE_START_QUALITY,
                                              STORAGE_MAX_BYTES)
        except Exception:
            return jsonify({"error": "This file couldn't be read as an image. This can happen if a phone saved it in "
                                     "a format that isn't quite standard JPEG/PNG despite the file extension — try "
                                     "re-saving or re-exporting the photo and uploading it again."}), 400
        client = anthropic.Anthropic(api_key=os.environ.get("ANTHROPIC_API_KEY"))
        message = client.messages.create(
            model=MODEL, max_tokens=8000,
            messages=[{"role": "user", "content": [
                {"type": "image", "source": {"type": "base64", "media_type": media_type,
                                             "data": base64.standard_b64encode(compressed).decode("utf-8")}},
                {"type": "text", "text": build_extraction_prompt(shop_name)}]}])
        # the answer is the first TEXT part (newer models can put a 'thinking' part before it)
        raw_text = next((b.text for b in message.content if getattr(b, "type", "") == "text"), "")
        if message.stop_reason == "max_tokens":
            return jsonify({"error": "Response was cut off because too many items were detected in one photo. "
                                     "Try taking a closer photo covering fewer items at once.",
                            "raw_response": raw_text}), 502
        if message.stop_reason == "refusal":
            return jsonify({"error": "The AI declined to read this photo. Try another photo."}), 502
        items = extract_json(raw_text).get("items", [])
        log(f"[EXTRACTOR] {g.get('user')}: Claude found {len(items)} item(s) for shop '{shop_name}'")
        image_url = upload_photo(storage_bytes)

        # saved at once, BEFORE any correction: "as the AI saw it" (old recorded_items). Each item gets its id,
        # which the screen sends back unchanged on Save.
        batch_id = None
        try:
            conn = _conn()
            try:
                cur = conn.cursor()
                batch_id, ids = save_batch(cur, shop_name, image_url, items, current_user(cur), Options(cur))
                conn.commit()
                for item, item_id in zip(items, ids):
                    item["id"] = item_id
                log(f"[EXTRACTOR] Batch {batch_id}: {len(ids)} item(s) saved (raw)")
            finally:
                conn.close()
        except Exception as e:
            log(f"[EXTRACTOR] Warning: could not save the batch now (saved on Save instead): {e}")

        return jsonify({"shop_name": shop_name, "item_count": len(items), "items": items, "image_url": image_url,
                        "batch_id": batch_id}), 200                     # batch_id: for the Cancel button
    except json.JSONDecodeError:
        return jsonify({"error": "Model did not return valid JSON.", "raw_response": raw_text}), 502
    except anthropic.APIError as e:
        return jsonify({"error": f"Anthropic API error: {e}"}), 502
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@extractor_bp.route("/discard", methods=["POST"])
def discard():
    """Cancel button under a scan result. (2026-12-16, user: "at right add cancel button option to discard
    entire image and result"): the photo (also in Cloudinary) and what the AI read are deleted. Items of this photo
    that were already saved stay, and then their photo stays too. Body: {"batch_id"}. Only photos scanned on this
    website (never the ones copied from the old app)."""
    try:
        batch_id = int((request.get_json(silent=True) or {})["batch_id"])
    except (KeyError, ValueError, TypeError):
        return jsonify({"error": "Missing or invalid 'batch_id'"}), 400
    conn = _conn()
    try:
        cur = conn.cursor()
        cur.execute("SELECT 1 FROM extractor.batches WHERE id = %s AND uploaded_by IS NOT NULL FOR UPDATE", (batch_id,))
        if not cur.fetchone():                                           # already discarded (second click, other tab)
            conn.rollback()
            return jsonify({"deleted": 0, "kept": 0, "photos": 0}), 200
        cur.execute("DELETE FROM extractor.items WHERE batch_id = %s AND NOT saved", (batch_id,))
        deleted = cur.rowcount
        cur.execute("SELECT count(*) FROM extractor.items WHERE batch_id = %s", (batch_id,))
        kept = cur.fetchone()[0]
        photos = remove_empty_batches(cur, [batch_id])
        conn.commit()
        delete_photos(photos)
        log(f"[EXTRACTOR] {g.get('user')}: discarded photo {batch_id}: {deleted} item(s) deleted, {kept} saved item(s) kept")
        return jsonify({"deleted": deleted, "kept": kept, "photos": len(photos)}), 200
    except Exception as e:
        conn.rollback()
        return jsonify({"error": str(e)}), 502
    finally:
        conn.close()


@extractor_bp.route("/record", methods=["POST"])
def record():
    """Save: log every corrected field, then save the ticked items with their corrected values + catalog check.
    Body (unchanged): {shop_name, image_url, items: [{original: {...,id}, corrected: {...}, selected: true}]}"""
    data = request.get_json(silent=True)
    if not data:
        return jsonify({"error": "Expected JSON body."}), 400
    shop_name = (data.get("shop_name") or "").strip()
    items = data.get("items", [])
    if not shop_name:
        return jsonify({"error": "shop_name is required."}), 400
    if not isinstance(items, list) or not items:
        return jsonify({"error": "items must be a non-empty list."}), 400
    conn = _conn()
    try:
        cur = conn.cursor()
        # QA FIX D3 + D4 (PRODUCTION 2026-12-19, user: "yes start step 3", same as the test site): an item without a brand is never saved; a brand that is not in
        # our Brands list is only saved after the person said yes ("unknown_brands_ok").
        # Checked before anything is written -> nothing is half saved.
        ticked = [it.get("corrected") or {} for it in items if it.get("selected")]
        no_brand = [c for c in ticked if not text(c.get("brand"))]
        if no_brand:
            names = ", ".join(text(c.get("name")) or "item without a name" for c in no_brand[:5])
            log(f"[EXTRACTOR] {g.get('user')}: not saved - {len(no_brand)} item(s) without a brand")
            return jsonify({"error": f"Select a brand first for: {names}"
                                     + (f" and {len(no_brand) - 5} more" if len(no_brand) > 5 else "")
                                     + ". Nothing was saved."}), 400
        if data.get("unknown_brands_ok") is not True:
            unknown = sorted({b for b in (text(c.get("brand")) for c in ticked) if not brand_of(cur, b)[0]},
                             key=str.lower)
            if unknown:
                log(f"[EXTRACTOR] {g.get('user')}: asked to confirm brand(s) not in our list: {unknown}")
                return jsonify({"error": f"Not in our Brands list: {', '.join(unknown)}. Nothing was saved.",
                                "unknown_brands": unknown}), 409
        user, opts = current_user(cur), Options(cur)
        # items whose batch could not be saved at /extract time -> saved now as one batch
        missing = [it for it in items if not (it.get("original") or {}).get("id")]
        if missing:
            _, ids = save_batch(cur, shop_name, data.get("image_url"), [it.get("original") or {} for it in missing],
                                user, opts)
            for it, item_id in zip(missing, ids):
                it.setdefault("original", {})["id"] = item_id
        corrections = saved = 0
        for it in items:
            original, corrected = it.get("original") or {}, it.get("corrected") or {}
            item_id = int(original["id"])
            for field in FIELDS:                                         # one row per field that changed
                o, c = original.get(field), corrected.get(field)
                if o == c:
                    continue
                cur.execute("""SELECT 1 FROM extractor.corrections WHERE item_id = %s AND field = %s
                                AND original_value IS NOT DISTINCT FROM %s AND corrected_value IS NOT DISTINCT FROM %s""",
                            (item_id, field, o, c))
                if cur.fetchone():                                       # same fix saved before (Save pressed again)
                    continue
                cur.execute("""INSERT INTO extractor.corrections (item_id, field, original_value, corrected_value,
                                                                  corrected_by) VALUES (%s, %s, %s, %s, %s)""",
                            (item_id, field, o, c, user))
                corrections += 1
            if not it.get("selected"):
                continue
            f = clean_fields(cur, opts, corrected)
            pid, sku, _ = find_match(cur, corrected.get("brand"), corrected.get("name"), corrected.get("size"),
                                     corrected.get("condition"),
                                     opts.known_concentration(corrected.get("concentration")))   # H3 (2026-12-14)
            cur.execute("""UPDATE extractor.items SET brand_text = %s, brand_id = %s, name = %s, size_label = %s,
                                  size_ml = %s, concentration = %s, gender = %s, condition = %s,
                                  matched_product_id = %s, match_status = %s,
                                  saved = TRUE, saved_by = %s, saved_at = now()
                            WHERE id = %s""",
                        (f["brand_text"], f["brand_id"], f["name"], f["size_label"], f["size_ml"], f["concentration"],
                         f["gender"], f["condition"], pid, "in_catalog" if pid else "new", user, item_id))
            cur.execute("""UPDATE extractor.batches SET status = 'reviewed'
                            WHERE id = (SELECT batch_id FROM extractor.items WHERE id = %s)""", (item_id,))
            log(f"[EXTRACTOR] Item {item_id} saved: {f['brand_text']} {f['name']} | "
                + (f"in catalog {sku}" if pid else "new (not in our catalog)"))
            saved += 1
        conn.commit()
        log(f"[EXTRACTOR] {g.get('user')}: {saved} item(s) saved, {corrections} correction(s) for '{shop_name}'")
        return jsonify({"shop_name": shop_name, "items_saved": saved, "corrections_logged": corrections}), 200
    except psycopg2.Error as e:
        conn.rollback()
        return jsonify({"error": f"Database error: {e}"}), 502
    except Exception as e:
        conn.rollback()
        return jsonify({"error": str(e)}), 500
    finally:
        conn.close()


@extractor_bp.route("/api/search")
def api_search():
    query = (request.args.get("q") or "").strip()
    if not query:
        return jsonify({"error": "Missing search query. Use ?q=..."}), 400
    conn = _conn()
    try:
        results = search_master_items(conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor), query)
        return jsonify({"query": query, "count": len(results), "results": results}), 200
    except Exception as e:
        return jsonify({"error": str(e)}), 502
    finally:
        conn.close()


@extractor_bp.route("/admin/update-sku", methods=["POST"])
def admin_update_sku():
    """Type a SKU on a saved item = link it to that product of ours (empty = not in our catalog).
    PRODUCTION (2026-12-21, tried on the test site first; user: "when select product matching in list, it take that selected sku like that
    automatically update that name and other details"): the Generate SKU popup sends "fill": true with the picked SKU
    -> brand, name, size, concentration and gender of the item become those of the product (a detail that is empty in
    Item Master keeps what the item had). Condition stays: it is what was seen in the shop. What the AI read stays in
    raw. The new values go back to the screen in "items"."""
    updates = (request.get_json(silent=True) or {}).get("updates", [])
    if not isinstance(updates, list) or not updates:
        return jsonify({"error": "updates must be a non-empty list"}), 400
    conn = _conn()
    try:
        cur = conn.cursor()
        updated, unknown, filled = 0, [], {}
        for u in updates:
            item_id, sku = int(u["id"]), text(u.get("sku"))
            pid = None
            if sku:
                cur.execute("""SELECT id FROM core.products WHERE upper(sku) = upper(%s) AND status <> 'deleted'""",
                            (sku,))
                row = cur.fetchone()
                if not row:
                    unknown.append(sku)
                    continue
                pid = row[0]
            cur.execute("""UPDATE extractor.items SET matched_product_id = %s, match_status = %s,
                                  created_product_id = CASE WHEN %s IS NULL THEN NULL ELSE created_product_id END
                            WHERE id = %s AND saved""", (pid, "in_catalog" if pid else "new", sku, item_id))
            updated += cur.rowcount
            if pid and u.get("fill") is True:
                cur.execute("""UPDATE extractor.items i
                                  SET brand_text = b.name::text, brand_id = p.brand_id,
                                      name = COALESCE(NULLIF(btrim(p.perfume_name), ''), i.name),
                                      size_label = COALESCE(NULLIF(btrim(p.size_label), ''), i.size_label),
                                      size_ml = CASE WHEN NULLIF(btrim(p.size_label), '') IS NULL THEN i.size_ml
                                                     ELSE p.size_ml END,
                                      concentration = COALESCE(NULLIF(btrim(p.concentration), ''), i.concentration),
                                      gender = COALESCE(p.gender, i.gender)
                                 FROM core.products p JOIN core.brands b ON b.id = p.brand_id
                                WHERE i.id = %s AND i.saved AND p.id = %s
                            RETURNING i.brand_text, i.name, i.size_label, i.concentration, i.gender, p.product_name""",
                            (item_id, pid))
                row = cur.fetchone()
                if row:
                    filled[item_id] = dict(zip(("brand", "name", "size", "concentration", "gender", "product_name"), row))
        if unknown:
            conn.rollback()
            return jsonify({"error": "No product with SKU " + ", ".join(unknown) + " in Item Master. Nothing saved."}), 400
        conn.commit()
        log(f"[EXTRACTOR] {g.get('user')}: SKU changed on {updated} item(s)"
            + (f", details taken from Item Master on {len(filled)}" if filled else ""))
        return jsonify({"updated": updated, "items": filled}), 200
    except (KeyError, ValueError, TypeError):
        conn.rollback()
        return jsonify({"error": "Each update needs an integer 'id'"}), 400
    except Exception as e:
        conn.rollback()
        return jsonify({"error": str(e)}), 502
    finally:
        conn.close()


ACCENTS_FROM = "àáâãäåçèéêëìíîïñòóôõöùúûüýÿ"
ACCENTS_TO = "aaaaaaceeeeiiiinooooouuuuyy"


def similar_products(cur, brand, name, size):
    """Products of ours that look like this perfume: same brand + a similar name, the best name first (the same size
    wins between equal names). Used by the Generate SKU popup AND by the check before a new product is made.
    If the brand is not in Brands, the whole product name is compared over all brands. At most 15 products.
    TEST SITE (2026-12-17, user: "dont occur this same error sku matching again"): accents, spaces and signs do not
    matter ("9 PM" = "9pm"), and a longer name in the photo also finds our shorter one ("Rose Eau Intense" -> "Rose").
    Before, the same size came first, so our 125 ml was far down the list for a 100 ml photo."""
    if not (name or "").strip():
        return []
    brand_id, _ = brand_of(cur, brand) if (brand or "").strip() else (None, None)
    v = {"n": name.strip(), "k": _key(name), "s": _norm_size(size), "b": brand_id, "af": ACCENTS_FROM, "at": ACCENTS_TO}
    if brand_id:
        cur.execute("""
            SELECT id, sku, product_name, size_label, is_tester, best
              FROM (SELECT x.*, similarity(nm, n) AS whole,
                           GREATEST(similarity(nm, n), word_similarity(n, nm),
                                    CASE WHEN word_similarity(nm, n) >= 0.6 THEN word_similarity(nm, n) ELSE 0 END,
                                    CASE WHEN ky <> '' AND similarity(ky, %(k)s) >= 0.5 THEN similarity(ky, %(k)s) ELSE 0 END)
                               AS best
                      FROM (SELECT p.id, p.sku, p.product_name, p.size_label, p.is_tester,
                                   translate(lower(p.perfume_name), %(af)s, %(at)s) AS nm,
                                   translate(lower(%(n)s), %(af)s, %(at)s) AS n,
                                   regexp_replace(translate(lower(p.perfume_name), %(af)s, %(at)s), '[^a-z0-9]', '', 'g') AS ky
                              FROM core.products p
                             WHERE p.brand_id = %(b)s AND p.status <> 'deleted') x) y
             WHERE best >= 0.3
             ORDER BY (ky = %(k)s) DESC,
                      best + whole + CASE WHEN lower(replace(coalesce(size_label, ''), ' ', '')) = %(s)s THEN 0.2 ELSE 0 END DESC,
                      (lower(replace(coalesce(size_label, ''), ' ', '')) = %(s)s) DESC, sku
             LIMIT 15""", v)
    else:
        v["n"] = " ".join(x.strip() for x in (brand, name) if x and x.strip())
        cur.execute("""
            SELECT p.id, p.sku, p.product_name, p.size_label, p.is_tester,
                   word_similarity(lower(%(n)s), lower(p.product_name)) AS score
              FROM core.products p
             WHERE p.status <> 'deleted' AND word_similarity(lower(%(n)s), lower(p.product_name)) >= 0.4
             ORDER BY score DESC, (lower(replace(coalesce(p.size_label, ''), ' ', '')) = %(s)s) DESC, p.sku
             LIMIT 15""", v)
    return [{"id": pid, "sku": sku, "product_name": pname, "size": size_label or "",
             "tester": bool(tester) or (sku or "").upper().endswith("T") or "tester" in (pname or "").lower(),
             "same_size": _norm_size(size_label) == _norm_size(size) and bool(size)}
            for pid, sku, pname, size_label, tester, _ in cur.fetchall()]


@extractor_bp.route("/admin/sku-candidates")
@admin_only
def admin_sku_candidates():
    """Products of ours that look like this saved item, for the Generate SKU popup.
    TEST SITE (2026-12-11, user: "when click generate sku opens a popup ... show the list of products matching
    that item and radio button for each product. if click any product apply that product's sku, if there is no
    matching, no click then create new product, sku etc in corresponding item master").
    The list comes from similar_products()."""
    try:
        row_id = int(request.args.get("id", ""))
    except ValueError:
        return jsonify({"error": "Missing or invalid 'id'"}), 400
    conn = _conn()
    try:
        cur = conn.cursor()
        cur.execute("""SELECT brand_text, name, size_label, condition FROM extractor.items WHERE id = %s""", (row_id,))
        row = cur.fetchone()
        if not row:
            return jsonify({"error": "Item not found"}), 404
        brand, name, size, condition = row
        brand = request.args.get("brand") or brand or ""
        name = request.args.get("name") or name or ""
        size = request.args.get("size") or size or ""
        if not name.strip():
            return jsonify({"products": []}), 200
        out = similar_products(cur, brand, name, size)
        return jsonify({"products": out}), 200
    except Exception as e:
        log(f"[EXTRACTOR] sku-candidates failed: {e}")
        return jsonify({"error": str(e)}), 502
    finally:
        conn.close()


@extractor_bp.route("/admin/create-in-airtable", methods=["POST"])   # old link name kept: the screens call it
@admin_only
def admin_create_sku():
    """Generate SKU = "Create a new item" for a saved item that is not in our catalog (user 2026-12-10:
    "Same as Create a new item"). Body: {"id", "brand", "name", "size", "concentration", "gender"}"""
    import audit
    import item_create
    data = request.get_json(silent=True) or {}
    try:
        row_id = int(data["id"])
    except (KeyError, ValueError, TypeError):
        return jsonify({"error": "Missing or invalid 'id'"}), 400
    brand, name = text(data.get("brand")), text(data.get("name"))
    if not brand or not name:
        return jsonify({"error": "Brand and Name are required to generate a SKU."}), 400
    conn = _conn()
    try:
        cur = conn.cursor()
        # QA FIX D7 (2026-12-16, user: "now fix D7 and D10 in test"): Generate SKU twice for the same item (two
        # clicks, two tabs, two people, or the computer and the phone) made TWO products. The item is locked until
        # this save is finished; if it already has a product of ours, that SKU is given back and nothing is made.
        cur.execute("SELECT condition, matched_product_id, created_product_id FROM extractor.items WHERE id = %s FOR UPDATE",
                    (row_id,))
        item = cur.fetchone()
        if not item:
            conn.rollback()
            return jsonify({"error": "This item is not there any more. Reload the page."}), 404
        cur.execute("""SELECT sku FROM core.products WHERE id IN (%s, %s) AND status <> 'deleted' AND sku IS NOT NULL
                        ORDER BY (id = %s) DESC LIMIT 1""", (item[1], item[2], item[1] or 0))   # same order as the list
        has = cur.fetchone()
        if has:
            conn.rollback()
            log(f"[EXTRACTOR] {g.get('user')}: item {row_id} already has SKU {has[0]} -> no new product")
            return jsonify({"sku": has[0], "existing": True}), 200
        opts = Options(cur)
        _, brand_name = brand_of(cur, brand)                      # spelling as in Brands (or an alias of it)
        brand_name = brand_name or brand
        cur.execute("SELECT 1 FROM brand_sku WHERE LOWER(brand) = LOWER(%s)", (brand_name,))
        if not cur.fetchone():
            return jsonify({"error": "no_brand", "message": f"No brand found matching '{brand}'."}), 404
        sku, why = item_create.take_sku(cur, brand_name)
        if not sku:
            conn.rollback()
            return jsonify({"error": "no_prefix", "message": f"Brand '{brand_name}' has no SKU Prefix set."}), 404
        # TEST SITE (2026-12-17, user: "dont occur this same error sku matching again"): no new product while we have a
        # similar one, unless the person saw that product in the list and chose "None of these" (the screen sends the
        # products it showed in "not_these"). Checked after take_sku: that holds the brand's SKU counter, so two
        # people making the same perfume at the same moment cannot both pass. Refused = the SKU number is given back.
        seen = {str(i) for i in (data.get("not_these") if isinstance(data.get("not_these"), list) else [])}
        similar = similar_products(cur, brand, name, text(data.get("size")))
        new_to_person = [p for p in similar if str(p["id"]) not in seen]
        if new_to_person:
            conn.rollback()
            p = new_to_person[0]
            log(f"[EXTRACTOR] {g.get('user')}: no new product for item {row_id}, similar to {p['sku']} '{p['product_name']}'")
            return jsonify({"error": f"No new product made: we already have a similar one, {p['sku']} - {p['product_name']}. "
                                     "Click Generate SKU again and pick it, or pick \"None of these\".",
                            "similar": similar}), 409
        tester = item[0] == "Tester"
        size = re.sub(r"(\d)\s*([A-Za-z]+)$", r"\1 \2", re.sub(r"\s+", " ", text(data.get("size")) or "")) or None
        v = {"brand": brand_name, "perfume_name": name, "size": size,
             "type": opts.concentration(data.get("concentration")), "category": opts.gender(data.get("gender")),
             "product_type": "Tester" if tester else "Perfume"}
        pname = item_create.product_name(v)
        fid = item_create.new_id()
        cur.execute("""INSERT INTO item_master (fi_record_id, source, loaded_at, sku, brand, perfume_name, size, type,
                                                category, product_type, product_name)
                       VALUES (%s, 'website', NOW(), %s, %s, %s, %s, %s, %s, %s, %s)""",
                    (fid, sku, v["brand"], v["perfume_name"], v["size"], v["type"], v["category"], v["product_type"],
                     pname))
        item_create.add_to_competitor_table(cur, fid)              # also on the Competitor table page
        audit.write(cur, "item_master", fid, None, audit.snap(cur, "item_master", "fi_record_id", fid))
        cur.execute("""UPDATE core.products SET source = 'photo_extractor', created_by = %s
                        WHERE legacy_id = %s RETURNING id""", (g.get("user"), fid))
        pid = cur.fetchone()[0]
        cur.execute("UPDATE extractor.items SET created_product_id = %s WHERE id = %s", (pid, row_id))
        conn.commit()                                              # product + Brand SKU counter + item together
        log(f"[EXTRACTOR] {g.get('user')} generated {sku} '{pname}' for item {row_id} -> product {pid}")
        return jsonify({"sku": sku}), 200
    except Exception as e:
        conn.rollback()
        log(f"[EXTRACTOR] Generate SKU failed: {e}")
        return jsonify({"error": str(e)}), 502
    finally:
        conn.close()


@extractor_bp.route("/admin/delete", methods=["POST"])
def admin_delete():
    """Delete selected rows. Master Table = the item is no longer 'saved' (what the AI read is kept);
    Recorded Items = the AI-read item is removed (saved items are kept); Corrections Log = the correction."""
    data = request.get_json(silent=True) or {}
    table = data.get("table")
    try:
        ids = [int(i) for i in data.get("ids", [])]
    except (ValueError, TypeError):
        return jsonify({"error": "ids must be a list of integers"}), 400
    if table not in ("master_table", "recorded_items", "corrections"):
        return jsonify({"error": f"Invalid table name: {table!r}."}), 400
    if not ids:
        return jsonify({"deleted": 0}), 200
    conn = _conn()
    try:
        cur = conn.cursor()
        photos = []
        if table == "master_table":
            cur.execute("""UPDATE extractor.items SET saved = FALSE, saved_by = NULL, saved_at = NULL,
                                  matched_product_id = NULL, match_status = 'unchecked'
                            WHERE id = ANY(%s) AND saved""", (ids,))
        elif table == "recorded_items":
            cur.execute("DELETE FROM extractor.items WHERE id = ANY(%s) AND NOT saved RETURNING batch_id", (ids,))
        else:
            cur.execute("DELETE FROM extractor.corrections WHERE id = ANY(%s)", (ids,))
        deleted = cur.rowcount
        if table == "recorded_items":
            photos = remove_empty_batches(cur, {r[0] for r in cur.fetchall()})      # QA FIX D13
        conn.commit()
        delete_photos(photos)
        log(f"[EXTRACTOR] {g.get('user')}: deleted {deleted} of {len(ids)} row(s) from {table}, {len(photos)} photo(s)")
        return jsonify({"deleted": deleted, "photos": len(photos)}), 200
    except Exception as e:
        conn.rollback()
        return jsonify({"error": str(e)}), 502
    finally:
        conn.close()


@extractor_bp.route("/admin/clear-all", methods=["POST"])
@admin_only
def admin_clear_all():
    """Every photo, item and correction removed (the physical shops stay). Needs the phrase DELETE ALL.
    QA FIX D10 (PRODUCTION 2026-12-19, user: "yes start step 3", same as the test site): admins only (permission 'users.manage'). Before, every role with the
    photo extractor could do it. No button on the screens uses this link."""
    import auth
    if not auth.is_admin():
        log(f"[EXTRACTOR] Refused: {g.get('user')} may not delete all extractor data (admins only)")
        return jsonify({"error": "Only admins can delete all photo extractor data. Nothing was deleted."}), 403
    if (request.get_json(silent=True) or {}).get("confirm") != "DELETE ALL":
        return jsonify({"error": "Confirmation phrase did not match. Nothing was deleted."}), 400
    conn = _conn()
    try:
        cur = conn.cursor()
        cur.execute("DELETE FROM extractor.batches RETURNING photo_url, uploaded_at, uploaded_by")   # + items, corrections
        gone = cur.fetchall()
        conn.commit()
        delete_photos(sorted({p for p in (photo_public_id(u, t) for u, t, by in gone if by) if p}))   # QA FIX D13
        log(f"[EXTRACTOR] {g.get('user')}: CLEARED all extractor data ({len(gone)} photo(s))")
        return jsonify({"status": "cleared"}), 200
    except Exception as e:
        conn.rollback()
        return jsonify({"error": str(e)}), 502
    finally:
        conn.close()


@extractor_bp.route("/admin/export-excel", methods=["GET", "POST"])
def admin_export_excel():
    """Excel file with sheets Master Table, Recorded Items, Corrections Log (same columns as before).
    GET = every row; POST {"selected": {"master_table": [ids], ...}} = only the ticked rows."""
    selected = None
    if request.method == "POST":
        selected = {}
        for table, ids in ((request.get_json(silent=True) or {}).get("selected") or {}).items():
            try:
                selected[table] = {int(i) for i in ids}
            except (ValueError, TypeError):
                return jsonify({"error": "ids must be integers"}), 400
    from openpyxl import Workbook
    from openpyxl.styles import Font
    conn = _conn()
    try:
        cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        sheets = [
            ("master_table", "Master Table", get_master_items(cur, 100000),
             ["id", "shop_name", "brand", "name", "size", "concentration", "gender", "condition", "sku",
              "product_name", "image_url", "updated_at"]),
            ("recorded_items", "Recorded Items", get_recorded_items(cur, 100000),
             ["id", "shop_name", "brand", "name", "size", "concentration", "gender", "condition", "created_at"]),
            ("corrections", "Corrections Log", get_all_corrections(cur, 100000),
             ["id", "shop_name", "item_context", "field_name", "original_value", "corrected_value", "created_at"]),
        ]
    except Exception as e:
        return f"Database error: {e}", 502
    finally:
        conn.close()
    wb = Workbook()
    wb.remove(wb.active)
    for key, title, rows, columns in sheets:
        if selected is not None:
            rows = [r for r in rows if r["id"] in selected.get(key, set())]
            if not rows:
                continue
        ws = wb.create_sheet(title)
        ws.append(columns)
        for c in ws[1]:
            c.font = Font(bold=True)
        for r in rows:
            values = []
            for col in columns:
                v = r.get(col)
                if isinstance(v, datetime) and v.tzinfo is not None:
                    v = v.replace(tzinfo=None)                     # Excel can't store time zones
                values.append(v)
            ws.append(values)
        ws.freeze_panes = "A2"
        for i, col in enumerate(columns, start=1):
            width = max([len(col)] + [len(str(r.get(col) or "")) for r in rows[:200]])
            ws.column_dimensions[ws.cell(row=1, column=i).column_letter].width = min(max(width + 2, 8), 50)
    if not wb.sheetnames:
        return jsonify({"error": "No matching rows to export."}), 400
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return send_file(buf, as_attachment=True, download_name=f"perfume-saved-data-{datetime.now():%Y-%m-%d}.xlsx",
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


# ============================================================ SECTION 8: "Install app" on phones (PWA)
PWA_MANIFEST = {
    "name": "FS Extractor", "short_name": "FS Extractor",
    "description": "Upload shelf photos and extract perfume details.",
    "start_url": "/extractor/m/", "scope": "/extractor/", "display": "standalone", "orientation": "portrait",
    "background_color": "#111111", "theme_color": "#111111",
    "icons": [
        {"src": "/extractor/static/icons/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
        {"src": "/extractor/static/icons/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
        {"src": "/extractor/static/icons/icon-512-maskable.png", "sizes": "512x512", "type": "image/png",
         "purpose": "maskable"},
    ],
}
# passes every request straight to the network (no caching): Chrome only needs a service worker to allow install
SERVICE_WORKER_JS = """
self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', (event) => event.waitUntil(self.clients.claim()));
self.addEventListener('fetch', (event) => { event.respondWith(fetch(event.request)); });
"""
PWA_HEAD_TAGS = ('<link rel="manifest" href="/extractor/manifest.webmanifest">'
                 '<meta name="theme-color" content="#111111">'
                 '<link rel="apple-touch-icon" href="/extractor/static/icons/icon-192.png">'
                 "<script>if('serviceWorker' in navigator){window.addEventListener('load',function(){"
                 "navigator.serviceWorker.register('/extractor/sw.js',{scope:'/extractor/'});});}</script>")
VIEWPORT_TAG = '<meta name="viewport" content="width=device-width, initial-scale=1">'
# the phone opens these without the login cookie -> they must work without a login (auth.OPEN_PATHS)
OPEN_PATHS = {"/extractor/manifest.json", "/extractor/manifest.webmanifest", "/extractor/sw.js",
              "/extractor/static/icons/icon-192.png", "/extractor/static/icons/icon-512.png",
              "/extractor/static/icons/icon-512-maskable.png", "/extractor/static/icons/apple-touch-icon.png"}


@extractor_bp.route("/manifest.json")
@extractor_bp.route("/manifest.webmanifest")
def pwa_manifest():
    response = jsonify(PWA_MANIFEST)
    response.mimetype = "application/manifest+json"
    return response


@extractor_bp.route("/sw.js")
def pwa_service_worker():
    from flask import current_app
    response = current_app.response_class(SERVICE_WORKER_JS, mimetype="application/javascript")
    response.headers["Cache-Control"] = "no-cache"
    response.headers["Service-Worker-Allowed"] = "/extractor/"
    return response


@extractor_bp.after_request
def add_pwa_tags(response):
    """Adds the 'Install app' tags just before </head> on every extractor page."""
    if response.mimetype == "text/html" and not response.direct_passthrough:
        html = response.get_data(as_text=True)
        if "</head>" in html and 'rel="manifest"' not in html:
            tags = PWA_HEAD_TAGS if 'name="viewport"' in html else VIEWPORT_TAG + PWA_HEAD_TAGS
            response.set_data(html.replace("</head>", tags + "</head>", 1))
    return response
