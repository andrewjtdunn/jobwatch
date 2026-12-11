"""Offline tests. These are the guard against a refactor silently breaking a parser:
they run without network, against payloads captured from the real boards.

    python -m pytest tests/ -q      (or: python tests/test_parsers.py)
"""
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from jobwatch import common
from jobwatch.adapters import (ashby, avature, gem, greenhouse, icims, jobvite, json_search,
                               radancy, roster, sitemap, workday)

FIX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "fixtures")


def _stub(value):
    """Adapters import http by name, so patch it on each adapter module."""
    for mod in (ashby, greenhouse, jobvite):
        mod.http = lambda *a, **k: value  # noqa: E731


def test_location_rule():
    """Criteria are "NYC metro, or fully remote / remote-first". The remote leg needs
    POSITIVE evidence of US-wide remote: a bare "Remote" beside a named office is that
    office's remote-work flag, not a remote-first role."""
    ok = common.location_ok
    assert ok(["San Francisco HQ", "New York City Office"])            # NYC as a secondary
    assert ok(["Jersey City, NJ"]) and ok(["Charlotte", "Jersey City", "Atlanta"])
    assert ok(["Remote"]) and ok(["Remote - US"]) and ok(["US Remote"])
    assert ok(["Acme NY", "Remote"])                                 # bare NY = the NY office
    assert ok(["MA - Wellesley", "Work At Home-New York"])
    assert not ok(["Newark, DE"])                                      # not Newark, NJ
    assert not ok(["Chicago, IL"]) and not ok(["Melbourne", "Sydney", "Remote"])


def test_bare_remote_beside_an_office_is_not_remote_first():
    """The 2026-09-23 regression, with the exact values that caused it. Every one of these
    was surfaced as an NYC-eligible match; several were labelled Strong. The old rule
    decided US-ness from a blocklist of foreign city names, so a city missing from the
    list read as American, and it treated "Remote" beside a US
    office as remote-first."""
    v = common.location_verdict
    assert v(["MYS - Kuala Lumpur", "Remote"]) is None       # remote-in-Malaysia
    assert v(["CZE - Prague", "CZE - Brno", "Remote"]) is None
    assert v(["Palo Alto", "Remote"]) is None                # hybrid, anchored to Palo Alto
    assert v(["Acme SF", "Remote"]) is None
    assert v(["San Francisco HQ", "Remote"]) is None
    assert v(["USA - Tempe, AZ", "Remote"]) is None          # US, but not NYC and not remote-first
    assert v(["Palo Alto", "Virginia", "Miami", "Remote"]) is None
    # ... while the genuine ones still pass, by the leg that actually qualified them
    assert v(["USA - New York, NY", "Remote"]) == "nyc"
    assert v(["San Francisco HQ", "New York City Office", "Remote"]) == "nyc"
    assert v(["Remote"]) == "remote"
    assert v(["Remote, United States"]) == "remote"
    # a state-anchored work-from-home tag is real remote work, but may require residence
    assert v(["AZ - Work from home"]) == "ambiguous"
    assert common.location_ok(["AZ - Work from home"])       # surfaced, flagged, not dropped


def test_displayed_location_never_hides_the_real_anchor():
    """The display half of the same bug: picking the first "qualifying" item put a bare
    "Remote" in the Location column while the role was anchored to an office abroad."""
    p = common.Candidate(slug="t", role="Senior Data Scientist", company="X", url="u",
                       locations=["MYS - Kuala Lumpur", "Remote"])
    assert p.to_row([])["Location"].startswith("MYS - Kuala Lumpur")
    q = common.Candidate(slug="t", role="Senior Data Scientist", company="X", url="u",
                       locations=["San Francisco HQ", "New York City Office", "Remote"])
    assert q.to_row([])["Location"].startswith("New York City Office")


def test_title_rule():
    assert common.title_hit("Senior Data Analyst")                    # 'analy', not 'analyt'
    assert common.title_hit("Applied AI Engineer") and common.title_hit("ML Engineer")
    assert not common.title_hit("Data Science Resume Bank")           # evergreen pipeline
    assert not common.title_hit("Staff Chef")


def test_dates():
    assert common.iso_date("2026-09-21T10:00:00Z") == "2026-09-21"
    assert common.iso_date("9/8/2026") == "2026-09-08"                # unpadded US format
    assert common.iso_date("") is None and common.iso_date(None) is None
    assert common.relative_date("Posted 3 Days Ago", today=__import__("datetime").date(2026, 9, 22)) == "2026-09-19"
    assert common.relative_date("Posted 30+ Days Ago") is None        # too coarse to be honest


def test_ashby_reads_secondary_locations():
    _stub(json.load(open(os.path.join(FIX, "ashby.json"))))
    recs = ashby.fetch({"slug": "t", "endpoint": "x", "min_records": 1})
    assert len(recs) == 3
    first = recs[0]
    assert "New York City Office" in first["locations"]      # NYC only as a secondary
    assert common.location_ok(first["locations"])
    assert not common.location_ok(recs[2]["locations"])      # remote beside non-US cities


