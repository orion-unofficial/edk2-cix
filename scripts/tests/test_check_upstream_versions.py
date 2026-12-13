#!/usr/bin/env python3
"""Unit checks for check_upstream_versions.py."""

from __future__ import annotations

from contextlib import redirect_stdout
from io import StringIO
import tempfile
from pathlib import Path
from unittest.mock import patch

from ci.check_upstream_versions import (
    LocalState,
    RemoteRef,
    UpstreamVersionResult,
    advisory_branch_head_detail,
    compare_head,
    compare_tag,
    comparison_items,
    evaluate_comparison,
    latest_docker_tag_from_snapshot,
    latest_remote_subject_from_snapshot,
    latest_remote_tag,
    ls_remote,
    local_file_regex,
    local_json_field,
    local_workflow_action_ref,
    should_fail,
    write_github_summary,
)
from reconstruction_common import ReconstructionError
from tests.test_support import load_function_tests, require


def test_latest_remote_tag_prefers_peeled_commit() -> None:
    refs = [
        RemoteRef("tag-object", "refs/tags/v2.7"),
        RemoteRef("commit-object", "refs/tags/v2.7^{}"),
        RemoteRef("newer-commit", "refs/tags/v2.8"),
    ]
    latest = latest_remote_tag(refs, r"^refs/tags/v(?P<version>\d+\.\d+)$")
    require(latest is not None, "expected a latest tag")
    require(latest.label == "v2.8", "expected the newest version")
    require(latest.object_id == "newer-commit", "expected direct tag object for lightweight tag")

    only_annotated = latest_remote_tag(refs[:2], r"^refs/tags/v(?P<version>\d+\.\d+)$")
    require(only_annotated is not None, "expected annotated tag")
    require(only_annotated.object_id == "commit-object", "expected peeled commit object")


def test_verbose_snapshot_reports_count_without_dumping_refs() -> None:
    snapshot = {
        "example": [
            RemoteRef("first-object", "refs/tags/v1"),
            RemoteRef("second-object", "refs/tags/v2"),
        ]
    }
    output = StringIO()
    with redirect_stdout(output):
        refs = ls_remote(Path("."), "example", snapshot, True, "refs/tags/*")

    require(refs == snapshot["example"], "snapshot refs should be returned unchanged")
    require("inspected 2 ref(s) matching refs/tags/*" in output.getvalue(), "expected count summary")
    require("first-object" not in output.getvalue(), "verbose output must not dump every object")


def test_compare_tag_statuses() -> None:
    current = compare_tag(
        LocalState(label="v2.7", version="2.7", object_id="abc"),
        LocalState(label="v2.7", version="2.7", object_id="abc"),
    )
    require(current[0] == "current", "same tag and object should be current")

    stale = compare_tag(
        LocalState(label="v2.7", version="2.7", object_id="abc"),
        LocalState(label="v2.8", version="2.8", object_id="def"),
    )
    require(stale[0] == "stale", "newer remote tag should be stale")

    changed = compare_tag(
        LocalState(label="v2.7", version="2.7", object_id="abc"),
        LocalState(label="v2.7", version="2.7", object_id="def"),
    )
    require(changed[0] == "changed", "same tag with different object should be changed")


def test_compare_head_statuses() -> None:
    current = compare_head(
        LocalState(label="cix-1.2/bios", object_id="abc"),
        LocalState(label="refs/heads/main", object_id="abc"),
    )
    require(current[0] == "current", "same branch head should be current")

    stale = compare_head(
        LocalState(label="cix-1.2/bios", object_id="abc"),
        LocalState(label="refs/heads/main", object_id="def"),
    )
    require(stale[0] == "stale", "different branch head should be stale")


