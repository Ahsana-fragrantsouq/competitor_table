"""
Change history  (QA FIX M6, 2026-12-02)
=======================================
User: "i need to do m6" -> chose: record ALL changes, written by the app on each save, shown on a
"Change history" page + a "History" link on each product card.

Every save button (price, LOP / MOP, Skip automatic price, links, suggestions, stock, barcode, Item Master
edit / create / delete, bundles, discount rate, brand rates, automatic brands, users ...) and every automatic
price update (old way; the Database v2 way keeps its own record: price_history.py) writes ONE row in ops.audit_log (database v2 design, 001_schema.sql):
    table_name   which list was changed       e.g. competitor_table, item_master, bundles, app_settings
    record_id    which row                     product id (rec... / new...), bundle id, setting name, brand ...
    action       insert / update / delete
    changed_by   the user who clicked (or "automatic" for runs without a person)
    changed_at   when
    old_values   ONLY the fields that changed, before   e.g. {"uae_price": 120}
    new_values   ONLY the fields that changed, after    e.g. {"uae_price": 115}
Not recorded: competitor downloads / matching runs (scrapers) - they change thousands of rows a day.

How a save uses it (2 lines around the change, same database transaction):
    ch = audit.track(cur, "competitor_table", "fi_record_id", fid)
    cur.execute("UPDATE competitor_table SET ...")
    ch.done()                                  # compares before / after and writes the changed fields
A problem in the history NEVER stops the save (SAVEPOINT). No ops.audit_log table in this database
(e.g. the production database before the move) -> nothing is written, the save works as before.

Page: /history                      all changes, newest first (admins)
      /history?record=rec...        one product / bundle / setting    ("History" link on each product card)
      &user=... &table=... &q=...   filters

Where things are:
  SECTION 1  settings        -> SKIP_FIELDS, HIDDEN_FIELDS, PER_PAGE, TABLE_LABELS
  SECTION 2  record changes  -> snap(), write(), track
  SECTION 3  page            -> HIST_HTML, /history
"""

import json
from datetime import date, datetime
from decimal import Decimal

import psycopg2.extras
from flask import Blueprint, request, render_template_string, g, has_request_context, redirect

audit_bp = Blueprint("audit", __name__)
_hooks = {}


def log(*a):
    """Print to the Render log (lines start with [AUDIT])."""
    print(*a, flush=True)


# ============================================================ SECTION 1: settings
# fields that change on every save by themselves -> never shown as a change
SKIP_FIELDS = {"updated_at", "loaded_at", "limits_at", "no_auto_at", "created_at", "edited_fields", "id",
               "limits_by", "no_auto_by", "updated_by", "created_by", "failed_logins", "locked_until", "last_login",
               "desc_created_at"}      # "who" is already in changed_by
# never written to the history at all (secrets)
HIDDEN_FIELDS = {"password_hash"}
PER_PAGE = 100
TABLE_LABELS = {
    "competitor_table": "Product (Competitor table)", "item_master": "Item Master",
    "bundles": "Bundle", "app_settings": "Setting",
    "brand_discount": "Brand rate", "brand_automation": "Automatic brand", "app_users": "User", "ops.users": "User", "ops.roles": "Role",
    "brand_sku": "Brand SKU", "sales.orders": "Order", "crm.customers": "Customer",
    "item_options": "Pick-list option",      # QA FIX L2 (2026-12-25): rename / delete of an Item Master pick-list option
}


def _json(v):
    """Value that fits in JSON (numbers, dates ...)."""
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, (date, datetime)):
        return v.isoformat()
    return v


def who(default="automatic"):
    """User who clicked; "automatic" when there is no person (background run)."""
    if has_request_context():
        return g.get("user") or default
    return default


# ============================================================ SECTION 2: record changes
_ready = {"ok": None}


def _has_table(c):
    """True when ops.audit_log exists (database v2). Remembered once it is found."""
    if _ready["ok"]:
        return True
    c.execute("SELECT to_regclass('ops.audit_log') IS NOT NULL")
    ok = bool(c.fetchone()[0])
    if ok:
        _ready["ok"] = True
    return ok


def snap(cur, table, key_col, key):
    """The row now (dict) or None. Reads inside the SAME transaction, so it sees changes not committed yet."""
    c = cur.connection.cursor()
    try:
        c.execute(f"SELECT to_jsonb(t) FROM {table} t WHERE {key_col} = %s LIMIT 1", (key,))
        r = c.fetchone()
        return r[0] if r else None
    finally:
        c.close()


