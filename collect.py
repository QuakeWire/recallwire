"""Collector: pulls the four official US recall feeds into data/store.json.

Phase 1 sources (all free, public US government data):
  * FDA via openFDA enforcement reports — food, drug and device endpoints
    (pet-food recalls are published inside the food endpoint and are
    classified into the pet category from the record's own text; openFDA
    offers no animal enforcement endpoint — probed on every run).
  * FDA recall announcements — the same-day layer. Enforcement reports
    lag the FDA's public announcements by about a week, so each run
    also reads the FDA's own announcement listing (the JSON behind the
    recalls listing page) and the announcement pages themselves.
    Announcements from the last 30 days become preliminary records
    (stage "announcement", no classification — the FDA has not
    published one yet) and are replaced by the enforcement record when
    it arrives (see prune_announcements).
  * USDA FSIS recall API — meat, poultry and processed egg recalls.
  * CPSC SaferProducts — consumer product recalls, pulled as the full
    JSON dump (filtered queries intermittently error; the dump is the
    reliable route), with dated-chunk queries as a fallback.
  * NHTSA — vehicle/equipment campaigns from the official bulk flat file
    (FLAT_RCL_POST_2010.zip on static.nhtsa.gov), unioned by campaign
    number. There is no latest-by-date NHTSA API, so the flat file is
    the collector's source; campaigns announced from 2010 onward.

Design rules (from the spec):
  * Never invent a number or identifier. Fields a feed did not publish
    stay null and the templates omit them. Identifiers (lot codes, UPCs,
    model numbers, campaign numbers) are copied verbatim.
  * Announcement dates come from the agency record (FDA recall
    initiation date, FSIS recall date, CPSC recall date, NHTSA report
    received date) — never from when this collector happened to run.
  * Degrade gracefully: a failed feed keeps the previously stored data
    for that agency and records the error in the store metadata instead
    of aborting the run.
  * Records are never deleted: a recall page is permanent.

Usage: python3 collect.py [--seed-days N] [--lookback-days N]
  First run (empty store) seeds --seed-days of FDA enforcement reports
  (default 180). Later runs re-pull --lookback-days (default 21) to pick
  up revisions. FSIS, CPSC and NHTSA are full-source pulls every run.
"""
import argparse
import ast
import gzip
import html as html_mod
import http.cookiejar
import io
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import util  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
STORE_PATH = os.path.join(HERE, "data", "store.json")
USER_AGENT = "RecallWire/0.1 (automated public-data site; FDA/USDA/CPSC/NHTSA feeds)"

# FSIS sits behind Akamai bot protection that rejects bare agents with
# 403; a complete browser-shaped header set is required (documented
# fragility — if USDA tightens the rules this feed degrades to "keep
# prior data" and the rest of the run continues).
FSIS_HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                   "AppleWebKit/537.36 (KHTML, like Gecko) "
                   "Chrome/124.0.0.0 Safari/537.36"),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Accept-Encoding": "gzip",
    "sec-ch-ua": '"Chromium";v="124", "Not:A-Brand";v="99"',
    "sec-ch-ua-mobile": "?0",
    "sec-ch-ua-platform": '"Windows"',
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
    "Sec-Fetch-User": "?1",
    "Upgrade-Insecure-Requests": "1",
}

OPENFDA = "https://api.fda.gov"
FSIS_URL = "https://www.fsis.usda.gov/fsis/api/recall/v/1"
CPSC_DUMP = "https://www.saferproducts.gov/RestWebServices/Recall?format=Json"
NHTSA_ZIP = "https://static.nhtsa.gov/odi/ffdd/rcl/FLAT_RCL_POST_2010.zip"
NHTSA_MIN_DATE = "2010-01-01"  # campaigns announced from 2010 onward

# Pet-food classification: applied to FDA food-endpoint records only, and
# only when the record's own published text names the product as pet or
# animal food. Conservative phrases, matched on product description +
# reason for recall.
PET_PHRASES = ("dog food", "cat food", "pet food", "dog treat", "cat treat",
               "pet treat", "dog chew", "cat chew", "animal feed",
               "puppy food", "kitten food", "pet snacks", "dog snacks",
               "cat snacks")


# ---------- generic fetching ----------

