"""Shared HTML chrome: page shell, header, footer, and the standing
republication notice. No external assets — every page is fully
self-contained so it renders identically on any static host. The one
script is the inline service-worker registration that makes the site
installable as a PWA (see build.py, which emits manifest.webmanifest
and sw.js at the site root).
"""
import html

# Google Analytics 4 measurement ID. build.py sets this from the
# "ga_id" value in config.json at startup; empty means no tracking
# snippet is emitted on any page.
GA_ID = ""


def ga_snippet():
    if not GA_ID:
        return ""
    return f"""
<!-- Google tag (gtag.js) -->
<script async src="https://www.googletagmanager.com/gtag/js?id={GA_ID}"></script>
<script>window.dataLayer = window.dataLayer || []; function gtag(){{dataLayer.push(arguments);}} gtag('js', new Date()); gtag('config', '{GA_ID}');</script>"""


def ga_note():
    if not GA_ID:
        return ""
    return ('<p class="small">This site uses Google Analytics, which '
            'sets cookies, to measure traffic in aggregate.</p>\n')


NOTICE = ("RecallWire republishes official US government recall data. "
          "Always confirm details on the agency page before acting.")

CSS = """
:root{--ink:#1a2332;--mut:#5a6a7f;--line:#d8dee7;--bg:#e8f1fe;--card:#fff;
--red:#b3261e;--org:#c2570a;--amb:#9a6b00;--grn:#1e7a34;--acc:#0b5394}
*{box-sizing:border-box}
body{margin:0;font-family:-apple-system,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;
color:var(--ink);background:var(--bg);line-height:1.5}
a{color:var(--acc);text-decoration:none}a:hover{text-decoration:underline}
a{overflow-wrap:break-word}
header.site{background:#3d1428;color:#fff;padding:14px 16px}
header.site .wrap,main,footer.site .wrap{max-width:960px;margin:0 auto}
header.site a{color:#fff}
.brand{font-size:22px;font-weight:700}
.tag{color:#eec9d8;font-size:13px}
nav.main{margin-top:8px;font-size:14px}
nav.main a{margin-right:16px;color:#f6e3ec}
main{padding:16px}
footer.site{border-top:1px solid var(--line);margin-top:32px;padding:16px;
font-size:13px;color:var(--mut);background:#fff}
h1{font-size:24px;margin:8px 0 12px}h2{font-size:18px;margin:24px 0 8px}
.card{background:var(--card);border:1px solid var(--line);border-radius:8px;
padding:14px 16px;margin:12px 0}
.notice{background:#fdf0f4;border:1px solid #d48aa5;border-radius:8px;
padding:10px 14px;font-size:14px;margin:12px 0}
table{border-collapse:collapse;width:100%;background:#fff}
th,td{border:1px solid var(--line);padding:6px 9px;text-align:left;font-size:14px;vertical-align:top}
th{background:#f6eef2;width:34%}
table.list th{width:auto}
.agency{display:inline-block;font-weight:700;font-size:12px;border-radius:4px;
padding:1px 7px;background:#eef2f7;color:var(--ink);white-space:nowrap}
.agency.FDA{background:#e3ecfd;color:#17457e}
.agency.USDA-FSIS{background:#e8f3ea;color:var(--grn)}
.agency.CPSC{background:#fdf3d7;color:var(--amb)}
.agency.NHTSA{background:#fdeeda;color:var(--org)}
.cls1{color:var(--red);font-weight:700}.cls2{color:var(--org);font-weight:700}
.stats{display:flex;flex-wrap:wrap;gap:12px;justify-content:center}
.stats+.card{margin-top:4px}
h1.ctr{text-align:center}
.stat{background:#fff;border:1px solid var(--line);border-radius:8px;
padding:6px 14px;flex:1 1 150px;min-width:0;max-width:230px;text-align:center}
.stat .n{font-size:28px;font-weight:700;color:#0a2f5a;line-height:1.2}
.stat .l{font-size:16px;color:#0a2f5a;line-height:1.25}
h1.date{text-align:center;white-space:nowrap;font-size:20px}
.small{font-size:13px;color:var(--mut)}
ul.events{list-style:none;padding:0;margin:0}
ul.events li{padding:7px 0;border-bottom:1px solid var(--line)}
ul.events li:last-child{border-bottom:none}
pre.codes{white-space:pre-wrap;word-break:normal;overflow-wrap:normal;background:#f6f8fa;
border:1px solid var(--line);border-radius:6px;padding:10px 12px;font-size:13px}
a.official{display:inline-block;background:var(--acc);color:#fff;border-radius:6px;
padding:8px 14px;font-weight:600}
.badges{display:flex;gap:8px;flex-wrap:wrap;margin:2px 0 10px}
.badge{display:inline-block;font-weight:700;font-size:13px;border-radius:999px;
padding:3px 11px;border:1px solid var(--line);background:#eef2f7;color:var(--ink)}
.badge.b-red{background:#fdeceb;color:#8f1d17;border-color:#e5a49e}
.badge.b-org{background:#fdeeda;color:#8a4a08;border-color:#e8c194}
.badge.b-amb{background:#fdf3d7;color:#6e5200;border-color:#e3cf8a}
.badge.b-dark{background:#1a2332;color:#fff;border-color:#1a2332}
.badge.b-mut{background:#eef2f7;color:var(--mut)}
.actionbox{border-left:5px solid var(--red)}
td.n,th.n{text-align:right}
.sw{display:inline-block;width:12px;height:12px;border-radius:3px;
margin:0 4px 0 12px;vertical-align:-1px;border:1px solid var(--line)}
.chart{width:100%;height:auto;display:block}
.card.ychart,.card.mchart{padding:10px 12px 8px}
.card.ychart h2,.card.mchart h2{margin:0 0 4px;text-align:center}
.tool input[type=text],.tool select{width:100%;padding:10px;font-size:16px;
border:1px solid var(--line);border-radius:6px;margin:6px 0;background:#fff;color:var(--ink)}
.tool .row{display:flex;gap:10px;flex-wrap:wrap}
.tool .row select{flex:1;min-width:130px;width:auto}
.tool .go{margin-top:10px}
"""


