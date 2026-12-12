# Vendored: Open SubSpace ship kit

These files are copied unchanged from `tools/ship-kit` in `subspace-foundation/oss-client`, at commit
`f306325f6484dbb90cb8b92cb58f30ea3fcdd498`. The worker's `render` kind runs `shipkit.py` in Blender to
turn a 3D model into a ship sheet (and a roll sheet); `shipkit.py` imports `shipsheet.py` from this folder.
`examples/test-fighter.glb` is the kit's own test fighter (it builds it with `--make-test-ship`), which the
render tests draw. Its licence is CC0: the kit's README (`tools/ship-kit/README.md`, "Files") says it is
"free to use (CC0)". The kit's prompt and provider files are not vendored: the worker never passes `--prompt` or `--pack`, the
only paths that import them.

## Licence

Copyright (c) 2026 The Open SubSpace contributors.

These files are licensed under the GNU General Public License, version 2 or (at your option) any later
version (`SPDX-License-Identifier: GPL-2.0-or-later`), as is oss-client, where they come from. The
licence's full text is in [`COPYING`](COPYING), copied from oss-client's `LICENSE`. The notice is kept
here, not in the files, so they stay byte-for-byte the upstream ones.

## Updating them

Don't edit them here. Change them in oss-client, then copy them again and update the commit above and the
hashes below. `tests/test_render.py` checks these hashes.

| File | SHA-256 |
|---|---|
| `shipkit.py` | `6bc30b5529123e2218775ed6e060673b3a7649accc59a368cd8fc633388f7298` |
| `shipsheet.py` | `f222037c2a688013b494be1587e7731b6b6962f7e69902898e20a6195a465562` |
| `examples/test-fighter.glb` | `18e1baadd2304754557f4039ec1b99d3628cd4e703fb4ef6803c9da19f7fee8b` |
