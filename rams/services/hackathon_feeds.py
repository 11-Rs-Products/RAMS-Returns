"""Open hackathons, competitions and internships, from the public listing feeds of Unstop and Devpost.

The feeds state the exact deadline and whether entry is open, which their web pages do not
do in a readable way. Both sites' robots.txt allow these addresses. Nothing about the
student is sent except the search words.
"""
from __future__ import annotations

import html
import json
import re
import time
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlencode, urlparse
from urllib.request import Request, urlopen

from rams.services import internships
from rams.timeutil import get_configured_timezone

UNSTOP = "https://unstop.com/api/public"
DEVPOST = "https://devpost.com/api/hackathons"
HEADERS = {"User-Agent": "RAMS-Opportunity-Discovery/1.0", "Accept": "application/json"}
# Words that describe every result, so searching for them only hides good ones.
FILLER = set("a an the and or for of in on to with me my i want find show some any new best open upcoming online virtual remote offline "
             "hackathon hackathons competition competitions contest contests challenge challenges event events student students "
             "college university beginner beginners friendly india indian global free near".split())
INTERNSHIP_FILLER = set("internship internships intern interns job jobs role roles position paid unpaid stipend work working from home wfh "
                        "part full time summer winter months month".split())
REMOTE_WORDS = {"online", "virtual", "remote", "wfh"}
# Unstop's search ignores places, so RAMS filters by city itself. Other spellings point to the feed's.
CITIES = {name: name for name in """ahmedabad bangalore bhopal bhubaneswar chandigarh chennai coimbatore dehradun delhi faridabad ghaziabad goa gurgaon
          guwahati hyderabad indore jaipur kanpur kochi kolkata lucknow ludhiana mohali mumbai mysore nagpur nashik noida patna pune raipur
          rajkot ranchi surat thane trivandrum udaipur vadodara vijayawada visakhapatnam""".split()}
CITIES.update(bengaluru="bangalore", gurugram="gurgaon", bombay="mumbai", madras="chennai", calcutta="kolkata", cochin="kochi", vizag="visakhapatnam", mysuru="mysore")
ALIASES = {"bangalore": "bengaluru", "gurgaon": "gurugram", "kochi": "cochin", "mysore": "mysuru"}
PER_SITE = 12


def _get(url: str, params: Optional[List] = None) -> Dict[str, Any]:
    with urlopen(Request(f"{url}?{urlencode(params)}" if params else url, headers=HEADERS), timeout=15) as response:
        return json.loads(response.read(5_000_000).decode("utf-8"))


def keywords(query: str, kind: str = "hackathon") -> List[str]:
    words = re.findall(r"[a-z0-9+#]+", query.lower())
    filler = FILLER | INTERNSHIP_FILLER if kind == internships.KIND else FILLER
    return list(dict.fromkeys(w for w in words if w not in filler and not (kind == internships.KIND and w in CITIES)))


def cities(query: str) -> List[str]:
    return list(dict.fromkeys(CITIES[w] for w in re.findall(r"[a-z]+", query.lower()) if w in CITIES))


def _plain(markup: Optional[str], limit: int = 1000) -> Optional[str]:
    text = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", markup or "")).split())
    return text[:limit] or None


def _day(moment: Optional[str], closing: bool = False) -> Optional[str]:
    """The local date. A deadline of 00:00 on the 27th means the 26th is the last day."""
    if not moment:
        return None
    try:
        local = datetime.fromisoformat(moment.replace("Z", "+00:00"))
    except ValueError:
        return None
    if local.tzinfo:
        local = local.astimezone(get_configured_timezone())
    if closing and local.hour == 0 and local.minute <= 1:
        local -= timedelta(days=1)
    return local.date().isoformat()


# ── Unstop ──────────────────────────────────────────────────────────────

def _from_unstop(row: Dict[str, Any], kind: str) -> Dict[str, Any]:
    entry = row.get("regnRequirements") or {}
    place = row.get("address_with_country_logo") or {}
    online = {"online": True, "offline": False}.get(row.get("region"))
    low, high = entry.get("min_team_size"), entry.get("max_team_size")
    fees = [p["amount"] for p in row.get("payment_services") or [] if p.get("amount")]
    prizes = [f"{(p.get('rank') or 'Prize').strip()}: {p.get('currencyCode') or ''} {p['cash']}" for p in row.get("prizes") or [] if p.get("cash")]
    who = [f["name"] for f in row.get("filters") or [] if f.get("type") == "eligible" and f.get("name")]
    is_open = row.get("status") == "LIVE" and entry.get("reg_status") != "FINISHED" and row.get("regn_open", 1) != 0
    return {
        "title": (row.get("title") or "").strip(), "description": _plain(row.get("details")), "opportunity_type": kind,
        "platform": "Unstop", "organizer": (row.get("organisation") or {}).get("name"),
        "source_url": row.get("seo_url") or (f"https://unstop.com/{row['public_url']}" if row.get("public_url") else None),
        "registration_deadline": _day(entry.get("end_regn_dt"), closing=True),
        "event_end_date": _day(row.get("end_date"), closing=True),
        "is_online": online, "format": {True: "online", False: "offline"}.get(online),
        "location": "Online" if online else ", ".join(filter(None, [place.get("city"), place.get("state")])) or None,
        "eligible_education_levels": ", ".join(who) or None,
        "required_skills": ", ".join(dict.fromkeys(s["skill_name"] for s in row.get("required_skills") or [] if s.get("skill_name"))) or None,
        "team_size_rules": (f"{low}" if low == high else f"{low} to {high}") if low and high else None,
        "participation_cost": f"INR {fees[0]}" if fees else None,
        "prize_information": "; ".join(prizes[:4]) or None,
        "status": "open" if is_open else "closed",
    }


