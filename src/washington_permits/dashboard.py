from __future__ import annotations
import csv
import json
import re
from collections import defaultdict
from datetime import date, datetime, timedelta
from html import escape
from pathlib import Path
from zoneinfo import ZoneInfo
from .models import Permit


CSV_FIELDS = ("state", "jurisdiction", "permit_number", "issued_date", "classification", "permit_type",
              "project_name", "address", "contractor", "units", "valuation", "score", "source_url")


def _csv_value(value):
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def _write_permits_csv(path: Path, permits: list[Permit], fields=(*CSV_FIELDS, "source_notice")) -> None:
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(("key", *fields))
        for permit in permits:
            writer.writerow((permit.key, *(_csv_value(getattr(permit, field)) for field in fields)))


SCOUT_FIELDS = (*CSV_FIELDS, "source_name", "status", "source_notice")
SCOUT_ISSUERS = frozenset({
    "Bellevue", "Benton County", "City of Everett", "Grant County", "Kennewick", "Kittitas County", "Liberty Lake", "Moses Lake",
    "City of Spokane", "City of Yakima", "Okanogan County", "Othello", "Pasco", "Pierce County", "Redmond", "Richland", "Spokane County", "Tacoma", "Vancouver", "Yakima County",
})


def _write_scout_exports(data: Path, permits: list[Permit], generated_at: str) -> None:
    end = datetime.fromisoformat(generated_at).astimezone(ZoneInfo("America/Los_Angeles")).date()
    start = (end - timedelta(days=89)).isoformat()
    end_date = end.isoformat()
    groups: dict[str, list[Permit]] = {}
    for permit in permits:
        if permit.jurisdiction not in SCOUT_ISSUERS:
            continue
        group = groups.setdefault(permit.jurisdiction, [])
        if permit.issued_date and start <= permit.issued_date <= end_date:
            group.append(permit)
    links = []
    for issuer, rows in sorted(groups.items()):
        slug = "scout-" + re.sub(r"[^a-z0-9]+", "-", issuer.lower()).strip("-")
        payload = {
            "generated_at": generated_at, "issuer": issuer,
            "source_date_start": start, "source_date_end": end_date,
            "permits": [{"key": permit.key, **{field: getattr(permit, field) for field in SCOUT_FIELDS}}
                        for permit in rows],
        }
        (data / f"{slug}.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        csv_path = data / f"{slug}.csv"
        _write_permits_csv(csv_path, rows, fields=SCOUT_FIELDS)
        content = escape(csv_path.read_text(encoding="utf-8"), quote=False)
        (data / f"{slug}.csv.html").write_text(
            '<!doctype html><html lang="en"><meta charset="utf-8">'
            f"<title>{escape(issuer)} permit CSV</title><h1>{escape(issuer)} permit CSV</h1>"
            f'<p>Generated {escape(generated_at)}. <a href="{slug}.csv">Download CSV</a></p>'
            f"<pre>{content}</pre></html>\n", encoding="utf-8",
        )
        links.append(
            f'<li>{escape(issuer)} ({len(rows)}) <a href="{slug}.json">JSON</a> '
            f'<a href="{slug}.csv">CSV</a> <a href="{slug}.csv.html">CSV reader</a></li>'
        )
    (data / "scout-index.html").write_text(
        '<!doctype html><html lang="en"><meta charset="utf-8">'
        '<title>Washington permit exports for Scout</title>'
        '<h1>Washington permit exports for Scout</h1>'
        f"<p>Generated {escape(generated_at)}. Source dates {start} through {end_date}.</p>"
        '<p><a href="sources.json">Source health and coverage</a> Â· '
        '<a href="permits.json">Statewide JSON</a> Â· <a href="permits.csv">Statewide CSV</a></p><ul>'
        + "".join(links) + "</ul></html>\n", encoding="utf-8",
    )


def write_public_data(public_dir: Path, permits: list[Permit], sources: list[dict], generated_at: str) -> None:
    qualified = [p for p in permits if p.qualifies]
    data = public_dir/"data"; data.mkdir(parents=True, exist_ok=True)
    (data/"permits.json").write_text(json.dumps({"generated_at":generated_at,"permits":[p.to_dict() for p in qualified]}, indent=2), encoding="utf-8")
    _write_permits_csv(data/"permits.csv", qualified)
    _write_scout_exports(data, qualified, generated_at)
    (data/"sources.json").write_text(json.dumps({"generated_at":generated_at,"sources":sources}, indent=2), encoding="utf-8")
    (data/"builders.json").write_text(json.dumps({"generated_at":generated_at,"builders":builder_rollups(qualified)}, indent=2), encoding="utf-8")

def builder_rollups(permits: list[Permit]) -> list[dict]:
    cutoff = (date.today()-timedelta(days=90)).isoformat()
    groups = defaultdict(list)
    for p in permits:
        if p.contractor and p.issued_date >= cutoff:
            groups[p.contractor.strip()].append(p)
    rows=[]
    for contractor, items in groups.items():
        rows.append({
            "contractor":contractor, "permits_90d":len(items),
            "single_family":sum(p.classification=="SINGLE_FAMILY" for p in items),
            "multifamily":sum(p.classification=="MULTIFAMILY" for p in items),
            "commercial":sum(p.classification=="COMMERCIAL" for p in items),
            "combined_valuation":sum(p.valuation or 0 for p in items),
            "jurisdictions":sorted({p.jurisdiction for p in items}),
            "top_score":max((p.score for p in items),default=0),
        })
    return sorted(rows,key=lambda r:(r["permits_90d"],r["combined_valuation"]),reverse=True)
