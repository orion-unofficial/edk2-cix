#!/usr/bin/env python3
"""Promote an Unofficial firmware line onto a newer EDK2 release base."""

from __future__ import annotations

import argparse
import os
import time
from pathlib import Path

import sys

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from integration.import_workflow import (
    ZERO_OID,
    ensure_target_not_checked_out_dirty,
    ref_oid,
    transaction_update_refs,
)
from reconstruction_common import (
    BUILD_INFRA_OVERLAY_PATHS,
    UNOFFICIAL_REFS_MANIFEST,
    ReconstructionError,
    active_unofficial_source_ref,
    branch_to_ref,
    check_immutable_refs,
    clear_metadata_caches,
    git,
    format_duration,
    historical_unofficial_line_ref,
    load_json,
    main_wrapper,
    normalise_unofficial_immutability_policy,
    radxa_source_ref,
    ref_manifest_records,
    ref_exists,
    release_for_edk2_ref,
    repo_root,
    rev_parse,
    tree_id,
    truthy,
    unofficial_line_policies,
    unofficial_source_policy,
    unofficial_source_ref,
    update_ref_record,
    version_key,
    write_json,
)
from integration.radxa13_fdf import DUAL_BOARD_RELEASES, normalize_source_fdf
from integration.radxa_source_compatibility import adapt_source_libraries
from source_policy import enforce_source_tree_policy
from integration.source_porting import (
    align_release_metadata,
    apply_source_delta_to_base,
    require_source_port_handoff,
    resume_source_delta_tree,
)
from integration.validate_radxa13_source import validate as validate_radxa13_source


HELP = """promote-unofficial-release

Required variables:
  EDK2_BASE=<edk2-stableYYYYMM>
      New EDK2 base to promote to.
  FROM_EDK2_BASE=<edk2-stableYYYYMM>
      Previous EDK2 base used to compute the Unofficial delta.

Optional variables:
  RADXA_RELEASE=<release>
      Radxa release carried by the line. Default: selected line policy.
  LINE=<major.minor>
      Unofficial development line to advance. Default: selected line policy.
  CIX_RELEASE=<release>
      CIX component release retained in line policy. Default: selected line
      policy.
  FROM_REF=<ref>
      Source tree to port from. Default: the policy-selected Unofficial line tip.
  REF=<ref> or RESOLVED_REF=<ref>
      Reviewed commit from a conflict handoff. The command resumes all stages
      which follow that conflict before recording the promoted source.
  RESOLVED_REF_STAGE=auto|source|overlay|final
      Override resume-stage detection. Use final only for a fully reviewed and
      already-normalised tree. Default: auto.
  UPDATE_CURRENT=0|1
      Also move the policy-selected Unofficial line tip to the promoted tree.
      Default: 1.
  UPDATE_POLICY=0|1
      Update the selected line in config/policies.json.
      Default: 1.
  PROMOTE_EXISTING=0|1
      Select the recorded checkpoint without recreating it. Requires an
      explicit current or policy update and preserves the checkpoint identity.
  ALLOW_REPLACE=0|1
      Existing checkpoints must be corrected with integrate-source-release.
  WRITE=0|1
      Required before refs, tags, or config/policies.json are updated.
  V=0|1
      Print delegated git operations.

The command materialises both EDK2 bases before diffing so nested upstream
submodule gitlinks do not appear as project source changes.
"""


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter, epilog=HELP)
    p.add_argument("--edk2-base", default=os.environ.get("EDK2_BASE", ""))
    p.add_argument("--from-edk2-base", default=os.environ.get("FROM_EDK2_BASE", ""))
    p.add_argument("--radxa-release", default=os.environ.get("RADXA_RELEASE", ""))
    p.add_argument("--line", default=os.environ.get("LINE", ""))
    p.add_argument("--cix-release", default=os.environ.get("CIX_RELEASE", ""))
    p.add_argument("--from-ref", default=os.environ.get("FROM_REF", ""))
    p.add_argument("--resolved-ref", default=os.environ.get("RESOLVED_REF", os.environ.get("REF", "")))
    p.add_argument(
        "--resolved-ref-stage",
        default=os.environ.get("RESOLVED_REF_STAGE", "auto"),
    )
    p.add_argument("--update-current", default=os.environ.get("UPDATE_CURRENT", "1"))
    p.add_argument("--update-policy", default=os.environ.get("UPDATE_POLICY", "1"))
    p.add_argument("--promote-existing", default=os.environ.get("PROMOTE_EXISTING", "0"))
    p.add_argument("--allow-replace", default=os.environ.get("ALLOW_REPLACE", "0"))
    p.add_argument("--write", default=os.environ.get("WRITE", "0"))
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


