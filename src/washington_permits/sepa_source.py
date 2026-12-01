"""Read bounded planning snapshots from Washington Ecology's public register."""

from __future__ import annotations

import json
import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timezone
from email.utils import parsedate_to_datetime
from http.client import HTTPException
from time import monotonic, sleep
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


DATASET = "mmcb-z6jf"
RESOURCE = f"https://data.wa.gov/resource/{DATASET}.json"
METADATA = f"https://data.wa.gov/api/views/{DATASET}"
RECORD_URL = "https://apps.ecology.wa.gov/separ/Main/SEPA/Record.aspx?SEPANumber="
SCOPE_VERSION = 1
SCOPE = {
    "SPOKANE": {
        "Spokane City of": "spokane-city", "Spokane Valley City of": "spokane-valley",
        "Cheney City of": "cheney", "Spokane County": "spokane-county",
        "Airway Heights City of": "airway-heights", "Deer Park City of": "deer-park",
        "Liberty Lake City of": "liberty-lake", "Medical Lake City of": "medical-lake",
        "Millwood City of": "millwood",
    },
    "BENTON": {
        "Kennewick City of": "kennewick", "Richland City of": "richland",
        "West Richland City of": "west-richland", "Benton City of": "benton-city",
        "Benton County": "benton-county",
    },
    "FRANKLIN": {"Pasco City of": "pasco", "Franklin County": "franklin-county"},
    "WALLA WALLA": {
        "Walla Walla City of": "walla-walla-city", "Walla Walla County": "walla-walla-county",
        "College Place City of": "college-place", "Prescott City of": "prescott",
    },
    "ADAMS": {"Adams County": "adams-county"},
    "ASOTIN": {"Asotin County": "asotin-county"},
    "COLUMBIA": {"Columbia County": "columbia-county"},
    "GARFIELD": {"Garfield County": "garfield-county"},
    "WHITMAN": {"Whitman County": "whitman-county"},
}

FIELD_TYPES = {
    "separegisterid": "number", "sepanumber": "text", "leadagencyname": "text",
    "countyname": "text", "leadagencyfilenumber": "text", "proposalname": "text",
    "proposaltypename": "text", "documenttypecode": "text", "documentsubtypecode": "text",
    "documentsubsubtypecode": "text", "relatedrecordsdescription": "text",
    "leadagencyissuedate": "calendar_date", "publisheddate": "calendar_date",
    "commentsduedate": "calendar_date", "separegisterlink": "url", "sitecityname": "text",
    "siteparcelnumber": "text",
}
CASE_FORMATS = {
    "spokane-city": r"Z[0-9]{2}-[0-9]{3}[A-Z]+",
    "spokane-valley": r"SUB-[0-9]{4}-[0-9]{4}",
    "spokane-county": r"P[SW]?-[0-9]{4}-[0-9]{2}",
    "cheney": r"LUA[0-9]{4}-[0-9]{3}",
    "kennewick": r"ED-[0-9]{4}-[0-9]{4}",
    "richland": r"PLN-T[0-9][A-Z]?-[0-9]{4}-[0-9]{5}",
    "pasco": r"(?:SEPA|PP)[0-9]{4}-[0-9]{3}",
    "walla-walla-city": r"(?:PLN[0-9]+|PPL)-[0-9]{2}-[0-9]{4}",
}
NOTICE_CODES = {"NOA", "ODNS/NOA", "ODNS/NOA-M"}
DETERMINATION_CODES = {"DNS", "MDNS", "ODNS-M"}
SEPA_NUMBER = re.compile(r"[0-9]{6,12}")
RETRYABLE_HTTP = {408, 429, 500, 502, 503, 504}


class SepaError(Exception):
    """Safe reason code for a failed refresh."""


class SnapshotChanged(SepaError):
    """An inconsistent source snapshot can be read again from its start."""


@dataclass(frozen=True)
class Snapshot:
    rows: list[dict]
    pages: int
    revision: str | None


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class PublicClient:
    def __init__(self, budget_seconds: int = 100):
        self.opener = build_opener(NoRedirect())
        self.deadline = monotonic() + budget_seconds

    def get(self, endpoint: str, **query):
        url = f"{endpoint}?{urlencode(query)}" if query else endpoint
        request = Request(url, headers={"Accept": "application/json"})
        for attempt in range(2):
            wait = 1.0
            try:
                remaining = self.deadline - monotonic()
                if remaining <= 0:
                    raise SepaError("request_budget_exhausted")
                with self.opener.open(request, timeout=min(15, remaining)) as response:
                    body = bytearray()
                    while True:
                        if monotonic() >= self.deadline:
                            raise SepaError("request_budget_exhausted")
                        block = response.read1(65536)
                        if not block:
                            break
                        body.extend(block)
                        if len(body) > 3_000_000:
                            raise SepaError("response_size_limit")
                return json.loads(body)
            except HTTPError as exc:
                reason = f"http_{exc.code}"
                wait = retry_delay(exc.headers.get("Retry-After"))
                exc.close()
                if exc.code not in RETRYABLE_HTTP:
                    raise SepaError(reason) from None
            except (URLError, OSError, HTTPException):
                reason = "network_error"
            except (UnicodeError, json.JSONDecodeError):
                raise SepaError("invalid_json") from None
            if attempt or monotonic() + wait >= self.deadline:
                raise SepaError(reason)
            sleep(wait)


