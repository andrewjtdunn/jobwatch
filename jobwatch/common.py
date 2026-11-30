"""Shared helpers: HTTP, title/location matching, date normalisation, assertions."""
from __future__ import annotations

import dataclasses
import datetime as _dt
import gzip
import io
import json
import re
import time
import urllib.error
import urllib.request

UA = "Mozilla/5.0 (compatible; jobwatch/1.0; personal job-board check, once daily)"
TIMEOUT = 25

# 'analyt' does NOT match the word "Analyst" — keep 'analy'.
TITLE_RX = re.compile(
    r"data|analy|machine learning|[^a-z]ml[^a-z]|[^a-z]ai[^a-z]|scien|research|statist|quant",
    re.I,
)

# Evergreen pipelines that are never real openings.
EVERGREEN_RX = re.compile(
    r"resume bank|resume drop|future opportunit|general application|talent (community|network|pool)",
    re.I,
)

NYC_RX = re.compile(
    r"\b(new york|nyc|manhattan|brooklyn|queens|the bronx|bronx|staten island|"
    r"long island city|jersey city|hoboken|white plains|yonkers|stamford|morristown|"
    r"princeton|pennington|purchase|harrison|westchester|nassau|suffolk|rockland|"
    r"west brentwood)\b", re.I)
NEWARK_NJ_RX = re.compile(r"newark,?\s*(nj|new jersey)\b", re.I)
# Newark, DE is not Newark, NJ. And UPSTATE NEW YORK IS NOT NEW YORK CITY: "\bnew york\b"
# matches "Rochester, New York" and "Buffalo, New York", and the bare-NY token matches
# "Syracuse, NY", so on 2026-10-01 a consulting role offered in 30 cities -- whose only
# two New York entries were Rochester and Williamsville, both ~350 miles from Manhattan --
# was graded a clean NYC match. The state name is not the city.
#
# This is checked PER LOCATION STRING, so a list holding both "Rochester, New York" and
# "New York, NY" still qualifies on the second one, per the all-locations rule. Hudson
# Valley commuter towns are deliberately NOT listed: they are inside the metro area.
NOT_NYC_RX = re.compile(
    r"newark,?\s*(de|delaware)|"
    r"\b(albany|buffalo|rochester|syracuse|williamsville|amherst|cheektowaga|"
    r"niagara falls|ithaca|binghamton|utica|rome|schenectady|troy|watertown|"
    r"elmira|jamestown|plattsburgh|saratoga springs|oswego|olean|corning|"
    r"geneva|auburn|batavia|lockport|dunkirk|canandaigua|oneonta|cortland|"
    # Capital Region suburbs: state agencies post "Latham, NY" for offices next to Albany.
    r"latham|colonie|rensselaer|cohoes|watervliet|menands|guilderland|clifton park|"
    r"east greenbush)\b"
    r"[\s,\-\u2013]*(ny\b|new york\b)", re.I)
# A bare "NY" token ("Acme NY", "NY - New York") means the New York office.
NY_BARE_RX = re.compile(r"(^|[^A-Za-z])NY($|[^A-Za-z])")
REMOTE_RX = re.compile(r"\bremote\b|\bwfh\b|work from home|work at home|virtual office|anywhere", re.I)
# A remote token that positively scopes itself to the US. Without one of these, a bare
# "Remote" beside an office is that office's remote-work flag, not a US-remote role.
US_REMOTE_RX = re.compile(
    r"remote[\s\-\u2013(,]*(us|u\.s\.|usa|united states|north america|nationwide)\b|"
    # "US-based remote" / "US based remote": the qualifier sits BETWEEN the two words.
    r"\b(us|u\.s\.|usa|united states)[\s\-\u2013]*(based[\s\-\u2013]*)?remote|"
    r"anywhere in the (us|united states)|"
    # "Work from Home, United States" names the COUNTRY, so it is US-wide remote. A
    # state-anchored tag ("AZ - Work from home", "Work At Home-Connecticut") must NOT
    # match here -- it stays ambiguous, because the req may require residence there.
    r"work\s+(from|at)\s+home[\s\-\u2013,]*(us|usa|u\.s\.|united states)\b", re.I)
# A location that is nothing but a remote token, i.e. names no place at all.
BARE_REMOTE_RX = re.compile(
    r"^(remote|fully remote|remote work|remote - flexible|virtual|virtual office|wfh|"
    r"work from home|work at home|anywhere)$", re.I)
