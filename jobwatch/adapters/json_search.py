"""Generic paged JSON search: POST a request template, read jobs from a configured path.

For boards whose only job listing is a search API with no stable public schema. The
adapter knows nothing about any one site: the request body, where the jobs sit in the
response, and which field means what all come from the board's private params entry.

Params (all private, per board):

  endpoint        URL to POST to.
  headers         extra request headers (dict).
  body            request template. Any string value containing {keyword}, {page} or
                  {nonce} is filled in; a value that is exactly "{page}" becomes an int.
  jobs_path       dotted path to the jobs list in the response. "*" matches every key
                  of a dict or every item of a list; the first list found is used.
  fields          {"id": path, "title": path|[paths], "date": path,
                   "locations": [rule, ...]} where each path is a dotted path inside one
                  job and each location rule is one of
                    {"join": [path, path], "titlecase": bool}  -> "City, ST"
                    {"list": path, "key": name}                -> each item[name]
                    {"list": path, "titlecase": bool}          -> each item
  keywords        search terms, run in turn.
  pages           pages read per keyword (default 10). Search APIs that RANK rather
                  than filter return the whole board for any query, so depth is fixed
                  rather than "until empty" -- an empty page still ends a keyword early.
  page_delay      seconds between requests (default 2).
  url_shape       posting URL, "{id}" filled in.

Results are unioned by id: ranked pages often overlap. Location is judged downstream by
the normal all-locations rule, never by any location filter the search itself applies.
Fields that arrive as Python-repr strings ("['A', 'B']") are parsed with literal_eval.
"""
import ast
import time

from ..common import BoardError, assert_records, http, iso_date


def fill(template, keyword, page, nonce):
    if isinstance(template, dict):
        return {k: fill(v, keyword, page, nonce) for k, v in template.items()}
    if isinstance(template, list):
        return [fill(v, keyword, page, nonce) for v in template]
    if isinstance(template, str):
        if template == "{page}":
            return page
        return (template.replace("{keyword}", keyword).replace("{page}", str(page))
                .replace("{nonce}", nonce))
    return template


def walk(obj, path):
    """All values at a dotted path; "*" fans out over dict values / list items."""
    nodes = [obj]
    for part in [p for p in (path or "").split(".") if p]:
        nxt = []
        for n in nodes:
            if part == "*":
                if isinstance(n, dict):
                    nxt.extend(n.values())
                elif isinstance(n, list):
                    nxt.extend(n)
            elif isinstance(n, dict) and part in n:
                nxt.append(n[part])
        nodes = nxt
    return nodes


def get(obj, path):
    vals = walk(obj, path)
    return vals[0] if vals else None


def as_list(value):
    if isinstance(value, list):
        return value
    if isinstance(value, str) and value.strip().startswith("["):
        try:
            out = ast.literal_eval(value)
        except (ValueError, SyntaxError):
            return []
        return out if isinstance(out, list) else []
    return []


def _tc(s, on):
    s = str(s or "").strip()
    return " ".join(w.capitalize() for w in s.split()) if on else s


def locations(job, rules):
    out = []
    for rule in rules or []:
        tc = rule.get("titlecase", False)
        if "join" in rule:
            parts = [_tc(get(job, p), tc) if i == 0 else str(get(job, p) or "").strip()
                     for i, p in enumerate(rule["join"])]
            parts = [p for p in parts if p and p != "None"]
            if parts:
                out.append(", ".join(parts))
        elif "list" in rule:
            for item in as_list(get(job, rule["list"])):
                v = item.get(rule["key"]) if (rule.get("key") and isinstance(item, dict)) else item
                if isinstance(v, str) and v.strip():
                    out.append(_tc(v, tc))
    # Drop repeats of a place already named: "Springfield, IL" then "Springfield,
    # Illinois", or a bare "Springfield" after either.
    seen, kept = set(), []
    for loc in out:
        city = loc.split(",")[0].strip().lower()
        if city in seen:
            continue
        seen.add(city)
        kept.append(loc)
    return kept


def _date(value):
    if value in (None, "", "None"):
        return None
    try:
        return iso_date(int(float(value)))
    except (TypeError, ValueError):
        return iso_date(value)


def _jobs(payload, path):
    for v in walk(payload, path):
        if isinstance(v, list):
            return v
    raise BoardError(f"PARSE-FAIL no jobs list at {path!r}: {str(payload)[:200]}")


def fetch(cfg):
    f = cfg["fields"]
    title_paths = f["title"] if isinstance(f["title"], list) else [f["title"]]
    pages = int(cfg.get("pages", 10))
    delay = float(cfg.get("page_delay", 2.0))
    headers = {"Content-Type": "application/json", "Accept": "*/*", **(cfg.get("headers") or {})}
    seen, out, n = set(), [], 0
    for kw in cfg.get("keywords") or [""]:
        for page in range(pages):
            n += 1
            body = fill(cfg["body"], kw, page, f"{int(time.time() * 1000)}-{n}")
            jobs = _jobs(http(cfg["endpoint"], data=body, headers=headers, expect_json=True),
                         cfg["jobs_path"])
            if not jobs:
                break
            for j in jobs:
                jid = str(get(j, f["id"]) or "").strip()
                if not jid or jid in seen:
                    continue
                seen.add(jid)
                out.append({
                    "id": jid,
                    "title": next((str(t) for t in (get(j, p) for p in title_paths) if t), ""),
                    "locations": locations(j, f.get("locations")),
                    "url": cfg["url_shape"].format(id=jid),
                    "date": _date(get(j, f["date"])) if f.get("date") else None,
                    "date_note": "",
                })
            time.sleep(delay)
    assert_records(cfg["slug"], out, minimum=cfg.get("min_records", 1))
    return out
