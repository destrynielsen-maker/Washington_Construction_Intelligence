"""City of Redmond issue-date search for explicitly new single-family buildings."""

import re

from ..models import Permit
from .richland import PublicIssuedPermitSearch, _text


HOST = "https://cityofredmondwa-energovweb.tylerhost.net"
PORTAL = HOST + "/apps/selfservice/"
SOURCE = "City of Redmond REPS public permit search"
SFR = re.compile(
    r"\b(?:construction of|construct|build)\b.{0,70}\bnew\b.{0,55}\b"
    r"(?:sfr|single[- ]family (?:home|residence|dwelling)|one[- ]family dwelling)\b",
    re.IGNORECASE,
)
EXCLUDED = re.compile(
    r"\b(?:adu|dadu|accessory dwelling|duplex|triplex|fourplex|townhomes?|townhouses?|"
    r"multi[- ]?family|foundation only|grading only|after the fact)\b",
    re.IGNORECASE,
)


def _single_family_home(row, number, case_id, issued):
    permit_type, work, status, description, address = (
        _text(row.get(field)) for field in ("CaseType", "CaseWorkclass", "CaseStatus", "Description", "AddressDisplay")
    )
    if (permit_type != "Residential - New" or work != "New" or status not in {"Issued", "Finaled", "Complete"}
            or not number.startswith("BLDG-") or not re.search(r"\bREDMOND WA \d{5}\b", address, re.I)
            or not SFR.search(description) or EXCLUDED.search(description)):
        return None
    return Permit(
        state="WA", jurisdiction="Redmond", permit_number=number, issued_date=issued,
        permit_type="Single Family / New", building_use="Single Family", address=address,
        units=1, status=status, source_name=SOURCE, source_url=f"{PORTAL}#/permit/{case_id}",
        raw={"permitclass": "Single Family", "permittypedesc": "New", "source_case_id": case_id,
             "source_case_type": permit_type, "source_work_class": work},
    )


class RedmondPermitCollector(PublicIssuedPermitSearch):
    name = "Redmond"
    portal_root = PORTAL
    portal_origin = HOST
    headers = {
        "Accept": "application/json",
        "tenantId": "1",
        "tenantName": "RedmondWA Prod",
        "Tyler-TenantUrl": "RedmondWA Prod",
        "Tyler-Tenant-Culture": "en-US",
    }
    permit_type_id = "721c75e6-0e51-4b8a-b568-fc286370951f_2078058b-8fb2-49a8-b890-0ea4e306a3cc"
    source_url = PORTAL + "#/search"
    scope = (
        "City-issued Residential - New records with an explicit new single-family building scope and "
        "Redmond jobsite. Separate accessory dwellings, townhomes, multifamily, and commercial permits "
        "are outside this source selection."
    )
    permit = staticmethod(_single_family_home)