def update_policy(
    repo: Path,
    *,
    line: str,
    line_ref: str,
    radxa_release: str,
    edk2_base: str,
    cix_release: str,
) -> None:
    path = repo / "config" / "policies.json"
    data = load_json(repo, "config/policies.json")
    old_policy = data.get("unofficial_source_policy")
    if not isinstance(old_policy, dict):
        raise ReconstructionError("config/policies.json is missing unofficial_source_policy")

    default_line, lines = unofficial_line_policies(old_policy)
    migrated_lines = {name: dict(record) for name, record in lines.items()}
    migrated_lines[line] = {
        "current_cix_release": cix_release,
        "current_edk2_release": release_for_edk2_ref(edk2_base),
        "current_radxa_release": radxa_release,
        "current_ref": line_ref,
    }
    data["unofficial_source_policy"] = {
        "default_line": default_line or line,
        "lines": dict(sorted(migrated_lines.items(), key=lambda item: version_key(item[0]))),
        "prefer_versioned_default_alias": truthy(
            old_policy.get("prefer_versioned_default_alias", True)
        ),
    }
    normalise_unofficial_immutability_policy(data)
    write_json(path, data)


def checkpoint_record(
    repo: Path,
    *,
    ref: str,
    source_oid: str,
    line: str,
    radxa_release: str,
    edk2_base: str,
    previous_ref: str,
    provenance: dict[str, str] | None = None,
) -> None:
    existing = next(
        (
            record
            for record in load_json(
                repo, f"config/{UNOFFICIAL_REFS_MANIFEST}"
            ).get("refs", [])
            if record.get("ref") == ref
        ),
        None,
    )
    if existing:
        retained_ref = str(existing.get("previous_unofficial_ref", "")).strip()
        if (
            retained_ref
            and retained_ref != ref
            and not retained_ref.endswith("/current")
        ):
            previous_ref = retained_ref
    update_ref_record(
        repo,
        UNOFFICIAL_REFS_MANIFEST,
        ref,
        {
            "edk2_base": edk2_base,
            "immutable": True,
            "line": line,
            "object_id": source_oid,
            "previous_unofficial_ref": previous_ref,
            "radxa_release": radxa_release,
            "radxa_source_ref": radxa_source_ref(repo, radxa_release, edk2_base),
            "tree_id": tree_id(repo, source_oid),
            "type": "unofficial-release-checkpoint",
            **(provenance or {}),
        },
    )


def release_line(radxa_release: str) -> str:
    return ".".join(radxa_release.split(".")[:2])


def previous_unofficial_source(
    repo: Path, radxa_release: str, edk2_base: str, *, use_current: bool
) -> str:
    exact = unofficial_source_ref(repo, radxa_release, edk2_base)
    if use_current:
        active = active_unofficial_source_ref(repo, radxa_release, edk2_base)
        if active and rev_parse(repo, active) != rev_parse(repo, exact):
            return active
    return historical_unofficial_line_ref(repo, radxa_release, edk2_base) or exact


def existing_checkpoint(repo: Path, ref: str, expected: dict[str, str]) -> dict:
    records = [record for record in ref_manifest_records(repo, UNOFFICIAL_REFS_MANIFEST)
               if record.get("ref") == ref]
    if len(records) != 1:
        raise ReconstructionError(f"{ref}: expected exactly one checkpoint manifest record")
    record = records[0]
    fields = {
        **expected,
        "type": "unofficial-release-checkpoint",
        "object_id": rev_parse(repo, ref),
        "tree_id": tree_id(repo, ref),
    }
    for key, value in fields.items():
        if record.get(key) != value:
            raise ReconstructionError(
                f"{ref}: incompatible {key}: recorded {record.get(key)!r}, requested {value!r}"
            )
    return record