def write(cur, table, record_id, old, new, by=None, action=None):
    """One history row with only the fields that changed. Returns True when a row was written.
    old None = new row (insert), new None = removed (delete). Never raises."""
    old = {k: _json(v) for k, v in (old or {}).items() if k not in HIDDEN_FIELDS} if old is not None else None
    new = {k: _json(v) for k, v in (new or {}).items() if k not in HIDDEN_FIELDS} if new is not None else None
    if old is None and new is None:
        return False
    if action is None:
        action = "insert" if old is None else "delete" if new is None else "update"
    if old is not None and new is not None:
        keys = [k for k in sorted(set(old) | set(new)) if k not in SKIP_FIELDS and old.get(k) != new.get(k)]
        if not keys:
            return False                                   # saved, but nothing really changed
        old, new = {k: old.get(k) for k in keys}, {k: new.get(k) for k in keys}
    elif old is not None:
        # 2026-12-02 (user: "yes fix it"): a REMOVED row shows only real data - "no" (False) values such as the
        # ~25 empty "<shop> stock: no" fields of a Competitor table card are left out (an ADDED row still shows them)
        old = {k: v for k, v in old.items() if k not in SKIP_FIELDS and v is not None and v != "" and v is not False}
    else:
        new = {k: v for k, v in new.items() if k not in SKIP_FIELDS and v is not None and v != ""}
    c = cur.connection.cursor()
    try:
        if not _has_table(c):
            return False
        c.execute("SAVEPOINT audit_write")
        try:
            c.execute("""INSERT INTO ops.audit_log (table_name, record_id, action, changed_by, old_values, new_values)
                         VALUES (%s, %s, %s, %s, %s, %s)""",
                      (table, str(record_id), action, by or who(),
                       psycopg2.extras.Json(old) if old is not None else None,
                       psycopg2.extras.Json(new) if new is not None else None))
            c.execute("RELEASE SAVEPOINT audit_write")
            return True
        except Exception as ex:
            c.execute("ROLLBACK TO SAVEPOINT audit_write")
            log(f"[AUDIT] {table} {record_id}: history not written ({str(ex)[:150]}) - the save itself is kept")
            return False
    except Exception as ex:                                # e.g. the transaction was already broken
        log(f"[AUDIT] {table} {record_id}: history skipped ({str(ex)[:150]})")
        return False
    finally:
        c.close()


class track:
    """ch = track(cur, table, key_col, key)  ->  change the row  ->  ch.done()"""

    def __init__(self, cur, table, key_col, key, record_id=None):
        self.cur, self.table, self.key_col, self.key = cur, table, key_col, key
        self.record_id = record_id if record_id is not None else key
        try:
            # 2026-12-02 (user chose "Least / suggested price" for the history): the database trigger C
            # (db_triggers.py) records least / suggested price changes made WITHOUT a person. A save button records
            # them itself (in its own row), so for the rest of this save the trigger is told to stay quiet.
            c = cur.connection.cursor()
            c.execute("SELECT set_config('audit.by_app', '1', true)")
            c.close()
            self.before = snap(cur, table, key_col, key)
        except Exception as ex:
            log(f"[AUDIT] {table} {key}: could not read the row before the change ({str(ex)[:120]})")
            self.before, self.cur = None, None

    def done(self, by=None, key=None):
        """key: the row's key when it was only known after an INSERT (e.g. a new bundle id)."""
        if self.cur is None:
            return False
        if key is not None:
            self.key = key
            self.record_id = key
        try:
            after = snap(self.cur, self.table, self.key_col, self.key)
        except Exception as ex:
            log(f"[AUDIT] {self.table} {self.key}: could not read the row after the change ({str(ex)[:120]})")
            return False
        return write(self.cur, self.table, self.record_id, self.before, after, by=by)


def write_many(cur, table, changes, by=None):
    """Many history rows in one go (e.g. "Load prices from Shopify"). changes = [(record_id, old dict, new dict)]
    with only the changed fields. Never raises. Returns rows written."""
    rows = [(table, str(rid), "update", by or who(), psycopg2.extras.Json({k: _json(v) for k, v in o.items()}),
             psycopg2.extras.Json({k: _json(v) for k, v in n.items()})) for rid, o, n in changes if o != n]
    if not rows:
        return 0
    c = cur.connection.cursor()
    try:
        if not _has_table(c):
            return 0
        c.execute("SAVEPOINT audit_write")
        try:
            psycopg2.extras.execute_values(c, """INSERT INTO ops.audit_log (table_name, record_id, action, changed_by,
                                                  old_values, new_values) VALUES %s""", rows, page_size=1000)
            c.execute("RELEASE SAVEPOINT audit_write")
            return len(rows)
        except Exception as ex:
            c.execute("ROLLBACK TO SAVEPOINT audit_write")
            log(f"[AUDIT] {table}: {len(rows)} history rows not written ({str(ex)[:150]}) - the save itself is kept")
            return 0
    except Exception as ex:
        log(f"[AUDIT] {table}: history skipped ({str(ex)[:150]})")
        return 0
    finally:
        c.close()


