#!/usr/bin/env bash

set -euo pipefail

script_dir="$(cd -- "$(dirname -- "$0")" && pwd -P)"
repo_root="$(dirname -- "$script_dir")"
dep_profile="${EDK2_CIX_DEP_PROFILE:-packaging}"
verbose="${EDK2_CIX_VERBOSE:-${V:-0}}"
temp_root="$("${script_dir}/resolve_temp_root.sh")"

status() {
    printf '[deps] %s\n' "$*"
}

as_root() {
    if [[ "${EUID}" -eq 0 ]]; then
        "$@"
    else
        sudo "$@"
    fi
}

apt_env=(
    env
    DEBIAN_FRONTEND=noninteractive
    DEBCONF_NONINTERACTIVE_SEEN=true
    DEBCONF_NOWARNINGS=yes
    DEBIAN_PRIORITY=critical
    TERM=dumb
)

apt_get() {
    local options=(
        -o APT::Install-Recommends=false
        -o APT::Install-Suggests=false
        -o APT::Color=0
        -o Dpkg::Use-Pty=0
    )

    local apt_log
    if [[ "$verbose" == "1" ]]; then
        if as_root "${apt_env[@]}" apt-get "${options[@]}" "$@"; then
            return 0
        fi
    else
        apt_log="$(mktemp "${temp_root}/edk2-cix-apt.XXXXXX")"
        if as_root "${apt_env[@]}" apt-get "${options[@]}" "$@" >"$apt_log" 2>&1; then
            rm -f "$apt_log"
            return 0
        fi
        cat "$apt_log" >&2
        rm -f "$apt_log"
    fi
    {
        printf '[deps] APT failed on %s (%s), profile %s. Arguments:' \
            "$(describe_host)" "$host_dpkg_arch" "$dep_profile"
        printf ' %q' "$@"
        printf '\n'
        printf '[deps] Check repository suites, architecture filters, and mirror errors in the APT output above.\n'
        printf '[deps] Inspect /etc/apt/sources.list and /etc/apt/sources.list.d in the environment running this build.\n'
        printf '[deps] For missing packages, check apt-cache policy <package> there and enable the applicable repository component.\n'
    } >&2
    return 1
}

usage() {
    cat <<'EOF'
usage: scripts/ensure_build_deps.sh [--profile firmware|packaging|replay]
EOF
}

describe_host() {
    if [[ -r /etc/os-release ]]; then
        local id="" id_like="" pretty_name="" name=""
        # shellcheck disable=SC1091
        . /etc/os-release
        id="${ID:-}"
        id_like="${ID_LIKE:-}"
        pretty_name="${PRETTY_NAME:-}"
        name="${NAME:-}"
        if [[ -n "$pretty_name" ]]; then
            if [[ -n "$id" || -n "$id_like" ]]; then
                printf '%s (ID=%s%s)\n' \
                    "$pretty_name" \
                    "${id:-unknown}" \
                    "${id_like:+, ID_LIKE=${id_like}}"
            else
                printf '%s\n' "$pretty_name"
            fi
            return 0
        fi
        if [[ -n "$name" ]]; then
            printf '%s\n' "$name"
            return 0
        fi
    fi
    printf '%s %s %s\n' "$(uname -s)" "$(uname -r)" "$(uname -m)"
}

is_debian_family_host() {
    if [[ ! -r /etc/os-release ]]; then
        return 1
    fi

    local id="" id_like=""
    # shellcheck disable=SC1091
    . /etc/os-release
    id="${ID:-}"
    id_like="${ID_LIKE:-}"
    case " ${id} ${id_like} " in
        *" debian "*|*" ubuntu "*)
            return 0
            ;;
    esac
    return 1
}

ensure_supported_host() {
    if is_debian_family_host; then
        return 0
    fi

    cat >&2 <<EOF
[deps] scripts/ensure_build_deps.sh bootstraps packages with apt/dpkg and only supports Debian/Ubuntu-family hosts.
[deps] Detected host: $(describe_host)
[deps] Use scripts/run_in_buildbox.sh, a devcontainer, or install the equivalent host tools manually on this platform.
EOF
    exit 1
}

