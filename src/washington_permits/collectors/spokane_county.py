"""Issued new-building permits from Spokane County's public ArcGIS workbook."""

from __future__ import annotations

from datetime import date, datetime, timedelta
import hashlib
import re
from urllib.parse import urljoin, urlsplit
from zoneinfo import ZoneInfo

import requests

from ..classify import COMMERCIAL, EXCLUDE, MULTI
from ..models import Permit
from .base import CollectionResult, new_session


ITEM_ID = "3fcb39ac614d41af9fd22b87af8ff245"
ITEM_URL = f"https://www.arcgis.com/home/item.html?id={ITEM_ID}"
DOWNLOAD_URL = f"https://www.arcgis.com/sharing/rest/content/items/{ITEM_ID}/data"
SOURCE_NAME = "Spokane County GIS Building and Planning Permits (CC BY)"
COUNTY = "Spokane County"
COUNTY_NOTE = "Status-confirmed county issue dates in the last 120 days. Unambiguous new-building work only."
OLE_SIGNATURE = bytes.fromhex("d0cf11e0a1b11ae1")
MAX_BYTES = 20_000_000
ID_PATTERN = re.compile(r"[A-Z][A-Z0-9-]{4,39}", re.ASCII | re.IGNORECASE)
DAY_PATTERN = re.compile(r"\d{4}-\d{2}-\d{2}", re.ASCII)
REDIRECT_PATH = re.compile(rf"/itemdata/[a-f0-9]{{32}}/{ITEM_ID}/BuildingAndPlanningPermits\.xls", re.I)
FIELDS = (
    "Issued Date", "Final Date", "Permit Number", "Status", "Project Description",
    "Site Address", "Permit Type", "Jurisdiction",
)
TYPES = {
    "residential new single-family dwelling": "Single Family",
    "residential dwelling/garage - one sfd": "Single Family",
    "residential new duplex": "Multifamily",
    "commercial new building": "Commercial",
    "commercial building, new": "Commercial",
}
TITLES = {
    "Single Family": "New single-family dwelling",
    "Multifamily": "New multifamily building",
    "Commercial": "New commercial building",
}
COMBINED_TYPE = "commercial/multi family new building"
GENERIC_DWELLING = "residential new dwelling"
# Only a single duplex scope followed by known garage, utility and plat annotations.
# A townhouse, a project total, a single side or a mixed scope has no implied count.
COUNTY_DUPLEX = re.compile(
    r"(?:(?:construct )?new |two[- ]family dwelling[- ]+)?duplex"
    r"(?: (?:w/ *|with )(?:attached )?garages?)?"
    r"(?:[, -]+(?:electric(?: heat)?|elec?))?"
    r"(?:[ ,;-]+(?:\(?gsl[ #]*\d+#?\)?|\d+# gsl|(?:spokane county )?final short plat sp-\d+-\d+"
    r"|lt\d*/blk\d*|(?:block|lot|lt) \d+))*",
    re.I,
)
SINGLE_DESCRIPTION = re.compile(r"\b(?:sfd|sfr|(?:single|one)[- ]family)\b", re.I)
NEW_SINGLE_DESCRIPTION = re.compile(
    r"\bnew\s+(?:(?:single|one)[- ]family\s+(?:dwelling|residence|home)|sfd|sfr)\b", re.I,
)
SINGLE_CONFLICT = re.compile(r"\b(?:adu|accessory dwelling|manufactured|mobile home)\b", re.I)
ONE_UNIT = re.compile(r"0*1\s*[- ]?unit", re.I)
DEMOLISH = re.compile(r"\b(?:demolish(?:ed|es|ing)?|tear[- ]down)\b", re.I)
COUNTY_PRIMARY_DWELLING_WITH_GARAGE = re.compile(
    r"^(?:(?:new\s+)?(?:single|one)[ -]family\s+(?:dwelling|residence|home)\s+w/(?:attached\s+)?garage"
    r"|single[ -]family dwelling with attached rv bay and garage"
    r"|new single[ -]family residence with crawl space, covered patio, garage"
    r"|new sfr (?:w/\s*attached garage|-\s*\d+ sq ft\s*-\s*garage \d+ sq ft))\b",
    re.I,
)
COUNTY_ACCESSORY_SOLAR = re.compile(r"\b(?:roof(?:top|[ -]mounted) solar|gas-solar)\b", re.I)
COUNTY_MEAD_WORKS_PLAT = re.compile(
    r"(?P<plat>\b(?:final plat of mead works|mead works(?: 1st)?)) addition\b"
    r"(?=,?\s+(?:block|blk)\s*\d+\s*[,;]?\s+(?:lot|lt)\s*\d+\b|\s+pn-\d{4}-\d{2}\b)",
    re.I,
)
COUNTY_FAMILY_SPACING = re.compile(r"\b(single|one)\s*-\s*family\b", re.I)
COUNTY_PLAT_ADDITION = re.compile(
    r"(?P<plat_before_lot>(?:\)\s+|\s+-\s+|\.\s+)(?:[a-z][a-z0-9'-]*\s+){2,7}"
    r"\d+(?:st|nd|rd|th)\s+)addition\b"
    r"(?=\s+(?:phase\s+\d+\s+)?(?:block|blk)\s*\d+\s*[,;]?\s+(?:lot|lt)\s*\d+\b)"
    r"|(?P<plat_after_lot>\b(?:lot|lt)\s*\d+(?:\s*/\s*(?:block|blk)\s*\d+)?[\s,-]+"
    r"(?:[a-z][a-z0-9'-]*\s+){2,7}"
    r"(?:\d+(?:st|nd|rd|th)|first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth)"
    r"\s+)addition\b(?=\s*(?:[.,;(-]|$))",
    re.I,
)