def esc(x):
    return html.escape("" if x is None else str(x), quote=True)


def agency_chip(agency):
    cls = esc(str(agency or "").replace(" ", "-"))
    return f'<span class="agency {cls}">{esc(agency)}</span>'


def page(title, description, root, body, build_stamp, canonical=""):
    canonical_tag = ('<link rel="canonical" href="' + esc(canonical) + '">'
                     if canonical else "")
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="google-site-verification" content="xTULcnlPqGo3xHbw3g9k3xdakJszCUafPNbWkm2Rk4k">
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="manifest" href="{root}manifest.webmanifest">
<meta name="theme-color" content="#0a2f5a">
<link rel="icon" type="image/png" sizes="192x192" href="{root}icons/icon-192.png">
<link rel="apple-touch-icon" href="{root}icons/apple-touch-icon.png">
<title>{esc(title)}</title>
<meta name="description" content="{esc(description)}">
{canonical_tag}
<style>{CSS}</style>
{ga_snippet()}
</head>
<body>
<header class="site"><div class="wrap">
<div class="brand"><a href="{root}index.html">RecallWire</a></div>
<div class="tag">Every food, drug, product and vehicle recall in the US — from the official feeds, as the agencies announce them.</div>
<nav class="main">
<a href="{root}index.html">Home</a>
<a href="{root}search/index.html">Search</a>
<a href="{root}food/index.html">Food</a>
<a href="{root}medicine/index.html">Medicine &amp; Devices</a>
<a href="{root}vehicles/index.html">Vehicles</a>
<a href="{root}largest/index.html">Largest</a>
<a href="{root}products/index.html">Home &amp; Products</a>
<a href="{root}pet-food/index.html">Pet Food</a>
<a href="{root}brands/index.html">Brands</a>
<a href="{root}states/index.html">States</a>
<a href="{root}history/index.html">History</a>
<a href="{root}articles/index.html">Articles</a>
<a href="{root}about/index.html">About &amp; sources</a>
</nav>
</div></header>
<main>
{body}
</main>
<footer class="site"><div class="wrap">
<p>{esc(NOTICE)}</p>
<p>Data: the <a href="https://www.fda.gov">U.S. Food and Drug Administration</a>,
the <a href="https://www.fsis.usda.gov">USDA Food Safety and Inspection Service</a>,
the <a href="https://www.cpsc.gov">U.S. Consumer Product Safety Commission</a> and the
<a href="https://www.nhtsa.gov">National Highway Traffic Safety Administration</a>.
This site is not affiliated with any agency. Figures and identifiers are
reproduced exactly as the agencies published them; if a feed did not
publish a figure, this site does not invent one. RecallWire gives no
medical or legal advice; the remedy text on each page is the agency's own
wording.</p>
<p>Sister sites: <a href="https://quakewire.net/">QuakeWire</a> — earthquakes and severe weather alerts, and <a href="https://tornadowire.net/">TornadoWire</a> — tornado warnings now and every recorded US tornado since 1950.</p>
<p class="small"><a href="{root}privacy/index.html">Privacy</a> · <a href="{root}about/index.html">About &amp; sources</a></p>
{ga_note()}<p class="small">Page generated {esc(build_stamp)} UTC. Data refreshes automatically.</p>
</div></footer>
<script>if("serviceWorker" in navigator){{window.addEventListener("load",function(){{navigator.serviceWorker.register("{root}sw.js").catch(function(){{}});}});}}</script>
</body>
</html>
"""


def notice_box():
    return f'<div class="notice"><strong>{esc(NOTICE)}</strong></div>'
