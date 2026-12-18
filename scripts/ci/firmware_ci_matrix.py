#!/usr/bin/env python3
"""Select actual firmware builds from the public source-target model."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import sys

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from reconstruction_common import (
    NATIVE_STMM_CHECKPOINT_TARGET, ReconstructionError, active_unofficial_source_ref, edk2_ref_for_release,
    main_wrapper, matrix_release_branches, release_entry, show_file, source_target_name,
    unofficial_line_policies, unofficial_source_ref, version_key,
)
from build.validate_release_inputs import validate_inputs


ROOT = Path(__file__).resolve().parents[2]


def qualification_releases(policy: dict) -> tuple[list[str], list[str]]:
    """Keep the vendor baseline and 1.2.4 while following the maintained stack.

    Discovery of a new upstream tag does not promote it. Updating the selected
    Unofficial line deliberately advances both CI and the advertised scope.
    """
    qualification = policy["firmware_qualification_policy"]
    line, lines = unofficial_line_policies(policy["unofficial_source_policy"])
    current = lines[line]
    edk2 = [qualification["baseline_edk2_release"], current["current_edk2_release"]]
    radxa = [qualification["retained_custom_radxa_release"], current["current_radxa_release"]]
    return list(dict.fromkeys(edk2)), list(dict.fromkeys(radxa))


def campaign_releases(repo: Path) -> list[str]:
    records = json.loads((repo / "config/refs-edk2.json").read_text())["releases"]
    return sorted((r["edk2_ref"].removeprefix("edk2-stable") for r in records), key=version_key)


def maintained_lifts(repo: Path):
    """Use the campaign's maintained checkpoints, including the former line tip."""
    policy = json.loads((repo / "config/policies.json").read_text())
    qualification = policy["firmware_qualification_policy"]
    releases = campaign_releases(repo)
    if not set(qualification["required_edk2_releases"]) <= set(releases):
        raise ReconstructionError("maintained EDK2 release missing from the source inventory")
    for release in releases:
        base = edk2_ref_for_release(release)
        for family in qualification["stock_radxa_releases"]:
            # As in check_source_build_inputs.effective_source_refs, use the
            # versioned checkpoint even where the ordinary name replays history.
            ref = active_unofficial_source_ref(repo, family, base) or unofficial_source_ref(repo, family, base)
            yield family, release, ref


def stock_matrix(targets: list[str], policy: dict) -> dict:
    """Enumerate exact vendor replays; each reusable workflow covers both boards."""
    qualification = policy["firmware_qualification_policy"]
    baseline = qualification["baseline_edk2_release"]
    # A vendor package can be replayed without any corresponding custom port.
    versions = qualification.get("replay_only_radxa_releases", []) + qualification["stock_radxa_releases"]
    _, custom_radxa = qualification_releases(policy)
    if not versions or len(set(versions)) != len(versions):
        raise ValueError("stock replay releases must be nonempty and unique")
    if not set(custom_radxa).issubset(versions):
        raise ValueError("maintained custom Radxa releases must also have stock replay coverage")
    requested = {f"edk2-{baseline}/radxa-{version}" for version in versions}
    missing = requested - set(targets)
    if missing:
        raise ValueError("missing maintained stock source targets: " + ", ".join(sorted(missing)))
    return {"include": [{"release": f"edk2-{baseline}/radxa-{version}", "version": version}
                        for version in versions]}


def validate_stock_entry(entry: dict, baseline: str, version: str) -> None:
    """A stock alias must select its exact vendor release, never a port or custom tree."""
    expected = f"source/vendor/radxa/{version}/edk2-stable{baseline}"
    if (entry["source_ref"] != expected or entry["render"]["base"]["ref"] != expected
            or entry["unofficial_delta"] or entry["radxa_release"] != version
            or entry["edk2_release"] != f"edk2-stable{baseline}"):
        raise ReconstructionError(f"stock replay must use the exact vendor source: {expected}")


def firmware_matrix(targets: list[str], radxa_releases: list[str],
                    edk2_releases: list[str], boards: list[str],
                    full_option_targets: set[str] | None = None, *,
                    maintained_targets: dict[str, str] | None = None) -> dict:
    """Cover every requested primary tuple; missing inputs must fail visibly."""
    requested = {f"edk2-{edk2}/radxa-{radxa}/unofficial"
                 for edk2 in edk2_releases for radxa in radxa_releases}
    if maintained_targets:
        if full_option_targets is not None:
            full_option_targets = {maintained_targets.get(target, target) for target in full_option_targets}
        requested = {maintained_targets.get(target, target) for target in requested}
    missing = requested - set(targets)
    if missing:
        raise ValueError("missing primary source targets: " + ", ".join(sorted(missing)))
    include = [
        {
            "release": release,
            "board": board,
            "firmware_fixes": fixes,
            "experimental": experimental,
            "key": (f"{release.replace('/', '_')}-{board}-fixes-{str(fixes).lower()}"
                    f"-settings-{str(experimental).lower()}"),
        }
        for release in sorted(requested)
        for board in boards
        for fixes in (False, True)
        for experimental in (False, True)
        if full_option_targets is None or release in full_option_targets or (fixes and experimental)
    ]
    if len(include) > 256:
        raise ValueError("firmware matrix exceeds 256 jobs; shard it without dropping source targets")
    return {"include": include}