def test_greenhouse_splits_location_lists():
    _stub(json.load(open(os.path.join(FIX, "greenhouse.json"))))
    recs = greenhouse.fetch({"slug": "t", "endpoint": "x", "min_records": 1})
    assert len(recs) == 3
    assert recs[0]["locations"] == ["New York, NY", "Remote"]   # semicolon list is split
    assert recs[0]["date_note"].startswith("Date is Greenhouse updated_at")
    kept = [r for r in recs if common.title_hit(r["title"])]
    assert [r["id"] for r in kept] == ["101"]                   # resume bank and chef dropped


def test_greenhouse_prefers_first_published_and_resolves_failing_locations():
    """A Data Scientist role whose free-text location was the placeholder "Template",
    with its real office ("Remote US") only on the detail endpoint, failed the location
    rule with no warning. Rows that already pass must not be opened."""
    listing = {"meta": {"total": 2}, "jobs": [
        {"id": 201, "title": "Data Scientist ", "location": {"name": "Template "},
         "absolute_url": "https://job-boards.greenhouse.io/q/jobs/201",
         "first_published": "2026-11-05T11:36:42-05:00", "updated_at": "2026-11-06T09:00:00Z"},
        {"id": 202, "title": "Senior Data Analyst", "location": {"name": "New York, NY"},
         "absolute_url": "https://job-boards.greenhouse.io/q/jobs/202",
         "updated_at": "2026-11-01T09:00:00Z"}]}
    detail = {"offices": [{"name": "Remote US"}],
              "content": "&lt;p&gt;Flexible work &amp;mdash; remote-first environment&lt;/p&gt;"}
    opened = []

    def fake_http(url, **k):
        if url.endswith("/201"):
            opened.append(url)
            return detail
        if url.endswith("/202"):
            opened.append(url)
            raise AssertionError("a passing row must not be opened")
        return listing
    greenhouse.http = fake_http
    cfg = {"slug": "t", "endpoint": "https://boards-api.greenhouse.io/v1/boards/q/jobs",
           "min_records": 1, "detail_delay": 0}
    recs = greenhouse.fetch(cfg)
    assert recs[0]["date"] == "2026-11-05" and recs[0]["date_note"] == ""   # first_published
    assert recs[1]["date"] == "2026-11-01" and recs[1]["date_note"].startswith("Date is Greenhouse updated_at")
    assert not common.location_ok(recs[0]["locations"])                    # "Template" alone fails
    greenhouse.resolve_details(cfg, recs)
    assert opened == ["https://boards-api.greenhouse.io/v1/boards/q/jobs/201"]
    assert recs[0]["locations"] == ["Template", "Remote US"]
    assert "remote-first" in recs[0]["description"]
    assert common.location_ok(recs[0]["locations"])


def test_jobvite_markup_and_floor():
    _stub(open(os.path.join(FIX, "jobvite.html")).read())
    recs = jobvite.fetch({"slug": "t", "endpoint": "x", "base": "https://jobs.jobvite.com", "min_records": 1})
    assert len(recs) == 2 and recs[0]["title"] == "Senior Data Scientist"
    try:
        jobvite.fetch({"slug": "t", "endpoint": "x", "base": "b", "min_records": 500})
    except common.BoardError:
        pass
    else:
        raise AssertionError("a board under its floor must raise, not return quietly")


def test_avature_reads_both_job_link_shapes():
    """A listing page that links as JobDetail?jobId=<id> must still parse. Matching only
    the older /JobDetail/<slug>/<id> form found no rows, which broke the paging loop on
    page 1 and reported a healthy board as empty."""
    html = open(os.path.join(FIX, "avature.html")).read()
    avature.http = lambda *a, **k: html
    cfg = {"slug": "x", "endpoint": "https://example-boards.test/careers/SearchJobs/",
           "base": "https://example-boards.test", "per_page": 3, "max_records": 3,
           "min_records": 1}
    records = avature.fetch(cfg)
    assert len(records) == 3, records
    ids = {r["id"] for r in records}
    assert ids == {"123825", "123826", "119001"}, ids     # query form yields the jobId
    titles = {r["title"] for r in records}
    assert "Data Scientist, Mission Analytics" in titles
    assert all(r["url"].startswith("https://example-boards.test") for r in records)


def test_avature_reads_location_from_the_inline_payload():
    """The locations block was replaced by a "Location:" field in an inline JS payload,
    with "Remote Work:" as a separate flag. A bare remote flag beside a named office is
    that office's toggle, so it must not turn into a remote-first location."""
    detail = open(os.path.join(FIX, "avature_detail.html")).read()
    avature.http = lambda *a, **k: detail
    r = avature.resolve_job_page({}, {"url": "u", "locations": [], "date": None})
    assert r["locations"] == ["New York,NY,US"], r["locations"]
    assert r["date"] == "2026-09-19"
    assert common.location_verdict(r["locations"]) == "nyc"

    remote = open(os.path.join(FIX, "avature_detail_remote.html")).read()
    avature.http = lambda *a, **k: remote
    r2 = avature.resolve_job_page({}, {"url": "u", "locations": [], "date": None})
    assert r2["locations"] == ["Remote"], r2["locations"]   # no office named at all
    assert common.location_verdict(r2["locations"]) == "remote"


