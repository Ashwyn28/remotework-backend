"""Pure rules that place an imported role on the board: where it is, what kind of work, how senior."""
from __future__ import annotations

import re

from typing import TYPE_CHECKING

from .regions import MU, UK, Region

if TYPE_CHECKING:  # sources imports this module
    from .sources import Role

UK_PLACES = re.compile(
    r"\b(united kingdom|uk|u\.k\.|great britain|england|scotland|wales|northern ireland|london|"
    r"manchester|edinburgh|glasgow|bristol|cambridge|oxford|leeds|cardiff|belfast|birmingham|"
    r"newcastle|brighton|reading|sheffield|nottingham|liverpool)\b",
    re.I,
)
UK_COUNTRIES = {"united kingdom", "uk", "gb", "gbr", "great britain"}
# remote roles open to someone living in the UK
REMOTE_REGIONS = re.compile(r"\b(emea|europe|european|worldwide|global|anywhere)\b", re.I)


def is_uk(role: Role) -> bool:
    """True when someone based in the UK could do this role."""
    if role.country.strip().lower() in UK_COUNTRIES:
        return True
    if UK_PLACES.search(role.location):
        return True
    return role.workplace == "remote" and bool(REMOTE_REGIONS.search(role.location))


# --- Mauritius ------------------------------------------------------------------------------
# Names that only mean Mauritius. Phoenix, Moka, Rose Hill, Grand Bay, Flacq or Cybercity are
# also places elsewhere, so they never count alone: they need one of these, or the careers
# site saying the role's country is Mauritius.
MU_PLACES = re.compile(
    r"\b(mauritius|mauritian|[iî]le maurice|[eé]b[eè]ne|port[- ]louis|quatre[- ]bornes|curepipe|vacoas|"
    r"plaines? wil+hems?|beau[- ]bassin|pointe[- ]aux[- ]sables)\b",
    re.I,
)
MU_COUNTRIES = {"mauritius", "mu", "mus"}
# the country itself, which no other country field can overrule
MU_NAMED = re.compile(r"\b(mauritius|mauritian|[iî]le maurice)\b", re.I)
# "Europe, the Middle East or Africa" goes on to include Mauritius. Only a wider region on
# the same line does: "the US (anywhere)" is still the US.
_NOT_WIDER = (
    r"(?!(?:[ \t]|[,/&()]|\b(?:or|and|the|Middle East|Asia|Europe|UK|Americas|APAC)\b)*"
    r"\b(?:Africa|EMEA)\b)"
)
# a remote job whose text says where its holder must live
_ELSEWHERE = (
    r"(?:the )?(?:EU|European Union|EEA|UK|United Kingdom|US|U\.S\.|USA|United States|Europe|Canada|Americas)"
    r"(?![\w])(?! (?:or|and) )(?: (?:region|time ?zones?))?" + _NOT_WIDER
)
_MUST_LIVE = r"(?:located|based|resident|residing|reside|live|living) (?:in|within) "
RESIDENCY = re.compile(
    rf"\b(?:must|need to|needs to|required to|have to|should|you are|you're|you’re) (?:be )?(?:currently )?{_MUST_LIVE}{_ELSEWHERE}"
    rf"|^[^\w\n]*{_MUST_LIVE}{_ELSEWHERE}[^\w\n]*$",
    re.I | re.M,
)
# remote roles someone in Mauritius can do: the location must say so
WORLD_WORDS = re.compile(r"\b(worldwide|world[- ]wide|global(ly)?|anywhere)\b", re.I)
OPEN_WORDS = re.compile(r"\b(worldwide|world[- ]wide|global(ly)?|anywhere|emea|africa)\b", re.I)
# "EMEA; United Kingdom; Germany" reads as hiring in those countries, not anywhere in EMEA
_EMEA_COUNTRIES = re.compile(
    r"\b(uk|united kingdom|england|ireland|germany|france|netherlands|spain|portugal|italy|poland|sweden|"
    r"denmark|norway|finland|switzerland|austria|belgium|romania|serbia|greece|israel|london|berlin|paris|"
    r"amsterdam|dublin|madrid|lisbon|stockholm|warsaw)\b",
    re.I,
)
REMOTE_WORDS = re.compile(r"\b(remote(ly)?|home[- ]based|anywhere|distributed|work from home)\b", re.I)
# words that can sit beside those without tying the role to a country; anything else does
_FILLER = re.compile(
    r"\b(remote(ly)?|first|friendly|fully|home|based|work(ing)?|from|anywhere|worldwide|world|wide|global(ly)?|"
    r"in|the|any|location|country|emea|europe(an)?|middle east|africa|americas?|amer|apac|asia|latam|"
    r"and|or|of|across|time[- ]?zones?|regions?|distributed|only)\b|100%|[^\w]|_",
    re.I,
)
_RESTRICTED_TITLE = re.compile(r"\b(us|usa|u\.s\.|uk|europe|eu|americas|apac|latam)[- ](only|based)\b", re.I)