def campaign_shard(targets: list[str], policy: dict, supported: list[str], selected: str) -> dict:
    """Build both boards for every Radxa version and exercise every primary boundary option."""
    if selected not in supported:
        raise ValueError(f"unknown EDK2 qualification shard: {selected}")
    primary_edk2, primary_radxa = qualification_releases(policy)
    qualification = policy["firmware_qualification_policy"]
    boundaries = {*primary_edk2, supported[-1]}
    full = {f"edk2-{selected}/radxa-{version}/unofficial" for version in primary_radxa
            if selected in boundaries}
    # The ordinary 1.3.1/202608 name is the frozen former line tip. The
    # versioned checkpoint selector carries the maintained workspace protocol.
    normal = NATIVE_STMM_CHECKPOINT_TARGET.removesuffix("-checkpoint")
    return firmware_matrix(targets, qualification["stock_radxa_releases"], [selected],
                           qualification["boards"], full,
                           maintained_targets={normal: NATIVE_STMM_CHECKPOINT_TARGET})


def primary_matrix(targets: list[str], policy: dict) -> dict:
    """Exercise every primary-board option and the ordinary secondary-board build."""
    edk2, radxa = qualification_releases(policy)
    boards = policy['firmware_qualification_policy']['boards']
    matrix = firmware_matrix(targets, radxa, edk2, boards)
    matrix['include'] = [row for row in matrix['include']
                         if row['board'] == 'O6' or (row['firmware_fixes'] and not row['experimental'])]
    return matrix


def select_build_keys(matrix: dict, value: str) -> dict:
    """Project an explicit requalification request onto the validated shard."""
    keys = json.loads(value)
    if not isinstance(keys, list) or not keys or any(not isinstance(key, str) for key in keys):
        raise ValueError("build keys must be a nonempty JSON array of strings")
    selected = set(keys)
    if len(selected) != len(keys):
        raise ValueError("duplicate firmware build key")
    rows = [row for row in matrix["include"] if row["key"] in selected]
    if len(rows) != len(selected):
        missing = selected - {row["key"] for row in rows}
        raise ValueError("build keys outside this EDK2 shard: " + ", ".join(sorted(missing)))
    return {"include": rows}


def secure_world_cases(repo: Path, policy: dict, requested: str, *,
                       include_control: bool = True, source_services: bool = False) -> list[dict[str, str]]:
    if not requested:
        return []
    releases = json.loads(requested)
    if not isinstance(releases, list) or not releases or any(not isinstance(item, str) for item in releases):
        raise ValueError('secure-world cases must be a nonempty JSON array of source targets')
    edk2, radxa = qualification_releases(policy)
    primary = {f'edk2-{base}/radxa-{version}/unofficial' for base in edk2 for version in radxa}
    boundaries = {f'edk2-{base}/radxa-1.3.1/unofficial' for base in ('202411', '202502')}
    if len(set(releases)) != len(releases) or not set(releases) <= primary | boundaries:
        raise ValueError('secure-world cases must be unique primary or reviewed ABI boundary targets')
    for release in releases:
        _, entry = release_entry(repo, release, require=True)
        if not any(step.get('component', {}).get('path') == 'src/cix-v1.2/tf-a-unofficial'
                   for step in entry['render']['steps']):
            raise ValueError(f'{release} has no maintained secure-world profile')
        validate_inputs(repo, entry)
        if source_services and b'STMM_SERVICES ?= vendor' not in show_file(
            repo, entry['source_ref'], 'src/stmm-integration-v1/selection.mk', check=False
        ):
            raise ValueError(f'{release} has no source-service selection')
    rows = [{'release': release, 'stmm': 'unofficial'} for release in releases]
    if source_services:
        for row in rows:
            row['services'] = 'source'
    control = f'edk2-{edk2[-1]}/radxa-{radxa[-1]}/unofficial'
    if include_control and control in releases:
        rows.append({'release': control, 'stmm': 'vendor'})
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--edk2-release", help="Qualify one EDK2 release on every maintained Radxa version")
    group.add_argument("--stock", action="store_true", help="Enumerate maintained vendor replays")
    group.add_argument("--secure-world-cases", help="Select exact O6 signed qualification sources")
    parser.add_argument("--without-secure-world-control", action="store_true",
                        help="Reuse a verified vendor FD control for a signed-image retry")
    parser.add_argument("--secure-world-source-services", action="store_true",
                        help="Qualify the fully source-built StandaloneMM services")
    parser.add_argument("--build-keys", help="JSON array of existing row keys for a targeted EDK2 shard")
    args = parser.parse_args()
    if args.build_keys is not None and not args.edk2_release:
        parser.error("--build-keys requires --edk2-release")
    if args.secure_world_source_services and not args.secure_world_cases:
        parser.error("--secure-world-source-services requires --secure-world-cases")
    policy = json.loads((ROOT / "config/policies.json").read_text())
    if args.secure_world_cases is not None:
        cases = secure_world_cases(
            ROOT, policy, args.secure_world_cases,
            include_control=not args.without_secure_world_control,
            source_services=args.secure_world_source_services,
        )
        print(json.dumps(cases))
        return
    qualification = policy["firmware_qualification_policy"]
    branches, _ = matrix_release_branches(ROOT)
    targets = [source_target_name(branch) for branch in branches]
    if args.edk2_release:
        supported = campaign_releases(ROOT)
        matrix = campaign_shard(targets, policy, supported, args.edk2_release)
    elif args.stock:
        matrix = stock_matrix(targets, policy)
    else:
        matrix = primary_matrix(targets, policy)
    entries = {name: release_entry(ROOT, name, require=True)[1]
               for name in sorted({row["release"] for row in matrix["include"]})}
    if args.stock:
        for row in matrix["include"]:
            validate_stock_entry(entries[row["release"]], qualification["baseline_edk2_release"], row["version"])
    else:
        for release in sorted({row["release"] for row in matrix["include"]}):
            validate_inputs(ROOT, entries[release])
    if args.build_keys is not None:
        matrix = select_build_keys(matrix, args.build_keys)
    print(json.dumps(matrix))


if __name__ == "__main__":
    main_wrapper(main)