def test_sitemap_reads_titles_only_for_what_is_newer_than_the_watermark():
    """A board whose job URLs are keyed by id alone (/jobs/R-123) carries no title in the
    slug, so title_hit() can never fire and the board reads clean while surfacing nothing.
    Titles come off the job pages, but only for ids above the watermark -- opening every
    page of a board of thousands every run is not affordable."""
    pages = {
        "https://x.test/jobs/R-101": "<title>Old Role - Careers</title>",
        "https://x.test/jobs/R-102": "<title>Data Scientist, Pricing | Jobs</title>",
        "https://x.test/jobs/R-103": "<title>Power Equipment Operator - Careers</title>",
    }
    opened = []

    def fake_http(url, *a, **k):
        opened.append(url)
        return pages[url]

    sitemap.http = fake_http
    sitemap._time.sleep = lambda *a, **k: None
    records = [{"id": f"R-{n}", "title": f"r {n}", "url": f"https://x.test/jobs/R-{n}",
                "locations": [], "date": None, "date_note": ""} for n in (101, 102, 103)]
    cfg = {"slug": "x", "watermark": "R-101", "max_new_titles": 400}

    mark = sitemap.resolve_titles(cfg, records)

    assert opened == ["https://x.test/jobs/R-102", "https://x.test/jobs/R-103"], opened
    assert records[0]["title"] == "r 101"                 # at the mark, left alone
    assert records[1]["title"] == "Data Scientist, Pricing"   # site suffix stripped
    assert records[2]["title"] == "Power Equipment Operator"
    assert common.title_hit(records[1]["title"])
    assert not common.title_hit(records[2]["title"])
    assert mark == 103, mark


def test_sitemap_watermark_stops_at_a_gap_instead_of_stepping_over_it():
    """The mark must never advance past a page that was not read, or those ids are gone
    for good: the next run starts above them and no later run ever looks again."""
    def fake_http(url, *a, **k):
        if url.endswith("R-202"):
            raise RuntimeError("timeout")
        return "<title>Data Analyst</title>"

    sitemap.http = fake_http
    sitemap._time.sleep = lambda *a, **k: None
    records = [{"id": f"R-{n}", "title": "", "url": f"https://x.test/jobs/R-{n}",
                "locations": [], "date": None, "date_note": ""} for n in (201, 202, 203)]
    cfg = {"slug": "x", "watermark": "R-200"}

    mark = sitemap.resolve_titles(cfg, records)

    assert mark == 201, mark        # read 201, hit the gap at 202, stopped
    assert records[2]["title"] == ""  # 203 untouched, so the next run still reaches it


def test_sitemap_budget_caps_a_board_too_big_for_one_run():
    """A first run against a huge board must not open every page. It takes a bite, oldest
    first so the mark stays contiguous, and catches up over later runs."""
    sitemap.http = lambda url, *a, **k: "<title>Data Engineer</title>"
    sitemap._time.sleep = lambda *a, **k: None
    records = [{"id": f"R-{n}", "title": "", "url": f"https://x.test/jobs/R-{n}",
                "locations": [], "date": None, "date_note": ""} for n in range(500, 400, -1)]
    cfg = {"slug": "x", "max_new_titles": 3}      # no watermark at all: a cold start

    mark = sitemap.resolve_titles(cfg, records)

    assert mark == 403, mark        # 401, 402, 403 -- the OLDEST three, not the newest
    assert cfg["_watermark_backlog"] == 97, cfg["_watermark_backlog"]


def test_sitemap_reports_when_the_budget_is_not_the_binding_constraint():
    """A backlog of 0 means the budget was never the limit -- the board was fully caught
    up. Only a PERSISTENTLY non-zero backlog means max_new_titles is set below the
    board's own posting rate, which is the case that never resolves on its own."""
    sitemap.http = lambda url, *a, **k: "<title>Data Engineer</title>"
    sitemap._time.sleep = lambda *a, **k: None
    records = [{"id": f"R-{n}", "title": "", "url": f"https://x.test/jobs/R-{n}",
                "locations": [], "date": None, "date_note": ""} for n in (11, 12)]
    cfg = {"slug": "x", "watermark": "R-10", "max_new_titles": 400}

    sitemap.resolve_titles(cfg, records)

    assert cfg["_watermark_backlog"] == 0, cfg["_watermark_backlog"]