def test_advisory_branch_head_drift_is_non_fatal_in_strict_mode() -> None:
    result = UpstreamVersionResult(
        source_id="radxa",
        check_id="radxa:commits",
        kind="commits",
        description="Radxa main branch head",
        mode="advisory",
        status="unreleased",
        local="1.2.4",
        remote="refs/heads/main",
        detail="upstream main has unreleased commits",
    )
    require(not should_fail(result, "strict"), "advisory branch-head drift should not fail strict mode")

    strict_result = UpstreamVersionResult(
        source_id="cix-bios",
        check_id="cix-bios:commits",
        kind="commits",
        description="CIX bios branch head",
        mode="strict",
        status="stale",
        local="cix-1.2/bios",
        remote="refs/heads/cix_p1_community_dev",
        detail="remote branch moved",
    )
    require(should_fail(strict_result, "strict"), "strict branch-head drift should still fail strict mode")


def test_radxa_branch_head_detail_reports_different_tips() -> None:
    detail = advisory_branch_head_detail(
        "radxa:commits",
        LocalState(label="1.2.4", object_id="tag-commit"),
        LocalState(label="refs/heads/main", object_id="main-commit"),
    )
    require("differs from the latest recorded Radxa release 1.2.4" in detail, "expected neutral Radxa wording")
    require("main-commit" in detail and "tag-commit" in detail, "expected both remote and local objects in detail")


def test_grouped_comparison_items() -> None:
    check = {
        "id": "edk2",
        "local": {"type": "edk2-release"},
        "release": {"tag_pattern": "tag-regex"},
        "commits": {"ref": "refs/heads/master", "mode": "advisory"},
    }
    items = comparison_items(check)
    require([label for label, _item in items] == ["release", "commits"], "expected release then commits checks")
    require(items[0][1]["kind"] == "latest_tag", "release comparison should default to latest_tag")
    require(items[1][1]["kind"] == "branch_head", "commits comparison should default to branch_head")
    require(items[1][1]["local"] == {"type": "edk2-release"}, "grouped comparison should inherit local state")


def test_grouped_release_subject_comparison_items() -> None:
    check = {
        "id": "cix-bios",
        "local": {"component": "bios", "type": "cix-component-ref"},
        "release": {
            "kind": "release_subject",
            "ref": "refs/heads/cix_p1_community_dev",
            "subject_pattern": "release-regex",
        },
    }
    items = comparison_items(check)
    require([label for label, _item in items] == ["release"], "release_subject should still be a release check")
    require(items[0][1]["kind"] == "release_subject", "release_subject kind should be preserved")


def test_latest_remote_subject_snapshot() -> None:
    refs = [
        RemoteRef("daily", "refs/heads/cix_p1_dev", "daily development"),
        RemoteRef("release-2", "refs/heads/cix_p1_dev~1", "P1 GA 2026Q2 [COMMUNITY] RELEASE"),
        RemoteRef("release-1", "refs/heads/cix_p1_dev~2", "P1 GA 2026Q1 [COMMUNITY] RELEASE"),
    ]
    latest = latest_remote_subject_from_snapshot(refs, "refs/heads/cix_p1_dev", r"^P1 GA .* \[COMMUNITY\] RELEASE$")
    require(latest is not None, "expected a matching release subject")
    require(latest.object_id == "release-2", "expected the newest matching release subject")
    require(latest.label == "P1 GA 2026Q2 [COMMUNITY] RELEASE", "expected release subject label")


def test_detached_release_gate_requires_exact_upstream_baseline_and_keeps_monitoring() -> None:
    oid = "1" * 40
    new = "2" * 40
    branch = "refs/heads/development"
    config = {
        "remote": "vendor", "ref": branch, "kind": "release_subject", "mode": "strict",
        "subject_pattern": r"^Community V(?P<version>\d+\.\d+)$",
        "detached_release": {"object_id": oid, "reason": "advertised history replaced"},
    }
    head = RemoteRef(new, branch, "Release candidate")
    pin = RemoteRef(oid, oid, "Community V1.2")
    for refs, selected, status, fails in (
        ([head, pin], oid, "detached-baseline", False),
        ([head], oid, "unavailable", True),
        ([head, RemoteRef(oid, oid, "Community V1.1")], oid, "unavailable", True),
        ([head, RemoteRef(new, oid, "Community V1.2")], oid, "unavailable", True),
        ([head, pin, RemoteRef(new, branch + "~1", "Community V1.3")], oid, "stale", True),
        ([head, pin], new, "unavailable", True),
    ):
        with patch("ci.check_upstream_versions.local_state", return_value=LocalState("cix-1.2/bios", "1.2", selected)):
            result = evaluate_comparison(Path("."), {"id": "vendor"}, "release", config, {"vendor": refs}, False)
        require(result.status == status, f"expected {status}, got {result}")
        require(should_fail(result, "policy") == fails and should_fail(result, "strict") == fails,
                f"unexpected failure policy for {result}")


