import hashlib
import json
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

from washington_permits.sepa_release import PLANNING_PATHS, STATE_PATH, publish, verify_issued_history
from washington_permits.sepa_source import SepaError

from test_sepa import NOW, Source, richland


class SepaReleaseTest(unittest.TestCase):
    def setUp(self):
        temporary = self.enterContext(tempfile.TemporaryDirectory())
        self.workspace = Path(temporary)
        self.repo = self.workspace / "checkout"
        self.issued = {
            "data/permits.json": b"historical issued permits\n",
            "public/index.html": b"issued dashboard\n",
            "public/data/permits.json": b"issued JSON\n",
            "public/data/permits.csv": b"issued CSV\n",
            "public/feeds/all.xml": b"issued RSS GUID\n",
        }
        for relative, contents in self.issued.items():
            path = self.repo / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(contents)

    def assertIssuedUnchanged(self):
        for relative, contents in self.issued.items():
            self.assertEqual((self.repo / relative).read_bytes(), contents)

    def test_initial_failure_preserves_existing_site(self):
        for source in (Source([richland(1, "202604689")], fail_after=0), Source([])):
            with self.subTest(source=source), self.assertRaisesRegex(SepaError, "release_without_verified_history"):
                publish(self.repo, self.workspace, now=NOW, client=source)
            for path in PLANNING_PATHS:
                self.assertFalse((self.repo / "public" / path).exists())
            self.assertFalse((self.repo / STATE_PATH).exists())
            self.assertIssuedUnchanged()

    def test_persists_verified_history_and_marks_failed_refresh(self):
        notices = [richland(1, "202604689"), richland(2, "202604980", documenttypecode="ODNS-M")]
        first = publish(self.repo, self.workspace, now=NOW, client=Source(notices))
        self.assertEqual(first["milestone_ids"], ["WA:ECY:SEPA:202604689", "WA:ECY:SEPA:202604980"])
        self.assertEqual(first["source_health"]["status"], "ok")
        self.assertFalse((self.repo / "public" / STATE_PATH).exists())
        for path, checksum in first["sha256"].items():
            self.assertEqual(hashlib.sha256((self.repo / "public" / path).read_bytes()).hexdigest(), checksum)

        changed = {**notices[0], "proposalname": "Verified revision"}
        next_time = NOW + timedelta(hours=6)
        second = publish(self.repo, self.workspace, now=next_time, client=Source([changed]))
        history = (self.repo / STATE_PATH).read_bytes()
        state = json.loads(history)
        self.assertEqual(second["milestone_ids"], first["milestone_ids"])
        self.assertEqual(second["source_health"]["revisions_count"], 1)
        self.assertEqual(state["revisions"][0]["after"]["proposal_name"], "Verified revision")
        self.assertEqual(state["documents"][first["milestone_ids"][0]]["first_observed_at"], NOW.isoformat())

        failed = publish(self.repo, self.workspace, now=next_time + timedelta(hours=6),
                         client=Source([changed], fail_after=0))
        self.assertEqual(failed["milestone_ids"], second["milestone_ids"])
        self.assertEqual(failed["source_health"]["status"], "error")
        self.assertEqual(failed["source_health"]["last_success_at"], second["source_health"]["last_success_at"])
        self.assertNotEqual(failed["source_health"]["last_attempt_at"], second["source_health"]["last_attempt_at"])
        self.assertEqual(failed["sha256"]["data/sepa-planning.csv"], second["sha256"]["data/sepa-planning.csv"])
        self.assertNotEqual(failed["sha256"]["data/sepa-planning.json"], second["sha256"]["data/sepa-planning.json"])
        self.assertEqual((self.repo / STATE_PATH).read_bytes(), history)
        self.assertIssuedUnchanged()

    def test_invalid_existing_history_blocks_replace(self):
        invalid = self.repo / STATE_PATH
        invalid.write_text("{}", encoding="utf-8")
        source = Source([richland(1, "202604689")])
        with self.assertRaisesRegex(SepaError, "invalid_saved_state"):
            publish(self.repo, self.workspace, now=NOW, client=source)
        self.assertEqual(source.count_queries, [])
        self.assertEqual(invalid.read_text(encoding="utf-8"), "{}")
        self.assertFalse((self.repo / "public" / "planning.html").exists())
        self.assertIssuedUnchanged()

    def test_issued_publication_guard_rejects_missing_duplicate_and_sepa_identity(self):
        issued = {"state": "WA", "jurisdiction": "Yakima County", "permit_number": "BLD2026-00535"}
        new = {**issued, "permit_number": "BLD2026-00536"}
        baseline = self.workspace / "issued-before.json"
        generated = self.repo / "data/permits.json"
        baseline.write_text(json.dumps({"permits": [issued]}), encoding="utf-8")
        generated.write_text(json.dumps({"permits": [issued, new]}), encoding="utf-8")
        self.assertEqual(verify_issued_history(baseline, generated), {
            "prior_issued_history": 1, "retained_issued_history": 2, "new_issued_keys": 1,
        })
        for records, reason in [
            ([new], "issued_history_missing_identities"),
            ([issued, issued], "issued_history_duplicate_identity"),
            ([issued, {**issued, "permit_number": "WA:ECY:SEPA:202604689"}], "sepa_milestone_in_issued_history"),
            ([], "issued_history_empty_or_invalid"),
        ]:
            generated.write_text(json.dumps({"permits": records}), encoding="utf-8")
            with self.subTest(reason=reason), self.assertRaisesRegex(SepaError, reason):
                verify_issued_history(baseline, generated)
        with self.assertRaisesRegex(SepaError, "issued_history_unreadable"):
            verify_issued_history(self.workspace / "absent.json", generated)


if __name__ == "__main__":
    unittest.main()
