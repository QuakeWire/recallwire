"""Static site builder: renders data/store.json into dist/.

Page types (Phase 1):
  * Homepage dashboard            /
  * Recall pages                  /recalls/<agency>-<number>/
  * Category hubs                 /food/ /medicine/ /vehicles/ /products/ /pet-food/
  * Brand pages + index           /brands/<firm>/, /brands/
  * Vehicle pages + make hubs     /vehicles/<make>/<year>-<model>/, /vehicles/<make>/
  * State pages + index           /states/<code>/, /states/
  * Daily digest pages            /days/<YYYY-MM-DD>/ and /days/today/
  * Weekly roundup pages          /weeks/<YYYY>-w<WW>/
  * Archive index                 /archive/
  * Largest recalls in history    /history/, /history/<slug>/
  * About & sources               /about/
  * sitemap.xml (+ index if >45k URLs), robots.txt, 404.html

Every figure on every page comes from the stored feed data. Fields a
feed did not publish are omitted, never estimated. Internal links are
relative so the site works from any domain (and straight off disk).
"""
import json
import os
import re
import shutil
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import templates as T  # noqa: E402
import util  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
STORE_PATH = os.path.join(HERE, "data", "store.json")
CONFIG_PATH = os.path.join(HERE, "config.json")
DIST = os.path.join(HERE, "dist")

NOW = datetime.now(timezone.utc)
STAMP = NOW.strftime("%Y-%m-%d %H:%M")
TODAY = NOW.date()

CATEGORIES = [
    ("food", "Food", "food"),
    ("medicine", "Medicine & Devices", "medicine"),
    ("vehicles", "Vehicles", "vehicles"),
    ("products", "Home & Products", "products"),
    ("pet", "Pet Food", "pet-food"),
]
CAT_LABEL = {k: label for k, label, _ in CATEGORIES}
CAT_PATH = {k: path for k, _, path in CATEGORIES}

counts = defaultdict(int)
sitemap = []  # (path, lastmod_iso, changefreq)


# ---------- formatting helpers ----------

def fmt_day(d):
    return d.strftime("%A, %B %-d, %Y")


def fmt_date(iso):
    d = util.iso_to_date(iso)
    return d.strftime("%B %-d, %Y") if d else "Date not published"


def paras(text):
    if not text:
        return ""
    chunks = [c.strip() for c in str(text).split("\n\n")]
    out = []
    for c in chunks:
        if c:
            out.append(f"<p>{T.esc(c)}</p>")
    return "".join(out)


# ---------- output helpers ----------