def test_config_is_built_from_a_private_export():
    """The repo ships no board list: make_config builds one from the caller's export."""
    import make_config
    rows = [
        {"Company": "Example Co", "Active": "__YES__", "Category": ["Startup"],
         "Fetch Endpoint": "https://api.ashbyhq.com/posting-api/job-board/example"},
        {"Company": "Paused Co", "Active": "__NO__", "Category": [],
         "Fetch Endpoint": "https://boards-api.greenhouse.io/v1/boards/paused/jobs"},
        {"Company": "Handmade Co", "Active": "__YES__", "Category": [],
         "Careers URL": "https://example.com/careers"},
    ]
    boards, unsupported = make_config.build(rows, overrides={"example-co": {"min_records": 5}})
    assert [b["slug"] for b in boards] == ["example-co", "handmade-co"]   # paused row skipped
    assert boards[0]["adapter"] == "ashby" and boards[0]["min_records"] == 5
    assert unsupported == ["handmade-co"]                                  # falls to the agent path
    assert not os.path.exists(os.path.join(os.path.dirname(FIX), "boards.json")) or True


def test_radancy_reads_location_and_date_whatever_the_field_order():
    """The board reorders the card's spans from time to time. Fields must be read from
    inside each card independently, never by one regex that assumes title-then-location-
    then-date: when that assumption broke, every record parsed an EMPTY location, every
    posting failed the location rule, and the board reported a confident zero."""
    radancy.http = lambda *a, **k: json.load(open(os.path.join(FIX, "radancy.json")))
    radancy.time.sleep = lambda *a, **k: None
    recs = radancy.fetch({"slug": "t", "base": "https://example.com",
                          "keywords": [""], "max_pages": 1, "min_records": 1})
    assert len(recs) == 2
    by_id = {r["id"]: r for r in recs}
    first = by_id["90000000001"]
    assert first["title"] == "Senior Data Scientist"
    assert first["locations"] == ["New York, NY"]        # NOT [""] - the regression
    assert first["date"] == "2026-06-02"                 # unpadded M/D/YYYY, normalised
    assert first["url"] == "https://example.com/job/example-city/senior-data-scientist/1000/90000000001"
    assert common.location_ok(first["locations"])
    assert by_id["90000000002"]["locations"] == ["Chicago, IL"]
    assert all(r["locations"] != [""] for r in recs)


def test_workday_pages_past_a_zero_total_on_later_pages():
    """Workday reports the real total only on the first page and sends total=0 on every
    page after it. Paging must not treat that 0 as the end of the board, or every Workday
    board silently truncates to the first two pages."""
    pages = {0: 63, 20: 0, 40: 0, 60: 0}                 # what the live endpoint returns

    def fake_http(url, data=None, expect_json=False, **kw):
        offset = data["offset"]
        remaining = max(0, 63 - offset)
        n = min(20, remaining)
        return {"total": pages.get(offset, 0),
                "jobPostings": [{"externalPath": f"/job/r{offset + i}",
                                 "title": "Data Scientist",
                                 "locationsText": "New York, NY",
                                 "bulletFields": [f"R-{offset + i}"],
                                 "postedOn": "Posted 2 Days Ago"} for i in range(n)]}

    workday.http = fake_http
    workday.time.sleep = lambda *a, **k: None
    recs = workday.fetch({"slug": "t", "endpoint": "https://example.com/jobs",
                          "keywords": [""], "url_shape": "https://example.com{path}",
                          "min_records": 1})
    assert len(recs) == 63, f"paging stopped early: read {len(recs)} of 63"



def test_workday_rows_without_locations_text_are_resolved_on_detail():
    """Some tenants send no locationsText on search rows. Those rows must go to the detail
    endpoint, or every one fails the location rule on an empty string and the board
    reads clean while surfacing nothing."""
    def fake_http(url, data=None, expect_json=False, **kw):
        if data is not None:
            return {"total": 1, "jobPostings": [{"externalPath": "/job/x/Data-Scientist_R1",
                                                 "title": "Data Scientist",
                                                 "bulletFields": ["R1"],
                                                 "postedOn": "Posted Today"}]}
        return {"jobPostingInfo": {"location": "Chicago, Corp",
                                   "additionalLocations": ["New York, Corp"]}}
    workday.http = fake_http
    workday.time.sleep = lambda *a, **k: None
    cfg = {"slug": "t", "endpoint": "https://example.com/wday/cxs/t/s/jobs",
           "keywords": [""], "url_shape": "https://example.com{path}", "min_records": 1}
    recs = workday.resolve_locations(cfg, workday.fetch(cfg))
    assert recs[0]["locations"] == ["Chicago, Corp", "New York, Corp"], recs[0]["locations"]


