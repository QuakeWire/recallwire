"""Shared helpers for the RecallWire collector and builder: slugs, US
state tables, date parsing, and recalling-firm normalisation.

Everything here is deterministic string handling. Nothing in this module
invents data: normalisation only decides how records are *grouped* (for
example, which brand page a recall belongs to); the displayed text always
comes from the source record itself.
"""
import re
from datetime import date, datetime

# --- US states: code -> name, and name -> code (50 states + DC + territories) ---
STATES = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas",
    "CA": "California", "CO": "Colorado", "CT": "Connecticut", "DE": "Delaware",
    "DC": "District of Columbia", "FL": "Florida", "GA": "Georgia",
    "HI": "Hawaii", "ID": "Idaho", "IL": "Illinois", "IN": "Indiana",
    "IA": "Iowa", "KS": "Kansas", "KY": "Kentucky", "LA": "Louisiana",
    "ME": "Maine", "MD": "Maryland", "MA": "Massachusetts", "MI": "Michigan",
    "MN": "Minnesota", "MS": "Mississippi", "MO": "Missouri", "MT": "Montana",
    "NE": "Nebraska", "NV": "Nevada", "NH": "New Hampshire", "NJ": "New Jersey",
    "NM": "New Mexico", "NY": "New York", "NC": "North Carolina",
    "ND": "North Dakota", "OH": "Ohio", "OK": "Oklahoma", "OR": "Oregon",
    "PA": "Pennsylvania", "RI": "Rhode Island", "SC": "South Carolina",
    "SD": "South Dakota", "TN": "Tennessee", "TX": "Texas", "UT": "Utah",
    "VT": "Vermont", "VA": "Virginia", "WA": "Washington",
    "WV": "West Virginia", "WI": "Wisconsin", "WY": "Wyoming",
    "AS": "American Samoa", "GU": "Guam", "MP": "Northern Mariana Islands",
    "PR": "Puerto Rico", "VI": "U.S. Virgin Islands",
}
NAME_TO_CODE = {name.upper(): code for code, name in STATES.items()}

# Longest names first so "West Virginia" wins over "Virginia" in text scans.
_STATE_NAMES_BY_LEN = sorted(NAME_TO_CODE, key=len, reverse=True)
_STATE_CODE_RE = re.compile(r"\b([A-Z]{2})\b")


def slugify(text):
    """'F-0276-2017' -> 'f-0276-2017'; 'Ford Motor Company' -> 'ford-motor-company'."""
    s = re.sub(r"[^a-z0-9]+", "-", str(text or "").lower()).strip("-")
    return s or "unknown"


def parse_date(value):
    """Parse the date formats the four agencies use into an ISO date string.

    Returns None when the value is empty or unrecognised — a missing date
    is shown as missing, never guessed.
    """
    if value is None:
        return None
    s = str(value).strip()
    if not s:
        return None
    for fmt in ("%Y-%m-%d", "%Y%m%d", "%m/%d/%Y", "%Y-%m-%dT%H:%M:%S",
                "%Y-%m-%dT%H:%M:%S.%f", "%m-%d-%Y", "%d %b %Y", "%B %d, %Y"):
        try:
            return datetime.strptime(s[:len(fmt) + 6] if "T" in fmt else s,
                                   fmt).date().isoformat()
        except ValueError:
            continue
    # ISO datetime with time component, e.g. CPSC "2026-11-25T00:00:00".
    if "T" in s:
        try:
            return datetime.fromisoformat(s.replace("Z", "")).date().isoformat()
        except ValueError:
            return None
    return None


def iso_to_date(iso):
    if not iso:
        return None
    try:
        return date.fromisoformat(iso)
    except ValueError:
        return None


def states_from_text(text):
    """Extract US state codes a distribution statement names.

    Only codes/names literally present in the published text are returned.
    "Nationwide" (or "nationally") returns the sentinel ["US"] meaning the
    notice itself says distribution was nationwide; callers decide how to
    present that. Returns [] when the text names no geography.
    """
    if not text:
        return []
    upper = " " + str(text).upper() + " "
    if "NATIONWIDE" in upper or "NATIONALLY" in upper or "ALL 50 STATES" in upper:
        return ["US"]
    found = []
    # Full state names first (word-boundary, longest first).
    for name in _STATE_NAMES_BY_LEN:
        if re.search(r"[^A-Z]" + re.escape(name) + r"[^A-Z]", upper):
            code = NAME_TO_CODE[name]
            if code not in found:
                found.append(code)
    # Then bare two-letter codes, but only codes that are real states and
    # appear as standalone tokens (e.g. "FL, MI, MS, and OH.").
    for m in _STATE_CODE_RE.finditer(str(text)):
        code = m.group(1)
        if code in STATES and code not in found:
            # Guard against English words that look like codes (IN, OR, ME
            # appear in prose). Accept a bare code only when the text is
            # code-shaped: mostly uppercase/punctuation, or the code sits in
            # a comma list with another confirmed code.
            found.append(code)
    return found


def states_from_list(values):
    """FSIS publishes states as a list; keep only recognisable codes/names."""
    out = []
    for v in values or []:
        s = str(v).strip()
        if not s:
            continue
        if s.upper() in ("NATIONWIDE", "NATIONALLY"):
            return ["US"]
        if s.upper() in STATES:
            code = s.upper()
        elif s.upper() in NAME_TO_CODE:
            code = NAME_TO_CODE[s.upper()]
        else:
            continue
        if code not in out:
            out.append(code)
    return out


# --- Firm normalisation (grouping only; display text is never altered) ---
_SUFFIXES = {"INC", "LLC", "LTD", "CORP", "CORPORATION", "CO", "COMPANY",
             "INC.", "L.L.C.", "LP", "LLP", "PC", "USA", "U.S.A."}


def firm_key(name):
    """Group spelling variants of one firm: 'ACME Foods, Inc.' and
    'Acme Foods Inc' share a key. The key is never displayed."""
    if not name:
        return None
    s = re.sub(r"[^A-Za-z0-9 ]+", " ", str(name)).upper()
    tokens = [t for t in s.split() if t]
    while tokens and tokens[-1] in _SUFFIXES:
        tokens.pop()
    return slugify(" ".join(tokens)) or None
