"""Collector: pulls the four official US recall feeds into data/store.json.

Phase 1 sources (all free, public US government data):
  * FDA via openFDA enforcement reports — food, drug and device endpoints
    (pet-food recalls are published inside the food endpoint and are
    classified into the pet category from the record's own text; openFDA
    offers no animal enforcement endpoint — probed on every run).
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
