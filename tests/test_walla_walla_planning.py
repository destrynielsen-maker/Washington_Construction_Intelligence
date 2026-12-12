import csv
from datetime import datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import tempfile
import unittest
from urllib.parse import urldefrag
from urllib.request import urlopen

from washington_permits.walla_walla_planning import INTAKE, NAME, build_payload, run


class WallaWallaPlanningTest(unittest.TestCase):
    def setUp(self):
        self.intake = json.loads(INTAKE.read_text(encoding="utf-8"))
        self.now = datetime.fromisoformat("2026-12-13T00:00:00+00:00")

    def test_public_views_agree_and_publishing_preserves_issued_and_sepa(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / INTAKE).parent.mkdir()
            (root / INTAKE).write_text(json.dumps(self.intake), encoding="utf-8")
            preserved = {}
            for relative in ("data/permits.json", "public/data/permits.csv",
                             "public/data/sepa-planning.csv", "public/feeds/new-construction.xml"):
                file = root / relative
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_bytes(b"preserve this")
                preserved[file] = file.read_bytes()
            first = run(root, self.now)
            second = run(root, self.now)
            self.assertEqual(first, second)
            self.assertEqual(first["source_health"]["case_count"], 6)
            self.assertEqual(first["source_health"]["event_count"], 7)
            self.assertEqual(first["source_health"]["latest_official_date"], "2026-12-08")
            self.assertIn("December 29", first["source_health"]["next_edition"])
            output = root / "public/data"
            json_rows = json.loads((output / f"{NAME}.json").read_text(encoding="utf-8"))["events"]
            with (output / f"{NAME}.csv").open(newline="", encoding="utf-8") as handle:
                csv_rows = list(csv.DictReader(handle))
            self.assertEqual(csv_rows, json_rows)
            html = (output / f"{NAME}.csv.html").read_text(encoding="utf-8")
            for row in json_rows:
                self.assertIn(f'data-event-id="{row["id"]}"', html)
                self.assertEqual(row["record_kind"], "land_use_planning")
            self.assertIn("2026-11-19", html)
            self.assertEqual({file: file.read_bytes() for file in preserved}, preserved)

    def test_reject_duplicate_evidence_and_other_hosts(self):
        self.intake["events"].append(self.intake["events"][0].copy())
        with self.assertRaisesRegex(ValueError, "unique"):
            build_payload(self.intake, self.now)
        self.intake["events"].pop()
        self.intake["events"][0]["source_url"] = "https://www.example.org/sub.pdf#page=1"
        with self.assertRaisesRegex(ValueError, "Invalid planning evidence"):
            build_payload(self.intake, self.now)

    @unittest.skipUnless(os.environ.get("VERIFY_WALLA_WALLA_OFFICIAL_PDFS") == "1",
                         "Official evidence fetch is isolated from the ordinary publisher")
    def test_official_pdf_bytes_on_hosted_runner(self):
        payload = build_payload(self.intake, self.now)
        for event in payload["events"]:
            with self.subTest(event=event["id"]):
                url, _ = urldefrag(event["source_url"])
                with urlopen(url, timeout=15) as response:
                    self.assertTrue(response.geturl().startswith("https://www.wwcowa.gov/"))
                    self.assertEqual(sha256(response.read()).hexdigest(), event["document_sha256"])