def retry_delay(header: str | None) -> float:
    if not header:
        return 1.0
    try:
        if header.isascii() and header.isdecimal():
            return float(header)
        retry_at = parsedate_to_datetime(header)
        return max(0.0, (retry_at - datetime.now(timezone.utc)).total_seconds())
    except (TypeError, ValueError, OverflowError):
        return 1.0


def territory_filter() -> str:
    filters = []
    for county, agencies in SCOPE.items():
        values = ",".join(f"'{name}'" for name in agencies)
        filters.append(f"(countyname = '{county}' and leadagencyname in ({values}))")
    return "(" + " or ".join(filters) + ")"


def _revision(client: PublicClient) -> str | None:
    metadata = client.get(METADATA)
    if not isinstance(metadata, dict) or metadata.get("id") != DATASET:
        raise SepaError("dataset_identity_mismatch")
    columns = metadata.get("columns")
    if not isinstance(columns, list) or any(
        not isinstance(column, dict) or not isinstance(column.get("fieldName"), str) for column in columns
    ):
        raise SepaError("schema_mismatch")
    actual = {column.get("fieldName"): column.get("dataTypeName") for column in columns}
    if any(actual.get(name) != field_type for name, field_type in FIELD_TYPES.items()):
        raise SepaError("schema_mismatch")
    marker = metadata.get("rowsUpdatedAt")
    return str(marker) if marker is not None else None


def source_integer(value) -> int:
    if type(value) is int and value >= 0:
        return value
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,18}", value):
        return int(value)
    raise SepaError("invalid_source_integer")


def _aggregate(client: PublicClient, where: str) -> tuple[int, int]:
    values = client.get(RESOURCE, **{
        "$select": "count(*) as expected,max(separegisterid) as high_id", "$where": where,
    })
    if not isinstance(values, list) or len(values) != 1 or not isinstance(values[0], dict):
        raise SepaError("invalid_count_control")
    record = values[0]
    count = source_integer(record.get("expected"))
    if count == 0 and record.get("high_id") in (None, "0", 0):
        return 0, 0
    high = source_integer(record.get("high_id"))
    if count == 0 or high == 0:
        raise SnapshotChanged("inconsistent_count_control")
    return count, high


def collect_snapshot(
    client: PublicClient, start: date, end: date, *,
    page_size: int = 250, max_pages: int = 20, sepa_numbers: tuple[str, ...] = (),
) -> Snapshot:
    if start >= end or not 1 <= page_size <= 250 or max_pages < 1:
        raise ValueError("Invalid SEPA snapshot date range or page budget")
    window = " or ".join(
        f"({field} >= '{start.isoformat()}T00:00:00' and {field} < '{end.isoformat()}T00:00:00')"
        for field in ("leadagencyissuedate", "publisheddate")
    )
    where = f"{territory_filter()} and ({window})"
    if sepa_numbers:
        if not all(SEPA_NUMBER.fullmatch(number) for number in sepa_numbers):
            raise ValueError("Invalid SEPA control number")
        where += " and sepanumber in (" + ",".join(f"'{number}'" for number in sepa_numbers) + ")"
    try:
        return _read_snapshot(client, where, page_size, max_pages)
    except SnapshotChanged:
        return _read_snapshot(client, where, page_size, max_pages)


def _read_snapshot(client: PublicClient, where: str, page_size: int, max_pages: int) -> Snapshot:
    revision = _revision(client)
    expected, high = _aggregate(client, where)
    if expected > page_size * max_pages:
        raise SepaError("page_budget_exhausted")
    bounded = f"{where} and separegisterid <= {high}"
    rows = []
    cursor = pages = 0
    while len(rows) < expected:
        if pages == max_pages:
            raise SepaError("page_budget_exhausted")
        page = client.get(RESOURCE, **{
            "$select": ",".join(FIELD_TYPES),
            "$where": f"{bounded} and separegisterid > {cursor}",
            "$order": "separegisterid ASC", "$limit": page_size,
        })
        if not isinstance(page, list) or len(page) > page_size:
            raise SepaError("invalid_page")
        if not page:
            raise SnapshotChanged("missing_page")
        for row in page:
            if not isinstance(row, dict):
                raise SepaError("invalid_row")
            row_id = source_integer(row.get("separegisterid"))
            if not cursor < row_id <= high:
                raise SnapshotChanged("invalid_page_cursor")
            cursor = row_id
        rows.extend(page)
        pages += 1
    if len(rows) != expected or cursor != high or _aggregate(client, bounded) != (expected, high):
        raise SnapshotChanged("count_mismatch")
    if _revision(client) != revision:
        raise SnapshotChanged("publisher_revision_changed")
    return Snapshot(rows, pages, revision)


