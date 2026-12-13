"""Exercise Washington SEPA with read-only source access and disposable state."""

import argparse
import csv
import hashlib
import json
import os
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from xml.etree import ElementTree
from zoneinfo import ZoneInfo

from verify_sepa_browser import verify_browser
from washington_permits.sepa import FRESHNESS_DAYS, OVERLAP_DAYS, PUBLIC_NOTICE_FIELDS, refresh
from washington_permits.sepa_source import RESOURCE, SCOPE, PublicClient, SepaError, collect_snapshot, evidence, verified_documents


REPO = Path(__file__).resolve().parents[1]
PACIFIC = ZoneInfo("America/Los_Angeles")
APPLICATION = "planning_application_notice"
DETERMINATION = "environmental_determination"
BERMUDA = ["WA:richland:PLN-T1-2026-00498", "WA:richland:PLN-T1-2026-00510"]
QUEENSGATE = ["WA:richland:PLN-T3A-2026-00008"]
CONTROLS = {
    "202604576": ("SPOKANE", "liberty-lake", APPLICATION, []),
    "202604689": ("BENTON", "richland", APPLICATION, BERMUDA),
    "202604980": ("BENTON", "richland", DETERMINATION, BERMUDA),
    "202604736": ("BENTON", "richland", APPLICATION, QUEENSGATE),
    "202604979": ("BENTON", "richland", DETERMINATION, QUEENSGATE),
    "202604807": ("FRANKLIN", "pasco", APPLICATION, ["WA:pasco:SEPA2026-028"]),
    "202601229": ("WALLA WALLA", "walla-walla-city", APPLICATION, ["WA:walla-walla-city:PLN4-26-0001"]),
    "202602937": ("WALLA WALLA", "walla-walla-city", APPLICATION, ["WA:walla-walla-city:PLN4-26-0006"]),
    "202604813": ("SPOKANE", "cheney", DETERMINATION, ["WA:cheney:LUA2026-007"]),
}
EXPECTED_COUNTY_SCOPE = {
    "SPOKANE": 9, "BENTON": 5, "FRANKLIN": 2, "WALLA WALLA": 4, "ADAMS": 1,
    "ASOTIN": 1, "COLUMBIA": 1, "GARFIELD": 1, "WHITMAN": 1,
}
FEEDS = ("new-construction", "single-family", "multifamily", "commercial", "top-opportunities")


def require(condition, label):
    if not condition:
        raise RuntimeError(label)


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def digest(value):
    return hashlib.sha256(json.dumps(value, separators=(",", ":"), sort_keys=True).encode()).hexdigest()