while (( $# > 0 )); do
    case "$1" in
        --profile)
            shift
            if (( $# == 0 )); then
                usage >&2
                exit 2
            fi
            dep_profile="$1"
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            usage >&2
            exit 2
            ;;
    esac
    shift
done

case "$dep_profile" in
    firmware|packaging|replay)
        ;;
    *)
        printf '[deps] Unsupported dependency profile: %s\n' "$dep_profile" >&2
        exit 2
        ;;
esac

ensure_supported_host

bash "${script_dir}/require_host_tools.sh" \
    "Debian dependency bootstrap" \
    apt-get dpkg dpkg-query

if [[ "${EUID}" -ne 0 ]] && ! command -v sudo >/dev/null 2>&1; then
    cat >&2 <<'EOF'
[deps] This dependency bootstrap needs root privileges, but sudo is not available.
[deps] Re-run as root or install sudo first.
EOF
    exit 1
fi

if [[ "${EUID}" -ne 0 ]]; then
    sudo -v
fi

host_dpkg_arch="$(dpkg --print-architecture)"

package_installed() {
    local package="$1"
    dpkg-query -W -f='${Status}\n' "$package" 2>/dev/null | grep -x 'install ok installed' >/dev/null
}

package_version() {
    local package="$1"
    dpkg-query -W -f='${Version}\n' "$package" 2>/dev/null || true
}

if [[ "$dep_profile" == "replay" ]]; then
    replay_manifest=""
    replay_missing_specs=()
    replay_wrong_specs=()

    case "$host_dpkg_arch" in
        amd64)
            replay_manifest="${repo_root}/containers/replay-bookworm/packages.bookworm-amd64.txt"
            if ! dpkg --print-foreign-architectures | grep -x 'arm64' >/dev/null; then
                replay_missing_specs+=("dpkg-foreign-architecture:arm64")
            fi
            ;;
        arm64)
            replay_manifest="${repo_root}/containers/replay-bookworm/packages.bookworm-arm64.txt"
            ;;
        *)
            printf '[deps] Unsupported replay host architecture: %s\n' "$host_dpkg_arch" >&2
            exit 2
            ;;
    esac

    if [[ ! -f "$replay_manifest" ]]; then
        printf '[deps] Missing replay package manifest: %s\n' "$replay_manifest" >&2
        exit 1
    fi

    while IFS= read -r package_spec || [[ -n "$package_spec" ]]; do
        package_spec="${package_spec%%#*}"
        package_spec="${package_spec%"${package_spec##*[![:space:]]}"}"
        package_spec="${package_spec#"${package_spec%%[![:space:]]*}"}"
        [[ -n "$package_spec" ]] || continue
        package_name="${package_spec%%=*}"
        expected_version="${package_spec#*=}"
        installed_version="$(package_version "$package_name")"
        if [[ -z "$installed_version" ]]; then
            replay_missing_specs+=("$package_spec")
            continue
        fi
        if [[ "$installed_version" != "$expected_version" ]]; then
            replay_wrong_specs+=("${package_name}=${installed_version} (expected ${expected_version})")
        fi
    done <"$replay_manifest"

    if (( ${#replay_missing_specs[@]} == 0 )) && (( ${#replay_wrong_specs[@]} == 0 )); then
        status "Build dependencies already installed for profile: ${dep_profile}."
        exit 0
    fi

    {
        printf '[deps] Replay dependency profile requires the pinned replay buildbox image.\n'
        printf '[deps] Manifest: %s\n' "$replay_manifest"
        if (( ${#replay_missing_specs[@]} > 0 )); then
            printf '[deps] Missing exact dependencies:\n'
            printf '  - %s\n' "${replay_missing_specs[@]}"
        fi
        if (( ${#replay_wrong_specs[@]} > 0 )); then
            printf '[deps] Version drift detected:\n'
            printf '  - %s\n' "${replay_wrong_specs[@]}"
        fi
        printf '[deps] Rebuild the image with scripts/ci/ensure_replay_buildbox_image.sh and rerun the replay or validation target.\n'
    } >&2
    exit 1
fi

toolchain_packages=()
# Firmware builds cross-compile on amd64 and execute host-native tools.
# Foreign-architecture replay dependencies are owned by the replay image.
case "$host_dpkg_arch" in
    arm64)
        toolchain_packages+=(
            build-essential
        )
        ;;
    *)
        toolchain_packages+=(
            build-essential
            crossbuild-essential-arm64
        )
        ;;
esac

common_packages=(
    git
    ccache
    pkg-config
    "${toolchain_packages[@]}"
    dpkg-dev
    dos2unix
    uuid-dev
    nasm
    bison
    flex
    curl
    libssl-dev
    perl
    python3
    python3-cryptography
    python3-pyelftools
)

packaging_packages=(
    devscripts
    lintian
    dh-exec
    pandoc
    shellcheck
)

required_packages=("${common_packages[@]}")
if [[ "${EDK2_CIX_SOURCE_SFH:-0}" == 1 ]]; then
    required_packages+=(gcc-arm-none-eabi binutils-arm-none-eabi)
fi
if [[ "$dep_profile" == "packaging" ]]; then
    required_packages+=("${packaging_packages[@]}")
fi

missing_packages=()
for package in "${required_packages[@]}"; do
    if ! package_installed "$package"; then
        missing_packages+=("$package")
    fi
done

if (( ${#missing_packages[@]} == 0 )); then
    "${script_dir}/ensure_iasl.sh" --print-path >/dev/null
    status "Build dependencies already installed for profile: ${dep_profile}."
    exit 0
fi

status "Refreshing apt metadata for profile: ${dep_profile}"
apt_get -o APT::Update::Error-Mode=any update

bootstrap_packages=()
for package in "${toolchain_packages[@]}"; do
    if ! package_installed "$package"; then
        bootstrap_packages+=("$package")
    fi
done

if (( ${#bootstrap_packages[@]} > 0 )); then
    status "Installing bootstrap packages: ${bootstrap_packages[*]}"
    apt_get install -y --no-install-recommends "${bootstrap_packages[@]}"
fi

if [[ "$dep_profile" == "packaging" ]]; then
    status "Installing Debian packaging build dependencies"
    (
        cd "$repo_root"
        apt_get build-dep . -y --no-install-recommends
    )
else
    status "Skipping Debian packaging build-deps for firmware profile"
fi

remaining_packages=()
for package in "${required_packages[@]}"; do
    if ! package_installed "$package"; then
        remaining_packages+=("$package")
    fi
done

if (( ${#remaining_packages[@]} > 0 )); then
    status "Installing required host tools: ${remaining_packages[*]}"
    apt_get install -y --no-install-recommends "${remaining_packages[@]}"
fi

"${script_dir}/ensure_iasl.sh" --print-path >/dev/null
status "Build dependencies ready for profile: ${dep_profile}."
