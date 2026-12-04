"""Compare OCR of county report ID/date columns with independently verified rows."""

import argparse
from datetime import date, datetime
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess


PERMIT_ID = re.compile(r"[BF]\d{2}-\d{3,5}")
ISSUE_DATE = re.compile(r"\d{1,2}/\d{1,2}/\d{4}")
OCR_MODES = (6, 11)


def extract_pairs(pages, period):
    pairs = []
    pending = None
    issues = 0
    for text in pages:
        for line in text.splitlines():
            normalized = re.sub(r"\s*([-\/\u2010-\u2013])\s*", r"\1", line.strip())
            normalized = re.sub(r"[\u2010-\u2013]", "-", normalized)
            if PERMIT_ID.fullmatch(normalized):
                if pending is not None:
                    issues += 1
                pending = normalized
            elif ISSUE_DATE.fullmatch(normalized):
                try:
                    day = datetime.strptime(normalized, "%m/%d/%Y").date()
                except ValueError:
                    issues += 1
                    continue
                if day.strftime("%Y-%m") != period:
                    continue
                if pending is None:
                    issues += 1
                    continue
                pairs.append([pending, day.isoformat()])
                pending = None
    if pending is not None:
        issues += 1
    issues += len(pairs) - len({row[0] for row in pairs})
    return pairs, issues


def pair_digest(pairs):
    return sha256(json.dumps(pairs, separators=(",", ":")).encode("ascii")).hexdigest()


def page_paths(report, files):
    period = report["period"]
    date.fromisoformat(f"{period}-01")
    pages = []
    for index, checksum in enumerate(report["page_sha256"], start=1):
        path = files / f"{period}-{index}.png"
        if sha256(path.read_bytes()).hexdigest() != checksum:
            raise ValueError(f"{period} fixture page {index} failed its file check.")
        pages.append(path)
    if not pages:
        raise ValueError(f"{period} fixture has no pages.")
    return pages


def ocr(path, mode):
    result = subprocess.run(
        ["tesseract", str(path), "stdout", "-l", "eng", "--psm", str(mode)],
        capture_output=True, check=True, timeout=30, encoding="utf-8",
    )
    return result.stdout


def validate_report(report, files):
    period = report["period"]
    paths = page_paths(report, files)
    matches = set()
    for mode in OCR_MODES:
        pairs, issues = extract_pairs((ocr(path, mode) for path in paths), period)
        passed = (
            not issues and len(pairs) == report["rows"]
            and pair_digest(pairs) == report["pair_sha256"]
        )
        print(json.dumps({"period": period, "tesseract_page_segmentation_mode": mode,
                          "paired": len(pairs), "expected": report["rows"],
                          "structural_errors": issues, "exact_match": passed}), flush=True)
        if passed:
            matches.add(mode)
    return matches


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--controls", type=Path, required=True)
    parser.add_argument("--fixtures", type=Path, required=True)
    args = parser.parse_args()
    controls = json.loads(args.controls.read_text(encoding="utf-8"))
    if len(controls) != 3:
        raise ValueError("July, August, and October scan controls are required.")
    consistent = set.intersection(*(validate_report(report, args.fixtures) for report in controls))
    print(json.dumps({"common_exact_scan_modes": sorted(consistent)}), flush=True)
    if not consistent:
        raise SystemExit("No OCR mode exactly matched every verified scan.")


if __name__ == "__main__":
    main()
