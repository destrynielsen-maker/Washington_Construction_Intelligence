"""Read saved Franklin County Planning Commission agendas for standalone review."""

from __future__ import annotations

import argparse
from datetime import date, datetime
from html.parser import HTMLParser
import json
from pathlib import Path
import re
from urllib.parse import urljoin, urlsplit


INDEX = "https://www.franklincountywa.gov/AgendaCenter/Planning-Commission-2/"
HOST = "www.franklincountywa.gov"
AGENDA_PATH = re.compile(r"/AgendaCenter/ViewFile/Agenda/_(\d{8})-\d+")
DOCUMENT_PATH = re.compile(r"/AgendaCenter/ViewFile/Item/\d+")
CASE = re.compile(
    r"ITEM\s*#?\s*\d+\s*:\s*([A-Z]{2,8}\s+\d{4}-\d{1,4})"
    r"(?:\s*/\s*(SEPA\s+\d{4}-\d{1,4}))?\s+(.+)",
    re.I,
)


def text(parts):
    return " ".join(" ".join(parts).split())


def county_url(value, kind):
    url = urlsplit(urljoin(INDEX, value))
    path_rule, query_rule = {
        "agenda": (AGENDA_PATH, r"html=true"),
        "document": (DOCUMENT_PATH, r"fileID=\d+"),
    }[kind]
    if (url.scheme != "https" or url.netloc != HOST or not path_rule.fullmatch(url.path)
            or not re.fullmatch(query_rule, url.query) or url.fragment):
        raise ValueError("Unexpected Franklin County planning evidence URL.")
    return url.geturl()


class AgendaMarkup(HTMLParser):
    def __init__(self):
        super().__init__()
        self.items = []
        self.item = None
        self.depth = 0
        self.description_depth = 0
        self.heading = False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        classes = set(attrs.get("class", "").split())
        if tag == "div":
            if {"item", "level1"} <= classes:
                if self.item is not None:
                    raise ValueError("Nested Franklin County agenda items.")
                self.item = {"title": [], "description": [], "links": []}
            if self.item is not None:
                self.depth += 1
                if "desc" in classes:
                    self.description_depth = self.depth
        if self.item is None:
            return
        if tag == "h1" and "title" in classes:
            self.heading = True
        if tag == "a" and "file" in classes:
            self.item["links"].append(county_url(attrs.get("href"), "document"))

    def handle_endtag(self, tag):
        if tag == "h1":
            self.heading = False
        if tag == "div" and self.item is not None:
            if self.depth == self.description_depth:
                self.description_depth = 0
            self.depth -= 1
            if self.depth == 0:
                self.items.append(self.item)
                self.item = None

    def handle_data(self, data):
        if self.item is not None:
            if self.heading:
                self.item["title"].append(data)
            elif self.description_depth:
                self.item["description"].append(data)


def parse_agenda(source_url, markup):
    source_url = county_url(source_url, "agenda")
    meeting = datetime.strptime(AGENDA_PATH.fullmatch(urlsplit(source_url).path)[1], "%m%d%Y").date()
    parsed = AgendaMarkup()
    parsed.feed(markup)
    parsed.close()
    header = f"AGENDA - {meeting:%B} {meeting.day}, {meeting:%Y} Regular Planning Commission Meeting"
    if parsed.item is not None or not parsed.items or text(parsed.items[0]["title"]) != header:
        raise ValueError("Franklin County agenda markup or meeting date did not reconcile.")
    results = {}
    for item in parsed.items:
        title = text(item["title"])
        match = CASE.fullmatch(title)
        if match is None:
            if re.match(r"ITEM\s*#", title, re.I):
                raise ValueError(f"Unexpected Franklin County case heading: {title!r}")
            continue
        case, sepa, name = match.groups()
        if case.upper().startswith("SEPA "):
            raise ValueError("A SEPA-only identifier cannot serve as a local case number.")
        description = text(item["description"])
        if len(item["links"]) != 1 or not description:
            raise ValueError(f"Case {case} has incomplete agenda evidence.")
        case = case.upper()
        record = {
            "jurisdiction": "Franklin County",
            "record_kind": "land_use_planning",
            "case_reference": case,
            "related_sepa_reference": sepa.upper() if sepa else None,
            "project_name": name,
            "description": description,
            "event_kind": "planning_hearing_listed",
            "event_date": meeting.isoformat(),
            "source_url": source_url,
            "source_document_url": item["links"][0],
        }
        key = record_key(record)
        if key in results and results[key] != record:
            raise ValueError(f"Conflicting entries for Franklin County case {case}.")
        results[key] = record
    if not results:
        raise ValueError("No Franklin County planning case entries found in this agenda.")
    return list(results.values())