# A location that names the COUNTRY and no place within it. Like a bare remote token it
# identifies no office, so it must not count as an anchor: "United States" + "Remote" is
# a posting anchored nowhere, not a hybrid role at a US office. Reading it as an anchor
# dropped genuine US-remote data roles on two boards (measured 2026-10-01). This does NOT
# make a bare country on its own remote -- with no remote token in the list at all,
# location_verdict returns None before the anchor test is reached.
BARE_COUNTRY_RX = re.compile(
    r"^(us|u\.s\.|u\.s\.a\.|usa|united states|united states of america|"
    r"nationwide|national)$", re.I)
# "MYS - Kuala Lumpur", "CZE - Prague": an ISO-3166 alpha-3 prefix that is not USA.
ISO_NON_US_RX = re.compile(r"^(?!USA\b)[A-Z]{3}\s*[-\u2013]\s*")
US_PLACE_RX = re.compile(
    r"\b(AL|AK|AZ|AR|CA|CO|CT|DE|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|MA|MI|MN|MS|MO|MT|"
    r"NE|NV|NH|NJ|NM|NY|NC|ND|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VT|VA|WA|WV|WI|WY|DC)\b|"
    r"\b(alabama|alaska|arizona|arkansas|california|colorado|connecticut|delaware|florida|"
    r"georgia|hawaii|idaho|illinois|indiana|iowa|kansas|kentucky|louisiana|maine|maryland|"
    r"massachusetts|michigan|minnesota|mississippi|missouri|montana|nebraska|nevada|"
    r"new hampshire|new jersey|new mexico|new york|north carolina|north dakota|ohio|"
    r"oklahoma|oregon|pennsylvania|rhode island|south carolina|tennessee|texas|utah|"
    r"vermont|virginia|washington|west virginia|wisconsin|wyoming|"
    r"district of columbia|united states)\b|\bUSA\b", re.I)



class BoardError(RuntimeError):
    """A board could not be read. Never swallow this into 'no new jobs'."""


def http(url, *, data=None, headers=None, retries=2, expect_json=False):
    """GET/POST with a browser UA, gzip, and one retry on a reset connection."""
    hdrs = {"User-Agent": UA, "Accept-Encoding": "gzip", "Accept": "*/*"}
    if headers:
        hdrs.update(headers)
    body = None
    if data is not None:
        body = data if isinstance(data, bytes) else json.dumps(data).encode()
        hdrs.setdefault("Content-Type", "application/json")
    last = None
    for attempt in range(retries + 1):
        req = urllib.request.Request(url, data=body, headers=hdrs)
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
                raw = r.read()
                if r.headers.get("Content-Encoding") == "gzip":
                    raw = gzip.GzipFile(fileobj=io.BytesIO(raw)).read()
                text = raw.decode("utf-8", "replace")
                if expect_json:
                    try:
                        return json.loads(text)
                    except json.JSONDecodeError as e:
                        raise BoardError(f"PARSE-FAIL {url}: {e}") from e
                return text
        except urllib.error.HTTPError as e:
            # 429/403 are courtesy stops: record and move on, do not retry differently.
            raise BoardError(f"HTTP {e.code} {url}") from e
        except Exception as e:  # noqa: BLE001 - connection resets are common on Avature
            last = e
            if attempt < retries:
                time.sleep(1.5 * (attempt + 1))
                continue
    raise BoardError(f"{type(last).__name__} {url}: {last}")


def title_hit(title: str) -> bool:
    t = f" {title or ''} "
    return bool(TITLE_RX.search(t)) and not EVERGREEN_RX.search(t)


