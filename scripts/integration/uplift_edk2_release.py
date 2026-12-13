#!/usr/bin/env python3
"""Run the mechanical stages of an EDK2 stable-release uplift."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from integration import integrate_source_release
from integration import promote_unofficial_compatibility
from integration import promote_unofficial_release
from integration.promote_unofficial_release import previous_unofficial_source, release_line

from reconstruction_common import (
    CACHE_BASE_EDK2_PREFIX,
    EDK2_REFS_MANIFEST,
    RADXA_REFS_MANIFEST,
    UNOFFICIAL_REFS_MANIFEST,
    ReconstructionError,
    load_json,
    radxa_source_ref,
    ref_manifest_records,
    source_target_ref_records,
    version_key,
    check_immutable_refs,
    clear_metadata_caches,
    format_duration,
    main_wrapper,
    ref_exists,
    release_for_edk2_ref,
    release_entry,
    release_metadata_ref,
    tree_id,
    repo_root,
    truthy,
    unofficial_line_policies,
    unofficial_rendered_tree,
    unofficial_source_policy,
)


HELP = """uplift-edk2-release

Imports the EDK2 components and retained compatibility source once, then ports
each selected Radxa source and its corresponding Unofficial checkpoint.

Required variables:
  EDK2_BASE=<edk2-stableYYYYMM>
      New upstream EDK2 stable release.

Optional variables:
  FROM_EDK2_BASE=<edk2-stableYYYYMM>
      Previous EDK2 base used to compute Radxa/unofficial deltas.
      Default: config/policies.json unofficial_source_policy current_edk2_release.
  RADXA_RELEASE=<release>|all
      Carry forward one release, all releases in LINE, or all lines.
      Default: config/policies.json unofficial_source_policy current_radxa_release.
  LINE=<major.minor>
      Restrict selection to this line. With RADXA_RELEASE=all, the default
      is all lines. With no release, the default is the policy-selected line.
  CIX_RELEASE=<release>
      CIX release component set used by the rendered source target.
      Default: config/policies.json unofficial_source_policy current_cix_release.
  EDK2_REF=<ref>
  EDK2_PLATFORMS_REF=<ref>
  EDK2_NON_OSI_REF=<ref>
      Explicit upstream objects to record. Companion refs may usually be omitted;
      integrate-source-release selects the latest upstream master commit at or
      before the EDK2 stable tag timestamp.
  COMPATIBILITY_REF=<ref>
      Resolved retained EDK2 compatibility source-port commit from a conflict
      handoff.
  RADXA_REF=<ref>
      Resolved Radxa source-port commit from a conflict handoff.
  UNOFFICIAL_REF=<ref>
      Resolved unofficial source-port commit from a conflict handoff.
  RESUME_RADXA_RELEASE=<release>
      Required with RADXA_REF or UNOFFICIAL_REF in a bulk uplift.
  UNOFFICIAL_REF_STAGE=auto|source|overlay|final
      Stage represented by the Unofficial resolution. Use final for a
      reviewed complete tree. Default: auto.
  FROM_REF=<ref>
      Override the previous Unofficial source in single-release mode.
  UPDATE_CURRENT=0|1 / UPDATE_POLICY=0|1
      Advance the line tip and policy for a single active release.
      Bulk and historical selections default to 0 for both.
  PROMOTE_EXISTING=0|1
      Select one existing checkpoint and skip integration and porting.
      Requires explicit UPDATE_CURRENT=1 and/or UPDATE_POLICY=1.
  RELEASE=<source-target>
      Rendered source target to refresh. Default is derived from EDK2_BASE,
      CIX_RELEASE, and RADXA_RELEASE.
  SKIP_RENDER=0|1
      Skip render-release-branch.
      Default: 0.
  VERIFY=0|1
      Run verify-build-matrix after the render stage.
      Default: 1.
  WRITE=0|1
      Required before refs, tags, or config files are updated. With WRITE=0 the
      command validates inputs, reports skipped/completed stages, and delegates
      dry runs for stages whose prerequisites already exist.
  FORCE=0|1
      Passed to render-release-branch when refreshing an existing cache branch.
      Default: 1 for this orchestrated uplift.
  ALLOW_REPLACE=0|1
      Existing refs are verified and reused. Corrections use the separate
      source-release maintenance workflow.
  V=0|1
      Print delegated commands and git operations.