def _open_download(session, url):
    try:
        return session.get(
            url, headers={"Accept-Encoding": "identity"}, timeout=(6, 40),
            stream=True, allow_redirects=False,
        )
    except requests.RequestException:
        raise RuntimeError("Spokane County workbook request failed") from None


def _read_download(response) -> bytes:
    if response.status_code != 200:
        raise RuntimeError(f"Spokane County workbook returned HTTP {response.status_code}")
    content = bytearray()
    try:
        for chunk in response.iter_content(chunk_size=65536):
            content.extend(chunk)
            if len(content) > MAX_BYTES:
                raise ValueError("Spokane County workbook exceeds its size limit")
    except requests.RequestException:
        raise RuntimeError("Spokane County workbook download was interrupted") from None
    expected = response.headers.get("Content-Length")
    if expected and (not expected.isdecimal() or int(expected) != len(content)):
        raise ValueError("Spokane County workbook download length does not match")
    if not content.startswith(OLE_SIGNATURE):
        raise ValueError("Spokane County source did not return the legacy Excel workbook")
    return bytes(content)


def download_workbook(session) -> bytes:
    with _open_download(session, DOWNLOAD_URL) as response:
        if response.status_code not in {301, 302, 303, 307, 308}:
            return _read_download(response)
        redirect = urljoin(DOWNLOAD_URL, response.headers.get("Location", ""))
        target = urlsplit(redirect)
        if ((target.scheme, target.netloc) != ("https", "www.arcgis.com")
                or target.fragment or not REDIRECT_PATH.fullmatch(target.path)):
            raise ValueError("Spokane County workbook redirected outside the expected ArcGIS path")

    with _open_download(session, redirect) as response:
        return _read_download(response)


def _text(value) -> str:
    return " ".join(value.split()) if isinstance(value, str) else ""


def _day(value) -> date | None:
    value = _text(value)
    if not DAY_PATTERN.fullmatch(value):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _category(permit_type: str, description: str, *, county: bool) -> str | None:
    work = permit_type.casefold()
    category = TYPES.get(work)
    if county and (work == GENERIC_DWELLING or category == "Single Family"):
        description = COUNTY_FAMILY_SPACING.sub(r"\1-family", description)
        # A recorded plat's lot and block can be listed alongside the new dwelling scope.
        if work == GENERIC_DWELLING and COUNTY_PRIMARY_DWELLING_WITH_GARAGE.search(description):
            description = COUNTY_MEAD_WORKS_PLAT.sub(r"\g<plat>", description)
            # The County workbook lists roof solar as accessory scope on these new principal buildings.
            description = COUNTY_ACCESSORY_SOLAR.sub("", description)
        description = COUNTY_PLAT_ADDITION.sub(r"\g<plat_before_lot>\g<plat_after_lot>", description)
    excluded = {match.casefold() for match in EXCLUDE.findall(description)}
    if DEMOLISH.search(description):
        excluded.add("demolition")
    # A new dwelling can include demolition of the old house or rooftop solar.
    if excluded and not (
        (category == "Single Family" or work == GENERIC_DWELLING)
        and NEW_SINGLE_DESCRIPTION.search(description)
        and excluded <= {"demo", "demolition", "solar", "photovoltaic"}
    ):
        return None
    multi = any(not ONE_UNIT.fullmatch(match.group()) for match in MULTI.finditer(description))
    if category == "Single Family" and (multi or SINGLE_CONFLICT.search(description)):
        return None
    if work == COMBINED_TYPE:
        if multi:
            return "Multifamily"
        if COMMERCIAL.search(description):
            return "Commercial"
    if work == GENERIC_DWELLING and not SINGLE_CONFLICT.search(description):
        single = bool(SINGLE_DESCRIPTION.search(description))
        if multi and not single:
            return "Multifamily"
        if single and not multi:
            return "Single Family"
    return category


