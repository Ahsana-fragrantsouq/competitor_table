"""
Automatic price history  (2026-12-09)
=====================================
User: "automatic changes record in another history option instead of audit log".

Automatic pricing (app.py SECTION 15b, switch NEWDB_AUTO_PRICE=on) writes one row per price change into
pricing.price_decisions (Database v2 design). This page shows those rows, newest first:
    product, old price -> new price, the result (Sent / Failed / Not sent: outside LOP or MOP /
    Replaced by a newer price / Waiting), the cheapest competitor it came from, discount, LOP / MOP,
    tries and the Shopify error.
The Change history page (/history, audit.py) keeps the changes made by people.

Page: /price-history                     admins, like /history
      ?q=SKU or name  &status=sent ...   filters
"""

import psycopg2.extras
from flask import Blueprint, request, render_template_string, g, redirect
from urllib.parse import urlencode

price_history_bp = Blueprint("price_history", __name__)
_hooks = {}
PER_PAGE = 50

STATUS_LABELS = {"sent": "Sent to Shopify", "failed": "Failed", "skipped": "Not sent (LOP / MOP)",
                 "superseded": "Replaced by a newer price", "pending": "Waiting"}


def log(*a):
    """Print to the Render log (lines start with [PRICE-HISTORY])."""
    print(*a, flush=True)


def init(connect):
    """connect() -> new Postgres connection (app.pg_conn)."""
    _hooks["connect"] = connect


PAGE_HTML = """<!doctype html><html><head><title>Automatic price history</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
 :root{--bg:#1c1b19;--card:#252420;--line:#3a3833;--text:#f2efe9;--muted:#a9a397;--gold:#d8b76e;--grey:#8b877f;
       --green:#8cc58c;--red:#e0806c}
 *{box-sizing:border-box}
 body{margin:0;background:var(--bg);color:var(--text);font-family:Roboto,-apple-system,Segoe UI,Arial,sans-serif}
 .page{max-width:none;margin:0 auto;padding:22px 18px 40px}   /* FULL WIDTH (PRODUCTION 2026-12-19, user: "fix automatic price history page"): same as the other pages, no 920px limit */
 h1{font-size:26px;margin:4px 0 18px}
 .topbar{display:flex;justify-content:space-between;align-items:baseline;gap:12px;flex-wrap:wrap}
 .who{color:var(--muted);font-size:14px} .who b{color:var(--text)} .who a{color:var(--gold)}
 {{ nav_css|safe }}
 .bar{display:flex;gap:8px;margin:14px 0 6px;flex-wrap:wrap}
 .bar input,.bar select{min-width:0;background:var(--card);color:var(--text);border:1px solid var(--line);
            border-radius:12px;padding:13px 14px;font-size:16px}
 .bar input.q{flex:2 1 260px} .bar select{flex:1 1 170px}
 .bar button{background:#f2d675;color:#1c1b19;border:0;border-radius:12px;padding:0 18px;
            font-size:16px;font-weight:600;cursor:pointer;min-height:48px}
 .info{color:var(--muted);font-size:14px;margin:6px 2px 14px}
 .info b{color:var(--text)} .info a{color:var(--gold)} .err{color:var(--red)}
 .card{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:16px 18px;margin-bottom:12px}
 .titlerow{display:flex;justify-content:space-between;align-items:flex-start;gap:16px}
 .title{font-size:18px;font-weight:600;line-height:1.35;flex:1 1 auto;min-width:0}
 .tag{font-size:13px;font-weight:600;border-radius:999px;padding:4px 12px;white-space:nowrap;border:1px solid}
 .tag.sent{color:var(--green);border-color:var(--green)} .tag.failed{color:var(--red);border-color:var(--red)}
 .tag.skipped,.tag.pending{color:var(--gold);border-color:var(--gold)} .tag.superseded{color:var(--grey);border-color:var(--grey)}
 .price{font-size:20px;margin:8px 0 10px}
 .old{color:var(--red);text-decoration:line-through} .new{color:var(--green);font-weight:600} .arrow{color:var(--grey);margin:0 8px}
 .meta{color:var(--muted);font-size:14px;line-height:1.6} .meta b{color:var(--text)}
 .note{color:var(--red);font-size:14px;margin-top:6px;overflow-wrap:anywhere}
 .date{color:var(--grey);font-size:13px;margin-top:10px}
 .empty{background:var(--card);border:1px dashed var(--line);border-radius:16px;padding:28px 20px;text-align:center;color:var(--muted)}
 .pager{display:flex;justify-content:space-between;align-items:center;margin-top:16px;color:var(--muted)}
 .pbtn{background:#f2d675;color:#1c1b19;text-decoration:none;border-radius:12px;padding:12px 18px;font-weight:600}
 .pbtn.off{visibility:hidden}
</style></head><body><div class="page">
<div class="topbar"><h1>Automatic price history</h1>
  {% if g.user %}<span class="who">Logged in as <b>{{ g.user }}</b> · <a href="/logout">Log out</a></span>{% endif %}</div>
{{ nav_html|safe }}

<form class="bar" method="get" action="/price-history">
  <input class="q" name="q" value="{{ q }}" placeholder="Filter by SKU or product name">
  <select name="status"><option value="">All results</option>
  {% for k, v in labels %}<option value="{{ k }}" {{ 'selected' if k == status }}>{{ v }}</option>{% endfor %}</select>
  <button type="submit">Go</button>
</form>

<div class="info"><b>{{ total }}</b> price change{{ '' if total == 1 else 's' }} made by automatic pricing. Newest first,
  times are UTC. Changes made by people are in the <a href="/history">Change history</a>.
  {% if not ready %}<br><span class="err">The table pricing.price_decisions is not in this database yet.</span>{% endif %}</div>

{% for r in rows %}
<div class="card">
  <div class="titlerow">
    <div class="title">{{ r.sku or '-' }} · {{ r.product_name or '' }}</div>
    <span class="tag {{ r.status }}">{{ status_labels.get(r.status, r.status) }}</span>
  </div>
  <div class="price">{% if r.old_price is not none %}<span class="old">AED {{ money(r.old_price) }}</span><span class="arrow">→</span>{% endif %}<span class="new">AED {{ money(r.new_price) }}</span></div>
  <div class="meta">
    {% if r.cheapest_price is not none %}Cheapest competitor: <b>{{ r.shop or '-' }}</b> AED {{ money(r.cheapest_price) }}{% if r.discount_pct is not none %} · discount {{ money(r.discount_pct) }}%{% endif %}<br>{% endif %}
    LOP <b>{{ money(r.lop) if r.lop is not none else '-' }}</b> · MOP <b>{{ money(r.mop) if r.mop is not none else '-' }}</b>
    · tries <b>{{ r.attempts }}</b> · by <b>{{ r.created_by or '-' }}</b>
  </div>
  {% if r.skip_reason %}<div class="note">{{ r.skip_reason }}</div>{% endif %}
  {% if r.error %}<div class="note">{{ r.error }}</div>{% endif %}
  <div class="date">{{ r.created_at.strftime('%d %b %Y, %H:%M') }} UTC{% if r.sent_at %} · sent {{ r.sent_at.strftime('%d %b %Y, %H:%M') }} UTC{% endif %}</div>
</div>
{% else %}
<div class="empty">No automatic price changes found.</div>
{% endfor %}

{% if pages > 1 %}<div class="pager">
  <a class="pbtn {{ '' if page > 1 else 'off' }}" href="{{ link(page - 1) }}">← Newer</a>
  <span>Page {{ page }} of {{ pages }}</span>
  <a class="pbtn {{ '' if page < pages else 'off' }}" href="{{ link(page + 1) }}">Older →</a>
</div>{% endif %}
</div></body></html>"""


