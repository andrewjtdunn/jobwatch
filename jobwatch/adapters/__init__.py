"""Platform adapters. Each exposes fetch(cfg) -> list[record].

record = {"id", "title", "locations": [str], "url", "date": "YYYY-MM-DD"|None, "date_note"}
Most boards are a config row in boards.json, not code. Add code only for a real oddity.
"""
from . import (ashby, greenhouse, workable, lever, oracle, workday, avature,  # noqa: F401
               radancy, radancy_pages, breezy, jobvite, sitemap, socrata, icims, roster,
               json_search, gem)

REGISTRY = {
    "ashby": ashby,
    "greenhouse": greenhouse,
    "workable": workable,
    "lever": lever,
    "oracle": oracle,
    "workday": workday,
    "avature": avature,
    "radancy": radancy,
    "radancy_pages": radancy_pages,
    "breezy": breezy,
    "jobvite": jobvite,
    "sitemap": sitemap,
    "socrata": socrata,
    "icims": icims,
    "roster": roster,
    "json_search": json_search,
    "gem": gem,
}


def get(name):
    if name not in REGISTRY:
        raise KeyError(f"unknown adapter {name!r}; have {sorted(REGISTRY)}")
    return REGISTRY[name]
