#!/usr/bin/env python3
"""Record rolling replay comparisons even if signing stops before packaging."""

import argparse
import hashlib
import json
from pathlib import Path


PAYLOADS = ("FV/SKY1_BL33_UEFI.fd", "cix_flash_all.bin", "cix_flash_ota.bin")


def identity(path):
    if path.is_symlink() or not path.is_file():
        return None
    info = path.stat()
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]


def measured(path):
    with path.open("rb") as stream:
        return {"size": path.stat().st_size, "sha256": hashlib.file_digest(stream, "sha256").hexdigest()}


def first_difference(rebuilt, reference):
    offset = 0
    with rebuilt.open("rb") as left, reference.open("rb") as right:
        while True:
            actual, expected = left.read(65536), right.read(65536)
            if actual != expected:
                common = min(len(actual), len(expected))
                index = next((i for i in range(common) if actual[i] != expected[i]), common)
                return {"offset": offset + index,
                        "rebuilt_byte": actual[index] if index < len(actual) else None,
                        "reference_byte": expected[index] if index < len(expected) else None}
            if not actual:
                return None
            offset += len(actual)


def compare(rebuilt, reference, baseline):
    result = {}
    for name in PAYLOADS:
        candidate = rebuilt / name
        vendor = reference / name
        current = identity(candidate)
        record = {
            "reference": measured(vendor) if identity(vendor) is not None else None,
            "rebuilt": measured(candidate) if current is not None and current != baseline[name] else None,
        }
        if record["reference"] is None:
            record["status"] = "reference-unavailable"
        elif current is None:
            record["status"] = "rebuilt-unavailable"
        elif current == baseline[name]:
            record["status"] = "rebuilt-stale"
        else:
            difference = first_difference(candidate, vendor)
            record["status"] = "matched" if difference is None else "mismatch"
            if difference is not None:
                record["first_difference"] = difference
        result[name] = record
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("before", "after"))
    parser.add_argument("--report-dir", type=Path, required=True)
    parser.add_argument("--rebuilt", type=Path, required=True)
    args = parser.parse_args()
    snapshot = args.report_dir / "comparison-before.json"
    if args.phase == "before":
        snapshot.write_text(json.dumps({name: identity(args.rebuilt / name) for name in PAYLOADS}) + "\n")
        return
    reference = args.report_dir / "replay/reference"
    comparison = compare(args.rebuilt, reference, json.loads(snapshot.read_text()))
    report = args.report_dir / "rolling-comparison.json"
    report.write_text(json.dumps(comparison, indent=2) + "\n")
    summary = ", ".join(f"{Path(name).name} {item['status']}" for name, item in comparison.items())
    print(f"[replay] {summary}. Comparison evidence: {report}")


if __name__ == "__main__":
    main()
