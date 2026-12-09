# RecallWire — Phase 1 Build Report
### December 9, 2026 · Project: `~/workspace/recall-tracker/`

Phase 1 is **built and verified locally** against the live feeds. It is
**not yet deployed** — deployment needs Morgan's two account steps in
README.md (create the empty public `recallwire` repo, enable Pages with
source "GitHub Actions"); the first workflow run then publishes to
https://quakewire.github.io/recallwire/.

Structure mirrors QuakeWire: dependency-free Python stdlib —
`collect.py` (four feeds → `data/store.json`), `build.py` +
`templates.py` (→ `dist/`), `util.py` (slugs, states, dates, firm
normalisation), `config.json`, `run.py`, and
`.github/workflows/build-deploy.yml` (every 6 hours: collect → build →
deploy to GitHub Pages → commit the store back; built-in GITHUB_TOKEN
only, no secrets; YAML validated).

## Records stored (live seed run, Dec 9, 2026)

| Agency | Records | Date range (announcement dates) | Route |
|---|---|---|---|
| FDA (openFDA) | **2,620** — food 550, drug 492, device 1,578 | initiation dates 2019-02-19 .. 2026-11-16, from enforcement **reports** dated 2026-06-12 .. 2026-12-09 (the 180-day seed window is on report date, per the API) | api.fda.gov food/drug/device enforcement, paged |
| NHTSA | **15,469 campaigns** | 2010-01-01 .. 2026-12-03 | **Bulk flat file** (see below), 249,066 rows unioned by campaign number |
| USDA FSIS | **0 — feed failed** | — | API refused this network (below) |
| CPSC | **0 — feed failed** | — | Service erroring at build time (below) |
| **Total** | **18,089 recalls** | | food 550 · medicine 2,070 · vehicles 15,469 · products 0 · pet 0 |

## Pages built

| Page type | Count |
|---|---|
| Recall pages | 18,089 |
| Vehicle pages (year/make/model) | 40,408 |
| Make hubs | 999 |
| Brand pages (+ index) | 2,289 |
| Category hubs | 5 |
| State pages (+ index) | 55 |
| Daily digest pages (last 370 days + today alias) | 275 |
| Weekly roundup pages | 883 |
| Home, archive, about, 404 | 4 |
| **Sitemap URLs** | **63,008** (sitemap index + 2 chunk files; the count passes the 50k-per-file protocol limit, so the builder chunks automatically) |

`dist/` is **605 MB**; `data/store.json` is **40 MB**. Build takes ~35 s
locally; the collector took ~6.5 min on the seed run, almost all of it
waiting on the failing CPSC service's retries.

## Spot checks (stored record vs the official agency source, Dec 9)

1. **FDA food H-0218-2027** (Smith Teamaker, LLC) vs openFDA live:
   firm, Class II classification, product description, distribution
   ("Nationwide and in Canada.") — exact matches. **Code info matches
   character-for-character**: "Batch Codes: 25189 25325 26064 26071
   26152 26216 Best By Dates: 07/07/2027 11/21/2027 05/05/2028
   03/12/2028 06/01/2028 08/04/2028". Dates match after format
   conversion (ours 2026-10-07 = API 20261007).
2. **FDA drug D-0145-2027** (Victory Medical Center Pharmacy) vs
   openFDA live: firm, Class II, product description and reason
   ("Lack of Processing Controls") — exact matches.
3. **NHTSA campaign 26T014000** (Wheel Pros tire recall) vs
   api.nhtsa.gov campaignNumber lookup: manufacturer, component
   (TIRES:MARKINGS), defect summary and remedy — verbatim matches.
   Report-received date matches (flat file 2026-09-10 = API
   "10/09/2026", which the API renders dd/mm/yyyy). One asymmetry:
   the API's campaign response carries no unit count, so the "549
   potentially affected" figure on our page comes from the flat file's
   POTAFF field — the authoritative bulk source — not from the API.

Also verified: homepage title is exactly "Recalls Today — food, drug,
product and vehicle recalls | RecallWire"; the standing republication
line appears on recall pages; a full-text scan of `dist/` found **zero**
placeholder text and zero QuakeWire/Earth-Events leftovers; the
RecallWire brand appears throughout; `robots.txt` and the sitemap
index point at the configured base_url.

