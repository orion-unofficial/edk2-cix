#!/usr/bin/env python3
"""Scan build-branch files and selected commits for identity/path integrity issues."""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path

import sys

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from reconstruction_common import ReconstructionError, for_each_ref, format_duration, git, main_wrapper, repo_root, resolve_ref, truthy


HELP = """check-identity-integrity / verify-identity-integrity

Optional variables:
  SCAN_COMMITS=0|1
                  Also scan commits reachable from HEAD for generated-identity strings.
                  The make verify-identity-integrity wrapper enables this.
  SCAN_SOURCE_REFS=0|1
                  Also scan persistent unofficial and Radxa source refs, plus
                  generated custom cache refs, for stale old branch names.
                  The make verify-identity-integrity wrapper enables this.
  V=0|1           Print scanned paths.

The scanner is intentionally conservative for the build branch. It looks for
host-specific paths, generated assistant identity strings, and embedded personal
email addresses in generated scripts, manifests, and documentation. With
SCAN_SOURCE_REFS=1 it also checks generated source refs for stale names from the
earlier branch model.

Python regression fixtures under scripts/tests/test_*.py may use the reserved
example.invalid email domain. Other addresses and non-test files remain checked.
The publication guard, its regression tests and maintained publication guide
may name the exact public Orion identities enforced by the guard.
The RTL8126 port preserves the public OpenBSD attribution only within
the byte-verified upstream notices at their reviewed locations.
"""

PUBLICATION_IDENTITY_FILES = {
    "scripts/integration/publish_source_update.py",
    "scripts/tests/test_publish_source_update.py",
    "docs/src/source-checkpoint-maintenance.md",
}
PUBLICATION_IDENTITIES = {
    f"{local}@{domain}" for local, domain in (
        ("orion-unofficial", "protonmail.com"),
        ("orion-unofficial", "users.noreply.github.com"),
        ("275841278+orion-unofficial", "users.noreply.github.com"),
        ("orion-unofficial", "github.com"),  # HTTPS URL username and host.
    )
}

# OpenBSD requires retaining the copyright and permission notices. Pin the
# ASCII notice prefixes, leaving the rest of each source file fully scanned.
_RGE_DRIVER = (872, "c6d244585431047b48a53f70b64a8838deb9799a3bfdca7b1d2123f3f4272811")
RGE_NOTICES = {
    "scripts/experimental/rtl8126/RgeHw.c": _RGE_DRIVER,
    "scripts/experimental/rtl8126/RgePhy.h": _RGE_DRIVER,
    "scripts/experimental/rtl8126/RgeHw.h": (876, "ca280baf9746cc74f17620710157f67ee498be02980631c75c116d6be6b9a892"),
    "scripts/experimental/rtl8126/rge-license": (2496, "5aa218ad704cf082e4be79948dc62c4765c59bb887bb7c5d447c39c066cc1f1a"),
}

# Both reviewed recipes copy package manifests into a temporary directory
# inside the build image. A changed recipe must be reviewed on its own bytes.
REPLAY_CONTAINER_RECIPES = {
    "containers/replay-bookworm/Dockerfile": "44124f51615f305b932a60408af864dbee998b30bf63c825a5cdcbbe3de524b8",
    "containers/replay-bookworm/Dockerfile.rolling": "74ca2d3128dbca8e68c8ff0a9146d7aa63809fc5a5ae52e87c7fb332d6b66e76",
}


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter, epilog=HELP)
    p.add_argument("--scan-commits", default=os.environ.get("SCAN_COMMITS", "0"))
    p.add_argument("--scan-source-refs", default=os.environ.get("SCAN_SOURCE_REFS", "0"))
    p.add_argument("--v", default=os.environ.get("V", "0"))
    return p


