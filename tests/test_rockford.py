from datetime import date
import unittest

from washington_permits.classify import classify_permit
from washington_permits.collectors.rockford import parse_rockford_rows
from washington_permits.collectors.spokane_county import FIELDS, parse_rows


TODAY = date(2026, 12, 5)
HEADERS = (*FIELDS, "Status Description")


def permit_row(number, date_issued, work, description, *, jurisdiction="Rockford",
               status="ISSUED", label="Permit Issued", address="10 TEST ROAD"):
    return [date_issued, "", number, status, description, address, work, jurisdiction, label]


class RockfordTests(unittest.TestCase):
    def test_accepts_only_issued_town_new_building_and_keeps_county_scope(self):
        dwelling = "Residential New Dwelling"
        scope = "SINGLE FAMILY DWELLING W/GARAGE, ELECTRIC"
        positive = permit_row("B2605834", "2026-10-21", dwelling, scope)
        rows = [
            HEADERS,
            positive,
            positive,
            permit_row("B2604296", "2026-09-28", "Residential Miscellaneous", "ADD A COVERED PORCH"),
            permit_row("B2605709", "2026-09-21", "Mechanical", "REPLACE A STOVE"),
            permit_row("B2606001", "2026-11-10", dwelling, f"{scope} - PLAN REVIEW & INSPECTIONS ONLY"),
            permit_row("B2606002", "2026-11-10", dwelling, scope, status="READY TO ISSUE"),
            permit_row("B2606003", "2026-11-10", dwelling, scope, label="Application Approved"),
            permit_row(
                "B2606004", "2026-11-10", dwelling, scope,
                jurisdiction="Spokane County", address="10 TEST ROAD, ROCKFORD WA",
            ),
        ]
        town = parse_rockford_rows(rows, today=TODAY, digest="test-workbook")
        county = parse_rows(rows, today=TODAY, digest="test-workbook")

        self.assertEqual(town.observed_count, 3)
        self.assertEqual(max(town.observed_dates), "2026-10-21")
        self.assertIn("only Rockford permits reported", town.note)
        self.assertEqual([p.key for p in town.permits], ["WA|rockford|b2605834"])
        self.assertEqual(classify_permit(town.permits[0]).classification, "SINGLE_FAMILY")
        self.assertEqual([p.key for p in county.permits], ["WA|spokane county|b2606004"])

    def test_missing_explicit_issue_label_fails_closed(self):
        with self.assertRaisesRegex(ValueError, "expected permit columns"):
            parse_rockford_rows([FIELDS], today=TODAY, digest="test-workbook")

        unverified = permit_row(
            "B2606003", "2026-11-10", "Residential New Dwelling",
            "NEW SINGLE FAMILY", label="Plan Review Approved",
        )
        with self.assertRaisesRegex(ValueError, "no verifiable recent Rockford issued"):
            parse_rockford_rows([HEADERS, unverified], today=TODAY, digest="test-workbook")