def _text(row: dict, field: str) -> str | None:
    value = row.get(field)
    if value is None:
        return None
    if not isinstance(value, str):
        raise SepaError("invalid_field_type")
    try:
        value.encode("utf-8")
    except UnicodeError:
        raise SepaError("invalid_text_encoding") from None
    return value.strip() or None


def _day(row: dict, field: str) -> str | None:
    value = _text(row, field)
    if value is None:
        return None
    try:
        return datetime.fromisoformat(value).date().isoformat()
    except ValueError:
        raise SepaError("invalid_calendar_date") from None


def _references(value: str | None, pattern: str | re.Pattern | None) -> list[str]:
    if not value or pattern is None:
        return []
    parts = re.split(r"\s*(?:,|;|/|\r?\n|\band\b)\s*", value, flags=re.IGNORECASE)
    if not all(re.fullmatch(pattern, part) for part in parts):
        return []
    return sorted(set(parts))


def _record_link(row: dict, number: str) -> str:
    expected = RECORD_URL + number
    value = row.get("separegisterlink")
    if isinstance(value, dict):
        value = value.get("url")
    if isinstance(value, str):
        try:
            if urlsplit(value) == urlsplit(expected):
                return value.strip()
        except ValueError:
            pass
    return expected


def normalize(row: dict) -> dict:
    county, agency = row.get("countyname"), row.get("leadagencyname")
    if not isinstance(county, str) or not isinstance(agency, str) or agency not in SCOPE.get(county, {}):
        raise SepaError("unmatched_agency_county")
    jurisdiction = SCOPE[county][agency]
    number = _text(row, "sepanumber")
    if not number or not SEPA_NUMBER.fullmatch(number):
        raise SepaError("invalid_sepa_number")
    code = _text(row, "documenttypecode")
    if code in NOTICE_CODES:
        event = "planning_application_notice"
    elif code in DETERMINATION_CODES:
        event = "environmental_determination"
    else:
        event = "unclassified_sepa_document"
    local_reference = _text(row, "leadagencyfilenumber")
    local_ids = _references(local_reference, CASE_FORMATS.get(jurisdiction))
    related = _references(_text(row, "relatedrecordsdescription"), SEPA_NUMBER)
    return {
        "document_id": f"WA:ECY:SEPA:{number}", "sepa_number": number,
        "source_row_id": source_integer(row.get("separegisterid")),
        "jurisdiction_id": jurisdiction, "lead_agency": agency, "site_county": county,
        "local_file_numbers_raw": local_reference,
        "local_case_ids": [f"WA:{jurisdiction}:{local_id}" for local_id in local_ids],
        "related_sepa_numbers": [other for other in related if other != number],
        "proposal_name": _text(row, "proposalname"), "proposal_type": _text(row, "proposaltypename"),
        "event_kind": event, "document_type": code,
        "document_subtype": _text(row, "documentsubtypecode"),
        "document_detail_type": _text(row, "documentsubsubtypecode"),
        "sepa_document_date": _day(row, "leadagencyissuedate"),
        "registry_published_date": _day(row, "publisheddate"),
        "comment_deadline": _day(row, "commentsduedate"),
        "site_city": _text(row, "sitecityname"), "site_parcel": _text(row, "siteparcelnumber"),
        "source_url": _record_link(row, number),
    }


def evidence(notice: dict) -> dict:
    excluded = {"source_row_id", "first_observed_at", "last_observed_at", "version_id"}
    return {field: value for field, value in notice.items() if field not in excluded}


def verified_documents(rows: list[dict]) -> tuple[dict[str, dict], dict[str, int]]:
    documents = {}
    conflicts = set()
    reasons: dict[str, int] = defaultdict(int)
    for row in rows:
        try:
            notice = normalize(row)
        except SepaError as exc:
            reasons[str(exc)] += 1
            continue
        identity = notice["document_id"]
        previous = documents.get(identity)
        if identity in conflicts:
            continue
        if previous is None:
            documents[identity] = notice
        elif evidence(previous) == evidence(notice):
            reasons["duplicate_transport_row"] += 1
        else:
            reasons["conflicting_document"] += 1
            conflicts.add(identity)
            del documents[identity]
    return documents, dict(sorted(reasons.items()))
