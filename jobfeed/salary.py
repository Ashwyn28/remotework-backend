"""Salaries for the board: the posted range where a role states one, an estimate where it doesn't.

Most careers sites leave pay out of their API, but many roles state it in the description
("Salary: £60,000 – £90,000"). `from_text` reads that. For the rest, `estimate` gives a
typical London-market range for the role's level, adjusted for how the employer pays and
where the role is. Estimates are marked as such on the board, never shown as posted pay.
"""
from __future__ import annotations

import re

from . import classify
from .regions import MU, UK, Region

LOW, HIGH = 15_000, 500_000  # plausible annual base pay in pounds

_AMOUNT = r"£\s?(\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)\s?(k\b|K\b)?"
_RANGE = re.compile(_AMOUNT + r"\s*(?:-|–|—|to)\s*" + _AMOUNT)
_SINGLE = re.compile(_AMOUNT)
# a lone figure counts only when the text around it says it is pay
_PAY_WORDS = re.compile(r"\b(salary|base|compensation|pay|per annum|p\.?a\.?|annual|package|up to|starting)\b", re.I)
# funding rounds, revenue and the like
_NOT_PAY = re.compile(r"^\s?(m|bn|million|billion)\b", re.I)


def _pounds(number: str, k: str | None) -> float:
    value = float(number.replace(",", ""))
    return value * 1000 if k else value


def text(low: float, high: float | None = None) -> str:
    """'£60k – £90k' (or '£60k' when there is one figure)."""
    parts = [f"£{round(v / 1000):g}k" for v in (low, high) if v]
    return " – ".join(dict.fromkeys(parts))


def from_text(description: str, market: Region = UK) -> str:
    """The posted salary in a job description, or '' when it states none in the market's
    currency (pounds a year for the UK, rupees a month for Mauritius)."""
    if market is MU:
        return _rupees_from_text(description)
    for match in _RANGE.finditer(description):
        if _NOT_PAY.match(description[match.end() :]):
            continue
        low = _pounds(match.group(1), match.group(2) or match.group(4))
        high = _pounds(match.group(3), match.group(4))
        if LOW <= low <= high <= HIGH:
            return text(low, high)
    for match in _SINGLE.finditer(description):
        if _NOT_PAY.match(description[match.end() :]):
            continue
        around = description[max(0, match.start() - 60) : match.end() + 30]
        value = _pounds(match.group(1), match.group(2))
        if LOW <= value <= HIGH and _PAY_WORDS.search(around):
            return text(value)
    return ""


# Typical base pay for an engineering role at a London tech company, in £k.
BASE = {
    "junior": (40, 55),
    "mid": (65, 85),
    "senior": (85, 110),
    "staff": (110, 145),
    "manager": (100, 135),
}

# Employers known to pay well above (or a little below) that market.
QUANT = {
    "jane-street", "hudson-river-trading", "jump-trading", "optiver", "imc-trading",
    "tower-research-capital", "xtx-markets", "qube-research-technologies", "squarepoint-capital",
    "point72", "man-group", "winton", "flow-traders", "b2c2", "wintermute",
}
TOP_PAYERS = {
    "openai", "anthropic", "cognition", "cursor", "perplexity", "scale-ai", "isomorphic-labs",
    "databricks", "stripe", "palantir", "anduril", "helsing", "waymo", "airbnb", "snowflake",
    "coinbase", "ramp", "plaid", "robinhood", "figma", "notion", "datadog", "mongodb", "wiz",
    "roblox", "epic-games", "pinterest", "reddit", "spotify", "elevenlabs", "sierra", "glean",
    "decagon", "replit", "harvey", "modal", "poolside", "incidentio", "linear", "vercel",
}
INDUSTRY = {
    "magnificent-7": 1.3,
    "ai": 1.25,
    "consumer": 0.95,
    "climate-and-energy": 0.95,
    "health-and-life-sciences": 0.95,
}


def _company_factor(company: str, industry: str) -> float:
    if company in QUANT:
        return 1.6
    if company in TOP_PAYERS:
        return 1.5
    return INDUSTRY.get(industry, 1.0)


