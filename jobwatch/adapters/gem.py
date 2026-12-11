"""Gem job-board API: GET <endpoint> returns a top-level JSON array, one item per post.

Each post carries id, title, absolute_url, first_published_at, location{name},
location_type, offices[] and content_plain. The description is passed on as `text` so
classify() can read remote-work statements that the location fields do not carry.
An empty array is a normal state for a small board; a non-array is a broken read.
"""
from ..common import BoardError, assert_records, http, iso_date


def fetch(cfg):
    data = http(cfg["endpoint"], expect_json=True)
    if not isinstance(data, list):
        raise BoardError(f"PARSE-FAIL {cfg['endpoint']}: expected a JSON array, got "
                         f"{type(data).__name__}")
    assert_records(cfg["slug"], data, minimum=cfg.get("min_records", 0))
    out = []
    for p in data:
        locs = []
        name = ((p.get("location") or {}).get("name") or "").strip()
        if name:
            locs.append(name)
        for o in p.get("offices") or []:
            for key in ("name", "location"):
                v = o.get(key) if isinstance(o, dict) else None
                if isinstance(v, dict):
                    v = v.get("name")
                if v and v not in locs:
                    locs.append(v)
        if (p.get("location_type") or "").lower() == "remote" and not any(
                "remote" in l.lower() for l in locs):
            locs.append("Remote")
        out.append({
            "id": str(p.get("id", "")),
            "title": p.get("title", ""),
            "locations": locs,
            "url": p.get("absolute_url", ""),
            "date": iso_date(p.get("first_published_at")),
            "date_note": "",
            "text": p.get("content_plain") or "",
        })
    return out
