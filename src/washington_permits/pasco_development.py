"""Publish the City of Pasco's reported major-development statuses separately."""

from __future__ import annotations

from collections import Counter
import csv
from datetime import date, datetime, timedelta, timezone
from html import escape
import io
import json
from pathlib import Path
import re
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .dashboard import _csv_value


SOURCE = "https://www.pasco-wa.gov/1704/Development-Projects-Map"
ITEM = "https://www.arcgis.com/home/item.html?id=c9a9b03d02d8409cb9ecc8a0505eb702"
LAYER = ("https://services5.arcgis.com/Mrjxd32WJFxUIHrM/arcgis/rest/services/"
         "City_of_Pasco_Major_Developments/FeatureServer/0")
SOURCE_ITEM_ID = "c9a9b03d02d8409cb9ecc8a0505eb702"
SOURCE_FIELDS = (
    "OBJECTID", "PermitNumber", "PermitType", "ProjectStatus", "DevelopementName", "SiteAddress",
    "DateCompleted", "NumberOfLots", "BuildingSqFt",
)
EXPORT_FIELDS = (
    "id", "record_kind", "jurisdiction", "case_reference", "project_name", "source_type",
    "source_status", "development_site", "planned_lots", "planned_building_sq_ft", "completion_date",
    "present_in_latest_snapshot", "first_observed_at", "last_observed_at", "source_url",
)
REFERENCE = re.compile(r"[A-Z]{1,10}[0-9]{2,4}-[0-9]+")
PAGE_SIZE = 50
POLL_INTERVAL = timedelta(hours=24)
MONTHLY_FRESHNESS_DAYS = 45


class AccessDenied(RuntimeError):
    """The publisher denied access to the planning source."""


class NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, request, response, code, msg, headers, new_url):
        return None


def get_json(path, parameters):
    url = f"{LAYER}{path}?{urlencode(dict(parameters, f='json'))}"
    request = Request(url, headers={"User-Agent": "WashingtonConstructionIntelligence/0.1 (public development status)"})
    try:
        with build_opener(NoRedirects).open(request, timeout=15) as response:
            payload = json.load(response)
    except HTTPError as error:
        if error.code in {401, 403}:
            raise AccessDenied(f"The official planning service denied access (HTTP {error.code}).") from error
        raise
    if not isinstance(payload, dict):
        raise ValueError("Unexpected planning service response.")
    error = payload.get("error")
    if error:
        if error.get("code") in {401, 403, 498, 499}:
            raise AccessDenied("The official planning service requires authorized access.")
        raise ValueError("Planning service reported a query error.")
    return payload


def layer_edition(metadata):
    field_types = {field["name"]: field["type"] for field in metadata["fields"]}
    if (metadata["serviceItemId"] != SOURCE_ITEM_ID or metadata["objectIdField"] != "OBJECTID"
            or "Query" not in metadata["capabilities"].split(",")
            or set(SOURCE_FIELDS) - field_types.keys()
            or field_types["DateCompleted"] != "esriFieldTypeDateOnly"):
        raise ValueError("The official Pasco planning layer or its date definition changed.")
    return datetime.fromtimestamp(metadata["editingInfo"]["dataLastEditDate"] / 1000, timezone.utc)


def collect(query=get_json):
    edition = layer_edition(query("", {}))
    unfiltered = {"where": "1=1"}
    count = query("/query", dict(unfiltered, returnCountOnly="true"))["count"]
    object_ids = query("/query", dict(unfiltered, returnIdsOnly="true"))["objectIds"]
    if type(count) is not int or not 0 <= count <= 2000 or len(set(object_ids)) != count or len(object_ids) != count:
        raise ValueError("Publisher planning count and IDs do not reconcile.")
    records = []
    for offset in range(0, count, PAGE_SIZE):
        page = query("/query", dict(
            unfiltered, outFields=",".join(SOURCE_FIELDS), returnGeometry="false", orderByFields="OBJECTID ASC",
            resultOffset=offset, resultRecordCount=PAGE_SIZE,
        ))["features"]
        records.extend(feature["attributes"] for feature in page)
    if [record["OBJECTID"] for record in records] != sorted(object_ids):
        raise ValueError("Ordered Pasco planning pages did not reconcile to the publisher IDs.")
    if layer_edition(query("", {})) != edition:
        raise ValueError("The Pasco planning layer changed during collection.")
    return records, edition


