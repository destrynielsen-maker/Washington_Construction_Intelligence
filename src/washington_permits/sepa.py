"""Refresh the planning dashboard and exports in an isolated staging directory."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import re
import shutil
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .dashboard import _csv_value
from .sepa_evidence import reviewed_evidence
from .sepa_source import SCOPE_VERSION, PublicClient, SepaError, collect_snapshot, evidence, verified_documents


SCHEMA_VERSION = 1
OVERLAP_DAYS = 120
FRESHNESS_DAYS = 30
NOTICE_FIELDS = (
    "document_id", "sepa_number", "source_row_id", "jurisdiction_id", "lead_agency", "site_county",
    "local_file_numbers_raw", "local_case_ids", "related_sepa_numbers", "proposal_name", "proposal_type",
    "event_kind", "document_type", "document_subtype", "document_detail_type", "sepa_document_date",
    "registry_published_date", "comment_deadline", "site_city", "site_parcel", "source_url",
    "first_observed_at", "last_observed_at",
)
PUBLIC_NOTICE_FIELDS = (*NOTICE_FIELDS, "reviewed_evidence")


def _write_json(path: Path, payload: dict) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _current_state(stage: Path) -> dict:
    manifest = stage / "current.json"
    if manifest.resolve() != manifest:
        raise SepaError("invalid_staging_path")
    if not manifest.exists():
        return {"schema_version": SCHEMA_VERSION, "documents": {}, "revisions": [], "last_success_at": None}
    try:
        snapshot_id = json.loads(manifest.read_text(encoding="utf-8"))["snapshot"]
        if not isinstance(snapshot_id, str) or not re.fullmatch(r"[0-9a-f]{32}", snapshot_id):
            raise ValueError
        state_path = stage / "snapshots" / snapshot_id / "state.json"
        if state_path.resolve() != state_path:
            raise ValueError
        state = json.loads(state_path.read_text(encoding="utf-8"))
        if state["schema_version"] != SCHEMA_VERSION or not isinstance(state["documents"], dict):
            raise ValueError
        if not isinstance(state["revisions"], list) or "last_success_at" not in state:
            raise ValueError
        required = {*NOTICE_FIELDS, "version_id"}
        for key, item in state["documents"].items():
            if set(item) != required or item["document_id"] != key:
                raise ValueError
        return state
    except (TypeError, KeyError, ValueError, OSError) as exc:
        raise SepaError("invalid_saved_state") from exc


def _version_id(document_id: str, parent: str | None, content: dict) -> str:
    data = json.dumps([document_id, parent, content], sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def _upsert(state: dict, observations: dict[str, dict], observed_at: str) -> dict:
    docs, revisions = dict(state["documents"]), list(state["revisions"])
    for key, notice in observations.items():
        previous = docs.get(key)
        updated = evidence(notice)
        if previous is not None and updated == evidence(previous):
            docs[key] = {**previous, "last_observed_at": observed_at}
            continue
        version = _version_id(key, previous["version_id"] if previous else None, updated)
        if previous is not None:
            revisions.append({
                "revision_id": version, "document_id": key, "previous_version_id": previous["version_id"],
                "observed_at": observed_at, "before": evidence(previous), "after": updated,
            })
        docs[key] = {
            **notice, "version_id": version, "first_observed_at": previous["first_observed_at"] if previous else observed_at,
            "last_observed_at": observed_at,
        }
    return {**state, "documents": docs, "revisions": revisions, "last_success_at": observed_at}


def _scope_health(state: dict, observed_at: str, as_of: date, start: date, end: date, batch: dict) -> dict:
    retained = list(state["documents"].values())
    document_date = max((row["sepa_document_date"] for row in retained if row["sepa_document_date"]), default=None)
    published = max((row["registry_published_date"] for row in retained if row["registry_published_date"]), default=None)
    age = (as_of - date.fromisoformat(published)).days if published else None
    freshness = "unknown" if age is None or age < 0 else "stale" if age > FRESHNESS_DAYS else "fresh"
    return {
        "source_id": "wa-ecology-sepa", "scope_version": SCOPE_VERSION,
        "last_attempt_at": observed_at, "last_success_at": state["last_success_at"],
        "latest_document_date": document_date, "latest_publication_date": published,
        "freshness_status": freshness, "days_since_latest_publication": age,
        "freshness_threshold_days": FRESHNESS_DAYS, "notice_count": len(retained),
        "case_count": len({key for row in retained for key in row["local_case_ids"]}),
        "revisions_count": len(state["revisions"]),
        "query_start": start.isoformat(), "query_end_exclusive": end.isoformat(),
        **batch,
    }


def _csv_row(notice: dict) -> list:
    return [
        json.dumps(notice[field], ensure_ascii=False)
        if isinstance(notice[field], (list, dict)) else _csv_value(notice[field])
        for field in PUBLIC_NOTICE_FIELDS
    ]


def _stage_snapshot(stage: Path, state: dict, health: dict) -> Path:
    snapshot_id = uuid4().hex
    snapshots = stage / "snapshots"
    snapshots.mkdir(exist_ok=True)
    destination = snapshots / snapshot_id
    notices = [
        {**{field: notice[field] for field in NOTICE_FIELDS}, "reviewed_evidence": reviewed_evidence(notice)}
        for _, notice in sorted(state["documents"].items())
    ]
    with TemporaryDirectory(dir=stage, prefix=".sepa-") as temp:
        root = Path(temp)
        snapshot = root / "snapshot"
        public = snapshot / "public"
        data = public / "data"
        data.mkdir(parents=True)
        _write_json(snapshot / "state.json", state)
        _write_json(data / "sepa-planning.json", {
            "schema_version": SCHEMA_VERSION, "generated_at": health["last_attempt_at"],
            "source_health": health, "notices": notices,
        })
        with (data / "sepa-planning.csv").open("w", encoding="utf-8", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(PUBLIC_NOTICE_FIELDS)
            writer.writerows(_csv_row(notice) for notice in notices)
        shutil.copyfile(Path(__file__).with_name("sepa_planning.html"), public / "planning.html")
        _write_json(root / "current.json", {"schema_version": SCHEMA_VERSION, "snapshot": snapshot_id})
        snapshot.rename(destination)
        os.replace(root / "current.json", stage / "current.json")
    return destination / "public"


def refresh(
    staging_dir: Path, *, now: datetime | None = None, client: PublicClient | None = None,
    page_size: int = 250, start: date | None = None, sepa_numbers: tuple[str, ...] = (),
) -> tuple[Path, dict]:
    """Validate an entire pull before publishing its local, isolated generation."""
    stage = staging_dir.resolve()
    repo = Path(__file__).resolve().parents[2]
    if stage.is_relative_to(repo) or repo.is_relative_to(stage):
        raise ValueError("The SEPA staging directory must be separate from the repository")
    now = now or datetime.now(timezone.utc)
    if now.utcoffset() is None:
        raise ValueError("SEPA observation time must include a timezone")
    try:
        as_of = now.astimezone(ZoneInfo("America/Los_Angeles")).date()
    except ZoneInfoNotFoundError as exc:
        raise SepaError("pacific_timezone_data_unavailable") from exc
    observed_at = now.astimezone(timezone.utc).replace(microsecond=0).isoformat()
    end = as_of + timedelta(days=1)
    start = start or end - timedelta(days=OVERLAP_DAYS)
    stage.mkdir(parents=True, exist_ok=True)
    snapshots = stage / "snapshots"
    if snapshots.resolve() != snapshots:
        raise SepaError("invalid_staging_path")
    lock = stage / ".refresh-lock"
    try:
        lock.mkdir()
    except FileExistsError:
        raise SepaError("staging_refresh_locked") from None
    try:
        state = _current_state(stage)
        try:
            snapshot = collect_snapshot(client or PublicClient(), start, end, page_size=page_size, sepa_numbers=sepa_numbers)
        except SepaError as exc:
            batch = {"status": "error", "error": str(exc), "transport_record_count": None,
                     "snapshot_notice_count": None, "pages": None, "publisher_revision": None,
                     "quarantine_counts": {}}
        else:
            observations, reasons = verified_documents(snapshot.rows)
            usable = bool(observations) or not snapshot.rows
            if usable:
                state = _upsert(state, observations, observed_at)
            batch = {"status": "ok" if usable else "error", "error": None if usable else "no_verified_documents",
                     "transport_record_count": len(snapshot.rows),
                     "snapshot_notice_count": len(observations), "pages": snapshot.pages,
                     "publisher_revision": snapshot.revision, "quarantine_counts": reasons}
        health = _scope_health(state, observed_at, as_of, start, end, batch)
        return _stage_snapshot(stage, state, health), health
    finally:
        lock.rmdir()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--staging-dir", required=True, type=Path, help="A scratch directory outside the repository")
    args = parser.parse_args()
    try:
        public, health = refresh(args.staging_dir)
    except (OSError, ValueError, SepaError) as exc:
        parser.exit(1, f"SEPA staging failed: {exc}\n")
    print(json.dumps({"staged_public_dir": str(public), "source_health": health}))
    return 1 if health["status"] == "error" else 0


if __name__ == "__main__":
    raise SystemExit(main())
