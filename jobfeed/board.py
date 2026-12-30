"""Build the board: every open UK role at the curated companies, as one JSON file.

The site reads `data/board.json`; logos sit beside it under `static/logos/`. Running this
again replaces the file: new roles appear, closed roles disappear. A company whose careers
site cannot be reached keeps yesterday's roles rather than vanishing from the board.
"""
from __future__ import annotations

import hashlib
import json
import logging
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
from itertools import islice
from pathlib import Path

from . import classify, salary
from .logos import CONTENT_TYPES, find_logo, slugify
from .regions import MU, UK, Region
from .sources import Role, SourceError, fetch, shorten
from .storage import Store

log = logging.getLogger(__name__)

COMPANIES_FILE = Path(__file__).with_name("companies.json")
MU_COMPANIES_FILE = Path(__file__).with_name("companies_mu.json")
# companies.json systems that can hold a role open to Mauritius. The rest ask for one country
# (Apple, Amazon, Workday, Oracle) or their robots.txt refuses us (SmartRecruiters).
REMOTE_SYSTEMS = {"greenhouse", "lever", "ashby", "workable", "recruitee", "personio"}
# the Mauritius site has a shorter list of industries
MU_INDUSTRY = {
    "robotics-and-deep-tech": "software-and-infrastructure",
    "defence-and-security": "software-and-infrastructure",
}
BOARD_KEY = "data/board.json"
LOGO_PREFIX = "static/logos/"
BOARD_CACHE = "public, max-age=300"  # five minutes: a fresh sync shows up quickly
LOGO_CACHE = "public, max-age=604800"  # a week: logos rarely change
# 2: companies listed once; each listing names its company by id
FORMAT_VERSION = 2
LINK_ONLY = "link"


@dataclass
class Result:
    roles: int = 0
    skipped: int = 0  # roles outside the region
    not_engineering: int = 0  # roles in the region that are not engineering
    local_not_engineering: int = 0  # Mauritius: of those, the jobs in Mauritius itself
    kept: list[str] = field(default_factory=list)  # companies whose site failed; previous roles kept
    new_logos: list[str] = field(default_factory=list)
    missing_logos: list[str] = field(default_factory=list)


def load_companies(path: Path = COMPANIES_FILE) -> list[dict]:
    companies = json.loads(path.read_text())
    names = [c["name"] for c in companies]
    if len(set(names)) != len(names):
        raise ValueError("Duplicate company name in companies.json")
    for company in companies:
        # "link" companies publish no feed we may use; the board links to their careers site
        needed = ("name", "industry", "ats", "website") + (
            ("careers_url",) if company.get("ats") == LINK_ONLY else ("board",)
        )
        missing = [key for key in needed if not company.get(key)]
        if missing:
            raise ValueError(f"{company.get('name', '?')} is missing {', '.join(missing)}")
        if company.get("careers_url") and not company["careers_url"].startswith("https://"):
            raise ValueError(f"{company['name']} careers_url must be https")
    return companies


def load_region_companies(region: Region) -> list[dict]:
    """The UK reads companies.json. Mauritius reads its own list, plus the UK list's employers
    that may hire remotely worldwide; those are shown only while they have such a role."""
    if region is not MU:
        return load_companies()
    companies = load_companies(MU_COMPANIES_FILE)
    listed = {c["name"] for c in companies}
    companies += [
        {**c, "industry": MU_INDUSTRY.get(c["industry"], c["industry"]), "remote_only": True}
        for c in load_companies()
        if c["ats"] in REMOTE_SYSTEMS and c["industry"] != "magnificent-7" and c["name"] not in listed
    ]
    return companies


def collapse_remote(listings: list[dict]) -> list[dict]:
    """One listing for a remote job advertised several times by a company under one title
    (usually once per area): the newest is kept. Jobs in Mauritius are left alone."""
    newest: dict[tuple[str, str], dict] = {}
    for row in listings:
        if row.get("open_to") == "remote":
            key = (row["company"], " ".join(row["job_title"].lower().split()))
            if key not in newest or (row.get("posted_at") or "") > (newest[key].get("posted_at") or ""):
                newest[key] = row
    kept = {row["id"] for row in newest.values()}
    return [row for row in listings if row.get("open_to") != "remote" or row["id"] in kept]


def role_id(source_id: str) -> str:
    """Stable across syncs, so a saved role still points at the same listing tomorrow."""
    return hashlib.sha256(source_id.encode()).hexdigest()[:16]