def _place_factor(region: str) -> float:
    lowered = region.lower()
    if "london" in lowered:
        return 1.0
    if "remote" in lowered:
        return 0.95
    return 0.85


def _round5(value: float) -> int:
    return int(5 * round(value / 5))


# --- Mauritius ----------------------------------------------------------------------------
# Rupees a month.

MUR_LOW, MUR_HIGH = 10_000, 600_000  # plausible monthly base pay

# "60,000", "60 000", "60000" or "60k"
_NUMBER = r"(\d{1,3}(?:(?:,|[ \u00a0\u202f])\d{3}(?!\d))+|\d+(?:\.\d+)?)\s?([kK]\b)?"
_CURRENCY = r"(?:\bRs\.?|\bMUR)"
_TO = r"\s*(?:-|–|—|to|and)\s*"
_MUR_RANGES = (
    re.compile(_CURRENCY + r"\s?" + _NUMBER + _TO + r"(?:" + _CURRENCY + r"\s?)?" + _NUMBER),
    re.compile(r"(?<![\d,.])" + _NUMBER + _TO + _NUMBER + r"\s?MUR\b"),
)
_MUR_SINGLE = re.compile(_CURRENCY + r"\s?" + _NUMBER)
_YEARLY = re.compile(r"\b(per annum|per year|a year|yearly|annual(ly)?|p\.a\.?|/ ?year)", re.I)
_OTHER_PERIOD = re.compile(r"\b(per|a) (day|hour|week)\b|\b(daily|hourly|weekly)\b|/ ?(day|hour|hr)\b", re.I)
_MONTHLY = re.compile(r"\b(per month|a month|monthly|p\.m\b)|/ ?month", re.I)
_MUR_PAY_WORDS = re.compile(r"\b(salary|basic|remuneration|pay|wage)\b", re.I)
_NOT_SALARY = re.compile(r"\b(allowance|bonus|refund|voucher|insurance|budget|loan|cover)\b", re.I)
# "Rs 20,000 transport allowance": the words after the figure say what it is
_NOT_SALARY_AFTER = re.compile(
    r"^\s*(?:(?:per month|monthly)\s+)?(?:(?:transport|performance|petrol|travel|meal)\s+)?"
    r"(allowance|bonus|refund|voucher|insurance|budget|loan|cover)\b",
    re.I,
)
# these say nothing about the period of the pay
_ANNUAL_OTHER = re.compile(r"\bannual(ly)? (leave|bonus|review|increment)s?\b", re.I)
_CLAUSE_END = re.compile(r"[.!?;](?=\s)|[;\n]")


def rupees(low: float, high: float | None = None) -> str:
    """'Rs 60k – Rs 90k' a month (or 'Rs 60k' when there is one figure)."""
    parts = [f"Rs {round(v / 1000, 1):g}k" for v in (low, high) if v]
    return " – ".join(dict.fromkeys(parts))


def rupees_from_range(low, high, interval: str = "") -> str:
    """Structured pay from a careers site, converted to rupees a month."""
    values = [float(v) for v in (low, high) if v]
    lowered = interval.lower()
    if "year" in lowered or "annual" in lowered:
        values = [v / 12 for v in values]
    elif lowered and "month" not in lowered:
        return ""
    if not values or not all(MUR_LOW <= v <= MUR_HIGH for v in values):
        return ""
    return rupees(*values)


def _last(pattern: re.Pattern, value: str) -> int:
    return max((found.start() for found in pattern.finditer(value)), default=-1)