def optional_date(value):
    if value is None:
        return None
    parsed = date.fromisoformat(value)
    if parsed.isoformat() != value:
        raise ValueError("Expected a date-only City completion field.")
    return value


def project_records(rows):
    references = Counter((row["PermitNumber"] or "").strip().upper() for row in rows)
    withheld = Counter()
    records = []
    for row in rows:
        case = (row["PermitNumber"] or "").strip().upper()
        if not REFERENCE.fullmatch(case):
            withheld["missing_or_composite_case_reference"] += 1
            continue
        if references[case] != 1:
            withheld["non_unique_case_reference"] += 1
            continue
        status = row["ProjectStatus"]
        name = row["DevelopementName"]
        if not isinstance(status, str) or not status.strip() or not isinstance(name, str) or not name.strip():
            raise ValueError("A Pasco development is missing its reported status or name.")
        completion = optional_date(row["DateCompleted"])
        if completion and status != "Complete":
            raise ValueError("A non-complete Pasco project has a completion date.")
        records.append({
            "id": f"WA:pasco-development:{case}", "record_kind": "development_status",
            "jurisdiction": "Pasco", "case_reference": case, "project_name": name.strip(),
            "source_type": row["PermitType"], "source_status": status, "development_site": row["SiteAddress"],
            "planned_lots": row["NumberOfLots"], "planned_building_sq_ft": row["BuildingSqFt"],
            "completion_date": completion, "source_url": SOURCE,
        })
    return records, dict(withheld)


def apply_snapshot(state, rows, edition, observed_at):
    projects, withheld = project_records(rows)
    tracked = state["tracked_projects"]
    current_ids = {project["id"] for project in projects}
    for project in projects:
        key = project["id"]
        previous = tracked.get(key)
        observations = previous["observations"] if previous else []
        if not previous or previous["facts"] != project:
            observations.append({"observed_at": observed_at, "facts": project})
        tracked[key] = {
            "facts": project, "observations": observations, "last_observed_at": observed_at,
            "first_observed_at": previous["first_observed_at"] if previous else observed_at,
        }
    state["current_ids"] = sorted(current_ids)
    state["health"] = {
        "status": "successful", "last_attempt_at": observed_at, "last_successful_collection_at": observed_at,
        "publisher_last_data_edit_at": edition.isoformat(),
        "source_feature_count": len(rows), "published_current_case_count": len(projects),
        "source_status_counts": dict(Counter(row["ProjectStatus"] for row in rows)),
        "published_current_status_counts": dict(Counter(project["source_status"] for project in projects)),
        "withheld_features": withheld, "latest_reported_completion": max(
            (project["completion_date"] for project in projects if project["completion_date"]), default=None),
    }


def publishable(state, now):
    health = dict(state["health"])
    edition = health.get("publisher_last_data_edit_at")
    health["freshness_status"] = (
        "unknown" if edition is None else
        "stale" if (now.date() - datetime.fromisoformat(edition).date()).days > MONTHLY_FRESHNESS_DAYS else "fresh"
    )
    current_ids = set(state["current_ids"])
    projects = []
    for key, item in sorted(state["tracked_projects"].items()):
        projects.append(dict(
            item["facts"], present_in_latest_snapshot=key in current_ids,
            first_observed_at=item["first_observed_at"], last_observed_at=item["last_observed_at"],
            observed_revisions=item["observations"],
        ))
    return {
        "schema_version": 1, "issuer": "City of Pasco", "source_url": SOURCE, "source_item": ITEM,
        "scope": "City-published major development projects and source-reported statuses.",
        "date_basis": "Completion dates come from the City field. Other status timestamps record collection observations.",
        "source_health": health, "projects": projects,
    }


