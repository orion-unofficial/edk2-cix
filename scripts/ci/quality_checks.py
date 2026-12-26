#!/usr/bin/env python3
"""Run build-branch tests and lint checks.

The test mode is the self-contained build-branch quality gate. It intentionally
does not include remote freshness checks such as check-upstream-versions, docs
builds, firmware build/replay validation, or every parameterised
verify-release-branch invocation.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ci.quality_shards import GROUPS, UNITS
from reconstruction_common import format_duration


REPO_ROOT = Path(__file__).resolve().parents[2]


def run(cmd: list[str], *, stdout=None) -> None:
    print("+ " + " ".join(cmd), file=sys.stderr)
    started = time.monotonic()
    process = subprocess.Popen(cmd, stdout=stdout)
    while True:
        try:
            returncode = process.wait(timeout=30)
            break
        except subprocess.TimeoutExpired:
            print(
                f"[quality] Command still running "
                f"({format_duration(time.monotonic() - started)}): {' '.join(cmd)}",
                file=sys.stderr,
            )
    print(f"[quality] {' '.join(cmd[:2])} took {format_duration(time.monotonic() - started)}", file=sys.stderr)
    if returncode != 0:
        print(
            f"command failed with exit status {returncode}: {' '.join(cmd)}",
            file=sys.stderr,
        )
        raise SystemExit(returncode)


def git_files(*patterns: str) -> list[str]:
    result = subprocess.run(
        ["git", "ls-files", *patterns],
        check=True,
        text=True,
        stdout=subprocess.PIPE,
    )
    return [line for line in result.stdout.splitlines() if line and Path(line).exists()]


def lint_json() -> None:
    files = git_files("config/*.json", "docs/devenv.lock")
    for file_name in files:
        with Path(file_name).open("r", encoding="utf-8") as f:
            json.load(f)
        run(["jq", "--exit-status", "type", file_name], stdout=subprocess.DEVNULL)


def lint_yaml() -> None:
    files = git_files("*.yaml", "*.yml", ".github/**/*.yaml", ".github/**/*.yml", "docs/**/*.yaml", "docs/**/*.yml")
    if files:
        run(["yamllint", *sorted(set(files))])


def lint_python() -> None:
    run(["flake8", "--extend-ignore=E203,E501,W503", "scripts", "docs/scripts"])


def lint_shell() -> None:
    files = git_files("*.sh", "scripts/*.sh", "docs/scripts/*.sh")
    if files:
        run(["shellcheck", *files])


def lint_markdown() -> None:
    files = git_files("*.md", "config/**/*.md", "scripts/**/*.md", "docs/**/*.md")
    if files:
        run(["mdl", "--rules", "~MD013,~MD026,~MD029", *files])


def lint() -> None:
    lint_json()
    lint_yaml()
    lint_python()
    lint_shell()
    lint_markdown()


def test(*, skip_minimised_clone: bool = False, group: str = "", receipt: Path | None = None) -> None:
    if group in UNITS:
        run(["python3", "scripts/ci/quality_shards.py", group, str(receipt)])
        return
    if not group:
        run(["python3", "-m", "unittest", "discover", "-s", "scripts", "-p", "test_*.py"])
    if group in ("", "inputs"):
        run(["python3", "scripts/ci/check_source_build_inputs.py"])
        run(["make", "verify-identity-integrity", "--no-print-directory"])
    if group in ("", "checks"):
        run(["python3", "-m", "py_compile", *git_files("scripts/*.py")])
        run(["make", "verify-build-matrix", "--no-print-directory"])
        run(["make", "verify-manifest-integrity", "--no-print-directory"])
        run(["make", "verify-source-policy", "--no-print-directory"])
        run(["make", "verify-source-lifecycle", "--no-print-directory"])
        run(["python3", "scripts/build/validate_bootloader1.py", "--check-source-refs"])
        run(["make", "check-ref-integrity", "--no-print-directory"])
        run(["make", "check-source-metadata", "--no-print-directory"])
        run(["make", "check-help-cache", "--no-print-directory"])
        run(["make", "check-first-output-latency", "--no-print-directory"])
        run(["make", "check-vendor-workflow-drift", "--no-print-directory"])
        run(["make", "ref-report", "--no-print-directory"], stdout=subprocess.DEVNULL)
        run(["make", "cleanup-report", "--no-print-directory"], stdout=subprocess.DEVNULL)
        run(["make", "prune", "--no-print-directory"], stdout=subprocess.DEVNULL)
    if not skip_minimised_clone:
        run(["make", "verify-minimised-clone", "REPACK=0", "--no-print-directory"])
    if receipt:
        receipt.write_text("passed")


def main() -> None:
    os.environ.setdefault("PYTHONPYCACHEPREFIX", str(REPO_ROOT / ".cache" / "edk2-cix" / "pycache"))

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("test", "lint", "all"))
    parser.add_argument(
        "--skip-minimised-clone",
        action="store_true",
        help="Skip the recursive minimised export check when testing an exported clone.",
    )
    parser.add_argument("--group", choices=GROUPS)
    parser.add_argument("--receipt", type=Path)
    args = parser.parse_args()
    if (args.group or args.receipt) and not (args.group and args.receipt and args.skip_minimised_clone and args.mode == "test"):
        parser.error("a hosted group requires a receipt and a single test environment")

    if args.mode in {"test", "all"}:
        if args.group:
            test(skip_minimised_clone=True, group=args.group, receipt=args.receipt)
        else:
            test(skip_minimised_clone=args.skip_minimised_clone)
    if args.mode in {"lint", "all"}:
        lint()


if __name__ == "__main__":
    main()