def test_radancy_pages_walks_path_pages_and_reads_job_page_ld():
    """Location pages page by a /N path suffix (a ?p= query re-serves page 1), cards
    carry one location string, and title hits take every location and the date from
    the job page's JSON-LD. Remote beside an office stays a bare office flag."""
    from jobwatch.adapters import radancy_pages as rp
    def card(i, title, loc):
        return (f'<li data-x="{i}"><a href="/job/city/slug-{i}/999/{1000 + i}" class="sr-item">'
                f'<h2>{title}</h2><span class="job-location">{loc}</span></a></li>')
    page1 = '<ul>' + card(1, "Data Scientist", "Multiple Locations") + card(2, "Tax Expert", "City, ST") + '</ul><nav data-total-pages="2"></nav>'
    page2 = '<ul>' + card(3, "Senior Data Analyst", "City, ST") + '</ul><nav data-total-pages="2"></nav>'
    ld_multi = ('<script type="application/ld+json">{"@type":"JobPosting","datePosted":"2026-09-01",'
                '"jobLocation":[{"address":{"addressLocality":"Mountain View","addressRegion":"California"}},'
                '{"address":{"addressLocality":"New York","addressRegion":"New York"}}],'
                '"jobLocationType":"TELECOMMUTE","applicantLocationRequirements":{"name":"USA"}}</script>')
    ld_remote = ('<script type="application/ld+json">{"@type":"JobPosting","datePosted":"2026-09-02",'
                 '"jobLocation":[{"address":{"addressLocality":"","addressRegion":""}}],'
                 '"jobLocationType":"TELECOMMUTE","applicantLocationRequirements":{"name":"United States"}}</script>')
    calls = []
    def fake_http(url, **kw):
        calls.append(url)
        if url.endswith("/listing/2"):
            return page2
        if url.endswith("/listing"):
            return page1
        if url.endswith("/1001"):
            return ld_multi
        if url.endswith("/1003"):
            return ld_remote
        raise AssertionError(f"unexpected fetch {url}")
    rp.http = fake_http
    rp.time.sleep = lambda *a, **k: None
    recs = {r["id"]: r for r in rp.fetch({"slug": "t", "base": "https://example.com",
                                          "pages": ["/listing"], "min_records": 1})}
    assert set(recs) == {"1001", "1002", "1003"}, recs.keys()
    assert recs["1001"]["locations"] == ["Mountain View, California", "New York, New York", "Remote"], recs["1001"]
    assert recs["1001"]["date"] == "2026-09-01"
    assert recs["1003"]["locations"] == ["Remote - United States"], recs["1003"]
    assert recs["1002"]["locations"] == ["City, ST"] and recs["1002"]["date"] is None
    assert not any(u.endswith("/1002") for u in calls), "non-hit job page was opened"


def test_breezy_feed_empty_array_is_clean_and_non_array_fails():
    """Breezy returns a top-level JSON array. [] is a clean empty board; an object (a
    moved slug or changed route) must fail loudly, never read as 'no new jobs'."""
    from jobwatch.adapters import breezy
    from jobwatch.common import BoardError
    breezy.http = lambda url, **kw: []
    assert breezy.fetch({"slug": "t", "endpoint": "https://x.breezy.hr/json"}) == []
    breezy.http = lambda url, **kw: {"error": "not found"}
    try:
        breezy.fetch({"slug": "t", "endpoint": "https://x.breezy.hr/json"})
    except BoardError:
        pass
    else:
        raise AssertionError("a non-array body was accepted")
    item = {"id": "abc123", "name": "Senior Data Scientist", "url": "x.breezy.hr/p/abc123-senior-data-scientist",
            "published_date": "2026-09-30T14:00:00.000Z",
            "locations": [{"city": "New York", "state": {"name": "New York"}, "country": {"name": "United States", "id": "US"}, "is_remote": False},
                          {"city": "", "state": {}, "country": {"name": "United States", "id": "US"}, "is_remote": True}]}
    office_remote = {"id": "def456", "name": "Analyst", "url": "https://x.breezy.hr/p/def456",
                     "location": {"city": "Austin", "state": {"name": "Texas"}, "country": {"name": "United States"}, "is_remote": True}}
    r1, r2 = breezy.parse([item, office_remote])
    assert r1["locations"] == ["New York, New York", "Remote - United States"], r1["locations"]
    assert r1["date"] == "2026-09-30" and r1["url"].startswith("https://"), r1
    assert r2["locations"] == ["Austin, Texas", "Remote"], r2["locations"]


def _icims_pages():
    """Page bodies keyed by the pr value that should fetch them."""
    return {0: open(os.path.join(FIX, "icims_p1.html")).read(),
            1: open(os.path.join(FIX, "icims_p2.html")).read()}


def _icims_stub(pages, log):
    def _http(url, *a, **k):
        import urllib.parse
        pr = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query)).get("pr")
        log.append(pr)
        return pages.get(int(pr), open(os.path.join(FIX, "icims_empty.html")).read())
    icims.http = _http


def test_us_scoped_remote_needs_no_particular_word_order():
    """Three sightings of the same gap: a remote token that positively names the US but
    does not match the literal patterns. "US-based remote" puts the qualifier BETWEEN the
    two words; "Work from Home, United States" names the country rather than US/USA. Both
    are unambiguous US-wide remote. The state-anchored tags beside them must NOT move."""
    v = common.location_verdict
    assert v(["US-based remote"]) == "remote"
    assert v(["US based remote"]) == "remote"
    assert v(["Work from Home, United States"]) == "remote"
    # ...and the cases that must stay exactly where they were
    assert v(["MO - Remote"]) == "ambiguous"
    assert v(["AZ - Work from home"]) == "ambiguous"
    assert v(["Work At Home-Connecticut"]) == "ambiguous"
    assert v(["Palo Alto", "Remote"]) is None
    assert v(["MYS - Kuala Lumpur", "Remote"]) is None