If a source-port conflict is genuine, the primitive command preserves a
worktree and stops. Resolve the worktree, commit the result there, and rerun
this target with COMPATIBILITY_REF=<commit>, RADXA_REF=<commit>, or
UNOFFICIAL_REF=<commit> depending on which stage stopped.
"""


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter, epilog=HELP)
    p.add_argument("--edk2-base", default=os.environ.get("EDK2_BASE", ""))
    p.add_argument("--from-edk2-base", default=os.environ.get("FROM_EDK2_BASE", ""))
    p.add_argument("--radxa-release", default=os.environ.get("RADXA_RELEASE", ""))
    p.add_argument("--line", default=os.environ.get("LINE", ""))
    p.add_argument("--cix-release", default=os.environ.get("CIX_RELEASE", ""))
    p.add_argument("--edk2-ref", default=os.environ.get("EDK2_REF", ""))
    p.add_argument("--edk2-platforms-ref", default=os.environ.get("EDK2_PLATFORMS_REF", ""))
    p.add_argument("--edk2-non-osi-ref", default=os.environ.get("EDK2_NON_OSI_REF", ""))
    p.add_argument("--compatibility-ref", default=os.environ.get("COMPATIBILITY_REF", ""))
    p.add_argument("--radxa-ref", default=os.environ.get("RADXA_REF", ""))
    p.add_argument("--unofficial-ref", default=os.environ.get("UNOFFICIAL_REF", ""))
    p.add_argument("--resume-radxa-release", default=os.environ.get("RESUME_RADXA_RELEASE", ""))
    p.add_argument("--unofficial-ref-stage", default=os.environ.get("UNOFFICIAL_REF_STAGE", "auto"))
    p.add_argument("--update-current", default=os.environ.get("UPDATE_CURRENT", ""))
    p.add_argument("--update-policy", default=os.environ.get("UPDATE_POLICY", ""))
    p.add_argument("--promote-existing", default=os.environ.get("PROMOTE_EXISTING", "0"))
    p.add_argument("--from-ref", default=os.environ.get("FROM_REF", ""))
    p.add_argument("--release", default=os.environ.get("RELEASE", ""))
    p.add_argument("--skip-render", default=os.environ.get("SKIP_RENDER", "0"))
    p.add_argument("--verify", default=os.environ.get("VERIFY", "1"))
    p.add_argument("--write", default=os.environ.get("WRITE", "0"))
    p.add_argument("--force", default=os.environ.get("FORCE", "1"))
    p.add_argument("--allow-replace", default=os.environ.get("ALLOW_REPLACE", "0"))
    p.add_argument("--v", default=os.environ.get("V", "0"))
    return p


def normalise_edk2_base(value: str) -> str:
    value = value.strip()
    if not value:
        return value
    if value.startswith("edk2-stable"):
        return value
    if value.startswith("edk2-"):
        return "edk2-stable" + value.removeprefix("edk2-")
    return "edk2-stable" + value


def release_inventory(repo: Path, from_edk2_base: str, lines: dict) -> set[str]:
    # Stock qualification records find missing predecessor pairs as well as
    # complete pairs. Older vendor-only snapshots do not enter a modern uplift.
    policy = load_json(repo, "config/policies.json")
    inventory = set(policy.get("firmware_qualification_policy", {}).get("stock_radxa_releases", []))
    inventory.update(record["current_radxa_release"] for record in lines.values()
                     if record.get("current_radxa_release"))
    for manifest in (RADXA_REFS_MANIFEST, UNOFFICIAL_REFS_MANIFEST):
        inventory.update(
            record["radxa_release"]
            for record in ref_manifest_records(repo, manifest)
            if record.get("edk2_base") == from_edk2_base and record.get("radxa_release")
            and record.get("type") in {"ported-vendor-source", "unofficial-release-checkpoint"}
        )
    return inventory


def select_releases(repo: Path, args: argparse.Namespace, from_edk2_base: str,
                    default_line: str, lines: dict) -> list[str]:
    if args.radxa_release == "all":
        inventory = release_inventory(repo, from_edk2_base, lines)
        selected = [release for release in inventory if not args.line or release_line(release) == args.line]
        if not selected:
            raise ReconstructionError(f"no maintained Radxa releases for LINE={args.line or '<all>'}")
        if args.from_ref or args.release or truthy(args.update_current) or truthy(args.update_policy):
            raise ReconstructionError("bulk uplift requires checkpoint-only updates and per-release source targets")
    else:
        policy = lines.get(args.line or default_line, {})
        selected = [args.radxa_release or str(policy.get("current_radxa_release", ""))]
        if not selected[0]:
            raise ReconstructionError(f"RADXA_RELEASE is required for LINE={args.line or '<unset>'}")
        if args.line and release_line(selected[0]) != args.line:
            raise ReconstructionError(f"Radxa {selected[0]} does not belong to LINE={args.line}")

    if args.radxa_release == "all" and args.unofficial_ref and args.unofficial_ref_stage != "auto":
        raise ReconstructionError("bulk Unofficial resolutions must use the recorded auto-detected conflict stage")
    if args.resume_radxa_release and args.resume_radxa_release not in selected:
        raise ReconstructionError("RESUME_RADXA_RELEASE must belong to the selected releases")
    if args.radxa_release == "all" and (args.radxa_ref or args.unofficial_ref) and not args.resume_radxa_release:
        raise ReconstructionError("bulk RADXA_REF/UNOFFICIAL_REF requires RESUME_RADXA_RELEASE")
    if args.resume_radxa_release and not (args.radxa_ref or args.unofficial_ref):
        raise ReconstructionError("RESUME_RADXA_RELEASE requires RADXA_REF or UNOFFICIAL_REF")
    return sorted(selected, key=version_key)


def source_target(edk2_base: str, cix_release: str, radxa_release: str) -> str:
    release = release_for_edk2_ref(edk2_base)
    if cix_release:
        return f"edk2-{release}/cix-{cix_release}/radxa-{radxa_release}/unofficial"
    return f"edk2-{release}/radxa-{radxa_release}/unofficial"


def run_script(repo: Path, script: str, env_updates: dict[str, str], *, verbose: bool) -> None:
    env = os.environ.copy()
    env.update(env_updates)
    env["PYTHONPATH"] = str(repo / "scripts")
    cmd = [sys.executable, str(repo / "scripts" / script), "--v", env.get("V", "0")]
    if verbose:
        pretty = " ".join(f"{key}={value}" for key, value in sorted(env_updates.items()) if value)
        print(f"[uplift] {pretty} {' '.join(cmd)}")
    result = subprocess.run(cmd, cwd=repo, env=env, check=False)
    if result.returncode != 0:
        raise SystemExit(result.returncode)
    clear_metadata_caches()


def run_make(repo: Path, target: str, env_updates: dict[str, str], *, verbose: bool) -> None:
    env = os.environ.copy()
    env.update(env_updates)
    cmd = ["make", "--no-print-directory", target]
    if verbose:
        pretty = " ".join(f"{key}={value}" for key, value in sorted(env_updates.items()) if value)
        print(f"[uplift] {pretty} {' '.join(cmd)}")
    result = subprocess.run(cmd, cwd=repo, env=env, check=False)
    if result.returncode != 0:
        raise SystemExit(result.returncode)


def run_source_stage(entry_point, values: dict[str, str], *, verbose: bool,
                     conflict_resume: str = "", **kwargs) -> None:
    argv = [f"--{key.lower().replace('_', '-')}={value}" for key, value in values.items()]
    argv.append(f"--v={int(verbose)}")
    if verbose:
        print("[uplift]", entry_point.__module__, *argv, flush=True)
    try:
        entry_point(argv, **kwargs)
    except ReconstructionError as exc:
        if conflict_resume and "source-port conflict worktree preserved at:" in str(exc):
            raise ReconstructionError(f"{exc}\n[uplift] Rerun with {conflict_resume}.") from exc
        raise
    clear_metadata_caches()


def integrate_upstream(repo: Path, component: str, base: str, explicit_ref: str,
                       write: str, verbose: bool) -> None:
    target = f"source/base/{component}/{base}"
    record = next((record for record in ref_manifest_records(repo, EDK2_REFS_MANIFEST)
                   if record["ref"] == target), None)
    if record and ref_exists(repo, target):
        if explicit_ref:
            requested = integrate_source_release.available_commit_id(repo, explicit_ref)
            if not requested or requested != record["object_id"]:
                raise ReconstructionError(
                    f"{target} is recorded at {record['object_id']}, incompatible with {explicit_ref}"
                )
        else:
            upstream = f"refs/tags/{base}" if component == "edk2" else "refs/heads/master"
            if record.get("upstream_ref") != upstream:
                raise ReconstructionError(
                    f"{target} uses explicit pin {record.get('upstream_ref')}; "
                    f"pass {component.upper().replace('-', '_')}_REF={record['object_id']} to reuse it"
                )
            if component != "edk2":
                timestamp = integrate_source_release.commit_timestamp(repo, f"source/base/edk2/{base}")
                if record.get("selected_at_or_before") != timestamp:
                    raise ReconstructionError(f"{target}: recorded companion selection timestamp differs from {base}")
        print(f"[uplift] {target} already exists; skipping", flush=True)
        return
    print(f"[uplift] integrating {target}", flush=True)
    run_source_stage(integrate_source_release.main, {
        "TYPE": "upstream", "COMPONENT": component, "RELEASE": base,
        "REF": explicit_ref, "WRITE": write, "ALLOW_REPLACE": "0",
    }, verbose=verbose)


def main() -> None:
    started = time.monotonic()
    args = parser().parse_args()
    repo = repo_root(Path(__file__))
    default_line, lines = unofficial_line_policies(unofficial_source_policy(repo))
    verbose = truthy(args.v)
    write = "1" if truthy(args.write) else "0"
    edk2_base = normalise_edk2_base(args.edk2_base)
    if not edk2_base:
        raise ReconstructionError("EDK2_BASE is required")
    if truthy(args.allow_replace):
        raise ReconstructionError("uplift preserves existing source identities; use checkpoint correction for reviewed descendants")

    previous_base = normalise_edk2_base(args.from_edk2_base)
    if truthy(args.promote_existing):
        if args.radxa_release in {"", "all"} or not (truthy(args.update_current) or truthy(args.update_policy)):
            raise ReconstructionError("PROMOTE_EXISTING requires one explicit RADXA_RELEASE and selection updates")
        if any((args.from_ref, args.edk2_ref, args.edk2_platforms_ref, args.edk2_non_osi_ref,
                args.compatibility_ref, args.radxa_ref, args.unofficial_ref, args.resume_radxa_release)):
            raise ReconstructionError("PROMOTE_EXISTING accepts no source overrides")
    elif not previous_base:
        selected_line = args.line
        if not selected_line and args.radxa_release not in {"", "all"}:
            selected_line = release_line(args.radxa_release)
        selected = lines.get(selected_line, lines.get(default_line, {}))
        previous_base = normalise_edk2_base(str(selected.get("current_edk2_release", "")))
        if previous_base == edk2_base:
            compatibility = next((record for record in ref_manifest_records(repo, UNOFFICIAL_REFS_MANIFEST)
                                  if record.get("ref") == f"source/unofficial/{edk2_base}"), {})
            previous_base = str(compatibility.get("from_edk2_base", ""))
    if not truthy(args.promote_existing) and (not previous_base or previous_base == edk2_base):
        raise ReconstructionError("FROM_EDK2_BASE must identify the previous EDK2 release")

    releases = select_releases(repo, args, previous_base, default_line, lines)
    check_immutable_refs(repo)
    materialised_bases: dict[str, str] = {}
    plans = []
    problems = []
    unofficial_records = {
        record["ref"]: record for record in ref_manifest_records(repo, UNOFFICIAL_REFS_MANIFEST)
    }
    radxa_records = {
        record["ref"]: record for record in ref_manifest_records(repo, RADXA_REFS_MANIFEST)
    }
    for release in releases:
        line = release_line(release)
        policy = lines.get(line, {})
        policy_base = normalise_edk2_base(str(policy.get("current_edk2_release", "")))
        active = (args.radxa_release != "all" and policy.get("current_radxa_release") == release
                  and policy_base in {previous_base, edk2_base})
        update_current = (truthy(args.update_current) if args.update_current
                          else active and (not args.update_policy or truthy(args.update_policy)))
        update_policy = (truthy(args.update_policy) if args.update_policy
                         else active and (not args.update_current or truthy(args.update_current)))
        if (update_current or update_policy) and not policy:
            problems.append(f"{release}: selection updates require a configured line {line}")
        cix = args.cix_release or str(policy.get("current_cix_release", ""))
        from_ref = args.from_ref
        if not truthy(args.promote_existing):
            try:
                old_port = radxa_source_ref(repo, release, previous_base)
                if old_port not in radxa_records:
                    raise ReconstructionError(f"missing Radxa predecessor record {old_port}")
                if not from_ref:
                    exact = f"source/unofficial/{release}/{previous_base}"
                    if not ref_exists(repo, exact) or unofficial_records.get(exact, {}).get("type") != "unofficial-release-checkpoint":
                        raise ReconstructionError(f"missing exact predecessor checkpoint or manifest record {exact}")
                    from_ref = previous_unofficial_source(
                        repo, release, previous_base, use_current=update_current or update_policy,
                    )
                if not ref_exists(repo, from_ref):
                    raise ReconstructionError(f"FROM_REF is unavailable locally: {from_ref}")
                predecessor = unofficial_records.get(from_ref, {})
                if predecessor and predecessor.get("radxa_source_ref", old_port) != old_port:
                    raise ReconstructionError(f"{from_ref} is not based on {old_port}")
            except ReconstructionError as exc:
                problems.append(f"{release}: {exc}")
        plans.append((release, line, cix, from_ref, update_current, update_policy))
    if problems:
        raise ReconstructionError("uplift prerequisites failed:\n  " + "\n  ".join(problems))

    print(f"[uplift] EDK2 base: {edk2_base}; previous base: {previous_base or '<recorded>'}", flush=True)
    print("[uplift] Radxa releases: " + ", ".join(releases), flush=True)
    base_ref = CACHE_BASE_EDK2_PREFIX + edk2_base
    ready = truthy(args.promote_existing)
    if not ready:
        for component, explicit_ref in (
            ("edk2", args.edk2_ref), ("edk2-platforms", args.edk2_platforms_ref),
            ("edk2-non-osi", args.edk2_non_osi_ref),
        ):
            integrate_upstream(repo, component, edk2_base, explicit_ref, write, verbose)
        ready = all(ref_exists(repo, f"source/base/{component}/{edk2_base}")
                    for component in ("edk2", "edk2-platforms", "edk2-non-osi"))
        if ready and (write == "1" or ref_exists(repo, f"source/unofficial/{edk2_base}")):
            run_source_stage(promote_unofficial_compatibility.main, {
                "EDK2_BASE": edk2_base, "FROM_EDK2_BASE": previous_base, "FROM_REF": "",
                "RESOLVED_REF": args.compatibility_ref, "WRITE": write, "ALLOW_REPLACE": "0",
            }, verbose=verbose, materialised_bases=materialised_bases,
                conflict_resume="COMPATIBILITY_REF=<resolved-commit>")
        else:
            print(f"[uplift] dry run; would port retained compatibility source for {base_ref}")

    for release, line, cix, from_ref, update_current, update_policy in plans:
        render_target = args.release or source_target(edk2_base, cix, release)
        print(f"[uplift] Radxa {release}: {from_ref or '<recorded>'} -> {render_target}", flush=True)
        resume = args.radxa_release != "all" or release == args.resume_radxa_release
        resume_release = f"RESUME_RADXA_RELEASE={release} " if args.radxa_release == "all" else ""
        port_ref = f"source/port/radxa/{release}/{edk2_base}"
        checkpoint = f"source/unofficial/{release}/{edk2_base}"
        if ready and not truthy(args.promote_existing) and (write == "1" or ref_exists(repo, port_ref)):
            print(f"[uplift] Radxa stage for {release}", flush=True)
            run_source_stage(integrate_source_release.main, {
                "TYPE": "vendor", "VENDOR": "radxa", "RELEASE": release,
                "EDK2_BASE": edk2_base, "FROM_EDK2_BASE": previous_base, "RADXA_SOURCE": "port",
                "REF": args.radxa_ref if resume else "", "MATERIALISE": "0" if resume and args.radxa_ref else "1",
                "WRITE": write, "ALLOW_REPLACE": "0",
            }, verbose=verbose, materialised_bases=materialised_bases,
                conflict_resume=f"{resume_release}RADXA_REF=<resolved-commit>")
        if ready and (truthy(args.promote_existing)
                      or (ref_exists(repo, port_ref) and (write == "1" or ref_exists(repo, checkpoint)))):
            print(f"[uplift] Unofficial stage for {release}", flush=True)
            run_source_stage(promote_unofficial_release.main, {
                "EDK2_BASE": edk2_base, "FROM_EDK2_BASE": previous_base,
                "RADXA_RELEASE": release, "LINE": line, "CIX_RELEASE": cix,
                "FROM_REF": from_ref, "RESOLVED_REF": args.unofficial_ref if resume else "",
                "RESOLVED_REF_STAGE": (args.unofficial_ref_stage or "auto") if resume else "auto",
                "WRITE": write, "ALLOW_REPLACE": "0", "PROMOTE_EXISTING": args.promote_existing,
                "UPDATE_CURRENT": str(int(update_current)), "UPDATE_POLICY": str(int(update_policy)),
            }, verbose=verbose, conflict_resume=f"{resume_release}UNOFFICIAL_REF=<resolved-commit>")
        else:
            print(f"[uplift] dry run; Radxa/Unofficial source stages pending for {release}")

        if not truthy(args.skip_render) and write == "1":
            branch, entry = release_entry(repo, render_target, require=True)
            recorded = source_target_ref_records(repo).get(branch, {}).get("tree_id")
            if (recorded and ref_exists(repo, branch)
                    and recorded == tree_id(repo, branch)
                    and recorded == unofficial_rendered_tree(
                        repo, entry["source_ref"], release_metadata_ref(repo, release, edk2_base), release
                    )):
                print(f"[uplift] {render_target} already matches the recorded render")
            else:
                print(f"[uplift] rendering {render_target}", flush=True)
                run_script(repo, "build/render_release_branch.py", {
                    "RELEASE": render_target, "PERSIST": "1", "REBUILD": "1",
                    "FORCE": str(int(truthy(args.force))), "V": str(int(verbose)),
                }, verbose=verbose)

    if truthy(args.verify) and write == "1":
        print("[uplift] verifying build matrix", flush=True)
        run_make(repo, "verify-build-matrix", {"V": str(int(verbose))}, verbose=verbose)
    elif truthy(args.verify):
        print("[uplift] dry run; would run verify-build-matrix after WRITE=1")

    print(f"EDK2 uplift orchestration completed in {format_duration(time.monotonic() - started)}")


if __name__ == "__main__":
    main_wrapper(main)
