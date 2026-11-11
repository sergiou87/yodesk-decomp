# Building Star Wars: Yoda Stories

## Requirements

- Python 3.9 or later. Only the standard library is used.
- Wine capable of running 32-bit Windows tools. The matching builds were
  verified with Wine 11.18 on macOS.
- Clang with the `i686-pc-windows-msvc` assembler target.
- A host C compiler (`cc`), for the process-local timestamp helper.
- GNU MinGW i686 linker, `i686-w64-mingw32-ld`, for a private tool-runtime DLL.
- A privately obtained supported English or Spanish `YODESK.EXE`.
- Microsoft Visual C++ **4.2** (`MSDEV/` root), with its SDK headers,
  static MFC library `NAFXCW.LIB`, static CRT `LIBCMT.LIB`, import libraries,
  native build tools, and `CRT/SRC/QSORT.C` plus its private headers.
- For English only, Microsoft Visual C++ **4.1** (`MSDEV/` root), supplying
  CL/C1/C1XX/C2, LINK 3.10, LIB, and MSPDB41.

Select each `MSDEV/` directory, containing uppercase `BIN/`, `INCLUDE/`, `LIB/`,
`MFC/`, and (for 4.2) `CRT/`. Installations are read, never modified.
Exact required files and SHA-256 hashes are in
[scripts/build.json](scripts/build.json). Other distributions and modern
compilers are not interchangeable with these historical tools.

English uses VC4.1 for application compilation and final linking, but the
VC4.2 SDK, static MFC/CRT libraries, CVTRES, and import-library producer.
Spanish uses VC4.2 throughout. Giving English the VC4.1 SDK/libraries instead
does not reproduce its original executable.

### Host setup

On macOS, install compatible Wine and Clang/Command Line Tools. Homebrew's
`mingw-w64` supplies the i686 linker:

```sh
brew install mingw-w64
```

On Ubuntu 24.04, enable 32-bit Wine and install both host compiler ABIs:

```sh
sudo dpkg --add-architecture i386
sudo apt-get update
sudo apt-get install --no-install-recommends -y \
  wine wine64 wine32:i386 gcc-multilib clang binutils-mingw-w64-i686 xvfb xauth
```

The Linux path and these packages are also used by GitHub Actions. Its complete
EXE comparison remains the authority for each build environment.

## One-command builds

English is the default:

```sh
python3 scripts/build.py --toolchain /path/to/VC42/MSDEV \
  --compiler-toolchain /path/to/VC41/MSDEV \
  --original /path/to/english/YODESK.EXE
```

Spanish:

```sh
python3 scripts/build.py --toolchain /path/to/VC42/MSDEV \
  --version es --original /path/to/spanish/YODESK.EXE
```

Without `--original`, use ignored `original-game/YODESK.EXE` for English or
`original-game-spa/YODESK.EXE` for Spanish. The selected original must match
the selected version; another language or modified release is rejected
before compilation.

`MSVC42`, `MSVC41`, `WINE`, `CLANG`, `MINGW_LD`, and `CC` environment variables
can replace their corresponding arguments:

| Argument | Default |
| --- | --- |
| `--wine PATH` | `wine` from `PATH` |
| `--assembler PATH` | `clang` from `PATH` |
| `--dll-linker PATH` | `i686-w64-mingw32-ld` from `PATH` |
| `--cc PATH` | `cc` from `PATH` |
| `--jobs N` | 4 concurrent application compilations |
| `--timeout SECONDS` | 600 seconds per Windows tool invocation |
| `--output PATH` | `build/YODESK.EXE` or `build/spanish/YODESK.EXE` |

For example, select a Wine executable outside `PATH` on macOS:

```sh
python3 scripts/build.py --toolchain /path/to/VC42/MSDEV \
  --compiler-toolchain /path/to/VC41/MSDEV \
  --wine "/path/to/Wine Devel.app/Contents/Resources/wine/bin/wine"
```

The script can be invoked from any working directory. Default original/output
paths are relative to the repository; explicit relative arguments are relative
to the current directory. Each build uses fresh temporary sources, objects,
PCH files, logs, resources, and a private Wine prefix under ignored `tmp/`.
They are removed after success, failure, or ordinary keyboard interruption.
An existing output is replaced atomically only by a verified match. The
original is never modified.

## Build steps

1. Verify the selected original's complete size and SHA-256, extract its
   resources, and verify the resource-only input's size and SHA-256.
2. Verify required toolchain files against their recorded SHA-256 hashes.
3. Assemble the human-authored MMX and CPUID fragments with Clang. Generate
   VC4-compatible include macros from the complete native assembler output.
   The fragment objects are not linked independently.