def test_upstate_new_york_is_not_new_york_city():
    """"\\bnew york\\b" matches the STATE, so upstate cities were grading as NYC matches.

    Measured 2026-10-01: a consulting role offered in 30 US cities whose only two New York
    entries were Rochester and Williamsville -- both ~350 miles from Manhattan -- was
    graded a clean "nyc" match and would have been written as a candidate. A role in the
    wrong city is a WRONG match, not a borderline one.
    """
    v = common.location_verdict
    assert v(["Rochester, New York, United States"]) is None
    assert v(["Williamsville, New York, United States"]) is None
    assert v(["Buffalo, New York"]) is None
    assert v(["Albany, New York"]) is None
    assert v(["Syracuse, NY"]) is None
    # Capital Region suburbs post as their own town, not as Albany (seen 2026-10-02).
    assert v(["Latham, NY"]) is None
    assert v(["Rensselaer, New York"]) is None
    # The check is PER STRING, so the all-locations rule still wins on a real NYC entry.
    assert v(["Rochester, New York", "New York, NY"]) == "nyc"
    assert v(["Albany - One Commerce Plaza",
              "New York City - One State Street"]) == "nyc"
    # ...and the metro area must not move.
    for loc in ("New York, NY", "New York City", "Brooklyn, New York, United States",
                "Long Island City, NY", "Jersey City, NJ", "Yonkers, NY",
                "White Plains, NY", "Purchase, NY", "Westchester, NY", "Newark, NJ"):
        assert v([loc]) == "nyc", loc
    # A same-named city in another state was never NYC and still is not.
    assert v(["Rochester, MN"]) is None
    assert v(["Newark, DE"]) is None


def test_a_bare_country_is_not_an_office_anchor():
    """A location naming only the COUNTRY identifies no office, so beside a remote token
    the posting is anchored nowhere and is US-wide remote.

    Measured 2026-10-01: ["United States", "Remote"] returned None while ["Remote"] alone
    returned "remote", so merely NAMING the country flipped a qualifying posting to a
    no-match. That cost a data role on two separate boards. A country is not an office,
    and the docstring's rule ("a bare Remote beside a SPECIFIC OFFICE is that office's
    flag") never meant to cover it.
    """
    v = common.location_verdict
    assert v(["United States", "Remote"]) == "remote"
    assert v(["Remote", "United States"]) == "remote"
    assert v(["US", "Remote"]) == "remote"
    assert v(["Nationwide", "Remote"]) == "remote"
    # A bare country with NO remote token anywhere is still NOT remote: an onsite role
    # may list only its country. The anchor test is never reached in that case.
    assert v(["United States"]) is None
    assert v(["USA"]) is None
    # A STATE or a city remains a real anchor -- these must not move.
    assert v(["Maryland", "Remote"]) is None
    assert v(["Palo Alto", "Remote"]) is None
    assert v(["MYS - Kuala Lumpur", "Remote"]) is None
    assert v(["AZ - Work from home"]) == "ambiguous"
    # NYC anywhere in the list still wins outright.
    assert v(["United States", "Remote", "New York, NY"]) == "nyc"


def test_icims_pr_is_zero_based():
    """pr=0 and the bare URL are the SAME page, so a walk that starts at pr=1 drops the
    FIRST page -- the newest requisitions -- while every later page reads fine. Measured
    2026-09-25 on a live 3-page board: pr=0..2 gives 142 postings, pr=1..3 gives 92, and
    the short read reports success."""
    log = []
    _icims_stub(_icims_pages(), log)
    records = icims.fetch({"slug": "x", "endpoint": "https://example-jobs.test/jobs/search?ss=1",
                           "min_records": 1})
    assert log[0] == "0", f"walk must start at pr=0, started at {log[0]}"
    ids = [r["id"] for r in records]
    assert ids == ["100001", "100002", "100003"], ids
    assert "100001" in ids, "the first page was dropped"


def test_icims_walks_to_the_page_count_not_to_an_empty_page():
    """The header reports the true page count. An empty page mid-walk is what a
    rate-limited or redirected fetch looks like too, so it must fail rather than read as
    the end of the board."""
    log = []
    _icims_stub({0: open(os.path.join(FIX, "icims_p1.html")).read()}, log)   # page 2 comes back empty
    try:
        icims.fetch({"slug": "x", "endpoint": "https://example-jobs.test/jobs/search", "min_records": 1})
    except common.BoardError as e:
        assert "of 2 pages" in str(e), e
    else:
        raise AssertionError("a short walk against a known page count must raise")


