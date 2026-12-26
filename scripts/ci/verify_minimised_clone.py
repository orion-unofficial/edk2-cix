#!/usr/bin/env python3
"""Validate that a minimised exported repo can reconstruct supported sources."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ci.quality_shards import GROUPS
from reconstruction_common import ReconstructionError, default_release, format_duration, git, main_wrapper, repo_root, run, temp_dir, temp_root, truthy


HELP = """verify-minimised-clone

Optional variables:
  DIR=<path>     Directory to use for the verification workspace. If unset,
                 a temporary directory under the shared repository's
                 .worktrees/edk2-cix-tmp is used and
                 removed automatically.
  KEEP=0|1      Keep the verification workspace after completion. Default: 0.
  REPACK=0|1    Repack the exported bare repo. Default: 1.
  V=0|1         Print delegated command lines. Command output is always streamed.

The check exports a minimised bare repository, clones it normally, verifies the
source/build matrix from that clone, and renders the default firmware source target.
It fails if the export contains generated source/cache/** branches.
"""


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter, epilog=HELP)
    p.add_argument("--dir", default=os.environ.get("DIR", ""))
    p.add_argument("--keep", default=os.environ.get("KEEP", "0"))
    p.add_argument("--repack", default=os.environ.get("REPACK", "1"))
    p.add_argument("--v", default=os.environ.get("V", "0"))
    p.add_argument("--group", choices=GROUPS)
    p.add_argument("--receipt", type=Path)
    return p


def ensure_empty_dir(path: Path) -> None:
    if path.exists() and any(path.iterdir()):
        raise ReconstructionError(f"verification workspace already exists and is not empty: {path}")
    path.mkdir(parents=True, exist_ok=True)


def run_step(
    label: str,
    cmd: list[str],
    verbose: bool,
    *,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
) -> None:
    started = time.monotonic()
    if verbose:
        print("+ " + " ".join(cmd), file=sys.stderr)
    # Always inherit the terminal/CI streams. GitHub Actions retains this output
    # itself, and hiding it made this end-to-end check appear stuck for minutes.
    process = subprocess.Popen(cmd, cwd=cwd, env=env)
    while True:
        try:
            returncode = process.wait(timeout=30)
            break
        except subprocess.TimeoutExpired:
            print(
                f"[verify-minimised] {label} still running "
                f"({format_duration(time.monotonic() - started)})",
                file=sys.stderr,
            )
    if returncode:
        raise ReconstructionError(f"command failed: {' '.join(cmd)}\nexit status {returncode}")
    print(f"[verify-minimised] {label} completed in {format_duration(time.monotonic() - started)}", file=sys.stderr)


def require_default_branch(bare: Path, checkout: Path | None = None) -> None:
    bare_head = run(["git", "--git-dir", str(bare), "symbolic-ref", "--quiet", "HEAD"], check=False)
    if bare_head.returncode != 0 or bare_head.stdout.strip() != "refs/heads/build":
        detail = bare_head.stdout.strip() or bare_head.stderr.strip() or "HEAD is not symbolic"
        raise ReconstructionError(f"minimised export default branch is not build: {detail}")
    if checkout:
        checkout_head = git(
            checkout,
            "-c",
            f"safe.directory={checkout}",
            "symbolic-ref",
            "--quiet",
            "--short",
            "HEAD",
            check=False,
        )
        if checkout_head.returncode != 0 or checkout_head.stdout.strip() != "build":
            detail = checkout_head.stdout.strip() or checkout_head.stderr.strip() or "checkout is detached"
            raise ReconstructionError(f"normal clone of minimised export did not check out build: {detail}")


def verify_from_workspace(repo: Path, workspace: Path, keep: bool, repack: str, verbose: bool, *, group=None, receipt=None) -> None:
    bare = workspace / "minimal.git"
    checkout = workspace / "checkout"
    default_source_target = default_release(repo)

    print(f"[verify-minimised] Exporting minimised clone to {bare}", file=sys.stderr)
    run_step(
        "Export",
        [
            sys.executable,
            str(repo / "scripts" / "integration/create_minimised_clone.py"),
            "--dir",
            str(bare),
            "--repack",
            repack,
            "--v",
            "1" if verbose else "0",
        ],
        verbose,
    )

    cache_refs = git(bare, "for-each-ref", "--format=%(refname)", "refs/heads/source/cache", check=False)
    if cache_refs.returncode or cache_refs.stdout.strip():
        raise ReconstructionError("minimised export unexpectedly contains source/cache/** refs")
    require_default_branch(bare)

    print(f"[verify-minimised] Cloning exported repo to {checkout}", file=sys.stderr)
    run_step("Clone", ["git", "clone", str(bare), str(checkout)], verbose)
    require_default_branch(bare, checkout)
    if git(checkout, "rev-parse", "HEAD").stdout.strip() != git(repo, "rev-parse", "HEAD").stdout.strip():
        raise ReconstructionError("minimised checkout does not match the candidate")

    checkout_env = os.environ.copy()
    config_count = int(checkout_env.get("GIT_CONFIG_COUNT", "0"))
    checkout_env[f"GIT_CONFIG_KEY_{config_count}"] = "safe.directory"
    checkout_env[f"GIT_CONFIG_VALUE_{config_count}"] = str(checkout)
    checkout_env[f"GIT_CONFIG_KEY_{config_count + 1}"] = "safe.directory"
    checkout_env[f"GIT_CONFIG_VALUE_{config_count + 1}"] = str(checkout / "*")
    checkout_env["GIT_CONFIG_COUNT"] = str(config_count + 2)

    print("[verify-minimised] Running publication quality gates from minimised clone", file=sys.stderr)
    run_step(
        "Quality gates",
        [
            sys.executable,
            "scripts/ci/quality_checks.py",
            "test",
            "--skip-minimised-clone",
            *(["--group", group, "--receipt", str(receipt.resolve())] if group else []),
        ],
        verbose,
        cwd=checkout,
        env=checkout_env,
    )

    if group and group != "checks":
        return

    print(f"[verify-minimised] Rendering default source target: {default_source_target}", file=sys.stderr)
    run_step(
        "Render",
        [
            "make",
            "-C",
            str(checkout),
            "render-release-branch",
            f"RELEASE={default_source_target}",
            "--no-print-directory",
        ],
        verbose,
        env=checkout_env,
    )

    if keep:
        print(f"[verify-minimised] Kept verification workspace: {workspace}", file=sys.stderr)


def main() -> None:
    args = parser().parse_args()
    if bool(args.group) != bool(args.receipt):
        raise ReconstructionError("a hosted group requires a receipt")
    repo = repo_root(Path(__file__))
    verbose = truthy(args.v)
    keep = truthy(args.keep)
    started = time.monotonic()

    if args.dir:
        workspace = Path(args.dir).expanduser().resolve()
        ensure_empty_dir(workspace)
        verify_from_workspace(repo, workspace, keep=True, repack=args.repack, verbose=verbose, group=args.group, receipt=args.receipt)
    elif keep:
        workspace = Path(tempfile.mkdtemp(prefix="minimised-verify-", dir=temp_root(repo)))
        verify_from_workspace(repo, workspace, keep=True, repack=args.repack, verbose=verbose, group=args.group, receipt=args.receipt)
    else:
        with temp_dir(repo, "minimised-verify-") as tmp:
            verify_from_workspace(repo, Path(tmp), keep=False, repack=args.repack, verbose=verbose, group=args.group, receipt=args.receipt)

    print(f"validated minimised clone export in {format_duration(time.monotonic() - started)}")


if __name__ == "__main__":
    main_wrapper(main)
