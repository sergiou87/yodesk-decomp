# Star Wars: Yoda Stories

A **byte-for-byte matching decompilation** of *Star Wars: Yoda Stories*,
released in 1997 by LucasArts (Lucasfilm Games LLC).

The shared reconstructed C++ sources build both the English and Spanish releases
of the original 32-bit Windows executable, `YODESK.EXE`, using historical
Microsoft Visual C++ and static MFC libraries. This is not a modern port, a
gameplay rewrite, or the original developers' recovered source code. Source
organization and names are reconstructed; original behavior, including bugs
and compiler-sensitive constructs, is preserved.

Shared engine filenames and reconstructed identifiers follow the vocabulary of
*Indiana Jones and His Desktop Adventures* in
[sergiou87/indydesk-decomp](https://github.com/sergiou87/indydesk-decomp), the earlier engine.

## Building

Install Python 3.9 or later, Wine, Clang, a host C compiler, and the MinGW i686
GNU linker. Provide Visual C++ 4.2, Visual C++ 4.1 for English application
compilation/linking, and a privately obtained original executable:

```sh
python3 scripts/build.py --toolchain /path/to/VC42/MSDEV \
  --compiler-toolchain /path/to/VC41/MSDEV --original /path/to/english/YODESK.EXE
```

For Spanish:

```sh
python3 scripts/build.py --toolchain /path/to/VC42/MSDEV \
  --version es --original /path/to/spanish/YODESK.EXE
```

See [BUILD.md](BUILD.md) for toolchain setup, Wine options, and GitHub Actions.
No Python packages or research repository are required. The original executable
supplies embedded resources only; its size and SHA-256 are verified before use.
Alternatively, place originals in ignored `original-game/YODESK.EXE` (English)
and `original-game-spa/YODESK.EXE` (Spanish).

English (`--version en`) is the default. Output is written only after size,
SHA-256, and full byte equality with the selected original pass:

| Release | Output | Bytes | SHA-256 |
| --- | --- | ---: | --- |
| English | `build/YODESK.EXE` | 454,656 | `4d9876339d494cab141c3f4178f37a2725d178e41c7785887c84d021a8e695e7` |
| Spanish | `build/spanish/YODESK.EXE` | 456,704 | `366f313b4153385c78d37136c88ee53478ebb5412f9d640d61760f8c0e8666e9` |

## Repository contents

- [src/](src/): shared C++ translation units, headers, implementation includes,
  human-authored MMX/CPUID assembly, and Windows module/import definitions.
  Original embedded resources are not included.
- [scripts/](scripts/): standalone build driver, native-format helpers,
  process-local tool clock, build configuration, and regression tests.
- [.github/workflows/build.yml](.github/workflows/build.yml): compile and verify
  both releases using private inputs, without uploading executables.

Historical Microsoft tools compile and link the game and its genuine SDK,
CRT, and MFC libraries. Modern tools stage files, assemble the small original
MMX/CPUID fragments, reproduce the linker's historical `qsort` environment,
declare native link ordering, and verify the complete result. No compiler
objects or executable bytes are patched. Build-only discarded inputs preserve
import ordering and relocation allocation; they contribute no linked code or
data. There are no placeholder function bodies, trap reservations, disassembly listings, research inventories,
progress trackers, compiler binaries, or bundled game executables.

Each build uses a fresh Wine prefix with ordinary short drive aliases and
per-unit working directories. Windows TMP/TEMP are configured inside that
private prefix so compiler passes do not inherit user-profile temp paths.
No research checkout paths or historical path lengths are required.

Embedded resources are extracted into temporary storage and never committed.
Full executables include original assets and are not published as artifacts
or releases by this repository's workflows.

## Running

Use the rebuilt executable with data and support files from your own game
installation for the same language, including `YODESK.DTA` and `WAVMIX32.DLL`.
Those files are not included and are not build inputs. Run it in a compatible
32-bit Windows environment, such as Windows 95, or a suitable compatibility
environment. Building under Wine does not itself test gameplay.

## Credits and rights

Star Wars: Yoda Stories was created by LucasArts. Star Wars, the original game,
and its embedded resources remain the property of their respective rights
holders. Microsoft compiler tools, SDK headers, MFC, and runtime libraries
retain their respective rights and are not distributed in this repository.

This is an unofficial source reconstruction, not a claim of authorship of the
original game or an endorsement by Lucasfilm, LucasArts, Disney, or Microsoft.

## Special thanks

- [@shinyquagsire23](https://github.com/shinyquagsire23) for his work on his own
  decompilation project of this game,
  [shinyquagsire23/Yodecomp](https://github.com/shinyquagsire23/Yodecomp/),
  which was used at certain points of **yodesk-decomp** to get a matching
  decompilation of some functions and saving many hours of work.
