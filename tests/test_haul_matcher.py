"""Tests for the Check Your Haul matcher (haul_matcher.js).

Run:  node tests/test_haul_matcher.js <haul-index.json> [corpus.json]

The index argument is any haul-index.json in the shape build.py emits
(the live one can be fetched from https://recallwire.net/haul-index.json
once the feature is deployed). The corpus (tests/haul-corpus.json) is
built from records actually in the store — see its _note.

Gate (the feature does not ship unless this passes):
  * every positive reaches at least its min_band, with the expected
    record among the matches shown for that band;
  * ZERO negatives reach the strong band.
"""
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    index_path = sys.argv[1]
    corpus_path = sys.argv[2] if len(sys.argv) > 2 else os.path.join(
        HERE, "haul-corpus.json")
    driver = os.path.join(HERE, "_haul_driver.js")
    with open(driver, "w", encoding="utf-8") as fh:
        fh.write(DRIVER)
    try:
        out = subprocess.run(
            ["node", driver, os.path.join(ROOT, "haul_matcher.js"),
             index_path, corpus_path],
            capture_output=True, text=True, timeout=300)
    finally:
        os.unlink(driver)
    sys.stdout.write(out.stdout)
    sys.stderr.write(out.stderr)
    return out.returncode


DRIVER = r"""
const fs = require("fs");
const M = require(process.argv[2]);
const index = JSON.parse(fs.readFileSync(process.argv[3], "utf8"));
const corpus = JSON.parse(fs.readFileSync(process.argv[4], "utf8"));
const records = index.records || index;
const prepped = M.prepare(records);
const ORDER = { none: 0, possible: 1, strong: 2 };
let fails = 0;
for (const p of corpus.positives) {
  const res = M.matchLine(prepped, p.line);
  const hit = res.matches.some(m =>
    ((m.f || "") + " " + (m.t || "") + " " + (m.p || "")).toLowerCase()
      .includes(p.expect.toLowerCase()));
  const ok = ORDER[res.band] >= ORDER[p.min_band] && hit;
  if (!ok) {
    fails += 1;
    console.log("FAIL positive: " + JSON.stringify(p.line) + " -> band=" +
      res.band + " expected>=" + p.min_band + " expectHit=" + hit +
      " matches=" + res.matches.map(m => (m.f || m.t || "").slice(0, 40)).join(" | "));
  }
}
let negStrong = 0;
for (const line of corpus.negatives) {
  const res = M.matchLine(prepped, line);
  if (res.band === "strong") {
    negStrong += 1;
    console.log("FAIL negative (strong): " + JSON.stringify(line) + " -> " +
      res.matches.map(m => (m.f || "") + " / " + (m.t || "").slice(0, 50)).join(" | "));
  }
}
console.log("positives: " + corpus.positives.length +
  ", negatives: " + corpus.negatives.length +
  ", positive failures: " + fails +
  ", negative strong matches: " + negStrong);
process.exit(fails === 0 && negStrong === 0 ? 0 : 1);
"""


if __name__ == "__main__":
    sys.exit(main())