def record_key(record):
    if (record["jurisdiction"] != "Franklin County" or record["record_kind"] != "land_use_planning"
            or record["event_kind"] not in {"planning_hearing_listed", "planning_commission_recommendation"}
            or not re.fullmatch(r"[A-Z]{2,8} \d{4}-\d{1,4}", record["case_reference"])
            or record["case_reference"].startswith("SEPA ")
            or date.fromisoformat(record["event_date"]).isoformat() != record["event_date"]):
        raise ValueError("Unexpected land-use event for Franklin County agenda intake.")
    case = record["case_reference"].lower().replace(" ", "-")
    return f"WA:franklin-county-planning:{case}:{record['event_kind']}:{record['event_date']}"


def reviewed_recommendation(agenda_record, event_date, minutes_url, summary):
    """Accept a human-reviewed recommendation tied to a matching public hearing."""
    evidence = urlsplit(minutes_url)
    if (agenda_record["jurisdiction"] != "Franklin County"
            or agenda_record["event_kind"] != "planning_hearing_listed"
            or date.fromisoformat(event_date).isoformat() != agenda_record["event_date"]
            or not re.fullmatch(r"page=[1-9]\d*", evidence.fragment) or not summary.strip()):
        raise ValueError("A Franklin County recommendation needs a matching hearing and minutes page.")
    county_url(evidence._replace(fragment="").geturl(), "document")
    return {
        **agenda_record,
        "event_kind": "planning_commission_recommendation",
        "event_date": event_date,
        "source_url": minutes_url,
        "recommendation_summary": summary,
    }


def merge_events(prior, records, observed_at):
    """Preserve prior observations and record revisions for identical case events."""
    timestamp = datetime.fromisoformat(observed_at)
    if timestamp.tzinfo is None:
        raise ValueError("An explicit observation timezone is required.")
    updates = {}
    for record in records:
        key = record_key(record)
        if key in updates and updates[key] != record:
            raise ValueError(f"Conflicting Franklin County snapshots for {key}.")
        updates[key] = record
    previous_events = prior["events"] if prior else []
    events = {event["id"]: event for event in previous_events}
    if len(events) != len(previous_events) or any(key != record_key(event["record"]) for key, event in events.items()):
        raise ValueError("Unexpected prior Franklin County planning snapshot.")
    for key, record in updates.items():
        previous = events.get(key)
        revisions = list(previous["revisions"]) if previous else []
        if previous and datetime.fromisoformat(previous["last_observed_at"]) > timestamp:
            raise ValueError("An observation cannot predate the saved Franklin County observation.")
        if previous and previous["record"] != record:
            revisions.append({"observed_at": previous["last_observed_at"], "record": previous["record"]})
        events[key] = {
            "id": key,
            "case_id": f"WA:franklin-county-planning:{record['case_reference'].lower().replace(' ', '-')}",
            "first_observed_at": previous["first_observed_at"] if previous else observed_at,
            "last_observed_at": observed_at,
            "record": record,
            "revisions": revisions,
        }
    return {"events": [events[key] for key in sorted(events)]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--agenda", nargs=2, action="append", metavar=("OFFICIAL_URL", "HTML"), required=True)
    parser.add_argument("--observed-at", required=True)
    parser.add_argument("--prior", type=Path)
    args = parser.parse_args()
    rows = [
        row for url, file in args.agenda
        for row in parse_agenda(url, Path(file).read_text(encoding="utf-8-sig"))
    ]
    prior = json.loads(args.prior.read_text(encoding="utf-8")) if args.prior else None
    print(json.dumps(merge_events(prior, rows, args.observed_at), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
