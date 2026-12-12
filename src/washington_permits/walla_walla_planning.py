"""Publish a reviewed Walla Walla County planning edition separately from permits."""

from __future__ import annotations

import csv
from datetime import date, datetime, timezone
from html import escape
import io
import json
from pathlib import Path
import re
from urllib.parse import urlsplit


ISSUER = "Walla Walla County"
INDEX = "https://www.wwcowa.gov/government/community_development/publicnotices.php"
NAME = "walla-walla-county-planning"
INTAKE = Path("data") / f"{NAME}-intake.json"
RECORD_KIND = "land_use_planning"
STAGES = {
    "application_notice": "Application notice",
    "hearing_listed": "Scheduled hearing",
    "conditional_plat_approval": "Conditional plat approval",
}
FIELDS = (
    "id", "case_id", "record_kind", "jurisdiction", "case_reference", "event_kind",
    "event_date", "project_name", "description", "source_url", "document_sha256",
)


def build_payload(intake, now):
    if intake["issuer"] != ISSUER:
        raise ValueError("Unexpected reviewed planning issuer.")
    reviewed_at = datetime.fromisoformat(intake["reviewed_at"])
    start = date.fromisoformat(intake["period_start"])
    end = date.fromisoformat(intake["period_end"])
    if reviewed_at.tzinfo is None or reviewed_at > now or not start <= end <= reviewed_at.date():
        raise ValueError("Invalid planning review period.")
    if not intake["next_edition"].strip():
        raise ValueError("Next edition to review is required.")
    events = []
    for row in intake["events"]:
        reference = row["case_reference"]
        day = date.fromisoformat(row["event_date"])
        source = urlsplit(row["source_url"])
        if (not re.fullmatch(r"(?:SUB|SDP|CUP)\d{2}-\d{2}", reference)
                or row["event_kind"] not in STAGES or not start <= day <= end
                or source.scheme != "https" or source.netloc != "www.wwcowa.gov"
                or not source.path.startswith("/document_center/commdev/")
                or not source.path.endswith(".pdf")
                or not re.fullmatch(r"page=[1-9]\d*", source.fragment)
                or not re.fullmatch(r"[a-f0-9]{64}", row["document_sha256"])):
            raise ValueError(f"Invalid planning evidence for {reference}.")
        case_id = f"wa:walla-walla-county:{reference.lower()}"
        events.append({
            **row,
            "case_id": case_id,
            "id": f"{case_id}:{row['event_kind']}:{row['event_date']}",
            "record_kind": RECORD_KIND,
            "jurisdiction": ISSUER,
        })
    if not events or len({row["id"] for row in events}) != len(events):
        raise ValueError("Planning milestones must be nonempty and unique.")
    return {
        "schema_version": 1,
        "issuer": ISSUER,
        "record_kind": RECORD_KIND,
        "source_url": INDEX,
        "scope": intake["scope"],
        "source_health": {
            "status": "manually_reviewed",
            "collection_method": "Reviewed county public notices",
            "last_reviewed_at": intake["reviewed_at"],
            "reviewed_period_start": intake["period_start"],
            "reviewed_period_end": intake["period_end"],
            "latest_official_date": max(row["event_date"] for row in events),
            "next_edition": intake["next_edition"],
            "case_count": len({row["case_id"] for row in events}),
            "event_count": len(events),
        },
        "events": sorted(events, key=lambda row: (row["event_date"], row["id"]), reverse=True),
    }


def render_reader(payload):
    health = payload["source_health"]
    articles = []
    for row in payload["events"]:
        articles.append(f"""<article data-event-id="{escape(row['id'])}">
<h2>{escape(row['case_reference'])} · {escape(row['project_name'])}</h2>
<p><time>{escape(row['event_date'])}</time> · {escape(STAGES[row['event_kind']])}</p>
<p>{escape(row['description'])}</p><p><a href="{escape(row['source_url'])}">Official notice evidence</a></p>
</article>""")
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{ISSUER} planning</title>
<style>:root{{color-scheme:light dark}}body{{font:1rem/1.5 system-ui,sans-serif;margin:0}}
main{{max-width:58rem;margin:auto;padding:clamp(1rem,4vw,2rem)}}article{{padding:.75rem 0;border-top:1px solid}}
h2{{font-size:1.2rem}}a{{text-underline-offset:.2em}}</style></head>
<body><main><p><a href="../">Washington dashboard</a></p><h1>{ISSUER} planning</h1>
<p>{escape(payload['scope'])}</p>
<p>{health['case_count']} cases · {health['event_count']} planning observations.
Reviewed edition <time>{health['reviewed_period_start']}</time> through <time>{health['reviewed_period_end']}</time>.
Last reviewed <time>{escape(health['last_reviewed_at'][:10])}</time> UTC.</p>
<p>Next edition to review — {escape(health['next_edition'])}</p>
<p><a href="{NAME}.csv">Download CSV</a> · <a href="{NAME}.json">JSON and source health</a>
· <a href="{INDEX}">Official public notices</a></p>
{''.join(articles)}</main></body></html>"""


def run(root, now=None):
    payload = build_payload(
        json.loads((root / INTAKE).read_text(encoding="utf-8")),
        now or datetime.now(timezone.utc),
    )
    csv_stream = io.StringIO(newline="")
    writer = csv.DictWriter(csv_stream, fieldnames=FIELDS, extrasaction="ignore")
    writer.writeheader()
    writer.writerows(payload["events"])
    output = root / "public" / "data"
    output.mkdir(parents=True, exist_ok=True)
    for name, content in {
        f"{NAME}.json": json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
        f"{NAME}.csv": csv_stream.getvalue(),
        f"{NAME}.csv.html": render_reader(payload),
    }.items():
        (output / name).write_text(content, encoding="utf-8", newline="")
    return payload


if __name__ == "__main__":
    print(json.dumps(run(Path.cwd())["source_health"], sort_keys=True))