def track_many(cur, table, key_col, keys):
    """track() for several rows at once (e.g. brands saved together). Returns a function: call it after the change."""
    trackers = [track(cur, table, key_col, k) for k in keys]
    return lambda by=None: sum(1 for t in trackers if t.done(by=by))


# ============================================================ SECTION 3: page
HIST_HTML = """<!doctype html><html><head><title>Change history - Item Master</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
{# 2026-12-02 (user: "compare both and change all the design of change history"): same look as Item Master -
   title + "Logged in as", menu inside the page, big search bar with yellow buttons, one card per change #}
<style>
 :root{--bg:#1c1b19;--card:#252420;--line:#3a3833;--text:#f2efe9;--muted:#a9a397;--gold:#d8b76e;--grey:#8b877f;
       --green:#8cc58c;--red:#e0806c}
 *{box-sizing:border-box}
 body{margin:0;background:var(--bg);color:var(--text);font-family:Roboto,-apple-system,Segoe UI,Arial,sans-serif}
 .page{max-width:none;margin:0 auto;padding:22px 18px 40px}   /* FULL WIDTH (2026-12-18, user: "i want to change the whole competitor system's with as full size"): no 920px limit */
 h1{font-size:26px;margin:4px 0 18px}
 .topbar{display:flex;justify-content:space-between;align-items:baseline;gap:12px;flex-wrap:wrap}
 .who{color:var(--muted);font-size:14px} .who b{color:var(--text)} .who a{color:var(--gold)}
 {{ nav_css|safe }}
 .bar{display:flex;gap:8px;margin:14px 0 6px;flex-wrap:wrap}
 .bar input,.bar select{min-width:0;background:var(--card);color:var(--text);border:1px solid var(--line);
            border-radius:12px;padding:13px 14px;font-size:16px}
 .bar input.q{flex:2 1 260px} .bar input.u{flex:1 1 140px} .bar select{flex:1 1 170px}
 .bar button{background:#f2d675;color:#1c1b19;border:0;border-radius:12px;padding:0 18px;
            font-size:16px;font-weight:600;cursor:pointer;min-height:48px}
 .info{color:var(--muted);font-size:14px;margin:6px 2px 14px}
 .info b{color:var(--text)} .info a{color:var(--gold)} .err{color:var(--red)}
 .card{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:16px 18px;margin-bottom:12px}
 .titlerow{display:flex;justify-content:space-between;align-items:flex-start;gap:16px}
 .title{font-size:18px;font-weight:600;line-height:1.35;flex:1 1 auto;min-width:0}
 .title a{color:var(--text);text-decoration:none} .title a:hover{color:var(--gold)}
 .tag{font-size:13px;font-weight:600;border-radius:999px;padding:4px 12px;white-space:nowrap;border:1px solid}
 .tag.insert{color:var(--green);border-color:var(--green)} .tag.delete{color:var(--red);border-color:var(--red)}
 .tag.update{color:var(--gold);border-color:var(--gold)}
 .meta{color:var(--muted);font-size:14px;margin:4px 0 12px} .meta b{color:var(--text)}
 .changes{border:1px solid var(--line);border-radius:12px;padding:4px 14px}
 .chg{display:grid;grid-template-columns:minmax(120px,190px) 1fr;gap:12px;padding:9px 0;border-bottom:1px solid var(--line);
      font-size:15px} .chg:last-child{border-bottom:0}
 .field{color:var(--muted);font-size:13px;padding-top:2px}
 .vals{min-width:0;overflow-wrap:anywhere}
 .old{color:var(--red);text-decoration:line-through} .new{color:var(--green);font-weight:500} .arrow{color:var(--grey);margin:0 6px}
 .date{color:var(--grey);font-size:13px;margin-top:10px}
 .empty{background:var(--card);border:1px dashed var(--line);border-radius:16px;padding:28px 20px;text-align:center;color:var(--muted)}
 .pager{display:flex;justify-content:space-between;align-items:center;margin-top:16px;color:var(--muted)}
 .pbtn{background:#f2d675;color:#1c1b19;text-decoration:none;border-radius:12px;padding:12px 18px;font-weight:600}
 .pbtn.off{visibility:hidden}
 @media (max-width:640px){ .chg{grid-template-columns:1fr;gap:2px} }
</style></head><body><div class="page">
<div class="topbar"><h1>Change history</h1>
  {% if g.user %}<span class="who">Logged in as <b>{{ g.user }}</b> · <a href="/logout">Log out</a></span>{% endif %}</div>
{{ nav_html|safe }}

<form class="bar" method="get" action="/history">
  <input class="q" name="q" value="{{ q }}" placeholder="Filter by product, SKU, bundle, setting, value">
  <input class="u" name="user" value="{{ user }}" placeholder="User">
  <select name="table"><option value="">All lists</option>
  {% for k, v in labels %}<option value="{{ k }}" {{ 'selected' if k == table }}>{{ v }}</option>{% endfor %}</select>
  {% if record %}<input type="hidden" name="record" value="{{ record }}">{% endif %}
  <button type="submit">Go</button>
</form>

<div class="info"><b>{{ total }}</b> change{{ '' if total == 1 else 's' }}{% if record %} for <b>{{ record_name or record }}</b>
  · <a href="/history">show all</a>{% endif %}. Newest first, times are UTC. Old value in red, new value in green.
  {% if can('settings.pricing') %}Prices changed by automatic pricing are in the <a href="/price-history">Automatic price history</a>.{% endif %}
  {% if not ready %}<br><span class="err">The history table (ops.audit_log) is not in this database yet, so nothing is recorded.</span>{% endif %}</div>

{% for r in rows %}
<div class="card">
  <div class="titlerow">
    <div class="title"><a href="/history?record={{ r.record_id|urlencode }}" title="All changes of this one">{{ r.name or r.record_id }}</a></div>
    <span class="tag {{ r.action }}">{{ {'insert':'Added','update':'Changed','delete':'Removed'}[r.action] }}</span>
  </div>
  <div class="meta">{{ r.label }}{% if r.name %} · <b>{{ r.shown_id or r.record_id }}</b>{% endif %} · by <b>{{ r.changed_by or '-' }}</b></div>
  <div class="changes">
  {% for k, o, n in r.changes %}<div class="chg"><div class="field">{{ k }}</div><div class="vals">
    {% if r.action != 'insert' %}<span class="old">{{ o }}</span>{% endif %}
    {% if r.action == 'update' %}<span class="arrow">→</span>{% endif %}
    {% if r.action != 'delete' %}<span class="new">{{ n }}</span>{% endif %}</div></div>{% endfor %}
  </div>
  <div class="date">{{ r.changed_at.strftime('%d %b %Y, %H:%M') }} UTC</div>
</div>
{% else %}
<div class="empty">No changes found.</div>
{% endfor %}

{% if pages > 1 %}<div class="pager">
  <a class="pbtn {{ '' if page > 1 else 'off' }}" href="{{ link(page - 1) }}">← Newer</a>
  <span>Page {{ page }} of {{ pages }}</span>
  <a class="pbtn {{ '' if page < pages else 'off' }}" href="{{ link(page + 1) }}">Older →</a>
</div>{% endif %}
</div></body></html>"""


