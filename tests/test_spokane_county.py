from datetime import date
import unittest
from unittest.mock import MagicMock

from washington_permits.classify import classify_permit
from washington_permits.collectors.spokane_county import (
    DOWNLOAD_URL,
    FIELDS,
    ITEM_ID,
    OLE_SIGNATURE,
    download_workbook,
    parse_rows,
)


TODAY = date(2026, 12, 3)


def row(number, issued, work, description, *, status="ISSUED", final="", issuer="Spokane County"):
    return [issued, final, number, status, description, "10 TEST ROAD", work, issuer]


class SpokaneCountyTests(unittest.TestCase):
    def test_requires_county_and_post_issue_status_and_explicit_new_scope(self):
        observed = (
            row("B2606983", "2026-11-19", "Residential New Dwelling", "NEW SINGLE FAMILY DWELLING"),
            row("B2605460", "2026-11-25", "Residential New Dwelling", "NEW DUPLEX"),
            row("B2602432", "2026-08-17", "Commercial/Multi Family New Building", "CONSTRUCT NEW SCHOOL"),
            row("B2606050", "2026-11-10", "Commercial/Multi Family New Building", "CONSTRUCT DETACHED BUILDING"),
            row("B2607223", "2026-12-01", "Plumbing", "NEW FIXTURES", status="READY TO ISSUE"),
            row("B2603249", "2026-09-09", "Grading", "NEW GRADING", status="IN PROCESS"),
            row("B2607224", "2026-12-01", "Residential New Dwelling", "NEW SINGLE FAMILY", issuer="Spokane Valley"),
            row("B2607225", "2026-12-02", "Residential New Dwelling", "NEW SINGLE FAMILY", status="CANCELLED"),
            row("B2607226", "2026-12-02", "Residential New Dwelling", "NEW SINGLE FAMILY", status="CLOSED"),
            row("B2607227", "2026-12-01", "Residential New Dwelling", "NEW SINGLE FAMILY", status="FINALED", final="2026-11-30"),
            row("B2607228", "2026-12-01", "Residential New Dwelling", "NEW SINGLE FAMILY", status="FINALED", final="2026-12-02"),
            row("B2607229", "2026-12-01", "Residential New Dwelling", "NEW SINGLE FAMILY HOME AND ATTACHED ADU"),
            row("B2607230", "2026-12-02", "Residential New Dwelling", "NEW SINGLE FAMILY RESIDENCE ADDITION"),
            row("B2607231", "2026-08-05", "Residential New Dwelling", "NEW SINGLE FAMILY DWELLING"),
        )

        result = parse_rows([FIELDS, *observed], today=TODAY, digest="control")
        self.assertEqual(result.observed_count, 7)
        self.assertEqual(max(result.observed_dates), "2026-12-02")
        self.assertEqual(
            {p.permit_number: classify_permit(p).classification for p in result.permits},
            {
                "B2606983": "SINGLE_FAMILY",
                "B2605460": "MULTIFAMILY",
                "B2602432": "COMMERCIAL",
                "B2607228": "SINGLE_FAMILY",
            },
        )
        one = result.permits[0]
        self.assertEqual(one.key, "WA|spokane county|b2606983")
        self.assertIsNone(one.valuation)
        self.assertIsNone(one.contractor)

    def test_excludes_conflicting_ids_and_preserves_identical_duplicates(self):
        permit = row("B2606983", "2026-11-19", "Residential New Dwelling", "NEW SFD")
        conflict = row("B2606983", "2026-11-20", "Residential New Dwelling", "NEW SFD")
        other = row("B2605460", "2026-11-25", "Residential New Dwelling", "NEW DUPLEX")

        result = parse_rows([FIELDS, permit, conflict, other, other], today=TODAY, digest="control")
        self.assertEqual(result.observed_count, 1)
        self.assertEqual([p.permit_number for p in result.permits], ["B2605460"])
        self.assertIn("1 conflicting", result.note)

    def test_county_duplex_scope_in_the_official_description(self):
        descriptions = [
            "TWO-FAMILY DWELLING-DUPLEX W/GARAGES, ELECTRIC (GSL 39#) FINAL SHORT PLAT SP-1774-24 LOT 1",
            "DUPLEX WITH ATTACHED GARAGES, ELECTRIC HEAT, SPOKANE COUNTY FINAL SHORT PLAT SP-1735-23 BLOCK 3; LOT 3 - GSL 39#",
            "CONSTRUCT NEW DUPLEX W/ ATTACHED GARAGES- ELE- 39# GSL BLOCK 1 LT 4",
            "DUPLEX W/GARAGES-ELEC-LT/BLK- SPOKANE COUNTY FINAL SHORT PLAT SP-1755-23 (GSL#39)",
            "DUPLEX W/GARAGES-ELEC-LT1/BLK3- SPOKANE COUNTY FINAL SHORT PLAT SP-1755-23",
        ]
        rows = [row(f"B260010{i}", "2026-11-25", "Residential New Dwelling", desc)
                for i, desc in enumerate(descriptions)]
        result = parse_rows([FIELDS, *rows, *rows], today=TODAY, digest="xls")
        self.assertEqual(len(result.permits), len(rows))
        for permit in result.permits:
            self.assertEqual((permit.project_name, permit.units), ("New duplex", 2))
            self.assertIn("Project Description", permit.raw["source_unit_basis"])
            self.assertEqual(permit.raw["source_workbook_sha256"], "xls")
            self.assertEqual(classify_permit(permit).classification, "MULTIFAMILY")
            self.assertEqual(permit.score, 40)

    def test_no_unit_inference_on_other_permit_scopes_or_issuers(self):
        for desc in ("NEW DUPLEX - UNIT A ONLY", "DUPLEX W/GARAGES, 4 UNITS", "TOWNHOUSE",
                     "DUPLEX OR TRIPLEX", "2 DUPLEX BUILDINGS", "DUPLEX W/GARAGES, ELECTRIC AND ADU",
                     "DUPLEX, ELECTRIC, SECOND BUILDING", "LOT 2 DUPLEX COURT"):
            with self.subTest(description=desc):
                entry = row("B2609999", "2026-11-25", "Residential New Dwelling", desc)
                result = parse_rows([FIELDS, entry], today=TODAY, digest="xls")
                for p in result.permits:
                    self.assertIsNone(p.units)
                    self.assertNotIn("source_unit_basis", p.raw)
        town = row("B2600001", "2026-11-25", "Residential New Dwelling", "NEW DUPLEX", issuer="Rockford")
        permit, = parse_rows([FIELDS, town], today=TODAY, digest="xls", jurisdiction="Rockford").permits
        self.assertIsNone(permit.units)
        self.assertNotIn("source_unit_basis", permit.raw)

    def test_principal_new_dwellings_can_include_incidental_work(self):
        source = "Residential New Dwelling"
        observations = [
            row("B2604380", "2026-09-11", source, "NEW SINGLE FAMILY RESIDENCE WITH GARAGE AND ROOF SOLAR"),
            row("B2606689", "2026-11-17", source, "DEMO EXISTING HOUSE AND CONSTRUCT NEW SFR WITH GARAGE"),
            row("B2607232", "2026-12-02", source, "SOLAR ON EXISTING SINGLE-FAMILY RESIDENCE"),
            row("B2607233", "2026-12-02", source, "NEW SINGLE FAMILY RESIDENCE ADDITION AND SOLAR"),
            row("B2607234", "2026-12-02", source, "NEW ONE-STORY SINGLE-FAMILY RESIDENCE 1-UNIT"),
            row("B2607235", "2026-12-02", source, "NEW SINGLE-FAMILY RESIDENCE OR DUPLEX"),
            row("B2607236", "2026-12-02", source, "DEMOLISH EXISTING SINGLE-FAMILY RESIDENCE"),
        ]
        result = parse_rows([FIELDS, *observations], today=TODAY, digest="control")
        self.assertEqual([p.permit_number for p in result.permits], ["B2604380", "B2606689", "B2607234"])

    def test_county_distinguishes_plat_names_from_building_additions(self):
        work = "Residential New Dwelling"
        with_plat = (
            "SINGLE-FAMILY DWELLING W/GARAGE, ELECTRIC (GSL 50#) "
            "VALLEY SPRINGS SOUTH 1ST ADDITION BLOCK 4 LOT 3"
        )
        observations = [
            row("B2606124", "2026-12-01", work, with_plat),
            row("B2606214", "2026-11-24", work,
                "SINGLE FAMILY DWELLING W/GARAGE-LT3/BLK6 VALLEY SPRINGS SOUTH 1ST ADDITION (GSL 50#)"),
            row("B2606146", "2026-11-18", work,
                "MUPS SINGLE- FAMILY DWELLING W/GARAGE, ELECTRIC (GSL 39#) MEADOWLARK LANDING BLOCK 4; LOT 10"),
            row("B2607237", "2026-12-01", work,
                "SINGLE-FAMILY RESIDENCE ADDITION - VALLEY SPRINGS SOUTH 1ST ADDITION BLOCK 4 LOT 5"),
            row("B2607238", "2026-12-01", work,
                "SINGLE-FAMILY RESIDENCE - SECOND STORY ADDITION BLOCK 4 LOT 6"),
            row("B2607239", "2026-12-01", work, with_plat + " REMODEL"),
            row("B2607240", "2026-12-01", work, with_plat, status="READY TO ISSUE"),
            row("B2607241", "2026-12-01", "Residential Addition", with_plat),
        ]
        result = parse_rows([FIELDS, *observations], today=TODAY, digest="control")
        self.assertEqual(
            {(permit.permit_number, permit.issued_date, permit.building_use) for permit in result.permits},
            {
                ("B2606124", "2026-12-01", "Single Family"),
                ("B2606214", "2026-11-24", "Single Family"),
                ("B2606146", "2026-11-18", "Single Family"),
            },
        )

        rockford = row("B2607242", "2026-12-01", work, with_plat, issuer="Rockford")
        result = parse_rows([FIELDS, rockford], today=TODAY, digest="control", jurisdiction="Rockford")
        self.assertEqual(result.permits, [])

    def test_county_new_dwellings_with_mead_works_plat_and_roof_solar(self):
        work = "Residential New Dwelling"
        with_solar = (
            "SINGLE FAMILY DWELLING W/GARAGE-GAS WITH ROOF MOUNTED SOLAR "
            "(GSL 39#) LT5/BLK3 FINAL PLAT OF MEAD WORKS ADDITION PN-2108-22"
        )
        with_plat = "MEAD WORKS ADDITION BLOCK 3 LOT 3"
        exterior = "SINGLE-FAMILY DWELLING W/GARAGE, GAS (GSL 39#) "
        rows = [
            row("B2606972", "2026-12-08", work, with_solar),
            row("B2606288", "2026-11-13", work, exterior + with_plat),
            row("B2607250", "2026-12-08", work, with_solar + " AND INTERIOR REMODEL"),
            row("B2607251", "2026-12-08", work, with_solar + " AND ATTACHED ADU"),
            row("B2607252", "2026-12-08", work, "ROOF MOUNTED SOLAR FOR SINGLE-FAMILY DWELLING"),
            row("B2607253", "2026-12-08", work, exterior + "ADDITION " + with_plat),
            row("B2607254", "2026-12-08", "Residential Addition", with_solar),
            row("B2607255", "2026-12-08", work, with_solar, status="READY TO ISSUE"),
        ]
        result = parse_rows([FIELDS, *rows], today=date(2026, 12, 11), digest="control")
        self.assertEqual(
            [(permit.permit_number, permit.issued_date) for permit in result.permits],
            [("B2606972", "2026-12-08"), ("B2606288", "2026-11-13")],
        )

        rockford = row("B2607256", "2026-12-08", work, with_solar, issuer="Rockford")
        result = parse_rows([FIELDS, rockford], today=date(2026, 12, 11), digest="control", jurisdiction="Rockford")
        self.assertEqual(result.permits, [])

    def test_county_issued_primary_home_variants_keep_ancillary_and_other_issuer_exclusions(self):
        scope = "Residential New Dwelling"
        controls = {
            "B2602962": ("2026-08-28", "SINGLE FAMILY DWELLING WITH ATTACHED RV BAY AND GARAGE WITH ROOF MOUNTED SOLAR-ELEC"),
            "B2605130": ("2026-09-18", "SINGLE-FAMILY DWELLING W/GARAGE AND ROOF MOUNTED SOLAR, GAS "
                         "(GSL 39#) MEAD WORKS ADDITION, BLOCK 3 LOT 8"),
            "B2604376": ("2026-09-08", "NEW SINGLE FAMILY RESIDENCE WITH CRAWL SPACE, COVERED PATIO, GARAGE, "
                         "GAS HEAT. MEAD WORKS ADDITION PN-2108-22 (AFN 7413566) BLOCK 3 LOT 10"),
            "B2605679": ("2026-10-16", "NEW SFR W/ ATTACHED GARAGE- GAS-MEAD WORKS 1ST ADDITION BLK 4 LOT 3"),
            "B2606979": ("2026-12-15", "NEW SFR - 1586 SQ FT - GARAGE 502 SQ FT - 3 BED - 2 BATH - "
                         "39 PSF GSL - ROOF MOUNTED SOLAR -MEAD WORKS ADDITION BLOCK 3, LOT 4"),
        }
        when = date(2026, 12, 16)
        positive = [row(number, issued, scope, title) for number, (issued, title) in controls.items()]
        example = controls["B2606979"][1]
        wrong = [
            row("B2607901", "2026-12-15", scope, example + " AND ATTACHED ADU"),
            row("B2607902", "2026-12-15", scope, example + " SECOND STORY ADDITION"),
            row("B2607903", "2026-12-15", scope, example + " AND REMODEL"),
            row("B2607904", "2026-12-15", scope, example, status="READY TO ISSUE"),
            row("B2607905", "2026-12-15", "Residential Addition", example),
            row("B2607906", "2026-12-15", scope, "RV BAY AND GARAGE WITH ROOF MOUNTED SOLAR"),
            row("B2607907", "2026-12-15", scope, "NEW SFR W/ ATTACHED GARAGE MEAD WORKS ADDITION, BLOCK 4"),
        ]
        result = parse_rows([FIELDS, *positive, *wrong, *positive], today=when, digest="control")
        self.assertEqual([(p.permit_number, p.issued_date) for p in result.permits],
                         [(number, control[0]) for number, control in controls.items()])
        self.assertTrue(all(p.units == 1 and p.building_use == "Single Family" for p in result.permits))
        other = [row(number, issued, scope, title, issuer="Rockford") for number, (issued, title) in controls.items()]
        self.assertFalse(parse_rows([FIELDS, *other], today=when, digest="control", jurisdiction="Rockford").permits)

    def test_disputed_final_status_does_not_depend_on_row_order(self):
        source = "Residential New Dwelling"
        initial = row("B2607219", "2026-11-19", source, "NEW SFD")
        final = row("B2607219", "2026-11-19", source, "NEW SFD", status="FINALED", final="2026-11-23")
        other = row("B2605460", "2026-11-25", source, "NEW DUPLEX")
        for order in ([initial, final], [final, initial]):
            result = parse_rows([FIELDS, *order, other], today=TODAY, digest="control")
            self.assertEqual([p.permit_number for p in result.permits], ["B2605460"])

    def test_bad_schema_and_unverifiable_result_fail(self):
        with self.assertRaisesRegex(ValueError, "expected permit columns"):
            parse_rows([("Permit Number", "Final Date")], today=TODAY, digest="control")
        with self.assertRaisesRegex(ValueError, "no verifiable recent county-issued"):
            parse_rows([FIELDS], today=TODAY, digest="control")

    def test_allows_only_the_same_arcgis_workbook_redirect(self):
        session = MagicMock()
        redirects = MagicMock()
        redirects.__enter__.return_value = redirects
        redirects.status_code = 302
        redirects.headers = {
            "Location": f"/itemdata/{'a' * 32}/{ITEM_ID}/BuildingAndPlanningPermits.xls?signature=fixture",
        }
        workbook = MagicMock()
        workbook.__enter__.return_value = workbook
        workbook.status_code = 200
        workbook.headers = {"Content-Length": str(len(OLE_SIGNATURE))}
        workbook.iter_content.return_value = [OLE_SIGNATURE]
        session.get.side_effect = [redirects, workbook]

        self.assertEqual(download_workbook(session), OLE_SIGNATURE)
        self.assertEqual(session.get.call_args_list[0].args[0], DOWNLOAD_URL)
        self.assertFalse(session.get.call_args_list[1].kwargs["allow_redirects"])
        redirects.headers["Location"] = "https://other.example/BuildingAndPlanningPermits.xls"
        session.get.reset_mock(side_effect=True)
        session.get.return_value = redirects
        with self.assertRaisesRegex(ValueError, "outside the expected ArcGIS path"):
            download_workbook(session)
        session.get.assert_called_once()
