#!/usr/bin/env python3
"""Shared helpers for the EDK2-CIX firmware source tooling."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from copy import deepcopy
from pathlib import Path
from typing import Any, Iterable


class ReconstructionError(RuntimeError):
    """Raised for expected user-facing workflow failures."""


_REF_MANIFEST_RECORD_CACHE: dict[tuple[str, str], list[dict[str, Any]]] = {}
_RENDERED_REF_RECORD_CACHE: dict[str, dict[str, dict[str, Any]]] = {}
_BASE_TREE_RECORD_CACHE: dict[str, dict[str, dict[str, Any]]] = {}
_REF_VALUE_CACHE: dict[str, dict[str, tuple[str, str]]] = {}
_RESOLVE_REF_CACHE: dict[tuple[str, str], str | None] = {}
_TREE_ID_CACHE: dict[tuple[str, str], str] = {}
_RELEASE_METADATA_REF_CACHE: dict[tuple[str, str, str], str | None] = {}
_UNOFFICIAL_RENDERED_TREE_CACHE: dict[tuple, str] = {}
_GIT_TREE_ENTRIES_CACHE: dict[tuple[str, str], dict[str, tuple[str, str, str]]] = {}
_VERSION_BLOB_CACHE: dict[tuple[str, str], str] = {}
_UNOFFICIAL_CORRECTION_CACHE: dict[str, dict[tuple[str, str], dict[str, str]]] = {}


def clear_metadata_caches() -> None:
    _REF_MANIFEST_RECORD_CACHE.clear()
    _RENDERED_REF_RECORD_CACHE.clear()
    _BASE_TREE_RECORD_CACHE.clear()
    _REF_VALUE_CACHE.clear()
    _RESOLVE_REF_CACHE.clear()
    _TREE_ID_CACHE.clear()
    _RELEASE_METADATA_REF_CACHE.clear()
    _UNOFFICIAL_RENDERED_TREE_CACHE.clear()
    _GIT_TREE_ENTRIES_CACHE.clear()
    _VERSION_BLOB_CACHE.clear()
    _UNOFFICIAL_CORRECTION_CACHE.clear()


def run(cmd: list[str], cwd: Path | str | None = None, check: bool = True, capture: bool = True, env: dict[str, str] | None = None, stdout: int | None = None) -> subprocess.CompletedProcess[str]:
    kwargs: dict[str, Any] = {"text": True}
    if capture:
        kwargs.update({"stdout": subprocess.PIPE, "stderr": subprocess.PIPE})
    elif stdout is not None:
        kwargs["stdout"] = stdout
    result = subprocess.run(cmd, cwd=str(cwd) if cwd else None, env=env, **kwargs)
    if check and result.returncode != 0:
        stderr = (result.stderr or "").strip()
        stdout = (result.stdout or "").strip()
        detail = stderr or stdout or f"exit status {result.returncode}"
        raise ReconstructionError(f"command failed: {' '.join(cmd)}\n{detail}")
    return result


def git(repo: Path, *args: str, check: bool = True, capture: bool = True, env: dict[str, str] | None = None, stdout: int | None = None) -> subprocess.CompletedProcess[str]:
    return run(["git", "-C", str(repo), *args], check=check, capture=capture, env=env, stdout=stdout)


def repo_root(start: Path | str | None = None) -> Path:
    base = Path(start) if start else Path(__file__).resolve().parent
    if base.is_file():
        base = base.parent
    result = run(["git", "-C", str(base), "rev-parse", "--show-toplevel"])
    return Path(result.stdout.strip())


def bootloader1_report_path(repo: Path, worktree: Path, board: str, firmware_target: str) -> Path:
    """Keep host-written evidence outside container-owned firmware outputs."""
    identity = "\0".join((str(worktree.resolve()), board, firmware_target.upper()))
    key = hashlib.sha256(identity.encode()).hexdigest()
    return repo / ".cache/edk2-cix/bootloader1-validation" / key / "bootloader1-validation.json"


def firmware_chain_report_path(repo: Path, worktree: Path, board: str, firmware_target: str) -> Path:
    """Use the same host-owned report identity as BL1 validation."""
    return bootloader1_report_path(repo, worktree, board, firmware_target).with_name("firmware-chain-validation.json")


def load_json(repo: Path, relative: str) -> dict[str, Any]:
    path = repo / relative
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def configured_remote_url(
    repo: Path,
    *,
    remote_key: str = "",
    component: str = "",
    vendor: str = "",
    remote_type: str = "",
) -> str:
    """Return a URL from config/remotes.json by key or by metadata filters."""

    remotes = load_json(repo, "config/remotes.json").get("remotes", {})
    if not isinstance(remotes, dict):
        raise ReconstructionError("config/remotes.json must contain a remotes object")

    if remote_key:
        entry = remotes.get(remote_key)
        if not isinstance(entry, dict) or not entry.get("url"):
            raise ReconstructionError(f"config/remotes.json has no URL for remote {remote_key}")
        return str(entry["url"])

    for record in remotes.values():
        if not isinstance(record, dict):
            continue
        if component and record.get("component") != component:
            continue
        if vendor and record.get("vendor") != vendor:
            continue
        if remote_type and record.get("type") != remote_type:
            continue
        url = record.get("url")
        if url:
            return str(url)

    detail = ", ".join(
        item
        for item in (
            f"component={component}" if component else "",
            f"vendor={vendor}" if vendor else "",
            f"type={remote_type}" if remote_type else "",
        )
        if item
    ) or "requested filters"
    raise ReconstructionError(f"no remote URL recorded in config/remotes.json for {detail}")


def write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, sort_keys=True)
        f.write("\n")


def manifest_record_sort_key(item: dict[str, Any]) -> str:
    if item.get("ref"):
        return str(item["ref"])
    refs = item.get("refs")
    if isinstance(refs, list) and refs:
        return str(refs[0])
    return ""


def manifest_defaults(data: dict[str, Any]) -> dict[str, Any]:
    """Return defaults from a manifest, accepting either an object or objects list."""

    defaults = data.get("defaults", {})
    if isinstance(defaults, list):
        merged: dict[str, Any] = {}
        for item in defaults:
            if isinstance(item, dict):
                merged.update(item)
        return merged
    if isinstance(defaults, dict):
        return dict(defaults)
    return {}


def records_from_manifest(repo: Path, relative: str) -> list[dict[str, Any]]:
    data = load_json(repo, relative)
    defaults = manifest_defaults(data)
    records: list[dict[str, Any]] = []
    if "releases" in data:
        records.extend(records_from_release_manifest(relative, data, defaults))
    for item in data.get("refs", []):
        records.extend(expand_ref_manifest_item(relative, defaults, item))
    derive_manifest_fields(records)
    return records


def expand_ref_manifest_item(relative: str, defaults: dict[str, Any], item: dict[str, Any]) -> list[dict[str, Any]]:
    item_refs = item.get("refs")
    if item_refs is None:
        refs = [item.get("ref")]
    elif isinstance(item_refs, list):
        refs = item_refs
    else:
        raise ReconstructionError(f"{relative}: refs must be an array when present")

    records: list[dict[str, Any]] = []
    for ref in refs:
        if not ref:
            raise ReconstructionError(f"{relative}: manifest record is missing ref")
        record = deepcopy(defaults)
        record.update(deepcopy(item))
        record.pop("refs", None)
        record["ref"] = ref
        templates = defaults.get("component_templates")
        if templates and "components" not in item and record.get("ref"):
            edk2_ref = str(record["ref"]).rsplit("/", 1)[-1]
            record["components"] = [
                {
                    key: str(value).format(edk2_ref=edk2_ref)
                    for key, value in template.items()
                }
                for template in templates
            ]
        record.pop("component_templates", None)
        records.append(record)
    return records


def format_manifest_value(value: Any, context: dict[str, Any]) -> Any:
    if isinstance(value, str):
        return value.format(**context)
    if isinstance(value, list):
        return [format_manifest_value(item, context) for item in value]
    if isinstance(value, dict):
        return {key: format_manifest_value(item, context) for key, item in value.items()}
    return value


def records_from_release_manifest(
    relative: str,
    data: dict[str, Any],
    defaults: dict[str, Any],
) -> list[dict[str, Any]]:
    templates = data.get("component_templates")
    if not isinstance(templates, dict):
        raise ReconstructionError(f"{relative}: releases require component_templates object")

    records: list[dict[str, Any]] = []
    for release in data.get("releases", []):
        if not isinstance(release, dict):
            raise ReconstructionError(f"{relative}: release records must be objects")
        edk2_ref = release.get("edk2_ref")
        components = release.get("components")
        if not isinstance(edk2_ref, str) or not edk2_ref:
            raise ReconstructionError(f"{relative}: release record is missing edk2_ref")
        if not isinstance(components, dict):
            raise ReconstructionError(f"{relative}: release {edk2_ref} is missing components")

        release_context = {
            key: value
            for key, value in release.items()
            if key != "components"
        }
        for component, component_data in components.items():
            if component not in templates:
                raise ReconstructionError(f"{relative}: no component template for {component}")
            if not isinstance(component_data, dict):
                raise ReconstructionError(f"{relative}: component {component} in {edk2_ref} must be an object")
            context = dict(release_context)
            context["component"] = component
            record = deepcopy(defaults)
            record.update(format_manifest_value(templates[component], context))
            record.update(deepcopy(component_data))
            record["component"] = component
            records.append(record)
    return records


def derive_manifest_fields(records: list[dict[str, Any]]) -> None:
    for record in records:
        ref = str(record.get("ref", ""))
        match = RADXA_SOURCE_RE.match(ref)
        if not match:
            continue
        source = match.group("source")
        radxa = match.group("radxa")
        edk2 = match.group("edk2")
        record.setdefault("vendor", "radxa")
        record.setdefault("format", "materialised source tree")
        record.setdefault("radxa_release", radxa)
        record.setdefault("edk2_base", edk2)
        record.setdefault("base_ref", f"{CACHE_BASE_EDK2_PREFIX}{edk2}")
        record.setdefault(
            "type",
            "vendor-source" if source == "vendor" else "ported-vendor-source",
        )

    previous_by_radxa: dict[str, str] = {}
    radxa_records = [
        record
        for record in records
        if RADXA_SOURCE_RE.match(str(record.get("ref", "")))
    ]
    radxa_records.sort(
        key=lambda record: (
            version_key(str(record.get("radxa_release", ""))),
            version_key(str(record.get("edk2_base", ""))),
            str(record.get("ref", "")),
        )
    )
    for record in radxa_records:
        ref = str(record["ref"])
        radxa = str(record["radxa_release"])
        match = RADXA_SOURCE_RE.match(ref)
        if match and match.group("source") == "port" and radxa in previous_by_radxa:
            record.setdefault("ported_from", previous_by_radxa[radxa])
        previous_by_radxa[radxa] = ref


def ref_manifest_records(repo: Path, manifest_name: str) -> list[dict[str, Any]]:
    key = (str(repo.resolve()), manifest_name)
    if key not in _REF_MANIFEST_RECORD_CACHE:
        _REF_MANIFEST_RECORD_CACHE[key] = records_from_manifest(repo, f"config/{manifest_name}")
    return _REF_MANIFEST_RECORD_CACHE[key]


def truthy(value: str | int | bool | None) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def format_duration(seconds: float) -> str:
    if seconds < 1:
        return f"{seconds * 1000:.0f} ms"
    if seconds < 60:
        return f"{seconds:.1f} s"
    minutes, remainder = divmod(seconds, 60)
    return f"{int(minutes)} min {remainder:.1f} s"


RELEASE_STAGE_PREFIXES = ("custom", "vendor", "upstream")
UNBUILDABLE_RADXA_RELEASES = {"0.1.1-1"}
MIN_SUPPORTED_EDK2_RELEASE = "202208"
ARM_REFS_MANIFEST = "refs-arm.json"
CIX_REFS_MANIFEST = "refs-cix.json"
EDK2_REFS_MANIFEST = "refs-edk2.json"
RADXA_REFS_MANIFEST = "refs-radxa.json"
UNOFFICIAL_REFS_MANIFEST = "refs-unofficial.json"
UNOFFICIAL_CORRECTIONS_MANIFEST = "refs-unofficial-corrections.json"
SOURCE_TARGET_CACHE_MANIFEST = "refs-source-target-cache.json"
CACHE_REF_PREFIX = "source/cache/"
CACHE_RELEASE_PREFIX = "source/cache/release/"
CACHE_BASE_EDK2_PREFIX = "source/cache/base/edk2/"
BUILD_INFRA_OVERLAY_PATHS = (
    ".codespellrc",
    ".devcontainer",
    ".envrc",
    ".github",
    ".gitignore",
    "Makefile",
    "README.md",
    "VERSION",
    "book.toml",
    "containers",
    "debian",
    "devenv.local.nix.example",
    "devenv.lock",
    "devenv.nix",
    "devenv.yaml",
    "docs",
    "nix",
    "pkg.conf.template",
    "scripts",
    "src/.gitignore",
    "src/Makefile",
    "src/scripts",
    "src/tools",
    "theme",
    "validation",
)
HISTORICAL_REPLAY_COMPAT_OVERLAY_PATHS = (
    "src/edk2-platforms/Platform/Radxa/Orion/O6/pm_config/csupm_bin_config.c",
    "src/edk2-platforms/Platform/Radxa/Orion/O6N/pm_config/csupm_bin_config.c",
)


def version_key(value: str) -> tuple[Any, ...]:
    """Sort release-like values using numeric components where possible."""

    parts: list[Any] = []
    for token in re.findall(r"\d+|[A-Za-z]+|[^A-Za-z0-9]+", value):
        if token.isdigit():
            parts.append((0, int(token)))
        elif token.isalpha():
            parts.append((1, token.lower()))
        else:
            parts.append((2, token))
    return tuple(parts)


def latest_value(values: Iterable[str], label: str) -> str:
    values = sorted(set(values), key=version_key)
    if not values:
        raise ReconstructionError(f"no {label} releases are available")
    return values[-1]


def source_ref_candidates(ref: str) -> list[str]:
    """Return equivalent local and remote-tracking names for source refs."""

    if ref.startswith("refs/"):
        return [ref]
    if not ref.startswith("source/"):
        return [ref]
    if ref.startswith("source/unofficial/edk2/stable-"):
        return [f"refs/tags/{ref}"]
    return [f"refs/heads/{ref}", ref, f"refs/remotes/origin/{ref}"]


def available_ref_values(repo: Path) -> dict[str, tuple[str, str]]:
    """Return peeled commit/tree IDs for every local ref using one Git query."""

    repo_key = str(repo.resolve())
    if repo_key not in _REF_VALUE_CACHE:
        _REF_VALUE_CACHE[repo_key] = {
            ref: (peeled_oid or oid, peeled_tree or tree)
            for line in git(
                repo,
                "for-each-ref",
                "--format=%(refname)%09%(objectname)%09%(tree)%09%(*objectname)%09%(*tree)",
            ).stdout.splitlines()
            for ref, oid, tree, peeled_oid, peeled_tree in [line.split("\t", 4)]
        }
    return _REF_VALUE_CACHE[repo_key]


def resolve_ref(repo: Path, ref: str, check: bool = True) -> str | None:
    """Resolve a ref, accepting origin/source/** when local source heads are absent."""

    key = (str(repo.resolve()), ref)
    if key in _RESOLVE_REF_CACHE:
        resolved = _RESOLVE_REF_CACHE[key]
        if resolved or not check:
            return resolved
        raise ReconstructionError(f"ref is unavailable locally: {ref}")
    candidates = source_ref_candidates(ref)
    if ref.startswith(("source/", "refs/")):
        available_refs = available_ref_values(repo)
        resolved = next(
            (candidate for candidate in candidates if candidate in available_refs),
            None,
        )
        _RESOLVE_REF_CACHE[key] = resolved
        if resolved or not check:
            return resolved
        raise ReconstructionError(f"ref is unavailable locally: {ref}")
    for candidate in candidates:
        result = git(
            repo,
            "rev-parse",
            "--verify",
            "--quiet",
            f"{candidate}^{{commit}}",
            check=False,
        )
        if result.returncode == 0:
            _RESOLVE_REF_CACHE[key] = candidate
            return candidate
    _RESOLVE_REF_CACHE[key] = None
    if check:
        raise ReconstructionError(f"ref is unavailable locally: {ref}")
    return None


def for_each_ref(repo: Path, namespace: str) -> list[str]:
    refs: set[str] = set()
    prefixes = [
        ("refs/heads/", f"refs/heads/{namespace}"),
        ("refs/remotes/origin/", f"refs/remotes/origin/{namespace}"),
    ]
    for strip_prefix, query in prefixes:
        result = git(repo, "for-each-ref", "--format=%(refname)", query, check=False)
        if result.returncode != 0:
            continue
        for line in result.stdout.splitlines():
            if line.startswith(strip_prefix):
                refs.add(line[len(strip_prefix) :])
    return sorted(refs, key=version_key)


def release_to_branch(release: str) -> str:
    if release.startswith("refs/heads/"):
        release = release[len("refs/heads/") :]
    if release.startswith(CACHE_RELEASE_PREFIX):
        return release
    first, _, _rest = release.partition("/")
    if first in RELEASE_STAGE_PREFIXES:
        return f"{CACHE_RELEASE_PREFIX}{release}"
    if "/unofficial" in release:
        return f"{CACHE_RELEASE_PREFIX}custom/{release}"
    if "/cix-" in release:
        return f"{CACHE_RELEASE_PREFIX}vendor/{release}"
    return f"{CACHE_RELEASE_PREFIX}{release}"


def branch_to_ref(branch: str) -> str:
    return branch if branch.startswith("refs/") else f"refs/heads/{branch}"


def short_release(branch: str) -> str:
    return branch[len(CACHE_RELEASE_PREFIX) :] if branch.startswith(CACHE_RELEASE_PREFIX) else branch


def source_target_name(branch: str) -> str:
    """Return the user-facing source-target name for a generated release cache branch."""

    short = short_release(branch)
    first, sep, rest = short.partition("/")
    if sep and first in RELEASE_STAGE_PREFIXES:
        return rest
    return short


def release_entry_required_refs(entry: dict[str, Any]) -> set[str]:
    """Return persistent source refs needed to render a release entry."""

    refs: set[str] = set()
    render = entry.get("render", {})
    base = render.get("base", {})
    base_ref = base.get("ref")
    if (
        base_ref
        and not base_ref.startswith(CACHE_RELEASE_PREFIX)
        and not base_ref.startswith(CACHE_BASE_EDK2_PREFIX)
    ):
        refs.add(base_ref)
    for step in render.get("steps", []):
        if step.get("delta"):
            refs.add(step["delta"])
        component = step.get("component", {})
        if component.get("ref"):
            refs.add(component["ref"])
        feature = step.get("stmm_integration", {})
        if feature.get("ref"):
            refs.add(feature["ref"])
        overlay = step.get("overlay_paths", {})
        if overlay.get("ref"):
            refs.add(overlay["ref"])
        release_metadata = step.get("release_metadata", {})
        if release_metadata.get("ref"):
            refs.add(release_metadata["ref"])
    source_ref = entry.get("source_ref")
    if source_ref and source_ref.startswith("source/unofficial/"):
        refs.add(source_ref)
    return refs


def entry_can_use_source_ref_directly(entry: dict[str, Any]) -> bool:
    """Return true when source_ref already represents the complete source target."""

    render = entry.get("render", {})
    return not any(
        render.get(key)
        for key in ("steps", "deltas", "component_replacements")
    )


def build_infra_overlay_step(edk2_ref: str) -> dict[str, Any]:
    """Overlay replay build support without taking firmware source changes."""

    return {
        "overlay_paths": {
            "ref": f"source/unofficial/{edk2_ref}",
            "paths": list(BUILD_INFRA_OVERLAY_PATHS + HISTORICAL_REPLAY_COMPAT_OVERLAY_PATHS),
            "missing": "ignore",
        }
    }


def vendor_build_compat_step() -> dict[str, Any]:
    """Relax custom-only build prerequisites for vendor-code render targets."""

    return {
        "make_optional_prereqs": {
            "path": "src/Makefile",
            "variable": "PATCHED_EDK2_SOURCE_INPUTS",
        }
    }


def vendor_dependency_compat_step() -> dict[str, Any]:
    """Keep vendor-code buildboxes compatible with historical build scripts."""

    return {
        "vendor_dependency_compat": {
            "path": "scripts/ensure_build_deps.sh",
            "after": "python3",
            "package": "python-is-python3",
        }
    }


def vendor_asl_compat_step() -> dict[str, Any]:
    """Keep historical vendor ASL sources buildable with modern IASL."""

    return {
        "vendor_asl_compat": {
            "path": "src/Makefile",
            "messages": ["6084", "6161", "6033", "6049", "6050"],
        }
    }


EDK2_BASE_REF_RE = re.compile(
    r"^source/base/edk2/edk2-stable(?P<release>\d{6}(?:\.\d+)?)$"
)


def matrix_release_values(repo: Path) -> list[str]:
    """Return supported EDK2 releases from available base refs."""

    values: set[str] = set()
    for ref in for_each_ref(repo, "source/base/edk2"):
        match = EDK2_BASE_REF_RE.match(ref)
        if not match:
            continue
        release = match.group("release")
        if version_key(release) >= version_key(MIN_SUPPORTED_EDK2_RELEASE):
            values.add(release)
    if values:
        return sorted(values, key=version_key)

    raise ReconstructionError(
        "no supported EDK2 base refs are available; expected "
        "source/base/edk2/edk2-stable* refs from 202208 onward"
    )


def edk2_ref_for_release(release: str) -> str:
    return f"edk2-stable{release}"


def release_for_edk2_ref(edk2_ref: str) -> str:
    return edk2_ref.removeprefix("edk2-stable")


def expand_matrix_template(template: str, release: str) -> str:
    return template.format(release=release, edk2_ref=edk2_ref_for_release(release))


def matrix_source_target_releases(source_target: dict[str, Any], all_releases: list[str]) -> list[str]:
    releases = source_target.get("releases")
    if releases == "all":
        return all_releases
    if isinstance(releases, list):
        return releases
    if "release" in source_target:
        return [source_target["release"]]
    raise ReconstructionError(f"source target has no release selection: {source_target.get('name', '<unnamed>')}")


RADXA_SOURCE_RE = re.compile(r"^source/(?P<source>vendor|port)/radxa/(?P<radxa>[^/]+)/(?P<edk2>edk2-stable[^/]+)$")
CIX_VENDOR_RE = re.compile(r"^source/vendor/cix/(?P<release>[^/]+)/(?P<component>[^/]+)$")
CIX_PORT_RE = re.compile(
    r"^source/port/cix/(?P<release>[^/]+)/(?P<component>[^/]+)/(?P<arm_base>[^/]+)$"
)
UNOFFICIAL_RELEASE_RE = re.compile(r"^source/unofficial/(?P<edk2>edk2-stable[^/]+)$")
UNOFFICIAL_RELEASE_TAG_RE = re.compile(r"^source/unofficial/edk2/stable-(?P<release>\d{6}(?:\.\d+)?)$")
UNOFFICIAL_CHECKPOINT_RE = re.compile(
    r"^source/unofficial/(?P<radxa>\d+\.\d+\.\d+)/(?P<edk2>edk2-stable[^/]+)$"
)
UNOFFICIAL_CORRECTION_RE = re.compile(
    r"^source/unofficial/corrections/(?P<radxa>[^/]+)/"
    r"(?P<edk2>edk2-stable[^/]+)/(?P<name>[A-Za-z0-9][A-Za-z0-9.-]*)$"
)
GIT_OBJECT_ID_RE = re.compile(r"^[0-9a-f]{40}$")
UNOFFICIAL_LINE_CURRENT_RE = re.compile(
    r"^source/unofficial/(?P<line>\d+\.\d+)/current$"
)
UNOFFICIAL_LINE_HISTORY_RE = re.compile(
    r"^source/unofficial/history/(?P<radxa>[^/]+)/(?P<edk2>edk2-stable[^/]+)$"
)


def radxa_source_namespaces() -> tuple[str, ...]:
    return ("source/vendor/radxa", "source/port/radxa")


def radxa_source_ref(repo: Path, radxa: str, edk2_ref: str) -> str:
    """Return the canonical Radxa source ref for a selected EDK2 base."""

    candidates = [
        f"source/vendor/radxa/{radxa}/{edk2_ref}",
        f"source/port/radxa/{radxa}/{edk2_ref}",
    ]
    for ref in candidates:
        if ref_exists(repo, ref):
            return ref
    raise ReconstructionError(
        f"no Radxa source ref recorded for Radxa {radxa} on {edk2_ref}; "
        f"expected one of: {', '.join(candidates)}"
    )


def radxa_source_refs(repo: Path) -> list[str]:
    refs: list[str] = []
    for namespace in radxa_source_namespaces():
        refs.extend(ref for ref in for_each_ref(repo, namespace) if RADXA_SOURCE_RE.match(ref))
    return sorted(refs, key=version_key)


def radxa_releases_by_edk2(repo: Path, supported_edk2_refs: Iterable[str] | None = None) -> dict[str, list[str]]:
    supported = set(supported_edk2_refs or [])
    releases: dict[str, set[str]] = {}
    for ref in radxa_source_refs(repo):
        match = RADXA_SOURCE_RE.match(ref)
        if not match:
            continue
        radxa = match.group("radxa")
        edk2 = match.group("edk2")
        if radxa in UNBUILDABLE_RADXA_RELEASES:
            continue
        if supported and edk2 not in supported:
            continue
        releases.setdefault(edk2, set()).add(radxa)
    return {edk2: sorted(values, key=version_key) for edk2, values in sorted(releases.items(), key=lambda item: version_key(item[0]))}


def available_radxa_releases(repo: Path, supported_edk2_refs: Iterable[str] | None = None) -> list[str]:
    releases: set[str] = set()
    for values in radxa_releases_by_edk2(repo, supported_edk2_refs).values():
        releases.update(values)
    return sorted(releases, key=version_key)


def cix_release_components(repo: Path) -> dict[str, set[str]]:
    releases: dict[str, set[str]] = {}
    for ref in for_each_ref(repo, "source/vendor/cix"):
        match = CIX_VENDOR_RE.match(ref)
        if not match:
            continue
        releases.setdefault(match.group("release"), set()).add(match.group("component"))
    return releases


def available_cix_releases(repo: Path) -> list[str]:
    releases = [
        release
        for release, components in cix_release_components(repo).items()
        if {"tf-a", "op-tee"}.issubset(components)
    ]
    return sorted(releases, key=version_key)


def unofficial_firmware_refs(repo: Path) -> list[str]:
    """Enumerate firmware checkpoints and line tips, excluding component trees.

    Component refs share the Unofficial namespace for retention/publication but
    do not contain the firmware Makefile, overlays or board packaging inputs.
    Keep generic for_each_ref callers able to see every required source ref.
    """
    patterns = (UNOFFICIAL_RELEASE_RE, UNOFFICIAL_CHECKPOINT_RE,
                UNOFFICIAL_LINE_CURRENT_RE, UNOFFICIAL_LINE_HISTORY_RE, UNOFFICIAL_CORRECTION_RE)
    return [ref for ref in for_each_ref(repo, "source/unofficial")
            if any(pattern.fullmatch(ref) for pattern in patterns)]


def unofficial_release_branches(repo: Path) -> list[str]:
    refs: list[str] = []
    for ref in for_each_ref(repo, "source/unofficial"):
        if UNOFFICIAL_RELEASE_RE.match(ref):
            refs.append(ref)
    return sorted(refs, key=version_key)


def unofficial_release_edk2_refs(repo: Path) -> set[str]:
    refs: set[str] = set()
    for ref in unofficial_release_branches(repo):
        match = UNOFFICIAL_RELEASE_RE.match(ref)
        if match:
            refs.add(match.group("edk2"))
    return refs


def unofficial_checkpoint_refs(repo: Path) -> list[str]:
    refs = [
        ref
        for ref in for_each_ref(repo, "source/unofficial")
        if UNOFFICIAL_CHECKPOINT_RE.match(ref)
    ]
    return sorted(refs, key=version_key)


def unofficial_checkpoints_by_edk2(repo: Path) -> dict[str, dict[str, str]]:
    checkpoints: dict[str, dict[str, str]] = {}
    for ref in unofficial_checkpoint_refs(repo):
        match = UNOFFICIAL_CHECKPOINT_RE.match(ref)
        if not match:
            continue
        checkpoints.setdefault(match.group("edk2"), {})[match.group("radxa")] = ref
    return checkpoints


def unofficial_correction_refs(repo: Path) -> dict[tuple[str, str], dict[str, str]]:
    """Validate retained corrections and return only explicitly selected refs."""

    key = str(repo.resolve())
    if key in _UNOFFICIAL_CORRECTION_CACHE:
        return _UNOFFICIAL_CORRECTION_CACHE[key]

    path = repo / "config" / UNOFFICIAL_CORRECTIONS_MANIFEST
    records = ref_manifest_records(repo, UNOFFICIAL_CORRECTIONS_MANIFEST) if path.exists() else []
    data = load_json(repo, f"config/{UNOFFICIAL_CORRECTIONS_MANIFEST}") if path.exists() else {}
    selected = data.get("selected_refs", [])
    if not isinstance(selected, list) or any(not isinstance(ref, str) for ref in selected):
        raise ReconstructionError(f"{UNOFFICIAL_CORRECTIONS_MANIFEST}: selected_refs must be a list of refs")
    if len(set(selected)) != len(selected):
        raise ReconstructionError(f"{UNOFFICIAL_CORRECTIONS_MANIFEST}: duplicate selected correction")
    selected_refs = set(selected)
    values = available_ref_values(repo)
    recorded: dict[tuple[str, str], dict[str, str]] = {}
    recorded_refs: set[str] = set()

    for record in records:
        ref = record.get("ref")
        match = UNOFFICIAL_CORRECTION_RE.fullmatch(ref) if isinstance(ref, str) else None
        if not match:
            raise ReconstructionError(f"{UNOFFICIAL_CORRECTIONS_MANIFEST}: invalid correction ref: {ref!r}")
        tuple_key = (match.group("radxa"), match.group("edk2"))
        if ref in recorded_refs:
            raise ReconstructionError(f"{UNOFFICIAL_CORRECTIONS_MANIFEST}: duplicate correction ref: {ref}")
        recorded_refs.add(ref)
        if (
            record.get("type") != "unofficial-source-correction"
            or record.get("immutable") is not True
            or record.get("radxa_release") != tuple_key[0]
            or record.get("edk2_base") != tuple_key[1]
        ):
            raise ReconstructionError(f"{ref}: correction metadata does not match its Radxa/EDK2 tuple")
        checkpoint_ref = f"source/unofficial/{tuple_key[0]}/{tuple_key[1]}"
        line = ".".join(tuple_key[0].split(".")[:2])
        current_ref = f"source/unofficial/{line}/current"
        preimage_ref = record.get("corrects_ref")
        if preimage_ref not in (checkpoint_ref, current_ref):
            raise ReconstructionError(
                f"{ref}: corrects_ref must name {checkpoint_ref} or {current_ref}"
            )
        if ref in selected_refs and preimage_ref in recorded.get(tuple_key, {}):
            raise ReconstructionError(
                f"{UNOFFICIAL_CORRECTIONS_MANIFEST}: ambiguous correction for "
                f"{tuple_key} from {preimage_ref}"
            )
        for field in ("corrects_object_id", "corrects_tree_id", "object_id", "tree_id"):
            if not isinstance(record.get(field), str) or not GIT_OBJECT_ID_RE.fullmatch(record[field]):
                raise ReconstructionError(f"{ref}: missing or invalid {field}")

        def matching_value(source: str) -> tuple[str, str]:
            resolved = resolve_ref(repo, source, check=False)
            if resolved is None:
                raise ReconstructionError(f"{ref}: required source ref is unavailable: {source}")
            return values[resolved]

        if not ref_exists(repo, preimage_ref):
            raise ReconstructionError(f"{ref}: required source ref is unavailable: {preimage_ref}")
        preimage_oid = record["corrects_object_id"]
        original = git(repo, "cat-file", "-t", preimage_oid, check=False)
        if original.returncode != 0 or original.stdout.strip() != "commit":
            raise ReconstructionError(f"{ref}: corrects_object_id is not an available commit")
        if tree_id(repo, preimage_oid) != record["corrects_tree_id"]:
            raise ReconstructionError(f"{ref}: corrects_tree_id differs from the recorded original commit")
        if ref in selected_refs:
            current_oid, _current_tree = matching_value(preimage_ref)
            if current_oid != preimage_oid:
                raise ReconstructionError(f"{ref}: corrects_object_id differs from {preimage_ref}")
            if preimage_ref == current_ref:
                policy = unofficial_source_policy(repo)
                _default_line, lines = unofficial_line_policies(policy)
                active = lines.get(line, {})
                active_edk2 = _policy_string(active, "current_edk2_release")
                if active_edk2.startswith("edk2-stable"):
                    active_edk2 = release_for_edk2_ref(active_edk2)
                if (
                    _policy_string(active, "current_ref") != current_ref
                    or _policy_string(active, "current_radxa_release") != tuple_key[0]
                    or active_edk2 != release_for_edk2_ref(tuple_key[1])
                ):
                    raise ReconstructionError(f"{ref}: selected current correction differs from the active tuple")
        actual_oid, actual_tree = matching_value(ref)
        if (actual_oid, actual_tree) != (record["object_id"], record["tree_id"]):
            raise ReconstructionError(f"{ref}: correction object or tree differs from the manifest")
        ancestry = git(repo, "merge-base", "--is-ancestor", preimage_oid, actual_oid, check=False)
        if ancestry.returncode != 0:
            raise ReconstructionError(f"{ref}: correction is not a descendant of {preimage_ref}")
        if ref in selected_refs:
            recorded.setdefault(tuple_key, {})[preimage_ref] = ref

    unknown_selections = selected_refs - recorded_refs
    if unknown_selections:
        raise ReconstructionError(
            f"{UNOFFICIAL_CORRECTIONS_MANIFEST}: selected correction is not recorded: "
            + ", ".join(sorted(unknown_selections))
        )
    prefix = "source/unofficial/corrections/"
    actual_refs = {
        name.removeprefix("refs/heads/").removeprefix("refs/remotes/origin/")
        for name in values
        if name.startswith((f"refs/heads/{prefix}", f"refs/remotes/origin/{prefix}"))
    }
    unrecorded = actual_refs - recorded_refs
    if unrecorded:
        raise ReconstructionError(
            f"{UNOFFICIAL_CORRECTIONS_MANIFEST}: unrecorded correction refs: "
            + ", ".join(sorted(unrecorded))
        )
    _UNOFFICIAL_CORRECTION_CACHE[key] = recorded
    return recorded


def unofficial_correction_ref(
    repo: Path, radxa: str, edk2_ref: str, corrects_ref: str | None = None,
) -> str | None:
    """Return a verified correction for the exact tuple and preimage ref."""

    source = corrects_ref or f"source/unofficial/{radxa}/{edk2_ref}"
    return unofficial_correction_refs(repo).get((radxa, edk2_ref), {}).get(source)


def unofficial_source_ref(repo: Path, radxa: str, edk2_ref: str) -> str:
    """Return the exact unofficial checkpoint for a source-target tuple."""

    correction = unofficial_correction_ref(repo, radxa, edk2_ref)
    if correction:
        return correction
    checkpoint = f"source/unofficial/{radxa}/{edk2_ref}"
    if ref_exists(repo, checkpoint):
        return checkpoint
    legacy = f"source/unofficial/{edk2_ref}"
    if ref_exists(repo, legacy) and edk2_ref not in unofficial_checkpoints_by_edk2(repo):
        return legacy
    raise ReconstructionError(
        f"no unofficial source checkpoint recorded for Radxa {radxa} on {edk2_ref}; "
        f"expected {checkpoint}"
    )


def active_unofficial_source_ref(repo: Path, radxa: str, edk2_ref: str) -> str | None:
    """Return a line tip when policy selects this exact Radxa/EDK2 tuple."""

    policy = unofficial_source_policy(repo)
    if not isinstance(policy.get("lines"), dict):
        return None
    _default_line, lines = unofficial_line_policies(policy)
    wanted_release = release_for_edk2_ref(edk2_ref)
    for record in lines.values():
        configured_edk2 = _policy_string(record, "current_edk2_release")
        if configured_edk2.startswith("edk2-stable"):
            configured_edk2 = release_for_edk2_ref(configured_edk2)
        if (
            _policy_string(record, "current_radxa_release") == radxa
            and configured_edk2 == wanted_release
        ):
            ref = _policy_string(record, "current_ref")
            if ref:
                correction = unofficial_correction_ref(repo, radxa, edk2_ref, ref)
                if correction:
                    return correction
                if ref_exists(repo, ref):
                    return ref
    return None


def historical_unofficial_line_ref(repo: Path, radxa: str, edk2_ref: str) -> str | None:
    """Use a recorded former line tip for the release it originally selected."""
    if not (repo / "config" / UNOFFICIAL_REFS_MANIFEST).exists():
        return None
    ref = f"source/unofficial/history/{radxa}/{edk2_ref}"
    records = ref_manifest_records(repo, UNOFFICIAL_REFS_MANIFEST)
    record = next((record for record in records if record.get("ref") == ref), None)
    if record is None:
        return None
    if (
        record.get("type") != "unofficial-historical-line"
        or record.get("immutable") is not True
        or rev_parse(repo, ref) != record.get("object_id")
        or tree_id(repo, ref) != record.get("tree_id")
    ):
        raise ReconstructionError(f"historical Unofficial line pin does not match {ref}")
    return ref


def selected_unofficial_current_ref(repo: Path) -> str:
    """Return the configured default mutable Unofficial line ref."""

    policy = unofficial_source_policy(repo)
    line, selected = selected_unofficial_line_policy(policy)
    ref = _policy_string(selected, "current_ref")
    if not line or not ref:
        raise ReconstructionError(
            "config/policies.json does not select a mutable "
            "source/unofficial/<line>/current ref"
        )
    return ref


def unofficial_release_tag_for_branch(branch: str) -> str:
    match = UNOFFICIAL_RELEASE_RE.match(branch)
    if not match:
        raise ReconstructionError(f"not an unofficial release branch: {branch}")
    release = release_for_edk2_ref(match.group("edk2"))
    return f"source/unofficial/edk2/stable-{release}"


def unofficial_release_branch_for_tag(tag: str) -> str:
    match = UNOFFICIAL_RELEASE_TAG_RE.match(tag)
    if not match:
        raise ReconstructionError(f"not an unofficial release tag: {tag}")
    return f"source/unofficial/{edk2_ref_for_release(match.group('release'))}"


# The release-native O6 profile has one reviewed checkpoint. Give it its
# own render/cache identity so the normal release still selects the live line.
NATIVE_STMM_CHECKPOINT_REF = "source/unofficial/1.3.1/edk2-stable202608"
NATIVE_STMM_CHECKPOINT_TARGET = "edk2-202608/radxa-1.3.1/unofficial-checkpoint"


def matrix_release_branches(repo: Path) -> tuple[set[str], dict[str, str]]:
    all_releases = matrix_release_values(repo)
    supported_edk2 = {edk2_ref_for_release(release) for release in all_releases}
    radxa_by_edk2 = radxa_releases_by_edk2(repo, supported_edk2)
    custom_radxa_releases = available_radxa_releases(repo, supported_edk2)
    cix_releases = available_cix_releases(repo)
    unofficial_edk2 = unofficial_release_edk2_refs(repo)
    unofficial_checkpoints = unofficial_checkpoints_by_edk2(repo)
    branches: set[str] = set()
    aliases: dict[str, str] = {}

    for release in all_releases:
        edk2_ref = edk2_ref_for_release(release)
        for radxa in radxa_by_edk2.get(edk2_ref, []):
            upstream = f"{CACHE_RELEASE_PREFIX}upstream/edk2-{release}/radxa-{radxa}"
            branches.add(upstream)

            for cix in cix_releases:
                vendor = f"{CACHE_RELEASE_PREFIX}vendor/edk2-{release}/cix-{cix}/radxa-{radxa}"
                branches.add(vendor)
        checkpoint_radxa = sorted(unofficial_checkpoints.get(edk2_ref, {}), key=version_key)
        if checkpoint_radxa or edk2_ref in unofficial_edk2:
            selected_radxa = checkpoint_radxa or custom_radxa_releases
            for radxa in selected_radxa:
                unofficial = f"{CACHE_RELEASE_PREFIX}custom/edk2-{release}/radxa-{radxa}/unofficial"
                alias = f"{unofficial}-{radxa}"
                branches.update({unofficial, alias})
                aliases[alias] = unofficial

                for cix in cix_releases:
                    unofficial = f"{CACHE_RELEASE_PREFIX}custom/edk2-{release}/cix-{cix}/radxa-{radxa}/unofficial"
                    alias = f"{unofficial}-{radxa}"
                    branches.update({unofficial, alias})
                    aliases[alias] = unofficial

    if "1.3.1" in unofficial_checkpoints.get("edk2-stable202608", {}):
        branches.add(release_to_branch(NATIVE_STMM_CHECKPOINT_TARGET))
    return branches, aliases


def source_target_ref_records(repo: Path) -> dict[str, dict[str, Any]]:
    cache_key = str(repo.resolve())
    if cache_key in _RENDERED_REF_RECORD_CACHE:
        return _RENDERED_REF_RECORD_CACHE[cache_key]
    path = repo / "config" / SOURCE_TARGET_CACHE_MANIFEST
    if not path.exists():
        return {}
    records = ref_manifest_records(repo, SOURCE_TARGET_CACHE_MANIFEST)
    by_ref = {record["ref"]: record for record in records if record.get("ref")}
    for ref, record in list(by_ref.items()):
        try:
            parts = release_branch_parts(ref)
        except ReconstructionError:
            continue
        if parts.get("stage") != "custom" or parts.get("unofficial") != "unofficial":
            continue
        edk2_ref = edk2_ref_for_release(parts["release"])
        source_ref = active_unofficial_source_ref(repo, parts["radxa"], edk2_ref)
        if not source_ref:
            continue
        record["tree_id"] = unofficial_rendered_tree(
            repo, source_ref, release_metadata_ref(repo, parts["radxa"], edk2_ref), parts["radxa"]
        )
        record["derived_from"] = source_ref
    for ref, record in list(by_ref.items()):
        try:
            parts = release_branch_parts(ref)
        except ReconstructionError:
            continue
        if parts.get("unofficial") != "unofficial":
            continue
        alias = f"{ref}-{parts['radxa']}"
        if alias in by_ref:
            continue
        alias_record = deepcopy(record)
        alias_record["ref"] = alias
        alias_record["alias_of"] = ref
        by_ref[alias] = alias_record
    _RENDERED_REF_RECORD_CACHE[cache_key] = by_ref
    return by_ref


def base_tree_records(repo: Path) -> dict[str, dict[str, Any]]:
    cache_key = str(repo.resolve())
    if cache_key in _BASE_TREE_RECORD_CACHE:
        return _BASE_TREE_RECORD_CACHE[cache_key]
    records: dict[str, dict[str, Any]] = {}
    grouped: dict[str, dict[str, str]] = {}
    paths = {
        "edk2": "src/edk2",
        "edk2-platforms": "src/edk2-platforms",
        "edk2-non-osi": "src/edk2-non-osi",
    }
    for record in ref_manifest_records(repo, EDK2_REFS_MANIFEST):
        component = record.get("component")
        ref = record.get("ref")
        if component not in paths or not isinstance(ref, str):
            continue
        edk2_ref = ref.rsplit("/", 1)[-1]
        grouped.setdefault(edk2_ref, {})[component] = ref

    for edk2_ref, components_by_name in sorted(grouped.items(), key=lambda item: version_key(item[0])):
        if set(paths) - set(components_by_name):
            continue
        components = [
            {"path": path, "ref": components_by_name[component]}
            for component, path in paths.items()
        ]
        ref = f"{CACHE_BASE_EDK2_PREFIX}{edk2_ref}"
        records[ref] = {
            "ref": ref,
            "component": "rendered-edk2-base",
            "components": components,
            "immutable": True,
            "tree_id": component_skeleton_tree(repo, components),
            "type": "component-skeleton",
        }
    _BASE_TREE_RECORD_CACHE[cache_key] = records
    return records


RELEASE_BRANCH_RE = re.compile(
    rf"^{re.escape(CACHE_RELEASE_PREFIX)}"
    r"(?P<stage>upstream|vendor|custom)/"
    r"edk2-(?P<release>\d{6}(?:\.\d+)?)/"
    r"(?:(?:cix-(?P<cix>[^/]+)/)?)"
    r"radxa-(?P<radxa>[^/]+)"
    r"(?:/(?P<unofficial>unofficial(?:-[^/]+)?))?"
    r"$"
)


def release_branch_parts(branch: str) -> dict[str, str]:
    match = RELEASE_BRANCH_RE.match(branch)
    if not match:
        raise ReconstructionError(f"cannot derive render plan from unsupported source-target branch name: {branch}")
    parts = {k: v for k, v in match.groupdict().items() if v}
    stage = parts["stage"]
    if stage == "upstream" and (parts.get("cix") or parts.get("unofficial")):
        raise ReconstructionError(f"invalid upstream source-target branch: {branch}")
    if stage == "vendor" and (not parts.get("cix") or parts.get("unofficial")):
        raise ReconstructionError(f"invalid vendor source-target branch: {branch}")
    if stage == "custom" and not parts.get("unofficial"):
        raise ReconstructionError(f"invalid custom source-target branch: {branch}")
    return parts


def rendered_tree_for(repo: Path, branch: str) -> str | None:
    records = source_target_ref_records(repo)
    if branch in records:
        return records[branch].get("tree_id")
    try:
        parts = release_branch_parts(branch)
    except ReconstructionError:
        return None
    target = alias_target_for(branch, parts)
    if target:
        return records.get(target, {}).get("tree_id")
    return None


def alias_target_for(branch: str, parts: dict[str, str]) -> str | None:
    unofficial = parts.get("unofficial")
    if not unofficial or unofficial in {"unofficial", "unofficial-checkpoint"}:
        return None
    release = parts["release"]
    radxa = parts["radxa"]
    cix = parts.get("cix")
    if cix:
        return f"{CACHE_RELEASE_PREFIX}custom/edk2-{release}/cix-{cix}/radxa-{radxa}/unofficial"
    return f"{CACHE_RELEASE_PREFIX}custom/edk2-{release}/radxa-{radxa}/unofficial"


def git_tree_entries(repo: Path, tree: str) -> dict[str, tuple[str, str, str]]:
    """Read one tree level; callers can change the returned copy safely."""

    key = (str(repo.resolve()), tree)
    if key not in _GIT_TREE_ENTRIES_CACHE:
        result = {}
        for item in git(repo, "ls-tree", "-z", tree).stdout.split("\0"):
            if item:
                info, name = item.split("\t", 1)
                mode, kind, oid = info.split()
                result[name] = (mode, kind, oid)
        _GIT_TREE_ENTRIES_CACHE[key] = result
    return dict(_GIT_TREE_ENTRIES_CACHE[key])


def release_metadata_ref(repo: Path, radxa: str, edk2_ref: str) -> str | None:
    """Select the Radxa metadata source used by every custom target spelling."""

    key = (str(repo.resolve()), radxa, edk2_ref)
    if key not in _RELEASE_METADATA_REF_CACHE:
        def candidates() -> Iterable[str]:
            yield f"source/vendor/radxa/{radxa}/edk2-stable202208"
            yield f"source/vendor/radxa/{radxa}/{edk2_ref}"
            yield f"source/port/radxa/{radxa}/{edk2_ref}"
            yield from (ref for ref in radxa_source_refs(repo) if f"/radxa/{radxa}/" in ref)

        selected = None
        for candidate in candidates():
            if not ref_exists(repo, candidate):
                continue
            root = git_tree_entries(repo, tree_id(repo, candidate))
            debian = root.get("debian")
            if debian and debian[1] == "tree" and "changelog" in git_tree_entries(repo, debian[2]):
                selected = candidate
                break
        _RELEASE_METADATA_REF_CACHE[key] = selected
    return _RELEASE_METADATA_REF_CACHE[key]


def unofficial_component_steps(repo: Path, source_ref: str | None = None) -> list[dict[str, Any]]:
    """Select independently maintained component trees for custom targets."""
    from stmm_integration import selected, FEATURE_REF, native_rules, secure_world_profile
    feature = bool(source_ref and selected(repo, source_ref))
    recipe = show_file(repo, source_ref, "src/Makefile", check=False) if source_ref else b""
    standalone = b"ORION_TFA_SOURCE :=" in recipe
    legacy = bool(source_ref and not feature and b"tee-unofficial" not in recipe)
    if legacy and not standalone:
        return []
    records = [row for row in ref_manifest_records(repo, "refs-cix.json")
               if row.get("type") == "unofficial-component" and row.get("ref") != FEATURE_REF
               and not row.get("build_only")]
    profile = secure_world_profile(repo, source_ref, records) if source_ref else []
    if profile:
        return [{"component": {"path": row["render_path"], "ref": row["ref"]}} for row in profile]
    # Keep the independent path distinct from older bundled CIX profiles.
    extra = []
    if standalone:
        tfa = [r for r in records if r.get("component") == "tf-a" and r.get("secure_world_profile") == "202611"]
        if len(tfa) != 1:
            raise ReconstructionError("missing or ambiguous maintained TF-A component")
        extra = [{"component": {"path": "src/cix-v1.2/tf-a-only", "ref": tfa[0]["ref"]}}]
    if legacy:
        return extra
    return extra + [
        {"component": {"path": record["render_path"], "ref": record["ref"]}}
        for record in records
        if not record.get("secure_world_profile")
        and (record.get("component") != "standalone-mm" or feature or not source_ref or native_rules(repo, source_ref) or
             b"stmm-unofficial" in show_file(repo, source_ref, "src/Makefile", check=False))
    ] + ([{"stmm_integration": {"ref": FEATURE_REF}}] if feature else [])


def unofficial_rendered_tree(repo: Path, source_ref: str, metadata_ref: str | None, release: str) -> str:
    """Derive the final tree of a materialised Unofficial checkpoint.

    Release metadata is an intentional content change, so the source tree is
    not generally the expected rendered tree. Rebuild only the affected Git
    tree hashes, without writing objects, checking out the firmware, or
    touching the caller's index or refs. Explicit historical cache manifests
    remain independent checks.
    """

    source_tree = tree_id(repo, source_ref)
    components = [step["component"] for step in unofficial_component_steps(repo, source_ref) if "component" in step]
    from stmm_integration import selected, feature_files, FEATURE_REF
    feature = selected(repo, source_ref)
    feature_tree = tree_id(repo, FEATURE_REF) if feature else None
    component_trees = tuple((item["path"], tree_id(repo, item["ref"])) for item in components)
    if metadata_ref is None and not components and not feature:
        return source_tree
    metadata_tree = tree_id(repo, metadata_ref) if metadata_ref else None
    key = (str(repo.resolve()), source_tree, metadata_tree, release, component_trees, feature_tree)
    if key in _UNOFFICIAL_RENDERED_TREE_CACHE:
        return _UNOFFICIAL_RENDERED_TREE_CACHE[key]

    generated_trees: dict[str, dict] = {}

    def hash_tree(items: dict[str, tuple[str, str, str]]) -> str:
        # Git sorts directory names with a trailing slash and encodes tree
        # entries as mode/name/NUL followed by the raw object ID bytes.
        ordered = sorted(items.items(), key=lambda item: (item[0] + ("/" if item[1][1] == "tree" else "")).encode())
        data = b"".join(
            f"{mode.lstrip('0')} {name}\0".encode() + bytes.fromhex(oid)
            for name, (mode, _kind, oid) in ordered
        )
        oid = subprocess.run(
            ["git", "-C", str(repo), "hash-object", "-t", "tree", "--stdin"], input=data,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True,
        ).stdout.decode("ascii").strip()
        generated_trees[oid] = dict(items)
        return oid

    root = git_tree_entries(repo, source_tree)
    if metadata_tree:
        root.pop(".gitmodules", None)
        vendor = git_tree_entries(repo, metadata_tree)
        changelog = git_tree_entries(repo, vendor["debian"][2])["changelog"]
        debian = git_tree_entries(repo, root["debian"][2]) if "debian" in root else {}
        debian["changelog"] = changelog
        root["debian"] = ("040000", "tree", hash_tree(debian))
        version_key = (str(repo.resolve()), release)
        if version_key not in _VERSION_BLOB_CACHE:
            _VERSION_BLOB_CACHE[version_key] = subprocess.run(
                ["git", "-C", str(repo), "hash-object", "--stdin"],
                input=f"{release}\n", text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True,
            ).stdout.strip()
        version = _VERSION_BLOB_CACHE[version_key]
        mode = root.get("VERSION", ("100644", "blob", ""))[0]
        root["VERSION"] = (mode, "blob", version)

    def replace_tree(items: dict, path: list[str], replacement: str, mode: str = "040000", kind: str = "tree") -> str:
        name = path[0]
        if len(path) > 1:
            if name in items:
                oid = items[name][2]
                children = dict(generated_trees[oid]) if oid in generated_trees else git_tree_entries(repo, oid)
            else:
                children = {}
            replacement = replace_tree(children, path[1:], replacement, mode, kind)
            mode, kind = "040000", "tree"
        items[name] = (mode, kind, replacement)
        return hash_tree(items)

    for path, component_tree in component_trees:
        replace_tree(root, path.split("/"), component_tree)
    if feature:
        for path, (mode, data) in feature_files(repo, source_ref).items():
            oid = subprocess.run(["git", "-C", str(repo), "hash-object", "--stdin"],
                                 input=data, stdout=subprocess.PIPE, check=True).stdout.decode().strip()
            replace_tree(root, path.split("/"), oid, mode, "blob")
    result = hash_tree(root)
    _UNOFFICIAL_RENDERED_TREE_CACHE[key] = result
    return result


def synthesise_release_entry(repo: Path, branch: str) -> dict[str, Any]:
    parts = release_branch_parts(branch)
    stage = parts["stage"]
    release = parts["release"]
    edk2_ref = edk2_ref_for_release(release)
    radxa = parts["radxa"]
    cix = parts.get("cix")
    unofficial = parts.get("unofficial")

    entry: dict[str, Any] = {
        "description": f"Firmware source target {source_target_name(branch)}.",
        "edk2_release": edk2_ref,
        "unofficial_delta": bool(unofficial),
        "radxa_release": radxa,
        "render": {
            "remove_root_gitmodules": True,
            "steps": [],
        },
    }
    if cix:
        entry["cix_release"] = cix

    render = entry["render"]
    if stage == "upstream":
        radxa_ref = radxa_source_ref(repo, radxa, edk2_ref)
        render["base"] = {"ref": radxa_ref}
        render["commit_message"] = f"render: EDK2 {release} with Radxa {radxa} source"
        render["steps"] = [
            build_infra_overlay_step(edk2_ref),
            vendor_build_compat_step(),
            vendor_dependency_compat_step(),
            vendor_asl_compat_step(),
        ]
        entry["source_ref"] = radxa_ref
    elif stage == "vendor":
        radxa_ref = radxa_source_ref(repo, radxa, edk2_ref)
        render["base"] = {"ref": radxa_ref}
        render["commit_message"] = f"render: EDK2 {release} with Radxa {radxa} and CIX {cix} components"
        render["steps"] = [
            build_infra_overlay_step(edk2_ref),
            vendor_build_compat_step(),
            vendor_dependency_compat_step(),
            vendor_asl_compat_step(),
            {"component": {"path": f"src/cix-v{cix}/tf-a", "ref": f"source/vendor/cix/{cix}/tf-a"}},
            {"component": {"path": f"src/cix-v{cix}/tee", "ref": f"source/vendor/cix/{cix}/op-tee"}},
        ]
        entry["source_ref"] = radxa_ref
    else:
        metadata_ref = release_metadata_ref(repo, radxa, edk2_ref)
        if unofficial == "unofficial-checkpoint":
            if source_target_name(branch) != NATIVE_STMM_CHECKPOINT_TARGET:
                raise ReconstructionError(f"unsupported Unofficial checkpoint target: {branch}")
            unofficial_ref = NATIVE_STMM_CHECKPOINT_REF
        else:
            unofficial_ref = (
                active_unofficial_source_ref(repo, radxa, edk2_ref)
                or historical_unofficial_line_ref(repo, radxa, edk2_ref)
                or unofficial_source_ref(repo, radxa, edk2_ref)
            )
        render["base"] = {"ref": unofficial_ref}
        if cix:
            render["commit_message"] = (
                f"render: firmware source target with EDK2 {release}, Radxa {radxa}, "
                f"CIX {cix} components, and unofficial source"
            )
        else:
            render["commit_message"] = (
                f"render: firmware source target with EDK2 {release}, Radxa {radxa}, "
                "and unofficial source"
            )
        render["steps"] = unofficial_component_steps(repo, unofficial_ref)
        if metadata_ref:
            render["steps"].append({
                "release_metadata": {
                    "ref": metadata_ref,
                    "release": radxa,
                }
            })
        target = alias_target_for(branch, parts)
        entry["source_ref"] = unofficial_ref
        if ref_exists(repo, unofficial_ref):
            entry["tree_id"] = unofficial_rendered_tree(repo, unofficial_ref, metadata_ref, radxa)
        if target:
            entry["alias_of"] = target

    expected_tree = rendered_tree_for(repo, branch)
    if expected_tree:
        entry["tree_id"] = expected_tree
    return entry


def release_entries(repo: Path) -> dict[str, dict[str, Any]]:
    branches, _aliases = matrix_release_branches(repo)
    return {branch: synthesise_release_entry(repo, branch) for branch in sorted(branches)}


def unofficial_source_policy(repo: Path) -> dict[str, Any]:
    path = repo / "config" / "policies.json"
    if not path.exists():
        return {}
    policy = load_json(repo, "config/policies.json").get("unofficial_source_policy", {})
    if policy is None:
        return {}
    if not isinstance(policy, dict):
        raise ReconstructionError("config/policies.json unofficial_source_policy must be an object")
    return policy


def _policy_string(policy: dict[str, Any], field: str) -> str:
    value = policy.get(field)
    return str(value).strip() if value is not None else ""


def unofficial_line_policies(policy: dict[str, Any]) -> tuple[str, dict[str, dict[str, Any]]]:
    """Return the selected default line and line records, with legacy compatibility."""

    raw_lines = policy.get("lines")
    if isinstance(raw_lines, dict):
        lines = {
            str(line).strip(): value
            for line, value in raw_lines.items()
            if str(line).strip() and isinstance(value, dict)
        }
        default_line = _policy_string(policy, "default_line")
        if not default_line:
            raise ReconstructionError(
                "config/policies.json unofficial_source_policy is missing required field: default_line"
            )
        if default_line not in lines:
            raise ReconstructionError(
                "config/policies.json unofficial_source_policy default_line "
                f"{default_line!r} is absent from lines"
            )
        return default_line, lines

    legacy_fields = (
        "current_ref",
        "current_edk2_release",
        "current_radxa_release",
    )
    if any(_policy_string(policy, field) for field in legacy_fields):
        radxa = _policy_string(policy, "current_radxa_release")
        line = ".".join(radxa.split(".")[:2]) if radxa else "legacy"
        return line, {line: policy}
    return "", {}


def selected_unofficial_line_policy(policy: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    default_line, lines = unofficial_line_policies(policy)
    if not default_line:
        return "", {}
    return default_line, lines[default_line]


def normalise_unofficial_immutability_policy(data: dict[str, Any]) -> None:
    """Describe mutable line tips without retaining the ambiguous legacy ref."""

    immutability = data.get("immutability")
    if not isinstance(immutability, dict):
        return
    immutability.pop("mutable_unofficial_ref", None)
    patterns = immutability.get("mutable_unofficial_patterns", [])
    if not isinstance(patterns, list):
        patterns = []
    current = "source/unofficial/*/current"
    immutability["mutable_unofficial_patterns"] = [
        current,
        *(pattern for pattern in patterns if pattern not in (current, "source/unofficial/current")),
    ]
    raw_rules = immutability.get("rules")
    if not isinstance(raw_rules, list):
        return
    immutability["rules"] = [
        str(rule).replace(
            "source/unofficial/current or release-specific source/unofficial branches",
            "mutable source/unofficial/<line>/current refs or immutable Unofficial release checkpoints",
        )
        for rule in raw_rules
    ]