def test_github_summary_table() -> None:
    result = UpstreamVersionResult(
        source_id="cix-bootloader1",
        check_id="cix-bootloader1:release",
        kind="release",
        description="Latest CIX bootloader1 release commit",
        mode="advisory",
        status="current",
        local="cix-1.2/bootloader1",
        remote="P1 GA 2026Q2 [COMMUNITY] RELEASE",
        detail="local record matches release commit",
    )
    with tempfile.TemporaryDirectory(prefix="check-upstream-versions-test-") as tmp:
        path = Path(tmp) / "summary.md"
        write_github_summary([result], path)
        summary = path.read_text(encoding="utf-8")
    require("| Source | Check | Status | Policy | Local | Remote | Detail |" in summary, "expected summary table header")
    require("cix-bootloader1" in summary, "expected source ID in summary")
    require("P1 GA 2026Q2 [COMMUNITY] RELEASE" in summary, "expected release subject in summary")


def test_local_file_regex() -> None:
    with tempfile.TemporaryDirectory(prefix="check-upstream-versions-test-") as tmp:
        root = Path(tmp)
        path = root / "scripts/ci"
        path.mkdir(parents=True)
        (path / "ensure_act.sh").write_text(
            'default_runner_image="${ACT_RUNNER_IMAGE:-${EDK2_CIX_ACT_RUNNER_IMAGE:-ghcr.io/catthehacker/ubuntu:act-24.04-20260508}}"\n'
            'act_version="${EDK2_CIX_ACT_VERSION:-0.2.88}"\n',
            encoding="utf-8",
        )
        state = local_file_regex(
            root,
            {
                "path": "scripts/ci/ensure_act.sh",
                "pattern": r'act_version="\$\{EDK2_CIX_ACT_VERSION:-(?P<version>\d+\.\d+\.\d+)\}"',
                "label_template": "v{version}",
            },
        )
        docker_state = local_file_regex(
            root,
            {
                "path": "scripts/ci/ensure_act.sh",
                "pattern": r"(?P<repository>ghcr\.io/catthehacker/ubuntu):(?P<version>act-24\.04-\d{8})",
                "label_template": "{repository}:{version}",
            },
        )
    require(state.label == "v0.2.88", "expected formatted local label")
    require(state.version == "0.2.88", "expected normalized local version")
    require(docker_state.label == "ghcr.io/catthehacker/ubuntu:act-24.04-20260508", "expected image label")
    require(docker_state.version == "act-24.04-20260508", "expected image tag version")


def test_local_json_field_rejects_ambiguous_current_ref() -> None:
    try:
        local_json_field(
            Path("."),
            {
                "field": "source_tag",
                "manifest_path": "manifest.lock.json",
                "ref": "source/unofficial/current",
                "type": "json-field",
            },
        )
    except ReconstructionError as error:
        require("unofficial-default-current" in str(error), "expected line-aware remediation")
    else:
        raise AssertionError("ambiguous unofficial current ref should be rejected")


def test_local_workflow_action_ref() -> None:
    with tempfile.TemporaryDirectory(prefix="check-upstream-versions-test-") as tmp:
        root = Path(tmp)
        workflow_root = root / ".github" / "workflows"
        workflow_root.mkdir(parents=True)
        (workflow_root / "ci.yaml").write_text(
            "steps:\n"
            "  - uses: actions/checkout@v6\n"
            "  - uses: actions/upload-artifact@v7\n",
            encoding="utf-8",
        )
        state = local_workflow_action_ref(root, {"action": "actions/checkout", "type": "workflow-action-ref"})
    require(state.label == "v6", "expected workflow action ref label")
    require(state.version == "6", "expected normalized workflow action version")


