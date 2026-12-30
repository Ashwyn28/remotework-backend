"""The markets the board is built for.

A region tells the careers-site fetchers which country to ask for, and tells the board which
currency pay is in. The UK is the default; its board is built exactly as before.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Region:
    code: str
    country: str  # as shown in location text
    iso2: str
    names: tuple[str, ...]  # lower-case names careers sites use in their location filters
    currency: str
    # ask a site for each role's own page where its list gives no description or date
    job_details: bool = False


UK = Region("uk", "United Kingdom", "GB", ("united kingdom", "uk", "great britain"), "GBP")
MU = Region("mu", "Mauritius", "MU", ("mauritius",), "MUR", job_details=True)
REGIONS = {region.code: region for region in (UK, MU)}
