import csv
from datetime import datetime
from io import StringIO
import json
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
import unittest

from washington_permits.franklin_planning_publish import INTAKE, OUTPUT_NAME, publishable, run


ROOT = Path(__file__).resolve().parents[1]
NOW = datetime.fromisoformat("2026-12-12T01:30:00+00:00")


class FranklinPublicationTests(unittest.TestCase):
    def test_reviewed_intake_matches_exact_exports_and_leaves_other_ledgers_untouched(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "data").mkdir()
            copyfile(ROOT / INTAKE, root / INTAKE)
            other = (
                "data/permits.json", "data/sepa-state.json", "data/pasco-development-state.json",
                "public/planning.html", "public/data/permits.json", "public/data/pasco-development.json",
                "public/data/sepa-planning.json", "public/feeds/new-construction.xml",
            )
            for filename in other:
                path = root / filename
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(filename, encoding="utf-8")

            payload = run(root, now=NOW)
            outputs = root / "public/data"
            raw_json = (outputs / f"{OUTPUT_NAME}.json").read_text(encoding="utf-8")
            raw_csv = (outputs / f"{OUTPUT_NAME}.csv").read_bytes().decode("utf-8")
            reader = (outputs / f"{OUTPUT_NAME}.csv.html").read_text(encoding="utf-8")
            self.assertEqual(payload, json.loads(raw_json))
            self.assertEqual(payload["source_health"]["case_count"], 7)
            self.assertEqual(payload["source_health"]["event_count"], 8)
            events = payload["events"]
            self.assertEqual(payload["source_health"]["latest_agenda_date"], "2026-12-01")
            self.assertEqual([(row["id"], row["event_date"], row["source_url"])
                              for row in csv.DictReader(StringIO(raw_csv))],
                             [(row["id"], row["event_date"], row["source_url"]) for row in events])
            self.assertTrue(all(row["jurisdiction"] == "Franklin County" and "issue_date" not in row for row in events))
            event, = [row for row in events if row["event_kind"] == "planning_commission_recommendation"]
            self.assertEqual((event["case_reference"], event["event_date"]), ("CUP 2026-08", "2026-11-03"))
            self.assertTrue(event["source_url"].endswith("fileID=846#page=3"))
            self.assertIn("Commission recommendation", reader)
            self.assertEqual(reader.count("<article "), 8)
            self.assertIn('<meta name="viewport"', reader)
            self.assertEqual(run(root, now=NOW), payload)
            self.assertEqual((outputs / f"{OUTPUT_NAME}.json").read_text(encoding="utf-8"), raw_json)
            self.assertEqual(sorted(path.name for path in outputs.glob(f"{OUTPUT_NAME}.*")),
                             [f"{OUTPUT_NAME}.csv", f"{OUTPUT_NAME}.csv.html", f"{OUTPUT_NAME}.json"])
            for filename in other:
                self.assertEqual((root / filename).read_text(encoding="utf-8"), filename)

    def test_unreviewed_or_cross_jurisdiction_record_fails_closed(self):
        data = json.loads((ROOT / INTAKE).read_text(encoding="utf-8"))
        data["events"][0]["record"]["source_document_url"] = "https://www.pasco-wa.gov/document"
        with self.assertRaisesRegex(ValueError, "evidence URL"):
            publishable(data, NOW)
        data = json.loads((ROOT / INTAKE).read_text(encoding="utf-8"))
        data["events"].append(data["events"][0])
        with self.assertRaisesRegex(ValueError, "duplicate"):
            publishable(data, NOW)


if __name__ == "__main__":
    unittest.main()
