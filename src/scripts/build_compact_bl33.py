#!/usr/bin/env python3
"""Fit the opt-in Orion O6 RELEASE FD using the existing measured builder."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from bl33_layout import limits
from build_bl33 import build, resize_fdf
from debug_build_policy import fd_size
from firmware_chain import ChainError
from validate_firmware_chain import load_catalog, reference


# Below the measured 1.3.3 compact payload so GenFds reports the needed size.
PROBE_SIZE = 0x1c0000
RELATIVE_FDF = Path("Platform/Radxa/Orion/O6/O6.fdf")


def fit(command: list[str], fdf: Path, workspace: Path, maximum: int) -> int:
    """Measure from a private small FDF and retain the vendor-derived upper bound."""
    text = fdf.read_text()
    ceiling = min(maximum, fd_size(text, "RELEASE") - 0x1000)
    if not PROBE_SIZE < ceiling:
        raise ValueError("unsupported ordinary FD capacity for the O6 compact pilot")
    if "-f" in command or "--fdf" in command:
        raise ValueError("the compact pilot selects its own private FDF")
    directory = workspace / "bl33-sizing"
    directory.mkdir(parents=True, exist_ok=True)
    initial = directory / "O6-compact-probe.fdf"
    initial.write_text(resize_fdf(text, PROBE_SIZE))
    selector = [sys.executable, str(Path(__file__).resolve()), "--select-fdf", str(initial), "--"]
    return build([*selector, *command], initial, "RELEASE", workspace, ceiling)


def main() -> None:
    if sys.argv[1:2] == ["--select-fdf"]:
        command = sys.argv[4:]
        if "-f" not in command:
            command.extend(["-f", sys.argv[2]])
        os.execvp(command[0], command)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reference-dir", type=Path, required=True)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    try:
        if not command:
            raise ValueError("missing EDK2 build command")
        paths = (Path(root) / RELATIVE_FDF for root in os.environ["PACKAGES_PATH"].split(os.pathsep))
        fdf = next((path for path in paths if path.is_file()), None)
        if fdf is None:
            raise ValueError("cannot resolve the O6 FDF")
        selected = reference(args.reference_dir, load_catalog())
        raise SystemExit(fit(command, fdf, Path(os.environ["WORKSPACE"]), limits(selected)["maximum_fd_size"]))
    except (ChainError, OSError, ValueError) as exc:
        parser.exit(2, f"[compact-bl33] REJECTED: {exc}\n")


if __name__ == "__main__":
    main()
