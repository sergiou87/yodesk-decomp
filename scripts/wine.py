"""Run release tools in a private, reproducible short-drive Wine workspace."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Iterable


DEFAULT_WINE = "wine"
DEFAULT_TOOLCHAIN = "tools/MSVC42Pro/MSDEV"
COMPILER_TOOLS = ("CL.EXE", "C1.EXE", "C1XX.EXE", "C2.EXE", "MSPDB41.DLL")
FIXED_CLOCK_SOURCE = "scripts/fixedclock.c"
SDK_ROOT = Path("/Library/Developer/CommandLineTools/SDKs")


class WineError(RuntimeError):
    pass


def windows_path(path: str | Path) -> str:
    """Address a host file through Wine's Z: drive, including paths with spaces."""
    value = str(Path(path).resolve())
    if any(character in value for character in ('"', "\r", "\n", "\0")):
        raise ValueError("unsupported character in Windows path")
    return "Z:" + value.replace("/", "\\")


def write_response(path: Path, arguments: Iterable[str]) -> None:
    """Write VC4-compatible CRT quoting, one argument per response-file line."""
    lines = []
    for argument in arguments:
        if any(character in argument for character in ("\r", "\n", "\0")):
            raise ValueError("response-file arguments cannot contain newlines or NUL")
        lines.append(subprocess.list2cmdline([argument]))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(("\r\n".join(lines) + "\r\n").encode("cp1252"))