UPPER_WORDS = {"lop": "LOP", "mop": "MOP", "uae": "UAE", "sku": "SKU", "id": "ID", "vp": "VPerfumes", "ff": "French Fragrance",
               "aj": "Al Injaz", "on": "Ounass", "bp": "Branded Perfume", "es": "Essenzi", "fi": "FI"}


def _field(k):
    """Field name for people: 'uae_price' -> 'UAE price', 'vp_link' -> 'VPerfumes link'."""
    words = [UPPER_WORDS.get(w, w) for w in str(k).split("_")]
    t = " ".join(words)
    return t[:1].upper() + t[1:]


def _show(v):
    """Value as text on the page."""
    if v is None or v == "":
        return "(empty)"
    if v is True:
        return "yes"
    if v is False:
        return "no"
    if isinstance(v, (list, dict)):
        t = json.dumps(v, ensure_ascii=False)
    else:
        t = str(v)
    return t if len(t) <= 300 else t[:300] + " ..."


@audit_bp.route("/history")
def history_page():
    """All recorded changes, newest first. Admins only."""
    if not __import__("auth").can("history.view"):   # role management (2026-12-11): was "admins only"
        log(f"[AUDIT] page refused: {g.get('user')} is not an admin")
        return redirect("/competitors")
    import competitors_page                                  # here = no import loop
    from urllib.parse import urlencode
    record = (request.args.get("record") or "").strip()
    user = (request.args.get("user") or "").strip()
    table = (request.args.get("table") or "").strip()
    q = (request.args.get("q") or "").strip()
    try:
        page = max(1, int(request.args.get("page", "1")))
    except ValueError:
        page = 1
    rows, total, ready, record_name = [], 0, False, None
    conn = _hooks["connect"]()
    try:
        cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        counts = competitors_page.tab_counts(cur)
        cur.execute("SELECT to_regclass('ops.audit_log') IS NOT NULL AS ok")
        ready = cur.fetchone()["ok"]
        if ready:
            # product name / SKU for product rows (Item Master, or the Competitor table card when it was deleted)
            name_sql = """COALESCE((SELECT COALESCE(NULLIF(im.sku, '') || ' · ', '') || im.product_name
                                      FROM item_master im WHERE im.fi_record_id = a.record_id),
                                   (SELECT COALESCE(NULLIF(ct.sku, '') || ' · ', '') || ct.product_name
                                      FROM competitor_table ct WHERE ct.fi_record_id = a.record_id),
                                   (SELECT COALESCE(NULLIF(d.sku, '') || ' · ', '') || d.product_name
                                      FROM item_master_deleted d WHERE d.fi_record_id = a.record_id))"""
            if not all(_exists(cur, t) for t in ("item_master", "competitor_table", "item_master_deleted")):
                name_sql = "NULL"
            where, params = [], []
            if record:
                where.append("a.record_id = %s"); params.append(record)
            if user:
                where.append("a.changed_by ILIKE %s"); params.append(f"%{user}%")
            if table:
                where.append("a.table_name = %s"); params.append(table)
            if q:
                where.append(f"(a.record_id ILIKE %s OR ({name_sql}) ILIKE %s OR a.old_values::text ILIKE %s "
                             f"OR a.new_values::text ILIKE %s)")
                params += [f"%{q}%"] * 4
            w = ("WHERE " + " AND ".join(where)) if where else ""
            cur.execute(f"SELECT COUNT(*) AS n FROM ops.audit_log a {w}", params)
            total = cur.fetchone()["n"]
            cur.execute(f"""SELECT a.*, ({name_sql}) AS name FROM ops.audit_log a {w}
                            ORDER BY a.changed_at DESC, a.id DESC LIMIT %s OFFSET %s""",
                        params + [PER_PAGE, (page - 1) * PER_PAGE])
            rows = cur.fetchall()
            if record:
                cur.execute(f"SELECT ({name_sql}) AS name FROM (SELECT %s::text AS record_id) a", (record,))
                record_name = cur.fetchone()["name"]
    finally:
        conn.close()
    for r in rows:
        old, new = r["old_values"] or {}, r["new_values"] or {}
        r["changes"] = [(_field(k), _show(old.get(k)), _show(new.get(k))) for k in sorted(set(old) | set(new))]
        r["label"] = TABLE_LABELS.get(r["table_name"], r["table_name"])
        if not r.get("name") and r["table_name"] == "bundles":          # bundle: its title, number under it
            title = new.get("title") or old.get("title")
            if title:
                r["name"] = title
        if r["table_name"] == "bundles" and r.get("name"):
            r["shown_id"] = f"#{r['record_id']}"
    pages = max(1, -(-total // PER_PAGE))
    base = {k: v for k, v in (("record", record), ("user", user), ("table", table), ("q", q)) if v}

    def link(p):
        return "/history?" + urlencode({**base, "page": p})
    log(f"[AUDIT] page shown to {g.get('user')}: {total} changes" + (f" for {record}" if record else ""))
    return render_template_string(HIST_HTML, nav_html=competitors_page.render_nav("item", "im-changes", counts),
                                  nav_css=competitors_page.NAV_CSS, rows=rows, total=total, page=page, pages=pages,
                                  record=record, record_name=record_name, user=user, table=table, q=q, ready=ready,
                                  labels=sorted(set(TABLE_LABELS.items()), key=lambda kv: kv[1]), link=link)


def _exists(cur, name):
    cur.execute("SELECT to_regclass(%s) IS NOT NULL AS ok", (name,))
    return cur.fetchone()["ok"]


def init(connect):
    """connect() -> new Postgres connection (app.pg_conn)."""
    _hooks["connect"] = connect
    log("[AUDIT] Linked to app.py: every save -> ops.audit_log, page /history")