def preferred_unofficial_source_target(repo: Path, branches: set[str] | None = None) -> str | None:
    policy = unofficial_source_policy(repo)
    if not policy:
        return None

    line, selected = selected_unofficial_line_policy(policy)
    missing = [
        field
        for field in ("current_ref", "current_edk2_release", "current_radxa_release")
        if not _policy_string(selected, field)
    ]
    if missing:
        raise ReconstructionError(
            "config/policies.json unofficial_source_policy is missing required field(s): "
            + ", ".join(missing)
        )

    current_ref = _policy_string(selected, "current_ref")
    if not ref_exists(repo, current_ref):
        raise ReconstructionError(
            f"config/policies.json unofficial_source_policy current_ref is unavailable locally: {current_ref}"
        )

    release = _policy_string(selected, "current_edk2_release")
    if release.startswith("edk2-stable"):
        release = release_for_edk2_ref(release)
    edk2_ref = edk2_ref_for_release(release)
    radxa = _policy_string(selected, "current_radxa_release")
    line_policy = isinstance(policy.get("lines"), dict)
    unofficial_ref = (
        f"source/unofficial/{radxa}/{edk2_ref}"
        if line_policy
        else unofficial_source_ref(repo, radxa, edk2_ref)
    )
    if not ref_exists(repo, unofficial_ref):
        raise ReconstructionError(
            "config/policies.json unofficial_source_policy selects an unavailable "
            f"unofficial checkpoint: {unofficial_ref}"
        )
    cix = _policy_string(selected, "current_cix_release")
    if branches is None:
        branches, _aliases = matrix_release_branches(repo)

    if cix:
        canonical = f"{CACHE_RELEASE_PREFIX}custom/edk2-{release}/cix-{cix}/radxa-{radxa}/unofficial"
    else:
        canonical = f"{CACHE_RELEASE_PREFIX}custom/edk2-{release}/radxa-{radxa}/unofficial"
    alias = f"{canonical}-{radxa}"

    prefer_alias = True
    if "prefer_versioned_default_alias" in policy:
        prefer_alias = truthy(policy.get("prefer_versioned_default_alias"))
    candidates = [alias, canonical] if prefer_alias else [canonical, alias]
    for candidate in candidates:
        if candidate in branches:
            return candidate

    raise ReconstructionError(
        "config/policies.json unofficial_source_policy selects an unavailable source target: "
        + " or ".join(candidates)
    )