4. Compile all application units from scratch: 22 for English, 23 for Spanish.
   Fresh per-unit precompiled headers preserve compiler-generated ordering.
   Check the compiler-owned MMX stack local against the actual assembly listing.
5. Produce the WaveMix import library with genuine CL/LIB and authored
   `WAVMIX.H`/`WAVMIX.DEF`. Its temporary symbol carrier is never linked or archived.
   The original WaveMix DLL is not required for building.
6. Compile the supplied Microsoft `QSORT.C` into a private `MSVCRT40.DLL`
   beside unmodified LINK/LIB/MSPDB41 copies. Forward the tools' other runtime
   imports as specified by the supplied genuine MSVCRT40 DLL.
7. Convert the extracted Win32 `.RES` into a resource object with CVTRES.
8. Link complete, unchanged native objects and genuine libraries with symbolic
   ordering, original module metadata, and the selected timestamp/stack profile.
9. Verify complete output size, SHA-256, and byte equality against the selected
   original before writing local output.

Original application machine code and data sections are never build templates
or patch inputs. There is no object cache, executable repair, scoring system,
or placeholder code.

### Compiler and linker settings

Application flags are:

```text
/nologo /c /MT /O2 /GX /Gy /DNDEBUG /D_WINDOWS /DWIN32 /D_SPANISH=0
```

Spanish selects `/D_SPANISH=1`. Shared source branches preserve release-specific
tile layout, text handling, declaration context, and translation-unit boundaries.
English compiles `ITEMS.CPP` separately and includes the conversation/paint
metadata family through `SPEECH.CPP`; Spanish keeps its original separate units.
Do not normalize source formatting or remove unused declarations/functions:
historical compiler ordering and allocation depend on that context.

Per-unit `/Yc` PCH profiles and complete linker options are recorded in
`scripts/build.json`. Native LINK uses a Windows 4.0 subsystem, fixed image base,
nonincremental linking, no PDB, and `/OPT:REF`. [src/DESKADV.DEF](src/DESKADV.DEF)
retains the original internal module name, description, stack, and heap metadata.
The native output is named `DESKADV.EXE` during linking and copied unchanged
to `YODESK.EXE` only after verification.

Symbolic `/INCLUDE` and `/ORDER` settings preserve library and function ordering.
Unreferenced `/Gy` import-order functions pull import members in the historical
order, then are discarded by `/OPT:REF`. A separate discarded COMDAT supplies
614 (Spanish) or 621 (English) input DIR32 fixups to reproduce LINK's relocation
allocation. It contains zero addends, no instructions, and is never retained
in the executable. The build checks that neither discarded input survives.
These are reconstructed build metadata, not recovered original project files.
No compiler-produced object is edited and no code addresses are forced.

### Wine fidelity

The builder creates a fresh private Wine prefix and maps staged sources to
`S:\SRC`, per-unit working directories to `S:\U000`, `S:\U001`, and so on,
the VC4.2 SDK to `T:`, and the separate English compiler to `U:`.
Objects and PCH files use ordinary local filenames.