def _monthly(description: str, match: re.Match, values: list[float]) -> str:
    """The figures as monthly pay. The words in the same clause must say they are pay (a pay
    word or a period, or the figures stand alone on their line) and nothing else."""
    tail = description[match.end() : match.end() + 40]
    if _NOT_PAY.match(tail) or _NOT_SALARY_AFTER.match(tail):
        return ""
    before = _ANNUAL_OTHER.sub(" ", _CLAUSE_END.split(description[max(0, match.start() - 60) : match.start()])[-1])
    after = _ANNUAL_OTHER.sub(" ", _CLAUSE_END.split(tail[:30])[0])
    around = before + " " + after
    if _OTHER_PERIOD.search(around) or _last(_NOT_SALARY, before) > _last(_MUR_PAY_WORDS, before):
        return ""
    line_start = description.rfind("\n", 0, match.start()) + 1
    line_end = description.find("\n", match.end())
    rest = description[line_start : match.start()] + description[match.end() : len(description) if line_end < 0 else line_end]
    stands_alone = not rest.strip(" \t:-–—•*()")
    if not (stands_alone or _MUR_PAY_WORDS.search(before) or _MONTHLY.search(around) or _YEARLY.search(around)):
        return ""
    if _YEARLY.search(around) and not _MONTHLY.search(after):
        values = [v / 12 for v in values]
    if not all(MUR_LOW <= v <= MUR_HIGH for v in values) or values != sorted(values):
        return ""
    return rupees(*values)


def _amount(number: str, k: str | None) -> float:
    return _pounds(re.sub(r"\s", "", number), k)


def _rupees_from_text(description: str) -> str:
    for pattern in _MUR_RANGES:
        for match in pattern.finditer(description):
            low = _amount(match.group(1), match.group(2) or match.group(4))
            high = _amount(match.group(3), match.group(4))
            found = _monthly(description, match, [low, high])
            if found:
                return found
    for match in _MUR_SINGLE.finditer(description):
        before = _CLAUSE_END.split(description[max(0, match.start() - 50) : match.start()])[-1]
        if not _MUR_PAY_WORDS.search(before):
            continue
        found = _monthly(description, match, [_amount(match.group(1), match.group(2))])
        if found:
            return found
    return ""


# Monthly pay in Mauritius, in thousands of rupees, taken from published guides (each page
# read 2026-12-30). These bands are weakly sourced: general articles about the market, not
# employer data or a salary survey, and they disagree widely. The board therefore shows them
# only when a sync asks for it (`--estimate-pay`). There is no band for managers.
#
# jobs.mu, "Salary Guide Mauritius 2026", the lower and more detailed of the two:
#   https://www.jobs.mu/advice/salary-guide-mauritius-2026-what-you-should-be-earning-by-industry/
#   "Junior Developer 25,000 - 40,000", "Mid-Level Developer 45,000 - 70,000",
#   "Senior Developer / Architect 80,000 - 150,000+", "IT Support / Systems Administrator
#   20,000 - 40,000"
# Nucamp's 2026 article puts developers higher (junior 30-38k, mid 65-95k, senior/lead 120-180k):
#   https://www.nucamp.co/blog/cost-of-living-vs-tech-salaries-in-mauritius-in-2026-can-you-actually-afford-it
BASE_MU = {
    "junior": (25, 40),
    "mid": (45, 70),
    "senior": (80, 150),
    "staff": (80, 150),  # leads and architects: the "Senior Developer / Architect" line
}
# support and administration pay less than development (jobs.mu, the line quoted above)
IT_SUPPORT_MU = (20, 40)
IT_SUPPORT_TITLE = re.compile(
    r"\b(IT (support|officer|technician|help ?desk|operations)|help ?desk|(systems?|network) (administrator|operator)|"
    r"microsoft 365 administrator|technicien informatique)\b|\badministrat(eur|rice) (syst|r[ée]seau)",
    re.I,
)


def estimate(
    seniority: str, category: str, company: str, industry: str, region: str, market: Region = UK,
    title: str = "",
) -> str:
    """A typical range for the role, e.g. '£80k – £105k' (rupees a month for Mauritius), or
    '' where there is no published figure for it."""
    if market is MU:
        # no employer or industry adjustment: there is no evidence to base one on
        if seniority in ("junior", "mid", "senior") and IT_SUPPORT_TITLE.search(title):
            band = IT_SUPPORT_MU
        else:
            band = BASE_MU.get(seniority) if classify.pay_estimable(title) else None
        return rupees(band[0] * 1000, band[1] * 1000) if band else ""
    low, high = BASE.get(seniority, BASE["mid"])
    factor = _company_factor(company, industry) * _place_factor(region)
    if category not in ("engineering", "data"):
        factor *= 0.85
    return text(_round5(low * factor) * 1000, _round5(high * factor) * 1000)