def main(argv: list[str] | None = None) -> None:
    started = time.monotonic()
    args = parser().parse_args(argv)
    repo = repo_root(Path(__file__))
    policy = unofficial_source_policy(repo)
    default_line, lines = unofficial_line_policies(policy)
    selected = lines.get(args.line or default_line, {})
    radxa_release = args.radxa_release.strip() or str(selected.get("current_radxa_release", ""))
    if not radxa_release:
        raise ReconstructionError("RADXA_RELEASE is required for a line without a configured release")
    line = args.line.strip() or release_line(radxa_release)
    if line != release_line(radxa_release):
        raise ReconstructionError(f"Radxa {radxa_release} does not belong to line {line}")
    selected = lines.get(line, {})
    cix_release = args.cix_release.strip() or str(selected.get("current_cix_release", ""))
    current_ref = f"source/unofficial/{line}/current"
    update_current = truthy(args.update_current)
    update_policy_file = truthy(args.update_policy)
    changing_selection = update_current or update_policy_file
    promote_existing = truthy(args.promote_existing)
    verbose = truthy(args.v)
    write = truthy(args.write)

    edk2_base = normalise_edk2_base(args.edk2_base)
    from_edk2_base = normalise_edk2_base(args.from_edk2_base)
    if not edk2_base or (not from_edk2_base and not promote_existing):
        raise ReconstructionError("EDK2_BASE and FROM_EDK2_BASE are required to create a checkpoint")
    if edk2_base == from_edk2_base:
        raise ReconstructionError("EDK2_BASE and FROM_EDK2_BASE must differ")
    if promote_existing and (not changing_selection or args.from_ref or args.resolved_ref or truthy(args.allow_replace)):
        raise ReconstructionError("PROMOTE_EXISTING requires selection updates and accepts no source overrides or ALLOW_REPLACE")
    if changing_selection:
        if not selected or (policy.get("lines") is not None and selected.get("current_ref") != current_ref):
            raise ReconstructionError(f"selection updates require a configured current ref for line {line}")
        if not ref_exists(repo, current_ref):
            raise ReconstructionError(f"current ref is unavailable locally: {current_ref}")

    check_immutable_refs(repo)
    new_port_ref = radxa_source_ref(repo, radxa_release, edk2_base)
    target_ref = f"source/unofficial/{radxa_release}/{edk2_base}"
    has_checkpoint = ref_exists(repo, target_ref)
    identity = {
        "edk2_base": edk2_base,
        "line": line,
        "radxa_release": radxa_release,
        "radxa_source_ref": new_port_ref,
        "radxa_source_object_id": rev_parse(repo, new_port_ref),
    }
    args.from_ref = args.from_ref.strip()
    provenance: dict[str, str] = {}
    if promote_existing:
        if not has_checkpoint:
            raise ReconstructionError(f"reviewed checkpoint is unavailable: {target_ref}")
        requested = {"from_edk2_base": from_edk2_base} if from_edk2_base else {}
        port_object = identity.pop("radxa_source_object_id")
        record = existing_checkpoint(repo, target_ref, {**identity, **requested})
        if record.get("radxa_source_object_id", port_object) != port_object:
            raise ReconstructionError(f"{target_ref}: recorded Radxa port object has changed")
        candidate = record["object_id"]
        previous_object_id = record.get("previous_unofficial_object_id", "")
    else:
        old_port_ref = radxa_source_ref(repo, radxa_release, from_edk2_base)
        args.from_ref = args.from_ref or previous_unofficial_source(
            repo, radxa_release, from_edk2_base, use_current=changing_selection,
        )
        if not ref_exists(repo, args.from_ref):
            raise ReconstructionError(f"FROM_REF is unavailable locally: {args.from_ref}")
        previous_object_id = rev_parse(repo, args.from_ref)
        provenance = {
            **identity,
            "from_edk2_base": from_edk2_base,
            "previous_unofficial_object_id": previous_object_id,
            "previous_radxa_source_object_id": rev_parse(repo, old_port_ref),
        }
        if args.resolved_ref:
            provenance["resolution_object_id"] = rev_parse(repo, args.resolved_ref)
        if has_checkpoint:
            if truthy(args.allow_replace):
                raise ReconstructionError(
                    f"{target_ref}: use integrate-source-release for a descendant checkpoint correction"
                )
            record = existing_checkpoint(repo, target_ref, provenance)
            candidate = record["object_id"]
            print(f"{target_ref} already exists; skipping source port")
        else:
            candidate = port_unofficial(repo, args, line, radxa_release, edk2_base,
                                        old_port_ref, new_port_ref, previous_object_id, verbose)

    update_selection(
        repo, candidate=candidate, target_ref=target_ref, has_checkpoint=has_checkpoint,
        previous_object_id=previous_object_id, previous_ref=args.from_ref, provenance=provenance,
        current_ref=current_ref, selected=selected, line=line, radxa_release=radxa_release,
        edk2_base=edk2_base, cix_release=cix_release, update_current=update_current,
        update_policy_file=update_policy_file, write=write,
    )
    print(f"Unofficial source ready for {edk2_base} in {format_duration(time.monotonic() - started)}")


