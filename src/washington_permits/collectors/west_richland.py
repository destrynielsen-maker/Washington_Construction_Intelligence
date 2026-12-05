"""Read a complete West Richland guest Current View permit export."""

from __future__ import annotations

import argparse
import csv
from dataclasses import asdict, dataclass
from datetime import date, datetime
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
import re
from zoneinfo import ZoneInfo

from ..classify import classify_permit
from ..models import Permit
from .base import CollectionResult


CITY = "West Richland"
SOURCE = "https://westrichlandwa-energovpub.tylerhost.net/apps/selfservice/WestRichlandWAProd#/search"
REQUIRED_FIELDS = {"Case Number", "Issued Date", "Type", "Status", "Module Name", "Address"}
CASE_NUMBER = re.compile(r"[A-Z0-9][A-Z0-9-]{2,39}", re.ASCII | re.IGNORECASE)
NEW_SINGLE_FAMILY = "Building (Residential) - New Single Family"
MAX_RESULTS = 100
MAX_BYTES = 2_000_000


@dataclass(frozen=True)
class WestRichlandGuestExportCollector:
    path: Path
    start: date
    end: date
    expected_rows: int

    name = CITY
    source_url = SOURCE
    freshness_days = 14

    def collect(self, session=None) -> CollectionResult:
        today = datetime.now(ZoneInfo("America/Los_Angeles")).date()
        if not self.start <= self.end <= today or not 1 <= self.expected_rows <= MAX_RESULTS:
            raise ValueError("Supply a completed issue-date window with 1–100 displayed permit results")

        with self.path.open("rb") as file:
            body = file.read(MAX_BYTES + 1)
        if len(body) > MAX_BYTES:
            raise ValueError("West Richland export exceeds the size limit")
        digest = sha256(body).hexdigest()
        reader = csv.DictReader(StringIO(body.decode("utf-8-sig"), newline=""), strict=True)
        fields = reader.fieldnames or []
        if len(set(fields)) != len(fields) or not REQUIRED_FIELDS.issubset(fields):
            raise ValueError("West Richland export is missing required permit or issue-date columns")
        rows = list(reader)
        if len(rows) != self.expected_rows:
            raise ValueError("Exported permit count differs from the displayed search total")

        seen = set()
        dates = []
        permits = []
        for row in rows:
            if None in row or any(value is None for value in row.values()):
                raise ValueError("West Richland export has a row that does not match its headers")
            number, work, status, module = (
                row[field].strip() for field in ("Case Number", "Type", "Status", "Module Name")
            )
            identity = number.casefold()
            if module != "Permit" or not CASE_NUMBER.fullmatch(number) or identity in seen or not work or not status:
                raise ValueError("West Richland export contains an invalid or duplicate permit record")
            try:
                issued = datetime.strptime(row["Issued Date"].strip(), "%m/%d/%Y").date()
            except ValueError:
                raise ValueError("West Richland export contains an invalid issued date") from None
            if not self.start <= issued <= self.end:
                raise ValueError("West Richland export contains an issued date outside the requested window")
            seen.add(identity)
            dates.append(issued.isoformat())

            if work != NEW_SINGLE_FAMILY or status.casefold() not in {"issued", "complete"}:
                continue
            address = row["Address"].strip()
            if not address:
                raise ValueError("West Richland new-dwelling permit is missing its site address")
            permits.append(Permit(
                state="WA", jurisdiction=CITY, permit_number=number, issued_date=issued.isoformat(),
                permit_type="Single Family / New", building_use="Single Family", project_name="New single-family dwelling",
                address=address, units=1, status=status, source_name="City of West Richland public permit search",
                source_url=SOURCE, raw={
                    "permitclass": "Single Family", "permittypedesc": "New", "source_permit_type": work,
                    "source_status": status, "source_period_start": self.start.isoformat(),
                    "source_period_end": self.end.isoformat(), "source_csv_sha256": digest,
                },
            ))

        return CollectionResult(
            CITY, permits, SOURCE,
            f"Guest Current View export reconciled {len(seen)} permits from {self.start} through {self.end}. "
            "Only the verified new single-family permit type qualifies.",
            observed_count=len(seen), observed_dates=dates,
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path, help="West Richland CSV downloaded using Export Current View")
    parser.add_argument("start", type=date.fromisoformat, help="First issue date, YYYY-MM-DD")
    parser.add_argument("end", type=date.fromisoformat, help="Last issue date, YYYY-MM-DD")
    parser.add_argument("expected_rows", type=int, help="Total results displayed by the public search")
    args = parser.parse_args()
    try:
        result = WestRichlandGuestExportCollector(args.path, args.start, args.end, args.expected_rows).collect()
    except (ValueError, OSError, csv.Error) as exc:
        parser.error(str(exc))
    for permit in result.permits:
        classify_permit(permit)
    print(json.dumps(asdict(result)))


if __name__ == "__main__":
    main()