def location_verdict(locations):
    """Where a posting stands against "NYC metro, or fully remote / remote-first".

    Returns "nyc", "remote", "ambiguous", or None.

    ALL-LOCATIONS RULE: any listed location being NYC metro qualifies, however far down
    the list it sits. But the remote leg needs POSITIVE evidence of US-wide remote work.
    A bare "Remote" sitting beside a specific office is that office's remote-work flag:
    beside a non-US office it means remote-in-that-country, and beside a US office it
    means a hybrid role anchored to a city that is not New York. Neither is what we want,
    and treating them as remote is what surfaced roles in other countries and other US cities as
    NYC-eligible on 2026-09-23. Deciding this from a blocklist of foreign city names was
    the original mistake: the list can only ever be incomplete.
    """
    locs = [(l or "").strip() for l in (locations or []) if (l or "").strip()]
    if not locs:
        return None
    for s in locs:                                   # --- NYC leg
        if NOT_NYC_RX.search(s):
            continue
        if NYC_RX.search(s) or NEWARK_NJ_RX.search(s) or NY_BARE_RX.search(s):
            return "nyc"
    remote_toks = [s for s in locs if REMOTE_RX.search(s)]
    if not remote_toks:                              # --- no NYC, no remote
        return None
    if any(US_REMOTE_RX.search(s) for s in remote_toks):
        return "remote"                              # "Remote - US" and friends
    anchors = [s for s in locs
               if not BARE_REMOTE_RX.match(s) and not BARE_COUNTRY_RX.match(s)]
    if not anchors:
        return "remote"                              # listed as remote, anchored nowhere
    if all(REMOTE_RX.search(a) and US_PLACE_RX.search(a) for a in anchors):
        # "AZ - Work from home": genuinely remote, but anchored to a state for payroll and
        # the req may require residence there. Surface it, flagged, rather than drop it.
        return "ambiguous"
    return None


# --------------------------------------------------------------------------------
# REMOTE EVIDENCE IN THE DESCRIPTION, NOT THE LOCATION LIST.
#
# location_verdict() below refuses to infer remote-ness from a location list, and it is
# right to: a bare "Remote" beside an office is that office's flag. But some employers
# put the remote option in the location list as one entry among all their offices and
# state the ACTUAL answer in the job description. Reading only the list then drops a
# genuinely remote-first role.
#
# Found 2026-09-30 on a law-firm board with no NYC office: two data roles listed
# "Virtual Office" alongside 22 named offices, so the list said "not remote", while the
# description said "This position may be filled remotely or in a hybrid capacity in any
# of our Central and Eastern Time locations" and carried #LI-Remote. Both had been
# excluded since 2026-09-23. The list was never going to answer the question.
REMOTE_TEXT_RX = re.compile(
    r"#li-remote"
    r"|(?:will|can|may)\s+(?:be\s+)?(?:work(?:ed)?|filled)\s+(?:\w+\s+){0,2}remote"
    # "...or are part of our fully remote program" is benefits boilerplate about the
    # company's remote employees in general, not a statement about this role.
    r"|\b(?:fully|100%|entirely|permanently)\s+remote(?!\s+(?:program|employees|workforce|team\s*members))"
    r"|\bremote[\s\-]*(?:first|eligible|optional)\b"
    r"|\bthis\s+(?:is\s+a|position\s+is\s+a?)\s*(?:\w+\s+){0,2}remote"
    r"|\bwork\s+from\s+anywhere\b",
    re.I)
# Phrases that CANCEL the above. Checked first, because "not a remote position" contains
# "remote position" and a naive match would read it backwards.
NOT_REMOTE_TEXT_RX = re.compile(
    r"\bnot\s+(?:a\s+)?remote\b|\bno\s+remote\b|\bremote\s+work\s+is\s+not\b"
    r"|\bnot\s+eligible\s+for\s+remote\b|\bon[\-\s]?site\s+only\b"
    r"|\bmust\s+(?:be\s+)?(?:work|report)\s+(?:on[\-\s]?site|in[\-\s]?office)\b",
    re.I)
# A US time-zone scope is positive US evidence: these zones are US-only. It does not pin
# a city, so it stays a flagged maybe rather than a clean remote.
US_TZ_RX = re.compile(r"\b(eastern|central|mountain|pacific)\s+time\b", re.I)


def remote_text_verdict(text):
    """Remote-ness as stated in a job description. "remote", "ambiguous", or None.

    "remote"    -- says plainly that the role is remote, with no geographic catch.
    "ambiguous" -- says remote but ties it to a region or the employer's own footprint
                   ("in any of our Central and Eastern Time locations"). Genuinely
                   remote, but whether a given city qualifies is not stated. Surface it
                   flagged; do not drop it and do not call it Strong.
    """
    t = text or ""
    if not t:
        return None
    if NOT_REMOTE_TEXT_RX.search(t):
        return None
    if not REMOTE_TEXT_RX.search(t):
        return None
    if US_TZ_RX.search(t) or re.search(r"\bin\s+any\s+of\s+our\b", t, re.I):
        return "ambiguous"
    return "remote"