def csv_cell(value):
    if isinstance(value, (list, dict)):
        return json.dumps(value, ensure_ascii=False)
    if value is None:
        return ""
    return ("'" if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")) else "") + str(value)


def verify_exports(public):
    path = public / "data"
    snapshot = read_json(path / "sepa-planning.json")
    notices = snapshot["notices"]
    with (path / "sepa-planning.csv").open(encoding="utf-8", newline="") as stream:
        csv_rows = csv.DictReader(stream)
        require(csv_rows.fieldnames == list(PUBLIC_NOTICE_FIELDS), "Unexpected CSV columns")
        expected = [{key: csv_cell(notice[key]) for key in PUBLIC_NOTICE_FIELDS} for notice in notices]
        require(list(csv_rows) == expected, "CSV and JSON differ in values or row order")
    require(all(set(notice) == set(PUBLIC_NOTICE_FIELDS) for notice in notices), "Unexpected JSON notice fields")
    require(notices and len({row["document_id"] for row in notices}) == len(notices), "Missing or duplicate milestones")
    return snapshot


class Recorder:
    def __init__(self):
        self.client = PublicClient()
        self.responses = {}

    def get(self, endpoint, **query):
        value = self.client.get(endpoint, **query)
        self.responses[(endpoint, tuple(sorted(query.items())))] = value
        return value


class Replay:
    def __init__(self, recorder, *, fail_after_page=False):
        self.responses = recorder.responses
        self.fail_after_page = fail_after_page
        self.pages = 0

    def get(self, endpoint, **query):
        if endpoint == RESOURCE and "$order" in query:
            self.pages += 1
            if self.fail_after_page and self.pages > 1:
                raise SepaError("acceptance_induced_failure")
        return self.responses[(endpoint, tuple(sorted(query.items())))]


def verify_scope_and_controls():
    require({county: len(agencies) for county, agencies in SCOPE.items()} == EXPECTED_COUNTY_SCOPE,
            "Configured Eastern Washington scope changed")
    require(SCOPE["FRANKLIN"] == {"Pasco City of": "pasco", "Franklin County": "franklin-county"},
            "Pasco and Franklin County identities changed")
    source = collect_snapshot(
        PublicClient(), date(2026, 3, 1), date(2026, 12, 2), page_size=3,
        sepa_numbers=tuple(CONTROLS),
    )
    rows, exclusions = verified_documents(source.rows)
    require(len(source.rows) == len(rows) == len(CONTROLS) and source.pages == 3 and not exclusions,
            "Official control notices did not reconcile across the three pages")
    actual = {
        row["sepa_number"]: (row["site_county"], row["jurisdiction_id"], row["event_kind"], row["local_case_ids"])
        for row in rows.values()
    }
    require(actual == CONTROLS, "Official control scope, identity, or milestone kind changed")
    return {"notices": len(rows), "pages": source.pages, "revision": source.revision}


def capture(stage, now, page_size):
    recorder = Recorder()
    public, health = refresh(stage, now=now, client=recorder, page_size=page_size)
    require(health["status"] == "ok", f"Public source collection failed: {health['error']}")
    snapshot = verify_exports(public)
    rows = snapshot["notices"]
    require(health == snapshot["source_health"], "Collector health and JSON disagree")
    count = health["transport_record_count"]
    exclusions = health["quarantine_counts"]
    require(not set(exclusions) - {"duplicate_transport_row"}, f"Unexpected source exclusions: {sorted(exclusions)}")
    require(count == len(rows) + exclusions.get("duplicate_transport_row", 0), "Source count and exported row counts differ")
    require(health["pages"] == (count + page_size - 1) // page_size and health["pages"] > 1, "Normal pull did not reconcile across pages")
    require(bool(health["publisher_revision"]), "Publisher revision missing")
    require(health["last_success_at"] == health["last_attempt_at"] == snapshot["generated_at"],
            "Successful refresh timestamps disagree")
    require(health["notice_count"] == health["snapshot_notice_count"] == len(rows), "Reported milestone counts disagree")
    require(health["case_count"] == len({case for row in rows for case in row["local_case_ids"]}), "Reported case count disagrees")
    for row in rows:
        require(SCOPE.get(row["site_county"], {}).get(row["lead_agency"]) == row["jurisdiction_id"],
                "Observed notice outside the configured geographic scope")
        require(row["document_id"] == "WA:ECY:SEPA:" + row["sepa_number"], "Unstable milestone identity")
        require(all(case.startswith("WA:" + row["jurisdiction_id"] + ":") for case in row["local_case_ids"]),
                "Local case lacks the correct authority prefix")
        require(any(health["query_start"] <= (row[field] or "") < health["query_end_exclusive"]
                    for field in ("sepa_document_date", "registry_published_date")), "Observed notice outside the frozen date window")
    for field, metadata in (("sepa_document_date", "latest_document_date"),
                            ("registry_published_date", "latest_publication_date")):
        require(health[metadata] == max(row[field] or "" for row in rows), f"Reported {metadata} disagrees")
    as_of = now.astimezone(PACIFIC).date()
    query_end = as_of + timedelta(days=1)
    require(health["query_end_exclusive"] == query_end.isoformat()
            and health["query_start"] == (query_end - timedelta(days=OVERLAP_DAYS)).isoformat(), "Unexpected collection dates")
    days_old = (as_of - date.fromisoformat(health["latest_publication_date"])).days
    require(0 <= days_old <= FRESHNESS_DAYS and health["days_since_latest_publication"] == days_old
            and health["freshness_status"] == "fresh", "Publisher freshness or date arithmetic did not pass")
    require(health["freshness_threshold_days"] == FRESHNESS_DAYS, "Unexpected freshness threshold")
    return public, snapshot, recorder


def semantic_rows(snapshot):
    return [evidence(row) for row in snapshot["notices"]]


def verify_repeat_and_failure(scratch, now):
    _, first, _ = capture(scratch / "first", now, 100)
    stage = scratch / "repeated"
    public, repeated, recorder = capture(stage, now, 80)
    if semantic_rows(first) != semantic_rows(repeated):
        require(first["source_health"]["publisher_revision"] != repeated["source_health"]["publisher_revision"],
                "Same publisher revision returned different notice evidence")
        print("Publisher changed during acceptance. Rechecking the same frozen window once.", flush=True)
        first = repeated
        stage = scratch / "reselected"
        public, repeated, recorder = capture(stage, now, 100)
    require(semantic_rows(first) == semantic_rows(repeated), "Frozen-window source content did not settle across pulls")
    require(first["source_health"]["query_start"] == repeated["source_health"]["query_start"]
            and first["source_health"]["query_end_exclusive"] == repeated["source_health"]["query_end_exclusive"],
            "Repeated source queries used different windows")
    next_try = now + timedelta(seconds=1)
    failed_try = now + timedelta(seconds=2)
    replay_size = 100 if stage.name == "reselected" else 80
    replayed_public, replayed_health = refresh(stage, now=next_try, page_size=replay_size, client=Replay(recorder))
    replayed = verify_exports(replayed_public)
    require(semantic_rows(repeated) == semantic_rows(replayed), "Replay changed or duplicated milestone evidence")
    require([x["first_observed_at"] for x in repeated["notices"]] == [x["first_observed_at"] for x in replayed["notices"]],
            "Replay reset an observation's original identity date")
    require(replayed_health["revisions_count"] == 0 and replayed_health["last_success_at"] != repeated["source_health"]["last_success_at"],
            "Unchanged replay produced a spurious revision or stalled the refresh timestamp")
    failure = Replay(recorder, fail_after_page=True)
    failed_public, failed_health = refresh(stage, now=failed_try, page_size=replay_size, client=failure)
    failed = verify_exports(failed_public)
    require(failure.pages == 2 and failed_health["status"] == "error"
            and failed_health["error"] == "acceptance_induced_failure", "Partial failure was not reported")
    require(failed_health["last_success_at"] == replayed_health["last_success_at"]
            and failed_health["last_attempt_at"] != replayed_health["last_attempt_at"]
            and failed_health["latest_document_date"] == replayed_health["latest_document_date"]
            and failed_health["latest_publication_date"] == replayed_health["latest_publication_date"],
            "A failed refresh changed last-success evidence")
    require(failed["notices"] == replayed["notices"], "Partial failure changed retained notices")
    require((failed_public.parent / "state.json").read_bytes() == (replayed_public.parent / "state.json").read_bytes(),
            "Partial failure changed persisted state")
    require((failed_public / "data/sepa-planning.csv").read_bytes()
            == (replayed_public / "data/sepa-planning.csv").read_bytes(), "Partial failure changed CSV bytes")
    return replayed_public, failed_public, replayed, [first["source_health"]["pages"], repeated["source_health"]["pages"]]


def verify_issued_isolation(notices):
    def keys(path):
        return [
            f"{row['state']}|{row['jurisdiction'].strip().lower()}|{row['permit_number'].strip().lower()}"
            for row in read_json(path)["permits"]
        ]

    history = keys(REPO / "data/permits.json")
    issued = keys(REPO / "public/data/permits.json")
    with (REPO / "public/data/permits.csv").open(encoding="utf-8", newline="") as stream:
        require([row["key"] for row in csv.DictReader(stream)] == issued, "Issued permit CSV and JSON IDs differ")
    require(len(history) == len(set(history)) and len(issued) == len(set(issued)), "Duplicate issued or historical permit IDs")
    require(issued and set(issued) <= set(history), "An issued entry is missing from history")
    planning_ids = {row["document_id"] for row in notices} | {case for row in notices for case in row["local_case_ids"]}
    require(not planning_ids.intersection(history), "A SEPA identity entered issued permit history")
    rss = {}
    for name in FEEDS:
        ids = [tag.text for tag in ElementTree.parse(REPO / "public/feeds" / (name + ".xml")).findall(".//item/guid")]
        require(ids and len(ids) == len(set(ids)) and set(ids) <= set(issued), f"Invalid or non-issued RSS GUIDs: {name}")
        rss[name] = {"guid_count": len(ids), "ordered_guid_sha256": digest(ids)}
    return {
        "historical_permit_ids": len(history), "issued_permit_ids": len(issued),
        "issued_ordered_ids_sha256": digest(issued), "feeds": rss,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scratch", type=Path, required=True)
    scratch = parser.parse_args().scratch.resolve()
    require(not scratch.is_relative_to(REPO) and not REPO.is_relative_to(scratch), "Scratch must be outside checkout")
    scratch.mkdir(parents=True)
    now = datetime.now(timezone.utc).replace(microsecond=0)
    if now.astimezone(PACIFIC).date() != (now + timedelta(seconds=2)).astimezone(PACIFIC).date():
        now -= timedelta(seconds=2)
    controls = verify_scope_and_controls()
    public, failed_public, snapshot, pages = verify_repeat_and_failure(scratch, now)
    notices = snapshot["notices"]
    issued = verify_issued_isolation(notices)
    browser = verify_browser(public, failed_public)
    report = {
        "tested_head": os.environ.get("SEPA_PR_HEAD"),
        "tested_base": os.environ.get("SEPA_PR_BASE"),
        "tested_merge": os.environ.get("GITHUB_SHA"),
        "controls": controls,
        "source_health": snapshot["source_health"],
        "repeated_live_pages": pages,
        "observed_agency_county_pairs": len({(row["lead_agency"], row["site_county"]) for row in notices}),
        "ordered_milestone_ids_sha256": digest([row["document_id"] for row in notices]),
        "local_case_ids_sha256": digest(sorted({case for row in notices for case in row["local_case_ids"]})),
        "failed_collection_preserved": True,
        "issued": issued,
        "browser": browser,
    }
    (scratch / "evidence.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