## Feed failures and how they degraded

- **FSIS — HTTP 403 from this network.** The endpoint is behind Akamai
  bot protection. The collector sends the complete browser-shaped
  header set that working open-source implementations document as
  required; this VM's datacenter IP is refused regardless (verified
  with three header sets, urllib and curl). The run logged the failure
  in the store metadata and continued — exactly the designed path.
  Whether GitHub Actions IPs fare better is unknown until the first CI
  run; if they are also refused, FSIS stays at its last good state
  (currently empty) while the other three agencies update. The FSIS
  normaliser is written to the feed's documented `field_*` schema
  (dedupe on recall number, English row preferred, stringified-list
  unwrapping) but could not be exercised against a live payload from
  this network.
- **CPSC — service-side failure at build time.** The full dump
  returned CPSC's own error payload ("The underlying provider failed
  on Open") on repeated attempts, and the dated-chunk fallback got the
  same payload or HTTP 503 for all five chunks. This is the flakiness
  the spec predicted; the collector keeps prior data (empty on a seed
  run) and retries next run. The Products and Pet Food hubs therefore
  render with an honest "no recalls in our records yet" state at
  launch and will populate on the first successful pull.
- **openFDA has no animal enforcement endpoint** (both
  `animal/enforcement` and `animalandveterinary/enforcement` return
  404 — the task brief assumed one exists). Pet-food recalls live in
  the food endpoint; the collector classifies them from the record's
  own text with a conservative phrase list, and probes for an animal
  endpoint on every run. **Pet audit of the seed window:** 3 of 550
  food records contain a pet-ish word, all false positives (PET
  plastic packaging, prose) that the phrase list correctly did *not*
  classify — so the empty Pet Food hub at seed is the honest result,
  not a classification miss.

## NHTSA route taken

The **bulk flat file** route worked: `FLAT_RCL_POST_2010.zip` from
`https://static.nhtsa.gov/odi/ffdd/rcl/` (the `/odi/rcl/` path 404s;
`ffdd` is the live one). All 249,066 rows carry report-received dates
from 2010-01-01 onward; unioned by campaign number they yield 15,469
campaigns and 40,408 distinct year/make/model pages. Because the flat
file enumerates every vehicle row per campaign, the model-name-variant
union the spec warns about is inherent — no per-vehicle API iteration
was needed. Vehicle text is reproduced as published, including the
file's capitalisation ("2021 FORD F-150 recalls — 29 campaigns").

## Honest limitations

- **Site weight:** 605 MB of `dist/` is under GitHub Pages' 1 GB site
  limit, but every CI run uploads the full artifact; expect the deploy
  step to take minutes. If growth continues, the vehicle archive is
  the first candidate for trimming (e.g. dropping pre-2015 vehicle
  pages) — a Phase 2 decision, not silently done here.
- **Store growth:** the 40 MB `store.json` is committed back every
  6 hours. Git compresses the deltas, but repo growth should be
  reviewed at the 90-day check (already noted in README).
- **FDA window semantics:** seeding filters on the weekly *report*
  date, so a handful of records in the store have initiation dates
  years old (long-running recalls re-reported in the window). Pages
  show both dates when they differ; nothing is hidden.
- **Distribution parsing:** state pages are built from states the
  notice names in its distribution text (free prose for FDA). A state
  named in an unusual format can be missed; the recall page always
  shows the distribution text verbatim, and "Nationwide" notices are
  labelled as such rather than fanned out silently — state pages list
  nationwide recalls separately counted.
- **CPSC chunk fallback is slow** when the service is degraded
  (five chunks × long timeouts). It only engages when the dump fails.
- **FSIS and CPSC launch empty** (above). The site is fully functional
  on FDA + NHTSA from day one; the two missing agencies are a feed
  availability problem, not a build defect, and both retry
  automatically every 6 hours.

## Morgan's remaining steps

None for the build. For deployment (README §"Remaining setup"): create
the empty public `recallwire` repo under the QuakeWire account and set
Pages source to "GitHub Actions" — then Muse pushes and triggers the
first run, as with QuakeWire.