def money(v):
    """120.00 -> '120', 99.50 -> '99.50'."""
    v = float(v)
    return f"{v:.0f}" if v == int(v) else f"{v:.2f}"


@price_history_bp.route("/price-history")
def price_history_page():
    """Every automatic price change, newest first. Admins only. Reads only."""
    if not __import__("auth").can("settings.pricing"):     # role management (2026-12-14): was role == "admin"
        log(f"[PRICE-HISTORY] page refused: {g.get('user')} ({g.get('role')}) has no settings.pricing")
        return redirect("/competitors")
    import competitors_page                                  # here = no import loop
    q = (request.args.get("q") or "").strip()
    status = (request.args.get("status") or "").strip()
    try:
        page = max(1, int(request.args.get("page", "1")))
    except ValueError:
        page = 1
    rows, total, ready = [], 0, False
    conn = _hooks["connect"]()
    try:
        cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        counts = competitors_page.tab_counts(cur)
        cur.execute("SELECT to_regclass('pricing.price_decisions') IS NOT NULL AS ok")
        ready = cur.fetchone()["ok"]
        if ready:
            where, params = [], []
            if q:
                where.append("(p.sku ILIKE %s OR p.product_name ILIKE %s)")
                params += [f"%{q}%"] * 2
            if status in STATUS_LABELS:
                where.append("d.status = %s")
                params.append(status)
            w = ("WHERE " + " AND ".join(where)) if where else ""
            cur.execute(f"""SELECT COUNT(*) AS n FROM pricing.price_decisions d
                              JOIN core.products p ON p.id = d.product_id {w}""", params)
            total = cur.fetchone()["n"]
            cur.execute(f"""SELECT d.*, p.sku, p.product_name, s.name AS shop
                              FROM pricing.price_decisions d
                              JOIN core.products p ON p.id = d.product_id
                              LEFT JOIN competitor.listings l ON l.id = d.cheapest_listing_id
                              LEFT JOIN competitor.shops s ON s.code = l.shop_code
                              {w}
                             ORDER BY d.created_at DESC, d.id DESC LIMIT %s OFFSET %s""",
                        params + [PER_PAGE, (page - 1) * PER_PAGE])
            rows = cur.fetchall()
        conn.rollback()                                      # read only: nothing to save
    finally:
        conn.close()
    pages = max(1, -(-total // PER_PAGE))
    base = {k: v for k, v in (("q", q), ("status", status)) if v}

    def link(p):
        return "/price-history?" + urlencode({**base, "page": p})
    log(f"[PRICE-HISTORY] page shown to {g.get('user')}: {total} decisions")
    return render_template_string(PAGE_HTML, nav_html=competitors_page.render_nav("item", "im-changes", counts),
                                  nav_css=competitors_page.NAV_CSS, rows=rows, total=total, page=page, pages=pages,
                                  q=q, status=status, ready=ready, labels=list(STATUS_LABELS.items()),
                                  status_labels=STATUS_LABELS, money=money, link=link)
