"""Reviewed planning exhibits attached only to an exact published notice."""

RIDGELINE_NOTICE_ID = "WA:ECY:SEPA:202604576"
RIDGELINE_FILE_NUMBERS = "LUA2026-0045 & LUA2026-0046"
RIDGELINE_PACKET = (
    "https://www.libertylakewa.gov/DocumentCenter/View/10223/"
    "LUA2026-0045LUA2026-0046-NOA-Packet"
)


def reviewed_evidence(notice: dict) -> dict | None:
    """Project source-attributed exhibits without changing the publisher record."""
    if (
        notice["document_id"] != RIDGELINE_NOTICE_ID
        or notice["jurisdiction_id"] != "liberty-lake"
        or notice["local_file_numbers_raw"] != RIDGELINE_FILE_NUMBERS
        or notice["event_kind"] != "planning_application_notice"
        or notice["sepa_document_date"] != "2026-10-26"
    ):
        return None

    return {
        "scope_kind": "proposed_site_plan",
        "scope_summary": "Proposal for 72 apartments in three 3-story buildings, with a leasing office and garages.",
        "proposed_apartments": 72,
        "proposed_apartment_buildings": 3,
        "proposed_building_stories": 3,
        "scope_source_url": f"{RIDGELINE_PACKET}#page=5",
        "organizations": [
            {"name": "Ridgeline Square, LLC", "role": "Owner in City notice", "source_url": f"{RIDGELINE_PACKET}#page=1"},
            {"name": "FAC Acquisitions, LLC", "role": "Applicant in revised environmental checklist",
             "source_url": f"{RIDGELINE_PACKET}#page=5"},
        ],
        "documents": [
            {"title": "City notice of application", "source_url": f"{RIDGELINE_PACKET}#page=1"},
            {"title": "Preliminary record of survey", "source_url": f"{RIDGELINE_PACKET}#page=3"},
            {"title": "Environmental checklist", "source_url": f"{RIDGELINE_PACKET}#page=5"},
            {"title": "Concept site plan", "source_url": f"{RIDGELINE_PACKET}#page=42"},
        ],
        "parcel_resolution": {
            "status": "unresolved",
            "references": [
                {"source": "Ecology register", "parcel_text": notice["site_parcel"], "source_url": notice["source_url"]},
                {"source": "City checklist and concept plan", "parcel_text": "55174.2608",
                 "source_url": f"{RIDGELINE_PACKET}#page=6"},
            ],
        },
    }
