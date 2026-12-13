#!/usr/bin/env python3
"""Validate rendered source target branch invariants."""

from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from reconstruction_common import (
    ReconstructionError,
    check_immutable_refs,
    format_duration,
    git,
    main_wrapper,
    ref_exists,
    release_entry,
    resolve_ref,
    repo_root,
    truthy,
)
from source_policy import enforce_source_tree_policy


HELP = """verify-release-branch

Required variables:
  RELEASE    Firmware source target name from 'make help-source-targets', or a full
             source/cache/release/... branch name.

Optional variables:
  WORKTREE=<path>  Existing worktree to use for log/blame checks.
  V=0|1            Print detailed validation progress.

Checks:
  - rendered tree has no gitlinks
  - rendered tree has no active root .gitmodules
  - missing source/cache/release refs can be regenerated from source refs
  - immutable source refs match config refs metadata
  - git log and git blame work on representative paths when a worktree is supplied
"""


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter, epilog=HELP)
    p.add_argument("--release", default=os.environ.get("RELEASE", ""))
    p.add_argument("--worktree", default=os.environ.get("WORKTREE", ""))
    p.add_argument("--allow-active-gitmodules", action="store_true")
    p.add_argument("--v", default=os.environ.get("V", "0"))
    return p


def tree_has_path(repo: Path, ref: str, path: str) -> bool:
    resolved_ref = resolve_ref(repo, ref)
    return git(repo, "cat-file", "-e", f"{resolved_ref}:{path}", check=False).returncode == 0


def text_sample_paths(repo: Path, ref: str) -> list[str]:
    preferred = [
        "README.md",
        "src/Makefile",
        "src/edk2/ReadMe.rst",
        "src/edk2-platforms/Readme.md",
        "src/edk2-non-osi/Readme.md",
    ]
    paths = [p for p in preferred if tree_has_path(repo, ref, p)]
    if paths:
        return paths[:3]
    result = git(repo, "ls-tree", "-r", "--name-only", resolve_ref(repo, ref))
    return [line for line in result.stdout.splitlines() if line][:3]


def main() -> None:
    started = time.monotonic()
    args = parser().parse_args()
    repo = repo_root(Path(__file__))
    verbose = truthy(args.v)
    if not args.release:
        print(HELP)
        print("missing required variable(s): RELEASE", file=sys.stderr)
        raise SystemExit(2)

    branch, _entry = release_entry(repo, args.release, require=True)
    ref = branch if ref_exists(repo, branch) else None
    if ref is None:
        print(f"[verify] Rendering generated source target for validation: {branch}", file=sys.stderr)
        from build.render_release_branch import render_from_plan

        _branch, entry = release_entry(repo, args.release, require=True)
        render_started = time.monotonic()
        ref = render_from_plan(repo, branch, entry, verbose)
        print(f"[verify] Rendered {branch} in {format_duration(time.monotonic() - render_started)}", file=sys.stderr)

    check_immutable_refs(repo)

    tree = git(repo, "ls-tree", "-r", resolve_ref(repo, ref)).stdout.splitlines()
    gitlinks = [line for line in tree if line.startswith("160000 ")]
    if gitlinks:
        sample = "\n".join(f"  {line}" for line in gitlinks[:20])
        raise ReconstructionError(f"rendered branch contains gitlinks:\n{sample}")

    root_gitmodules = [line for line in tree if line.endswith("\t.gitmodules")]
    if root_gitmodules and not args.allow_active_gitmodules:
        sample = "\n".join(f"  {line}" for line in root_gitmodules[:20])
        raise ReconstructionError(f"rendered branch contains an active root .gitmodules file:\n{sample}")

    inert_gitmodules = [line for line in tree if line.endswith("/.gitmodules")]
    if inert_gitmodules and verbose:
        print(f"note: {len(inert_gitmodules)} nested .gitmodules files are present as inert source files")

    enforce_source_tree_policy(repo, ref=ref, label=branch)

    if args.worktree:
        wt = Path(args.worktree)
        if not wt.exists():
            raise ReconstructionError(f"WORKTREE does not exist: {wt}")
        for sample in text_sample_paths(repo, ref):
            if verbose:
                print(f"checking history UX for {sample}")
            git(wt, "log", "-1", "--", sample)
            blame = git(wt, "blame", "-L", "1,1", "--", sample, check=False)
            if blame.returncode != 0:
                raise ReconstructionError(f"git blame failed for {sample}: {(blame.stderr or blame.stdout).strip()}")
            parts = sample.split("/")
            if len(parts) > 1:
                nested = wt / parts[0]
                rel = "/".join(parts[1:])
                if nested.exists():
                    git(nested, "log", "-1", "--", rel)

    print(f"validated {branch} ({ref}) in {format_duration(time.monotonic() - started)}")


if __name__ == "__main__":
    main_wrapper(main)