def _open_to_remote(role: Role) -> bool:
    if role.workplace in ("hybrid", "onsite") or _RESTRICTED_TITLE.search(role.title):
        return False
    if role.workplace != "remote" and not REMOTE_WORDS.search(role.location):
        return False
    # "Africa" and "EMEA" count; "South Africa" or "Anywhere in the US" leave a word over
    open_parts = [
        part for part in re.split(r"[;|/]|\bor\b", role.location, flags=re.I)
        if OPEN_WORDS.search(part) and not _FILLER.sub("", part)
    ]
    if any(WORLD_WORDS.search(part) for part in open_parts):
        return True
    return bool(open_parts) and not _EMEA_COUNTRIES.search(role.location)


def mauritius(role: Role) -> str:
    """"local" for a job in Mauritius, "remote" for a remote one open to people there, else ""."""
    country = role.country.strip().lower()
    if country in MU_COUNTRIES or MU_NAMED.search(role.location):
        return "local"
    # a town name alone is overruled by a site saying the role is in another country
    if not country and MU_PLACES.search(role.location):
        return "local"
    return "remote" if _open_to_remote(role) and not RESIDENCY.search(role.description) else ""


def arrangement(role: Role) -> str:
    """Display text the frontend reads as a work mode: 'Remote', 'Hybrid' or 'On-site'."""
    if role.workplace == "remote":
        return "Remote"
    if role.workplace == "hybrid":
        return "Hybrid"
    if role.workplace == "onsite":
        return "On-site"
    return ""


# Checked in order; the first rule that matches wins.
WORK_RULES = [
    ("design", re.compile(r"\b(designer|design lead|head of design|ux|ui/ux|user research)", re.I)),
    (
        "data",
        re.compile(
            r"\b(data|analytics|(product|bi|business intelligence|insights?|quantitative|quant) analyst|"
            r"machine learning|ml|ai engineer|research (scientist|engineer)|applied scientist|scientist|"
            r"statistician)\b",
            re.I,
        ),
    ),
    ("product", re.compile(r"\b(product (manager|owner|lead|director|operations)|head of product|vp,? product)", re.I)),
    (
        "sales",
        re.compile(
            r"\b(sales|account (executive|manager|director|partner)|business development|customer success|"
            r"partnerships?|go[- ]to[- ]market|gtm)\b",
            re.I,
        ),
    ),
    ("marketing", re.compile(r"\b(marketing|growth|brand|content|communications|social media|seo|events)\b", re.I)),
    (
        "engineering",
        re.compile(
            r"\b(engineer|engineering|developer|software|sre|devops|architect|infrastructure|"
            r"backend|frontend|full[- ]?stack|mobile|ios|android|qa|test)\b",
            re.I,
        ),
    ),
    # recognisably non-technical titles, so a team's department ("Engineering") cannot pull them in
    (
        "operations",
        re.compile(
            r"\b(procurement|finance|financial|accountant|accounting|payroll|tax|treasury|legal|counsel|"
            r"lawyer|paralegal|recruit\w*|talent|people|hr|workplace|office|facilities|executive assistant|"
            r"compliance|risk|grc|audit|operations|analyst|chief of staff)\b",
            re.I,
        ),
    ),
]