def posting_verdict(locations, text=None):
    """The location verdict for a posting, using its description when the list is silent.

    The list is tried first and wins when it is decisive -- an NYC office in the list is
    stronger evidence than any wording. Only when the list yields nothing does the
    description get a say, and the best it can produce on its own is "ambiguous" unless
    it states remote work flatly.
    """
    verdict = location_verdict(locations)
    if verdict is not None:
        return verdict
    return remote_text_verdict(text)


def location_ok(locations) -> bool:
    """True when a posting is worth surfacing on location. Ambiguous cases count: the
    human would rather dismiss a flagged maybe than lose it to an invisible filter."""
    return location_verdict(locations) is not None


def iso_date(value, *, fmt=None):
    """Normalise a board's date to YYYY-MM-DD, or None. Never guess."""
    if value in (None, "", 0):
        return None
    if isinstance(value, (int, float)):  # epoch seconds or millis
        secs = value / 1000 if value > 10_000_000_000 else value
        return _dt.datetime.utcfromtimestamp(secs).date().isoformat()
    s = str(value).strip()
    if fmt:
        try:
            return _dt.datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            return None
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", s)
    if m:
        return m.group(0)
    m = re.match(r"(\d{1,2})/(\d{1,2})/(\d{4})", s)  # non-zero-padded US format
    if m:
        mo, d, y = (int(x) for x in m.groups())
        return f"{y:04d}-{mo:02d}-{d:02d}"
    return None


def relative_date(text, *, today=None):
    """Workday-style 'Posted 3 Days Ago'. '30+ Days Ago' is not a date — return None."""
    if not text:
        return None
    t = str(text).lower()
    today = today or _dt.date.today()
    if "30+" in t:
        return None
    if "today" in t:
        return today.isoformat()
    if "yesterday" in t:
        return (today - _dt.timedelta(days=1)).isoformat()
    m = re.search(r"(\d+)\s*day", t)
    if m:
        return (today - _dt.timedelta(days=int(m.group(1)))).isoformat()
    return None  # weeks/months are too coarse to be honest


@dataclasses.dataclass
class Candidate:
    slug: str
    company: str
    role: str
    locations: list
    url: str
    req_id: str = ""
    date_posted: str = None
    date_note: str = ""
    flags: list = dataclasses.field(default_factory=list)

    def to_row(self, categories, *, loc_cap=80, why=""):
        # Show the location that actually qualified, and never let a bare "Remote"
        # stand in front of the office the role is really anchored to.
        nyc = next((l for l in self.locations
                    if not NOT_NYC_RX.search(l)
                    and (NYC_RX.search(l) or NEWARK_NJ_RX.search(l) or NY_BARE_RX.search(l))), None)
        us_remote = next((l for l in self.locations if US_REMOTE_RX.search(l)), None)
        anchors = [l for l in self.locations if not BARE_REMOTE_RX.match(l)]
        extra = len(self.locations) - 1
        loc = nyc or us_remote or (anchors[0] if anchors else
                                   (self.locations[0] if self.locations else ""))
        if extra > 0 and len(loc) < loc_cap:
            loc = f"{loc} +{extra} more"
        return {
            "Role": self.role,
            "Company": self.company,
            "Location": loc[:loc_cap],
            "userDefined:URL": self.url,
            "date:Date Posted:start": self.date_posted,
            "Category": json.dumps(categories),
            "Why": why[:140],
            "Notes": self.date_note,
        }


def assert_records(slug, records, *, minimum=1, note=""):
    """A board that returns fewer records than it must is a FAILURE, never 'no new jobs'."""
    if len(records) < minimum:
        raise BoardError(
            f"{slug}: read {len(records)} records, expected at least {minimum}. {note}".strip()
        )
    return records


def assert_field_coverage(slug, records, field, *, minimum=0.8):
    """Catches silent field drift, e.g. a board's JSON-LD locality going empty."""
    if not records:
        return records
    filled = sum(1 for r in records if r.get(field))
    ratio = filled / len(records)
    if ratio < minimum:
        raise BoardError(
            f"{slug}: field '{field}' populated on only {filled}/{len(records)} "
            f"records ({ratio:.0%} < {minimum:.0%}) — the board's shape probably changed."
        )
    return records


def assert_closes_with(slug, text, marker):
    """Sitemaps and HTML tables must arrive whole."""
    if marker not in text:
        raise BoardError(f"{slug}: response did not contain closing marker {marker!r} — truncated?")
    return text
