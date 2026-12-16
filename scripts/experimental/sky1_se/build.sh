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
for patch in priming hash-length sky1emu; do
    git apply --check --whitespace=error "$here/$patch.patch"
    git apply --whitespace=error "$here/$patch.patch"
done

# No inherited make overrides, binary DDR island, or incremental objects.
env -i PATH="$PATH" LC_ALL=C make -s -C firmware/se -j4 O=../../out SE_FW_VERSION=orion-b4f-p1
echo '9c011e38c4eb8cea8a2881aa757534ae1f5a14d7657b9ec00aee3a5a81edc61f  out/se_fw.bin' | sha256sum -c -
cargo build --manifest-path emu/Cargo.toml --release --locked --offline
emu/target/release/sky1emu arm-check "$PWD/out/se_fw.elf"
