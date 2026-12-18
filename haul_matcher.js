// Check Your Haul — client-side matcher for RecallWire.
//
// Loaded inline by the /tools/check-your-haul/ page (build.py reads this
// file verbatim into the page) and required directly by
// tests/test_haul_matcher.js under node. One source, both contexts.
//
// The matcher is deliberately conservative, per the feature spec:
//   * an exact UPC / lot-code hit is a strong match on its own;
//   * otherwise a strong match ("Needs a check") requires the line to
//     name the record's brand (a two-token brand phrase, or one
//     distinctive brand token) PLUS product-token overlap beyond the
//     brand tokens themselves — or a near-complete containment of
//     the line's product tokens in one record's product text (the
//     shopper typed the exact product name);
//   * product-token overlap alone caps at "Worth a look";
//   * a generic word alone can never produce a strong match.
// Nothing the shopper types leaves the browser: this module runs
// entirely on data downloaded with the page.
(function (root, factory) {
  if (typeof module === "object" && module.exports) {
    module.exports = factory();
  } else {
    root.HaulMatcher = factory();
  }
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  // Filler and packaging words: they carry no matching signal. Applied
  // to product text and to the shopper's line alike (brand tokens are
  // computed separately, without this filter, so a brand like
  // "Great Value" still matches on its distinctive token).
  var STOP = new Set((
    "a an the and or of with in on for by from at as is are was were " +
    "oz ounce ounces lb lbs pound pounds g gram grams kg ml l fl wt net " +
    "ct count pack pkg package bag box can cans jar bottle bottles pouch " +
    "pouches case cases each total assorted original premium quality " +
    "value size large small medium new improved"
  ).split(" "));

  // Firm/brand words that are too generic to carry a brand match on
  // their own: a shopper typing "bread" has not named the brand
  // "Dave's Killer Bread", "foods" appears in half the firm names on
  // the food board, and category nouns (milk, soup, soap, pasta...)
  // appear inside unrelated firm names ("Mothers' Milk Bank",
  // "Common Sense Soap"). A brand hit needs a token outside this set,
  // as a distinctive single token or as part of a two-token phrase.
  var GENERIC_BRAND = new Set((
    "food foods farm farms company co inc llc corp corporation industries " +
    "industry international group brands brand products product meat meats " +
    "dairy kitchen bread mills mill labs laboratories laboratory health " +
    "care medical systems system solutions technologies technology america " +
    "american north south global national usa united states son sons " +
    "brother brothers milk egg eggs chicken beef pork cheese butter juice " +
    "soup noodle noodles pasta rice flour sugar coffee tea fish shrimp " +
    "salad sauce oil soap cat dog pea peas corn wheat"
  ).split(" "));

  function fold(tok) {
    // Light plural folding, applied identically everywhere.
    if (tok.length > 4 && tok.endsWith("ies")) return tok.slice(0, -3) + "y";
    if (tok.length > 3 && tok.endsWith("s") &&
        !tok.endsWith("ss") && !tok.endsWith("us")) return tok.slice(0, -1);
    return tok;
  }

  function rawTokens(text) {
    return String(text == null ? "" : text)
      .toLowerCase()
      .replace(/[’‘`]/g, "'")
      .replace(/'/g, "")
      .split(/[^a-z0-9]+/)
      .filter(function (t) { return t.length > 0; });
  }

  // Tokens for brand/firm matching: no stopword removal.
  function brandTokens(text) {
    var out = new Set();
    rawTokens(text).forEach(function (t) {
      var f = fold(t);
      if (f.length >= 2 || /\d/.test(f)) out.add(f);
    });
    return out;
  }

  // Tokens for product matching: stopwords and bare sizes removed.
  function prodTokens(text) {
    var out = new Set();
    rawTokens(text).forEach(function (t) {
      var f = fold(t);
      if (STOP.has(f)) return;
      if (f.length < 2 && !/\d/.test(f)) return;
      out.add(f);
    });
    return out;
  }

  function prepare(records) {
    var n = records.length;
    var df = new Map();
    var codeMap = new Map();   // exact code token -> [record indexes]
    var digitMap = new Map();  // digits-only form (>=7 digits) -> [record indexes]
    records.forEach(function (r, i) {
      r._brand = brandTokens((r.f || "") + " " + (r.b || ""));
      // Product text only: recall titles repeat the firm name plus
      // boilerplate ("X Recalls Y Products Due to..."), which would
      // poison both the overlap and the frequency counts.
      r._prod = prodTokens(r.p || "");
      var all = new Set([...r._brand, ...r._prod]);
      all.forEach(function (t) { df.set(t, (df.get(t) || 0) + 1); });
      String(r.k || "").split(/\s+/).forEach(function (tok) {
        if (!tok) return;
        var low = tok.toLowerCase();
        if (low.length >= 5 && /\d/.test(low)) {
          if (!codeMap.has(low)) codeMap.set(low, []);
          codeMap.get(low).push(i);
        }
        var digits = low.replace(/\D/g, "");
        if (digits.length >= 7) {
          if (!digitMap.has(digits)) digitMap.set(digits, []);
          if (!digitMap.get(digits).includes(i)) digitMap.get(digits).push(i);
        }
      });
    });
    return { records: records, df: df, codeMap: codeMap, digitMap: digitMap, n: n };
  }

  function codeHits(prepped, line) {
    var hits = new Set();
    String(line).split(/[\s,;]+/).forEach(function (chunk) {
      if (!chunk) return;
      var low = chunk.toLowerCase().replace(/^[^a-z0-9]+|[^a-z0-9./#-]+$/g, "");
      if (low.length >= 5 && /\d/.test(low) && prepped.codeMap.has(low)) {
        prepped.codeMap.get(low).forEach(function (i) { hits.add(i); });
      }
      var digits = chunk.replace(/\D/g, "");
      if (digits.length >= 7 && prepped.digitMap.has(digits)) {
        prepped.digitMap.get(digits).forEach(function (i) { hits.add(i); });
      }
    });
    return hits;
  }

  // The brand tokens a line establishes against one record, or null.
  // Two ways in: an adjacent two-token phrase from the line that sits
  // inside the record's brand tokens ("dave killer", "trader joe",
  // "country kitchen" — at least one token non-generic), or a single
  // distinctive token (non-generic and rare across the whole index).
  function brandHitTokens(prepped, line, record) {
    var n = prepped.n, df = prepped.df;
    var seq = rawTokens(line).map(fold);
    var hits = new Set();
    for (var i = 0; i + 1 < seq.length; i++) {
      var a = seq[i], b = seq[i + 1];
      if (record._brand.has(a) && record._brand.has(b) &&
          !(GENERIC_BRAND.has(a) && GENERIC_BRAND.has(b))) {
        hits.add(a); hits.add(b);
      }
    }
    if (hits.size) return hits;
    seq.forEach(function (t) {
      if (record._brand.has(t) && !GENERIC_BRAND.has(t) &&
          (df.get(t) || n) <= Math.max(12, 0.0025 * n)) hits.add(t);
    });
    return hits.size ? hits : null;
  }

  // Band for one line: "strong" | "possible" | "none", plus the best
  // matching records in that band (max 5), best first.
  function matchLine(prepped, line) {
    var records = prepped.records, df = prepped.df, n = prepped.n;
    var lineProd = prodTokens(line);
    var codes = codeHits(prepped, line);
    var strong = [], possible = [];
    records.forEach(function (r, i) {
      var isCode = codes.has(i);
      var hitToks = brandHitTokens(prepped, line, r);
      var overlap = [], rare = 0, weight = 0;
      lineProd.forEach(function (t) {
        if (r._prod.has(t)) {
          overlap.push(t);
          var d = df.get(t) || n;
          weight += 1 / Math.sqrt(d);
          if (d <= Math.max(10, 0.02 * n)) rare += 1;
        }
      });
      // A strong brand match needs product evidence beyond the brand
      // tokens themselves: "dish soap" must not accuse a soap-named
      // tallow firm on the word "soap" alone.
      var extra = hitToks
        ? overlap.filter(function (t) { return !hitToks.has(t); }).length
        : 0;
      var cover = lineProd.size ? overlap.length / lineProd.size : 0;
      var score = weight + (hitToks ? 2 : 0) + (isCode ? 100 : 0);
      if (isCode || (hitToks && extra >= 1) ||
          (lineProd.size >= 3 && cover >= 0.8 && overlap.length >= 3)) {
        strong.push({ r: r, score: score });
      } else if ((hitToks && overlap.length === 0) ||
                 (overlap.length >= 2 && cover >= 0.5) ||
                 (overlap.length >= 1 && cover >= 0.6 && rare >= 1)) {
        // "Worth a look" needs the overlap to cover a real share of
        // the line: one shared word in a long line is noise, while
        // one rare shared word in a short line ("kombucha") is a
        // genuine lead.
        possible.push({ r: r, score: score });
      }
    });
    var byScore = function (a, b) { return b.score - a.score; };
    if (strong.length) {
      strong.sort(byScore);
      return { line: line, band: "strong", matches: strong.slice(0, 5).map(function (m) { return m.r; }) };
    }
    if (possible.length) {
      possible.sort(byScore);
      return { line: line, band: "possible", matches: possible.slice(0, 5).map(function (m) { return m.r; }) };
    }
    return { line: line, band: "none", matches: [] };
  }

  function matchHaul(prepped, lines) {
    var results = lines
      .map(function (l) { return String(l || "").trim(); })
      .filter(function (l) { return l.length > 0; })
      .map(function (l) { return matchLine(prepped, l); });
    var counts = { total: results.length, strong: 0, possible: 0, none: 0 };
    results.forEach(function (r) { counts[r.band] += 1; });
    return { results: results, counts: counts };
  }

  return { prepare: prepare, matchLine: matchLine, matchHaul: matchHaul,
           brandTokens: brandTokens, prodTokens: prodTokens };
});