def test_workflow_action_refs_must_agree_across_workflows() -> None:
    with tempfile.TemporaryDirectory(prefix="check-upstream-versions-test-") as tmp:
        root = Path(tmp)
        workflows = root / ".github" / "workflows"
        workflows.mkdir(parents=True)
        (workflows / "ci.yaml").write_text(
            "steps:\n  - uses: actions/checkout@v7\n", encoding="utf-8"
        )
        other = workflows / "stmm.yaml"
        local = {"action": "actions/checkout", "type": "workflow-action-ref"}
        for ref in ("v7", "v6", "3d3c42e5aac5ba805825da76410c181273ba90b1"):
            other.write_text(f"steps:\n  - uses: actions/checkout@{ref}\n", encoding="utf-8")
            if ref == "v7":
                require(local_workflow_action_ref(root, local).label == "v7", "matching majors should agree")
                continue
            try:
                local_workflow_action_ref(root, local)
            except ReconstructionError as error:
                detail = str(error)
                require("inconsistent refs" in detail, "mismatched refs must be rejected")
                require("ci.yaml" in detail and "stmm.yaml" in detail, "diagnostic must name both workflows")
                require(ref in detail and "v7" in detail, "diagnostic must name both refs")
            else:
                raise AssertionError(f"mixed workflow action refs must be rejected: {ref}")


def test_workflow_action_newer_major_is_still_reported() -> None:
    remote = latest_remote_tag(
        [RemoteRef("current", "refs/tags/v7"), RemoteRef("newer", "refs/tags/v8")],
        r"^refs/tags/v(?P<version>\d+)$",
    )
    require(remote is not None, "expected a published major tag")
    status, detail = compare_tag(LocalState(label="v7", version="7"), remote)
    require(status == "stale", "newer major must remain visible as stale")
    result = UpstreamVersionResult(
        source_id="github-actions-checkout", check_id="github-actions-checkout:release",
        kind="release", description="Latest checkout major", mode="strict",
        status=status, local="v7", remote=remote.label, detail=detail,
    )
    require(should_fail(result, "policy"), "strict-policy newer majors must still fail")
    with tempfile.TemporaryDirectory(prefix="check-upstream-versions-test-") as tmp:
        path = Path(tmp) / "summary.md"
        write_github_summary([result], path)
        summary = path.read_text(encoding="utf-8")
    require("stale" in summary and "v8" in summary, "summary must report the newer major")


def test_docker_latest_tag_snapshot() -> None:
    latest = latest_docker_tag_from_snapshot(
        [
            RemoteRef("", "docker://act-24.04-20260429"),
            RemoteRef("", "docker://act-24.04-20260508"),
            RemoteRef("", "docker://act-22.04-20260508"),
        ],
        r"^(?P<version>act-24\.04-\d{8})$",
    )
    require(latest is not None, "expected a matching docker snapshot tag")
    require(latest.label == "act-24.04-20260508", "expected newest matching docker tag")
    require(latest.version == "act-24.04-20260508", "expected docker snapshot version")


def main() -> None:
    test_latest_remote_tag_prefers_peeled_commit()
    test_verbose_snapshot_reports_count_without_dumping_refs()
    test_compare_tag_statuses()
    test_compare_head_statuses()
    test_advisory_branch_head_drift_is_non_fatal_in_strict_mode()
    test_radxa_branch_head_detail_reports_different_tips()
    test_grouped_comparison_items()
    test_grouped_release_subject_comparison_items()
    test_latest_remote_subject_snapshot()
    test_detached_release_gate_requires_exact_upstream_baseline_and_keeps_monitoring()
    test_github_summary_table()
    test_local_file_regex()
    test_local_json_field_rejects_ambiguous_current_ref()
    test_local_workflow_action_ref()
    test_workflow_action_refs_must_agree_across_workflows()
    test_workflow_action_newer_major_is_still_reported()
    test_docker_latest_tag_snapshot()
    print("check_upstream_versions tests passed")


def load_tests(loader, tests, pattern):
    return load_function_tests(globals())


if __name__ == "__main__":
    main()
