import unittest

from washington_permits.franklin_planning_intake import (
    merge_events,
    parse_agenda,
    reviewed_recommendation,
)


BASE = "https://www.franklincountywa.gov/AgendaCenter/ViewFile/"
OCT = BASE + "Agenda/_10062026-305?html=true"
NOV = BASE + "Agenda/_11032026-309?html=true"
MINUTES = BASE + "Item/269?fileID=846#page=3"
FIRST = "2026-12-11T18:04:00-07:00"
SECOND = "2026-12-11T18:05:00-07:00"


def item(title, description="", file_id=820):
    return f"""<div class="item level1"><div class="content">
    <h1 class="title">{title}</h1><div class="desc"><p>{description}</p></div>
    <div class="documents"><a class="file" href="/AgendaCenter/ViewFile/Item/248?fileID={file_id}">Packet</a></div>
    </div></div>"""


OCTOBER = item("AGENDA - October 6, 2026 Regular Planning Commission Meeting") + item(
    "ITEM #3: CUP 2026-07 Linman DADU", "Construction of a detached accessory dwelling unit, approximately 1,600 sq. ft."
)
NOVEMBER = item("AGENDA - November 3, 2026 Regular Planning Commission Meeting") + item(
    "Item #1: CUP 2026-08/SEPA 2026-15 Corteva wheat seed facility",
    "The proposed new building footprint is approximately 125 ft by 300 ft.",
    file_id=841,
)


class FranklinPlanningIntakeTests(unittest.TestCase):
    def test_two_official_agenda_windows_yield_distinct_county_case_events(self):
        rows = parse_agenda(OCT, OCTOBER) + parse_agenda(NOV, NOVEMBER)
        self.assertEqual([(r["case_reference"], r["event_date"]) for r in rows], [
            ("CUP 2026-07", "2026-10-06"), ("CUP 2026-08", "2026-11-03"),
        ])
        self.assertTrue(all(r["jurisdiction"] == "Franklin County" and r["record_kind"] == "land_use_planning" for r in rows))
        self.assertTrue(all("issue_date" not in r for r in rows))
        self.assertEqual(rows[1]["related_sepa_reference"], "SEPA 2026-15")

    def test_repeat_observations_deduplicate_and_keep_first_seen(self):
        rows = parse_agenda(NOV, NOVEMBER + NOVEMBER[NOVEMBER.index('<div class="item', 1):])
        first = merge_events(None, rows, FIRST)
        second = merge_events(first, rows + rows, SECOND)
        event, = second["events"]
        self.assertEqual(event["first_observed_at"], FIRST)
        self.assertEqual(event["last_observed_at"], SECOND)
        self.assertEqual(event["revisions"], [])

    def test_same_event_amendment_adds_revision_and_other_cases_persist(self):
        old = parse_agenda(OCT, OCTOBER) + parse_agenda(NOV, NOVEMBER)
        corrected = parse_agenda(NOV, NOVEMBER.replace("125 ft", "126 ft"))
        first = merge_events(None, old, FIRST)
        second = merge_events(first, corrected, SECOND)
        self.assertEqual(second["events"][0], first["events"][0])
        updated = second["events"][1]
        self.assertEqual(updated["id"], first["events"][1]["id"])
        self.assertIn("126 ft", updated["record"]["description"])
        self.assertEqual(updated["revisions"], [{"observed_at": FIRST, "record": old[1]}])
        self.assertIn("125 ft", first["events"][1]["record"]["description"])

    def test_reviewed_minutes_add_recommendation_without_implying_approval(self):
        agenda, = parse_agenda(NOV, NOVEMBER)
        recommendation = reviewed_recommendation(
            agenda, "2026-11-03", MINUTES, "Planning Commission forwarded a positive recommendation for Site A."
        )
        events = merge_events(None, [agenda, recommendation], FIRST)["events"]
        self.assertEqual(len({event["case_id"] for event in events}), 1)
        self.assertEqual({event["record"]["event_kind"] for event in events},
                         {"planning_hearing_listed", "planning_commission_recommendation"})
        self.assertTrue(all("issue_date" not in event["record"] for event in events))
        self.assertEqual(recommendation["source_url"], MINUTES)

    def test_wrong_date_city_or_document_authority_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "did not reconcile"):
            parse_agenda(OCT, NOVEMBER)
        with self.assertRaisesRegex(ValueError, "evidence URL"):
            parse_agenda(OCT, OCTOBER.replace('href="/', 'href="https://www.pasco-wa.gov/'))
        agenda, = parse_agenda(NOV, NOVEMBER)
        with self.assertRaisesRegex(ValueError, "matching hearing"):
            reviewed_recommendation(agenda, "2026-12-02", MINUTES, "Positive recommendation")
        with self.assertRaisesRegex(ValueError, "Unexpected land-use event"):
            merge_events(None, [{**agenda, "jurisdiction": "Pasco"}], FIRST)
        with self.assertRaisesRegex(ValueError, "Unexpected land-use event"):
            merge_events(None, [{**agenda, "event_kind": "permit_issued"}], FIRST)

    def test_conflicting_duplicate_and_invalid_markup_fail(self):
        with self.assertRaisesRegex(ValueError, "Conflicting entries"):
            parse_agenda(NOV, NOVEMBER + item(
                "Item #1: CUP 2026-08/SEPA 2026-15 Different project", "Unreconciled."
            ))
        with self.assertRaisesRegex(ValueError, "No Franklin County planning case"):
            parse_agenda(NOV, item("AGENDA - November 3, 2026 Regular Planning Commission Meeting"))


if __name__ == "__main__":
    unittest.main()
