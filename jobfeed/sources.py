"""Read open roles from companies' public careers-site APIs.

Greenhouse, Lever, Ashby, Workable, SmartRecruiters, Recruitee and Personio each publish a company's open roles as JSON for exactly this
purpose: embedding them on other sites. Each fetcher turns one company's board into a
list of `Role`s in a common shape. Nothing here touches a database.
"""
from __future__ import annotations

import html
import json
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

from . import classify, salary
from .regions import MU, UK, Region

USER_AGENT = "orbbits-job-sync/0.1"
TIMEOUT = 30
DESCRIPTION_LIMIT = 500


class SourceError(Exception):
    """The careers site could not be read. Existing roles should be left untouched."""


@dataclass(frozen=True)
class Role:
    source_id: str
    title: str
    location: str
    department: str
    url: str
    apply_url: str
    posted_at: datetime | None
    # "remote", "hybrid", "onsite" or "" when the site does not say
    workplace: str
    # ISO country name or code when the site gives one
    country: str
    salary: str
    description: str
    posted_at_is_original: bool = True


PAGE_DELAY = 1.0  # seconds between pages from the same site
DETAIL_DELAY = 1.0  # seconds between single-role pages
MAX_PAGES = 40  # never walk more than this many pages of one site


def _request(url: str, body: dict | None = None, accept: str = "application/json") -> bytes:
    if not url.startswith("https://"):
        raise SourceError(f"Refusing non-https URL: {url}")
    headers = {"Accept": accept, "User-Agent": USER_AGENT}
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode()
    for attempt in (1, 2):
        request = urllib.request.Request(url, data=data, headers=headers)  # noqa: S310 - scheme checked above
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT) as response:  # noqa: S310
                return response.read()
        except urllib.error.HTTPError as error:
            # the site asked us to slow down: wait once, then give up for today
            if error.code == 429 and attempt == 1:
                time.sleep(int(error.headers.get("Retry-After") or 0) or 30)
                continue
            raise SourceError(f"{url}: {error}") from error
        except (urllib.error.URLError, TimeoutError) as error:
            raise SourceError(f"{url}: {error}") from error
    raise SourceError(f"{url}: still rate limited")


def get_json(url: str, body: dict | None = None):
    try:
        return json.loads(_request(url, body))
    except ValueError as error:
        raise SourceError(f"{url}: not JSON") from error


def get_text(url: str) -> str:
    return _request(url, accept="text/html").decode("utf-8", "replace")


def plain_text(markup: str) -> str:
    """Readable text from a job description, in full (the board shortens it with `shorten`)."""
    text = html.unescape(markup or "")
    text = re.sub(r"<(script|style)\b.*?</\1>", " ", text, flags=re.S | re.I)
    text = re.sub(r"</(?:p|div|li|h[1-6]|tr)\s*>|<br\s*/?>", "\n\n", text, flags=re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    paragraphs = (" ".join(line.split()) for line in html.unescape(text).splitlines())
    return "\n\n".join(line for line in paragraphs if line)


def shorten(text: str, limit: int = DESCRIPTION_LIMIT) -> str:
    """The description cut at a sentence where possible."""
    if len(text) <= limit:
        return text
    cut = text[:limit]
    end = cut.rfind(". ")
    return cut[: end + 1] if end > limit // 2 else cut.rsplit(" ", 1)[0] + "…"


def parse_time(value) -> datetime | None:
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)):  # Lever: epoch milliseconds
        return datetime.fromtimestamp(value / 1000, tz=timezone.utc)
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def safe_url(value: str | None) -> str:
    return value if value and value.startswith(("https://", "http://")) else ""


CURRENCY_SYMBOLS = {"GBP": "£", "EUR": "€", "USD": "$"}


def salary_text(low, high, currency: str | None, interval: str = "", market: Region = UK) -> str:
    """'£80k – £100k' for annual pounds-sterling salaries; empty for anything else.

    Roles listed in several countries often publish only their US range, which would
    mislead someone applying from the UK, so other currencies are dropped. For Mauritius it
    is rupees a month instead (see `salary.rupees_from_range`).
    """
    if market is MU:
        if not currency or currency.upper() != market.currency:
            return ""
        return salary.rupees_from_range(low, high, interval)
    if not currency or currency.upper() != "GBP" or interval and "year" not in interval.lower():
        return ""
    symbol = CURRENCY_SYMBOLS["GBP"]
    values = [v for v in (low, high) if v]
    if not values:
        return ""
    parts = [f"{symbol}{round(float(v) / 1000):g}k" for v in values]
    return " – ".join(dict.fromkeys(parts))


def workplace_from_text(text: str) -> str:
    lowered = text.lower()
    if "hybrid" in lowered:
        return "hybrid"
    if "remote" in lowered:
        return "remote"
    return ""


