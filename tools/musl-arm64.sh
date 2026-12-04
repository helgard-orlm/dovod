#!/bin/sh
# Build musl (the small C library) for 64-bit ARM into ~/.local/musl-arm64, so that
# `dovod build FILE --target linux-arm64` can make one static file for any ARM64 Linux.
# Needs the ARM cross compiler: apt install gcc-aarch64-linux-gnu. About a minute; no root.
# The sources are unpacked under ~/.cache/dovod (kept; safe to delete by hand).
set -e
V=1.2.5
SHA=a9a118bbe84d8764da0ea0d28b3ab3fae8477fc7e4085d90102b8596fc7c75e4
PREFIX="$HOME/.local/musl-arm64"
W="${XDG_CACHE_HOME:-$HOME/.cache}/dovod/musl-arm64-build"
mkdir -p "$W"
cd "$W"
[ -f "musl-$V.tar.gz" ] || curl -fsSLO "https://musl.libc.org/releases/musl-$V.tar.gz"
echo "$SHA  musl-$V.tar.gz" | sha256sum -c -
tar xzf "musl-$V.tar.gz"
cd "musl-$V"
./configure --target=aarch64-linux-gnu --prefix="$PREFIX" --syslibdir="$PREFIX/lib" CROSS_COMPILE=aarch64-linux-gnu- >/dev/null
make -j"$(nproc)" >/dev/null
make install >/dev/null
echo "ready: $PREFIX/bin/musl-gcc (dovod finds it there)"
