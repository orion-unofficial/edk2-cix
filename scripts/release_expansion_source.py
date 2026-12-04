#!/usr/bin/env python3
"""Prepare one release in a private expansion repository; never publish refs."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import shutil
import subprocess

from dsdt_cpu_conflict import (
    ACCEPTED_GIT_BLOB, ACCEPTED_SHA256, DSDT_CPU_PATH,
    DsdtConflictError, resolve_dsdt_cpu_conflict,
)
from integrate_source_release import manifest_path_for, ported_radxa_source_snapshot, upsert_manifest
from release_expansion import save
from radxa13_fdf import DUAL_BOARD_RELEASES, normalize_source_fdf
from radxa_source_compatibility import adapt_source_libraries, validate_source_libraries
from render_release_branch import (
    cached_worktree_is_dirty, render_from_plan, validate_release_metadata,
)
from reconstruction_common import (
    BUILD_INFRA_OVERLAY_PATHS, ReconstructionError, check_immutable_refs,
    clear_metadata_caches, git, load_ref_records, main_wrapper, matrix_release_values,
    radxa_source_ref, ref_exists, rev_parse, tree_id, version_key, unofficial_correction_ref,
    update_ref_record, synthesise_release_entry, release_to_branch,
)
from source_porting import (
    align_release_metadata, apply_source_delta_to_base, require_source_port_handoff, resolved_source_port_stage,
    resume_source_delta_tree,
)
from radxa13_source_conflicts import (
    INPUTS as RADXA13_CONFLICT_INPUTS, RadxaSourceConflictError,
    validated_overlay_resolution, validated_source_resolution,
)
from source_policy import enforce_no_lfs_pointers, enforce_source_tree_policy
from uplift_radxa_release import port_candidate
from validate_release_inputs import input_problems, validate_inputs
from validate_radxa13_source import validate as validate_radxa13_source


RADXA13_RELEASES = ("1.3.0", "1.3.1", *DUAL_BOARD_RELEASES)


def checkpoint(edk2: str, radxa: str) -> str:
    return f"source/unofficial/{radxa}/edk2-stable{edk2}"


def target(edk2: str, radxa: str) -> str:
    return f"edk2-{edk2}/radxa-{radxa}/unofficial"


def valid_source(repo: Path, edk2: str, radxa: str) -> str | None:
    try:
        entry = synthesise_release_entry(repo, release_to_branch(target(edk2, radxa)))
        if not input_problems(repo, entry):
            return entry["source_ref"]
    except ReconstructionError:
        pass
    return None


def unofficial_seed(repo: Path, edk2: str, radxa: str,
                    vendor_seed: tuple[str, str, str] | None) -> tuple[str, str, str] | None:
    """Replay 1.3.x custom changes from the nearest valid checkpoint on that line."""
    if radxa not in RADXA13_RELEASES:
        return vendor_seed
    for older in reversed([r for r in matrix_release_values(repo)
                           if version_key(r) < version_key(edk2)]):
        if candidate := valid_source(repo, older, radxa):
            return older, radxa, candidate
    if radxa in DUAL_BOARD_RELEASES:
        return None
    return vendor_seed


def validate_structural_source(repo: Path, source: str, edk2: str, radxa: str) -> None:
    """Reject a 1.3.x source whose clean merges lost reviewed firmware semantics."""
    if radxa not in RADXA13_RELEASES:
        return
    problems = validate_radxa13_source(repo, source, edk2, radxa)
    if problems:
        raise ReconstructionError("Radxa 1.3 structural preflight failed:\n" +
                                  "\n".join(f"  - {problem}" for problem in problems))


def validated_final_resolution(repo: Path, resolutions: dict, resolved: str,
                               destination_port: str, destination_source: str
                               ) -> tuple[str, str]:
    """Bind a reviewed final tree to its real parent and destination inputs."""
    required = (
        "unofficial_final_commit", "unofficial_final_tree",
        "unofficial_final_parent_ref", "unofficial_final_parent_commit",
        "unofficial_final_parent_port_ref", "unofficial_final_parent_port_commit",
        "unofficial_final_destination_port_ref", "unofficial_final_destination_port_commit",
        "unofficial_final_destination_source_ref",
    )
    if any(not isinstance(resolutions.get(key), str) or not resolutions[key]
           for key in required):
        raise ReconstructionError("final unofficial resolution requires explicit identity bindings: "
                                  + ", ".join(required))
    for key in ("unofficial_final_commit", "unofficial_final_tree",
                "unofficial_final_parent_commit", "unofficial_final_parent_port_commit",
                "unofficial_final_destination_port_commit"):
        if not re.fullmatch(r"[0-9a-f]{40}", resolutions[key]):
            raise ReconstructionError(f"final unofficial resolution has invalid {key}")
    if (resolutions["unofficial_final_commit"] != resolved or
            resolutions["unofficial_final_tree"] != tree_id(repo, resolved)):
        raise ReconstructionError("final unofficial resolution commit or tree differs")
    parents = git(repo, "rev-list", "--parents", "-n", "1", resolved).stdout.split()
    parent_ref = resolutions["unofficial_final_parent_ref"]
    parent_port = resolutions["unofficial_final_parent_port_ref"]
    parent_oid = resolutions["unofficial_final_parent_commit"]
    if (parents != [resolved, parent_oid] or
            not parent_ref.startswith("source/unofficial/") or
            rev_parse(repo, parent_ref) != parent_oid):
        raise ReconstructionError("final unofficial resolution parent differs")
    records = load_ref_records(repo)
    parent_records = [record for record in records if record.get("ref") == parent_ref]
    if len(parent_records) != 1:
        raise ReconstructionError("final unofficial resolution parent port differs")
    parent_record = parent_records[0]
    if parent_record.get("type") == "unofficial-source-correction":
        # A selected immutable correction retains its original checkpoint's
        # vendor-port binding; never infer the port from tree similarity.
        original_ref = parent_record.get("corrects_ref")
        original_records = [record for record in records if record.get("ref") == original_ref]
        if (unofficial_correction_ref(
                repo, parent_record.get("radxa_release", ""),
                parent_record.get("edk2_base", ""), original_ref) != parent_ref
                or len(original_records) != 1):
            raise ReconstructionError("final unofficial resolution correction parent is not selected")
        original = original_records[0]
        if (original.get("object_id") != parent_record.get("corrects_object_id")
                or original.get("tree_id") != parent_record.get("corrects_tree_id")
                or original.get("radxa_release") != parent_record.get("radxa_release")
                or original.get("edk2_base") != parent_record.get("edk2_base")):
            raise ReconstructionError("final unofficial resolution correction original provenance differs")
        parent_record = original
    if (parent_record.get("type") != "unofficial-release-checkpoint" or
            parent_record.get("radxa_source_ref") != parent_port or
            rev_parse(repo, parent_port) != resolutions["unofficial_final_parent_port_commit"]):
        raise ReconstructionError("final unofficial resolution parent port differs")
    if (resolutions["unofficial_final_destination_port_ref"] != destination_port or
            resolutions["unofficial_final_destination_source_ref"] != destination_source or
            rev_parse(repo, destination_port) !=
            resolutions["unofficial_final_destination_port_commit"]):
        raise ReconstructionError("final unofficial resolution destination differs")
    return parent_ref, parent_port


def _blob(repo: Path, commit: str) -> bytes:
    return subprocess.run(
        ["git", "-C", str(repo), "show", f"{commit}:{DSDT_CPU_PATH}"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True,
    ).stdout


def _resolution_journal(state: Path, edk2: str, radxa: str) -> Path:
    return state / "jobs" / f"{edk2}-{radxa}" / "dsdt-resolution.json"


def validated_dsdt_resolution(repo: Path, journal: Path, edk2: str, radxa: str,
                              source_ref: str, base_ref: str) -> str | None:
    """Reuse only a journal whose private commit still has the reviewed parent and blob."""
    if not journal.exists():
        return None
    row = json.loads(journal.read_text())
    conflict, resolved, ref = (row.get(key, "") for key in
                               ("conflict_commit", "resolution_commit", "resolution_ref"))
    if not all(re.fullmatch(r"[0-9a-f]{40}", oid) for oid in (conflict, resolved)):
        raise ReconstructionError("DSDT resolution journal contains invalid commit identities")
    if ref != f"refs/heads/batch/resolutions/{edk2}-{radxa}-dsdt-cpu":
        raise ReconstructionError("DSDT resolution journal contains an unexpected ref")
    if (row.get("path") != DSDT_CPU_PATH or row.get("stage") != "overlay" or
            row.get("sha256") != ACCEPTED_SHA256 or row.get("blob") != ACCEPTED_GIT_BLOB or
            row.get("source_ref") != source_ref or row.get("base_ref") != base_ref):
        raise ReconstructionError("DSDT resolution journal metadata differs")
    conflict_message = git(repo, "show", "-s", "--format=%B", conflict).stdout
    if (f"source-port: conflict tree for expansion-{edk2}-{radxa}\n" not in conflict_message or
            f"Source-Port-Input: {source_ref}\n" not in conflict_message or
            f"Source-Port-New-Base: {base_ref}\n" not in conflict_message or
            "Source-Port-Conflict-Stage: overlay\n" not in conflict_message):
        raise ReconstructionError("DSDT conflict does not bind to the selected source inputs")
    parents = git(repo, "rev-list", "--parents", "-n", "1", resolved).stdout.split()
    if parents != [resolved, conflict]:
        raise ReconstructionError("DSDT resolution has an unexpected parent")
    if git(repo, "diff", "--name-only", conflict, resolved).stdout.splitlines() != [DSDT_CPU_PATH]:
        raise ReconstructionError("DSDT resolution changed paths outside the reviewed file")
    try:
        expected = resolve_dsdt_cpu_conflict(_blob(repo, conflict))
    except (DsdtConflictError, subprocess.CalledProcessError) as exc:
        raise ReconstructionError(f"DSDT conflict preimage changed: {exc}") from exc
    if _blob(repo, resolved) != expected:
        raise ReconstructionError("DSDT resolution blob differs from reviewed output")
    current = git(repo, "rev-parse", "--verify", ref, check=False)
    if current.returncode == 0:
        if current.stdout.strip() != resolved:
            raise ReconstructionError("private DSDT resolution ref changed")
    else:
        git(repo, "update-ref", ref, resolved, "0" * 40)
    return resolved


def resolve_dsdt_worktree(repo: Path, state: Path, edk2: str, radxa: str,
                          source_ref: str, base_ref: str,
                          error: ReconstructionError) -> str:
    """Commit one exact overlay conflict in the private batch and journal it."""
    match = re.search(r"source-port conflict worktree preserved at: ([^\n]+)", str(error))
    if match is None:
        raise error
    worktree = Path(match.group(1)).resolve()
    if not worktree.is_relative_to((state / "tmp").resolve()) or worktree.name != "worktree":
        raise ReconstructionError("DSDT conflict worktree is outside the private batch") from error
    notes = worktree.parent / "README.md"
    if not notes.is_file() or not worktree.is_dir():
        raise ReconstructionError("DSDT conflict worktree or notes are missing") from error
    body = notes.read_text()
    paths = [line[4:] for line in body.splitlines() if line.startswith("  - ")]
    if paths != [DSDT_CPU_PATH] or "Conflict stage: overlay\n" not in body:
        raise error
    if Path(git(worktree, "rev-parse", "--show-toplevel").stdout.strip()) != worktree:
        raise ReconstructionError("DSDT conflict path is not its Git worktree") from error
    # Imported CRLF blobs can appear modified after checkout even when their
    # raw bytes and modes match the index. Reject only actual worktree edits.
    if cached_worktree_is_dirty(worktree):
        raise ReconstructionError("DSDT conflict worktree is dirty") from error
    conflict = git(worktree, "rev-parse", "HEAD").stdout.strip()
    if git(repo, "rev-list", "--parents", "-n", "1", conflict).stdout.split() != [conflict]:
        raise ReconstructionError("DSDT conflict commit unexpectedly has a parent") from error
    message = git(repo, "show", "-s", "--format=%B", conflict).stdout
    if (f"Source Port Conflict: expansion-{edk2}-{radxa}" not in body or
            f"Source-Port-Input: {source_ref}\n" not in message or
            f"Source-Port-New-Base: {base_ref}\n" not in message or
            "Source-Port-Conflict-Stage: overlay\n" not in message):
        raise ReconstructionError("DSDT conflict identity differs from selected pair") from error
    try:
        resolved_bytes = resolve_dsdt_cpu_conflict(_blob(repo, conflict))
    except (DsdtConflictError, subprocess.CalledProcessError) as exc:
        raise ReconstructionError(f"DSDT conflict is outside reviewed transform: {exc}") from error
    (worktree / DSDT_CPU_PATH).write_bytes(resolved_bytes)
    git(worktree, "add", "--", DSDT_CPU_PATH)
    git(worktree, "-c", "commit.gpgsign=false", "commit", "-m",
        f"Resolve {edk2} Radxa {radxa} DSDT CPU references by topology")
    resolved = git(worktree, "rev-parse", "HEAD").stdout.strip()
    ref = f"refs/heads/batch/resolutions/{edk2}-{radxa}-dsdt-cpu"
    journal = _resolution_journal(state, edk2, radxa)
    journal.parent.mkdir(parents=True, exist_ok=True)
    save(journal, {"conflict_commit": conflict, "resolution_commit": resolved,
                   "resolution_ref": ref, "path": DSDT_CPU_PATH, "stage": "overlay",
                   "sha256": ACCEPTED_SHA256, "blob": ACCEPTED_GIT_BLOB,
                   "source_ref": source_ref, "base_ref": base_ref})
    validated_dsdt_resolution(repo, journal, edk2, radxa, source_ref, base_ref)
    if cached_worktree_is_dirty(worktree):
        raise ReconstructionError("DSDT resolution worktree contains real changes")
    git(repo, "worktree", "remove", "--force", str(worktree))
    shutil.rmtree(notes.parent)
    return resolved


def register_new(repo: Path, journal: Path, ref: str, oid: str, metadata: dict) -> None:
    """Journal before CAS creation so interruption cannot strand an unmanifested ref."""
    record = {"ref": ref, "object_id": oid, "tree_id": tree_id(repo, oid),
              "immutable": True, **metadata}
    manifest = "config/refs-unofficial.json" if ref.startswith("source/unofficial/") else manifest_path_for(ref)
    pending = {"ref": ref, "oid": oid, "record": record, "manifest": manifest,
               "manifest_before": (repo / manifest).read_text()}
    save(journal, pending)
    finish_registration(repo, journal)


def finish_registration(repo: Path, journal: Path) -> None:
    if not journal.exists():
        return
    clear_metadata_caches()
    pending = json.loads(journal.read_text())
    manifest = repo / pending["manifest"]
    try:
        json.loads(manifest.read_text())
    except (json.JSONDecodeError, FileNotFoundError):
        # A crash inside the existing manifest writer may leave a truncated
        # file. Restore only this journal's preimage before replaying its write.
        save(manifest, json.loads(pending["manifest_before"]))
    ref, oid = pending["ref"], pending["oid"]
    if ref_exists(repo, ref):
        if rev_parse(repo, ref) != oid:
            raise ReconstructionError(f"registration conflicts with existing ref: {ref}")
    else:
        git(repo, "update-ref", "refs/heads/" + ref, oid, "0" * 40)
    if ref.startswith("source/unofficial/"):
        update_ref_record(repo, "refs-unofficial.json", ref, pending["record"])
    else:
        upsert_manifest(repo, ref, pending["record"])
    clear_metadata_caches()
    journal.unlink()


def prepare(repo: Path, edk2: str, radxa: str, journal: Path,
            resolutions: dict, *, render: bool = True) -> dict:
    finish_registration(repo, journal)
    check_immutable_refs(repo)
    base = "edk2-stable" + edk2
    exact = checkpoint(edk2, radxa)
    source = valid_source(repo, edk2, radxa)
    if ref_exists(repo, exact) and not source:
        raise ReconstructionError(f"existing checkpoint fails provenance; review required: {exact}")

    records = load_ref_records(repo)
    radxas = sorted({r["radxa_release"] for r in records
                     if r.get("type") == "vendor-source" and r.get("vendor") == "radxa"},
                    key=version_key)
    # Prefer the nearest usable earlier Radxa on this EDK2. Otherwise port the
    # same Radxa from the nearest earlier EDK2. Neither path guesses conflicts.
    seed = None
    for older in reversed([r for r in radxas if version_key(r) < version_key(radxa)]):
        if candidate := valid_source(repo, edk2, older):
            seed = (edk2, older, candidate)
            break
    if seed is None:
        for older in reversed([r for r in matrix_release_values(repo)
                               if version_key(r) < version_key(edk2)]):
            if candidate := valid_source(repo, older, radxa):
                seed = (older, radxa, candidate)
                break

    try:
        port = radxa_source_ref(repo, radxa, base)
    except ReconstructionError:
        if seed is None:
            raise ReconstructionError(f"no reviewed seed available for {target(edk2, radxa)}")
        old_edk2, old_radxa, old_source = seed
        old_base = "edk2-stable" + old_edk2
        port = f"source/port/radxa/{radxa}/{base}"
        port_provenance = {"ported_from": radxa_source_ref(repo, old_radxa, old_base)}
        if radxa in DUAL_BOARD_RELEASES and old_edk2 == edk2:
            port_provenance.update({
                "vendor_delta_from": radxa_source_ref(repo, old_radxa, "edk2-stable202208"),
                "vendor_delta_to": radxa_source_ref(repo, radxa, "edk2-stable202208"),
            })
        if resolutions.get("port_source_journal"):
            try:
                oid = validated_source_resolution(
                    repo, Path(resolutions["port_source_journal"]), edk2, radxa)
            except (RadxaSourceConflictError, OSError, ValueError) as exc:
                raise ReconstructionError(f"vendor-port source journal rejected: {exc}") from exc
            if resolutions.get("port_ref") and rev_parse(repo, resolutions["port_ref"]) != oid:
                raise ReconstructionError("PORT_REF differs from the validated source resolution")
            # The reviewed merge may start from a different source than the
            # nearest automatic seed. Preserve its actual input identities.
            port_provenance = {
                "ported_from": RADXA13_CONFLICT_INPUTS["new"][0],
                "vendor_delta_from": RADXA13_CONFLICT_INPUTS["old"][0],
                "vendor_delta_to": RADXA13_CONFLICT_INPUTS["source"][0],
            }
        elif resolutions.get("port_ref"):
            oid = rev_parse(repo, resolutions["port_ref"])
            if radxa in DUAL_BOARD_RELEASES and old_edk2 == edk2:
                label = f"radxa-{old_radxa}-to-{radxa}-{base}"
                source_ref = port_provenance["vendor_delta_to"]
                base_ref = port_provenance["ported_from"]
                stage = require_source_port_handoff(
                    repo, oid, label=label, source_ref=source_ref, new_base_ref=base_ref,
                )
                tree = resume_source_delta_tree(
                    repo, resolved=oid, stage=stage, source_ref=source_ref, new_base_ref=base_ref,
                    label=label, resume_variable="port_ref", verbose=False,
                )
                port_provenance["resolution_object_id"] = oid
                message = f"source: resolve Radxa {radxa} vendor port on {base}\n\nSource-Port-Resolution: {oid}"
                oid = git(repo, "commit-tree", tree, "-m", message).stdout.strip()
        elif old_edk2 == edk2:
            oid = port_candidate(repo, from_release=old_radxa, to_release=radxa,
                                 edk2_base=base, resolved_ref="", verbose=False)
        else:
            oid = ported_radxa_source_snapshot(
                repo, radxa_source_ref(repo, radxa, old_base), radxa, old_base, base, False)
        if radxa in DUAL_BOARD_RELEASES:
            oid = adapt_source_libraries(repo, oid)
            enforce_no_lfs_pointers(repo, oid, port)
            port_provenance["ported_from_object_id"] = rev_parse(repo, port_provenance["ported_from"])
        enforce_source_tree_policy(repo, ref=oid)
        register_new(repo, journal, port, oid, {
            "type": "ported-vendor-source", "vendor": "radxa", "radxa_release": radxa,
            "edk2_base": base, "base_ref": f"source/cache/base/edk2/{base}",
            **port_provenance,
            "format": "materialised source tree",
        })

    if source is None:
        custom_seed = unofficial_seed(repo, edk2, radxa, seed)
        if custom_seed is None:
            raise ReconstructionError(f"no reviewed unofficial seed for {target(edk2, radxa)}")
        old_edk2, old_radxa, old_source = custom_seed
        old_port = radxa_source_ref(repo, old_radxa, "edk2-stable" + old_edk2)
        label = f"expansion-{edk2}-{radxa}"
        if (str(resolutions.get("unofficial_stage", "auto")).strip().lower() == "final" and
                not resolutions.get("unofficial_ref")):
            raise ReconstructionError("final unofficial resolution requires unofficial_ref")
        resolved = None
        if resolutions.get("unofficial_overlay_journal"):
            try:
                resolved = validated_overlay_resolution(
                    repo, Path(resolutions["unofficial_overlay_journal"]), edk2, radxa,
                    old_source, port)
            except (RadxaSourceConflictError, OSError, ValueError) as exc:
                raise ReconstructionError(f"unofficial overlay journal rejected: {exc}") from exc
            if (resolutions.get("unofficial_ref") and
                    rev_parse(repo, resolutions["unofficial_ref"]) != resolved):
                raise ReconstructionError("unofficial_ref differs from the validated overlay resolution")
            if resolutions.get("unofficial_stage", "auto") not in ("auto", "overlay"):
                raise ReconstructionError("reviewed overlay journal requires overlay stage")
            stage = "overlay"
        elif resolutions.get("unofficial_ref"):
            resolved = rev_parse(repo, resolutions["unofficial_ref"])
            stage = resolved_source_port_stage(
                repo, resolved, resolutions.get("unofficial_stage", "auto"),
                stage_variable="unofficial_stage")
            if stage == "final":
                old_source, old_port = validated_final_resolution(
                    repo, resolutions, resolved, port, exact)
            elif radxa in DUAL_BOARD_RELEASES:
                recorded_stage = require_source_port_handoff(
                    repo, resolved, label=label, source_ref=old_source, new_base_ref=port,
                )
                if stage != recorded_stage:
                    raise ReconstructionError("Unofficial resolution stage differs from the recorded handoff")
        message = (f"source: prepare custom Radxa {radxa} on {base}\n\n"
                   f"Source-Port-From: {old_port}\nSource-Port-To: {port}\n"
                   f"Source-Unofficial-From: {old_source}\n")
        if resolved is not None:
            tree = resume_source_delta_tree(
                repo, resolved=resolved, stage=stage, source_ref=old_source,
                new_base_ref=port, label=label, resume_variable="unofficial_ref", verbose=False)
            oid = git(repo, "commit-tree", tree, "-m", message).stdout.strip()
        else:
            dsdt_journal = _resolution_journal(journal.parent, edk2, radxa)
            resolved = validated_dsdt_resolution(repo, dsdt_journal,
                                                 edk2, radxa, old_source, port)
            if resolved is None:
                try:
                    oid = apply_source_delta_to_base(
                        repo, old_base_ref=old_port, source_ref=old_source, new_base_ref=port,
                        message=message, label=label, source_owned_paths=BUILD_INFRA_OVERLAY_PATHS,
                        normalise_source=True, resume_variable="unofficial_ref", verbose=False)
                except ReconstructionError as error:
                    resolved = resolve_dsdt_worktree(
                        repo, journal.parent, edk2, radxa, old_source, port, error)
            if resolved is not None:
                tree = resume_source_delta_tree(
                    repo, resolved=resolved, stage="overlay", source_ref=old_source,
                    new_base_ref=port, label=label, resume_variable="unofficial_ref", verbose=False)
                oid = git(repo, "commit-tree", tree, "-m", message).stdout.strip()
        source = align_release_metadata(repo, candidate=oid, new_port_ref=port,
                                        to_release=radxa, verbose=False)
        source = adapt_source_libraries(repo, source)
        if radxa in RADXA13_RELEASES:
            source = normalize_source_fdf(repo, source, edk2, radxa)
    else:
        old_source = source

    validate_source_libraries(repo, source)
    enforce_source_tree_policy(repo, ref=source)
    validate_structural_source(repo, source, edk2, radxa)
    if not ref_exists(repo, exact):
        provenance = {}
        if radxa in DUAL_BOARD_RELEASES:
            provenance = {
                "previous_unofficial_object_id": rev_parse(repo, old_source),
                "previous_radxa_source_object_id": rev_parse(repo, old_port),
            }
            if resolved:
                provenance["resolution_object_id"] = resolved
        register_new(repo, journal, exact, rev_parse(repo, source), {
            "type": "unofficial-release-checkpoint", "line": radxa.rsplit(".", 1)[0],
            "radxa_release": radxa, "edk2_base": base, "radxa_source_ref": port,
            "previous_unofficial_ref": old_source, **provenance,
        })
    entry = synthesise_release_entry(repo, release_to_branch(target(edk2, radxa)))
    validate_inputs(repo, entry)
    result = {"release": target(edk2, radxa), "source_ref": entry["source_ref"],
              "source_commit": rev_parse(repo, entry["source_ref"]),
              "source_tree": tree_id(repo, entry["source_ref"]), "port_ref": port,
              "port_commit": rev_parse(repo, port)}
    if not render:
        return result
    branch = release_to_branch(target(edk2, radxa))
    print(f"[expansion] Rendering and verifying {branch}", flush=True)
    rendered = render_from_plan(repo, branch, entry, False)
    validate_release_metadata(repo, rendered, entry, branch)
    tree = git(repo, "ls-tree", "-r", rendered).stdout.splitlines()
    if any(line.startswith("160000 ") or line.endswith("\t.gitmodules") for line in tree):
        raise ReconstructionError("rendered candidate contains gitlinks or active root .gitmodules")
    enforce_source_tree_policy(repo, ref=rendered)
    rendered_ref = f"batch/rendered/{edk2}-{radxa}"
    if ref_exists(repo, rendered_ref):
        if tree_id(repo, rendered_ref) != tree_id(repo, rendered):
            raise ReconstructionError(f"rendered candidate changed: {rendered_ref}")
        rendered = rev_parse(repo, rendered_ref)
    else:
        git(repo, "update-ref", "refs/heads/" + rendered_ref, rendered, "0" * 40)
    return {**result, "rendered_commit": rendered, "rendered_tree": tree_id(repo, rendered)}


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--state", required=True, type=Path)
    p.add_argument("--edk2", required=True)
    p.add_argument("--radxa", required=True)
    p.add_argument("--result", required=True, type=Path)
    args = p.parse_args()
    state = args.state.resolve()
    repo = Path(__file__).resolve().parents[1]
    if repo != state / "repo" or not (state / "plan.json").exists():
        raise ReconstructionError("source preparation is restricted to a private batch repository")
    resolutions = json.loads((state / "resolutions.json").read_text())
    result = prepare(repo, args.edk2, args.radxa, state / "registration.json",
                     resolutions.get(f"{args.edk2}/{args.radxa}", {}))
    save(args.result, result)


if __name__ == "__main__":
    main_wrapper(main)
