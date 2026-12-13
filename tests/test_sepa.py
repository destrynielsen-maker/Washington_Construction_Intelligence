import csv
import json
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from http.client import IncompleteRead
from pathlib import Path
from unittest.mock import patch

from washington_permits.sepa import NOTICE_FIELDS, PUBLIC_NOTICE_FIELDS, refresh
from washington_permits.sepa_evidence import RIDGELINE_NOTICE_ID, RIDGELINE_PACKET
from washington_permits.sepa_source import (
    DATASET, FIELD_TYPES, METADATA, PublicClient, SepaError, collect_snapshot, normalize, territory_filter,
)


NOW = datetime(2026, 12, 2, 4, tzinfo=timezone.utc)
START = date(2026, 8, 4)
END = date(2026, 12, 2)


def richland(row_id, sepa_number, **fields):
    return {
        "separegisterid": str(row_id), "sepanumber": sepa_number, "leadagencyname": "Richland City of",
        "countyname": "BENTON", "leadagencyfilenumber": "PLN-T1-2026-00498, PLN-T1-2026-00510",
        "proposalname": "Infill plan", "documenttypecode": "ODNS/NOA", "leadagencyissuedate": "2026-11-03T00:00:00.000",
        "publisheddate": "2026-11-02T00:00:00.000", **fields,
    }


class Source:
    def __init__(self, rows, *, fail_after=None, markers=None):
        self.rows = rows
        self.fail_after = fail_after
        self.markers = iter(markers) if markers else None
        self.page_queries = []
        self.count_queries = []

    def get(self, endpoint, **query):
        if endpoint == METADATA:
            return {
                "id": DATASET, "rowsUpdatedAt": next(self.markers) if self.markers else "123",
                "columns": [{"fieldName": name, "dataTypeName": kind} for name, kind in FIELD_TYPES.items()],
            }
        where = query["$where"]
        if query["$select"].startswith("count("):
            self.count_queries.append(where)
            return [{"expected": str(len(self.rows)), "high_id": self.rows[-1]["separegisterid"] if self.rows else None}]
        self.page_queries.append(query)
        if self.fail_after is not None and len(self.page_queries) > self.fail_after:
            raise SepaError("network_error")
        cursor = int(where.rsplit(" > ", 1)[-1])
        return [row for row in self.rows if int(row["separegisterid"]) > cursor][:query["$limit"]]


def load_snapshot(public):
    data = public / "data"
    return json.loads((data / "sepa-planning.json").read_text(encoding="utf-8"))