def default_release(repo: Path) -> str:
    branches, _aliases = matrix_release_branches(repo)
    preferred = preferred_unofficial_source_target(repo, branches)
    if preferred:
        return source_target_name(preferred)

    custom = [
        branch
        for branch in branches
        if branch.startswith(f"{CACHE_RELEASE_PREFIX}custom/")
        and "/cix-" in branch
        and re.search(r"/unofficial-[^/]+$", branch)
    ]
    if not custom:
        custom = [
            branch
            for branch in branches
            if branch.startswith(f"{CACHE_RELEASE_PREFIX}custom/")
            and branch.endswith("/unofficial")
        ]
    if not custom:
        raise ReconstructionError("no default release is configured and no custom unofficial source target can be derived")
    return source_target_name(sorted(custom, key=release_branch_sort_key)[-1])


def release_branch_sort_key(branch: str) -> tuple[Any, ...]:
    parts = release_branch_parts(branch)
    return (
        version_key(parts["release"]),
        version_key(parts.get("cix", "")),
        version_key(parts["radxa"]),
        version_key(parts.get("unofficial", "")),
        version_key(parts["stage"]),
    )


def safe_name(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", value).strip("_") or "release"


def ref_exists(repo: Path, ref: str) -> bool:
    return resolve_ref(repo, ref, check=False) is not None


def rev_parse(repo: Path, ref: str) -> str:
    resolved = resolve_ref(repo, ref)
    value = available_ref_values(repo).get(resolved)
    if value:
        return value[0]
    return git(repo, "rev-parse", f"{resolved}^{{commit}}").stdout.strip()


def tree_id(repo: Path, ref: str) -> str:
    key = (str(repo.resolve()), ref)
    if key in _TREE_ID_CACHE:
        return _TREE_ID_CACHE[key]
    resolved = resolve_ref(repo, ref)
    ref_value = available_ref_values(repo).get(resolved)
    value = (
        ref_value[1]
        if ref_value
        else git(repo, "rev-parse", f"{resolved}^{{tree}}").stdout.strip()
    )
    _TREE_ID_CACHE[key] = value
    return value


def ref_type(repo: Path, ref: str) -> str | None:
    resolved = resolve_ref(repo, ref, check=False) or ref
    result = git(repo, "cat-file", "-t", resolved, check=False)
    if result.returncode != 0:
        return None
    return result.stdout.strip()


def show_file(repo: Path, ref: str, path: str, check: bool = True) -> bytes:
    resolved = resolve_ref(repo, ref, check=check)
    if resolved is None:
        return b""
    result = subprocess.run(
        ["git", "-C", str(repo), "show", f"{resolved}:{path}"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if check and result.returncode != 0:
        raise ReconstructionError(
            f"could not read {path} from {ref}: {result.stderr.decode('utf-8', errors='ignore').strip()}"
        )
    return result.stdout


def release_entry(repo: Path, release: str | None, require: bool = False) -> tuple[str, dict[str, Any]]:
    selected = release or default_release(repo)
    if not selected:
        if require:
            raise ReconstructionError("RELEASE is required and no default release is configured")
        raise ReconstructionError("no release selected")
    # Default selection retains the comprehensive path. Explicit builds only
    # need the selected projection, while matrix verification still uses
    # release_entries() to reconstruct every configured target.
    entries = release_entries(repo) if not release else None
    branches = set(entries) if entries is not None else matrix_release_branches(repo)[0]
    if entries is None and any("/unofficial" in branch for branch in branches):
        # Complete synthesis previously validated all retained corrections even
        # for an upstream/vendor selection. Keep that integrity gate.
        unofficial_correction_refs(repo)
    matches = sorted(
        branch for branch in branches
        if selected in {branch, short_release(branch), source_target_name(branch)}
    )
    if len(matches) > 1:
        source_targets = "\n".join(f"  - {branch}" for branch in matches)
        raise ReconstructionError(f"ambiguous firmware source target: {selected}\n{source_targets}")
    if matches:
        branch = matches[0]
    else:
        branch = release_to_branch(selected)
        if branch not in branches:
            branch = short_release(branch)
        if branch not in branches:
            raise ReconstructionError(
                f"unknown firmware source target: {selected}\n"
                "Use 'make help-source-targets' to list configured source targets."
            )
    entry = entries[branch] if entries is not None else synthesise_release_entry(repo, branch)
    return branch, entry


def cache_dir(repo: Path, *parts: str) -> Path:
    path = repo / ".cache" / "edk2-cix"
    for part in parts:
        path /= part
    path.mkdir(parents=True, exist_ok=True)
    return path


def shared_repository_root(repo: Path) -> Path:
    """Return the primary checkout root shared by linked Git worktrees."""

    result = git(repo, "rev-parse", "--git-common-dir", check=False)
    if result.returncode != 0 or not result.stdout.strip():
        return repo.resolve()
    common = Path(result.stdout.strip())
    if not common.is_absolute():
        common = (repo / common).resolve()
    if common.name == ".git":
        return common.parent
    return repo.resolve()


def temp_root(repo: Path) -> Path:
    configured = os.environ.get("EDK2_CIX_TMP_ROOT", "").strip()
    if configured:
        root = Path(configured)
        if not root.is_absolute():
            root = repo / root
    else:
        root = shared_repository_root(repo) / ".worktrees" / "edk2-cix-tmp"
    root.mkdir(parents=True, exist_ok=True)
    return root


def temp_dir(repo: Path, prefix: str) -> tempfile.TemporaryDirectory[str]:
    return tempfile.TemporaryDirectory(prefix=prefix, dir=temp_root(repo))


def temp_path(repo: Path, prefix: str) -> Path:
    return Path(tempfile.mkdtemp(prefix=prefix, dir=temp_root(repo)))


def commit_tree_with_files(repo: Path, files: dict[str, bytes], message: str, parents: list[str] | None = None) -> str:
    entries: list[str] = []
    for rel, data in sorted(files.items()):
        blob = subprocess.run(
            ["git", "-C", str(repo), "hash-object", "-w", "--stdin"],
            input=data,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=True,
        ).stdout.decode("ascii").strip()
        entries.append(f"100644 blob {blob}\t{rel}")
    tree = subprocess.run(
        ["git", "-C", str(repo), "mktree"],
        input=("\n".join(entries) + "\n").encode("utf-8"),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=True,
    ).stdout.decode("ascii").strip()
    cmd = ["git", "-C", str(repo), "commit-tree", tree]
    for parent in parents or []:
        cmd.extend(["-p", parent])
    cmd.extend(["-m", message])
    return subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True).stdout.decode("ascii").strip()


def update_ref(repo: Path, ref: str, commit: str, old: str | None = None) -> None:
    full = branch_to_ref(ref)
    cmd = ["update-ref", full, commit]
    if old:
        cmd.append(old)
    git(repo, *cmd)
    _REF_VALUE_CACHE.pop(str(repo.resolve()), None)
    _RESOLVE_REF_CACHE.clear()


def mktree_from_entries(repo: Path, entries: list[tuple[str, str, str, str]]) -> str:
    data = "".join(f"{mode} {kind} {oid}\t{name}\n" for mode, kind, oid, name in entries)
    return subprocess.run(
        ["git", "-C", str(repo), "mktree"],
        input=data.encode("utf-8"),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=True,
    ).stdout.decode("ascii").strip()


def component_skeleton_tree(repo: Path, components: list[dict[str, str]]) -> str:
    """Return the deterministic tree ID for component refs at configured paths."""
    root_entries: dict[str, dict[str, Any]] = {}

    def add_path(parts: list[str], oid: str, node: dict[str, Any]) -> None:
        head = parts[0]
        if len(parts) == 1:
            node[head] = {"tree": oid}
            return
        child = node.setdefault(head, {})
        add_path(parts[1:], oid, child)

    for component in components:
        ref = component["ref"]
        path = component["path"].strip("/")
        if not path:
            raise ReconstructionError("component skeleton paths must not be empty")
        add_path(path.split("/"), tree_id(repo, ref), root_entries)

    def build(node: dict[str, Any]) -> str:
        entries: list[tuple[str, str, str, str]] = []
        for name, value in sorted(node.items()):
            if "tree" in value:
                oid = value["tree"]
            else:
                oid = build(value)
            entries.append(("040000", "tree", oid, name))
        return mktree_from_entries(repo, entries)

    return build(root_entries)


def commit_component_skeleton(repo: Path, components: list[dict[str, str]], message: str) -> str:
    """Create a commit whose tree contains component refs at their configured paths."""

    root_tree = component_skeleton_tree(repo, components)
    return subprocess.run(
        ["git", "-C", str(repo), "commit-tree", root_tree, "-m", message],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=True,
    ).stdout.decode("ascii").strip()


def render_base_tree_commit(repo: Path, base_ref: str) -> str:
    """Return a commit for a generated EDK2 base skeleton without persisting it."""

    record = base_tree_records(repo).get(base_ref)
    if not record:
        raise ReconstructionError(f"generated base cache cannot be derived from {EDK2_REFS_MANIFEST}: {base_ref}")
    components = record.get("components", [])
    if not components:
        raise ReconstructionError(f"generated base cache is missing component metadata: {base_ref}")
    commit = commit_component_skeleton(
        repo,
        components,
        f"base: render EDK2 component skeleton {base_ref.rsplit('/', 1)[-1]}",
    )
    expected_tree = record.get("tree_id")
    actual_tree = tree_id(repo, commit)
    if expected_tree and actual_tree != expected_tree:
        raise ReconstructionError(
            f"generated base cache tree differs for {base_ref}: {actual_tree} != {expected_tree}"
        )
    return commit


def resolve_ref_or_generated_cache(repo: Path, ref: str) -> str:
    resolved = resolve_ref(repo, ref, check=False)
    if resolved:
        return resolved
    if ref.startswith(CACHE_BASE_EDK2_PREFIX):
        return render_base_tree_commit(repo, ref)
    raise ReconstructionError(f"ref is unavailable locally and is not a generated cache ref: {ref}")


def delta_metadata(repo: Path, base_ref: str, target_ref: str, kind: str, name: str) -> dict[str, Any]:
    gitlinks = []
    resolved_target = resolve_ref(repo, target_ref)
    for line in git(repo, "ls-tree", "-r", resolved_target).stdout.splitlines():
        if line.startswith("160000 "):
            meta, path = line.split("\t", 1)
            _mode, _kind, oid = meta.split()
            gitlinks.append({"path": path, "object_id": oid})
    gitmodules = []
    for line in git(repo, "ls-tree", "-r", resolved_target).stdout.splitlines():
        if "\t" in line:
            path = line.split("\t", 1)[1]
            if path == ".gitmodules" or path.endswith("/.gitmodules"):
                gitmodules.append(path)
    return {
        "schema_version": 1,
        "kind": kind,
        "name": name,
        "base_ref": base_ref,
        "base_object_id": rev_parse(repo, base_ref),
        "base_tree_id": tree_id(repo, base_ref),
        "target_ref": target_ref,
        "target_object_id": rev_parse(repo, target_ref),
        "target_tree_id": tree_id(repo, target_ref),
        "gitlinks": gitlinks,
        "gitmodules_paths": gitmodules,
    }


def create_delta_artefact(
    repo: Path,
    base_ref: str,
    target_ref: str,
    artefact_ref: str,
    kind: str,
    name: str,
    message: str,
    allow_replace: bool = False,
    metadata_base_ref: str | None = None,
) -> str:
    """Create a branch containing metadata.json and delta.patch for base..target."""

    if not ref_exists(repo, base_ref):
        raise ReconstructionError(f"base ref is unavailable: {base_ref}")
    if not ref_exists(repo, target_ref):
        raise ReconstructionError(f"target ref is unavailable: {target_ref}")
    old = rev_parse(repo, artefact_ref) if ref_exists(repo, artefact_ref) else None
    if old and not allow_replace:
        raise ReconstructionError(f"delta artefact ref already exists: {artefact_ref}")
    resolved_base = resolve_ref(repo, base_ref)
    resolved_target = resolve_ref(repo, target_ref)
    diff_result = subprocess.run(
        ["git", "-C", str(repo), "diff", "--binary", "--full-index", f"{resolved_base}..{resolved_target}"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if diff_result.returncode not in {0, 1}:
        raise ReconstructionError(diff_result.stderr.decode("utf-8", errors="ignore").strip())
    diff = diff_result.stdout
    metadata = delta_metadata(repo, base_ref, target_ref, kind, name)
    if metadata_base_ref:
        metadata["base_ref"] = metadata_base_ref
    display_base_ref = metadata_base_ref or base_ref
    files = {
        "README.md": (
            f"# Delta Artefact: {artefact_ref}\n\n"
            f"Kind: `{kind}`\n\n"
            f"Base: `{display_base_ref}`\n\n"
            f"Target: `{target_ref}`\n\n"
            "Apply `delta.patch` to the base tree to reproduce the target tree.\n"
        ).encode("utf-8"),
        "metadata.json": json.dumps(metadata, indent=2, sort_keys=True).encode("utf-8") + b"\n",
        "delta.patch": diff,
    }
    commit = commit_tree_with_files(repo, files, message, parents=[old] if old else None)
    update_ref(repo, artefact_ref, commit)
    return commit


def read_delta_artefact_metadata(repo: Path, delta_ref: str) -> dict[str, Any]:
    raw = show_file(repo, delta_ref, "metadata.json")
    return json.loads(raw.decode("utf-8"))


def worktree_paths(repo: Path) -> dict[str, dict[str, str]]:
    result = git(repo, "worktree", "list", "--porcelain")
    entries: dict[str, dict[str, str]] = {}
    current: dict[str, str] = {}
    for line in result.stdout.splitlines():
        if not line:
            if "worktree" in current:
                entries[current["worktree"]] = current
            current = {}
            continue
        key, _, value = line.partition(" ")
        current[key] = value
    if "worktree" in current:
        entries[current["worktree"]] = current
    return entries


def checked_out_worktree(repo: Path, branch: str) -> Path | None:
    full = branch_to_ref(branch)
    for path, data in worktree_paths(repo).items():
        if data.get("branch") == full:
            return Path(path)
    return None


def is_dirty_worktree(path: Path) -> bool:
    result = git(path, "status", "--porcelain", check=True)
    return bool(result.stdout.strip())


def load_ref_records(repo: Path) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for path in sorted((repo / "config").glob("refs-*.json")):
        for record in ref_manifest_records(repo, path.name):
            record = dict(record)
            record.setdefault("manifest", str(path.relative_to(repo)))
            records.append(record)
    return records


def update_ref_record(repo: Path, manifest_name: str, ref: str, updates: dict[str, Any]) -> None:
    """Update or create a config refs-* record for a ref moved by an explicit workflow."""

    path = repo / "config" / manifest_name
    if path.exists():
        data = load_json(repo, f"config/{manifest_name}")
    else:
        data = {"refs": []}
    records = data.setdefault("refs", [])
    record = None
    for candidate in records:
        candidate_refs = candidate.get("refs")
        if candidate.get("ref") == ref:
            record = candidate
            break
        if isinstance(candidate_refs, list) and ref in candidate_refs:
            remaining_refs = [candidate_ref for candidate_ref in candidate_refs if candidate_ref != ref]
            if len(remaining_refs) > 1:
                candidate["refs"] = remaining_refs
            elif remaining_refs:
                candidate.pop("refs", None)
                candidate["ref"] = remaining_refs[0]
            else:
                records.remove(candidate)

            record = {
                key: deepcopy(value)
                for key, value in candidate.items()
                if key not in {"ref", "refs"}
            }
            record["ref"] = ref
            records.append(record)
            break
    if record is None:
        record = {"ref": ref}
        records.append(record)
    for key, value in updates.items():
        if value is None:
            record.pop(key, None)
        else:
            record[key] = value
    data["refs"] = sorted(records, key=manifest_record_sort_key)
    write_json(path, data)
    clear_metadata_caches()


def refresh_ref_record(repo: Path, manifest_name: str, ref: str, extra: dict[str, Any] | None = None) -> None:
    updates: dict[str, Any] = {
        "object_id": rev_parse(repo, ref),
        "tree_id": tree_id(repo, ref),
    }
    if extra:
        updates.update(extra)
    update_ref_record(repo, manifest_name, ref, updates)


def rendered_release_type(ref: str) -> str:
    stage = release_branch_parts(ref)["stage"]
    if stage == "upstream":
        return "rendered-upstream-radxa-release"
    if stage == "vendor":
        return "rendered-vendor-release"
    return "rendered-release"


def refresh_release_tree(repo: Path, branch: str) -> None:
    if branch not in release_entries(repo):
        raise ReconstructionError(f"cannot update source-target manifest for unknown source/cache/release branch: {branch}")
    parts = release_branch_parts(branch)
    manifest_branch = alias_target_for(branch, parts) or branch
    update_ref_record(
        repo,
        SOURCE_TARGET_CACHE_MANIFEST,
        manifest_branch,
        {
            "object_id": None,
            "tree_id": tree_id(repo, branch),
            "type": rendered_release_type(manifest_branch),
        },
    )


def immutable_records(repo: Path) -> list[dict[str, Any]]:
    return [r for r in load_ref_records(repo) if r.get("immutable", False)]


def generated_ref_record(record: dict[str, Any]) -> bool:
    """Return True for refs that can be recreated from manifests."""

    record_type = str(record.get("type", ""))
    return record_type.startswith("rendered-") or record_type == "component-skeleton"


def is_immutable_namespace(ref: str) -> bool:
    if ref.startswith("source/base/"):
        return True
    if ref.startswith("source/vendor/"):
        return True
    if ref.startswith("source/port/"):
        return True
    if ref.startswith("source/delta/"):
        return True
    if (UNOFFICIAL_CHECKPOINT_RE.match(ref) or UNOFFICIAL_CORRECTION_RE.fullmatch(ref)
            or UNOFFICIAL_LINE_HISTORY_RE.fullmatch(ref)):
        return True
    return False


def immutable_namespace_refs(repo: Path) -> list[str]:
    result = git(repo, "for-each-ref", "--format=%(refname:short)", "refs/heads/source", check=False)
    if result.returncode != 0:
        return []
    return sorted(ref for ref in result.stdout.splitlines() if is_immutable_namespace(ref))


def check_immutable_refs(
    repo: Path,
    allow_manifest_update: bool = False,
    refs: Iterable[str] | None = None,
    *,
    allow_generated_refresh: bool = False,
) -> None:
    wanted = set(refs or [])
    problems: list[str] = []
    records = immutable_records(repo)
    recorded_refs = {record.get("ref") for record in records if record.get("ref")}
    checked_out = {
        data.get("branch"): Path(path)
        for path, data in worktree_paths(repo).items()
        if data.get("branch")
    }
    relevant_records = [
        record
        for record in records
        if record.get("ref") and (not wanted or record.get("ref") in wanted)
    ]
    available_refs = available_ref_values(repo)
    if not allow_manifest_update and not wanted:
        for ref in immutable_namespace_refs(repo):
            if ref not in recorded_refs:
                problems.append(f"{ref}: immutable namespace ref is not recorded in config/refs-*.json")
    for record_index, record in enumerate(relevant_records, start=1):
        ref = record.get("ref")
        if record_index == 1 or record_index % 25 == 0 or record_index == len(relevant_records):
            print(
                f"[refs] Checking immutable ref {record_index}/{len(relevant_records)}: {ref}",
                file=sys.stderr,
                flush=True,
            )
        resolved = next(
            (candidate for candidate in source_ref_candidates(ref) if candidate in available_refs),
            None,
        )
        if resolved is None:
            # Generated refs may be omitted by a pruned clone; any copy that is
            # present is still checked below against its recorded tree.
            if generated_ref_record(record):
                continue
            if record.get("optional"):
                continue
            problems.append(f"{ref}: missing locally")
            continue
        expected_oid = record.get("object_id")
        expected_tree = record.get("tree_id")
        actual_oid, actual_tree = available_refs[resolved]
        is_generated = generated_ref_record(record)
        if expected_oid and actual_oid != expected_oid and not allow_manifest_update and not is_generated:
            problems.append(f"{ref}: object moved from {expected_oid} to {actual_oid}")
        if (
            expected_tree
            and actual_tree != expected_tree
            and not allow_manifest_update
            and not (allow_generated_refresh and is_generated)
        ):
            problems.append(f"{ref}: tree moved from {expected_tree} to {actual_tree}")
        wt = checked_out.get(branch_to_ref(ref))
        if wt and is_dirty_worktree(wt):
            problems.append(f"{ref}: checked out in dirty worktree {wt}")
    if problems:
        details = "\n".join(f"  - {p}" for p in problems)
        raise ReconstructionError(f"immutable ref check failed:\n{details}")


def die(message: str, code: int = 2) -> None:
    print(message, file=sys.stderr)
    raise SystemExit(code)


def main_wrapper(fn) -> None:
    started = time.monotonic()
    finished = threading.Event()

    def report_progress() -> None:
        while not finished.wait(30):
            print(
                f"[progress] {Path(sys.argv[0]).name} still running "
                f"({format_duration(time.monotonic() - started)})",
                file=sys.stderr,
                flush=True,
            )

    heartbeat = threading.Thread(target=report_progress, daemon=True)
    heartbeat.start()
    try:
        try:
            fn()
        except ReconstructionError as exc:
            die(str(exc), 2)
        except KeyboardInterrupt:
            die("interrupted by user", 130)
        except Exception as exc:
            if truthy(os.environ.get("DEBUG")):
                traceback.print_exc()
                raise SystemExit(1)
            die(f"internal error: {exc}\nRe-run with DEBUG=1 to show the Python traceback.", 1)
    finally:
        finished.set()
        heartbeat.join()