Windows `TMP` and `TEMP` are set to `S:\` in that prefix's `HKCU\Environment`.
Wine's registry defaults override Unix TMP/TEMP and parent-shell settings;
the real compiler child processes must receive the private Windows setting.
Leaving user-profile paths in those inputs changed VC4.x SDK vtable ordering.
These ordinary short-drive conventions make the build independent of checkout
and installation locations. No historical path lengths are replayed or tuned.

Wine initialization and registry commands run without compiler DLL search paths.
Otherwise the SDK's old CRT DLLs can shadow Wine's system runtimes and prevent a
fresh prefix from loading `kernel32.dll`. Compiler/linker invocations use Wine's
builtin `msvcrt`/`msvcirt` and the supplied native MSVCRT40 wrapper. Unix `TMPDIR`
is left unset for Wine to manage; Windows TMP/TEMP remain explicitly configured
inside the private prefix.

Wine's `qsort` differs from the Microsoft runtime used by the original linker.
The private tool-runtime DLL supplies the genuine SDK's `QSORT.C` implementation,
preserving equal-key import ordering. This DLL supports the build tools only;
it is not shipped with, or linked into, the game.

[scripts/fixedclock.c](scripts/fixedclock.c) reproduces the original PE and
resource-directory timestamps by interposing realtime clock reads in the
selected CVTRES/LINK Wine process only. It never changes the host clock,
monotonic clocks, other compiler tools, or executable bytes. macOS uses
`DYLD_INSERT_LIBRARIES`; Linux uses 32-bit and 64-bit `LD_PRELOAD` libraries.
Linux loaders may log that they ignored the library for the other ELF class.
The 32-bit helper covers both glibc time32 and time64 APIs used by Ubuntu Wine.
Both regular and coarse realtime clocks are covered; Wine 9 normally uses
`CLOCK_REALTIME_COARSE` for system timestamps. Monotonic clocks remain unchanged.
No system-wide time setting or executable postprocessing is used.

### Embedded resources

Each original supplies 127 embedded resources: cursors, icons, bitmaps, dialogs,
menus, string tables, accelerator tables, and version information. The builder
traverses the PE resource directory and writes a temporary standard Win32 `.RES`
with the original type/name/language identities and payloads, preserving payload
order and supplying canonical resource-file metadata. It does not copy an image
section or executable header. CVTRES rebuilds the native resource directory normally.

| Release | Extracted `.RES` bytes | SHA-256 |
| --- | ---: | --- |
| English | 52,588 | `f155f4a2c3ed17178fa63b46aa8c2dc23b08db62d958d44f4d484716607a51fe` |
| Spanish | 54,720 | `fd70fb1510d67e8f12687f604df65a80ebddcb0269a6dd5bd4ea5cdd9a43e543` |

Originals, extracted resources, toolchain files, and generated binaries are
private local inputs/outputs. They must not be committed or redistributed.
External game data and DLLs are needed to play, not to build.

## GitHub Actions

[Build and verify](.github/workflows/build.yml) runs on pushes to `main` and can
also run manually or as a reusable workflow. Its English/Spanish matrix runs
regression tests, builds under Wine on Ubuntu, and compares each complete
executable. It does not run the game, upload binaries/resources as artifacts,
cache private inputs, or publish releases.

### Compiler archives

Set repository Actions secrets **`MSVC42_ARCHIVE_URL`** and
**`MSVC41_ARCHIVE_URL`** to private HTTPS URLs serving gzip-compressed tar archives
without interactive authentication. Private signed URLs are suitable if they
remain valid when workflows run.

Each archive must contain its `MSDEV/` contents directly, with no enclosing
`MSDEV/` directory:

```text
BIN/
INCLUDE/
LIB/
MFC/INCLUDE/
MFC/LIB/
CRT/SRC/       # VC4.2 only
```

A VC4.1 archive needs only the BIN files pinned in `scripts/build.json`.
For complete installations:

```sh
tar -czf yodesk-msvc42.tar.gz -C /path/to/VC42/MSDEV BIN INCLUDE LIB MFC CRT
tar -czf yodesk-msvc41.tar.gz -C /path/to/VC41/MSDEV BIN
```

Upload and grant access only as permitted by the relevant licenses. Do not
commit archives or URLs. The workflow never caches or uploads these files.

### Original executables

Set these Actions secrets to private HTTPS URLs serving raw original EXEs,
not archives or HTML pages:

| Release | Secret | Bytes | SHA-256 |
| --- | --- | ---: | --- |
| English | `ORIGINAL_EXE_URL` | 454,656 | `4d9876339d494cab141c3f4178f37a2725d178e41c7785887c84d021a8e695e7` |
| Spanish | `SPANISH_ORIGINAL_EXE_URL` | 456,704 | `366f313b4153385c78d37136c88ee53478ebb5412f9d640d61760f8c0e8666e9` |

Only the English matrix job downloads the VC4.1 archive. Each job downloads
its selected original into runner temporary storage and rejects size or hash
mismatches. Keep URLs private; never commit them or print them in CI logs.

## Regression tests

```sh
python3 -B -m unittest discover -s scripts
```

These standard-library tests require no proprietary tools or originals.
Every full build separately verifies actual complete executable identity.

## Troubleshooting

**Missing toolchain file / SHA-256 mismatch:** select the supported MSDEV root
and retain uppercase paths. A different SDK/library/compiler revision is not
an interchangeable substitute.

**Missing original / original mismatch:** provide the supported original
with matching `--version en` or `--version es`. A modified executable or
download page cannot supply the private resources.

**Wine or host-tool failure:** errors include captured compiler/linker output.
Check the first diagnostic. Linux needs both Wine and host compiler ABIs;
macOS needs x86-64-capable Wine and Command Line Tools.

**No display on Linux:** use Xvfb as the workflow does:

```sh
xvfb-run --auto-servernum python3 scripts/build.py --toolchain /path/to/VC42/MSDEV \
  --compiler-toolchain /path/to/VC41/MSDEV
```

**Executable mismatch:** output is not published and an existing verified
output is preserved. Check source, exact toolchain pins, PCH profiles, native
ordering, and clock-helper support. Matching gameplay or selected functions
is not sufficient; the entire file must match its original size and SHA-256.