class SepaTest(unittest.TestCase):
    def test_scope_and_pagination_use_exact_geo_and_fixed_watermark(self):
        first = richland(197329, "202604689")
        second = richland(197640, "202604980", documenttypecode="ODNS-M")
        source = Source([first, second])
        snapshot = collect_snapshot(source, START, END, page_size=1, sepa_numbers=("202604689", "202604980"))
        self.assertEqual(snapshot.rows, [first, second])
        self.assertEqual(snapshot.pages, 2)
        self.assertEqual([int(x["$where"].rsplit(" > ", 1)[-1]) for x in source.page_queries], [0, 197329])
        for query in source.page_queries:
            self.assertIn("separegisterid <= 197640", query["$where"])
            self.assertIn("leadagencyissuedate >= '2026-08-04T00:00:00'", query["$where"])
            self.assertIn("publisheddate < '2026-12-02T00:00:00'", query["$where"])
            self.assertEqual(query["$order"], "separegisterid ASC")
        self.assertIn("countyname = 'FRANKLIN' and leadagencyname in ('Pasco City of','Franklin County')", territory_filter())
        self.assertNotIn("Seattle", territory_filter())
        self.assertNotIn("Garfield Town of", territory_filter())
        with self.assertRaisesRegex(SepaError, "unmatched_agency_county"):
            normalize(richland(1, "202604689", countyname="FRANKLIN"))
        pasco = normalize(richland(1, "202604689", countyname="FRANKLIN", **{
            "leadagencyname": "Pasco City of", "leadagencyfilenumber": "PP2025-002",
        }))
        county = normalize(richland(2, "202604690", countyname="FRANKLIN", **{
            "leadagencyname": "Franklin County", "leadagencyfilenumber": "PP2025-002", "sitecityname": "Pasco",
        }))
        self.assertEqual(pasco["local_case_ids"], ["WA:pasco:PP2025-002"])
        self.assertEqual(county["jurisdiction_id"], "franklin-county")
        self.assertEqual(county["local_case_ids"], [])

    def test_retries_whole_snapshot_on_marker_change_and_bounds_errors(self):
        source = Source([richland(1, "202604689")], markers=["old", "new", "new", "new"])
        snapshot = collect_snapshot(source, START, END)
        self.assertEqual(snapshot.revision, "new")
        self.assertEqual(len(source.page_queries), 2)
        self.assertEqual(len(source.count_queries), 4)
        self.assertEqual(collect_snapshot(Source([]), START, END).rows, [])
        with self.assertRaisesRegex(SepaError, "page_budget_exhausted"):
            collect_snapshot(Source([richland(1, "202604689"), richland(2, "202604980")]), START, END,
                             page_size=1, max_pages=1)
        with self.assertRaisesRegex(SepaError, "publisher_revision_changed"):
            collect_snapshot(Source([], markers=["a", "b", "c", "d"]), START, END)

    def test_classification_references_dates_and_source_allowlist(self):
        item = normalize(richland(1, "202604736", documenttypecode="ODNS/NOA-M", **{
            "relatedrecordsdescription": "202604979", "separegisterlink": {"url": "https://example.com/notice"},
            "commentsduedate": None, "applicantname": "Private source field",
        }))
        self.assertEqual(item["event_kind"], "planning_application_notice")
        self.assertEqual(item["related_sepa_numbers"], ["202604979"])
        self.assertEqual(item["local_case_ids"], ["WA:richland:PLN-T1-2026-00498", "WA:richland:PLN-T1-2026-00510"])
        self.assertEqual(item["sepa_document_date"], "2026-11-03")
        self.assertEqual(item["registry_published_date"], "2026-11-02")
        self.assertIsNone(item["comment_deadline"])
        self.assertEqual(item["source_url"], "https://apps.ecology.wa.gov/separ/Main/SEPA/Record.aspx?SEPANumber=202604736")
        self.assertNotIn("applicantname", item)
        self.assertNotIn("issued_date", item)
        self.assertNotIn("planning_approval_date", item)
        item = normalize(richland(1, "202604736", documenttypecode="UNSEEN", leadagencyfilenumber=None))
        self.assertEqual(item["event_kind"], "unclassified_sepa_document")
        self.assertEqual(item["local_case_ids"], [])
        item = normalize(richland(1, "202604736", leadagencyfilenumber="PLN-T1-2026-00498, unverified text"))
        self.assertEqual(item["local_case_ids"], [])

    def test_replay_revision_absence_and_partial_failure_preserve_history(self):
        first = richland(1, "202604689")
        second = richland(2, "202604980", documenttypecode="ODNS-M")
        late = richland(3, "202604500", leadagencyissuedate="2026-08-10", publisheddate="2026-08-09")
        with tempfile.TemporaryDirectory() as folder:
            stage = Path(folder) / "sepa"
            initial, health = refresh(stage, client=Source([first, second]), now=NOW, page_size=1)
            self.assertEqual(health["revisions_count"], 0)
            self.assertEqual(health["last_success_at"], NOW.isoformat())
            self.assertEqual(health["query_start"], START.isoformat())
            self.assertEqual(health["query_end_exclusive"], END.isoformat())
            changed = {**first, "proposalname": "Revised title"}
            later = NOW + timedelta(days=1)
            revised, health = refresh(stage, client=Source([changed, late]), now=later, page_size=1)
            self.assertEqual(health["revisions_count"], 1)
            self.assertEqual(health["case_count"], 2)
            self.assertEqual(health["notice_count"], 3)
            replay, health = refresh(stage, client=Source([changed, late]), now=later + timedelta(hours=1), page_size=1)
            self.assertEqual(health["revisions_count"], 1)
            state = json.loads((replay.parent / "state.json").read_text(encoding="utf-8"))
            revision = state["revisions"][0]
            self.assertEqual(revision["before"]["proposal_name"], "Infill plan")
            self.assertEqual(revision["after"]["proposal_name"], "Revised title")
            self.assertEqual(revision["observed_at"], later.isoformat())
            self.assertEqual(state["documents"]["WA:ECY:SEPA:202604689"]["first_observed_at"], NOW.isoformat())
            failure, failed = refresh(stage, client=Source([first, second], fail_after=1),
                                      now=later + timedelta(days=32), page_size=1)
            self.assertEqual(failed["status"], "error")
            self.assertEqual(failed["freshness_status"], "stale")
            self.assertEqual(failed["last_success_at"], health["last_success_at"])
            self.assertEqual(load_snapshot(failure)["notices"], load_snapshot(replay)["notices"])
            self.assertEqual((failure.parent / "state.json").read_bytes(), (replay.parent / "state.json").read_bytes())
            self.assertEqual(load_snapshot(initial)["source_health"]["notice_count"], 2)
            self.assertEqual(load_snapshot(revised)["source_health"]["revisions_count"], 1)

    def test_duplicate_and_conflicting_rows_and_export_parity(self):
        first = richland(1, "202604689", proposalname="=UNTRUSTED()")
        duplicate = {**first, "separegisterid": "2"}
        conflicting = richland(3, "202604980")
        conflict = {**conflicting, "separegisterid": "4", "proposalname": "Conflicting"}
        bad_date = richland(5, "202604500", leadagencyissuedate="not-a-date")
        out_of_scope = richland(6, "202604501", countyname="KING", leadagencyname="Seattle City of")
        with tempfile.TemporaryDirectory() as folder:
            stage = Path(folder) / "sepa"
            public, health = refresh(stage, client=Source([first, duplicate, conflicting, conflict, bad_date, out_of_scope]), now=NOW)
            self.assertEqual(health["transport_record_count"], 6)
            self.assertEqual(health["notice_count"], 1)
            self.assertEqual(health["quarantine_counts"], {"conflicting_document": 1, "duplicate_transport_row": 1,
                                                         "invalid_calendar_date": 1, "unmatched_agency_county": 1})
            payload = load_snapshot(public)
            with (public / "data" / "sepa-planning.csv").open(encoding="utf-8", newline="") as stream:
                reader = csv.DictReader(stream)
                self.assertEqual(tuple(reader.fieldnames), PUBLIC_NOTICE_FIELDS)
                [row] = list(reader)
            self.assertEqual(row["document_id"], payload["notices"][0]["document_id"])
            self.assertEqual(json.loads(row["local_case_ids"]), payload["notices"][0]["local_case_ids"])
            self.assertEqual(row["proposal_name"], "'=UNTRUSTED()")
            self.assertTrue((public / "planning.html").exists())
            self.assertEqual({path.name for path in (public / "data").iterdir()}, {"sepa-planning.json", "sepa-planning.csv"})

    def test_exact_ridgeline_planning_exhibits_do_not_change_collected_history(self):
        ridgeline = {
            **richland(197214, "202604576"),
            "leadagencyname": "Liberty Lake City of", "countyname": "SPOKANE",
            "leadagencyfilenumber": "LUA2026-0045 & LUA2026-0046",
            "proposalname": "Ridgeline Apartments - 2nd Amendment to BSP2023-0033",
            "leadagencyissuedate": "2026-10-26", "publisheddate": "2026-10-27",
            "siteparcelnumber": "55174.2807, 55174.2808",
        }
        other = {**ridgeline, "sepanumber": "202604577", "separegisterid": "197215"}
        source = Source([ridgeline, other])
        with tempfile.TemporaryDirectory() as folder:
            stage = Path(folder) / "sepa"
            public, health = refresh(stage, client=source, now=NOW)
            [notice, separate] = load_snapshot(public)["notices"]
            self.assertEqual(health["notice_count"], 2)
            self.assertEqual(health["case_count"], 0)
            self.assertEqual(notice["document_id"], RIDGELINE_NOTICE_ID)
            self.assertEqual(notice["local_case_ids"], [])
            self.assertEqual(notice["local_file_numbers_raw"], "LUA2026-0045 & LUA2026-0046")
            self.assertEqual(notice["event_kind"], "planning_application_notice")
            self.assertEqual(notice["sepa_document_date"], "2026-10-26")
            self.assertEqual(notice["site_parcel"], "55174.2807, 55174.2808")
            self.assertIsNone(separate["reviewed_evidence"])
            review = notice["reviewed_evidence"]
            self.assertEqual(
                (review["scope_kind"], review["proposed_apartments"], review["proposed_apartment_buildings"],
                 review["proposed_building_stories"]),
                ("proposed_site_plan", 72, 3, 3),
            )
            self.assertEqual(review["parcel_resolution"]["status"], "unresolved")
            self.assertEqual([reference["parcel_text"] for reference in review["parcel_resolution"]["references"]],
                             ["55174.2807, 55174.2808", "55174.2608"])
            self.assertEqual([item["source_url"] for item in review["documents"]],
                             [f"{RIDGELINE_PACKET}#page={page}" for page in (1, 3, 5, 42)])
            self.assertEqual([(party["name"], party["role"]) for party in review["organizations"]], [
                ("Ridgeline Square, LLC", "Owner in City notice"),
                ("FAC Acquisitions, LLC", "Applicant in revised environmental checklist"),
            ])
            with (public / "data/sepa-planning.csv").open(newline="", encoding="utf-8") as stream:
                reader = csv.DictReader(stream)
                self.assertEqual(tuple(reader.fieldnames[:-1]), NOTICE_FIELDS)
                [exported, separate_export] = list(reader)
            self.assertEqual(json.loads(exported["reviewed_evidence"]), review)
            self.assertEqual(separate_export["reviewed_evidence"], "")
            state = (public.parent / "state.json").read_bytes()
            self.assertNotIn(b"reviewed_evidence", state)
            failed, _ = refresh(stage, client=Source([ridgeline], fail_after=0), now=NOW + timedelta(hours=1))
            self.assertEqual(load_snapshot(failed)["notices"], [notice, separate])
            self.assertEqual((failed.parent / "state.json").read_bytes(), state)

    def test_incomplete_generation_and_invalid_state_never_replace_active_generation(self):
        with tempfile.TemporaryDirectory() as folder:
            stage = Path(folder) / "sepa"
            public, _ = refresh(stage, client=Source([richland(1, "202604689")]), now=NOW)
            manifest = stage / "current.json"
            published = manifest.read_bytes()
            with patch("washington_permits.sepa.shutil.copyfile", side_effect=OSError("test write interruption")):
                with self.assertRaises(OSError):
                    refresh(stage, client=Source([]), now=NOW)
            self.assertEqual(manifest.read_bytes(), published)
            self.assertEqual(load_snapshot(public)["source_health"]["notice_count"], 1)
            manifest.write_text('{"snapshot":"../invalid"}', encoding="utf-8")
            with self.assertRaisesRegex(SepaError, "invalid_saved_state"):
                refresh(stage, client=Source([]), now=NOW)

    def test_truncated_http_body_is_a_bounded_failure(self):
        client = PublicClient()
        with patch.object(client.opener, "open") as request, patch("washington_permits.sepa_source.sleep"):
            response = request.return_value.__enter__.return_value
            response.read1.side_effect = IncompleteRead(b"partial")
            with self.assertRaisesRegex(SepaError, "network_error"):
                client.get(METADATA)
            self.assertEqual(request.call_count, 2)

    def test_all_quarantined_batch_preserves_last_success(self):
        with tempfile.TemporaryDirectory() as folder:
            stage = Path(folder) / "sepa"
            initial, health = refresh(stage, client=Source([richland(1, "202604689")]), now=NOW)
            invalid = richland(3, "202604980", proposalname="\ud800")
            failed, status = refresh(stage, client=Source([invalid]), now=NOW + timedelta(hours=1))
            self.assertEqual(status["status"], "error")
            self.assertEqual(status["error"], "no_verified_documents")
            self.assertEqual(status["quarantine_counts"], {"invalid_text_encoding": 1})
            self.assertEqual(status["last_success_at"], health["last_success_at"])
            self.assertEqual(load_snapshot(failed)["notices"], load_snapshot(initial)["notices"])


if __name__ == "__main__":
    unittest.main()
