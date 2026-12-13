"""Separate source-quality checks from builds when only CI diagnostics changed."""

import argparse
import re
import subprocess


CONTROLLER = ".github/workflows/build-branch-ci.yaml"
SOURCE_PATHS = {
    "config/upstream-versions.json",
    "scripts/ci/check_upstream_versions.py",
    "scripts/ci/classify_firmware_ci.py",
    # Standalone host diagnostics and their native tests only. Do not
    # exempt the directories: other tools and tests consume built images.
    "scripts/diagnostics/diagnose_pcie_smmu.py",
    "scripts/diagnostics/orion_efi_wol.py",
    "scripts/tests/test_diagnose_pcie_smmu.py",
    "scripts/tests/test_firmware_update_safety.py",
    "scripts/tests/test_orion_efi_wol.py",
    "scripts/tests/test_orion_pptt.py",
    "scripts/tests/test_check_upstream_versions.py",
    "scripts/tests/test_github_workflows.py",
    "scripts/tests/test_qualification_policy.py",
}
SOURCE_JOBS = {"classify", "source-model", "qualification"}
JOB = re.compile(rb"(?m)^  ([a-zA-Z][a-zA-Z0-9_-]*):[ \t]*$")


def firmware_workflow(text: bytes) -> tuple[bytes, ...]:
    """Keep all workflow inputs and every job except the source-only gates."""
    prefix, jobs, body = text.partition(b"\njobs:\n")
    starts = list(JOB.finditer(body))
    if not jobs or not starts or starts[0].start() != 0 or re.search(rb"(?m)^[^\s#]", body):
        return (text,)
    names = [match[1].decode("ascii") for match in starts]
    if len(set(names)) != len(names) or not SOURCE_JOBS.issubset(names):
        return (text,)
    ends = [match.start() for match in starts[1:]] + [len(body)]
    return (prefix, *(body[start.start():end] for name, start, end in zip(names, starts, ends)
                      if name not in SOURCE_JOBS))


def git(*args: str) -> bytes:
    return subprocess.check_output(["git", *args])


def classify(base: str, head: str, event: str) -> tuple[str, str]:
    if event in {"workflow_dispatch", "merge_group"}:
        return "full", f"{event} requests full qualification"
    if not re.fullmatch(r"[0-9a-f]{40}", base) or base == "0" * 40:
        return "full", "no comparable base commit"
    try:
        paths = git("diff", "--name-only", "-z", "--no-renames", base, head).decode().rstrip("\0").split("\0")
    except subprocess.CalledProcessError:
        return "full", "no comparable base commit"
    scope = "docs"
    for path in paths:
        if path in {"", "README.md", "MAINTENANCE.md", "FEATURES.md"} or path.startswith(("LICENSES/", "docs/")):
            continue
        if path in SOURCE_PATHS:
            scope = "source"
            continue
        if path == CONTROLLER:
            try:
                left = git("show", f"{base}:{path}")
                right = git("show", f"{head}:{path}")
            except subprocess.CalledProcessError:
                return "full", "workflow controller was added or removed"
            if firmware_workflow(left) == firmware_workflow(right):
                scope = "source"
                continue
        return "full", f"firmware-affecting path: {path!r}"
    return scope, {"docs": "documentation/licensing-only change", "source": "source-quality diagnostics only"}[scope]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base")
    parser.add_argument("head")
    parser.add_argument("event")
    args = parser.parse_args()
    scope, reason = classify(args.base, args.head, args.event)
    print(f"scope={scope}\nreason={reason}")
