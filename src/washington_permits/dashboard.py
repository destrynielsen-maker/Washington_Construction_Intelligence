from __future__ import annotations
import csv
import json
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path
from .models import Permit


CSV_FIELDS = ("state", "jurisdiction", "permit_number", "issued_date", "classification", "permit_type",
              "project_name", "address", "contractor", "units", "valuation", "score", "source_url")


def _csv_value(value):
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def _write_permits_csv(path: Path, permits: list[Permit]) -> None:
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(("key", *CSV_FIELDS))
        for permit in permits:
            writer.writerow((permit.key, *(_csv_value(getattr(permit, field)) for field in CSV_FIELDS)))


def write_public_data(public_dir: Path, permits: list[Permit], sources: list[dict], generated_at: str) -> None:
    qualified = [p for p in permits if p.qualifies]
    data = public_dir/"data"; data.mkdir(parents=True, exist_ok=True)
    (data/"permits.json").write_text(json.dumps({"generated_at":generated_at,"permits":[p.to_dict() for p in qualified]}, indent=2), encoding="utf-8")
    _write_permits_csv(data/"permits.csv", qualified)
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