def work_type(title: str, department: str = "") -> str:
    for slug, pattern in WORK_RULES:
        if pattern.search(title):
            return slug
    for slug, pattern in WORK_RULES:
        if department and pattern.search(department):
            return slug
    return "operations"


# "Manager" in these titles names an individual role, not a people manager.
IC_MANAGER = re.compile(
    r"\b(product|account|program|programme|project|partner|partnerships|customer success|success|"
    r"marketing|community|campaign|content|relationship|territory|category|brand|events?) manager\b",
    re.I,
)
PEOPLE_MANAGER = re.compile(r"\bmanager\b", re.I)

SENIORITY_RULES = [
    ("junior", re.compile(r"\b(intern|internship|graduate|grad|apprentice|junior|entry[- ]level|associate engineer)\b", re.I)),
    (
        "manager",
        re.compile(
            r"\b(head of|director|vp|vice president|chief|cto|cfo|ceo|"
            r"(engineering|data|design|analytics|people|team|delivery) manager|manager,? (engineering|data))\b",
            re.I,
        ),
    ),
    ("staff", re.compile(r"\b(staff|principal|distinguished|lead|architect)\b", re.I)),
    ("manager", re.compile(r"\b(senior|general|regional|country) manager\b", re.I)),
    ("senior", re.compile(r"\b(senior|sr\.?|snr)\b", re.I)),
]


FRENCH_JUNIOR = re.compile(r"\b(stagiaire|d[ée]butante?)\b", re.I)
# Mauritian firms' grade below manager, and an aide to a senior
_ASSISTANT_GRADE = re.compile(r"\bassistant (\w+ )?manager\b|\bassistant to (the )?(senior|manager)\b", re.I)


def seniority(title: str, region: Region = UK) -> str:
    if region is MU and FRENCH_JUNIOR.search(title):
        return "junior"
    if region is MU and _ASSISTANT_GRADE.search(title):
        return "mid"
    for level, pattern in SENIORITY_RULES:
        if level == "senior" and PEOPLE_MANAGER.search(IC_MANAGER.sub("", title)):
            return "manager"  # "Senior Machine Learning Manager" manages people
        if pattern.search(title):
            return level
    if PEOPLE_MANAGER.search(IC_MANAGER.sub("", title)):
        return "manager"
    return "mid"


# --- Engineering focus ------------------------------------------------------------------------
# The board lists engineering roles only: software, data and ML engineering, infrastructure,
# security, hardware, QA and engineering leadership.

ENGINEERING_TITLE = re.compile(
    r"\b(engineer(ing)?s?|developer|programmer|sre|devops|devsecops|architect|swe|cto|"
    r"machine learning|ml ops|mlops|data scien\w*|research scientist|applied scientist|"
    r"security (analyst|researcher)|penetration tester|tech lead|technical lead)\b",
    re.I,
)
# engineering words in titles whose job is selling, supporting, hiring or administering
NOT_ENGINEERING = re.compile(
    r"\b(sales|pre-?sales|solutions?|customer|support|field|account|recruit\w*|talent|sourcer|"
    r"marketing|finance|legal|counsel|people|hr|payroll|executive assistant|assistant to|"
    r"coordinator|office|facilities|partnerships?|business development|community|content|"
    r"writer|enablement|evangelist|advocate|implementation|onboarding|professional services|"
    r"consultant|bid|commercial|business developer|"
    # coordinating or owning a product rather than building it
    r"(project|program|programme|product|delivery|release) (manager|owner|lead|director))\b",
    re.I,
)


# Mauritian employers often advertise in French
FRENCH_ENGINEERING_TITLE = re.compile(r"\b(d[ée]veloppeu(r|se)|ing[ée]nieure?)\b", re.I)


