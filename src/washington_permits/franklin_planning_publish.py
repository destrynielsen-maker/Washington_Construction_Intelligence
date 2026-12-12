"""Publish the independent Franklin County hand-reviewed planning view."""

from __future__ import annotations

import argparse
from collections import Counter
import csv
from datetime import datetime, timezone
from html import escape
import io
import json
from pathlib import Path
from urllib.parse import urlsplit

from .dashboard import _csv_value
from .franklin_planning_intake import INDEX, county_url, record_key


INTAKE = "data/franklin-county-planning-intake.json"
OUTPUT_NAME = "franklin-county-planning"
FIELDS = (
    "id", "case_id", "record_kind", "jurisdiction", "case_reference", "related_sepa_reference",
    "project_name", "description", "event_kind", "event_date", "recommendation_summary",
    "source_url", "source_document_url", "first_observed_at", "last_observed_at",
)
LABELS = {
    "planning_hearing_listed": "Hearing listed",
    "planning_commission_recommendation": "Commission recommendation",
}


def publishable(intake, now):
    if intake.get("schema_version") != 1 or intake.get("issuer") != "Franklin County":
        raise ValueError("Unexpected Franklin County planning intake.")
    reviewed = datetime.fromisoformat(intake["reviewed_at"])
    if reviewed.tzinfo is None or reviewed > now:
        raise ValueError("Franklin County review requires a historical timezone-aware timestamp.")
    events = []
    seen = set()
    for entry in intake["events"]:
        record = entry["record"]
        key = record_key(record)
        if entry["id"] != key or key in seen or entry["case_id"] != key.rsplit(":", 2)[0]:
            raise ValueError("Unexpected or duplicate Franklin County intake identity.")
        seen.add(key)
        first = datetime.fromisoformat(entry["first_observed_at"])
        last = datetime.fromisoformat(entry["last_observed_at"])
        if not first <= last <= reviewed:
            raise ValueError("Franklin County intake observations do not reconcile to review time.")
        county_url(record["source_document_url"], "document")
        if record["event_kind"] == "planning_hearing_listed":
            county_url(record["source_url"], "agenda")
        else:
            minutes = urlsplit(record["source_url"])
            county_url(minutes._replace(fragment="").geturl(), "document")
            page = minutes.fragment.removeprefix("page=")
            if (not minutes.fragment.startswith("page=") or not page.isdigit() or int(page) < 1
                    or not record.get("recommendation_summary", "").strip()):
                raise ValueError("Franklin County recommendation requires an exact minutes page.")
        for revision in entry["revisions"]:
            if record_key(revision["record"]) != key:
                raise ValueError("Franklin County revision identifies a different case event.")
        events.append({field: entry.get(field, record.get(field)) for field in FIELDS} | {
            "revisions": entry["revisions"],
        })
    if not events:
        raise ValueError("Franklin County planning intake is empty.")
    counts = dict(Counter(row["event_kind"] for row in events))
    return {
        "schema_version": 1,
        "issuer": "Franklin County",
        "record_kind": "land_use_planning",
        "source_url": INDEX,
        "date_basis": "Official Planning Commission meeting dates. Review dates record when the intake was checked.",
        "scope": "County agenda items and reviewed Planning Commission recommendations. These are land-use planning observations.",
        "source_health": {
            "status": "manually_reviewed",
            "collection_method": "Reviewed public agenda and minutes intake",
            "last_reviewed_at": intake["reviewed_at"],
            "latest_agenda_date": max(row["event_date"] for row in events if row["event_kind"] == "planning_hearing_listed"),
            "case_count": len({row["case_id"] for row in events}),
            "event_count": len(events),
            "event_type_counts": counts,
        },
        "events": sorted(events, key=lambda row: (row["event_date"], row["id"]), reverse=True),
    }


def csv_text(events):
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=FIELDS)
    writer.writeheader()
    writer.writerows({field: _csv_value(row[field]) for field in FIELDS} for row in events)
    return stream.getvalue()


def render_reader(payload):
    health = payload["source_health"]
    items = []
    for row in payload["events"]:
        description = row["recommendation_summary"] or row["description"]
        items.append(f"""<article data-event-id="{escape(row['id'])}">
<h2>{escape(row['case_reference'])} · {escape(row['project_name'])}</h2>
<p><time datetime="{escape(row['event_date'])}">{escape(row['event_date'])}</time> · {escape(LABELS[row['event_kind']])}</p>
<p>{escape(description)}</p><p><a href="{escape(row['source_url'])}">Official evidence</a>
· <a href="{escape(row['source_document_url'])}">Case packet</a></p></article>""")
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Franklin County planning</title>
<style>:root{{color-scheme:light dark}}body{{font:1rem/1.5 system-ui,sans-serif;margin:0}}
main{{max-width:58rem;margin:auto;padding:clamp(1rem,4vw,2rem)}}article{{padding:.75rem 0;border-top:1px solid}}
h2{{font-size:1.2rem}}a{{text-underline-offset:.2em}}</style></head>
<body><main><p><a href="../">Washington dashboard</a></p><h1>Franklin County planning</h1>
<p>{escape(payload['scope'])} A Planning Commission recommendation goes to the Board for a decision.</p>
<p>{health['case_count']} cases · {health['event_count']} planning observations.
Latest agenda <time>{escape(health['latest_agenda_date'])}</time>.
Last manual review <time>{escape(health['last_reviewed_at'][:10])}</time> UTC.</p>
<p><a href="{OUTPUT_NAME}.csv">Download CSV</a> · <a href="{OUTPUT_NAME}.json">JSON and source health</a>
· <a href="{INDEX}">Official agenda index</a></p>
{''.join(items)}</main></body></html>"""


def run(root, now=None):
    payload = publishable(
        json.loads((root / INTAKE).read_text(encoding="utf-8")),
        now or datetime.now(timezone.utc),
    )
    outputs = {
        ".json": json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
        ".csv": csv_text(payload["events"]),
        ".csv.html": render_reader(payload),
    }
    destination = root / "public/data"
    destination.mkdir(parents=True, exist_ok=True)
    for extension, value in outputs.items():
        (destination / (OUTPUT_NAME + extension)).write_text(value, encoding="utf-8", newline="")
    return payload


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo-root", type=Path, default=Path.cwd())
    print(json.dumps(run(parser.parse_args().repo_root)["source_health"], sort_keys=True))