def csv_text(projects):
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=EXPORT_FIELDS)
    writer.writeheader()
    writer.writerows({field: _csv_value(row[field]) for field in EXPORT_FIELDS} for row in projects)
    return stream.getvalue()


def render_reader(payload, csv_export):
    health = payload["source_health"]
    last_data = health.get("publisher_last_data_edit_at")
    source_label = "Unknown" if last_data is None else last_data[:10]
    stale = ' The source snapshot is stale.' if health["freshness_status"] == "stale" else ""
    last_collection = health.get("last_successful_collection_at") or "No verified snapshot"
    label = health["status"].replace("_", " ").capitalize()
    detail = "" if not health.get("error") else f"<p>{escape(health['error'])}</p>"
    scope_counts = "" if last_data is None else (
        f"<p>{health['published_current_case_count']} single-case records from "
        f"{health['source_feature_count']} features in the latest successful source snapshot.</p>"
    )
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Pasco development status</title>
<style>
:root{{color-scheme:light dark}} body{{font:1rem/1.5 system-ui,sans-serif;margin:0}}
main{{max-width:80rem;margin:auto;padding:clamp(1rem,4vw,2rem)}}
pre{{border:1px solid;overflow:auto;padding:1rem;max-height:60vh}}
a{{text-underline-offset:.2em}}</style></head>
<body><main><p><a href="../">Washington dashboard</a></p><h1>Pasco development status</h1>
<p>City of Pasco Community and Economic Development major-project map. The City publishes completion dates where available.
This export records the observed map status separately from official building permits and SEPA notices.</p>
<p>Collection {escape(label)}. Publisher data last edited {escape(source_label)}.{stale}
Last successful collection {escape(last_collection)}.</p>
{detail}{scope_counts}
<p><a href="pasco-development.csv">Download CSV</a> · <a href="pasco-development.json">JSON and source health</a>
· <a href="{SOURCE}">Official City map</a> · <a href="{ITEM}">Publisher information</a></p>
<pre>{escape(csv_export)}</pre></main></body></html>"""


def run(root, now=None, fetch=collect):
    now = now or datetime.now(timezone.utc)
    observed_at = now.isoformat(timespec="seconds")
    state_path = root / "data/pasco-development-state.json"
    state = (json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists()
             else {"health": {}, "current_ids": [], "tracked_projects": {}})
    health = state["health"]
    attempted = health.get("last_attempt_at")
    due = not attempted or now - datetime.fromisoformat(attempted) >= POLL_INTERVAL
    if due and health.get("status") != "access_hold":
        try:
            rows, edition = fetch()
            apply_snapshot(state, rows, edition, observed_at)
        except AccessDenied as error:
            health.update(status="access_hold", last_attempt_at=observed_at, error=str(error))
        except (OSError, ValueError, KeyError, TypeError, RuntimeError) as error:
            retention = " Prior records remain available." if state["tracked_projects"] else ""
            health.update(status="failed", last_attempt_at=observed_at,
                          error=f"Planning collection failed ({type(error).__name__}).{retention}")
    payload = publishable(state, now)
    data = root / "public/data"
    data.mkdir(parents=True, exist_ok=True)
    state_path.parent.mkdir(parents=True, exist_ok=True)
    csv_export = csv_text(payload["projects"])
    state_path.write_text(json.dumps(state, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (data / "pasco-development.json").write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (data / "pasco-development.csv").write_bytes(csv_export.encode("utf-8"))
    (data / "pasco-development.csv.html").write_text(render_reader(payload, csv_export), encoding="utf-8", newline="")
    return payload


if __name__ == "__main__":
    print(json.dumps(run(Path.cwd())["source_health"], sort_keys=True))