def _from_unstop_internship(row: Dict[str, Any]) -> Dict[str, Any]:
    item = _from_unstop(row, internships.KIND)
    job = row.get("jobDetail") or {}
    details = internships.read_details(job, row.get("details") or "")
    towns = list(dict.fromkeys(place["city"] for place in row.get("locations") or [] if place.get("city")))
    mode = details["work_mode"]
    return {
        **item, **details,
        "event_end_date": None,  # the feed's end date is when applications close, not when the internship ends
        # The feed calls every internship "online", so only the job details are trusted.
        "is_online": None if mode is None else mode == "remote", "format": None, "team_size_rules": None,
        "location": "Online" if mode == "remote" else ", ".join(towns[:3]) + (f" and {len(towns) - 3} more" if len(towns) > 3 else "") or None,
        "place": None if mode == "remote" else ", ".join(towns),  # every city, for filtering; not saved
    }


def search_unstop(query: str, kind: str) -> List[Dict[str, Any]]:
    section = {"hackathon": "hackathons", internships.KIND: "internships"}.get(kind, "competitions")
    params = [("opportunity", section), ("page", 1), ("per_page", 50 if kind == internships.KIND else 20), ("oppstatus", "open")]
    if keywords(query, kind):  # Unstop fails on an empty search term
        params.append(("searchTerm", " ".join(keywords(query, kind))))
    rows = _get(f"{UNSTOP}/opportunity/search-result", params)["data"]["data"]
    if kind == internships.KIND and cities(query) and len(rows) == 50:  # only some are in that city, so look further
        for page in (2, 3):
            rows += _get(f"{UNSTOP}/opportunity/search-result", [("page", page) if name == "page" else (name, value) for name, value in params])["data"]["data"]
    return [_from_unstop_internship(row) if kind == internships.KIND else _from_unstop(row, kind) for row in rows]


def _lookup_unstop(url: str, kind: str) -> Optional[Dict[str, Any]]:
    number = re.search(r"-(\d+)/?$", urlparse(url).path)
    if not number:
        return None
    data = _get(f"{UNSTOP}/competition/{number.group(1)}")
    row = data.get("data", data)
    row = row.get("competition", row)
    if not row.get("title"):
        return None
    return _from_unstop_internship(row) if kind == internships.KIND else _from_unstop(row, kind)


# ── Devpost ─────────────────────────────────────────────────────────────

def _devpost_period(text: str) -> List[Optional[str]]:
    """'Dec 20 - 27, 2026', 'Dec 01, 2026 - Jan 25, 2027' or 'Feb 06, 2027' as two dates."""
    def parse(value: str) -> Optional[date]:
        for form in ("%b %d, %Y", "%B %d, %Y"):
            try:
                return datetime.strptime(value, form).date()
            except ValueError:
                pass
        return None
    first, _, last = (part.strip() for part in text.partition(" - "))
    last = last or first
    if re.fullmatch(r"\d{1,2}, \d{4}", last):
        last = f"{first.split()[0]} {last}"
    if not re.search(r"\d{4}$", first):
        first = f"{first}, {last[-4:]}"
    start, end = parse(first), parse(last)
    return [start.isoformat() if start else None, end.isoformat() if end else None]


def _from_devpost(row: Dict[str, Any], kind: str) -> Dict[str, Any]:
    start, end = _devpost_period(row.get("submission_period_dates") or "")
    place = (row.get("displayed_location") or {}).get("location")
    online = place == "Online" if place else None
    themes = ", ".join(t["name"] for t in row.get("themes") or [])
    return {
        "title": (row.get("title") or "").strip(), "opportunity_type": kind, "platform": "Devpost",
        "description": f"Themes: {themes}." if themes else None, "themes": themes or None,
        "organizer": row.get("organization_name"), "source_url": row.get("url"),
        # On Devpost you can join until submissions close.
        "registration_deadline": end, "submission_deadline": end, "event_start_date": start, "event_end_date": end,
        "is_online": online, "format": {True: "online", False: "offline"}.get(online), "location": place,
        "prize_information": _plain(row.get("prize_amount")),
        "eligibility_information": "Invitation only" if row.get("invite_only") else None,
        "status": "closed" if row.get("open_state") == "ended" else "open",
    }


