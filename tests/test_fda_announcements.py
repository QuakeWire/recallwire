"""Tests for the FDA announcement layer in collect.py / build.py.

Run:  python3 tests/test_fda_announcements.py

Coverage:
  * The announcement-page parser against the real Flowers Foods
    announcement page (fixture saved from fda.gov on 2026-12-16 —
    the recall whose absence motivated this layer).
  * The record the parser feeds: stage marker, no classification,
    category, distribution states, and UPCs reachable by the site
    search's code-token extraction (build.code_tokens).
  * The merge: a matching enforcement record supersedes the
    announcement (and leaves a redirect); a different firm's record
    and a same-firm/different-product/stale-date record do not.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import build  # noqa: E402  (imported for code_tokens; runs no build)
import collect  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
FIXTURE = os.path.join(HERE, "fixtures", "fda-ann-flowers-foods.html")
URL = ("https://www.fda.gov/safety/recalls-market-withdrawals-safety-alerts/"
       "flowers-foods-issues-recall-select-products-due-possible-"
       "foreign-matter-contamination")
SLUG = ("flowers-foods-issues-recall-select-products-due-possible-"
        "foreign-matter-contamination")


def flowers_fields():
    with open(FIXTURE, encoding="utf-8") as fh:
        return collect.parse_announcement_page(fh.read(), URL)


def test_parser():
    f = flowers_fields()
    assert f["firm"] == "Flowers Foods, Inc.", f["firm"]
    assert f["announcement_date"] == "2026-12-14", f["announcement_date"]
    assert f["publish_date"] == "2026-12-16", f["publish_date"]
    assert "aluminum" in (f["reason"] or "").lower(), f["reason"]
    assert "Dave’s Killer Bread" in f["brands"], f["brands"]
    assert "Nature’s Own" in f["brands"], f["brands"]
    assert len(f["brands"]) >= 5, f["brands"]
    assert f["product_type"] == "Food & Beverages", f["product_type"]
    assert len(f["products"]) >= 10, len(f["products"])
    upcs = " ".join(p.get("code_info") or "" for p in f["products"])
    for upc in ("73402115603",   # Country Kitchen 100% Wheat
                "72250025232",   # Nature's Own 100% Whole Grain
                "13764027053"):  # Dave's Killer Bread 100% Wheat (FDA page's value)
        assert upc in upcs, upc
    print("parser: OK")


def test_record():
    rec = collect.normalise_announcement(flowers_fields(), URL, SLUG)
    assert rec["id"] == f"fda:ann-{SLUG}", rec["id"]
    assert rec["stage"] == "announcement"
    assert rec["hazard"] is None, "announcement records carry no class"
    assert rec["date"] == "2026-12-14"
    assert rec["report_date"] == "2026-12-16"
    assert rec["category"] == "food", rec["category"]
    assert rec["url"] == URL
    for code in ("CT", "VA", "VT", "NY"):
        assert code in rec["states"], rec["states"]
    toks = build.code_tokens(rec)
    assert "72250025232" in toks, "UPC must be searchable"
    badges = build.risk_badges(rec)
    assert any("enforcement listing pending" in b for b in badges), badges
    assert not any("Class I" in b or "Class II" in b or "Class III" in b
                   for b in badges), badges
    print("record: OK")


def _enf(number, firm, date, title, reason, product_name):
    rec = collect.blank_record("FDA", "fda", number)
    rec.update(firm=firm, date=date, title=title, reason=reason,
               hazard="Class II",
               products=[{"name": product_name, "code_info": None,
                          "quantity": None}])
    return rec


def test_merge():
    ann = collect.normalise_announcement(flowers_fields(), URL, SLUG)

    # A matching enforcement record supersedes the announcement and
    # leaves a redirect from the announcement path to its own.
    enf = _enf("F-9999-2027", "Flowers Foods, Inc.", "2026-12-14",
               "Bread products",
               "Potential presence of aluminum metal fragments",
               "Nature's Own 100% Whole Grain bread 20 oz")
    store = {"meta": {}, "recalls": {ann["id"]: ann, enf["id"]: enf}}
    assert collect.prune_announcements(store) == 1
    assert ann["id"] not in store["recalls"]
    assert enf["id"] in store["recalls"]
    redir = store["meta"]["redirects"]
    assert redir == {f"recalls/fda-ann-{SLUG}/": "recalls/fda-f-9999-2027/"}, redir

    # A different firm's record — even with identical reason text —
    # must not merge.
    other = _enf("F-8888-2027", "Acme Baking Co.", "2026-12-15",
                 "Bread products",
                 "Potential presence of aluminum metal fragments",
                 "Acme sliced bread")
    store2 = {"meta": {}, "recalls": {ann["id"]: ann, other["id"]: other}}
    assert collect.prune_announcements(store2) == 0
    assert ann["id"] in store2["recalls"]

    # Same firm, different product and reason, outside the date
    # window (the firm's real October 2026 milk-allergen recall):
    # must not merge.
    old = _enf("F-7777-2027", "Flowers Foods, Inc.", "2026-09-28",
               "Nature's Own Hawaiian Bread",
               "Undeclared milk allergen",
               "Nature's Own Hawaiian Bread, 20oz single loaf")
    store3 = {"meta": {}, "recalls": {ann["id"]: ann, old["id"]: old}}
    assert collect.prune_announcements(store3) == 0
    assert ann["id"] in store3["recalls"]
    print("merge: OK")


if __name__ == "__main__":
    test_parser()
    test_record()
    test_merge()
    print("ALL TESTS PASSED")