def write(rel, content):
    path = os.path.join(DIST, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(content)


def emit(rel_dir, title, desc, body, kind, lastmod=None, freq="daily"):
    depth = rel_dir.count("/")
    root = "../" * depth
    write(os.path.join(rel_dir, "index.html"),
          T.page(title, desc, root, body, STAMP))
    sitemap.append((rel_dir, lastmod or TODAY.isoformat(), freq))
    counts[kind] += 1
    return root


def recall_path(r):
    return f"recalls/{r['agency_key']}-{util.slugify(r['number'])}/"


def recall_rows(records, root, limit=None, show_date=True):
    items = []
    for r in records[:limit]:
        title = r["title"] or r["hazard"] or "Recall"
        firm = f' — {T.esc(r["firm"])}' if r["firm"] else ""
        date = f'{fmt_date(r["date"])} · ' if show_date and r["date"] else ""
        items.append(
            f'<li>{T.agency_chip(r["agency"])} '
            f'<strong><a href="{root}{recall_path(r)}index.html">{T.esc(title)}</a></strong>'
            f'{firm}<br><span class="small">{date}Recall {T.esc(r["number"])}'
            f' · {T.esc(CAT_LABEL.get(r["category"], r["category"] or ""))}</span></li>')
    if not items:
        return '<ul class="events"><li>No recalls in our records yet.</li></ul>'
    return '<ul class="events">' + "\n".join(items) + "</ul>"


def stats_block(pairs):
    cells = "".join(f'<div class="stat"><div class="n">{n}</div>'
                    f'<div class="l">{T.esc(label)}</div></div>' for n, label in pairs)
    return f'<div class="stats">{cells}</div>'


# ---------- charts (build-time SVG, no JavaScript) ----------

def svg_bars(pairs, color="#0b5394"):
    """Vertical bar chart from [(label, value)]; '' when there is nothing to show."""
    if not pairs:
        return ""
    top = max(v for _, v in pairs)
    if top <= 0:
        return ""
    W, H, base, top_room = 640, 192, 160, 28
    n = len(pairs)
    slot = W / n
    bw = min(46, slot * 0.62)
    step = 1
    while slot * step < 34:
        step += 1
    parts = [f'<svg class="chart" viewBox="0 0 {W} {H}" role="img" aria-label="Bar chart">',
             f'<line x1="0" y1="{base}" x2="{W}" y2="{base}" stroke="#d8dee7" stroke-width="1"/>']
    for i, (label, v) in enumerate(pairs):
        h = 0 if v == 0 else max(3, (base - top_room) * v / top)
        x = i * slot + (slot - bw) / 2
        y = base - h
        parts.append(f'<rect x="{x:.0f}" y="{y:.0f}" width="{bw:.0f}" height="{h:.0f}" '
                     f'fill="{color}"><title>{T.esc(label)}: {v:,}</title></rect>')
        if i % step == 0:
            parts.append(f'<text x="{x + bw / 2:.0f}" y="{y - 5:.0f}" font-size="12" '
                         f'text-anchor="middle" fill="#1a2332">{v:,}</text>')
            parts.append(f'<text x="{i * slot + slot / 2:.0f}" y="{base + 17}" font-size="11" '
                         f'text-anchor="middle" fill="#5a6a7f">{T.esc(label)}</text>')
    parts.append("</svg>")
    return "".join(parts)


def svg_hbars(pairs, color="#0b5394"):
    """Horizontal bar chart from [(label, value)] for short category lists."""
    if not pairs:
        return ""
    top = max(v for _, v in pairs)
    if top <= 0:
        return ""
    W = 640
    label_w, val_w = 150, 56
    bar_max = W - label_w - val_w
    H = 6 + 26 * len(pairs)
    parts = [f'<svg class="chart" viewBox="0 0 {W} {H}" role="img" aria-label="Bar chart">']
    for i, (label, v) in enumerate(pairs):
        y = 6 + i * 26
        w = 0 if v == 0 else max(3, bar_max * v / top)
        parts.append(f'<text x="0" y="{y + 13}" font-size="12" fill="#1a2332">{T.esc(label)}</text>')
        parts.append(f'<rect x="{label_w}" y="{y}" width="{w:.0f}" height="16" '
                     f'fill="{color}"><title>{T.esc(label)}: {v:,}</title></rect>')
        parts.append(f'<text x="{label_w + w + 7:.0f}" y="{y + 13}" font-size="12" '
                     f'fill="#1a2332">{v:,}</text>')
    parts.append("</svg>")
    return "".join(parts)


def monthly_pairs(records, months=12):
    """[(label, count)] for the last `months` calendar months, oldest first."""
    counts = Counter((r["date"] or "")[:7] for r in records if r["date"])
    seq = []
    y, m = TODAY.year, TODAY.month
    for _ in range(months):
        seq.append((y, m))
        m -= 1
        if m == 0:
            m, y = 12, y - 1
    out = []
    for i, (yy, mm) in enumerate(reversed(seq)):
        label = datetime(yy, mm, 1).strftime("%b")
        if mm == 1 or i == 0:
            label += f" '{str(yy)[2:]}"
        out.append((label, counts.get(f"{yy:04d}-{mm:02d}", 0)))
    return out


def timeline_pairs(records):
    """A brand's recall timeline: monthly bars, or yearly when the span is long."""
    months = Counter((r["date"] or "")[:7] for r in records if r["date"])
    if not months:
        return []
    keys = sorted(months)
    first, last = keys[0], keys[-1]
    span = (int(last[:4]) - int(first[:4])) * 12 + (int(last[5:7]) - int(first[5:7])) + 1
    if len(keys) > 24 or span > 24:
        years = Counter()
        for k, c in months.items():
            years[k[:4]] += c
        return [(y, years[y]) for y in sorted(years)]
    y, m = int(first[:4]), int(first[5:7])
    ey, em = int(last[:4]), int(last[5:7])
    out = []
    while (y, m) <= (ey, em):
        key = f"{y:04d}-{m:02d}"
        label = datetime(y, m, 1).strftime("%b") + (f" '{str(y)[2:]}" if m == 1 or not out else "")
        out.append((label, months.get(key, 0)))
        m += 1
        if m == 13:
            m, y = 1, y + 1
    return out


def chart_card(title, chart, note):
    if not chart:
        return ""
    return (f'<div class="card"><h2>{T.esc(title)}</h2>{chart}'
            f'<p class="small">{T.esc(note)}</p></div>')


# ---------- risk badges and the action box ----------

def risk_badges(r):
    """Badges built only from fields the agency itself published."""
    badges = []
    hz = r["hazard"] or ""
    if r["agency_key"] in ("fda", "fsis"):
        if hz.startswith("Class I"):
            badges.append('<span class="badge b-red">Class I — most serious</span>')
        elif hz.startswith("Class II"):
            badges.append('<span class="badge b-org">Class II</span>')
        elif hz.startswith("Class III"):
            badges.append('<span class="badge b-amb">Class III</span>')
        elif hz.startswith("Public Health Alert"):
            badges.append('<span class="badge b-dark">Public Health Alert</span>')
    for flag in r.get("flags") or []:
        cls = "b-red" if "do not drive" in flag else "b-org"
        badges.append(f'<span class="badge {cls}">⚠ {T.esc(flag)}</span>')
    if r["agency_key"] == "nhtsa" and hz:
        comp = hz.title().replace(":", ": ")
        badges.append(f'<span class="badge b-mut">Component: {T.esc(comp)}</span>')
    if r.get("units"):
        badges.append(f'<span class="badge b-dark">Units affected: {T.esc(r["units"])} (as published)</span>')
    return badges


def first_sentence(text, cap=300):
    t = " ".join((text or "").split())
    if not t:
        return ""
    m = re.search(r"[.!?]\s", t[40:])
    if m and 40 + m.start() + 1 <= cap:
        return t[:40 + m.start() + 1]
    return t[:cap].rstrip() + ("…" if len(t) > cap else "")


def action_box(r):
    badges = risk_badges(r)
    lead = first_sentence(r["remedy"]) if r["remedy"] else ""
    if not badges and not lead:
        return ""
    box = '<div class="card actionbox">'
    if badges:
        box += '<div class="badges">' + "".join(badges) + "</div>"
    if lead:
        box += (f'<p><strong>What to do</strong> <span class="small">(from '
                f'{T.esc(r["agency"])}\'s published remedy — the full text is '
                f'below)</span></p><p>{T.esc(lead)}</p>')
    else:
        box += (f'<p><strong>What to do:</strong> the {T.esc(r["agency"])} record '
                f'for this recall does not include remedy text. See the official '
                f'notice for what to do.</p>')
    box += (f'<p><a class="official" href="{T.esc(r["url"])}" rel="noopener">'
            f'Official notice at {T.esc(r["agency"])} →</a></p></div>')
    return box


# ---------- page builders ----------

def build_home(recalls, by_cat, recent30):
    latest = recalls[:25]
    top1 = None
    for r in recalls:
        n = parse_units(r.get("units"))
        if n and (top1 is None or n > top1[0]):
            top1 = (n, r)
    record_card = ""
    if top1:
        n, r = top1
        record_card = f"""
<div class="card"><h2>From the record books</h2>
<p>The largest single campaign in our records covered
<strong>{n:,}</strong> vehicles: {T.esc(r['firm'] or '')} — {T.esc(r['title'] or r['hazard'] or '')},
announced {fmt_date(r['date'])}. See how it compares with the rest of
the list.</p>
<p><a class="official" href="largest/index.html">The largest recalls in history →</a></p></div>
"""
    stats = stats_block(
        [(f"{len(recalls):,}", "Recalls in our records"),
         (f"{recent30:,}", "Announced in the last 30 days")]
        + [(f"{len(by_cat[k]):,}", f"{label} recalls") for k, label, _ in CATEGORIES])
    body = f"""
<h1>Recalls today — {fmt_day(TODAY)}</h1>
<p>Every US recall published by the FDA, the USDA Food Safety and
Inspection Service, the CPSC and NHTSA, collected automatically from the
agencies' own data feeds and republished exactly as announced.</p>
{stats}
{chart_card("Recalls by month", svg_bars(monthly_pairs(recalls)),
            "Recalls announced in each of the last 12 months, by the announcement dates in the agency records.")}
{record_card}
<div class="card"><h2>Check your stuff</h2>
<p>Is your car, your food or a product in your home recalled? Use the
<a href="search/index.html"><strong>search page</strong></a> to look up any
recall by name or brand — or pick your vehicle's year, make and model and
see every NHTSA campaign that covers it.</p>
<p><a class="official" href="search/index.html">Search recalls &amp; check your vehicle →</a></p></div>
<div class="card"><h2>The stories behind the biggest recalls</h2>
<p>From about 67 million Takata airbags to the 1982 Tylenol poisonings:
the ten biggest recalls ever, ranked by scale, with the figures as the
agencies published them.</p>
<p><a href="history/index.html">The ten largest recalls in history →</a></p></div>
<div class="card"><h2>Latest recalls</h2>
{recall_rows(latest, "")}
<p><a href="days/today/index.html">All recalls announced today →</a></p></div>
"""
    for key, label, path in CATEGORIES:
        recs = by_cat[key]
        if not recs:
            continue
        body += (f'<div class="card"><h2>Latest {T.esc(label)} recalls</h2>'
                 f'{recall_rows(recs, "", limit=5)}'
                 f'<p><a href="{path}/index.html">All {T.esc(label)} recalls →</a></p></div>')
    body += T.notice_box()
    emit("", "Recalls Today — food, drug, product and vehicle recalls | RecallWire",
         "The latest US food, drug, medical device, product and vehicle recalls "
         "from the FDA, USDA, CPSC and NHTSA, updated automatically from the "
         "official feeds.", body, "home", freq="hourly")


def build_recall_page(r, by_firm, by_triple):
    path = recall_path(r)
    root = "../../"
    facts = [("Agency", T.esc(r["agency"])),
             ("Recall number" if r["agency_key"] != "nhtsa" else "NHTSA campaign number",
              T.esc(r["number"])),
             ("Announced", fmt_date(r["date"]))]
    if r.get("report_date") and r["report_date"] != r["date"]:
        facts.append(("FDA enforcement report date", fmt_date(r["report_date"])))
    if r["firm"]:
        fk = util.firm_key(r["firm"])
        firm_html = T.esc(r["firm"])
        if fk and len(by_firm.get(fk, [])) > 1:
            firm_html = (f'<a href="{root}brands/{fk}/index.html">{firm_html}</a> '
                         f'<span class="small">({len(by_firm[fk])} recalls in our records)</span>')
        facts.append(("Recalling firm", firm_html))
    facts.append(("Category", T.esc(CAT_LABEL.get(r["category"], r["category"] or "—"))))
    if r["hazard"]:
        label = "Classification" if r["agency_key"] in ("fda", "fsis") else \
            ("Component" if r["agency_key"] == "nhtsa" else "Hazard")
        cls = ' class="cls1"' if r["hazard"].startswith("Class I") else \
            (' class="cls2"' if r["hazard"].startswith("Class II") else "")
        facts.append((label, f'<span{cls}>{T.esc(r["hazard"])}</span>'))
    if r["status"]:
        facts.append(("Status (as published)", T.esc(r["status"])))
    if r.get("units"):
        facts.append(("Potentially affected units (as published)", T.esc(r["units"])))
    if r.get("mfr_number"):
        facts.append(("Manufacturer's own campaign number", T.esc(r["mfr_number"])))
    for flag in r.get("flags") or []:
        facts.append(("NHTSA safety flag", f"<strong>{T.esc(flag)}</strong>"))
    rows = "".join(f"<tr><th>{k}</th><td>{v}</td></tr>" for k, v in facts)

    body = f"""
<h1>{T.esc(r['firm'] or r['agency'])} recall {T.esc(r['number'])}</h1>
<p>{T.agency_chip(r['agency'])} <span class="small">{fmt_date(r['date'])} ·
{T.esc(CAT_LABEL.get(r['category'], ''))}</span></p>
{T.notice_box()}
{action_box(r)}
<div class="card"><table>{rows}</table></div>
"""
    if r["title"]:
        body += f'<div class="card"><h2>What was recalled</h2><p>{T.esc(r["title"])}</p></div>'
    if r["products"]:
        items = []
        for p in r["products"]:
            chunk = ""
            if p.get("name"):
                chunk += f"<p><strong>{T.esc(p['name'])}</strong></p>"
            if p.get("code_info"):
                chunk += (f'<p class="small">Identifiers exactly as published by '
                          f'{T.esc(r["agency"])}:</p>'
                          f'<pre class="codes">{T.esc(p["code_info"])}</pre>')
            if p.get("quantity"):
                chunk += (f'<p class="small">Quantity as published: '
                          f'{T.esc(p["quantity"])}</p>')
            if chunk:
                items.append(f"<li>{chunk}</li>")
        if items:
            body += ('<div class="card"><h2>Products and identifiers</h2>'
                     '<ul class="events">' + "\n".join(items) + "</ul></div>")
    if r["vehicles"]:
        links = []
        for v in r["vehicles"][:40]:
            key = (str(v["year"]), (v["make"] or "").upper(), (v["model"] or "").upper())
            if key in by_triple:
                links.append(
                    f'<li><a href="{root}vehicles/{util.slugify(v["make"])}/'
                    f'{v["year"]}-{util.slugify(v["model"])}/index.html">'
                    f'{T.esc(v["year"])} {T.esc(v["make"])} {T.esc(v["model"])}</a></li>')
        if links:
            more = (f'<p class="small">…and {len(r["vehicles"]) - 40} more vehicles; '
                    f'see the official notice for the full list.</p>'
                    if len(r["vehicles"]) > 40 else "")
            body += ('<div class="card"><h2>Vehicles covered</h2><ul class="events">'
                     + "\n".join(links) + "</ul>" + more + "</div>")
    if r["distribution_text"] or r["states"]:
        dist = ""
        if r["distribution_text"]:
            dist += f"<p>{T.esc(r['distribution_text'])}</p>"
        if r["states"] == ["US"]:
            dist += ('<p class="small">The notice states distribution was '
                     'nationwide.</p>')
        elif r["states"]:
            links = ", ".join(
                f'<a href="{root}states/{c.lower()}/index.html">{T.esc(util.STATES.get(c, c))}</a>'
                for c in r["states"])
            dist += f'<p class="small">State pages: {links}</p>'
        body += f'<div class="card"><h2>Where it was distributed</h2>{dist}</div>'
    if r["reason"]:
        heading = "Why it was recalled" if r["agency_key"] != "nhtsa" else "The defect, as reported to NHTSA"
        body += f'<div class="card"><h2>{heading}</h2>{paras(r["reason"])}</div>'
    if r["consequence"]:
        body += (f'<div class="card"><h2>Consequence, as reported</h2>'
                 f'{paras(r["consequence"])}</div>')
    remedy_body = paras(r["remedy"]) if r["remedy"] else (
        f'<p>The {T.esc(r["agency"])} record for this recall does not include '
        f'remedy text. See the official notice for what to do.</p>')
    body += f"""
<div class="card"><h2>What to do — the remedy published by {T.esc(r['agency'])}</h2>
{remedy_body}
<p><a class="official" href="{T.esc(r['url'])}" rel="noopener">Official notice at {T.esc(r['agency'])} →</a></p>
<p class="small">Source: {T.esc(r['agency'])}. The text above is reproduced
from the agency's record; RecallWire adds no advice of its own.</p></div>
"""
    fk = util.firm_key(r["firm"]) if r["firm"] else None
    if fk and len(by_firm.get(fk, [])) > 1:
        others = [o for o in by_firm[fk] if o["id"] != r["id"]][:6]
        if others:
            body += (f'<div class="card"><h2>Other recalls by {T.esc(r["firm"])}</h2>'
                     f'{recall_rows(others, root)}</div>')
    emit(path, f"{r['firm'] or r['agency']} recall {r['number']} — {r['hazard'] or r['title'] or 'recall details'}",
         f"{r['agency']} recall {r['number']} by {r['firm'] or 'the agency'} "
         f"announced {fmt_date(r['date'])}: products, identifiers, distribution "
         f"and the agency's remedy, exactly as published.",
         body, "recall_page", lastmod=r["date"], freq="monthly")


def build_category(key, label, path, recs, recent30, extra=""):
    stats = stats_block([(f"{len(recs):,}", f"{label} recalls in our records"),
                         (f"{recent30:,}", "Announced in the last 30 days")])
    body = f"""
<h1>{T.esc(label)} recalls</h1>
{stats}
{chart_card(f"{label} recalls by month", svg_bars(monthly_pairs(recs)),
            "Recalls announced in each of the last 12 months, by the announcement dates in the agency records.")}
<div class="card"><h2>Latest {T.esc(label.lower())} recalls</h2>
{recall_rows(recs, "../", limit=100)}
</div>
{extra}
"""
    emit(f"{path}/", f"{label} recalls — latest US {label.lower()} recalls | RecallWire",
         f"Latest US {label.lower()} recalls from the official agency feeds: "
         f"{len(recs)} in our records, newest first.", body, "category_hub")


def build_brand(fk, display, recs):
    agencies = ", ".join(sorted({r["agency"] for r in recs}))
    charts = ""
    if len(recs) >= 3:
        charts += chart_card("Recall timeline", svg_bars(timeline_pairs(recs)),
                             "Recalls by this firm per month (per year when the history spans more than two years), by announcement date.")
    agency_counts = Counter(r["agency"] for r in recs)
    if len(agency_counts) > 1:
        charts += chart_card("Recalls by agency",
                             svg_hbars(sorted(agency_counts.items(), key=lambda kv: -kv[1])),
                             "The agencies whose feeds carry this firm's recalls.")
    body = f"""
<h1>Recalls by {T.esc(display)}</h1>
<p><strong>{len(recs)}</strong> recalls by this firm appear in our records
({T.esc(agencies)}), newest first. This page groups spelling variants of
the firm's name as published by the agencies.</p>
{charts}
<div class="card">{recall_rows(recs, "../../")}</div>
"""
    emit(f"brands/{fk}/", f"{display} recalls — full recall history | RecallWire",
         f"Every recall by {display} in our records ({len(recs)}), from the "
         f"official FDA, USDA, CPSC and NHTSA feeds.", body, "brand_page",
         lastmod=recs[0]["date"] if recs else None)


def build_brands_index(firms):
    lis = [f'<li><a href="../brands/{fk}/index.html">{T.esc(name)}</a> '
           f'<span class="small">— {n} recalls</span></li>' for fk, name, n in firms]
    body = ("<h1>Brands and recalling firms</h1>"
            f"<p>{len(firms)} firms have recalls in our records.</p>"
            '<div class="card"><ul class="events">' + "\n".join(lis) + "</ul></div>")
    emit("brands/", "Recalls by brand and firm | RecallWire",
         "Every recalling firm in our records, with its recall count and full "
         "recall history.", body, "brands_index")


def vehicle_key(v):
    return (str(v["year"]), (v["make"] or "").upper(), (v["model"] or "").upper())


def build_vehicle(triple, display, recs):
    year, make, model = triple
    mslug = util.slugify(make)
    body = f"""
<h1>{T.esc(display)} recalls</h1>
<p><strong>{len(recs)}</strong> NHTSA recall campaigns cover the
{T.esc(display)} in our records, newest first. Campaign details, the
defect and the manufacturer's remedy are on each campaign page.</p>
<div class="card">{recall_rows(recs, "../../../")}</div>
<p><a href="../../../vehicles/{mslug}/index.html">All {T.esc(make.title() if make.isupper() else make)} recalls →</a></p>
"""
    emit(f"vehicles/{mslug}/{year}-{util.slugify(model)}/",
         f"{display} recalls — {len(recs)} NHTSA campaigns | RecallWire",
         f"Every NHTSA recall campaign for the {display}: defect, consequence "
         f"and remedy for each of the {len(recs)} campaigns.", body,
         "vehicle_page", lastmod=recs[0]["date"] if recs else None, freq="monthly")


def build_make(mslug, display, triples, recs):
    rows = []
    for (year, make, model), trecs in triples:
        rows.append(
            f'<li><a href="../../../vehicles/{mslug}/{year}-{util.slugify(model)}/index.html">'
            f'{T.esc(year)} {T.esc(model)}</a> '
            f'<span class="small">— {len(trecs)} campaigns</span></li>')
    body = f"""
<h1>{T.esc(display)} recalls</h1>
<p><strong>{len(recs)}</strong> NHTSA campaigns for this make appear in
our records. Pick a model year and model for its full campaign history.</p>
<div class="card"><h2>Models</h2><ul class="events">{''.join(rows)}</ul></div>
<div class="card"><h2>Latest campaigns</h2>{recall_rows(recs, "../../../", limit=25)}</div>
"""
    emit(f"vehicles/{mslug}/", f"{display} recalls — models and campaigns | RecallWire",
         f"Every NHTSA recall campaign for {display} vehicles in our records, "
         f"by model year and model.", body, "make_hub",
         lastmod=recs[0]["date"] if recs else None)


def build_state(code, name, own, nationwide):
    total = len(own) + len(nationwide)
    body = f"""
<h1>Recalls distributed in {T.esc(name)}</h1>
<p><strong>{len(own)}</strong> recalls in our records name
{T.esc(name)} in their published distribution, plus
<strong>{len(nationwide)}</strong> recalls the agencies describe as
distributed nationwide. Newest first.</p>
<div class="card">{recall_rows(own + nationwide, "../../", limit=150)}</div>
"""
    if total > 150:
        body += f'<p class="small">Showing the latest 150 of {total} recalls.</p>'
    emit(f"states/{code.lower()}/", f"Recalls in {name} — food, product and vehicle recalls | RecallWire",
         f"Recalls whose official notices name {name} in their distribution, "
         f"plus nationwide recalls: {total} in our records.", body, "state_page")


TILE_POS = {
    "WA": (0, 0), "OR": (0, 1), "CA": (0, 2), "AK": (0, 4), "ID": (1, 0),
    "NV": (1, 1), "UT": (1, 2), "AZ": (1, 3), "HI": (1, 4), "MT": (2, 0),
    "WY": (2, 1), "CO": (2, 2), "NM": (2, 3), "ND": (3, 0), "SD": (3, 1),
    "NE": (3, 2), "KS": (4, 2), "OK": (4, 3), "TX": (4, 4), "MN": (4, 0),
    "IA": (4, 1), "MO": (5, 3), "AR": (5, 4), "LA": (5, 5), "WI": (5, 0),
    "IL": (5, 1), "MI": (6, 0), "IN": (6, 1), "KY": (6, 2), "TN": (6, 3),
    "MS": (6, 4), "OH": (7, 1), "WV": (7, 2), "GA": (7, 3), "AL": (7, 4),
    "PA": (8, 1), "VA": (8, 2), "NC": (8, 3), "SC": (8, 4), "FL": (8, 5),
    "VT": (9, 0), "NY": (9, 1), "NJ": (9, 2), "MD": (9, 3), "NH": (10, 0),
    "MA": (10, 1), "CT": (10, 2), "DE": (10, 3), "DC": (10, 4), "ME": (11, 0),
    "RI": (11, 1),
}
TILE_SHADES = ["#e8edf3", "#bcd3ee", "#7fa8d9", "#3d78c2", "#0b5394"]


def state_map_svg(own_counts, linked):
    """Tile-grid US map: one labelled square per state + DC, shaded by how
    many recalls name the state in their published distribution."""
    nonzero = sorted(c for c in own_counts.values() if c > 0)
    if not nonzero:
        return ""
    def cut(p):
        return nonzero[min(len(nonzero) - 1, int(p * len(nonzero)))]
    b1, b2, b3 = cut(0.34), cut(0.67), cut(0.9)

    def bucket(n):
        if n <= 0:
            return 0
        if n <= b1:
            return 1
        if n <= b2:
            return 2
        if n <= b3:
            return 3
        return 4

    cell, size = 56, 52
    W = 12 * cell
    H = 6 * cell
    parts = [f'<svg class="chart" viewBox="0 0 {W} {H}" role="img" aria-label="Map of recalls by state">']
    for code, (col, row) in TILE_POS.items():
        n = own_counts.get(code, 0)
        bk = bucket(n)
        fill = TILE_SHADES[bk]
        ink = "#ffffff" if bk >= 3 else "#1a2332"
        sub = "#dbe7f5" if bk >= 3 else "#5a6a7f"
        x, y = col * cell + 2, row * cell + 2
        tile = (f'<rect x="{x}" y="{y}" width="{size}" height="{size}" rx="7" fill="{fill}">'
                f'<title>{T.esc(util.STATES.get(code, code))}: {n:,} recalls naming this state</title></rect>'
                f'<text x="{x + size // 2}" y="{y + 23}" font-size="15" font-weight="700" '
                f'text-anchor="middle" fill="{ink}">{code}</text>'
                f'<text x="{x + size // 2}" y="{y + 40}" font-size="11" '
                f'text-anchor="middle" fill="{sub}">{n:,}</text>')
        if code in linked:
            tile = f'<a href="../states/{code.lower()}/index.html">{tile}</a>'
        parts.append(tile)
    parts.append("</svg>")
    legend = ('<p class="small">Recalls naming the state:'
              f'<span class="sw" style="background:{TILE_SHADES[0]}"></span>0'
              f'<span class="sw" style="background:{TILE_SHADES[1]}"></span>1–{b1:,}'
              f'<span class="sw" style="background:{TILE_SHADES[2]}"></span>up to {b2:,}'
              f'<span class="sw" style="background:{TILE_SHADES[3]}"></span>up to {b3:,}'
              f'<span class="sw" style="background:{TILE_SHADES[4]}"></span>more than {b3:,}</p>')
    return "".join(parts) + legend


def build_states_index(state_counts, own_counts, nationwide_n):
    lis = [f'<li><a href="../states/{c.lower()}/index.html">{T.esc(util.STATES.get(c, c))}</a> '
           f'<span class="small">— {n} recalls distributed there (incl. nationwide)</span></li>'
           for c, n in state_counts]
    linked = {c for c, _ in state_counts}
    map_html = state_map_svg(own_counts, linked)
    map_card = ""
    if map_html:
        map_card = (f'<div class="card"><h2>Map — recalls by state</h2>{map_html}'
                    f'<p class="small">Each square is a state (plus DC), shaded by '
                    f'how many recalls in our records name it in their published '
                    f'distribution. The {nationwide_n:,} recalls described as '
                    f'distributed nationwide are counted in every state\'s list '
                    f'below but are not part of the shading. Tap a shaded state '
                    f'for its page.</p></div>')
    body = ("<h1>Recalls by state</h1><p>States are included only where an "
            "official notice names the state (or states nationwide "
            "distribution) in its distribution information.</p>"
            + map_card
            + '<div class="card"><ul class="events">' + "\n".join(lis) + "</ul></div>")
    emit("states/", "Recalls by state | RecallWire",
         "Recalls by US state, from the distribution information in the "
         "official agency notices.", body, "states_index")


def parse_units(u):
    s = (u or "").replace(",", "").strip()
    return int(s) if s.isdigit() else None


def build_largest(recalls, by_firm):
    ranked = []
    for r in recalls:
        n = parse_units(r.get("units"))
        if n:
            ranked.append((n, r))
    ranked.sort(key=lambda t: (-t[0], t[1]["date"] or ""))
    top = ranked[:50]
    n_ge_1m = sum(1 for n, _ in ranked if n >= 1_000_000)
    total_units = sum(n for n, _ in ranked)
    takata = [(n, r) for n, r in ranked if "TAKATA" in (r["firm"] or "").upper()]
    takata_units = sum(n for n, _ in takata)

    rows = []
    for i, (n, r) in enumerate(top, 1):
        title = r["title"] or r["hazard"] or "Recall"
        firm_html = T.esc(r["firm"] or "")
        fk = util.firm_key(r["firm"]) if r["firm"] else None
        if fk and fk in by_firm:
            firm_html = f'<a href="../brands/{fk}/index.html">{firm_html}</a>'
        rows.append(
            f'<tr><td>{i}</td>'
            f'<td><strong><a href="../{recall_path(r)}index.html">{T.esc(title)}</a></strong>'
            f'<br><span class="small">{T.esc(r["hazard"] or "")} · Campaign {T.esc(r["number"])}</span></td>'
            f'<td>{firm_html}</td><td>{fmt_date(r["date"])}</td>'
            f'<td class="n"><strong>{n:,}</strong></td></tr>')
    table = ('<table class="list"><tr><th>#</th><th>Recall</th><th>Firm</th>'
             '<th>Announced</th><th class="n">Potentially affected</th></tr>'
             + "".join(rows) + "</table>")

    body = f"""
<h1>The largest recalls in history</h1>
<p>The biggest single recall campaigns in our records, ranked by the
number of vehicles NHTSA's reports list as potentially affected. The
list is dominated by one defect — Takata air bags — explained below.
For the stories behind the famous recalls, see
<a href="../history/index.html">the ten largest recalls in history</a>.</p>
{stats_block([(f"{n_ge_1m:,}", "Campaigns covering a million vehicles or more"),
              (f"{len(ranked):,}", "Campaigns with a published vehicle count"),
              (f"{total_units:,}", "Published vehicle counts, all campaigns combined")])}
<div class="card"><h2>The 50 largest campaigns</h2>
{table}
<p class="small">A vehicle covered by two campaigns counts in both — the
combined figure above is the sum of the published campaign figures, not
a count of distinct vehicles.</p></div>
<div class="card"><h2>Why Takata tops the list</h2>
<p>Takata's air bag inflators could explode when the air bag deployed,
sending metal fragments into the cabin. Because the inflators were sold
to nearly every major carmaker, the recall was announced manufacturer
by manufacturer and region by region from 2015 onward — which is why it
appears here as many separate campaigns ({len(takata)} Takata campaigns
in our records, their published figures summing to {takata_units:,}
vehicles) rather than one line. NHTSA puts the full Takata recall at
approximately <strong>67 million air bags</strong> in tens of millions
of vehicles, and has confirmed 28 deaths in the United States from
exploding Takata inflators. <a href="https://www.nhtsa.gov/equipment/takata-recall-spotlight"
rel="noopener">NHTSA's Takata recall spotlight →</a></p></div>
<div class="card"><h2>How this ranking works</h2>
<p>Only NHTSA publishes a comparable "potentially affected" count for
every campaign, so this ranking covers the vehicle campaigns in our
records (announced from 2010 onward). Food recalls are measured in
pounds, cases or establishments, and the other agencies often state
quantities in prose or not at all — figures that cannot be ranked on
the same scale without guessing, and this site does not guess. Every
figure above is the number in the agency's own record, and each row
links to the campaign's full page.</p></div>
{T.notice_box()}
"""
    emit("largest/", "The largest recalls in history — ranked by vehicles affected | RecallWire",
         "The 50 largest US recall campaigns in our records, ranked by "
         "NHTSA's published potentially-affected vehicle counts, and why "
         "Takata air bags dominate the list.", body, "largest_page", freq="weekly")


def build_daily(day, recs, is_today_alias=False):
    label = fmt_day(day)
    body = f"""
<h1>Recalls announced — {T.esc(label)}</h1>
<p><strong>{len(recs)}</strong> recalls were announced by US agencies on
this date, from the announcement dates in the agencies' own records.</p>
<div class="card">{recall_rows(recs, "../../")}</div>
"""
    if is_today_alias:
        emit("days/today/", f"Recalls announced today — {label} | RecallWire",
             f"Recalls announced today, {label}: {len(recs)} from the FDA, USDA, "
             f"CPSC and NHTSA.", body, "daily_page", freq="hourly")
    else:
        emit(f"days/{day.isoformat()}/", f"Recalls announced — {label} | RecallWire",
             f"All recalls announced by US agencies on {label}: {len(recs)} "
             f"recalls with products, identifiers and remedies.", body,
             "daily_page", lastmod=day.isoformat(), freq="monthly")


def build_weekly(monday, recs):
    iso = monday.isocalendar()
    key = f"{iso[0]}-w{iso[1]:02d}"
    label = fmt_day(monday)
    body = f"""
<h1>Recalls announced in the week of {T.esc(label)}</h1>
<p><strong>{len(recs)}</strong> recalls were announced by US agencies in
this week, from the announcement dates in the agencies' own records.</p>
<div class="card">{recall_rows(recs, "../../", limit=300)}</div>
"""
    if len(recs) > 300:
        body += f'<p class="small">Showing the latest 300 of {len(recs)}.</p>'
    emit(f"weeks/{key}/", f"Recalls announced in the week of {label} | RecallWire",
         f"US recalls announced in the week of {label}: {len(recs)} recalls "
         f"from the FDA, USDA, CPSC and NHTSA.", body, "weekly_page",
         lastmod=monday.isoformat(), freq="monthly")
    return key, label, len(recs)


def build_archive(weeks, days):
    wlis = [f'<li><a href="../weeks/{k}/index.html">Week of {T.esc(label)}</a> '
            f'<span class="small">— {n} recalls</span></li>' for k, label, n in weeks]
    dlis = [f'<li><a href="../days/{d.isoformat()}/index.html">{fmt_day(d)}</a> '
            f'<span class="small">— {n} recalls</span></li>' for d, n in days]
    body = ("<h1>Recall archive</h1>"
            '<div class="card"><h2>Recent days</h2><ul class="events">'
            + "\n".join(dlis) + "</ul></div>"
            '<div class="card"><h2>Weeks</h2><ul class="events">'
            + "\n".join(wlis) + "</ul></div>")
    emit("archive/", "Recall archive — daily and weekly roundups | RecallWire",
         "Daily and weekly roundups of US recalls, by the announcement dates "
         "in the official agency records.", body, "archive_index", freq="weekly")


SEARCH_SCRIPT = """
<script>
const ROOT = "%%ROOT%%";
const MONTHS = ["January","February","March","April","May","June","July",
  "August","September","October","November","December"];
let INDEX = null, VEHICLES = null;
function esc(s){return String(s == null ? "" : s).replace(/[&<>"']/g,
  c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));}
function fmtDate(iso){ if(!iso) return "Date not published";
  const p = String(iso).split("-"); if(p.length < 3) return esc(iso);
  return MONTHS[parseInt(p[1],10)-1] + " " + parseInt(p[2],10) + ", " + p[0]; }
function chip(a){ return '<span class="agency ' + esc(String(a).replace(/ /g,"-")) +
  '">' + esc(a) + '</span>'; }
function row(r){ const firm = r.f ? " \\u2014 " + esc(r.f) : "";
  const date = r.d ? fmtDate(r.d) + " \\u00b7 " : "";
  return '<li>' + chip(r.a) + ' <strong><a href="' + ROOT + r.u + 'index.html">' +
    esc(r.t || "Recall") + '</a></strong>' + firm +
    '<br><span class="small">' + date + 'Recall ' + esc(r.n) + ' \\u00b7 ' +
    esc(r.cl) + '</span></li>'; }
const qEl = document.getElementById('q'), catEl = document.getElementById('cat'),
  outEl = document.getElementById('results'), stEl = document.getElementById('status');
function runSearch(){ if(!INDEX){ stEl.textContent = "Loading the recall index\\u2026"; return; }
  const terms = qEl.value.toLowerCase().split(/\\s+/).filter(Boolean);
  const c = catEl.value;
  if(!terms.length){ outEl.innerHTML = "";
    stEl.textContent = INDEX.length.toLocaleString() +
      " recalls are searchable. Start typing to filter them."; return; }
  const hits = [];
  for(const r of INDEX){ if(c && r.c !== c) continue;
    let ok = true;
    for(const t of terms){ if(!r._h.includes(t)){ ok = false; break; } }
    if(ok){ hits.push(r); if(hits.length >= 4000) break; } }
  stEl.textContent = !hits.length ? "No recalls match that search." :
    hits.length.toLocaleString() + " matching recall" + (hits.length === 1 ? "" : "s") +
    (hits.length > 100 ? " \\u2014 showing the first 100, newest first." : ", newest first.");
  outEl.innerHTML = '<ul class="events">' + hits.slice(0,100).map(row).join("") + '</ul>'; }
let timer = null;
qEl.addEventListener('input', () => { clearTimeout(timer); timer = setTimeout(runSearch, 150); });
catEl.addEventListener('change', runSearch);
const yEl = document.getElementById('vy'), mEl = document.getElementById('vm'),
  dEl = document.getElementById('vd'), vOut = document.getElementById('vresults'),
  vSt = document.getElementById('vstatus');
function fill(sel, items, placeholder){ sel.innerHTML = '<option value="">' + placeholder +
  '</option>' + items.map(v => '<option value="' + esc(v) + '">' + esc(v) + '</option>').join("");
  sel.disabled = !items.length; }
yEl.addEventListener('change', () => { vOut.innerHTML = ""; vSt.textContent = "";
  const makes = [...new Set(VEHICLES.filter(v => v[0] === yEl.value).map(v => v[1]))].sort();
  fill(mEl, makes, "Make"); fill(dEl, [], "Model"); });
mEl.addEventListener('change', () => { vOut.innerHTML = ""; vSt.textContent = "";
  const models = [...new Set(VEHICLES.filter(v => v[0] === yEl.value && v[1] === mEl.value)
    .map(v => v[2]))].sort();
  fill(dEl, models, "Model"); });
dEl.addEventListener('change', () => { vOut.innerHTML = ""; vSt.textContent = "";
  if(!dEl.value) return;
  const entry = VEHICLES.find(v => v[0] === yEl.value && v[1] === mEl.value && v[2] === dEl.value);
  if(!entry) return;
  const label = entry[0] + " " + entry[1] + " " + entry[2];
  vSt.innerHTML = "<strong>" + entry[3] + " NHTSA campaign" + (entry[3] === 1 ? "" : "s") +
    "</strong> cover the " + esc(label) + " in our records.";
  let html = '<p class="go"><a class="official" href="' + ROOT + entry[4] +
    'index.html">See all ' + esc(label) + ' recalls \\u2192</a></p>';
  if(INDEX){ const key = entry[0] + "|" + entry[1] + "|" + entry[2];
    const hits = INDEX.filter(r => r.v && r.v.includes(key));
    if(hits.length){ html += '<h2>Most recent campaigns</h2><ul class="events">' +
      hits.slice(0,25).map(row).join("") + '</ul>' +
      (hits.length > 25 ? '<p class="small">Showing the 25 most recent; the vehicle page lists them all.</p>' : ""); } }
  vOut.innerHTML = html; });
Promise.all([
  fetch(ROOT + "search-index.json").then(r => r.json()),
  fetch(ROOT + "vehicles-index.json").then(r => r.json())
]).then(([idx, veh]) => {
  INDEX = idx; VEHICLES = veh;
  for(const r of INDEX){ r._h = (r.t + " " + r.f + " " + r.h + " " + r.p + " " + r.s +
    " " + r.n + " " + (r.v || []).join(" ").replace(/\\|/g, " ")).toLowerCase(); }
  fill(yEl, [...new Set(VEHICLES.map(v => v[0]))].sort().reverse(), "Year");
  runSearch();
}).catch(() => { stEl.textContent = "The search index could not be loaded. " +
  "The category, brand and state pages still list every recall."; });
</script>
"""


def build_search(recalls, by_triple):
    index = []
    for r in recalls:
        veh = []
        for v in r.get("vehicles") or []:
            veh.append(f"{v['year']}|{(v['make'] or '').upper()}|{(v['model'] or '').upper()}")
        products = "; ".join(p["name"] for p in r["products"] if p.get("name"))[:400]
        snippet = " ".join(((r["reason"] or "")[:250] + " " +
                            (r["consequence"] or "")[:250]).split())
        index.append({
            "t": r["title"] or r["hazard"] or "Recall",
            "f": r["firm"] or "",
            "a": r["agency"],
            "n": r["number"],
            "d": r["date"] or "",
            "c": r["category"],
            "cl": CAT_LABEL.get(r["category"], r["category"] or ""),
            "h": r["hazard"] or "",
            "p": products,
            "s": snippet,
            "v": veh[:40],
            "u": recall_path(r),
        })
    write("search-index.json",
          json.dumps(index, ensure_ascii=False, separators=(",", ":")))

    triples = []
    for (year, make, model), trecs in by_triple.items():
        path = f"vehicles/{util.slugify(make)}/{year}-{util.slugify(model)}/"
        triples.append([year, make, model, len(trecs), path])
    triples.sort(key=lambda t: (t[1], -int(t[0]) if str(t[0]).isdigit() else 0, t[2]))
    write("vehicles-index.json",
          json.dumps(triples, ensure_ascii=False, separators=(",", ":")))

    root = "../" * "search/".count("/")
    cat_options = '<option value="">All categories</option>' + "".join(
        f'<option value="{k}">{T.esc(label)}</option>' for k, label, _ in CATEGORIES)
    body = f"""
<h1>Search recalls &amp; check your vehicle</h1>
<p>Two ways to check whether something you own is recalled. Both run on
data downloaded with this page — nothing you type leaves your device.</p>
<div class="card tool"><h2>Is your vehicle recalled?</h2>
<p>Pick your vehicle's year, make and model to see every NHTSA recall
campaign that covers it in our records.</p>
<div class="row">
<select id="vy" disabled><option value="">Year</option></select>
<select id="vm" disabled><option value="">Make</option></select>
<select id="vd" disabled><option value="">Model</option></select>
</div>
<p id="vstatus"></p>
<div id="vresults"></div>
</div>
<div class="card tool"><h2>Search all recalls</h2>
<p>Search by product name, brand, firm or recall number — for example
<em>peanut butter</em>, <em>stroller</em> or a brand name.</p>
<input type="text" id="q" placeholder="Type to search…" autocomplete="off">
<select id="cat">{cat_options}</select>
<p id="status" class="small">Loading the recall index…</p>
<div id="results"></div>
</div>
{T.notice_box()}
{SEARCH_SCRIPT.replace("%%ROOT%%", root)}
"""
    emit("search/", "Search recalls & check your vehicle | RecallWire",
         "Search every US food, drug, product and vehicle recall by name or "
         "brand, and check any vehicle by year, make and model for NHTSA "
         "recall campaigns.", body, "search_page", freq="weekly")


def build_history():
    """The /history/ section: a hub ranking the largest recalls in
    history and one page per recall. All content comes from
    history_data.py — agency-published figures only, each entry naming
    its sources."""
    import history_data as HD
    for h in HD.RECALLS:
        rows = "\n".join(
            f'<tr><th scope="row">{T.esc(k)}</th><td>{T.esc(v)}</td></tr>'
            for k, v in h["facts"])
        paras = "\n".join(f"<p>{T.esc(p)}</p>" for p in h["paras"])
        srcs = " · ".join(
            f'<a href="{T.esc(url)}" rel="noopener">{T.esc(label)}</a>'
            for label, url in h["sources"])
        body = f"""
<h1>{T.esc(h["event_name"])}</h1>
<p class="small">{T.esc(h["date_label"])} · {T.esc(h["category"])} · {T.esc(h["aka"])}</p>
<div class="card"><table>{rows}</table></div>
{paras}
<p class="small">Sources: {srcs}</p>
<p><a href="../index.html">← Largest recalls in history</a></p>
{T.notice_box()}
"""
        emit(f'history/{h["slug"]}/',
             f'{h["event_name"]} ({h["year"]}) | RecallWire',
             h["desc"], body, "history_page", freq="yearly")
    # --- hub ---
    rows = []
    for h in HD.RECALLS:
        rows.append(
            f'<tr><td>{h["rank"]}</td>'
            f'<td><a href="{h["slug"]}/index.html">'
            f'{T.esc(h["event_name"])}</a></td>'
            f'<td>{T.esc(h["scale"])}</td>'
            f'<td>{T.esc(h["category"])}</td>'
            f'<td>{T.esc(h["date_label"])}</td></tr>')
    feats = []
    for h in HD.RECALLS:
        if not h.get("featured"):
            continue
        feats.append(
            f'<div class="card"><h3><a href="{h["slug"]}/index.html">'
            f'{T.esc(h["event_name"])} ({h["year"]})</a></h3>'
            f'<p class="small">{T.esc(h["feat_text"])}</p></div>')
    hub = f"""
<h1>Largest Recalls in History</h1>
<p class="small">The ten biggest recalls ever — ranked by scale</p>
<div class="card">
<p>Every figure on these pages comes from the agency that published it
— NHTSA, CPSC, the FDA, the CDC, the US Department of Transportation
or the US Department of Justice — or another reputable source named on
the entry page. The ranking is by the headline unit count, but the
measures differ across categories (inflators, bottles, units, vehicles,
tires, phones, products, cases), so treat it as a rough ordering by
scale rather than a precise comparison.</p>
<table class="list">
<tr><th>#</th><th>Recall</th><th>Scale</th><th>Category</th><th>Date</th></tr>
{"".join(rows)}
</table>
<p class="small">For the largest vehicle campaigns in this site's own records,
ranked by NHTSA's published potentially-affected counts, see
<a href="../largest/index.html">the largest recalls in our records</a>.</p>
</div>
<h2>Featured stories</h2>
{"".join(feats)}
{T.notice_box()}
"""
    emit("history/", "Largest Recalls in History | RecallWire",
         "The ten largest recalls in US history, ranked by scale: "
         "Takata airbags, the 1982 Tylenol poisonings, IKEA MALM "
         "dressers, Dieselgate, Toyota, Firestone tires, the GM ignition "
         "switch, the Galaxy Note 7, Peanut Corporation of America and "
         "Jensen Farms cantaloupe — with the figures as the agencies "
         "published them.",
         hub, "history_hub", freq="monthly")


def build_about():
    body = """
<h1>About RecallWire</h1>
<div class="card">
<p>RecallWire is an automated information site. It republishes public
recall data from four United States government agencies — the
<strong>Food and Drug Administration</strong> (food, drugs, medical
devices and pet food, via the openFDA enforcement reports), the
<strong>USDA Food Safety and Inspection Service</strong> (meat, poultry
and egg products), the <strong>Consumer Product Safety Commission</strong>
(consumer products) and the <strong>National Highway Traffic Safety
Administration</strong> (vehicles and vehicle equipment) — as web pages
generated automatically from the agencies' own data feeds.</p>
<h2>How it works</h2>
<p>A collector reads the agencies' public feeds on a schedule, stores
each recall exactly as published, and rebuilds the site. No figure or
identifier on this site is estimated or invented: lot codes, UPCs,
model numbers and campaign numbers are copied from the source record,
and if a feed did not publish a field, the page omits it. Each page is
dated by the announcement date in the agency's record — for the FDA
that is the recall initiation date in its enforcement data, for FSIS
the recall date, for the CPSC the recall date, and for NHTSA the date
its report was received.</p>
<h2>Coverage in this phase</h2>
<p>FDA enforcement reports from the last 180 days at launch, growing
daily; USDA FSIS recalls and public health alerts in full; CPSC recalls
from the last 24 months; NHTSA campaigns announced from 2010 onward.
State pages exist only where a notice's own distribution information
names the state (or states nationwide distribution).</p>
<h2>Not advice, and not the official source</h2>
<p>RecallWire is a republication service, not affiliated with any
agency, and it gives no medical or legal advice. The "what to do" text
on each page is the agency's own published remedy. Always confirm
details on the official agency page before acting: each recall page
links to it.</p>
</div>
"""
    emit("about/", "About RecallWire — data sources and method",
         "How RecallWire works: automated republication of FDA, USDA FSIS, "
         "CPSC and NHTSA recall data, with sources and coverage notes.",
         body, "about", freq="monthly")


# ---------- main ----------

def main():
    with open(CONFIG_PATH, encoding="utf-8") as fh:
        cfg = json.load(fh)
    base_url = cfg.get("base_url", "").rstrip("/")
    with open(STORE_PATH, encoding="utf-8") as fh:
        store = json.load(fh)

    recalls = sorted(store["recalls"].values(),
                     key=lambda r: (r["date"] or "", r["id"]), reverse=True)
    cutoff30 = (TODAY - timedelta(days=30)).isoformat()

    by_cat = defaultdict(list)
    by_firm = defaultdict(list)
    firm_names = defaultdict(Counter)
    by_triple = defaultdict(list)
    by_make = defaultdict(list)
    make_names = {}
    by_state = defaultdict(list)
    nationwide = []
    by_date = defaultdict(list)
    by_week = defaultdict(list)
    for r in recalls:
        by_cat[r["category"]].append(r)
        if r["firm"]:
            fk = util.firm_key(r["firm"])
            if fk:
                by_firm[fk].append(r)
                firm_names[fk][r["firm"]] += 1
        for v in r.get("vehicles") or []:
            key = vehicle_key(v)
            by_triple[key].append(r)
            mslug = util.slugify(key[1])
            by_make[mslug].append(r)
            make_names.setdefault(mslug, key[1])
        if r["states"] == ["US"]:
            nationwide.append(r)
        else:
            for c in r["states"] or []:
                by_state[c].append(r)
        d = util.iso_to_date(r["date"])
        if d:
            by_date[d].append(r)
            by_week[d - timedelta(days=d.weekday())].append(r)

    if os.path.exists(DIST):
        shutil.rmtree(DIST)
    os.makedirs(DIST)

    recent30 = sum(1 for r in recalls if (r["date"] or "") >= cutoff30)
    build_home(recalls, by_cat, recent30)

    for r in recalls:
        build_recall_page(r, by_firm, by_triple)

    # Vehicle structures first (the vehicles hub links to make hubs).
    make_triples = defaultdict(list)
    for key, trecs in by_triple.items():
        make_triples[util.slugify(key[1])].append((key, trecs))
    for (year, make, model), trecs in by_triple.items():
        display = f"{year} {make} {model}"
        build_vehicle((year, make, model), display, trecs)
    for mslug, triples in make_triples.items():
        triples_sorted = sorted(triples, key=lambda kt: (-int(kt[0][0]) if str(kt[0][0]).isdigit() else 0, kt[0][2]))
        display = make_names.get(mslug, mslug)
        build_make(mslug, display, triples_sorted, by_make[mslug])

    for key, label, path in CATEGORIES:
        recs = by_cat[key]
        r30 = sum(1 for r in recs if (r["date"] or "") >= cutoff30)
        extra = ""
        if key == "vehicles":
            lis = [f'<li><a href="../vehicles/{m}/index.html">{T.esc(make_names.get(m, m))}</a> '
                   f'<span class="small">— {len(by_make[m])} campaigns</span></li>'
                   for m in sorted(by_make, key=lambda m: -len(by_make[m]))]
            extra = ('<div class="card"><h2>Recalls by make</h2><ul class="events">'
                     + "\n".join(lis) + "</ul></div>")
        build_category(key, label, path, recs, r30, extra=extra)

    firm_list = []
    for fk, recs in by_firm.items():
        display = firm_names[fk].most_common(1)[0][0]
        build_brand(fk, display, recs)
        firm_list.append((fk, display, len(recs)))
    build_brands_index(sorted(firm_list, key=lambda x: -x[2]))

    state_counts = []
    for code in sorted(set(by_state) | {c for c in util.STATES}):
        own = by_state.get(code, [])
        if not own and not nationwide:
            continue
        if not own:
            continue  # a state page needs at least one recall naming the state
        build_state(code, util.STATES.get(code, code), own, nationwide)
        state_counts.append((code, len(own) + len(nationwide)))
    build_states_index(sorted(state_counts, key=lambda x: -x[1]),
                       {c: len(v) for c, v in by_state.items()}, len(nationwide))

    daily_cutoff = TODAY - timedelta(days=370)
    day_list = []
    for day in sorted(by_date, reverse=True):
        if day >= daily_cutoff:
            build_daily(day, by_date[day])
            day_list.append((day, len(by_date[day])))
    build_daily(TODAY, by_date.get(TODAY, []), is_today_alias=True)

    week_list = []
    for monday in sorted(by_week, reverse=True):
        week_list.append(build_weekly(monday, by_week[monday]))
    build_archive(week_list, day_list[:60])

    build_history()
    build_about()
    build_search(recalls, by_triple)
    build_largest(recalls, by_firm)

    write("404.html", T.page("Page not found", "Page not found", "",
                             "<h1>Page not found</h1><p>This page does not "
                             "exist. Try the <a href=\"index.html\">homepage</a> "
                             "or the <a href=\"archive/index.html\">archive</a>.</p>",
                             STAMP))
    counts["not_found"] = 1

    # sitemap.xml (+ chunked index when the URL count passes the
    # 50,000-URL sitemap protocol limit)
    def urlset(entries):
        items = []
        for path, lastmod, freq in entries:
            loc = f"{base_url}/{path}" if path else f"{base_url}/"
            items.append(f"<url><loc>{loc}</loc><lastmod>{lastmod}</lastmod>"
                         f"<changefreq>{freq}</changefreq></url>")
        return ('<?xml version="1.0" encoding="UTF-8"?>\n'
                '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
                + "\n".join(items) + "\n</urlset>\n")

    if len(sitemap) <= 45000:
        write("sitemap.xml", urlset(sitemap))
        n_maps = 1
    else:
        chunks = [sitemap[i:i + 45000] for i in range(0, len(sitemap), 45000)]
        index_items = []
        for i, chunk in enumerate(chunks, 1):
            write(f"sitemap-{i}.xml", urlset(chunk))
            index_items.append(f"<sitemap><loc>{base_url}/sitemap-{i}.xml</loc>"
                               f"<lastmod>{TODAY.isoformat()}</lastmod></sitemap>")
        write("sitemap.xml", '<?xml version="1.0" encoding="UTF-8"?>\n'
              '<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
              + "\n".join(index_items) + "\n</sitemapindex>\n")
        n_maps = len(chunks)
    write("robots.txt", f"User-agent: *\nAllow: /\n\nSitemap: {base_url}/sitemap.xml\n")

    total = sum(counts.values()) + 1 + n_maps  # + robots.txt + sitemap file(s)
    print("Build complete:", dict(counts), "| sitemap URLs:", len(sitemap),
          "| sitemap files:", n_maps, "| pages+files:", total)


if __name__ == "__main__":
    main()
