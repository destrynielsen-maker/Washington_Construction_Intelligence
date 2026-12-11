import csv
from datetime import datetime, timedelta, timezone
from html import unescape
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from washington_permits import pasco_development as source


NOW = datetime(2026, 12, 11, 8, tzinfo=timezone.utc)


def row(oid, case, status="Under Review", completion=None):
    return {
        "OBJECTID": oid, "PermitNumber": case, "PermitType": "RESIDENTIAL", "ProjectStatus": status,
        "DevelopementName": "Fixture project", "SiteAddress": None, "DateCompleted": completion,
        "NumberOfLots": None, "BuildingSqFt": None,
    }


class PascoDevelopmentTests(unittest.TestCase):
    def test_reconciles_ordered_pages_and_rejects_publisher_count_drift(self):
        metadata = {
            "serviceItemId": source.SOURCE_ITEM_ID, "objectIdField": "OBJECTID", "capabilities": "Query",
            "fields": [{"name": name, "type": "esriFieldTypeDateOnly" if name == "DateCompleted" else "Other"}
                       for name in source.SOURCE_FIELDS],
            "editingInfo": {"dataLastEditDate": int(NOW.timestamp() * 1000)},
        }
        rows = [row(i, f"B26-{i}") for i in range(1, 52)]

        def query(path, settings):
            if not path:
                return metadata
            if "returnCountOnly" in settings:
                return {"count": len(rows)}
            if "returnIdsOnly" in settings:
                return {"objectIds": list(reversed(range(1, 52)))}
            self.assertEqual(settings["returnGeometry"], "false")
            self.assertEqual(settings["orderByFields"], "OBJECTID ASC")
            offset = settings["resultOffset"]
            return {"features": [{"attributes": value} for value in rows[offset:offset + settings["resultRecordCount"]]]}

        self.assertEqual(source.collect(query), (rows, NOW))
        rows.pop()
        with self.assertRaisesRegex(ValueError, "count and IDs"):
            source.collect(query)

    def test_withholds_missing_and_ambiguous_case_references(self):
        rows = [row(1, "SPLAT2025-001"), row(2, "N/A"), row(3, "A2026-001/B2026-002"),
                row(4, "B26-3"), row(5, "B26-3")]
        selected, counts = source.project_records(rows)
        self.assertEqual([p["id"] for p in selected], ["WA:pasco-development:SPLAT2025-001"])
        self.assertEqual(counts, {"missing_or_composite_case_reference": 2, "non_unique_case_reference": 2})
        self.assertIsNone(selected[0]["completion_date"])
        self.assertNotIn("issued_date", selected[0])
        with self.assertRaisesRegex(ValueError, "non-complete"):
            source.project_records([row(1, "B26-1", completion="2026-10-21")])

    def test_repeat_revision_failure_and_access_hold_preserve_history(self):
        edition = datetime(2026, 10, 26, 22, 47, tzinfo=timezone.utc)
        initial = [row(1, "SPLAT2025-001"), row(2, "B26-2", "Under Construction")]
        revised = [row(42, "SPLAT2025-001", "Complete", "2026-10-21")]
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            first = source.run(root, NOW, lambda: (initial, edition))
            self.assertEqual(first["source_health"]["freshness_status"], "stale")
            repeated = source.run(root, NOW + timedelta(days=1), lambda: (initial, edition))
            self.assertTrue(all(len(p["observed_revisions"]) == 1 for p in repeated["projects"]))
            changed = source.run(root, NOW + timedelta(days=2), lambda: (revised, edition))
            items = {p["case_reference"]: p for p in changed["projects"]}
            self.assertFalse(items["B26-2"]["present_in_latest_snapshot"])
            control = items["SPLAT2025-001"]
            self.assertEqual(control["id"], "WA:pasco-development:SPLAT2025-001")
            self.assertEqual(control["completion_date"], "2026-10-21")
            self.assertEqual([item["facts"]["source_status"] for item in control["observed_revisions"]],
                             ["Under Review", "Complete"])
            with patch.object(source, "collect", side_effect=OSError("network failure")) as outage:
                failed = source.run(root, NOW + timedelta(days=3), outage)
            self.assertEqual(failed["source_health"]["status"], "failed")
            self.assertEqual(failed["projects"], changed["projects"])
            self.assertEqual(failed["source_health"]["last_successful_collection_at"],
                             changed["source_health"]["last_successful_collection_at"])
            with patch.object(source, "collect", side_effect=source.AccessDenied("HTTP 403")) as denied:
                held = source.run(root, NOW + timedelta(days=4), denied)
            with patch.object(source, "collect") as blocked:
                retained = source.run(root, NOW + timedelta(days=5), blocked)
            blocked.assert_not_called()
            self.assertEqual(held["source_health"]["status"], "access_hold")
            self.assertEqual(retained["projects"], changed["projects"])

    def test_public_exports_agree_and_preserve_separate_ledgers(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            contents = {
                "data/permits.json": "original issues", "data/sepa-state.json": "original SEPA",
                "public/data/sepa-planning.json": "original notices", "public/feeds/new-construction.xml": "original RSS",
            }
            for relative, value in contents.items():
                target = root / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(value, encoding="utf-8")
            source.run(root, NOW, lambda: ([row(1, "B26-1", "Complete", "2026-10-21")], NOW))
            data = root / "public/data"
            payload = json.loads((data / "pasco-development.json").read_text(encoding="utf-8"))
            raw_csv = (data / "pasco-development.csv").read_bytes().decode("utf-8")
            exported = list(csv.DictReader(raw_csv.splitlines()))
            self.assertEqual(exported[0]["id"], payload["projects"][0]["id"])
            self.assertEqual(exported[0]["completion_date"], payload["projects"][0]["completion_date"])
            fallback = (data / "pasco-development.csv.html").read_text(encoding="utf-8")
            self.assertEqual(unescape(fallback.split("<pre>", 1)[1].split("</pre>", 1)[0]),
                             raw_csv.replace("\r\n", "\n"))
            for relative, value in contents.items():
                self.assertEqual((root / relative).read_text(encoding="utf-8"), value)


if __name__ == "__main__":
    unittest.main()
