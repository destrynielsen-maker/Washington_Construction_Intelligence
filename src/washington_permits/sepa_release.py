"""Promote a verified SEPA snapshot in the production workflow checkout."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import shutil
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from .models import Permit
from .sepa import PUBLIC_NOTICE_FIELDS, SCHEMA_VERSION, _csv_row, refresh
from .sepa_source import PublicClient, SepaError


STATE_PATH = Path("data/sepa-state.json")
PLANNING_PATHS = ("planning.html", "data/sepa-planning.json", "data/sepa-planning.csv")


def _issued_keys(history: Path) -> set[str]:
    try:
        payload = json.loads(history.read_bytes())
        rows = payload["permits"] if isinstance(payload, dict) else payload
    except (KeyError, OSError, ValueError) as exc:
        raise SepaError("issued_history_unreadable") from exc
    if not isinstance(rows, list) or not rows:
        raise SepaError("issued_history_empty_or_invalid")
    keys = set()
    identity_fields = ("state", "jurisdiction", "permit_number")
    for row in rows:
        if not isinstance(row, dict) or not all(
            isinstance(row.get(field), str) and row[field].strip() for field in identity_fields
        ):
            raise SepaError("issued_history_invalid_identity")
        key = Permit(*(row[field] for field in identity_fields), issued_date="").key
        if "wa:ecy:sepa:" in key.lower():
            raise SepaError("sepa_milestone_in_issued_history")
        if key in keys:
            raise SepaError("issued_history_duplicate_identity")
        keys.add(key)
    return keys


def verify_issued_history(baseline: Path, generated: Path) -> dict:
    """Require the tracked issued ledger to retain every key before the bot writes it."""
    before, after = _issued_keys(baseline), _issued_keys(generated)
    if missing := before - after:
        raise SepaError(f"issued_history_missing_identities ({len(missing)})")
    return {"prior_issued_history": len(before), "retained_issued_history": len(after), "new_issued_keys": len(after - before)}


def _restore_staging_state(stage: Path, history: Path) -> None:
    snapshot_id = "0" * 32
    seed = stage / "snapshots" / snapshot_id
    seed.mkdir(parents=True)
    shutil.copyfile(history, seed / "state.json")
    (stage / "current.json").write_text(
        json.dumps({"schema_version": SCHEMA_VERSION, "snapshot": snapshot_id}), encoding="utf-8",
    )


def _release_snapshot(public: Path, health: dict) -> dict:
    payload = json.loads((public / PLANNING_PATHS[1]).read_text(encoding="utf-8"))
    notices = payload["notices"]
    with (public / PLANNING_PATHS[2]).open(encoding="utf-8", newline="") as stream:
        header, *rows = csv.reader(stream)
    expected = [[str(value) if value is not None else "" for value in _csv_row(notice)] for notice in notices]
    if tuple(header) != PUBLIC_NOTICE_FIELDS or rows != expected or payload["source_health"] != health:
        raise SepaError("release_export_mismatch")
    ids = [notice["document_id"] for notice in notices]
    if len(ids) != health["notice_count"] or len(ids) != len(set(ids)) or not all(
        identity.startswith("WA:ECY:SEPA:") for identity in ids
    ):
        raise SepaError("release_milestone_identity_mismatch")
    return {
        "generated_at": payload["generated_at"],
        "source_health": health,
        "milestone_ids": ids,
        "sha256": {path: hashlib.sha256((public / path).read_bytes()).hexdigest() for path in PLANNING_PATHS},
    }


def _check_retention(history: Path, staged_history: Path, status: str) -> None:
    if not history.exists():
        return
    previous = json.loads(history.read_text(encoding="utf-8"))
    current = json.loads(staged_history.read_text(encoding="utf-8"))
    if status == "error" and previous != current:
        raise SepaError("release_failed_refresh_changed_history")
    if any(
        identity not in current["documents"]
        or document["first_observed_at"] != current["documents"][identity]["first_observed_at"]
        for identity, document in previous["documents"].items()
    ) or current["revisions"][:len(previous["revisions"])] != previous["revisions"]:
        raise SepaError("release_existing_history_missing")


def publish(
    repo_root: Path, staging_directory: Path, *, now: datetime | None = None, client: PublicClient | None = None,
) -> dict:
    """Write only SEPA files after accepting a complete generation outside the checkout."""
    repo_root = repo_root.resolve()
    history = repo_root / STATE_PATH
    with TemporaryDirectory(dir=staging_directory, prefix="washington-sepa-") as directory:
        stage = Path(directory)
        if history.exists():
            _restore_staging_state(stage, history)
        staged_public, health = refresh(stage, now=now, client=client)
        if not health["last_success_at"] or not health["notice_count"]:
            raise SepaError(f"release_without_verified_history ({health['error'] or 'empty snapshot'})")
        proof = _release_snapshot(staged_public, health)
        staged_history = staged_public.parent / "state.json"
        _check_retention(history, staged_history, health["status"])
        for path in PLANNING_PATHS:
            target = repo_root / "public" / path
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(staged_public / path, target)
        history.parent.mkdir(parents=True, exist_ok=True)
        if not history.exists() or health["status"] == "ok":
            shutil.copyfile(staged_history, history)
    return proof


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo-root", required=True, type=Path)
    parser.add_argument("--staging-directory", required=True, type=Path)
    parser.add_argument("--release-report", required=True, type=Path)
    args = parser.parse_args()
    try:
        proof = publish(args.repo_root, args.staging_directory)
        args.release_report.write_text(json.dumps(proof, indent=2) + "\n", encoding="utf-8")
    except (KeyError, OSError, ValueError, SepaError) as exc:
        parser.exit(1, f"SEPA release blocked: {exc}\n")
    print(json.dumps({"source_health": proof["source_health"], "sha256": proof["sha256"]}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