def port_unofficial(
    repo: Path, args: argparse.Namespace, line: str, radxa_release: str, edk2_base: str,
    old_port_ref: str, new_port_ref: str, previous_object_id: str, verbose: bool,
) -> str:
    message = (
        f"source: promote Unofficial {line} firmware source to {edk2_base}\n\n"
        f"Source-Port-From: {old_port_ref}\n"
        f"Source-Port-To: {new_port_ref}\n"
        f"Source-Ported-Input: {args.from_ref}\n"
        f"Source-Ported-Input-Object: {previous_object_id}\n"
    )
    if args.resolved_ref:
        resolved = rev_parse(repo, args.resolved_ref)
        message += f"Source-Port-Resolution: {resolved}\n"
        stage = args.resolved_ref_stage.strip().lower() or "auto"
        if stage == "auto":
            stage = require_source_port_handoff(
                repo, resolved, label=f"unofficial-{line}-{radxa_release}-{edk2_base}",
                source_ref=args.from_ref, new_base_ref=new_port_ref,
            )
        elif stage not in {"source", "overlay", "final"}:
            raise ReconstructionError("RESOLVED_REF_STAGE must be auto, source, overlay or final")
        tree = resume_source_delta_tree(
            repo,
            resolved=resolved,
            stage=stage,
            source_ref=args.from_ref,
            new_base_ref=new_port_ref,
            label=f"unofficial-{line}-{radxa_release}-{edk2_base}",
            resume_variable="RESOLVED_REF",
            verbose=verbose,
        )
        candidate = git(repo, "commit-tree", tree, "-m", message).stdout.strip()
    else:
        candidate = apply_source_delta_to_base(
            repo,
            old_base_ref=old_port_ref,
            source_ref=args.from_ref,
            new_base_ref=new_port_ref,
            message=message,
            label=f"unofficial-{line}-{radxa_release}-{edk2_base}",
            source_owned_paths=BUILD_INFRA_OVERLAY_PATHS,
            normalise_source=True,
            resume_variable="RESOLVED_REF",
            verbose=verbose,
        )
    candidate = align_release_metadata(
        repo,
        candidate=candidate,
        new_port_ref=new_port_ref,
        to_release=radxa_release,
        verbose=verbose,
    )
    candidate = adapt_source_libraries(repo, candidate)
    if radxa_release in DUAL_BOARD_RELEASES:
        edk2_release = release_for_edk2_ref(edk2_base)
        candidate = normalize_source_fdf(repo, candidate, edk2_release, radxa_release)
        problems = validate_radxa13_source(repo, candidate, edk2_release, radxa_release)
        if problems:
            raise ReconstructionError(
                f"Radxa {radxa_release} structural preflight failed:\n" + "\n".join(problems)
            )
    enforce_source_tree_policy(
        repo,
        ref=candidate,
        label=f"unofficial candidate for Radxa {radxa_release}",
    )

    return candidate