class WineRunner:
    def __init__(
        self,
        root: Path,
        toolchain_root: Path,
        wine: str = DEFAULT_WINE,
        prefix: Path | None = None,
        *,
        binary_root: Path | None = None,
        source_directory: Path | None = None,
        workspace_directory: Path | None = None,
        fixed_clock_source: Path | None = None,
        host_cc: str = "cc",
    ) -> None:
        self.root = root.resolve()
        self.toolchain_root = toolchain_root.resolve()
        self.binary_root = (binary_root or self.toolchain_root).resolve()
        self.wine = str(Path(shutil.which(wine) or wine).expanduser().absolute())
        self.prefix = (prefix or self.root / "tmp/wine").resolve()
        self.source_directory = (source_directory or self.root / "src").resolve()
        self.workspace = (workspace_directory or self.root / "build/native").resolve()
        self.fixed_clock_source = fixed_clock_source or self.root / FIXED_CLOCK_SOURCE
        self.host_cc = host_cc
        self.workspace_ready = False
        if not Path(self.wine).is_file():
            raise WineError(f"Wine executable not found: {self.wine}")
        self.scratch = self.root / "tmp/wine-runtime"
        self.scratch.mkdir(parents=True, exist_ok=True)
        self.windows_scratch = self.root / "tmp/wine-temp"
        self.windows_scratch.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _bind(path: Path, target: Path) -> None:
        if path.is_symlink():
            if path.resolve() != target.resolve():
                raise WineError(f"refusing to replace another workspace binding: {path}")
        elif path.exists():
            if path.resolve() != target.resolve():
                raise WineError(f"workspace binding is not an owned symlink: {path}")
        else:
            path.symlink_to(target, target_is_directory=True)

    def prepare_workspace(self, *, timeout: float = 600) -> None:
        """Use ordinary short drives and a real Windows temp setting, not host paths."""
        self.workspace.mkdir(parents=True, exist_ok=True)
        if not self.source_directory.is_dir():
            raise WineError(f"source directory not found: {self.source_directory}")

        def invoke(arguments: list[str], name: str) -> None:
            try:
                result = subprocess.run(
                    [self.wine, *arguments], cwd=self.root,
                    env=self.environment(toolchain=False),
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    timeout=timeout, check=False,
                )
            except (OSError, subprocess.TimeoutExpired) as error:
                raise WineError(f"Wine workspace setup could not complete: {error}") from error
            log = self.scratch / name
            log.write_bytes(result.stdout)
            if result.returncode:
                raise WineError(
                    f"Wine workspace setup failed; see {log}\n"
                    + result.stdout.decode("cp1252", errors="replace")[-6000:])

        if not (self.prefix / "dosdevices").is_dir():
            invoke(["wineboot.exe", "--init"], "wineboot.log")
        devices = self.prefix / "dosdevices"
        if not devices.is_dir():
            raise WineError("Wine did not create its private drive namespace")
        self._bind(self.workspace / "SRC", self.source_directory)
        self._bind(devices / "s:", self.workspace)
        self._bind(devices / "t:", self.toolchain_root)
        if self.binary_root != self.toolchain_root:
            self._bind(devices / "u:", self.binary_root)
        self.workspace_ready = True
        # Wine's registry environment overrides Unix TMP/TEMP, even for CL's
        # child passes. Set the private Windows environment, not the host clock.
        for variable in ("TMP", "TEMP"):
            invoke(["reg.exe", "add", r"HKCU\Environment", "/v", variable,
                    "/t", "REG_SZ", "/d", "S:\\", "/f"],
                   "registry-" + variable.lower() + ".log")

    def translate(self, argument: str) -> str:
        if not self.workspace_ready:
            return argument
        mappings = [
            (self.source_directory, r"S:\SRC"),
            (self.workspace, "S:"),
            (self.toolchain_root, "T:"),
        ]
        if self.binary_root != self.toolchain_root:
            mappings.append((self.binary_root, "U:"))
        for directory, drive in sorted(mappings, key=lambda item: len(str(item[0])), reverse=True):
            physical = windows_path(directory)
            argument = argument.replace(physical + "\\", drive + "\\")
            if argument.endswith(physical):
                argument = argument[:-len(physical)] + drive + "\\"
        return argument

    def logical_path(self, path: Path) -> str:
        return self.translate(windows_path(path))

    def fixed_clock_library(self) -> Path:
        """Compile the user-approved realtime-clock interposer for one Wine tool process."""
        source = self.fixed_clock_source
        digest = hashlib.sha256(source.read_bytes()).hexdigest()
        library = self.scratch / f"fixedclock-{digest[:16]}.dylib"
        if library.is_file():
            return library
        sysroots = [None] + sorted(SDK_ROOT.glob("MacOSX[0-9]*.sdk"), reverse=True)
        errors = []
        for sysroot in sysroots:
            partial = library.with_suffix(".tmp")
            command = [self.host_cc, "-arch", "x86_64", "-dynamiclib", "-O2",
                       "-mmacosx-version-min=11.0", "-o", str(partial), str(source)]
            if sysroot is not None:
                command[1:1] = ["-isysroot", str(sysroot)]
            result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            if result.returncode == 0 and partial.is_file():
                os.replace(partial, library)
                return library
            partial.unlink(missing_ok=True)
            errors.append(result.stdout.decode(errors="replace")[-400:])
        raise WineError("could not compile the fixed-clock interposer:\n" + "\n".join(errors))

    def clock_environment(self) -> dict[str, str]:
        if sys.platform == "darwin":
            return {"DYLD_INSERT_LIBRARIES": str(self.fixed_clock_library())}
        if not sys.platform.startswith("linux"):
            raise WineError("the fixed tool clock supports macOS and Linux")
        source = self.fixed_clock_source
        digest = hashlib.sha256(source.read_bytes()).hexdigest()
        libraries = []
        for bits in (64, 32):
            library = self.scratch / f"fixedclock-{digest[:16]}-{bits}.so"
            if not library.is_file():
                partial = library.with_suffix(".tmp")
                result = subprocess.run(
                    [self.host_cc, f"-m{bits}", "-shared", "-fPIC", "-O2",
                     "-o", str(partial), str(source), "-ldl"],
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, check=False)
                if result.returncode or not partial.is_file():
                    partial.unlink(missing_ok=True)
                    raise WineError("could not compile the fixed-clock interposer:\n"
                                    + result.stdout.decode(errors="replace")[-6000:])
                os.replace(partial, library)
            libraries.append(str(library))
        return {"LD_PRELOAD": ":".join(libraries)}

    def environment(self, *, toolchain: bool = True) -> dict[str, str]:
        environment = os.environ.copy()
        # Wine's own programs must not load the SDK's old CRT DLLs. Let Wine
        # manage Unix temp storage independently from Windows TMP/TEMP.
        for name in ("WINEPATH", "INCLUDE", "LIB", "TMP", "TEMP", "TMPDIR"):
            environment.pop(name, None)
        environment.update(
            WINEPREFIX=str(self.prefix),
            WINEDEBUG="-all",
            WINEDLLOVERRIDES="msvcrt,msvcirt=b",
        )
        binaries = list(dict.fromkeys([self.binary_root / "BIN", self.toolchain_root / "BIN"]))
        if toolchain:
            environment.update(
                WINEDLLOVERRIDES="msvcrt,msvcirt=b;msvcrt40=n,b",
                WINEPATH=";".join(self.logical_path(path) for path in binaries),
                PATH=os.pathsep.join(str(path) for path in binaries) + os.pathsep
                     + environment.get("PATH", ""),
                INCLUDE=";".join(
                    self.logical_path(self.toolchain_root / name)
                    for name in ("MFC/INCLUDE", "INCLUDE")
                ),
                LIB=";".join(
                    self.logical_path(self.toolchain_root / name)
                    for name in ("MFC/LIB", "LIB")
                ),
                TMP="S:\\" if self.workspace_ready else windows_path(self.windows_scratch),
                TEMP="S:\\" if self.workspace_ready else windows_path(self.windows_scratch),
            )
        # Do not let the host's CL/LINK variables silently add compiler options.
        for name in list(environment):
            if name.upper() in ("CL", "_CL_", "LINK", "_LINK_"):
                del environment[name]
        return environment

    def run(
        self,
        tool: str,
        arguments: Iterable[str],
        *,
        cwd: Path,
        response: Path,
        log: Path,
        timeout: float = 600,
        response_file: bool = True,
        fixed_time: int | None = None,
        executable: Path | None = None,
    ) -> str:
        executable = executable or self.binary_root / "BIN" / tool
        if fixed_time is not None and tool not in ("LINK.EXE", "CVTRES.EXE"):
            raise WineError("only LINK and CVTRES may use the fixed clock")
        if not executable.is_file():
            raise WineError(f"tool not found: {executable}")
        arguments = [self.translate(argument) for argument in arguments]
        write_response(response, arguments)
        command = [self.wine, self.logical_path(executable)] + (
            ["@" + self.logical_path(response)] if response_file else arguments
        )
        environment = self.environment()
        if fixed_time is not None:
            # User-approved for CVTRES/LINK only: freeze this tool's Wine realtime clock.
            environment.update(
                **self.clock_environment(),
                YODESK_FIXED_UNIX_TIME=str(int(fixed_time)),
                YODESK_FIXED_IMAGE=tool,
            )
        try:
            result = subprocess.run(
                command,
                cwd=cwd,
                env=environment,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                timeout=timeout,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            output = getattr(error, "stdout", None) or b""
            log.parent.mkdir(parents=True, exist_ok=True)
            log.write_bytes(output + f"\n{error}\n".encode("utf-8"))
            raise WineError(f"{tool} could not complete; see {log}: {error}") from error
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_bytes(result.stdout)
        output = result.stdout.decode("cp1252", errors="replace")
        if result.returncode:
            raise WineError(
                f"{tool} exited {result.returncode}; see {log}\n{output[-6000:]}"
            )
        return output