def suspicious_patterns() -> list[tuple[str, re.Pattern[str]]]:
    private_tmp = "/" + "private/tmp"
    generic_tmp = "/" + "tmp/"
    users_path = "/" + "Users/"
    generated_name = "co" + "dex"
    return [
        ("host path", re.compile(re.escape(private_tmp) + "|" + re.escape(generic_tmp) + "|" + re.escape(users_path))),
        ("generated assistant identity", re.compile(generated_name, re.IGNORECASE)),
        ("embedded email", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")),
        ("old branch name", legacy_branch_pattern()),
    ]


LEGACY_ROOT = "main-" + "monorepo"


def legacy_branch_pattern() -> re.Pattern[str]:
    return re.compile(LEGACY_ROOT + r"(-edk2|-upstream(-edk2)?|-meta)?")


def tracked_files(repo: Path) -> list[str]:
    result = git(repo, "ls-files", "-z")
    return [p for p in result.stdout.split("\0") if p]


def scan_files(repo: Path, verbose: bool) -> list[str]:
    problems: list[str] = []
    patterns = suspicious_patterns()
    for rel in tracked_files(repo):
        path = repo / rel
        if not path.is_file():
            continue
        if verbose:
            print(f"scan {rel}")
        data = path.read_bytes()
        if b"\0" in data:
            continue
        text = data.decode("utf-8", errors="ignore")
        notice, pin = RGE_NOTICES.get(rel, (0, None))
        if notice and hashlib.sha256(data[:notice]).hexdigest() != pin:
            notice = 0
        reviewed_recipe = rel in REPLAY_CONTAINER_RECIPES and hashlib.sha256(data).hexdigest() == REPLAY_CONTAINER_RECIPES[rel]
        for label, pattern in patterns:
            # Root agent instructions may name the assistant they configure.
            if rel == "AGENTS.md" and label == "generated assistant identity":
                continue
            for match in pattern.finditer(text):
                line = text.count("\n", 0, match.start()) + 1
                if label == "host path" and reviewed_recipe and text.startswith("/" + "tmp/replay-packages", match.start()):
                    continue
                if label == "embedded email" and match.end() <= notice:
                    continue
                # Reserved fixture identities are not personal email addresses.
                if (label == "embedded email" and
                        Path(rel).parent == Path("scripts/tests") and
                        Path(rel).name.startswith("test_") and Path(rel).suffix == ".py" and
                        match.group(0).rpartition("@")[2].lower() == "example.invalid"):
                    continue
                if (label == "embedded email" and rel in PUBLICATION_IDENTITY_FILES
                        and match.group(0) in PUBLICATION_IDENTITIES):
                    continue
                problems.append(f"{rel}:{line}: {label}: {match.group(0)}")
    return problems


def scan_commits(repo: Path) -> list[str]:
    generated_name = "co" + "dex"
    result = git(repo, "log", "--format=%H%x00%an%x00%ae%x00%cn%x00%ce%x00%s")
    problems: list[str] = []
    for line in result.stdout.splitlines():
        parts = line.split("\0")
        if len(parts) != 6:
            continue
        commit, author, author_email, committer, committer_email, subject = parts
        haystack = " ".join([author, author_email, committer, committer_email, subject])
        if generated_name.lower() in haystack.lower():
            problems.append(f"{commit}: generated identity string in commit metadata")
    return problems


def scan_commit_message_for_legacy_branch(label: str, commit_text: str) -> list[str]:
    problems: list[str] = []
    pattern = legacy_branch_pattern().pattern
    for match in re.finditer(pattern, commit_text):
        line = commit_text.count("\n", 0, match.start()) + 1
        problems.append(f"{label}:commit-message:{line}: old branch name: {match.group(0)}")
    return problems


def source_refs(repo: Path) -> list[str]:
    refs = set()
    for namespace in [
        "source/unofficial",
        "source/vendor/radxa",
        "source/port/radxa",
        "source/cache/release/custom",
    ]:
        refs.update(for_each_ref(repo, namespace))
    tags = git(
        repo,
        "for-each-ref",
        "--format=%(refname:short)",
        "refs/tags/source/unofficial/edk2",
        check=False,
    )
    if tags.returncode == 0:
        refs.update(line for line in tags.stdout.splitlines() if line)
    return sorted(refs)


def contains_legacy_name(repo: Path, trees: set[str]) -> bool:
    """A negative literal search proves every tree clean, regardless of path attributes.

    Walk the union once. On any candidate (even binary), retain Git's own
    per-ref path, binary, line-number and regular expression semantics.
    """
    if not trees:
        return False
    objects = subprocess.check_output(
        ["git", "rev-list", "--objects", "--no-object-names", "--stdin"], cwd=repo,
        input="".join(tree + "\n" for tree in sorted(trees)).encode(),
    )
    # File-backed stdin avoids a deadlock between two full pipes. Bound
    # memory even for large historical blobs and reject partial responses.
    with tempfile.TemporaryFile() as requests:
        requests.write(objects)
        requests.seek(0)
        with subprocess.Popen(["git", "cat-file", "--batch"], cwd=repo,
                              stdin=requests, stdout=subprocess.PIPE) as batch:
            found = False
            for oid in objects.splitlines():
                header = batch.stdout.readline().split()
                if len(header) != 3 or header[0] != oid or header[1] not in (b"tree", b"blob"):
                    raise ReconstructionError(f"unexpected object response for {oid!r}: {header!r}")
                size = int(header[2])
                tail = b""
                while size > 0:
                    part = batch.stdout.read(min(size, 1024 * 1024))
                    if not part:
                        raise ReconstructionError(f"incomplete object {oid!r}")
                    if header[1] == b"blob" and LEGACY_ROOT.encode() in tail + part:
                        found = True
                    tail = part[-len(LEGACY_ROOT):]
                    size -= len(part)
                if batch.stdout.read(1) != b"\n":
                    raise ReconstructionError(f"bad object terminator for {oid!r}")
            if batch.stdout.read(1) or batch.wait():
                raise ReconstructionError("incomplete source object scan")
    return found


def scan_source_refs(repo: Path, verbose: bool) -> list[str]:
    problems: list[str] = []
    targets = {}
    trees = set()
    for ref in source_refs(repo):
        if verbose:
            print(f"scan ref {ref}")
        resolved_ref = resolve_ref(repo, ref)
        commit, tree, message = git(repo, "log", "-1", "--format=%H%x00%T%x00%B", resolved_ref).stdout.split("\0", 2)
        targets[ref] = commit
        trees.add(tree)
        problems.extend(scan_commit_message_for_legacy_branch(ref, message))
    if contains_legacy_name(repo, trees):
        for ref, commit in targets.items():
            result = git(repo, "grep", "-n", "-I", "-E", legacy_branch_pattern().pattern, commit, "--", ".", check=False)
            if result.returncode == 0:
                problems.extend(f"{ref}: {line}" for line in result.stdout.splitlines())
            elif result.returncode != 1:
                detail = (result.stderr or result.stdout or "unknown git grep failure").strip()
                problems.append(f"{ref}: source ref scan failed: {detail}")
    return problems


def main() -> None:
    started = time.monotonic()
    args = parser().parse_args()
    repo = repo_root(Path(__file__))
    problems = scan_files(repo, truthy(args.v))
    if truthy(args.scan_commits):
        problems.extend(scan_commits(repo))
    if truthy(args.scan_source_refs):
        problems.extend(scan_source_refs(repo, truthy(args.v)))
    if problems:
        raise ReconstructionError("identity integrity check failed:\n" + "\n".join(f"  - {p}" for p in problems))
    print(f"identity integrity check passed in {format_duration(time.monotonic() - started)}")


if __name__ == "__main__":
    main_wrapper(main)
