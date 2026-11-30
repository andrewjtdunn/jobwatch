"""Workday CXS search. limit is capped at 20 regardless of what you ask for, and "N
Locations" rows must be resolved on the detail endpoint or the all-locations rule
silently fails."""
import re
import time
from html import unescape

from ..common import assert_records, http, relative_date

# Workday's edge answers 429 to a request that lacks Accept-Language, and to a detail GET
# that lacks a JSON Content-Type, on both search and detail. Send what its own UI sends.
_HDRS = {"Accept": "application/json", "Accept-Language": "en-US",
         "Content-Type": "application/json"}


def _search(cfg, keyword, offset, facets=None):
    payload = {"appliedFacets": facets or {}, "limit": 20, "offset": offset, "searchText": keyword or ""}
    return http(cfg["endpoint"], data=payload, headers=_HDRS, expect_json=True)


def _detail(cfg, external_path):
    """-> (locations, startDate, plain-text description) from the detail endpoint."""
    base = cfg["endpoint"].rsplit("/jobs", 1)[0]
    data = http(base + external_path, headers=_HDRS, expect_json=True)
    info = data.get("jobPostingInfo") or {}
    locs = [info.get("location")] + list(info.get("additionalLocations") or [])
    return [l for l in locs if l], info.get("startDate"), _plain(info.get("jobDescription"))


_TAG_RX = re.compile(r"<[^>]+>")
_WS_RX = re.compile(r"\s+")


def _plain(html):
    """Job description HTML as one line of plain text, for classify(text=...)."""
    return _WS_RX.sub(" ", unescape(_TAG_RX.sub(" ", html or ""))).strip()


def fetch(cfg):
    seen = {}
    passes = [(k, None) for k in cfg.get("keywords", [""])]
    for facet in cfg.get("facet_passes", []):
        passes.append((facet.get("keyword", ""), facet.get("facets")))
    for keyword, facets in passes:
        offset, total = 0, None
        while True:
            data = _search(cfg, keyword, offset, facets)
            posts = data.get("jobPostings", [])
            if data.get("total"):          # only page 1 carries the real total; later pages send 0
                total = data["total"]
            for p in posts:
                path = p.get("externalPath", "")
                seen[path] = {
                    "id": p.get("bulletFields", [""])[0] if p.get("bulletFields") else path,
                    "title": p.get("title", ""),
                    "locations": [p.get("locationsText", "")],
                    "url": cfg["url_shape"].format(path=path),
                    "date": relative_date(p.get("postedOn")),
                    "date_note": "",
                    "_path": path,
                    # Some tenants omit locationsText from the search rows entirely; the
                    # location then lives only on the detail endpoint, so resolve those too
                    # or every row fails the location rule with an empty string.
                    "_multi": not (p.get("locationsText") or "").strip()
                              or ("location" in (p.get("locationsText") or "").lower()
                                  and any(ch.isdigit() for ch in (p.get("locationsText") or ""))),
                }
            offset += 20
            if not posts or len(posts) < 20:
                break
            if total is not None and offset >= total:
                break
            if offset >= cfg.get("max_offset", 2000):
                break
            time.sleep(0.3)
    records = list(seen.values())
    assert_records(cfg["slug"], records, minimum=cfg.get("min_records", 1))
    return records


def resolve_locations(cfg, records):
    """Second pass, for title hits only.

    By default only rows whose search card says 'N Locations' (or no location) are opened.
    With cfg["read_description"] every title hit is opened and its description kept as
    r["description"], which run.py passes to classify(text=...). That is for tenants whose
    location list names only offices while the body says "remote eligible in the
    continental U.S." -- reading the list alone drops those roles (seen 2026-11-02).
    """
    read_desc = bool(cfg.get("read_description"))
    for r in records:
        if not (r.get("_multi") or read_desc):
            continue
        try:
            locs, start, desc = _detail(cfg, r["_path"])
        except Exception:  # a single detail miss must not fail the board
            continue
        if locs:
            r["locations"] = locs
        if read_desc and desc:
            r["description"] = desc
        if start and not r.get("date"):
            from ..common import iso_date
            r["date"] = iso_date(start)
        time.sleep(0.3)
    return records