def search_devpost(query: str, kind: str) -> List[Dict[str, Any]]:
    """Devpost needs every word to match, so a narrow search is widened one word at a time."""
    if kind != "hackathon":
        return []
    words = keywords(query)
    searches = [" ".join(words)] + (words[:3] if len(words) > 1 else [])
    found: Dict[str, Dict[str, Any]] = {}
    for text in searches:
        params = [("status[]", "open"), ("status[]", "upcoming")] + ([("search", text)] if text else [])
        if "online" in query.lower().split():
            params.append(("challenge_type[]", "online"))
        for row in _get(DEVPOST, params)["hackathons"]:
            if not row.get("invite_only"):
                found.setdefault(row["url"], _from_devpost(row, kind))
        if len(found) >= 6:
            break
    return list(found.values())


def _lookup_devpost(url: str, title: str, kind: str) -> Optional[Dict[str, Any]]:
    name = re.split(r"\s+[-·|]\s+Devpost|:\s", title)[0].strip()
    host = urlparse(url).hostname
    for row in _get(DEVPOST, [("search", name)])["hackathons"]:
        if urlparse(row["url"]).hostname == host:
            return _from_devpost(row, kind)
    return None


# ── Both ────────────────────────────────────────────────────────────────

SITES = {"Unstop": search_unstop, "Devpost": search_devpost}


def sites_for(kind: str) -> List[str]:
    return list(SITES) if kind == "hackathon" else ["Unstop"]


def _internship_filters(rows: List[Dict[str, Any]], query: str, relevance) -> Tuple[List[Dict[str, Any]], Optional[str]]:
    """"paid", "remote", "part time" and cities are conditions, not topics. Returns what meets them all,
    and when nothing does, which condition ruled out the last matches."""
    text = query.lower()
    asked = set(re.findall(r"[a-z]+", text))
    topics = keywords(query, internships.KIND)

    def covers(row: Dict[str, Any], *fields: str) -> bool:
        body = " ".join(row[f] or "" for f in fields).lower()
        # Short words must match whole ("ai" is not "aim"). Longer ones match on their start, so "development" finds "developer".
        return all(re.search(rf"(?<![a-z0-9]){re.escape(w[:6])}" + (r"(?![a-z0-9])" if len(w) <= 3 else ""), body) for w in topics)

    conditions = []
    places = cities(query)
    if places:
        spellings = places + [ALIASES[p] for p in places if p in ALIASES]
        conditions.append(("in " + " or ".join(p.capitalize() for p in places), lambda r: any(p in (r["place"] or "").lower() for p in spellings)))
    if asked & REMOTE_WORDS or "from home" in text:
        conditions.append(("from home", lambda r: r["work_mode"] == "remote"))
    if "paid" in asked:
        conditions.append(("paid", lambda r: bool(r["stipend"]) and r["stipend"] != "Unpaid"))
    for pattern, timing in (("part[ -]?time", "part_time"), ("full[ -]?time", "full_time")):
        if re.search(pattern, text):
            conditions.append((timing.replace("_", " "), lambda r, timing=timing: r["commitment"] == timing))

    # Unstop also returns loose matches. Take the strictest level that finds something.
    if topics:
        rows = [r for r in rows if covers(r, "title", "required_skills")] or [r for r in rows if covers(r, "title", "required_skills", "description")] \
            or [r for r in rows if relevance(r) > 0]
    for name, meets in conditions:
        left = [r for r in rows if meets(r)]
        if rows and not left:
            return [], f"{len(rows)} came close, but {'it is' if len(rows) == 1 else 'none are'} {'not ' if len(rows) == 1 else ''}{name}."
        rows = left
    return rows, None


def search(query: str, kind: str) -> Dict[str, Any]:
    """Best matches from each site, plus the sites that could not be reached."""
    items, failed, note = [], {}, None
    words = keywords(query, kind)
    asked = set(query.lower().split())

    def relevance(item: Dict[str, Any]) -> int:
        title = set(re.findall(r"[a-z0-9+#]+", item["title"].lower()))
        rest = set(re.findall(r"[a-z0-9+#]+", " ".join(filter(None, [item.get("description"), item.get("required_skills"), item.get("location")])).lower()))
        return sum(3 if w in title else 1 if w in rest else 0 for w in words)

    for site in sites_for(kind):
        try:
            rows = [r for r in SITES[site](query, kind) if r["title"] and r["source_url"]]
        except Exception as exc:
            failed[site] = str(exc)
            continue
        if kind == internships.KIND:
            rows, note = _internship_filters(rows, query, relevance)
        elif "online" in asked:
            rows = [r for r in rows if r["is_online"] is not False]
        items += sorted(rows, key=relevance, reverse=True)[:PER_SITE]
    return {"items": items, "failed": failed, "note": note}


def lookup(item: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Current details for one saved listing, or None if the site does not have it."""
    url = item.get("source_url") or ""
    time.sleep(0.2)  # be gentle when checking a whole list
    if item.get("platform") == "Unstop":
        return _lookup_unstop(url, item["opportunity_type"])
    if item.get("platform") == "Devpost":
        return _lookup_devpost(url, item["title"], item["opportunity_type"])
    return None
