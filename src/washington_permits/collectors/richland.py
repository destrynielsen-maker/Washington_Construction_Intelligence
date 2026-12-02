"""Recent issued building permits from the City of Richland public permit search."""

from __future__ import annotations

from copy import deepcopy
from datetime import date, datetime, time, timedelta, timezone
import re
from uuid import UUID
from zoneinfo import ZoneInfo

from .base import CollectionResult, new_session
from ..models import Permit


HOST = "https://selfservice.ci.richland.wa.us"
HOME = HOST + "/energov_prod/selfservice/"
CRITERIA_URL = HOME + "api/energov/search/criteria"
SEARCH_URL = HOME + "api/energov/search/search"
PORTAL_HEADERS = {
    "Accept": "application/json",
    "tenantId": "1",
    "tenantName": "RichlandWAProd",
    "Tyler-TenantUrl": "RichlandWAProd",
    "Tyler-Tenant-Culture": "en-US",
}
PACIFIC_TZ = "America/Los_Angeles"
PERMIT_NUMBER = re.compile(r"[A-Z0-9-]{6,40}", re.ASCII | re.IGNORECASE)
NEW_BUILDINGS = {
    ("single family dwelling", "single family dwelling"): "Single Family",
    ("new commercial construction", "new commercial"): "Commercial",
}


def _text(value) -> str:
    return value.strip() if isinstance(value, str) else ""


def _day_start(value: date) -> str:
    return datetime.combine(value, time.min, ZoneInfo(PACIFIC_TZ)).astimezone(timezone.utc).isoformat(
        timespec="milliseconds",
    ).replace("+00:00", "Z")


def _confirm_response(response) -> None:
    if response.status_code != 200:
        response.raise_for_status()
        raise ValueError("unexpected Richland public portal response status")


def _result(response) -> dict:
    _confirm_response(response)
    if len(response.content) > 2_000_000:
        raise ValueError("Richland public portal response exceeds size limit")
    payload = response.json()
    result = payload.get("Result") if isinstance(payload, dict) and payload.get("Success") is True else None
    if not isinstance(result, dict):
        raise ValueError("Richland public portal did not return a successful result")
    return result


def _permit(row: dict, number: str, case_id: str, issued: str) -> Permit | None:
    case_type, work_class = (_text(row.get(field)) for field in ("CaseType", "CaseWorkclass"))
    status = _text(row.get("CaseStatus"))
    category = NEW_BUILDINGS.get((case_type.casefold(), work_class.casefold()))
    if not category or status.casefold() not in {"issued", "complete"}:
        return None
    address = _text(row.get("AddressDisplay")) or _text(row.get("Address"))
    return Permit(
        state="WA", jurisdiction="Richland", permit_number=number, issued_date=issued,
        permit_type=f"{category} / New", building_use=category, project_name=case_type, address=address,
        units=1 if category == "Single Family" else None, status=status,
        source_name="City of Richland EnerGov public permit search", source_url=f"{HOME}#/permit/{case_id}",
        raw={"permitclass": category, "permittypedesc": "New", "source_case_id": case_id,
             "source_case_type": case_type, "source_work_class": work_class},
    )


class RichlandPermitCollector:
    name = "Richland"
    freshness_days = 14
    lookback_days = 21
    page_size = 25
    max_pages = 20
    source_url = HOME + "#/search"

    def _search_body(self, template: dict, start: date, end: date, page: int) -> dict:
        body = deepcopy(template)
        body.update(Keyword="", ExactMatch=True, SearchModule=2, FilterModule=1, SearchMainAddress=False,
                    PageNumber=0, PageSize=0, SortBy="relevance", SortAscending=True)
        body["PermitCriteria"].update(
            PermitTypeId="none", PermitStatusId="none", IssueDateFrom=_day_start(start),
            IssueDateTo=_day_start(end), SearchMainAddress=False, EnableDescriptionSearch=False,
            PageNumber=page, PageSize=self.page_size, SortBy="PermitNumber.keyword", SortAscending=False,
        )
        return body

    def _page(self, session, template: dict, start: date, end: date, page: int) -> tuple[int, int, list]:
        result = _result(session.post(
            SEARCH_URL, json=self._search_body(template, start, end, page),
            headers={**PORTAL_HEADERS, "Content-Type": "application/json; charset=UTF-8", "Origin": HOST, "Referer": HOME},
            timeout=(5, 15), allow_redirects=False,
        ))
        # The public advanced search reports its permit count in TotalFound. PermitsFound stays zero.
        count, pages, rows = (result.get(field) for field in ("TotalFound", "TotalPages", "EntityResults"))
        if (type(count) is not int or count < 0 or type(pages) is not int or pages < 0
                or pages > self.max_pages or not isinstance(rows, list)):
            raise ValueError("invalid Richland permit pagination metadata")
        required_pages = (count + self.page_size - 1) // self.page_size
        if pages != required_pages and not (count == 0 and pages == 1):
            raise ValueError("Richland permit counts and pages disagree")
        expected_rows = min(self.page_size, max(0, count - (page - 1) * self.page_size))
        if len(rows) != expected_rows or (count and page > pages):
            raise ValueError("incomplete Richland permit result page")
        return count, pages, rows

    def collect(self, session=None, *, today: date | None = None) -> CollectionResult:
        session = session or new_session()
        end = (today or datetime.now(ZoneInfo(PACIFIC_TZ)).date()) - timedelta(days=1)
        start = end - timedelta(days=self.lookback_days - 1)
        _confirm_response(session.get(HOME, timeout=(5, 15), allow_redirects=False))
        template = _result(session.get(CRITERIA_URL, headers=PORTAL_HEADERS, timeout=(5, 15), allow_redirects=False))
        if not isinstance(template.get("PermitCriteria"), dict):
            raise ValueError("missing Richland public permit criteria")

        count, pages, rows = self._page(session, template, start, end, 1)
        rows = list(rows)
        for page in range(2, pages + 1):
            page_count, page_pages, next_rows = self._page(session, template, start, end, page)
            if (page_count, page_pages) != (count, pages):
                raise ValueError("Richland permit totals changed during collection")
            rows.extend(next_rows)
        if len(rows) != count:
            raise ValueError("incomplete Richland permit result")

        permits, observed_dates = [], []
        numbers, case_ids = set(), set()
        for row in rows:
            if not isinstance(row, dict) or type(row.get("ModuleName")) is not int or row["ModuleName"] != 2:
                raise ValueError("non-permit record in Richland permit search")
            number = _text(row.get("CaseNumber"))
            if not PERMIT_NUMBER.fullmatch(number):
                raise ValueError("invalid Richland permit number")
            try:
                case_id = str(UUID(_text(row.get("CaseId"))))
                issued = datetime.fromisoformat(_text(row.get("IssueDate"))).date()
            except ValueError:
                raise ValueError("invalid Richland case identity or issue date") from None
            if not start <= issued <= end:
                raise ValueError("Richland permit issued outside requested dates")
            key = number.casefold()
            if key in numbers or case_id in case_ids:
                raise ValueError("duplicate Richland permit identity")
            numbers.add(key)
            case_ids.add(case_id)
            observed_dates.append(issued.isoformat())
            permit = _permit(row, number, case_id, issued.isoformat())
            if permit:
                permits.append(permit)

        return CollectionResult(
            self.name, permits, self.source_url,
            f"Official public permit issue dates {start} through {end}. Reconciled {count} rows. "
            "New single-family and commercial construction work classes only.",
            observed_count=count, observed_dates=observed_dates,
        )
