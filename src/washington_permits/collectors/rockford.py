"""Town of Rockford issue records disclosed in Spokane County's ArcGIS workbook."""

from __future__ import annotations

from datetime import date
import re

from .base import CollectionResult, new_session
from .spokane_county import FIELDS, ITEM_URL, _text, collect_workbook, parse_rows


TOWN = "Rockford"
AUTHORITY_URL = "https://rockford.municipalcodeonline.com/book?type=ordinances#name=Sec_13.28.310_Purpose"
REVIEW_WORK = re.compile(
    r"\b(?:plans?|building|permit)[-\s]+reviews?\b|\breviews?\s*(?:and|&|/)\s*inspections?\b",
    re.I,
)


def _issued_town_rows(rows):
    rows = iter(rows)
    headers = tuple(_text(value) for value in next(rows, ()))
    required = (*FIELDS, "Status Description")
    if len(headers) != len(set(headers)) or any(field not in headers for field in required):
        raise ValueError("Rockford workbook does not have the expected permit columns")

    issuer, status, evidence, description = (
        headers.index(field) for field in ("Jurisdiction", "Status", "Status Description", "Project Description")
    )
    yield headers
    for row in rows:
        if (
            _text(row[issuer]).casefold() == TOWN.casefold()
            and _text(row[status]).casefold() == "issued"
            and _text(row[evidence]).casefold() == "permit issued"
            and not REVIEW_WORK.search(_text(row[description]))
        ):
            yield row


def parse_rockford_rows(rows, *, today: date, digest: str) -> CollectionResult:
    result = parse_rows(
        _issued_town_rows(rows), today=today, digest=digest, jurisdiction=TOWN,
        note=(
            "Town Clerk/Treasurer is the issuing authority. This covers only Rockford permits reported "
            "in the Spokane County workbook within 120 days. Only explicitly issued new-building work is included."
        ),
    )
    for permit in result.permits:
        permit.raw["source_status_description"] = "Permit Issued"
        permit.raw["issuing_authority_url"] = AUTHORITY_URL
    return result


class RockfordCollector:
    name = TOWN
    source_url = ITEM_URL
    freshness_days = 14

    def collect(self, session=None, *, today: date | None = None) -> CollectionResult:
        if session is None:
            with new_session() as session:
                return self.collect(session, today=today)
        return collect_workbook(session, today=today, parse=parse_rockford_rows)
