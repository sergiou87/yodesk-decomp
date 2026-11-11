#!/usr/bin/env python3
"""Rebuild English or Spanish YODESK.EXE with historical Visual C++ and Wine."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

sys.dont_write_bytecode = True
import native
from coff import parse_map, parse_object
from wine import WineRunner

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "scripts/build.json"


def load_config(version):
    config = json.loads(CONFIG.read_text())
    versions = config.pop("versions")
    if version not in versions:
        raise ValueError("Unknown executable version: " + version)
    config.update(versions[version])
    return config


def windows_path(path):
    text = str(Path(path).resolve())
    if any(char in text for char in '"\r\n\0'):
        raise ValueError("Windows paths cannot contain quotes, newlines or NUL")
    return "Z:" + text.replace("/", "\\")


def validate_toolchain(root, pins):
    for name, expected in pins.items():
        path = root / name
        if not path.is_file():
            raise ValueError("Missing toolchain file: " + str(path))
        if native.digest(path.read_bytes()) != expected:
            raise ValueError("Wrong toolchain file (SHA-256 mismatch): " + str(path))


def verify_executable(data, config):
    expected = config["executable"]
    actual = native.digest(data)
    if len(data) != expected["size"] or actual != expected["sha256"]:
        raise ValueError("Executable mismatch: %d bytes, SHA-256 %s; expected %d bytes, %s"
                         % (len(data), actual, expected["size"], expected["sha256"]))


class Runner:
    def __init__(self, directory, toolchain, compiler, wine, timeout, cc):
        self.directory = directory
        self.toolchain = toolchain
        self.compiler = compiler
        self.wine = wine
        self.timeout = timeout
        self.cc = cc
        self.prefix = directory / "WINE"
        self.sdk = WineRunner(
            directory, toolchain, str(wine), self.prefix,
            source_directory=directory / "SRC", workspace_directory=directory,
            fixed_clock_source=ROOT / "scripts/fixedclock.c", host_cc=str(cc))
        self.application = WineRunner(
            directory, toolchain, str(wine), self.prefix, binary_root=compiler,
            source_directory=directory / "SRC", workspace_directory=directory,
            fixed_clock_source=ROOT / "scripts/fixedclock.c", host_cc=str(cc))

    def prepare_workspace(self):
        self.sdk.prepare_workspace(timeout=self.timeout)
        self.application.prepare_workspace(timeout=self.timeout)

    def environment(self, application=False):
        return (self.application if application else self.sdk).environment()

    def run(self, tool, arguments, stem, application=False, fixed_time=None,
            executable=None, cwd=None):
        directory = cwd or self.directory
        runner = self.application if application else self.sdk
        return runner.run(
            tool, arguments, cwd=directory, response=directory / (stem + ".RSP"),
            log=directory / (stem + ".LOG"), timeout=self.timeout,
            response_file=tool != "CVTRES.EXE", fixed_time=fixed_time,
            executable=executable)


def prepare_runtime(runner, linker, config, dll_linker):
    directory = runner.directory / "LINKENV"
    directory.mkdir()
    needed = sorted(set(
        name for tool in ("LINK.EXE", "LIB.EXE", "MSPDB41.DLL")
        for name in native.imports(linker / "BIN" / tool, "MSVCRT40.DLL")))
    forwards = native.forwarders(runner.toolchain / "BIN/MSVCRT40.DLL")
    lines = ["LIBRARY MSVCRT40.DLL", "EXPORTS"]
    for name in needed:
        if name == "qsort":
            lines.append(name)
        elif forwards.get(name):
            lines.append('"%s" = %s' % (name, forwards[name]))
        else:
            raise ValueError("Missing genuine MSVCRT40 forwarder: " + name)
    definition, obj = directory / "QSORT.DEF", directory / "QSORT.OBJ"
    definition.write_text("\n".join(lines) + "\n")
    crt = runner.toolchain / "CRT/SRC"
    runner.run("CL.EXE", config["qsort_cflags"] + [
        "/I" + windows_path(crt), "/Fo" + windows_path(obj),
        windows_path(crt / "QSORT.C")], "QSORT")
    dll = directory / "MSVCRT40.DLL"
    subprocess.run([str(dll_linker), "-shared", "-e", "0", "--image-base", "0x10000000",
                    "-o", str(dll), str(definition), str(obj)],
                   check=True, capture_output=True)
    if set(native.forwarders(dll)) != set(needed):
        raise ValueError("Tool runtime exports differ from historical tool imports")
    for name in ("LINK.EXE", "LIB.EXE", "MSPDB41.DLL"):
        shutil.copyfile(linker / "BIN" / name, directory / name)
    return directory / "LINK.EXE"


def compile_sources(runner, config, assembler):
    source = runner.directory / "SRC"
    source.mkdir()
    for path in sorted((ROOT / "src").iterdir()):
        if (path.is_file() and path.suffix.upper() in (".CPP", ".H", ".INL", ".DEF", ".S")
                and path.name not in ("BMPMMX.H", "CPUPROBE.H")):
            shutil.copyfile(path, source / path.name)
    for name, expected in config["assembly_inputs"].items():
        if native.digest((source / name).read_bytes()) != expected:
            raise ValueError("Assembly consumer/support SHA-256 mismatch: " + name)
    for recipe in config["assembly"]:
        text = native.assemble(source / recipe["source"],
                               runner.directory / recipe["kind"], assembler, recipe)
        (source / recipe["header"]).write_text(text)
    flags = config["cflags"] + ["/D_SPANISH=" + str(config["spanish"])]

    def compile_unit(index_unit):
        index, unit = index_unit
        stem = Path(unit["source"]).stem
        directory = runner.directory / ("U%03d" % index)
        directory.mkdir()
        obj = directory / (stem + ".OBJ")
        options = list(flags)
        if unit["pch"]:
            options += ["/Yc" + unit["pch"], "/Fp" + stem + ".PCH"]
        if stem == "BMPCOPY":
            options += ["/FAs", "/Fa" + stem + ".ASM"]
        runner.run("CL.EXE", options + ["/Fo" + obj.name,
                   windows_path(source / unit["source"])], "CL", application=True, cwd=directory)
        if stem == "BMPCOPY":
            native.verify_frame(directory / (stem + ".ASM"), config["assembly"][0])
        return obj

    # Initialize this build's private prefix before concurrent compiler invocations.
    runner.prepare_workspace()
    runner.run("CL.EXE", ["/nologo", "/?"], "INIT")
    with ThreadPoolExecutor(max_workers=config["jobs"]) as pool:
        objects = list(pool.map(compile_unit, enumerate(config["units"])))
    return source, objects


def prepare_imports(runner, source, config):
    carrier = runner.directory / "WAVMIX.C"
    carrier_text = native.carrier_source((source / "WAVMIX.H").read_text(),
                                         (source / "WAVMIX.DEF").read_text())
    carrier.write_text(carrier_text)
    carrier_obj, library = runner.directory / "WAVMIX.OBJ", runner.directory / "WAVMIX32.LIB"
    runner.run("CL.EXE", ["/nologo", "/c", "/I" + windows_path(source),
               "/Fo" + windows_path(carrier_obj), windows_path(carrier)], "CARRIER")
    runner.run("LIB.EXE", ["/nologo", "/machine:I386",
               "/def:" + windows_path(source / "WAVMIX.DEF"),
               "/out:" + windows_path(library), windows_path(carrier_obj)], "IMPORTLIB")
    native.verify_import_archive(library.read_bytes(), 3 + carrier_text.count(" WINAPI "))
    order_source = runner.directory / "IMPORDER.CPP"
    order_source.write_text(native.import_order_source(config["import_order"]))
    order_obj = runner.directory / "IMPORDER.OBJ"
    runner.run("CL.EXE", config["cflags"] + ["/D_SPANISH=" + str(config["spanish"]),
               "/Fo" + windows_path(order_obj), windows_path(order_source)], "IMPORDER")
    definitions = parse_object(order_obj)
    if not definitions or any(not re_import_stub(name) for name in definitions):
        raise ValueError("Unexpected import-order object definition")
    return library, order_obj


def re_import_stub(name):
    return name.startswith("_ImportOrder") and name[12:].isdigit()


def publish(data, output):
    output.parent.mkdir(parents=True, exist_ok=True)
    stream = tempfile.NamedTemporaryFile(prefix=".yodesk-", dir=output.parent, delete=False)
    staged = Path(stream.name)
    try:
        with stream:
            stream.write(data)
            stream.flush()
        staged.replace(output)
    finally:
        staged.unlink(missing_ok=True)


def build(toolchain, compiler, wine, assembler, dll_linker, cc, version="en",
          original=None, output=None, jobs=4, timeout=600):
    config = load_config(version)
    config["jobs"] = jobs
    original = original or ROOT / config["original"]
    output = output or ROOT / config["output"]
    if original.resolve() == output.resolve():
        raise ValueError("Output must not overwrite the original executable")
    original_data = original.read_bytes()
    try:
        verify_executable(original_data, config)
    except ValueError as error:
        raise ValueError("Original %s: %s" % (original, error)) from error
    resources = native.extract_resources(original_data)
    if (len(resources) != config["resources"]["size"]
            or native.digest(resources) != config["resources"]["sha256"]):
        raise ValueError("Extracted Win32 resources mismatch")
    validate_toolchain(toolchain, config["toolchain"])
    if config.get("compiler_toolchain"):
        if compiler is None:
            raise ValueError("English requires --compiler-toolchain (Visual C++ 4.1)")
        validate_toolchain(compiler, config["compiler_toolchain"])
    else:
        compiler = toolchain
    scratch = ROOT / "tmp"
    scratch.mkdir(exist_ok=True)
    try:
        with tempfile.TemporaryDirectory(prefix="b-", dir=scratch) as temporary:
            directory = Path(temporary)
            runner = Runner(directory, toolchain, compiler, wine, timeout, cc)
            print("Compiling %d C++ translation units (%s)..." %
                  (len(config["units"]), version), flush=True)
            source, objects = compile_sources(runner, config, assembler)
            library, import_order = prepare_imports(runner, source, config)
            linker = prepare_runtime(runner, compiler, config, dll_linker)
            res, resource_obj = directory / "YODESK.RES", directory / "RESOURCE.OBJ"
            res.write_bytes(resources)
            runner.run("CVTRES.EXE", ["/nologo", "/machine:ix86", "/readonly",
                       "/out:" + windows_path(resource_obj), windows_path(res)], "CVTRES",
                       fixed_time=config["tool_clock"]["CVTRES.EXE"])
            estimate, order = directory / "ESTIMATE.OBJ", directory / "LINK.ORDER"
            estimate.write_bytes(native.relocation_estimate(config["relocation_estimate_fixups"]))
            order.write_bytes(("\r\n".join(
                name[1:] if name.startswith("_") else name
                for name in config["link_order"]) + "\r\n").encode("ascii"))
            exe, map_path = directory / "DESKADV.EXE", directory / "YODESK.MAP"
            print("Linking and verifying complete executable...", flush=True)
            runner.run("LINK.EXE", config["ldflags"] + [
                "/def:" + windows_path(source / "DESKADV.DEF"),
                "/out:" + windows_path(exe), "/map:" + windows_path(map_path),
                "/order:@" + windows_path(order),
            ] + ["/include:" + name for name in config["library_includes"]]
                + [windows_path(import_order), windows_path(estimate)]
                + [windows_path(path) for path in objects]
                + [windows_path(resource_obj), windows_path(library)]
                + [windows_path(toolchain / name) for name in config["libraries"]],
                "LINK", fixed_time=config["tool_clock"]["LINK.EXE"], executable=linker)
            symbols = parse_map(map_path)
            if ("_layout_relocation_estimate" in symbols
                    or any(re_import_stub(name) for name in symbols)):
                raise ValueError("Discarded link-order inputs survived /OPT:REF")
            data = exe.read_bytes()
            verify_executable(data, config)
            if data != original_data:
                raise ValueError("Rebuilt executable differs from original")
            publish(data, output)
            print("Verified %s (%d bytes)\nSHA-256: %s" %
                  (output, len(data), native.digest(data)))
    finally:
        try:
            scratch.rmdir()
        except OSError:
            # A concurrent build or user files may still occupy the scratch parent.
            pass


def executable(value, default):
    name = value or default
    path = shutil.which(name)
    if path is None:
        raise ValueError("Executable not found: " + name)
    return Path(path).resolve()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--toolchain", type=Path, default=os.environ.get("MSVC42"),
                        help="Visual C++ 4.2 MSDEV root (both versions)")
    parser.add_argument("--compiler-toolchain", type=Path, default=os.environ.get("MSVC41"),
                        help="Visual C++ 4.1 MSDEV root (English only)")
    parser.add_argument("--version", choices=("en", "es"), default="en")
    parser.add_argument("--original", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--wine", default=os.environ.get("WINE"))
    parser.add_argument("--assembler", default=os.environ.get("CLANG"),
                        help="Clang executable for real MMX/CPUID assembly")
    parser.add_argument("--dll-linker", default=os.environ.get("MINGW_LD"))
    parser.add_argument("--cc", default=os.environ.get("CC"),
                        help="Host C compiler for the process-local tool clock")
    parser.add_argument("--jobs", type=int, default=4)
    parser.add_argument("--timeout", type=int, default=600)
    args = parser.parse_args()
    if not args.toolchain:
        parser.error("provide --toolchain PATH or set MSVC42")
    if args.jobs < 1 or args.timeout < 1:
        parser.error("--jobs and --timeout must be positive")
    try:
        build(args.toolchain.resolve(),
              args.compiler_toolchain.resolve() if args.compiler_toolchain else None,
              executable(args.wine, "wine"), executable(args.assembler, "clang"),
              executable(args.dll_linker, "i686-w64-mingw32-ld"),
              executable(args.cc, "cc"), args.version,
              args.original.resolve() if args.original else None,
              args.output.resolve() if args.output else None, args.jobs, args.timeout)
    except subprocess.CalledProcessError as error:
        print("Build failed: %s\n%s" %
              (error, (error.stderr or b"").decode(errors="replace")), file=sys.stderr)
        return 1
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as error:
        print("Build failed: " + str(error), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Build interrupted.", file=sys.stderr)
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
