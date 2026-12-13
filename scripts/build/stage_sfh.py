#!/usr/bin/env python3
"""Export the pinned, opt-in Sky1 SFH sources into a private build directory."""

import argparse
from pathlib import Path

import sys

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from reconstruction_common import (
    ReconstructionError, git_tree_entries, main_wrapper, ref_manifest_records,
    repo_root, rev_parse, show_file, tree_id,
)


def stage(repo: Path, destination: Path) -> None:
    records = [record for record in ref_manifest_records(repo, "refs-cix.json")
               if record.get("component") == "sfh"]
    if len(records) != 1:
        raise ReconstructionError("missing or ambiguous SFH source pin")
    record = records[0]
    ref = record["ref"]
    if (ref != "source/unofficial/sfh/sky1" or record.get("build_only") is not True or
            record.get("type") != "unofficial-component" or
            rev_parse(repo, ref) != record["object_id"] or tree_id(repo, ref) != record["tree_id"]):
        raise ReconstructionError("SFH source differs from its build pin")
    # The component is a flat tree of regular files. Read the checked object
    # directly so a concurrent ref update cannot change the selected input.
    destination.mkdir()
    for name, (mode, kind, _) in git_tree_entries(repo, record["tree_id"]).items():
        if (mode, kind) != ("100644", "blob") or name in (".", "..") or "/" in name:
            raise ReconstructionError(f"unexpected SFH source entry: {name!r}")
        (destination / name).write_bytes(show_file(repo, record["object_id"], name))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    stage(repo_root(Path(__file__)), parser.parse_args().destination)


if __name__ == "__main__":
    main_wrapper(main)