def parse_rows(
    rows, *, today: date, digest: str, jurisdiction: str = COUNTY, note: str = COUNTY_NOTE,
) -> CollectionResult:
    rows = iter(rows)
    headers = tuple(_text(value) for value in next(rows, ()))
    if len(headers) != len(set(headers)) or any(field not in headers for field in FIELDS):
        raise ValueError("Spokane County workbook does not have the expected permit columns")
    columns = tuple(headers.index(field) for field in FIELDS)
    first = today - timedelta(days=SpokaneCountyCollector.lookback_days - 1)
    seen = {}
    permits = {}
    disputed = set()

    for row in rows:
        issue, final, number, status, description, address, work, row_jurisdiction = (
            _text(row[index]) for index in columns
        )
        if row_jurisdiction.casefold() != jurisdiction.casefold():
            continue
        issued = _day(issue)
        finaled = _day(final)
        permit_status = status.casefold()
        # The workbook also populates Issued Date for READY TO ISSUE and IN PROCESS.
        if (
            not issued or not first <= issued <= today
            or permit_status not in {"issued", "reissued", "finaled"}
            or not ID_PATTERN.fullmatch(number)
        ):
            continue
        if permit_status == "finaled" and (not finaled or not issued <= finaled <= today):
            continue

        identity = number.casefold()
        signature = (
            issued, finaled, permit_status, description.casefold(), address.casefold(), work.casefold(),
        )
        if identity in seen:
            if seen[identity] != signature:
                disputed.add(identity)
            continue
        seen[identity] = signature

        category = _category(work, description, county=jurisdiction == COUNTY)
        if not category or not address:
            continue
        duplex = (
            jurisdiction == COUNTY and category == "Multifamily" and work.casefold() == GENERIC_DWELLING
            and COUNTY_DUPLEX.fullmatch(description) is not None
        )
        units = 1 if category == "Single Family" else 2 if duplex else None
        permits[identity] = Permit(
            state="WA", jurisdiction=jurisdiction, permit_number=number, issued_date=issued.isoformat(),
            permit_type=f"{category} / New", building_use=category,
            project_name="New duplex" if duplex else TITLES[category],
            address=address, units=units, status=status,
            source_name=SOURCE_NAME, source_url=ITEM_URL,
            raw={
                "permitclass": category, "permittypedesc": "New",
                "source_permit_type": work, "source_status": status,
                "source_final_date": final if finaled else None,
                "source_workbook_sha256": digest,
                **({"source_unit_basis": "Spokane County Project Description identifies one duplex"} if duplex else {}),
            },
        )

    verified_dates = sorted({signature[0].isoformat() for identity, signature in seen.items() if identity not in disputed})
    if not verified_dates:
        scope = "county-issued" if jurisdiction == COUNTY else f"{jurisdiction} issued"
        raise ValueError(f"Spokane County workbook contains no verifiable recent {scope} permits")
    return CollectionResult(
        jurisdiction, [permit for identity, permit in permits.items() if identity not in disputed], ITEM_URL,
        note + (f" Excluded {len(disputed)} conflicting identities." if disputed else ""),
        observed_count=len(seen) - len(disputed), observed_dates=verified_dates,
    )


def collect_workbook(session, *, today: date | None, parse) -> CollectionResult:
    import xlrd

    data = download_workbook(session)
    workbook = xlrd.open_workbook(file_contents=data, on_demand=True)
    try:
        sheet = workbook.sheet_by_name("Permits")
        if not 2 <= sheet.nrows < 65536:
            raise ValueError("Spokane County workbook is empty or hit the legacy Excel row limit")
        return parse(
            (sheet.row_values(index) for index in range(sheet.nrows)),
            today=today or datetime.now(ZoneInfo("America/Los_Angeles")).date(),
            digest=hashlib.sha256(data).hexdigest(),
        )
    finally:
        workbook.release_resources()


class SpokaneCountyCollector:
    name = COUNTY
    source_url = ITEM_URL
    freshness_days = 14
    lookback_days = 120

    def collect(self, session=None, *, today: date | None = None) -> CollectionResult:
        if session is None:
            with new_session() as session:
                return self.collect(session, today=today)
        return collect_workbook(session, today=today, parse=parse_rows)