def company_entry(company: dict, rank: int, logo: str | None) -> dict:
    return {
        "id": slugify(company["name"]),
        "name": company["name"],
        "description": company.get("description", ""),
        "industry": company["industry"],
        "location": company.get("location", ""),
        "size": "",
        "rank": rank,
        "is_top": True,
        "is_verified": False,
        "profile_url": None,
        "logo": logo,
        "stage": company.get("stage", ""),
        "founded": None,
        "funding": "",
        "mission": "",
        "investors": "",
        "perks": "",
        "website": company["website"],
        # set for companies whose roles are only listed on their own site
        "careers_url": company.get("careers_url", ""),
    }


def listing_entry(role: Role, company_id: str, today: str, region: Region = UK, open_to: str = "") -> dict:
    location = role.location
    if open_to == "local":
        # a role also offered elsewhere shows only its Mauritius office
        location = "; ".join(p for p in location.split("; ") if classify.MU_PLACES.search(p)) or location
        if "mauritius" not in location.lower():
            location = f"{location}, {region.country}" if location else region.country
    # "Rs" alone also means Indian or Pakistani rupees, so a remote role must say MUR
    pay_text = role.description if open_to != "remote" or "MUR" in role.description else ""
    entry = {
        "id": role_id(role.source_id),
        "job_title": role.title[:255],
        "description": shorten(" ".join(role.description.split())),
        "category": classify.work_type(role.title, role.department),
        "seniority": classify.seniority(role.title, region),
        # posted pay; estimated later in `build` for roles that state none
        "salary": role.salary or salary.from_text(pay_text, region),
        "region": location[:255],
        "arrangement": "Remote" if open_to == "remote" else classify.arrangement(role),
        "premium": False,
        "application_url": role.apply_url or role.url,
        "posted_at": role.posted_at.isoformat() if role.posted_at else None,
        "posted_at_is_original": role.posted_at_is_original,
        # it is listed on the employer's own site right now, so it is open
        "verified_at": today,
        "company": company_id,
    }
    if open_to:
        entry["open_to"] = open_to  # "local": a job in Mauritius; "remote": open worldwide
    return entry


def _fetch(company: dict, region: Region = UK) -> tuple[dict, list[Role] | None]:
    if company["ats"] == LINK_ONLY:
        return company, []
    try:
        options = () if region is UK else (region,)
        return company, fetch(company["ats"], company["board"], *options)
    except SourceError as error:
        log.warning("Could not read %s: %s", company["name"], error)
        return company, None


def ensure_logos(store: Store, companies: list[dict], result: Result) -> dict[str, str]:
    """company slug -> logo path on the site. Fetches any logo not already stored."""
    stored = {}
    for key in store.keys(LOGO_PREFIX):
        stem = key[len(LOGO_PREFIX) :].rsplit(".", 1)[0]
        stored[stem] = "/" + key
    for company in companies:
        stem = slugify(company["name"])
        if stem in stored:
            continue
        found = find_logo(company["website"])
        if not found:
            result.missing_logos.append(company["name"])
            continue
        body, extension, _ = found
        key = f"{LOGO_PREFIX}{stem}.{extension}"
        store.write(key, body, CONTENT_TYPES[extension], LOGO_CACHE)
        stored[stem] = "/" + key
        result.new_logos.append(company["name"])
    return stored