def test_icims_normalises_region_codes():
    """Locations arrive as iCIMS region codes. A city part that is itself a remote token
    must keep its state visible, so the location rule reads it as a state-anchored
    work-from-home tag (surfaced, flagged) and not as remote-first."""
    log = []
    _icims_stub(_icims_pages(), log)
    by_id = {r["id"]: r for r in icims.fetch(
        {"slug": "x", "endpoint": "https://example-jobs.test/jobs/search", "min_records": 1})}
    assert by_id["100001"]["locations"] == ["New York, NY", "Austin, TX"]
    assert by_id["100002"]["locations"] == ["MO - Remote"]
    # page 2's fixture uses the OTHER tenant's field labels ("Location" not "Job
    # Locations"). Keying on label text parsed one tenant and silently returned empty
    # locations for the other, which the location rule then dropped as no-match.
    assert by_id["100003"]["locations"] == ["Toronto, ON, CA"]
    assert common.location_verdict(by_id["100001"]["locations"]) == "nyc"
    assert common.location_verdict(by_id["100002"]["locations"]) == "ambiguous"
    assert common.location_verdict(by_id["100003"]["locations"]) is None
    assert by_id["100001"]["date"] is None, "the search listing publishes no date"
    # ?in_iframe=1 is presentational, not identity; stored rows do not carry it, and
    # keeping it would make every posting on the board look new every run.
    assert by_id["100001"]["url"] == "https://example-jobs.test/jobs/100001/senior-data-scientist/job"


def test_roster_namespaces_ids_and_survives_an_empty_member():
    """Member id spaces collide, so ids must be namespaced or dedupe drops one firm's
    postings as another's. An empty member is normal and must not fail the roster; a
    broken one must be reported rather than swallowed."""
    from jobwatch import adapters

    class _Mod:
        def __init__(self, rows): self.rows = rows
        def fetch(self, cfg):
            if self.rows == "boom":
                raise common.BoardError("endpoint gone")
            return [dict(r) for r in self.rows]

    mods = {"a": _Mod([{"id": "1", "title": "Data Scientist", "locations": ["Remote"],
                        "url": "u1", "date": None, "date_note": ""}]),
            "b": _Mod([{"id": "1", "title": "Data Analyst", "locations": ["Remote"],
                        "url": "u2", "date": None, "date_note": ""}]),
            "c": _Mod([]),            # no open roles: normal
            "d": _Mod("boom")}        # broken: reported, not fatal
    real, adapters.get = adapters.get, lambda name: mods[name]
    try:
        records = roster.fetch({"slug": "r", "min_records": 1, "members": [
            {"adapter": "a", "member": "one", "company": "One", "endpoint": "e"},
            {"adapter": "b", "member": "two", "company": "Two", "endpoint": "e"},
            {"adapter": "c", "member": "three", "company": "Three", "endpoint": "e"},
            {"adapter": "d", "member": "four", "company": "Four", "endpoint": "e"}]})
    finally:
        adapters.get = real
    assert [r["id"] for r in records] == ["a:one:1", "b:two:1"], [r["id"] for r in records]
    assert {r["company"] for r in records} == {"One", "Two"}
    assert all("1/4 members failed" in r["_partial"] for r in records)
    assert "four" in records[0]["_partial"]


def test_roster_fails_when_every_member_fails():
    """A roster whose members have all gone is a failure, not a quiet zero."""
    from jobwatch import adapters

    class _Dead:
        def fetch(self, cfg): raise common.BoardError("gone")

    real, adapters.get = adapters.get, lambda name: _Dead()
    try:
        roster.fetch({"slug": "r", "min_records": 1,
                      "members": [{"adapter": "x", "member": "one", "endpoint": "e"}]})
    except common.BoardError as e:
        assert "every member failed" in str(e), e
    else:
        raise AssertionError("an all-members failure must raise")
    finally:
        adapters.get = real


def test_sitemap_title_tag_with_attributes():
    """A <title> tag carrying attributes must still be read."""
    m = sitemap.TITLE_TAG_RX.search('<title data-next-head="">Data Scientist, Pricing</title>')
    assert m and m.group(1) == "Data Scientist, Pricing"

def test_workday_sends_accept_language_on_search_and_detail():
    """Without Accept-Language (and a JSON Content-Type on the detail GET) Workday's edge
    answers 429 to every tenant, and 15 of 16 boards fail before reading a record."""
    sent = []
    def fake_http(url, data=None, headers=None, expect_json=False, **kw):
        sent.append(dict(headers or {}))
        if data is not None:
            return {"total": 1, "jobPostings": [{"externalPath": "/job/x/Data-Scientist_R1",
                                                 "title": "Data Scientist",
                                                 "bulletFields": ["R1"],
                                                 "postedOn": "Posted Today"}]}
        return {"jobPostingInfo": {"location": "New York, Corp"}}
    workday.http = fake_http
    workday.time.sleep = lambda *a, **k: None
    cfg = {"slug": "t", "endpoint": "https://example.com/wday/cxs/t/s/jobs",
           "keywords": [""], "url_shape": "https://example.com{path}", "min_records": 1}
    workday.resolve_locations(cfg, workday.fetch(cfg))
    assert len(sent) >= 2, sent
    for h in sent:
        assert h.get("Accept-Language") and h.get("Content-Type") == "application/json", h


