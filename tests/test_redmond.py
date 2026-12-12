"""Controls for Redmond's narrow official issued-building scope."""

import csv
from datetime import date
import json
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from xml.etree import ElementTree

from washington_permits import pipeline
from washington_permits.classify import classify_permit
from washington_permits.collectors.redmond import RedmondPermitCollector, _single_family_home
from washington_permits.storage import load_permits


CONTROL_DATE = date(2026, 12, 11)
CONTROLS = {
    "BLDG-2025-08318": "cf77670c-5c03-45b9-8011-00dc6c431c45",
    "BLDG-2025-08319": "d1b3cd8d-8886-4522-ba5a-89253dce0f78",
}


class RedmondScopeTests(unittest.TestCase):
    def test_requires_explicit_new_primary_building_and_redmond_address(self):
        source = {
            "CaseType": "Residential - New",
            "CaseWorkclass": "New",
            "CaseStatus": "Issued",
            "Description": "Construction of a new (2) story SFR with covered deck",
            "AddressDisplay": "23 EXAMPLE ST REDMOND WA 98052",
        }
        permit_id = "BLDG-2026-09876"
        identity = "9eead94d-722c-454c-b742-90eb3796c482"
        permit = classify_permit(_single_family_home(source, permit_id, identity, "2026-12-10"))
        self.assertEqual(permit.classification, "SINGLE_FAMILY")
        self.assertTrue(permit.qualifies)
        for field, wrong in (
            ("CaseType", "Residential - Addition"),
            ("CaseStatus", "Applied"),
            ("AddressDisplay", "23 EXAMPLE ST BELLEVUE WA 98004"),
            ("Description", "Construction of a new accessory dwelling"),
            ("Description", "Construction of a new SFR foundation only"),
        ):
            with self.subTest(field=field, wrong=wrong):
                self.assertIsNone(_single_family_home({**source, field: wrong}, permit_id, identity, "2026-12-10"))


def feed_items(path):
    return {
        item.findtext("guid"): (item.findtext("pubDate"), item.findtext("link"))
        for item in ElementTree.parse(path).findall("./channel/item")
    }


def official():
    collector = RedmondPermitCollector()
    reference = collector.collect(today=CONTROL_DATE)
    collector.lookback_days = 4
    short = collector.collect(today=CONTROL_DATE)
    assert short.permits == reference.permits and short.observed_count == reference.observed_count == 2
    permits = {item.permit_number: classify_permit(item) for item in reference.permits}
    assert permits.keys() == CONTROLS.keys()
    for permit_id, identity in CONTROLS.items():
        permit = permits[permit_id]
        assert permit.issued_date == "2026-12-10" and permit.classification == "SINGLE_FAMILY"
        assert permit.address == "13841 NE 80TH ST REDMOND WA 98052"
        assert permit.source_url.endswith("#/permit/" + identity)

    prior_root = Path(__file__).resolve().parents[1]
    with TemporaryDirectory() as scratch:
        path = Path(scratch)
        for directory in ("data", "public"):
            shutil.copytree(prior_root / directory, path / directory)
        ledger = path / "data/permits.json"
        prior = load_permits(ledger)
        with patch.object(pipeline, "COLLECTORS", [collector]):
            with patch.object(collector, "collect", return_value=reference):
                pipeline.run(path)
            refreshed = load_permits(ledger)
            names = sorted((path / "public/feeds").glob("*.xml"))
            live_feeds = {file: feed_items(file) for file in names}
            with patch.object(collector, "collect", side_effect=OSError("isolated Redmond timeout")):
                failure = pipeline.run(path)
        all_keys = {row.key for row in permits.values()}
        assert refreshed.keys() == prior.keys() | all_keys == load_permits(ledger).keys()
        assert all(prior[key].to_dict() == refreshed[key].to_dict() for key in prior.keys() - all_keys)
        assert {key: row.to_dict() for key, row in refreshed.items()} == {
            key: row.to_dict() for key, row in load_permits(ledger).items()
        }
        assert failure["sources"][0]["technical_status"] == "error"
        assert failure["sources"][0]["cached_records"] == 2
        assert all(feed_items(file) == content for file, content in live_feeds.items())
        for file, current in live_feeds.items():
            old = feed_items(prior_root / "public/feeds" / file.name)
            assert all(old[key] == current[key] for key in old.keys() & current.keys())
        public = path / "public/data"
        for slug in ("permits", "scout-redmond"):
            document = json.loads((public / f"{slug}.json").read_text(encoding="utf-8"))["permits"]
            with (public / f"{slug}.csv").open(newline="", encoding="utf-8") as stream:
                published = {row["permit_number"]: row["issued_date"] for row in csv.DictReader(stream)
                             if row["jurisdiction"] == "Redmond"}
            assert published == {row["permit_number"]: row["issued_date"] for row in document
                                 if row["jurisdiction"] == "Redmond"}
            assert set(published) == set(CONTROLS)
        for filename in ("sepa-planning.json", "sepa-planning.csv", "franklin-county-planning.json",
                         "franklin-county-planning.csv", "pasco-development.json"):
            assert (public / filename).read_bytes() == (prior_root / "public/data" / filename).read_bytes()
    print("Two Redmond records through Dec. 10, repeatable issue dates, retained history and planning, and matching CSV and JSON.")


if __name__ == "__main__" and sys.argv[1:] == ["--official"]:
    official()
