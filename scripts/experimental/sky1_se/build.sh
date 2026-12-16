#!/usr/bin/env bash
# SPDX-License-Identifier: BSD-2-Clause-Patent
# Assemble the private SE lab only. Neither normal firmware nor replay calls this.
set -euo pipefail
[[ $# == 2 ]] || { echo "usage: $0 HEYMECO_CHECKOUT NEW_OUTPUT" >&2; exit 2; }
here=$(cd "$(dirname "$0")" && pwd)
source_dir=$(cd "$1" && pwd)
pin=b4f35820216a0709abca9ccb799820794b466ffa
tls=8b3f26a5ac38d4fdccbc5c5366229f3e01dafcc0
export GIT_NO_REPLACE_OBJECTS=1
[[ $(git -C "$source_dir" rev-parse "$pin:mbedtls") == "$tls" ]]
git -C "$source_dir/mbedtls" cat-file -e "$tls^{commit}"
umask 077
mkdir -- "$2"
cd "$2"
# Use only committed inputs, even if the developer's checkout is dirty.
git -C "$source_dir" archive "$pin" LICENSE firmware/se emu | tar -xf -
git -C "$source_dir/mbedtls" archive --prefix=mbedtls/ "$tls" LICENSE include library | tar -xf -
export GIT_CEILING_DIRECTORIES
GIT_CEILING_DIRECTORIES=$(dirname "$PWD")
for patch in priming hash-length sky1emu snapshot volatile transport-test; do
    git apply --check --whitespace=error "$here/$patch.patch"
    git apply --whitespace=error "$here/$patch.patch"
done

# No inherited make overrides, binary DDR island, or incremental objects.
for policy in 0 1; do
    version=orion-b4f-t1-$policy
    # Truncated input fingerprint for a lab snapshot. Qualification separately
    # checks the complete resulting binary, including its linked version.
    id=$({
        printf '%s\n' "$pin" "$tls" "$version"
        cat "$here"/{priming,hash-length,snapshot,volatile}.patch
    } | sha256sum | cut -c1-32)
    bytes=$(printf '%s' "$id" | sed 's/../0x&,/g')
    env -i PATH="$PATH" LC_ALL=C make -s -C firmware/se -j4 O="../../out$policy" \
        SE_FW_VERSION="$version" ORION_INLINE="$policy" ORION_BUILD="${bytes%,}"
    printf 'Inline override %s, source %s\n' "$policy" "$id"
    if [[ "$policy" == 0 ]]; then
        digest=ddcc18e490a10a0c6992ed2ca458bfdfc7277773c45d9ba792adeab607dc7a7f
    else
        digest=6d718b0a6820f7ffb031c9ac060143bb67f3ced5b1cc2c628da69e9852acb255
    fi
    printf '%s  out%s/se_fw.bin\n' "$digest" "$policy" | sha256sum -c -
done
cargo build --manifest-path emu/Cargo.toml --release --locked --offline
for policy in 0 1; do
    emu/target/release/sky1emu arm-check "$PWD/out$policy/se_fw.elf"
done