def build(
    store: Store, companies: list[dict] | None = None, now: datetime | None = None, workers: int = 8,
    region: Region = UK, estimate_pay: bool = False,
) -> Result:
    companies = companies if companies is not None else load_region_companies(region)
    now = now or datetime.now(timezone.utc)
    today = now.date().isoformat()
    result = Result()

    previous = json.loads(store.read(BOARD_KEY) or b"{}")
    previous_by_company: dict[str, list[dict]] = {}
    if previous.get("version") == FORMAT_VERSION:
        for listing in previous.get("listings", []):
            previous_by_company.setdefault(listing["company"], []).append(listing)
    previous_rows = {row["id"]: row for rows in previous_by_company.values() for row in rows}

    listings: list[dict] = []
    full_descriptions: dict[str, tuple[str, bytes]] = {}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        company_iterator = iter(companies)
        # Limit finished results waiting behind a slow careers site. Each source can
        # return a large board, even if only a few listings are eligible in the UK.
        pending = deque(pool.submit(_fetch, company, region) for company in islice(company_iterator, workers))
        while pending:
            company, roles = pending.popleft().result()
            next_company = next(company_iterator, None)
            if next_company is not None:
                pending.append(pool.submit(_fetch, next_company, region))
            company_id = slugify(company["name"])
            if roles is None:
                listings += previous_by_company.get(company_id, [])
                result.kept.append(company["name"])
                continue
            # a site that names no work location: keep only ads from the named employing company
            entity = company.get("hiring_entity", "")
            for role in roles:
                if not role.title or not (role.apply_url or role.url):
                    continue
                if entity and entity not in " ".join(role.description.split()):
                    result.skipped += 1
                    continue
                open_to = classify.mauritius(role) if region is MU else ""
                if not (open_to if region is MU else classify.is_uk(role)):
                    result.skipped += 1
                    continue
                category = classify.category(role.title, role.department, region)
                if not classify.is_engineering(role.title, region, local=open_to == "local") or not category:
                    result.not_engineering += 1
                    result.local_not_engineering += open_to == "local"
                    continue
                listing = listing_entry(role, company_id, today, region, open_to)
                listing["category"] = category
                description = role.description.strip().encode()
                if description:
                    digest = hashlib.sha256(description).hexdigest()
                    listing["description_digest"] = digest
                    full_descriptions[listing["id"]] = (digest, description)
                else:
                    full_descriptions.pop(listing["id"], None)
                    # a busy careers site can list a role without its text: keep the last text
                    # read, and the posted pay found in it, while it is the same job
                    before = previous_rows.get(listing["id"], {}) if region is MU else {}
                    if before.get("description_digest") and before["job_title"] == listing["job_title"]:
                        listing["description"] = before["description"]
                        listing["description_digest"] = before["description_digest"]
                        if not listing["salary"] and not before.get("salary_estimated"):
                            listing["salary"] = before["salary"]
                        # some sites give the real posting date only with the text
                        if not listing["posted_at_is_original"] and before.get("posted_at_is_original"):
                            listing["posted_at"] = before["posted_at"]
                            listing["posted_at_is_original"] = True
                listings.append(listing)

    # the same role can be listed twice by one company; keep one
    unique = list({listing["id"]: listing for listing in listings}.values())
    # a company listed only for its remote roles appears while it has one
    with_roles = {listing["company"] for listing in unique}
    companies = [c for c in companies if not c.get("remote_only") or slugify(c["name"]) in with_roles]
    logos = ensure_logos(store, companies, result)

    rank_by_industry: dict[str, int] = {}
    entries = {}
    for company in companies:
        rank = rank_by_industry[company["industry"]] = rank_by_industry.get(company["industry"], 0) + 1
        stem = slugify(company["name"])
        entries[company["name"]] = company_entry(company, rank, logos.get(stem))

    if region is MU:
        unique = collapse_remote(unique)

    # newest first; roles without a posting date go last
    unique.sort(key=lambda row: row.get("posted_at") or "", reverse=True)
    industry = {entry["id"]: entry["industry"] for entry in entries.values()}
    for row in unique:
        if row.get("salary_estimated") or not row["salary"]:
            # Mauritius: only on request, and never for a worldwide role, whose pay is not
            # Mauritian pay. An estimate kept from an earlier sync is dropped too.
            row["salary"] = ""
            if region is UK or estimate_pay and row.get("open_to") == "local":
                row["salary"] = salary.estimate(
                    row["seniority"], row["category"], row["company"], industry.get(row["company"], ""),
                    row["region"], market=region, title=row["job_title"],
                )
            row["salary_estimated"] = bool(row["salary"])
        else:
            row["salary_estimated"] = False
    result.roles = len(unique)
    previous_ids = {row["id"] for rows in previous_by_company.values() for row in rows}
    previous_digests = {
        row["id"]: row.get("description_digest")
        for rows in previous_by_company.values() for row in rows
    }

    def publish_description(item: tuple[str, tuple[str, bytes]]) -> None:
        job_id, (digest, description) = item
        if digest != previous_digests.get(job_id):
            store.write(
                f"data/job-details/{job_id}-{digest}.txt", description,
                "text/plain; charset=utf-8", "public, max-age=31536000, immutable",
            )

    # Upload the referenced content before publishing the feed. Existing pages can keep
    # using the previous digest if this run fails or their feed is still cached.
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for _ in pool.map(publish_description, full_descriptions.items()):
            pass

    board = {
        "version": FORMAT_VERSION,
        # only the Mauritius board says which it is; its site refuses a board that does not
        **({} if region is UK else {"region": region.code}),
        "generated_at": now.isoformat(),
        "companies": list(entries.values()),
        "listings": unique,
        "added_ids": [row["id"] for row in unique if row["id"] not in previous_ids],
    }
    store.write(
        BOARD_KEY,
        json.dumps(board, ensure_ascii=False, separators=(",", ":")).encode(),
        "application/json",
        BOARD_CACHE,
    )
    return result