# A title naming the building job itself. Mauritian consultancies add the team around it
# ("Software Engineer - Finance transformation"), which the exclusions below would read as
# a finance or consulting job.
BUILDER_TITLE = re.compile(
    r"(?<![\w])(software|full[- ]?stack|\.net|java|back[- ]?end|front[- ]?end) (engineer|developer)\b|\(\w+ engineer\)",
    re.I,
)
# Technical build-and-run jobs in Mauritius that the engineering words miss. Call-centre
# "agent" and "customer service" titles are not here.
IT_TITLE = re.compile(
    r"\b((network|systems?|database|server|infrastructure|cloud|microsoft 365) (administrator|operator|implementer)|"
    r"IT (officer|technician|support|help ?desk|operations|infrastructure|applications?|manager)|head of IT|help ?desk technician|"
    r"field service engineer|(customer|cyber) ?security operations?|(IT|core|cloud) infrastructure consultant|data (analyst|architecture)|"
    r"devops consultant|SOC analyst|DBA|technical support (engineer|technician)|"
    r"cyber ?security|cyber transformation|information security|vapt|qa (tester|analyst)|test analyst|"
    r"(software|test|automation) tester|(smart|process) automation|"
    r"technicien(ne)? informatique|(ing[ée]nieure?|technicien(ne)?) (de |en )?support|"
    r"analyste de donn[ée]es|testeur|cybers[ée]curit[ée])\b|"
    r"\badministrat(eur|rice) (syst[èe]mes?|r[ée]seaux?)|"
    r"\b(consultant|manager)\b.*\bcloud\b|\bcloud\b.*\b(consultant|manager|transformation)\b",
    re.I,
)
# the same words in a title about selling, hiring, auditing, money or looking after clients
_NOT_IT = re.compile(
    r"\b(sales|commercial|recruit\w*|talent|marketing|audit\w*|finance|financial|payroll|compliance|"
    r"accounting|customer(?! security operation)|kitchen|(project|program|programme|product|delivery|relationship|account) manager)\b",
    re.I,
)


# the only Mauritius titles a pay guide can speak for: building software, data and infrastructure
_PAY_WORK = re.compile(
    r"(?<![\w])(software|developer|d[ée]veloppeu(r|se)|programmer|full[- ]?stack|back[- ]?end|front[- ]?end|"
    r"\.net|java|data (engineer|scien\w*)|machine learning|ml ?ops|devops|devsecops|sre|site reliability|"
    r"cloud|infrastructure|platform|network|systems?|database|security|automation|qa|test)(?![\w])",
    re.I,
)
_NO_PAY_WORK = re.compile(r"\b(consult\w*|support|help ?desk)\b", re.I)


def pay_estimable(title: str) -> bool:
    """True when a Mauritius role may be given an estimated range: an engineering title in its
    own right (not one admitted only as an IT job) about software, data or infrastructure, and
    neither support nor consulting."""
    return bool(is_engineering(title, MU) and _PAY_WORK.search(title) and not _NO_PAY_WORK.search(title))


def category(title: str, department: str = "", region: Region = UK) -> str:
    """The kind of work. The Mauritius board has only "engineering" and "data"; "" there means
    a design, marketing or sales job that merely mentions developers."""
    found = work_type(title, department)
    if region is not MU or found == "data":
        return found
    if found in ("design", "marketing", "sales") and not re.search(r"\bengineer(ing)?\b", title, re.I):
        return ""
    return "engineering"


def is_engineering(title: str, region: Region = UK, local: bool = False) -> bool:
    """True for engineering roles; the board shows nothing else. For a job in Mauritius
    (`local`), IT build-and-run titles count too."""
    if region is MU and BUILDER_TITLE.search(title):
        return True
    if region is MU and local and IT_TITLE.search(title) and not _NOT_IT.search(title):
        return True
    found = ENGINEERING_TITLE.search(title) or region is MU and FRENCH_ENGINEERING_TITLE.search(title)
    return bool(found) and not NOT_ENGINEERING.search(title)