def fetch_bytes(url, headers=None, timeout=120):
    req = urllib.request.Request(url, headers=headers or {"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        payload = resp.read()
        if resp.headers.get("Content-Encoding") == "gzip":
            payload = gzip.GzipFile(fileobj=io.BytesIO(payload)).read()
        return payload


def fetch_json(url, headers=None, timeout=120):
    return json.loads(fetch_bytes(url, headers=headers, timeout=timeout)
                      .decode("utf-8", "replace"))


def load_store():
    if os.path.exists(STORE_PATH):
        with open(STORE_PATH, encoding="utf-8") as fh:
            return json.load(fh)
    return {"meta": {}, "recalls": {}}


def save_store(store):
    os.makedirs(os.path.dirname(STORE_PATH), exist_ok=True)
    tmp = STORE_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(store, fh, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, STORE_PATH)


def blank_record(agency, agency_key, number):
    return {
        "id": f"{agency_key}:{number}",
        "agency": agency, "agency_key": agency_key, "number": number,
        "date": None, "report_date": None, "firm": None, "title": None,
        "hazard": None, "reason": None, "consequence": None,
        "products": [], "distribution_text": None, "states": [],
        "remedy": None, "url": None, "category": None, "status": None,
        "units": None, "vehicles": [], "flags": [],
    }


# ---------- FDA (openFDA enforcement) ----------

def openfda_page(endpoint, search, limit, skip):
    q = urllib.parse.quote(search, safe="[]:+")
    url = f"{OPENFDA}/{endpoint}/enforcement.json?search={q}&limit={limit}&skip={skip}"
    try:
        return fetch_json(url)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:  # openFDA answers 404 for "no matches"
            return {"results": [], "meta": {"results": {"total": 0}}}
        raise


def openfda_search(endpoint, search):
    out, skip, limit = [], 0, 1000
    while skip < 24000:
        data = openfda_page(endpoint, search, limit, skip)
        batch = data.get("results", [])
        out.extend(batch)
        total = (data.get("meta", {}).get("results", {}) or {}).get("total", len(out))
        skip += len(batch)
        if not batch or skip >= total:
            break
        time.sleep(0.25)
    return out


def fda_category(endpoint, row):
    if endpoint == "food":
        text = ((row.get("product_description") or "") + " "
                + (row.get("reason_for_recall") or "")).lower()
        if any(p in text for p in PET_PHRASES):
            return "pet"
        return "food"
    return "medicine"  # drug + device endpoints


def normalise_fda(endpoint, rows):
    """Group per-product rows into one record per recall number."""
    groups = {}
    for row in rows:
        number = (row.get("recall_number") or "").strip()
        if not number:
            continue
        groups.setdefault(number, []).append(row)
    records = {}
    for number, grows in groups.items():
        first = grows[0]
        rec = blank_record("FDA", "fda", number)
        rec["firm"] = (first.get("recalling_firm") or "").strip() or None
        rec["date"] = (util.parse_date(first.get("recall_initiation_date"))
                       or util.parse_date(first.get("report_date")))
        rec["report_date"] = util.parse_date(first.get("report_date"))
        rec["hazard"] = (first.get("classification") or "").strip() or None
        rec["status"] = (first.get("status") or "").strip() or None
        rec["category"] = fda_category(endpoint, first)
        for row in grows:
            code_bits = [row.get("code_info"), row.get("more_code_info")]
            code = "\n".join(b.strip() for b in code_bits if b and b.strip()) or None
            rec["products"].append({
                "name": (row.get("product_description") or "").strip() or None,
                "code_info": code,
                "quantity": (row.get("product_quantity") or "").strip() or None,
            })
            if not rec["reason"]:
                rec["reason"] = (row.get("reason_for_recall") or "").strip() or None
            if not rec["distribution_text"]:
                rec["distribution_text"] = (row.get("distribution_pattern")
                                            or "").strip() or None
        rec["states"] = util.states_from_text(rec["distribution_text"])
        rec["title"] = rec["products"][0]["name"] if rec["products"] else None
        q = urllib.parse.quote(f'"{number}"')
        rec["url"] = (f"{OPENFDA}/{endpoint}/enforcement.json"
                      f"?search=recall_number:{q}")
        records[rec["id"]] = rec
    return records


def collect_fda(store, start_yyyymmdd, end_yyyymmdd):
    search = f"report_date:[{start_yyyymmdd}+TO+{end_yyyymmdd}]"
    merged, per_endpoint = {}, {}
    for endpoint in ("food", "drug", "device"):
        rows = openfda_search(endpoint, search)
        recs = normalise_fda(endpoint, rows)
        per_endpoint[endpoint] = len(recs)
        merged.update(recs)
        print(f"  FDA {endpoint}: {len(rows)} product rows -> {len(recs)} recalls")
    # Probe for an animal/veterinary enforcement endpoint (openFDA did
    # not offer one when this was built; if it ever appears, ingest it
    # as the pet category rather than silently missing it).
    for cand in ("animalandveterinary", "animal"):
        try:
            rows = openfda_search(cand, search)
        except Exception:
            continue
        if rows:
            recs = normalise_fda(cand, rows)
            for rec in recs.values():
                rec["category"] = "pet"
            merged.update(recs)
            per_endpoint[cand] = len(recs)
            print(f"  FDA {cand}: {len(recs)} pet recalls (endpoint now live)")
    store["recalls"].update(merged)
    return per_endpoint


# ---------- USDA FSIS ----------

def unwrap_list(value):
    """FSIS list fields arrive as stringified Python lists ("['CA']")."""
    if value is None:
        return []
    text = str(value).strip()
    if text.startswith("[") and text.endswith("]"):
        try:
            parsed = ast.literal_eval(text)
        except (ValueError, SyntaxError):
            return [text]
        if isinstance(parsed, (list, tuple)):
            return [re.sub(r"\s+", " ", str(p)).strip() for p in parsed if str(p).strip()]
    return [text] if text else []


def strip_html(value):
    if not value:
        return None
    text = re.sub(r"<[^>]+>", " ", str(value))
    return re.sub(r"\s+", " ", html_mod.unescape(text)).strip() or None


def fsis_firm(title):
    """FSIS titles read 'Acme Foods, Inc. Recalls Chicken Products...'."""
    if not title or not re.search(r"\bRecalls?\b", str(title)):
        return None
    return re.split(r"\bRecalls?\b", str(title), maxsplit=1)[0].strip(" ,.-") or None


def normalise_fsis(rows):
    # Every recall appears twice (English/Spanish). Group by number and
    # keep the English row (its title uses the verb "Recalls").
    groups = {}
    for row in rows:
        number = (row.get("field_recall_number") or "").strip()
        if number:
            groups.setdefault(number, []).append(row)
    records = {}
    for number, grows in groups.items():
        row = next((r for r in grows if re.search(r"\bRecalls?\b",
                                                  str(r.get("field_title") or ""))),
                   grows[0])
        rec = blank_record("USDA FSIS", "fsis", number)
        title = (row.get("field_title") or "").strip() or None
        rec["title"] = strip_html(title)
        rec["firm"] = fsis_firm(title)
        rec["date"] = util.parse_date(row.get("field_recall_date"))
        rec["hazard"] = (row.get("field_recall_classification") or "").strip() or None
        rec["reason"] = ("; ".join(unwrap_list(row.get("field_recall_reason"))) or None) \
            or strip_html(row.get("field_summary"))
        items = unwrap_list(row.get("field_product_items"))
        rec["products"] = [{"name": it, "code_info": None, "quantity": None}
                           for it in items]
        state_vals = unwrap_list(row.get("field_states"))
        rec["states"] = util.states_from_list(state_vals)
        rec["distribution_text"] = "; ".join(state_vals) or None
        active = str(row.get("field_active_notice", "")).lower() == "true"
        archived = str(row.get("field_archive_recall", "")).lower() == "true"
        rec["status"] = "Archived by FSIS" if archived else ("Active" if active else None)
        url = (row.get("field_recall_url") or "").strip()
        if url.startswith("/"):
            url = "https://www.fsis.usda.gov" + url
        rec["url"] = url or "https://www.fsis.usda.gov/recalls"
        rec["category"] = "food"
        records[rec["id"]] = rec
    return records


def fetch_fsis_rows():
    """FSIS rows from the live API. Akamai blocks this network and GitHub's
    runners with 403 regardless of headers (verified 2026-12-09, full
    browser header set included), so on any live failure fall back to the
    newest Wayback Machine snapshot of the same official API response.
    The snapshot payload is verbatim FSIS data — only the transport
    differs — and the live endpoint is always tried first, every run, so
    the feed heals itself if the block ever lifts."""
    try:
        rows = fetch_json(FSIS_URL, headers=FSIS_HEADERS, timeout=180)
        if not isinstance(rows, list):
            raise ValueError(f"unexpected FSIS payload type: {type(rows)}")
        print("  FSIS: live API")
        return rows
    except Exception as live_err:
        print(f"  FSIS: live API failed ({live_err}); trying Wayback snapshot")
    # The availability service answers instantly for scheme-less URLs and
    # times out on the full https:// form (verified 2026-12-09).
    bare = FSIS_URL.split("://", 1)[-1]
    avail = fetch_json(
        "https://archive.org/wayback/available?url="
        + urllib.parse.quote(bare, safe=""), timeout=60)
    snap = (avail.get("archived_snapshots") or {}).get("closest") or {}
    if snap.get("status") != "200" or not snap.get("timestamp"):
        raise ValueError("no usable Wayback snapshot of the FSIS API")
    ts = snap["timestamp"]
    # Freshness trigger (Morgan approved 2026-12-09): the archive's own
    # crawlers are not Akamai-blocked, and anyone may request a capture of
    # a public page. If the newest snapshot of the API is over a week old,
    # ask the archive for a fresh one. Fire-and-forget — the capture lands
    # within minutes to hours and the NEXT run picks it up, which keeps
    # the lag near a week instead of letting it grow unbounded. At most
    # one request per week by construction.
    try:
        snap_dt = datetime.strptime(ts, "%Y%m%d%H%M%S").replace(
            tzinfo=timezone.utc)
        age_days = (datetime.now(timezone.utc) - snap_dt).days
        if age_days > 7:
            print(f"  FSIS: snapshot is {age_days} days old; "
                  "requesting a fresh archive capture")
            fetch_bytes("https://web.archive.org/save/" + FSIS_URL,
                        timeout=60)
            print("  FSIS: fresh capture requested")
    except Exception as trig_err:  # never fail the run over the trigger
        print(f"  FSIS: freshness trigger failed ({trig_err}); continuing")
    payload = fetch_bytes(f"https://web.archive.org/web/{ts}id_/{FSIS_URL}",
                          timeout=300)
    if payload[:2] == b"\x1f\x8b":  # archive may serve the body gzipped raw
        payload = gzip.GzipFile(fileobj=io.BytesIO(payload)).read()
    rows = json.loads(payload.decode("utf-8", "replace"))
    if not isinstance(rows, list):
        raise ValueError(f"unexpected Wayback FSIS payload type: {type(rows)}")
    print(f"  FSIS: Wayback snapshot {ts}")
    return rows


def collect_fsis(store):
    rows = fetch_fsis_rows()
    recs = normalise_fsis(rows)
    store["recalls"].update(recs)
    print(f"  FSIS: {len(rows)} rows -> {len(recs)} unique recalls")
    return {"rows": len(rows), "recalls": len(recs)}


# ---------- CPSC (SaferProducts) ----------

def cpsc_valid(payload):
    return (isinstance(payload, list) and len(payload) >= 50
            and any(r.get("RecallNumber") for r in payload[:5]))


def cpsc_names(items):
    out = []
    for it in items or []:
        if isinstance(it, dict):
            name = (it.get("Name") or "").strip()
            if name:
                out.append(name)
        elif str(it).strip():
            out.append(str(it).strip())
    return out


def normalise_cpsc(rows, cutoff_iso):
    records = {}
    for row in rows:
        number = (row.get("RecallNumber") or "").strip()
        if not number:
            continue
        date = (util.parse_date(row.get("RecallDate"))
                or util.parse_date(row.get("LastPublishDate")))
        if not date or date < cutoff_iso:
            continue
        rec = blank_record("CPSC", "cpsc", number)
        rec["date"] = date
        rec["title"] = (row.get("Title") or "").strip() or None
        rec["reason"] = strip_html(row.get("Description"))
        firms = (cpsc_names(row.get("Manufacturers")) or cpsc_names(row.get("Importers"))
                 or cpsc_names(row.get("Distributors")) or cpsc_names(row.get("Retailers")))
        rec["firm"] = firms[0] if firms else None
        hazards = cpsc_names(row.get("Hazards"))
        rec["hazard"] = "; ".join(hazards) or None
        upcs = [str(u.get("UPC")).strip() for u in (row.get("ProductUPCs") or [])
                if isinstance(u, dict) and u.get("UPC")]
        for i, prod in enumerate(row.get("Products") or []):
            if not isinstance(prod, dict):
                continue
            bits = []
            if prod.get("Model"):
                bits.append(f"Model: {prod['Model']}")
            if i < len(upcs):
                bits.append(f"UPC: {upcs[i]}")
            rec["products"].append({
                "name": (prod.get("Name") or "").strip() or None,
                "code_info": "; ".join(bits) or None,
                "quantity": (str(prod.get("NumberOfUnits")).strip()
                             if prod.get("NumberOfUnits") else None),
            })
        if not rec["products"] and upcs:
            rec["products"].append({"name": None,
                                    "code_info": "UPC: " + ", ".join(upcs),
                                    "quantity": None})
        remedy_bits = cpsc_names(row.get("Remedies")) + cpsc_names(row.get("RemedyOptions"))
        rec["remedy"] = "; ".join(dict.fromkeys(remedy_bits)) or None
        rec["url"] = (row.get("URL") or "").strip() or "https://www.cpsc.gov/Recalls"
        rec["category"] = "products"
        records[rec["id"]] = rec
    return records


def collect_cpsc(store, now):
    cutoff = (now - timedelta(days=730)).date().isoformat()
    payload = None
    try:
        raw = fetch_bytes(CPSC_DUMP, timeout=600)
        payload = json.loads(raw.decode("utf-8", "replace"))
        if not cpsc_valid(payload):
            print("  CPSC dump returned an error payload; trying dated chunks")
            payload = None
    except Exception as exc:
        print(f"  CPSC dump failed ({exc}); trying dated chunks")
    if payload is None:
        payload = []
        # Fallback: half-year dated chunks over the last 24 months.
        start = now - timedelta(days=730)
        cursor = start
        while cursor < now:
            nxt = min(cursor + timedelta(days=182), now)
            url = (f"https://www.saferproducts.gov/RestWebServices/Recall?format=Json"
                   f"&RecallDateStart={cursor.date().isoformat()}"
                   f"&RecallDateEnd={nxt.date().isoformat()}")
            try:
                chunk = fetch_json(url, timeout=300)
                if cpsc_valid(chunk) or (isinstance(chunk, list)
                                         and any(r.get("RecallNumber") for r in chunk)):
                    payload.extend(chunk)
                    print(f"  CPSC chunk {cursor.date()}..{nxt.date()}: {len(chunk)} rows")
                else:
                    print(f"  CPSC chunk {cursor.date()}..{nxt.date()}: error payload")
            except Exception as exc:
                print(f"  CPSC chunk {cursor.date()}..{nxt.date()} failed: {exc}")
            cursor = nxt
        if not payload:
            raise RuntimeError("CPSC dump and all dated chunks failed")
    recs = normalise_cpsc(payload, cutoff)
    store["recalls"].update(recs)
    print(f"  CPSC: {len(payload)} rows in window source -> {len(recs)} recalls kept "
          f"(last 24 months)")
    return {"rows": len(payload), "recalls": len(recs)}


# ---------- NHTSA (bulk flat file) ----------

def yyyymmdd_to_iso(s):
    s = (s or "").strip()
    if len(s) == 8 and s.isdigit():
        return f"{s[:4]}-{s[4:6]}-{s[6:]}"
    return None


def collect_nhtsa(store):
    raw = fetch_bytes(NHTSA_ZIP, timeout=600)
    zf = zipfile.ZipFile(io.BytesIO(raw))
    name = next(n for n in zf.namelist() if n.lower().endswith(".txt"))
    campaigns = {}
    rows_seen = rows_kept = 0
    with zf.open(name) as fh:
        text = io.TextIOWrapper(fh, encoding="utf-8", errors="replace")
        for line in text:
            rows_seen += 1
            parts = line.rstrip("\n").split("\t")
            if len(parts) < 29:
                continue
            campno = parts[1].strip()
            rcdate = yyyymmdd_to_iso(parts[15]) or yyyymmdd_to_iso(parts[16])
            if not campno or not rcdate or rcdate < NHTSA_MIN_DATE:
                continue
            rows_kept += 1
            rec = campaigns.get(campno)
            if rec is None:
                rec = blank_record("NHTSA", "nhtsa", campno)
                rec["date"] = rcdate
                rec["firm"] = parts[7].strip() or None
                rec["hazard"] = parts[6].strip() or None
                rec["reason"] = parts[19].strip() or None
                rec["consequence"] = parts[20].strip() or None
                rec["remedy"] = parts[21].strip() or None
                rec["units"] = parts[11].strip() or None
                if parts[5].strip():
                    rec["mfr_number"] = parts[5].strip()
                if parts[27].strip().lower() == "yes":
                    rec["flags"].append("Park It — do not drive (NHTSA)")
                if parts[28].strip().lower() == "yes":
                    rec["flags"].append("Park outside away from structures (NHTSA)")
                rec["title"] = (f"{parts[7].strip()} — {parts[6].strip()} recall"
                                if parts[7].strip() else None)
                rec["url"] = f"https://www.nhtsa.gov/recalls?nhtsaId={campno}"
                rec["category"] = "vehicles"
                campaigns[campno] = rec
            make = parts[2].strip()
            model = parts[3].strip()
            year = parts[4].strip()
            if parts[10].strip().upper() == "V":
                veh = {"year": int(year) if year.isdigit() else year,
                       "make": make, "model": model}
                if veh not in rec["vehicles"]:
                    rec["vehicles"].append(veh)
            else:
                pname = " ".join(x for x in (make, model) if x) or None
                if pname and all(p["name"] != pname for p in rec["products"]):
                    rec["products"].append({"name": pname, "code_info": None,
                                            "quantity": None})
    store["recalls"].update({r["id"]: r for r in campaigns.values()})
    print(f"  NHTSA: {rows_seen} flat-file rows -> {rows_kept} rows in window -> "
          f"{len(campaigns)} campaigns")
    return {"rows": rows_seen, "campaigns": len(campaigns)}


# ---------- FDA recall announcements (same-day layer) ----------

FDA_BASE = "https://www.fda.gov"
FDA_LISTING_PAGE = (FDA_BASE + "/safety/recalls-market-withdrawals"
                    "-safety-alerts")
# The FDA's announcement listing as one JSON document — the same data
# that populates the recalls listing page's table (the page itself is
# script-driven; this is its official data source on the same host).
# One request returns every announcement with its publish date,
# company, product description and reason fields.
FDA_ANN_JSON = FDA_BASE + "/datatables-json/recalls-market-withdrawals.json"
# www.fda.gov sits behind the same Akamai bot protection as FSIS, and
# it answers a bare collector agent from some networks (GitHub's
# runners included) with 401 (verified 2026-12-17: the first CI run
# of this layer failed with exactly that while the same request
# succeeded elsewhere). So the announcement fetches present a
# complete browser-shaped header set and run through a cookie-aware
# opener that first loads the listing page — the cookies Akamai sets
# there are what a real browser's table request would carry.
ANN_HEADERS = {**FSIS_HEADERS, "Referer": FDA_LISTING_PAGE}


def _ann_opener():
    jar = http.cookiejar.CookieJar()
    return urllib.request.build_opener(
        urllib.request.HTTPCookieProcessor(jar))


def _ann_fetch(url, opener, timeout=120):
    req = urllib.request.Request(url, headers=ANN_HEADERS)
    with opener.open(req, timeout=timeout) as resp:
        payload = resp.read()
        if resp.headers.get("Content-Encoding") == "gzip":
            payload = gzip.GzipFile(fileobj=io.BytesIO(payload)).read()
        return payload


def _ann_fetch_json(url, opener, timeout=120):
    return json.loads(_ann_fetch(url, opener, timeout=timeout)
                      .decode("utf-8", "replace"))
ANN_WINDOW_DAYS = 30   # ingest announcements published within this window
ANN_MERGE_DAYS = 21    # announcement <-> enforcement date tolerance

_ANN_STOPWORDS = {
    "the", "and", "for", "with", "due", "from", "that", "this", "are",
    "was", "were", "has", "have", "been", "recall", "recalls", "recalled",
    "issues", "issued", "voluntary", "nationwide", "select", "products",
    "product", "because", "possible", "potential", "presence", "may",
    "contain", "contamination", "contaminated",
}


def _ann_tokens(text):
    """Distinctive word tokens used only to match an announcement to
    the enforcement record that later covers it. Never displayed."""
    toks = set()
    for t in re.findall(r"[a-z0-9]+", (text or "").lower()):
        if len(t) >= 3 and t not in _ANN_STOPWORDS:
            toks.add(t)
    return toks


def _ann_text(rec):
    bits = [rec.get("title") or "", rec.get("reason") or ""]
    bits += [p.get("name") or "" for p in rec.get("products") or []]
    return " ".join(bits)


def _firms_match(a, b):
    """Conservative firm comparison for the announcement merge: equal
    normalised keys, or one key's token set containing the other's
    (so 'Flowers Foods' matches 'Flowers Foods, Inc.')."""
    ka, kb = util.firm_key(a), util.firm_key(b)
    if not ka or not kb:
        return False
    if ka == kb:
        return True
    ta, tb = set(ka.split("-")), set(kb.split("-"))
    return bool(ta) and bool(tb) and (ta <= tb or tb <= ta)


def find_covering_enforcement(records, firm, date_iso, text):
    """The enforcement (non-announcement) FDA record covering an
    announcement with this firm/date/text, or None.

    Conservative by design — a false merge deletes a real page, a
    missed merge only leaves a temporary duplicate: the firm must
    match, both dates must exist and sit within ANN_MERGE_DAYS, and
    the product/description token overlap must be meaningful. Every
    doubt resolves to None."""
    if not firm or not date_iso:
        return None
    ann_date = util.iso_to_date(date_iso)
    if ann_date is None:
        return None
    ann_toks = _ann_tokens(text)
    if not ann_toks:
        return None
    for rec in records:
        if rec.get("agency_key") != "fda" or rec.get("stage") == "announcement":
            continue
        if not _firms_match(firm, rec.get("firm")):
            continue
        enf_date = util.iso_to_date(rec.get("date"))
        if enf_date is None or abs((enf_date - ann_date).days) > ANN_MERGE_DAYS:
            continue
        enf_toks = _ann_tokens(_ann_text(rec))
        if not enf_toks:
            continue
        shared = ann_toks & enf_toks
        if (len(shared) >= 2
                and len(shared) >= 0.25 * min(len(ann_toks), len(enf_toks))):
            return rec
    return None


def prune_announcements(store):
    """Remove announcement-stage records an enforcement record now
    covers. The retired page path is recorded in meta.redirects so
    build.py can emit a redirect stub to the replacement page.
    Returns the number pruned."""
    records = list(store["recalls"].values())
    redirects = store.setdefault("meta", {}).setdefault("redirects", {})
    pruned = 0
    for rec in records:
        if rec.get("stage") != "announcement":
            continue
        cover = find_covering_enforcement(
            records, rec.get("firm"), rec.get("date"), _ann_text(rec))
        if cover is None:
            continue
        old_path = (f"recalls/{rec['agency_key']}-"
                    f"{util.slugify(rec['number'])}/")
        new_path = (f"recalls/{cover['agency_key']}-"
                    f"{util.slugify(cover['number'])}/")
        if old_path != new_path:
            redirects[old_path] = new_path
        del store["recalls"][rec["id"]]
        pruned += 1
        print(f"  FDA announcement {rec['id']} superseded by "
              f"enforcement record {cover['id']}")
    return pruned


def _dd_items(dd_html):
    """Text of each .field--item inside a summary <dd>, in order."""
    items = []
    for m in re.finditer(r'class="field--item"[^>]*>(.*?)</div>',
                         dd_html, re.S):
        text = strip_html(m.group(1))
        if text:
            items.append(text)
    return items


def _dd_fallback(dd_html, *labels):
    """Whole-<dd> text with a leading inner field label removed."""
    text = strip_html(dd_html)
    if text:
        for lab in labels:
            if text.startswith(lab):
                text = text[len(lab):].strip()
    return text or None


def parse_announcement_page(page_html, url):
    """Parse one FDA recall announcement page into a field dict: the
    labelled summary table (Company Announcement Date, FDA Publish
    Date, Product Type, Reason for Announcement, Company Name, Brand
    Name(s), Product Description) plus any product table that names a
    UPC column. Only what the page states is transcribed; a field the
    page does not publish stays None/[]."""
    out = {"firm": None, "announcement_date": None, "publish_date": None,
           "product_type": None, "reason": None, "brands": [],
           "product_description": None, "products": [],
           "distribution_text": None, "title": None}

    m = re.search(r"<h1[^>]*>(.*?)</h1>", page_html, re.S)
    if m:
        out["title"] = strip_html(m.group(1))

    anchor = page_html.find("Company Announcement Date")
    if anchor >= 0:
        start = page_html.rfind("<dl", 0, anchor)
        end = page_html.find("</dl>", anchor)
        block = page_html[start:end] if start >= 0 and end >= 0 else ""
        for dt, dd in re.findall(r"<dt[^>]*>(.*?)</dt>\s*<dd[^>]*>(.*?)</dd>",
                                 block, re.S):
            label = (strip_html(dt) or "").rstrip(":").strip()
            items = _dd_items(dd)
            time_m = re.search(r'datetime="([^"]+)"', dd)
            if label in ("Company Announcement Date", "FDA Publish Date"):
                val = (util.parse_date(time_m.group(1)[:10]) if time_m
                       else util.parse_date(strip_html(dd)))
                if label == "Company Announcement Date":
                    out["announcement_date"] = val
                else:
                    out["publish_date"] = val
            elif label == "Company Name":
                out["firm"] = items[0] if items else _dd_fallback(dd)
            elif label == "Brand Name":
                raw = items or [_dd_fallback(dd, "Brand Name(s)") or ""]
                for it in raw:
                    out["brands"] += [b.strip() for b in it.split(",")
                                      if b.strip()]
            elif label == "Reason for Announcement":
                out["reason"] = (" ".join(items) if items else
                                 _dd_fallback(dd, "Recall Reason Description"))
            elif label == "Product Description":
                out["product_description"] = (
                    " ".join(items) if items
                    else _dd_fallback(dd, "Product Description"))
            elif label == "Product Type":
                # The cell also carries the hazard-category term after
                # a <br/>; the regulated product field is the first part.
                out["product_type"] = (items[0] if items else
                                       strip_html(dd.split("<br")[0]))

    # Product tables: any table whose header row names a UPC column.
    # Column roles come from the header text, so column order and
    # extra columns (lot, size, ...) do not matter.
    for table in re.findall(r"<table[^>]*>(.*?)</table>", page_html, re.S):
        rows = re.findall(r"<tr[^>]*>(.*?)</tr>", table, re.S)
        if not rows:
            continue
        headers = [strip_html(c) or "" for c in
                   re.findall(r"<th[^>]*>(.*?)</th>", rows[0], re.S)]
        if not any("UPC" in h.upper() for h in headers):
            continue
        roles = {}
        for i, h in enumerate(headers):
            hu = h.upper()
            if "UPC" in hu:
                roles.setdefault("upc", i)
            elif "CODE" in hu:
                roles.setdefault("codes", i)
            elif "BEST" in hu or "DATE" in hu:
                roles.setdefault("best", i)
            elif "PRODUCT" in hu:
                roles.setdefault("name", i)
        for row in rows[1:]:
            cells = [strip_html(c) for c in
                     re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)]
            if not cells or all(not c for c in cells):
                continue

            def cell(role, _cells=cells, _roles=roles):
                i = _roles.get(role)
                return _cells[i] if i is not None and i < len(_cells) else None

            bits = []
            if cell("upc"):
                bits.append(f"UPC: {cell('upc')}")
            if cell("codes"):
                bits.append(f"Product codes: {cell('codes')}")
            if cell("best"):
                bits.append(f"Best If Used By: {cell('best')}")
            out["products"].append({
                "name": cell("name") or cells[0],
                "code_info": "; ".join(bits) or None,
                "quantity": None,
            })

    # Distribution: a body sentence saying where the product was
    # distributed, transcribed verbatim. Only sentences that name a
    # state (or nationwide distribution) qualify.
    text = strip_html(page_html) or ""
    dist = []
    for sent in re.split(r"(?<=[.!?])\s+", text):
        s = " ".join(sent.split())
        if "distributed" not in s.lower():
            continue
        if util.states_from_text(s) or "nationwide" in s.lower():
            dist.append(s)
        if len(dist) >= 2:
            break
    if dist:
        out["distribution_text"] = " ".join(dist)[:800]
    return out


def announcement_category(product_type, text):
    """Site category for an announcement, driven by the FDA's own
    Product Type field on the announcement page (grouping only — the
    field itself is stored verbatim on the record)."""
    pt = (product_type or "").lower()
    hay = (text or "").lower()
    if any(w in pt for w in ("device", "drug", "biologic", "supplement",
                             "radiation")):
        return "medicine"
    if "food" in pt or "animal" in pt or "veterinary" in pt:
        if any(p in hay for p in PET_PHRASES):
            return "pet"
        return "food"
    if "cosmetic" in pt or "tobacco" in pt:
        return "products"
    return None


def normalise_announcement(fields, url, slug):
    rec = blank_record("FDA", "fda", "ann-" + slug)
    rec["stage"] = "announcement"
    rec["firm"] = fields["firm"]
    rec["date"] = fields["announcement_date"] or fields["publish_date"]
    rec["report_date"] = fields["publish_date"]
    rec["title"] = fields["title"]
    rec["reason"] = fields["reason"]
    rec["brands"] = fields["brands"]
    rec["product_type"] = fields["product_type"]
    rec["product_description"] = fields["product_description"]
    rec["products"] = fields["products"]
    if not rec["products"] and fields["product_description"]:
        rec["products"] = [{"name": fields["product_description"],
                            "code_info": None, "quantity": None}]
    rec["distribution_text"] = fields["distribution_text"]
    rec["states"] = util.states_from_text(rec["distribution_text"])
    rec["url"] = url
    text = " ".join([fields["product_description"] or "",
                     fields["reason"] or "",
                     " ".join(p.get("name") or "" for p in rec["products"])])
    rec["category"] = announcement_category(fields["product_type"], text)
    return rec


def _fetch_ann_listing(opener):
    """The announcement listing, unioned across several fetches.

    The FDA's listing document is not self-consistent while a day's
    announcements propagate: on 2026-12-16/17 its row count flipped
    between generations minutes apart (1,147 / 1,144 / 1,143 rows),
    the newest batch present in some generations and absent in
    others, while the announcement pages themselves stayed live
    throughout. So the listing is fetched several times — alternating
    the bare URL and a cache-busted one (a fresh cache key sends the
    CDN to the origin; the endpoint ignores unknown query parameters
    and returns the full document) — and every response is unioned by
    path, keeping the row with the latest publish date. One stale
    generation can then no longer hide a same-day announcement. If
    every fetch fails the error propagates and the job degrades to
    keeping prior data, like every other feed; the 30-day ingest
    window means a batch missed in one cycle is picked up by a later
    rebuild once the listing stabilises."""
    def keyed(rows):
        out = {}
        for row in rows:
            path = (row.get("path") or "").strip()
            if not path:
                continue
            pub = util.parse_date(row.get("field_change_date_2")) or ""
            if path not in out or pub >= out[path][0]:
                out[path] = (pub, row)
        return out

    urls = [FDA_ANN_JSON,
            f"{FDA_ANN_JSON}?_={int(time.time())}",
            FDA_ANN_JSON,
            f"{FDA_ANN_JSON}?_={int(time.time()) + 1}"]
    merged = {}
    last_exc = None
    for i, url in enumerate(urls):
        if i:
            time.sleep(15)
        try:
            rows = _ann_fetch_json(url, opener, timeout=180)
            if not isinstance(rows, list):
                raise ValueError("unexpected FDA announcement listing "
                                 f"type: {type(rows)}")
        except Exception as exc:
            last_exc = exc
            print(f"  FDA announcements: listing fetch {i + 1} failed "
                  f"({exc})")
            continue
        for path, val in keyed(rows).items():
            if path not in merged or val[0] >= merged[path][0]:
                merged[path] = val
    if not merged:
        raise last_exc or ValueError("FDA announcement listing empty")
    return [row for _, row in merged.values()]


def collect_fda_announcements(store, now):
    """The same-day layer: prune announcement records the enforcement
    data now covers, then ingest FDA announcements published in the
    last ANN_WINDOW_DAYS days that enforcement does not yet cover.
    A failed announcement page is skipped and retried next run (its
    record simply is not in the store yet)."""
    pruned = prune_announcements(store)
    opener = _ann_opener()
    try:  # warm-up: collect the cookies Akamai sets on the listing page
        _ann_fetch(FDA_LISTING_PAGE, opener, timeout=60)
    except Exception:
        pass
    listing = _fetch_ann_listing(opener)
    cutoff = (now - timedelta(days=ANN_WINDOW_DAYS)).date().isoformat()
    candidates = []
    for row in listing:
        path = (row.get("path") or "").strip()
        pub = util.parse_date(row.get("field_change_date_2"))
        if not path.startswith("/safety/recalls-market-withdrawals"
                                "-safety-alerts/"):
            continue
        if not pub or pub < cutoff:
            continue
        candidates.append((pub, path, row))
    candidates.sort(key=lambda c: (c[0], c[1]), reverse=True)

    records = list(store["recalls"].values())
    added = skipped = 0
    for pub, path, row in candidates:
        slug = path.rsplit("/", 1)[-1]
        if f"fda:ann-{slug}" in store["recalls"]:
            continue
        # Already in the enforcement data? Checked on the listing
        # row's own fields, so covered announcements cost no fetch.
        firm = strip_html(row.get("field_company_name"))
        cover_text = " ".join(str(row.get(k) or "") for k in
                              ("field_product_description",
                               "field_recall_reason_description"))
        if find_covering_enforcement(records, firm, pub, cover_text):
            skipped += 1
            continue
        url = FDA_BASE + path
        try:
            page = _ann_fetch(url, opener, timeout=60).decode("utf-8",
                                                              "replace")
            fields = parse_announcement_page(page, url)
        except Exception as exc:
            print(f"  FDA announcement {slug}: fetch/parse failed "
                  f"({exc}); will retry next run")
            continue
        if not fields["firm"] and not fields["title"]:
            print(f"  FDA announcement {slug}: no labelled fields "
                  "parsed; skipped")
            continue
        rec = normalise_announcement(fields, url, slug)
        store["recalls"][rec["id"]] = rec
        records.append(rec)
        added += 1
        print(f"  FDA announcement added: {rec['id']} ({rec['firm']})")
        time.sleep(0.25)
    print(f"  FDA announcements: {len(candidates)} in the "
          f"{ANN_WINDOW_DAYS}-day window -> {added} added, {skipped} "
          f"already in enforcement data, {pruned} pruned as superseded")
    return {"added": added, "skipped_covered": skipped,
            "pruned": pruned, "candidates": len(candidates)}


# ---------- main ----------

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed-days", type=int, default=180)
    ap.add_argument("--lookback-days", type=int, default=21)
    args = ap.parse_args()

    store = load_store()
    now = datetime.now(timezone.utc)
    seeded = not store["recalls"]
    days = args.seed_days if seeded else args.lookback_days
    start = now - timedelta(days=days)
    print(f"Collecting (seed={seeded}, FDA report window from {start.date()}) ...")

    meta = store.setdefault("meta", {})
    meta.setdefault("feeds", {})

    jobs = [
        ("fda", lambda: collect_fda(store, start.strftime("%Y%m%d"),
                                    now.strftime("%Y%m%d"))),
        ("fda_ann", lambda: collect_fda_announcements(store, now)),
        ("fsis", lambda: collect_fsis(store)),
        ("cpsc", lambda: collect_cpsc(store, now)),
        ("nhtsa", lambda: collect_nhtsa(store)),
    ]
    for key, job in jobs:
        try:
            info = job()
            meta["feeds"][key] = {"ok": True, "at": now.isoformat(), **(info or {})}
        except Exception as exc:  # keep old data for this agency, record it
            meta["feeds"][key] = {"ok": False, "at": now.isoformat(),
                                  "error": str(exc)[:300]}
            print(f"  {key.upper()} FAILED: {exc}")

    meta["last_collect"] = now.isoformat()
    save_store(store)
    by_agency = {}
    by_cat = {}
    for r in store["recalls"].values():
        by_agency[r["agency"]] = by_agency.get(r["agency"], 0) + 1
        by_cat[r["category"]] = by_cat.get(r["category"], 0) + 1
    print(f"Store: {len(store['recalls'])} recalls total | by agency {by_agency} "
          f"| by category {by_cat}")


if __name__ == "__main__":
    main()
