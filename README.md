# RecallWire

An automated US recall tracker. A collector pulls free US government
recall data — **FDA** enforcement reports (food, drugs, medical devices,
pet food), **USDA FSIS** meat/poultry/egg recalls, **CPSC** consumer
product recalls, and **NHTSA** vehicle campaigns — into a local store,
and a generator rebuilds the whole site as static HTML. No writing, no
database server, no third-party Python dependencies (standard library
only, Python 3.11+).

**Hard rules:** no figure or identifier is ever invented. Lot codes,
UPCs, model numbers and campaign numbers are copied exactly as the
agencies published them; if a feed did not publish a field, the page
omits it. Every recall page links its official agency notice, is dated
by the announcement date in the agency's record, and carries the line
"RecallWire republishes official US government recall data. Always
confirm details on the agency page before acting." Remedy text is the
agency's own wording — the site gives no medical or legal advice.

## What's in the site

| Page | Path |
|---|---|
| Latest recalls dashboard | `/` |
| Recall pages | `/recalls/<agency>-<number>/` |
| Category hubs | `/food/`, `/medicine/`, `/vehicles/`, `/products/`, `/pet-food/` |
| Brand pages | `/brands/<firm>/` |
| Vehicle pages (year/make/model) | `/vehicles/<make>/<year>-<model>/` |
| Make hubs | `/vehicles/<make>/` |
| State pages | `/states/<code>/` |
| Daily digests | `/days/<date>/`, `/days/today/` |
| Weekly roundups | `/weeks/<year>-w<week>/` |
| Largest recalls in history | `/history/`, `/history/<slug>/` |
| About & sources | `/about/` |
| `sitemap.xml`, `robots.txt` | at the root |

## Run it locally

```bash
python3 run.py              # collect live feeds, then build into dist/
python3 run.py --no-collect # rebuild from data/store.json only
python3 collect.py          # just update the store
python3 build.py            # just rebuild the site
```

The first collect seeds 180 days of FDA enforcement reports, the full
FSIS list, 24 months of CPSC recalls, and every NHTSA campaign announced
from 2010 onward (from NHTSA's official bulk flat file — NHTSA has no
latest-by-date API). Later collects re-pull 21 days of FDA reports to
catch revisions; the other three sources are full pulls every run. The
store (`data/store.json`) is plain JSON and is meant to be committed to
git — that is how history accumulates in CI. Records are never deleted:
a recall page is permanent.

If a feed fails (they do — see below), the collector keeps that
agency's previously stored data, records the error in the store's
metadata, and the rest of the run continues.

## How it deploys

`.github/workflows/build-deploy.yml` runs every 6 hours: collect →
build → deploy `dist/` to GitHub Pages → commit the updated store back
to the repo. It uses only the built-in `GITHUB_TOKEN`; no secrets.

### Remaining setup (Morgan's only steps — do these once)

1. **Create the repository:** on github.com (signed in as **QuakeWire**,
   the same account as QuakeWire) → **+** → **New repository** → name it
   exactly **`recallwire`** → **Public** → **Create repository**. Do not
   add a README or any starter files.
2. **Push this project** to that repository (Muse does this with the
   setup token, as with QuakeWire).
3. **Enable Pages:** in the repo → **Settings** → **Pages** → under
   "Build and deployment", set **Source** to **GitHub Actions**.
4. **First run:** Actions tab → "Collect, build and deploy" → Run
   workflow (or wait for the 6-hour schedule). The site appears at
   **https://quakewire.github.io/recallwire/** — `config.json` already
   carries this as `base_url` (used only in `sitemap.xml`/`robots.txt`;
   all internal links are relative).
5. **Later (optional):** submit `sitemap.xml` in Google Search Console;
   buy the ~$12/yr domain when traffic justifies an AdSense application
   (see the project spec, §6).

No Cloudflare settings are involved. If the site is ever moved behind
Cloudflare, leave **Bot Fight Mode OFF** (documented cases of it
challenging Googlebot).

## Feed notes and known limitations (Phase 1)

- **FSIS is behind Akamai bot protection.** The collector sends a
  complete browser-shaped header set, which the agency's own public
  feed requires. Some networks/IPs are still refused (HTTP 403); when
  that happens the FSIS slice of the store simply stays at its last
  good state and the error is logged — the site runs on three agencies
  until a pull succeeds.
- **CPSC's service is flaky.** Filtered queries intermittently error
  and the full JSON dump occasionally returns a server-side error
  payload; the collector tries the dump, then dated half-year chunks,
  then keeps prior data.
- **openFDA has no animal enforcement endpoint.** Pet-food recalls are
  published inside the FDA food enforcement reports; the collector
  classifies a food record as pet food only when the record's own text
  names it as such (documented phrase list in `collect.py`). The
  collector also probes for an animal endpoint on every run in case
  openFDA adds one.
- **FDA dates:** a page's date is the recall initiation date from the
  enforcement record; the weekly report date is shown separately in the
  facts table when it differs. FDA enforcement publication lags the
  firm's announcement by days.
- **NHTSA model-name variants:** campaigns are unioned by campaign
  number across every year/make/model row in the flat file, so variant
  spellings land on one campaign page. Vehicle pages exist for every
  year/make/model with at least one campaign from 2010 onward.
- **Distribution parsing:** state pages are built only from states the
  notice itself names (or a nationwide statement). FDA distribution
  text is free prose, so a state named in an unusual format can be
  missed; the recall page always shows the distribution text verbatim.
- **Store size:** the NHTSA archive makes `data/store.json` large
  (tens of MB). It is committed back by CI like QuakeWire's, but repo
  growth should be reviewed at the 90-day check.

## Files

- `collect.py` — feed collection + store maintenance
- `build.py` — static site generation
- `templates.py` — shared page shell, CSS, republication notice
- `util.py` — slugs, state tables, date parsing, firm normalisation
- `config.json` — site name + base URL
- `data/store.json` — the accumulated recall store (commit this)
- `dist/` — generated site (git-ignored; rebuilt every run)
