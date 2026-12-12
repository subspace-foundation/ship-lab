#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-only
# Installs the pinned Blender release for the render kinds, checked against blender.org's SHA-256.
#
#   deploy/install-blender.sh DIR     -> DIR/blender-<version>-linux-x64/blender (its path is printed last)
#
# The download is kept in DIR and checked again on every run, so a cached copy is used only if it still
# matches. To move to another release, change both lines below (the SHA-256 from blender.org's
# blender-<version>.sha256) and run the tests with it.
set -eu

VERSION=5.3.0
SHA256=dacb8264197a3f7fda6001285a5a506fc97ee943881261c2c3bd63c882f22e05  # blender-5.3.0-linux-x64.tar.xz

dir=${1:?usage: install-blender.sh DIR}
file=blender-$VERSION-linux-x64.tar.xz
url=https://download.blender.org/release/Blender${VERSION%.*}/$file
mkdir -p "$dir"
cd "$dir"

ok() { echo "$SHA256  $file" | sha256sum -c --status - 2>/dev/null; }

if [ ! -f "$file" ] || ! ok; then
  rm -f "$file" "$file.part"
  curl --fail --location --silent --show-error --proto '=https' --tlsv1.2 -o "$file.part" "$url"
  mv "$file.part" "$file"
fi
if ! ok; then
  echo "install-blender: $file doesn't match the pinned SHA-256; removed" >&2
  rm -f "$file"
  exit 1
fi
rm -rf "blender-$VERSION-linux-x64"
tar -xJf "$file"
"$PWD/blender-$VERSION-linux-x64/blender" --version | head -n 1 >&2
echo "$PWD/blender-$VERSION-linux-x64/blender"
