import csv
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from washington_permits.collectors.west_richland import NEW_SINGLE_FAMILY, WestRichlandGuestExportCollector


START = date(2026, 4, 13)
END = date(2026, 4, 15)
FIELDS = ("Case Number", "Type", "Status", "Issued Date", "Applied Date", "Module Name", "Address")


class WestRichlandGuestExportTests(TestCase):
    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.path = Path(scratch.name) / "issued.csv"

    def write_rows(self, *rows):
        with self.path.open("w", encoding="utf-8-sig", newline="") as file:
            writer = csv.writer(file)
            writer.writerow(FIELDS)
            writer.writerows(rows)

    def test_reconciles_issued_dates_and_selects_only_verified_new_homes(self):
        self.write_rows(
            ("BLDR-000001-2026", NEW_SINGLE_FAMILY, "Complete", "04/14/2026", "03/13/2026", "Permit", "12 Main St"),
            ("BLDC-000002-2026", "Building (Commercial) - Accessory Structure", "Complete",
             "04/15/2026", "03/13/2026", "Permit", "13 Main St"),
            ("BLDR-000003-2026", NEW_SINGLE_FAMILY, "Expired", "04/15/2026",
             "03/13/2026", "Permit", "14 Main St"),
        )
        result = WestRichlandGuestExportCollector(self.path, START, END, 3).collect()
        self.assertEqual(result.observed_count, 3)
        self.assertEqual(result.observed_dates, ["2026-04-14", "2026-04-15", "2026-04-15"])
        self.assertEqual(len(result.permits), 1)
        permit = result.permits[0]
        self.assertEqual(permit.key, "WA|west richland|bldr-000001-2026")
        self.assertEqual((permit.issued_date, permit.status, permit.units), ("2026-04-14", "Complete", 1))
        self.assertIsNone(permit.owner)
        self.assertIsNone(permit.contractor)

    def test_rejects_truncated_current_view_or_wrong_export_count(self):
        self.write_rows(("BLDR-000001-2026", NEW_SINGLE_FAMILY, "Issued", "04/14/2026", "", "Permit", "12 Main St"))
        with self.assertRaisesRegex(ValueError, "differs from the displayed search total"):
            WestRichlandGuestExportCollector(self.path, START, END, 2).collect()

    def test_rejects_dates_outside_the_requested_window(self):
        self.write_rows(("BLDR-000001-2026", NEW_SINGLE_FAMILY, "Issued", "09/30/3005", "04/14/2026", "Permit", "12 Main St"))
        with self.assertRaisesRegex(ValueError, "outside the requested window"):
            WestRichlandGuestExportCollector(self.path, START, END, 1).collect()

    def test_rejects_duplicate_permit_ids(self):
        self.write_rows(
            ("BLDR-000001-2026", NEW_SINGLE_FAMILY, "Issued", "04/14/2026", "", "Permit", "12 Main St"),
            ("bldr-000001-2026", NEW_SINGLE_FAMILY, "Issued", "04/15/2026", "", "Permit", "12 Main St"),
        )
        with self.assertRaisesRegex(ValueError, "invalid or duplicate permit record"):
            WestRichlandGuestExportCollector(self.path, START, END, 2).collect()