def fetch_greenhouse(board: str) -> list[Role]:
    data = get_json(f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs?content=true")
    roles = []
    for job in data.get("jobs") or []:
        location = (job.get("location") or {}).get("name") or ""
        roles.append(
            Role(
                source_id=f"greenhouse:{board}:{job['id']}",
                title=(job.get("title") or "").strip(),
                location=location,
                department=", ".join(d["name"] for d in job.get("departments") or [] if d.get("name")),
                url=safe_url(job.get("absolute_url")),
                apply_url=safe_url(job.get("absolute_url")),
                posted_at=parse_time(job.get("first_published") or job.get("updated_at")),
                posted_at_is_original=bool(parse_time(job.get("first_published"))),
                workplace=workplace_from_text(location),
                country="",
                salary="",
                description=plain_text(job.get("content") or ""),
            )
        )
    return roles


LEVER_WORKPLACE = {"remote": "remote", "hybrid": "hybrid", "on-site": "onsite", "onsite": "onsite"}


def fetch_lever(board: str, region: Region = UK) -> list[Role]:
    data = get_json(f"https://api.lever.co/v0/postings/{board}?mode=json")
    if not isinstance(data, list):
        raise SourceError(f"Unexpected Lever response for {board}")
    roles = []
    for job in data:
        categories = job.get("categories") or {}
        locations = categories.get("allLocations") or [categories.get("location") or ""]
        location = "; ".join(dict.fromkeys(filter(None, locations)))
        pay = job.get("salaryRange") or {}
        roles.append(
            Role(
                source_id=f"lever:{board}:{job['id']}",
                title=(job.get("text") or "").strip(),
                location=location,
                department=categories.get("department") or categories.get("team") or "",
                url=safe_url(job.get("hostedUrl")),
                apply_url=safe_url(job.get("applyUrl") or job.get("hostedUrl")),
                posted_at=parse_time(job.get("createdAt")),
                workplace=LEVER_WORKPLACE.get((job.get("workplaceType") or "").lower(), "")
                or workplace_from_text(location),
                country=job.get("country") or "",
                salary=salary_text(pay.get("min"), pay.get("max"), pay.get("currency"), pay.get("interval") or "", region),
                description=plain_text(job.get("descriptionPlain") or job.get("description") or ""),
            )
        )
    return roles


ASHBY_WORKPLACE = {"remote": "remote", "hybrid": "hybrid", "onsite": "onsite"}


def fetch_ashby(board: str, region: Region = UK) -> list[Role]:
    data = get_json(f"https://api.ashbyhq.com/posting-api/job-board/{board}?includeCompensation=true")
    roles = []
    for job in data.get("jobs") or []:
        if job.get("isListed") is False:
            continue
        locations = [job.get("location") or ""]
        locations += [s.get("location") or "" for s in job.get("secondaryLocations") or []]
        location = "; ".join(dict.fromkeys(filter(None, locations)))
        country = ((job.get("address") or {}).get("postalAddress") or {}).get("addressCountry") or ""
        salary = ""
        for tier in (job.get("compensation") or {}).get("compensationTiers") or []:
            for part in tier.get("components") or []:
                if part.get("compensationType") == "Salary":
                    salary = salary_text(
                        part.get("minValue"), part.get("maxValue"), part.get("currencyCode"), part.get("interval") or "", region
                    )
                    break
            if salary:
                break
        workplace = ASHBY_WORKPLACE.get((job.get("workplaceType") or "").lower(), "")
        if not workplace and job.get("isRemote"):
            workplace = "remote"
        roles.append(
            Role(
                source_id=f"ashby:{board}:{job['id']}",
                title=(job.get("title") or "").strip(),
                location=location,
                department=job.get("department") or job.get("team") or "",
                url=safe_url(job.get("jobUrl")),
                apply_url=safe_url(job.get("applyUrl") or job.get("jobUrl")),
                posted_at=parse_time(job.get("publishedAt")),
                workplace=workplace or workplace_from_text(location),
                country=country,
                salary=salary,
                description=plain_text(job.get("descriptionPlain") or job.get("descriptionHtml") or ""),
            )
        )
    return roles


# --- Big tech careers sites ---------------------------------------------------------------
# Each reads only what the company's own careers site publishes for its search page, at a
# polite pace, and only where the site's robots.txt does not disallow it.


def fetch_amazon(country: str) -> list[Role]:
    """amazon.jobs search feed, for one country (ISO 3166 alpha-3, e.g. GBR)."""
    roles: list[Role] = []
    for page in range(MAX_PAGES):
        data = get_json(
            "https://www.amazon.jobs/en/search.json"
            f"?normalized_country_code%5B%5D={country}&result_limit=100&offset={page * 100}&sort=recent"
        )
        jobs = data.get("jobs") or []
        for job in jobs:
            path = job.get("job_path") or ""
            url = f"https://www.amazon.jobs{path}" if path.startswith("/") else ""
            posted = None
            try:
                posted = datetime.strptime(job.get("posted_date") or "", "%B %d, %Y").replace(tzinfo=timezone.utc)
            except ValueError:
                pass
            roles.append(
                Role(
                    source_id=f"amazon:{country}:{job.get('id_icims') or job.get('id')}",
                    title=(job.get("title") or "").strip(),
                    location=job.get("normalized_location") or job.get("location") or "",
                    department=job.get("job_category") or "",
                    url=url,
                    apply_url=url,
                    posted_at=posted,
                    workplace="",
                    country=country,
                    salary="",
                    description=plain_text(job.get("description_short") or job.get("description") or ""),
                )
            )
        if len(jobs) < 100 or len(roles) >= int(data.get("hits") or 0):
            break
        time.sleep(PAGE_DELAY)
    return roles


def _workday_posted(text: str, now: datetime) -> datetime | None:
    """Workday only says "Posted Today", "Posted Yesterday", "Posted 3 Days Ago" or "30+"."""
    lowered = (text or "").lower()
    if "today" in lowered:
        return now
    if "yesterday" in lowered:
        return now - timedelta(days=1)
    found = re.search(r"(\d+)\+?\s*days?", lowered)
    return now - timedelta(days=int(found.group(1))) if found else None


def fetch_workday(board: str, region: Region = UK) -> list[Role]:
    """A company's public Workday careers site. board = "<host>:<tenant>:<site>",
    e.g. "nvidia.wd5:nvidia:NVIDIAExternalCareerSite". Roles in the region's country only.

    A site with no country filter can name the town of its office there as a fourth part,
    e.g. "...:Global_Experienced_Careers:Moka". Each such role's own page must then give
    the region's country.
    """
    host, tenant, site, *town = board.split(":")
    api = f"https://{host}.myworkdayjobs.com/wday/cxs/{tenant}/{site}/jobs"
    public = f"https://{host}.myworkdayjobs.com/en-US/{site}"
    first = get_json(api, {"appliedFacets": {}, "limit": 1, "offset": 0, "searchText": ""})

    def facets(items):
        # location filters can be nested one level down, inside a group
        for item in items or []:
            if item.get("facetParameter") and item.get("values") and "id" not in item:
                yield item
                yield from facets(item["values"])

    # sites name the filter differently: "locationCountry", "Country_and_Jurisdiction", "locations"…
    wanted = region.names + tuple(name.lower() for name in town)
    # country filters first, as a location filter may list one city rather than the country
    candidates = sorted(
        (
            (0 if "country" in facet["facetParameter"].lower() else 1, facet["facetParameter"], value["id"])
            for facet in facets(first.get("facets"))
            if "country" in facet["facetParameter"].lower() or facet["facetParameter"].lower().startswith("location")
            for value in facet["values"]
            if (value.get("descriptor") or "").strip().lower() in wanted
        ),
        key=lambda c: c[0],
    )
    country = (candidates[0][1], candidates[0][2]) if candidates else None
    if country is None:
        return []
    facet, value_id = country
    time.sleep(PAGE_DELAY)
    now = datetime.now(timezone.utc)
    roles: list[Role] = []
    total = 0
    for page in range(MAX_PAGES):
        data = get_json(api, {"appliedFacets": {facet: [value_id]}, "limit": 20, "offset": page * 20, "searchText": ""})
        postings = data.get("jobPostings") or []
        for job in postings:
            path = job.get("externalPath") or ""
            # "/job/UK-Bristol/Senior-Engineer_JR123" -> "Bristol, UK"
            place = path.split("/")[2] if path.count("/") >= 3 else ""
            location = job.get("locationsText") or ""
            if not location or re.fullmatch(r"\d+ Locations", location):
                country_code, _, city = place.partition("-")
                location = f"{city.replace('-', ' ')}, {country_code}" if city else place
            roles.append(
                Role(
                    source_id=f"workday:{tenant}:{(job.get('bulletFields') or [path])[0]}",
                    title=(job.get("title") or "").strip(),
                    location=location,
                    department="",
                    url=public + path if path.startswith("/") else "",
                    apply_url=public + path if path.startswith("/") else "",
                    posted_at=_workday_posted(job.get("postedOn") or "", now),
                    workplace=workplace_from_text(location),
                    country=region.iso2,
                    salary="",
                    description="",
                )
            )
        # Workday gives the total on the first page only; later pages say 0. The UK keeps the
        # older reading (stop on that 0) so its board does not change.
        total = int(data.get("total") or 0) if region is UK else total or int(data.get("total") or 0)
        if len(postings) < 20 or len(roles) >= total:
            break
        time.sleep(PAGE_DELAY)
    if region.job_details:
        detail_base = api.removesuffix("/jobs")
        roles = [
            found
            for role in roles
            if (found := _workday_detail(role, detail_base, public, region, confirm=bool(town))) is not None
        ]
    return roles


def _workday_detail(role: Role, base: str, public: str, region: Region, confirm: bool) -> Role | None:
    """The role with the description and date from its own page, for engineering titles only
    (the board drops the rest). None when the page shows it is closed or elsewhere."""
    if not role.url or not classify.is_engineering(role.title, region, local=True):
        return None if confirm else role
    try:
        info = get_json(base + role.url.removeprefix(public))["jobPostingInfo"]
    except (SourceError, KeyError, TypeError) as error:
        # a role that only its own page can place must not vanish because the site is busy:
        # fail the company, so that it keeps yesterday's roles. The message starts with the
        # URL, and a job number can contain 404, so match the whole status.
        if confirm and isinstance(error, SourceError) and "HTTP Error 404" not in str(error):
            raise
        return None if confirm else role
    time.sleep(DETAIL_DELAY)
    where = info.get("jobRequisitionLocation") or {}
    country = ((where.get("country") or info.get("country") or {}).get("descriptor") or "").lower()
    if info.get("canApply") is False or confirm and country not in region.names:
        return None
    posted = parse_time(info.get("startDate"))
    return replace(
        role,
        posted_at=posted or role.posted_at,
        posted_at_is_original=bool(posted),
        description=plain_text(info.get("jobDescription") or ""),
    )


APPLE_STATE = re.compile(r'__staticRouterHydrationData\s*=\s*JSON\.parse\(("(?:[^"\\]|\\.)*")\)')


def fetch_apple(location: str) -> list[Role]:
    """jobs.apple.com search results for one location, e.g. "united-kingdom-GBR".

    The search page carries its results as JSON for the browser to render; that is read here
    instead of the visible HTML.
    """
    roles: list[Role] = []
    total = None
    for page in range(1, MAX_PAGES + 1):
        # a fixed order, so pages do not overlap
        markup = get_text(f"https://jobs.apple.com/en-gb/search?location={location}&sort=newest&page={page}")
        found = APPLE_STATE.search(markup)
        if not found:
            raise SourceError("Apple's search page has changed shape")
        try:
            state = json.loads(json.loads(found.group(1)))["loaderData"]["search"]
        except (ValueError, KeyError, TypeError) as error:
            raise SourceError("Apple's search data has changed shape") from error
        results = state.get("searchResults") or []
        total = int(state.get("totalRecords") or 0) if total is None else total
        for job in results:
            places = job.get("locations") or []
            location_text = "; ".join(
                dict.fromkeys(
                    ", ".join(dict.fromkeys(filter(None, [place.get("city") or place.get("name"), place.get("countryName")])))
                    for place in places
                )
            )
            url = (
                f"https://jobs.apple.com/en-gb/details/{job.get('positionId')}/{job.get('transformedPostingTitle', '')}"
            )
            roles.append(
                Role(
                    source_id=f"apple:{job.get('positionId')}",
                    title=(job.get("postingTitle") or "").strip(),
                    location=location_text,
                    department=(job.get("team") or {}).get("teamName") or "",
                    url=url,
                    apply_url=url,
                    posted_at=parse_time(job.get("postDateInGMT")),
                    workplace="remote" if job.get("homeOffice") else "",
                    country=(places[0].get("countryName") if places else "") or "",
                    salary="",
                    description=plain_text(job.get("jobSummary") or ""),
                )
            )
        if not results or len(roles) >= total:
            break
        time.sleep(PAGE_DELAY)
    return list({role.source_id: role for role in roles}.values())



# --- More careers systems -------------------------------------------------------------------
# Like Greenhouse, Lever and Ashby, each publishes a company's open roles as JSON or XML for
# embedding on other sites. No keys needed.


def fetch_workable(board: str, region: Region = UK) -> list[Role]:
    """Workable's public job widget feed (apply.workable.com/<board>)."""
    data = get_json(f"https://apply.workable.com/api/v1/widget/accounts/{board}?details=true")
    roles = []
    for job in data.get("jobs") or []:
        places = [job] + list(job.get("locations") or [])
        names = []
        country = job.get("country") or ""
        for place in places:
            if place.get("hidden"):
                continue
            names.append(", ".join(filter(None, [place.get("city"), place.get("country")])))
            if (place.get("countryCode") or "").upper() == region.iso2:
                country = region.country
        location = "; ".join(dict.fromkeys(filter(None, names)))
        remote = str(job.get("telecommuting")).lower() == "true"
        roles.append(
            Role(
                source_id=f"workable:{board}:{job.get('shortcode')}",
                title=(job.get("title") or "").strip(),
                location=location + ("; Remote" if remote and "remote" not in location.lower() else ""),
                department=job.get("department") or job.get("function") or "",
                url=safe_url(job.get("url") or job.get("shortlink")),
                apply_url=safe_url(job.get("application_url") or job.get("url")),
                posted_at=parse_time(job.get("published_on") or job.get("created_at")),
                workplace="remote" if remote else workplace_from_text(location),
                country=country,
                salary="",
                description=plain_text(job.get("description") or ""),
            )
        )
    return roles


SMARTRECRUITERS_DETAILS = 120  # most roles in the country to fetch descriptions for, one request each


def fetch_smartrecruiters(board: str, region: Region = UK) -> list[Role]:
    """SmartRecruiters' public Posting API. Large employers list thousands of roles worldwide,
    so only the region's postings are read, then their descriptions one by one.

    Not used for Mauritius: api.smartrecruiters.com/robots.txt disallows everyone but LinkedInBot.
    """
    base = f"https://api.smartrecruiters.com/v1/companies/{board}/postings"
    postings, offset = [], 0
    for _ in range(MAX_PAGES):
        page = get_json(f"{base}?limit=100&offset={offset}&country={region.iso2.lower()}")
        content = page.get("content") or []
        postings += content
        offset += len(content)
        if not content or offset >= (page.get("totalFound") or 0):
            break
        time.sleep(PAGE_DELAY)
    roles = []
    for index, job in enumerate(postings):
        place = job.get("location") or {}
        description, url = "", ""
        if index < SMARTRECRUITERS_DETAILS:
            try:
                detail = get_json(f"{base}/{job['id']}")
                sections = (detail.get("jobAd") or {}).get("sections") or {}
                description = plain_text(
                    " ".join((sections.get(k) or {}).get("text") or "" for k in ("jobDescription", "qualifications"))
                )
                url = safe_url(detail.get("postingUrl"))
            except SourceError:
                pass
            time.sleep(0.2)
        url = url or f"https://jobs.smartrecruiters.com/{board}/{job['id']}"
        workplace = "remote" if place.get("remote") else "hybrid" if place.get("hybrid") else ""
        roles.append(
            Role(
                source_id=f"smartrecruiters:{board}:{job['id']}",
                title=(job.get("name") or "").strip(),
                location=re.sub(r"(,\s*)+", ", ", place.get("fullLocation") or "").strip(", ")
                or ", ".join(filter(None, [place.get("city"), region.country])),
                department=(job.get("department") or {}).get("label") or (job.get("function") or {}).get("label") or "",
                url=url,
                apply_url=url,
                posted_at=parse_time(job.get("releasedDate")),
                workplace=workplace,
                country=region.country if (place.get("country") or "").upper() == region.iso2 else place.get("country") or "",
                salary="",
                description=description,
            )
        )
    return roles


def fetch_recruitee(board: str, region: Region = UK) -> list[Role]:
    """Recruitee's public offers feed (<board>.recruitee.com)."""
    data = get_json(f"https://{board}.recruitee.com/api/offers/")
    roles = []
    for job in data.get("offers") or []:
        places = job.get("locations") or [job]
        location = "; ".join(
            dict.fromkeys(filter(None, (", ".join(filter(None, [p.get("city"), p.get("country")])) for p in places)))
        )
        local = any((p.get("country_code") or "").upper() == region.iso2 for p in places)
        pay = job.get("salary") or {}
        workplace = "remote" if job.get("remote") else "hybrid" if job.get("hybrid") else "onsite" if job.get("on_site") else ""
        roles.append(
            Role(
                source_id=f"recruitee:{board}:{job.get('id')}",
                title=(job.get("title") or "").strip(),
                location=location,
                department=job.get("department") or "",
                url=safe_url(job.get("careers_url")),
                apply_url=safe_url(job.get("careers_apply_url") or job.get("careers_url")),
                posted_at=parse_time((job.get("published_at") or job.get("created_at") or "").replace(" UTC", "+00:00")),
                workplace=workplace,
                country=region.country if local else job.get("country") or "",
                salary=salary_text(pay.get("min"), pay.get("max"), pay.get("currency"), "year" if pay.get("period") == "year" else pay.get("period") or "", region),
                description=plain_text((job.get("description") or "") + " " + (job.get("requirements") or "")),
            )
        )
    return roles


def fetch_personio(board: str) -> list[Role]:
    """Personio's public XML job feed (<board>.jobs.personio.de, or .com)."""
    import xml.etree.ElementTree as ElementTree

    domain = "com" if board.endswith(".com") else "de"
    name = board.removesuffix(".com")
    raw = _request(f"https://{name}.jobs.personio.{domain}/xml?language=en", accept="application/xml")
    try:
        root = ElementTree.fromstring(raw)
    except ElementTree.ParseError as error:
        raise SourceError(f"Personio {board}: not XML") from error
    roles = []
    for job in root.findall("position"):
        text = lambda tag: (job.findtext(tag) or "").strip()  # noqa: E731
        offices = [text("office")] + [(o.text or "").strip() for o in job.findall("additionalOffices/office")]
        location = "; ".join(dict.fromkeys(filter(None, offices)))
        description = " ".join(
            (d.findtext("value") or "") for d in job.findall("jobDescriptions/jobDescription")
        )
        job_id = text("id")
        url = f"https://{name}.jobs.personio.{domain}/job/{job_id}?language=en"
        roles.append(
            Role(
                source_id=f"personio:{name}:{job_id}",
                title=text("name"),
                location=location,
                department=text("department"),
                url=url,
                apply_url=url,
                posted_at=parse_time(text("createdAt")),
                workplace=workplace_from_text(location),
                country="",
                salary="",
                description=plain_text(description),
            )
        )
    return roles


ORACLE_PAGE = 25


def fetch_oracle(board: str, region: Region = UK) -> list[Role]:
    """Oracle Recruiting Cloud careers sites (e.g. JPMorgan Chase). board = "<host>:<site>",
    e.g. "jpmc.fa.oraclecloud.com:CX_1001". Roles in the region's country only."""
    host, site = board.split(":")
    api = f"https://{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitions"

    def search(extra: str):
        finder = f"findReqs;siteNumber={site},{extra}"
        data = get_json(f"{api}?onlyData=true&expand=requisitionList.secondaryLocations&finder={finder}")
        return (data.get("items") or [{}])[0]

    first = search("facetsList=LOCATIONS,limit=1")
    location_id = next(
        (loc.get("Id") for loc in first.get("locationsFacet") or [] if (loc.get("Name") or "").strip().lower() == region.names[0]),
        None,
    )
    if location_id is None:
        return []
    roles: list[Role] = []
    for page in range(MAX_PAGES):
        time.sleep(PAGE_DELAY)
        result = search(f"locationId={location_id},limit={ORACLE_PAGE},offset={page * ORACLE_PAGE},sortBy=POSTING_DATES_DESC")
        jobs = result.get("requisitionList") or []
        for job in jobs:
            places = [job.get("PrimaryLocation") or ""] + [
                p.get("Name") or "" for p in job.get("secondaryLocations") or []
            ]
            location = "; ".join(dict.fromkeys(filter(None, places)))
            url = f"https://{host}/hcmUI/CandidateExperience/en/sites/{site}/job/{job.get('Id')}"
            roles.append(
                Role(
                    source_id=f"oracle:{host}:{job.get('Id')}",
                    title=(job.get("Title") or "").strip(),
                    location=location,
                    department=job.get("JobFamily") or job.get("Department") or "",
                    url=url,
                    apply_url=url,
                    posted_at=parse_time(job.get("PostedDate")),
                    workplace=workplace_from_text(job.get("WorkplaceType") or "") or workplace_from_text(location),
                    country=region.country if (job.get("PrimaryLocationCountry") or "").upper() == region.iso2 else "",
                    salary="",
                    description=plain_text(
                        (job.get("ShortDescriptionStr") or "") + " " + (job.get("ExternalResponsibilitiesStr") or "")
                    ),
                )
            )
        if len(jobs) < ORACLE_PAGE:
            break
    return roles


# --- Careers systems used in Mauritius ------------------------------------------------------

SUCCESSFACTORS_PAGE = 25
# a posting left up longer than this on a small employer's own site is probably filled
STALE_AFTER = timedelta(days=365)


def _element(markup: str, opening: str, tag: str) -> str:
    """The inside of the first element starting with `opening`, allowing nested `tag`s."""
    start = markup.find(opening)
    if start < 0:
        return ""
    start = markup.find(">", start) + 1
    depth = 1
    for found in re.compile(rf"<(/?){tag}\b[^>]*?(/?)>", re.I).finditer(markup, start):
        if found.group(1):
            depth -= 1
        elif not found.group(2):
            depth += 1
        if not depth:
            return markup[start : found.start()]
    return ""


def fetch_successfactors(board: str, region: Region = UK) -> list[Role]:
    """A SAP SuccessFactors careers site, read from its search result pages.
    board = "<host>" or "<host>:<path>", e.g. "careers.ey.com:ey".

    Checked 2026-12-30: careers.ey.com/robots.txt allows /ey/search/ and /ey/job/ (it
    disallows /services/, which holds the RSS feed, so that is not used).
    """
    host, _, path = board.partition(":")
    base = f"https://{host}/{path}".rstrip("/")
    links: dict[str, tuple[str, str]] = {}
    for page in range(MAX_PAGES):
        markup = get_text(f"{base}/search/?q=&locationsearch={quote(region.country)}&startrow={page * SUCCESSFACTORS_PAGE}")
        rows = markup.split('<tr class="data-row')[1:]
        # an empty result is real only when the site's own "no open positions" box says so
        if not page and not rows and 'id="noresults"' not in markup:
            raise SourceError(f"{base}: search page has changed shape")
        before = len(links)
        for row in rows:
            link = re.search(r'<a href="([^"]+)" class="jobTitle-link">(.*?)</a>', row, re.S)
            place = re.search(r'class="jobLocation">(.*?)</span>', row, re.S)
            if link and place:
                links[html.unescape(link.group(1))] = (plain_text(link.group(2)), plain_text(place.group(1)))
        if len(rows) < SUCCESSFACTORS_PAGE or len(links) == before:
            break
        time.sleep(PAGE_DELAY)
    roles = []
    for link, (title, location) in links.items():
        if not location.endswith(f", {region.iso2}") or not link.startswith("/"):
            continue
        url = f"https://{host}{link}"
        posted, description = None, ""
        if classify.is_engineering(title, region, local=True):
            try:
                page_markup = get_text(url)
            except SourceError:
                page_markup = ""
            found = re.search(r'itemprop="datePosted" content="([^"]+)"', page_markup)
            if found:
                try:
                    posted = datetime.strptime(found.group(1), "%a %b %d %H:%M:%S UTC %Y").replace(tzinfo=timezone.utc)
                except ValueError:
                    pass
            description = plain_text(_element(page_markup, '<span class="jobdescription"', "span"))
            time.sleep(DETAIL_DELAY)
        roles.append(
            Role(
                source_id=f"successfactors:{host}:{link.rstrip('/').rsplit('/', 1)[-1]}",
                title=title,
                location=location.removesuffix(f", {region.iso2}"),
                department="",
                url=url,
                apply_url=url,
                posted_at=posted,
                workplace="",
                country=region.iso2,
                salary="",
                description=description,
            )
        )
    return roles


_NO_VACANCIES = re.compile(r"\bno (current |open )?(vacanc(y|ies)|openings?|positions?)\b", re.I)


def fetch_frci(host: str, region: Region = MU) -> list[Role]:
    """The openings FRCI, a Mauritian IT company, lists on its own page. It dates none of them.

    Checked 2026-12-30: www.frci.net/robots.txt disallows only /umbraco/.
    """
    page = f"https://{host}/en/join-our-team"
    markup = get_text(page)
    blocks = markup.split('<div class="joblisting-acc-repeat">')[1:]
    roles = []
    for block in blocks:
        anchor = re.search(r'class="joblisting-acc-head" id="([^"]+)"', block)
        title = plain_text(_element(block, '<div class="joblisting-acc-head-title"', "div"))
        if not anchor or not title:
            continue
        found = re.search(r"Location:</strong>([^<]*)", block)
        town = next((t for t in ("Phoenix", "Ebene", "Port Louis", "Moka") if found and t in found.group(1)), "")
        url = f"{page}#{quote(anchor.group(1))}"
        body = block[block.find('<div class="joblisting-acc-body') :]
        role = _local_role(f"frci:{anchor.group(1)}", title, url, None, body, region)
        roles.append(
            replace(role, location=town or region.country, description=role.description.removeprefix("Description.").strip())
        )
    # an empty result is real only when the page itself says nothing is open
    if not roles and not _NO_VACANCIES.search(markup):
        raise SourceError(f"{page}: page has changed shape")
    return roles


def fetch_esokia(host: str, region: Region = MU) -> list[Role]:
    """Esokia's own careers pages. It has offices in several countries, so a role counts as
    local only when its page says "Maurice". It dates none of them.

    Checked 2026-12-30: esokia.com/robots.txt disallows nothing.
    """
    listing = get_text(f"https://{host}/fr/carriere")
    paths = sorted(set(re.findall(r'href="(/fr/carriere/[^"#?]+)"', listing)))
    roles = []
    for path in paths:
        time.sleep(DETAIL_DELAY)
        url = f"https://{host}{path}"
        markup = get_text(url)
        title = plain_text(_element(markup, '<h1 class="CareerSub_career-title', "h1"))
        opening = re.search(r'<div class="CareerSub_location[^"]*"', markup)
        place = plain_text(_element(markup, opening.group(0), "div")) if opening else ""
        texts = [
            plain_text(_element(markup[found.start() :], found.group(0), "div"))
            for found in re.finditer(r'<div class="CareerSub_rich-text[^"]*"', markup)
        ]
        if not title:
            continue
        local = "maurice" in place.lower()
        role = _local_role(f"esokia:{path.rsplit('/', 1)[-1]}", title, url, None, "", region)
        roles.append(
            replace(
                role,
                location=region.country if local else place,
                country=region.iso2 if local else "",
                description="\n\n".join(dict.fromkeys(filter(None, texts))),
            )
        )
    # the page counts its own openings ("3 Postes à pourvoir"): only its 0 means none
    if not roles and not re.search(r">\s*0(?:\s|<!-- -->)*Postes? à pourvoir", listing):
        raise SourceError(f"{host}: careers page has changed shape")
    return roles


TEAMTAILOR_PAGE = 100
_TT = "{https://teamtailor.com/locations}"


def fetch_teamtailor(host: str, region: Region = UK) -> list[Role]:
    """A Teamtailor careers site, through the RSS feed it publishes (https://<host>/jobs.rss).

    Checked 2026-12-30: careers.sdworx.com/robots.txt allows /jobs.rss (it disallows /app/,
    /messages/ and /jobs/internal/) and signals search=yes.
    """
    import xml.etree.ElementTree as ElementTree
    from email.utils import parsedate_to_datetime

    roles: dict[str, Role] = {}
    for page in range(MAX_PAGES):
        raw = _request(
            f"https://{host}/jobs.rss?per_page={TEAMTAILOR_PAGE}&offset={page * TEAMTAILOR_PAGE}",
            accept="application/rss+xml",
        )
        try:
            items = ElementTree.fromstring(raw).findall("channel/item")
        except ElementTree.ParseError as error:
            raise SourceError(f"{host}: not RSS") from error
        before = len(roles)
        for item in items:
            url = safe_url((item.findtext("link") or "").strip())
            places, countries = [], []
            for place in item.findall(f"{_TT}locations/{_TT}location"):
                city = (place.findtext(f"{_TT}city") or place.findtext(f"{_TT}name") or "").strip()
                country = (place.findtext(f"{_TT}country") or "").strip()
                places.append(", ".join(dict.fromkeys(filter(None, [city, country]))))
                countries.append(country)
            try:
                posted = parsedate_to_datetime(item.findtext("pubDate") or "")
            except (TypeError, ValueError):
                posted = None
            status = (item.findtext("remoteStatus") or "").lower()
            roles[url] = Role(
                source_id=f"teamtailor:{host}:{item.findtext('guid') or url}",
                title=" ".join((item.findtext("title") or "").split()),
                location="; ".join(dict.fromkeys(filter(None, places))),
                department=(item.findtext(f"{_TT}department") or "").strip(),
                url=url,
                apply_url=url,
                posted_at=posted,
                workplace={"fully": "remote", "hybrid": "hybrid", "none": "onsite"}.get(status, ""),
                country=region.country if region.country in countries else next(iter(countries), ""),
                salary="",
                description=plain_text(item.findtext("description") or ""),
            )
        if len(items) < TEAMTAILOR_PAGE or len(roles) == before:
            break
        time.sleep(PAGE_DELAY)
    return list(roles.values())


def fetch_wpjobs(host: str, region: Region = MU) -> list[Role]:
    """Openings an employer publishes on its own WordPress site with the "WP Job Openings"
    plugin, through WordPress's public REST API. Only for employers based in the region.
    Expired openings are not published by the plugin; very old ones are skipped here too.

    Checked 2026-12-30: robots.txt of sil.mu, rtknits.com and harelmallac.com allows /wp-json/.
    """
    data = get_json(f"https://{host}/wp-json/wp/v2/awsm_job_openings?per_page=100")
    if not isinstance(data, list):
        raise SourceError(f"Unexpected response from {host}")
    cutoff = datetime.now(timezone.utc) - STALE_AFTER
    roles = []
    for job in data:
        posted = parse_time(f"{job.get('date_gmt')}+00:00")
        if posted and posted < cutoff:
            continue
        url = safe_url(job.get("link"))
        roles.append(
            _local_role(
                f"wpjobs:{host}:{job.get('id')}",
                plain_text((job.get("title") or {}).get("rendered") or ""),
                url,
                posted,
                (job.get("content") or {}).get("rendered") or "",
                region,
            )
        )
    return roles


def _local_role(source_id: str, title: str, url: str, posted, markup: str, region: Region) -> Role:
    return Role(
        source_id=source_id,
        title=title,
        location=region.country,
        department="",
        url=url,
        apply_url=url,
        posted_at=posted,
        workplace="",
        country=region.iso2,
        salary="",
        description=plain_text(markup),
    )


def _closing_dates(page: str) -> dict:
    """Job link -> closing date, read from an employer's page of openings."""
    closing = {}
    for block in get_text(page).split("job-offer-item-wrapper ")[1:]:
        link = re.search(r'href="([^"]+)"', block)
        found = re.search(r"Closing date:\s*([A-Z][a-z]+ \d{1,2}, \d{4})", block)
        if link and found:
            try:
                closing[html.unescape(link.group(1))] = datetime.strptime(found.group(1), "%B %d, %Y").date()
            except ValueError:
                pass
    if not closing:
        raise SourceError(f"{page}: no closing dates found, the page may have changed shape")
    return closing


def fetch_jobrss(board: str, region: Region = MU) -> list[Role]:
    """The RSS feed of the openings on an employer's own site. board = "<host>:<path>",
    e.g. "www.mns.mu:jobs" reads https://www.mns.mu/jobs/feed/. Only for employers based
    in the region. Very old postings are skipped. The feed has no closing dates: for a site
    whose page of openings gives them, board = "<host>:<path>:closing" drops expired roles.

    Checked 2026-12-30: robots.txt of www.mns.mu and rogerscapital.mu allows these feeds.
    """
    import xml.etree.ElementTree as ElementTree
    from email.utils import parsedate_to_datetime

    host, path, *flags = board.split(":")
    closing = _closing_dates(f"https://{host}/{path}/") if "closing" in flags else {}
    today = datetime.now(timezone.utc).date()
    cutoff = datetime.now(timezone.utc) - STALE_AFTER
    roles: dict[str, Role] = {}
    for page in range(1, 6):
        try:
            raw = _request(f"https://{host}/{path}/feed/?paged={page}", accept="application/rss+xml")
        except SourceError:
            if page == 1:
                raise
            break  # WordPress answers 404 past the last page
        try:
            items = ElementTree.fromstring(raw).findall("channel/item")
        except ElementTree.ParseError as error:
            raise SourceError(f"{host}: not RSS") from error
        current = 0
        for item in items:
            try:
                posted = parsedate_to_datetime(item.findtext("pubDate") or "")
            except (TypeError, ValueError):
                posted = None
            url = safe_url((item.findtext("link") or "").strip())
            if posted and posted < cutoff or url in roles:
                continue
            current += 1
            markup = item.findtext("{http://purl.org/rss/1.0/modules/content/}encoded") or item.findtext("description")
            title = " ".join((item.findtext("title") or "").split())
            roles[url] = _local_role(f"jobrss:{url}", title, url, posted, markup or "", region)
        if len(items) < 10 or not current:
            break
        time.sleep(PAGE_DELAY)
    return [role for url, role in roles.items() if closing.get(url, today) >= today]


def _phenom_data(url: str) -> dict:
    """The data a Phenom careers site writes into its own pages for its scripts to read."""
    _, found, rest = get_text(url).partition("phApp.ddo = ")
    try:
        return json.JSONDecoder().raw_decode(rest)[0]
    except json.JSONDecodeError as error:
        raise SourceError(f"{url}: page {'data is not JSON' if found else 'has changed shape'}") from error


PHENOM_SWEEPS = 5


def fetch_phenom(board: str, region: Region = MU) -> list[Role]:
    """A Phenom careers site, read from its search and job pages.
    board = "<host>:<site country>:<language>", e.g. "orange.jobs:gb:en".

    Checked 2026-12-30: robots.txt of orange.jobs and careers.allianz.com allows
    /search-results and /job/ (it disallows the apply pages, which are not read).
    """
    host, *parts = board.split(":")
    base = f"https://{host}/{'/'.join(parts)}"
    found: dict[str, dict] = {}
    listed: set[str] = set()
    offset = sweeps = total = 0
    for _ in range(MAX_PAGES):
        url = f"{base}/search-results?keywords={quote(region.country)}" + (f"&from={offset}" if offset else "")
        try:
            result = _phenom_data(url)["eagerLoadRefineSearch"]
            jobs, total = result["data"]["jobs"], int(result["totalHits"])
        except (KeyError, TypeError, ValueError) as error:
            raise SourceError(f"{url}: search data has changed shape") from error
        if not all(job.get("jobSeqNo") and job.get("country") for job in jobs):
            raise SourceError(f"{url}: a listed job has no number or country")
        listed |= {job["jobSeqNo"] for job in jobs}
        for job in jobs:
            # the search matches words anywhere in an ad, so the job's own country decides
            if job["country"].strip().lower() in region.names:
                found[job["jobSeqNo"]] = job
        offset += len(jobs)
        if not jobs or offset >= total:
            # equal matches change order between requests, so a job can slip between two
            # pages: go through them again until every job counted has been seen
            offset, sweeps = 0, sweeps + 1
            if len(listed) >= total or sweeps == PHENOM_SWEEPS:
                break
        time.sleep(PAGE_DELAY)
    if len(listed) < total:
        # a short list would drop open roles, so fail and let the board keep the last ones
        raise SourceError(f"{host}: listed {len(listed)} of the {total} jobs it counts")
    roles = []
    for number, job in found.items():
        title = " ".join((job.get("title") or "").split())
        url = f"{base}/job/{quote(number)}"
        # "2026-12-08T08:17:22.000+0000": Python before 3.11 wants a colon in the offset
        posted = parse_time(re.sub(r"([+-]\d\d)(\d\d)$", r"\1:\2", job.get("postedDate") or ""))
        original, description = False, ""  # the list gives the date of the last export
        if classify.is_engineering(title, region, local=True):
            time.sleep(DETAIL_DELAY)
            try:
                description = plain_text(_phenom_data(url)["jobDetail"]["data"]["job"].get("description") or "")
                original = bool(description)
            except (SourceError, KeyError, TypeError, AttributeError):
                pass  # listed, but its page could not be read: the board keeps its last text
            # Orange re-dates every job on each export and gives the real date in the text
            stated = re.match(r"Publication date\s*:\s*([A-Z][a-z]{2})[a-z]* (\d{1,2}, \d{4})(?:, [\d:]+ ?[AP]M)?\s*", description)
            if stated:
                description = description[stated.end() :]
                try:
                    posted = datetime.strptime(" ".join(stated.groups()), "%b %d, %Y").replace(tzinfo=timezone.utc)
                except ValueError:
                    original = False
        role = _local_role(f"phenom:{host}:{job.get('jobId') or number}", title, url, posted, "", region)
        city = (job.get("city") or "").strip().title()
        roles.append(
            replace(
                role, location=city or region.country, department=job.get("category") or "",
                description=description, posted_at_is_original=original,
            )
        )
    return roles


EIGHTFOLD_PAGE = 10


def fetch_eightfold(board: str, region: Region = MU) -> list[Role]:
    """An Eightfold careers site. board = "<host>:<domain>", e.g. "portal.careers.hsbc.com:hsbc.com".

    Checked 2026-12-30: portal.careers.hsbc.com/robots.txt allows /api/apply and /careers.
    """
    host, _, domain = board.partition(":")
    api = f"https://{host}/api/apply/v2/jobs"
    found: dict[str, dict] = {}
    for page in range(MAX_PAGES):
        data = get_json(f"{api}?domain={domain}&start={page * EIGHTFOLD_PAGE}&num={EIGHTFOLD_PAGE}&location={quote(region.country)}")
        if not isinstance(data, dict) or not isinstance(data.get("positions"), list):
            raise SourceError(f"Unexpected response from {host}")
        count = data.get("count")
        if not isinstance(count, int) or count and not page and not data["positions"]:
            raise SourceError(f"{host}: job count and list do not agree")
        for job in data["positions"]:
            places = [p for p in job.get("locations") or [job.get("location") or ""] if region.country.lower() in p.lower()]
            if places and job.get("id"):
                found[str(job["id"])] = {**job, "places": places}
        if not data["positions"] or (page + 1) * EIGHTFOLD_PAGE >= count:
            break
        time.sleep(PAGE_DELAY)
    roles = []
    for number, job in found.items():
        title = " ".join((job.get("name") or "").split())
        markup = job.get("job_description") or ""
        if not markup and classify.is_engineering(title, region, local=True):
            time.sleep(DETAIL_DELAY)
            try:
                markup = get_json(f"{api}/{quote(number)}?domain={domain}").get("job_description") or ""
            except (SourceError, AttributeError):
                pass
        created = job.get("t_create")
        posted = datetime.fromtimestamp(created, timezone.utc) if isinstance(created, (int, float)) and created else None
        role = _local_role(f"eightfold:{domain}:{number}", title, f"https://{host}/careers/job/{quote(number)}", posted, markup, region)
        roles.append(replace(role, location="; ".join(job["places"]), department=job.get("department") or ""))
    return roles


def fetch_maubank(host: str, region: Region = MU) -> list[Role]:
    """The openings on MauBank's own careers page. It gives closing dates but no posting dates.

    Checked 2026-12-30: www.maubank.mu has no robots.txt.
    """
    page = f"https://{host}/careers/"
    markup = get_text(page)
    if 'id="openpositions"' not in markup:
        raise SourceError(f"{page}: page has changed shape")
    today = datetime.now(timezone.utc).date()
    roles = []
    blocks = markup.split('<li class="jobs_box">')[1:]
    if not blocks and re.search(r'href="/careers/jobs/[^"]', markup):
        raise SourceError(f"{page}: the list of jobs has changed shape")
    for block in blocks:
        link = re.search(r'href="(/careers/jobs/[^"?]+)', block)
        title = plain_text(_element(block, '<div class="jobs_position"', "div"))
        if not link or not title:
            raise SourceError(f"{page}: a listed job has changed shape")
        closing = plain_text(_element(block, '<div class="jobs_closing"', "div"))
        try:
            if datetime.strptime(closing, "%b %d, %Y").date() < today:
                continue
        except ValueError:
            pass  # no closing date given
        url = f"https://{host}{html.unescape(link.group(1))}"
        texts = []
        if classify.is_engineering(title, region, local=True):
            time.sleep(DETAIL_DELAY)
            try:
                detail = get_text(url)
            except SourceError:
                detail = ""
            texts = [
                plain_text(_element(detail, f'<div class="jobdetails_{part}"', "div")) for part in ("content_introtxt", "desc")
            ]
        role = _local_role(f"maubank:{link.group(1).strip('/').rsplit('/', 1)[-1]}", title, url, None, "", region)
        roles.append(replace(role, description="\n\n".join(filter(None, texts))))
    return roles


def fetch_bocasay(host: str, region: Region = MU) -> list[Role]:
    """Bocasay's openings: posts on its WordPress careers site filed under "job" and the
    office's country. Only posts its "join us" page still links to count as open.

    Checked 2026-12-30: career.bocasay.com/robots.txt disallows only /wp-admin/.
    """
    listing = get_text(f"https://{host}/rejoignez-nous/")
    fields = "slug,title,date_gmt,link,content,class_list"
    posts = get_json(f"https://{host}/wp-json/wp/v2/posts?per_page=100&_fields={fields}")
    if not isinstance(posts, list) or "category-job" not in listing:
        raise SourceError(f"{host}: careers page has changed shape")
    if not any("category-job" in (post.get("class_list") or []) for post in posts):
        raise SourceError(f"{host}: the page lists jobs but no post is filed as one")
    roles = []
    for post in posts:
        labels = post.get("class_list") or []
        url = safe_url(post.get("link"))
        if "category-job" not in labels or f"category-{region.country.lower()}" not in labels or f'"{url}"' not in listing:
            continue
        text = plain_text((post.get("content") or {}).get("rendered") or "")
        roles.append(
            replace(
                _local_role(
                    f"bocasay:{post.get('slug')}", plain_text((post.get("title") or {}).get("rendered") or ""), url,
                    parse_time(f"{post.get('date_gmt')}+00:00"), "", region,
                ),
                # the page's own navigation comes before the ad and its form after it
                description=re.sub(r"(?s)^.*?\bDescription\b\s*", "", text, count=1),
            )
        )
    return roles


def fetch_astek(host: str, region: Region = MU) -> list[Role]:
    """Astek's group job site (WP Job Manager, through WordPress's public REST API). Titles
    end with the place: "Business Analyst – Rennes, France (H/F)".

    Checked 2026-12-30: astekjob.fr/robots.txt disallows nothing and asks for 10 seconds
    between requests.
    """
    roles: dict[int, Role] = {}
    for index, word in enumerate(("Mauritius", "Maurice")):
        if index:
            time.sleep(10)
        data = get_json(f"https://{host}/wp-json/wp/v2/job-listings?search={word}&per_page=100")
        if not isinstance(data, list):
            raise SourceError(f"Unexpected response from {host}")
        for job in data:
            full = plain_text((job.get("title") or {}).get("rendered") or "")
            title, _, place = full.rpartition(" – ")
            if not title or not re.search(r"\b(Mauritius|[IÎî]le Maurice|Maurice)\b", place, re.I):
                continue
            place = re.sub(r"\s*\([^)]*\)\s*$", "", place)
            role = _local_role(
                f"astek:{job.get('id')}", title, safe_url(job.get("link")), parse_time(f"{job.get('date_gmt')}+00:00"),
                (job.get("content") or {}).get("rendered") or "", region,
            )
            roles[job.get("id")] = replace(role, location=place)
    return list(roles.values())


FETCHERS = {
    "greenhouse": fetch_greenhouse,
    "lever": fetch_lever,
    "ashby": fetch_ashby,
    "amazon": fetch_amazon,
    "workday": fetch_workday,
    "apple": fetch_apple,
    "workable": fetch_workable,
    "smartrecruiters": fetch_smartrecruiters,
    "recruitee": fetch_recruitee,
    "personio": fetch_personio,
    "oracle": fetch_oracle,
    "successfactors": fetch_successfactors,
    "wpjobs": fetch_wpjobs,
    "jobrss": fetch_jobrss,
    "teamtailor": fetch_teamtailor,
    "frci": fetch_frci,
    "esokia": fetch_esokia,
    "phenom": fetch_phenom,
    "eightfold": fetch_eightfold,
    "maubank": fetch_maubank,
    "bocasay": fetch_bocasay,
    "astek": fetch_astek,
}
# fetchers that ask for one country, or read pay in its currency
REGIONAL = {
    "lever", "ashby", "workday", "workable", "smartrecruiters", "recruitee", "oracle", "successfactors", "wpjobs", "jobrss", "teamtailor", "frci", "esokia",
    "phenom", "eightfold", "maubank", "bocasay", "astek",
}


def fetch(ats: str, board: str, region: Region = UK) -> list[Role]:
    try:
        fetcher = FETCHERS[ats]
    except KeyError:
        raise SourceError(f"Unknown careers system: {ats}") from None
    if not re.fullmatch(r"[A-Za-z0-9._:-]+", board):
        raise SourceError(f"Invalid board name: {board!r}")
    if ats in REGIONAL and region is not UK:
        return fetcher(board, region)
    return fetcher(board)