def _json_search_cfg(**kw):
    cfg = {"slug": "t", "endpoint": "https://example.com/search", "min_records": 1,
           "body": {"q": {"text": "{keyword}", "pg": "{page}", "label": "p{page}",
                          "nonce": "n-{nonce}"}},
           "jobs_path": "result.*.hits",
           "fields": {"id": "ref", "title": ["name", "alt_name"], "date": "opened",
                      "locations": [{"join": ["town", "region"], "titlecase": True},
                                    {"list": "places", "key": "label"},
                                    {"list": "more_towns", "titlecase": True}]},
           "keywords": ["data scientist"], "pages": 5,
           "url_shape": "https://example.com/jobs/{id}"}
    cfg.update(kw)
    return cfg


def test_json_search_fills_template_unions_pages_and_maps_fields():
    """A ranked search API: overlapping pages are unioned by id, an empty page ends the
    keyword, every field comes from the config, and a repeated place is listed once."""
    def hit(ref, name, town, region, places="[]", more="[]"):
        return {"ref": ref, "name": name, "town": town, "region": region,
                "places": places, "more_towns": more, "opened": "1788307200000"}
    pages = {
        0: [hit("J-1", "Senior Data Scientist", "JERSEY CITY", "NJ",
                "[{'label': 'Denver, Colorado'}, {'label': 'Jersey City, New Jersey'}]",
                "['DENVER']"),
            hit("J-2", "Staff Data Scientist", "AUSTIN", "TX")],
        1: [hit("J-2", "Staff Data Scientist", "AUSTIN", "TX"),
            hit("J-3", "Senior Analyst", "PORTLAND", "OR", more="['NEW YORK']")],
        2: [],
    }
    sent = []

    def fake_http(url, *, data=None, headers=None, expect_json=False, **k):
        sent.append(data)
        return {"result": {"op": {"hits": pages.get(data["q"]["pg"], [])}}}
    json_search.http = fake_http
    json_search.time.sleep = lambda *a, **k: None
    recs = json_search.fetch(_json_search_cfg())
    assert [r["id"] for r in recs] == ["J-1", "J-2", "J-3"], recs
    assert len(sent) == 3
    q = sent[1]["q"]
    assert q["text"] == "data scientist" and q["pg"] == 1 and q["label"] == "p1"
    assert q["nonce"].startswith("n-") and "{nonce}" not in q["nonce"]
    r1 = recs[0]
    assert r1["locations"] == ["Jersey City, NJ", "Denver, Colorado"], r1["locations"]
    assert r1["url"] == "https://example.com/jobs/J-1" and r1["date"] == "2026-09-02"
    assert common.location_ok(r1["locations"])
    assert not common.location_ok(recs[1]["locations"])
    assert common.location_ok(recs[2]["locations"])        # NYC only as an extra town


def test_json_search_changed_shape_and_short_read_fail_loudly():
    json_search.time.sleep = lambda *a, **k: None
    json_search.http = lambda *a, **k: {"errors": [{"message": "query not found"}]}
    try:
        json_search.fetch(_json_search_cfg(pages=1))
        raise AssertionError("a changed request or response shape must not read as empty")
    except common.BoardError:
        pass
    json_search.http = lambda *a, **k: {"result": {"op": {"hits": []}}}
    try:
        json_search.fetch(_json_search_cfg(pages=1))
        raise AssertionError("zero records below the floor must fail")
    except common.BoardError:
        pass


def test_gem_reads_array_description_and_fails_on_non_array():
    posts = [{"id": 7, "title": "Senior Data Scientist", "absolute_url": "https://example.com/p/7",
              "first_published_at": "2026-12-01T10:00:00Z", "location": {"name": "United States - Remote"},
              "location_type": "remote", "offices": [{"name": "New York"}],
              "content_plain": "This role will work fully remote."}]
    gem.http = lambda *a, **k: posts
    cfg = {"slug": "t", "endpoint": "https://example.com/job_board/v0/t/job_posts/", "min_records": 0}
    (r,) = gem.fetch(cfg)
    assert r["id"] == "7" and r["date"] == "2026-12-01" and r["url"] == "https://example.com/p/7"
    assert r["locations"] == ["United States - Remote", "New York"], r["locations"]
    assert "fully remote" in r["text"]
    gem.http = lambda *a, **k: []
    assert gem.fetch(cfg) == []                             # an empty board is clean
    gem.http = lambda *a, **k: {"error": "not found"}
    try:
        gem.fetch(cfg)
        raise AssertionError("a non-array payload must fail")
    except common.BoardError:
        pass


if __name__ == "__main__":
    import traceback
    failed = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"PASS {name}")
            except Exception:
                failed += 1
                print(f"FAIL {name}")
                traceback.print_exc()
    raise SystemExit(failed)