def update_selection(
    repo: Path, *, candidate: str, target_ref: str, has_checkpoint: bool,
    previous_object_id: str, previous_ref: str, provenance: dict[str, str],
    current_ref: str, selected: dict, line: str, radxa_release: str, edk2_base: str,
    cix_release: str, update_current: bool, update_policy_file: bool, write: bool,
) -> None:
    updates = []
    if not has_checkpoint:
        updates.append((branch_to_ref(target_ref), candidate, ZERO_OID))

    archive = None
    policy_values = {
        "current_radxa_release": radxa_release,
        "current_edk2_release": release_for_edk2_ref(edk2_base),
        "current_cix_release": cix_release,
    }
    policy_matches = (
        selected.get("current_radxa_release") == radxa_release
        and normalise_edk2_base(str(selected.get("current_edk2_release", ""))) == edk2_base
        and selected.get("current_cix_release", "") == policy_values["current_cix_release"]
    )
    if update_current or update_policy_file:
        local_current = ref_oid(repo, current_ref)
        old_current = local_current or rev_parse(repo, current_ref)
        if not update_current and old_current != candidate:
            raise ReconstructionError("UPDATE_POLICY=1 requires current to already equal the checkpoint or UPDATE_CURRENT=1")
        if not update_policy_file and not policy_matches:
            raise ReconstructionError("UPDATE_CURRENT=1 requires policy to already select this tuple or UPDATE_POLICY=1")
        if old_current != candidate:
            previous_base = normalise_edk2_base(str(selected.get("current_edk2_release", "")))
            previous_radxa = str(selected.get("current_radxa_release", ""))
            old_checkpoint = f"source/unofficial/{previous_radxa}/{previous_base}"
            changing_tuple = old_checkpoint != target_ref
            included = (changing_tuple and old_current == previous_object_id) or git(
                repo, "merge-base", "--is-ancestor", old_current, candidate, check=False,
            ).returncode == 0
            if not included:
                raise ReconstructionError(
                    f"{current_ref} ({old_current}) is not included in {target_ref}; "
                    "port the current changes into a reviewed checkpoint before promoting"
                )
            updates.append((branch_to_ref(current_ref), candidate, local_current or ZERO_OID))
            if changing_tuple and tree_id(repo, old_current) != tree_id(repo, old_checkpoint):
                history_ref = f"source/unofficial/history/{previous_radxa}/{previous_base}"
                if ref_exists(repo, history_ref):
                    if rev_parse(repo, history_ref) != old_current:
                        raise ReconstructionError(f"{history_ref} already records another line tip")
                else:
                    updates.append((branch_to_ref(history_ref), old_current, ZERO_OID))
                    archive = (history_ref, previous_radxa, previous_base, old_current)
                if previous_ref == current_ref:
                    previous_ref = history_ref
            elif previous_ref == current_ref:
                previous_ref = old_checkpoint

    update_policy_file = update_policy_file and not policy_matches
    print(f"  candidate: {candidate} (tree {tree_id(repo, candidate)})")
    for full_ref, new_oid, old_oid in updates:
        print(f"  {full_ref}: {old_oid} -> {new_oid}")
    if update_policy_file:
        print(f"  config/policies.json line {line} -> Radxa {radxa_release} on {edk2_base}")
    if not write:
        print("dry run; set WRITE=1 to apply the displayed updates")
        return
    if not updates and not update_policy_file:
        return

    for full_ref, _new_oid, _old_oid in updates:
        ensure_target_not_checked_out_dirty(repo, full_ref.removeprefix("refs/heads/"))
    paths = [repo / "config" / UNOFFICIAL_REFS_MANIFEST, repo / "config/policies.json"]
    originals = {path: path.read_bytes() if path.exists() else None for path in paths}
    try:
        if not has_checkpoint:
            checkpoint_record(
                repo, ref=target_ref, source_oid=candidate, line=line, radxa_release=radxa_release,
                edk2_base=edk2_base, previous_ref=previous_ref, provenance=provenance,
            )
        if archive:
            history_ref, previous_radxa, previous_base, old_current = archive
            update_ref_record(repo, UNOFFICIAL_REFS_MANIFEST, history_ref, {
                "edk2_base": previous_base,
                "immutable": True,
                "line": line,
                "object_id": old_current,
                "radxa_release": previous_radxa,
                "radxa_source_ref": radxa_source_ref(repo, previous_radxa, previous_base),
                "tree_id": tree_id(repo, old_current),
                "type": "unofficial-historical-line",
            })
        if any(full_ref == branch_to_ref(current_ref) for full_ref, _, _ in updates):
            update_ref_record(repo, UNOFFICIAL_REFS_MANIFEST, current_ref, {
                "cix_release": cix_release,
                "edk2_base": edk2_base,
                "immutable": False,
                "line": line,
                "object_id": candidate,
                "radxa_release": radxa_release,
                "tree_id": tree_id(repo, candidate),
                "type": "unofficial-line-tip",
            })
        if update_policy_file:
            update_policy(repo, line=line, line_ref=current_ref, radxa_release=radxa_release,
                          edk2_base=edk2_base, cix_release=cix_release)
        transaction_update_refs(repo, updates)
    except Exception:
        for path, content in originals.items():
            if content is None:
                path.unlink(missing_ok=True)
            elif path.read_bytes() != content:
                path.write_bytes(content)
        clear_metadata_caches()
        raise


if __name__ == "__main__":
    main_wrapper(main)
