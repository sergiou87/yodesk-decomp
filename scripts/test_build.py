import contextlib
import io
import os
import shutil
import sys
import time
from pathlib import Path
import struct
import tempfile
import unittest
import subprocess
import ast
from unittest import mock
from wine import WineError, WineRunner

import build
from coff import parse_object
import native


def resource_fixture(named=False):
    image = bytearray(1024)
    image[:2] = b"MZ"
    struct.pack_into("<I", image, 0x3c, 64)
    image[64:68] = b"PE\0\0"
    struct.pack_into("<HH", image, 68, 0x14c, 1)
    struct.pack_into("<H", image, 84, 224)
    struct.pack_into("<H", image, 88, 0x10b)
    struct.pack_into("<II", image, 88 + 112, 0x1000, 512)
    struct.pack_into("<8sIIII", image, 312, b".rsrc", 512, 0x1000, 512, 512)
    for row in (512, 544, 576):
        struct.pack_into("<H", image, row + 14, 1)
    if named:
        struct.pack_into("<HH", image, 512 + 12, 1, 0)
    struct.pack_into("<II", image, 528, 0x80000080 if named else 10, 0x80000020)
    struct.pack_into("<II", image, 560, 101, 0x80000040)
    struct.pack_into("<II", image, 592, 1033, 96)
    struct.pack_into("<4I", image, 608, 0x1100, 3, 0, 0)
    struct.pack_into("<H", image, 640, 4)
    image[642:650] = "WAVE".encode("utf-16le")
    image[768:771] = b"abc"
    return bytes(image)


class ResourceTests(unittest.TestCase):
    def test_numeric_resources_become_standard_win32_res(self):
        image = resource_fixture()
        self.assertEqual(native.resource_records(image), [((10, 101, 1033), b"abc")])
        null = struct.pack("<II4H IHHII", 0, 32, 0xffff, 0, 0xffff, 0, 0, 0, 0, 0, 0)
        resource = (struct.pack("<II4H IHHII", 3, 32, 0xffff, 10, 0xffff, 101,
                                0, 0x1030, 1033, 0, 0) + b"abc\0")
        self.assertEqual(native.extract_resources(image), null + resource)
        self.assertNotIn(b"MZ", native.extract_resources(image))

    def test_named_resources_preserve_utf16_identities(self):
        image = resource_fixture(named=True)
        self.assertEqual(native.resource_records(image), [(("WAVE", 101, 1033), b"abc")])
        extracted = native.extract_resources(image)
        self.assertIn("WAVE\0".encode("utf-16le"), extracted)
        self.assertEqual(struct.unpack_from("<II", extracted, 32), (3, 40))
        self.assertTrue(extracted.endswith(b"abc\0"))

    def test_res_preserves_payload_order_not_sorted_directory_order(self):
        image = bytearray(resource_fixture())
        struct.pack_into("<H", image, 544 + 14, 2)
        struct.pack_into("<II", image, 568, 102, 0x800000a0)
        struct.pack_into("<H", image, 672 + 14, 1)
        struct.pack_into("<II", image, 688, 1033, 192)
        struct.pack_into("<I", image, 608, 0x1104)
        struct.pack_into("<4I", image, 704, 0x1100, 3, 0, 0)
        image[772:775] = b"xyz"
        self.assertEqual(native.resource_records(bytes(image)),
                         [((10, 102, 1033), b"abc"), ((10, 101, 1033), b"xyz")])
        self.assertEqual(struct.unpack_from("<H", native.extract_resources(bytes(image)), 46)[0], 102)

    def test_rejects_bad_headers_bounds_cycles_and_metadata(self):
        original = resource_fixture()
        invalid = [b"", original[:63], original[:100], original[:700]]
        for offset, value in (
            (0, b"XX"), (64, b"NE\0\0"),
            (0x3c, struct.pack("<I", 2000)), (88, b"\x0b\x02"),
            (88 + 116, struct.pack("<I", 5000)),
            (528 + 4, struct.pack("<I", 0x80000000)),
            (592 + 4, struct.pack("<I", 0x80000000)),
            (608, struct.pack("<I", 0x2000)),
            (612, struct.pack("<I", 2000)),
            (616, struct.pack("<I", 1252)), (620, struct.pack("<I", 1)),
        ):
            image = bytearray(original)
            image[offset:offset + len(value)] = value
            invalid.append(bytes(image))
        for image in invalid:
            with self.subTest(size=len(image)), self.assertRaises(ValueError):
                native.extract_resources(image)

    def test_rejects_truncated_named_identifier(self):
        image = bytearray(resource_fixture(named=True))
        struct.pack_into("<H", image, 640, 1000)
        with self.assertRaises(ValueError):
            native.extract_resources(image)


class NativeInputTests(unittest.TestCase):
    def test_import_archive_never_contains_the_carrier(self):
        def member(name, data=b"synthetic import member"):
            header = ("%-16s%-12s%-6s%-6s%-8s%-10s`\n"
                      % (name, 0, 0, 0, 0, len(data))).encode("ascii")
            return header + data + (b"\n" if len(data) % 2 else b"")

        archive = b"!<arch>\n" + member("/") + 15 * member("WAVMIX32.dll/")
        native.verify_import_archive(archive, 15)
        for invalid in (archive + member("WAVMIX.OBJ/"), archive[:-1], b"not an archive"):
            with self.assertRaises(ValueError):
                native.verify_import_archive(invalid, 15)

    def test_unreviewed_assembly_source_is_rejected_before_assembly(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / "CPU.S"
            source.write_text("changed source\n")
            recipe = {"source_sha256": native.digest(b"reviewed source\n")}
            with mock.patch.object(native.subprocess, "run") as invoke:
                with self.assertRaisesRegex(ValueError, "Assembly source SHA-256 mismatch"):
                    native.assemble(source, root / "OUT", Path("clang"), recipe)
            invoke.assert_not_called()
            self.assertFalse((root / "OUT").exists())

    def test_relocation_estimate_is_only_discardable_zero_addends(self):
        for count in (1, 614, 621):
            with self.subTest(count=count), tempfile.TemporaryDirectory() as folder:
                data = native.relocation_estimate(count)
                path = Path(folder) / "ESTIMATE.OBJ"
                path.write_bytes(data)
                definitions = parse_object(path)
                self.assertEqual(set(definitions), {"_layout_relocation_estimate"})
                item = definitions["_layout_relocation_estimate"]
                self.assertEqual(bytes.fromhex(item["raw"]), b"\0" * (4 * count))
                self.assertEqual(len(item["relocations"]), count)
                self.assertTrue(all(r["type"] == 6 and r["symbol"] == ".text"
                                    for r in item["relocations"]))
                self.assertEqual(struct.unpack_from("<I", data, 56)[0] & 0x1000, 0x1000)
                symbol_offset = struct.unpack_from("<I", data, 8)[0]
                self.assertEqual(data[symbol_offset + 18 + 14], 2)  # COMDAT SELECT_ANY.
        for count in (0, -1, 65536, True):
            with self.assertRaises(ValueError):
                native.relocation_estimate(count)

    def test_import_order_uses_compiled_unreferenced_functions(self):
        text = native.import_order_source({"USER32.dll": ["_ShowWindow@8", "_wsprintfA"]})
        self.assertIn('extern "C" void __stdcall ShowWindow(int, int);', text)
        self.assertIn('extern "C" void __cdecl wsprintfA(...);', text)
        self.assertIn("ImportOrder000(void) { ShowWindow(0, 0); }", text)
        self.assertIn("ImportOrder001(void) { wsprintfA(); }", text)
        self.assertNotIn("__asm", text)
        for symbol in ("bad", "_Bad@3"):
            with self.assertRaises(ValueError):
                native.import_order_source({"DLL": [symbol]})

    def test_carrier_requires_one_authored_prototype_per_export(self):
        definition = "LIBRARY TEST\nEXPORTS\n    WaveMixPump\n"
        header = "void WINAPI WaveMixPump(void);"
        source = native.carrier_source(header, definition)
        self.assertIn("void WINAPI WaveMixPump(void) { }", source)
        for invalid in ("", header + header):
            with self.assertRaisesRegex(ValueError, "one WINAPI prototype"):
                native.carrier_source(invalid, definition)

    def test_carrier_covers_all_authored_wavemix_exports(self):
        root = build.ROOT / "src"
        source = native.carrier_source((root / "WAVMIX.H").read_text(),
                                       (root / "WAVMIX.DEF").read_text())
        self.assertEqual(source.count(" WINAPI "), 12)

    def test_frame_check_requires_real_initialized_64_bit_local(self):
        recipe = {"symbol": "?test", "local": "zeroMask", "frame_offset": -24}
        text = ("_zeroMask$ = -24\n?test PROC NEAR\nmov ebp, esp\n"
                "mov DWORD PTR _zeroMask$[ebp], 0\n"
                "mov DWORD PTR _zeroMask$[ebp+4], 0\n?test ENDP\n")
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "LISTING.ASM"
            path.write_text(text)
            native.verify_frame(path, recipe)
            for wrong in (text.replace("-24", "-16"),
                          text.replace("mov ebp, esp", ""),
                          text.replace("mov DWORD PTR _zeroMask$[ebp+4], 0", "")):
                path.write_text(wrong)
                with self.assertRaisesRegex(ValueError, "stack frame changed"):
                    native.verify_frame(path, recipe)


class BuildTests(unittest.TestCase):

    def test_versions_preserve_matching_native_recipes(self):
        en, es = build.load_config("en"), build.load_config("es")
        self.assertEqual(en["executable"], {
            "size": 454656,
            "sha256": "4d9876339d494cab141c3f4178f37a2725d178e41c7785887c84d021a8e695e7"})
        self.assertEqual(es["executable"], {
            "size": 456704,
            "sha256": "366f313b4153385c78d37136c88ee53478ebb5412f9d640d61760f8c0e8666e9"})
        self.assertEqual(len(en["units"]), 22)
        self.assertEqual(len(es["units"]), 23)
        self.assertNotEqual(en["original"], es["original"])
        self.assertNotEqual(en["output"], es["output"])
        self.assertEqual(en["spanish"], 0)
        self.assertEqual(es["spanish"], 1)
        self.assertIn("/stack:10240", en["ldflags"])
        self.assertNotIn("/stack:10240", es["ldflags"])
        self.assertEqual(en["relocation_estimate_fixups"], 621)
        self.assertEqual(es["relocation_estimate_fixups"], 614)
        self.assertNotIn("compiler_toolchain", es)
        for config in (en, es):
            self.assertEqual(config["resources"]["count"], 127)
            units = [u["source"] for u in config["units"]]
            self.assertEqual(len(units), len(set(units)))
            self.assertEqual(set(config["tool_clock"]), {"CVTRES.EXE", "LINK.EXE"})
            self.assertFalse(any(".DS_Store" in p for p in config["toolchain"]))
        with self.assertRaisesRegex(ValueError, "Unknown executable version"):
            build.load_config("invalid")

    def test_toolchain_requires_every_pinned_file(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            pins = {"CL.EXE": native.digest(b"compiler")}
            with self.assertRaisesRegex(ValueError, "Missing toolchain file"):
                build.validate_toolchain(root, pins)
            (root / "CL.EXE").write_bytes(b"wrong")
            with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
                build.validate_toolchain(root, pins)
            (root / "CL.EXE").write_bytes(b"compiler")
            build.validate_toolchain(root, pins)

    def test_executable_requires_size_and_complete_sha(self):
        config = {"executable": {"size": 3, "sha256": native.digest(b"exe")}}
        build.verify_executable(b"exe", config)
        for wrong in (b"bad", b"exe\0", b"ex"):
            with self.assertRaisesRegex(ValueError, "Executable mismatch"):
                build.verify_executable(wrong, config)
        config["executable"]["size"] = 4
        with self.assertRaises(ValueError):
            build.verify_executable(b"exe", config)

    def test_compile_profiles_and_generated_headers_are_temporary(self):
        headers = [build.ROOT / "src/BMPMMX.H", build.ROOT / "src/CPUPROBE.H"]
        before = {p: p.read_bytes() if p.exists() else None for p in headers}
        for version in ("en", "es"):
            with self.subTest(version=version), tempfile.TemporaryDirectory() as folder:
                runner = mock.Mock(directory=Path(folder))
                config = build.load_config(version)
                config["jobs"] = 2
                with mock.patch.object(native, "assemble", return_value="// generated\n"), \
                        mock.patch.object(native, "verify_frame") as frame:
                    source, objects = build.compile_sources(runner, config, Path("clang"))
                self.assertEqual(len(objects), len(config["units"]))
                self.assertTrue((source / "BMPMMX.H").is_file())
                self.assertTrue((source / "CPUPROBE.H").is_file())
                frame.assert_called_once()
                self.assertEqual(frame.call_args.args[0].name, "BMPCOPY.ASM")
                calls = runner.run.call_args_list[1:]
                for call in calls:
                    tool, flags, _ = call.args
                    self.assertEqual(tool, "CL.EXE")
                    self.assertIn("/D_SPANISH=" + str(config["spanish"]), flags)
                    self.assertTrue(call.kwargs["application"])
                    name = flags[-1].replace("\\", "/").rsplit("/", 1)[-1]
                    unit = next(u for u in config["units"] if u["source"] == name)
                    listings = [f[3:] for f in flags if f.startswith("/Fa")]
                    self.assertEqual(listings,
                                     ["BMPCOPY.ASM"] if name == "BMPCOPY.CPP" else [])
                    pch = [f for f in flags if f.startswith("/Yc")]
                    self.assertEqual(pch, ["/Yc" + unit["pch"]] if unit["pch"] else [])
                    self.assertEqual(call.kwargs["cwd"].name,
                                     "U%03d" % config["units"].index(unit))
                self.assertFalse(list(source.glob("*.RES")))
        self.assertEqual({p: p.read_bytes() if p.exists() else None for p in headers}, before)

    def test_assembly_consumer_bindings_are_checked_before_tools(self):
        with tempfile.TemporaryDirectory() as folder:
            runner = mock.Mock(directory=Path(folder))
            config = build.load_config("es")
            config["assembly_inputs"]["BMPCOPY.CPP"] = "0" * 64
            with mock.patch.object(native, "assemble") as assemble:
                with self.assertRaisesRegex(ValueError, "Assembly consumer/support SHA-256 mismatch"):
                    build.compile_sources(runner, config, Path("clang"))
            assemble.assert_not_called()
            runner.run.assert_not_called()
    def test_environment_isolates_wine_and_rejects_option_injection(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            wine = root / "fake-wine"
            wine.write_bytes(b"synthetic Wine executable")
            (root / "SDK/BIN").mkdir(parents=True)
            (root / "SDK/BIN/CL.EXE").write_bytes(b"synthetic compiler")
            runner = build.Runner(root, root / "SDK", root / "COMPILER",
                                  wine, 10, Path("cc"))
            with mock.patch.dict(os.environ, {"CL": "/bad", "_CL_": "/bad",
                                             "LINK": "/bad", "_LINK_": "/bad"}):
                env = runner.environment(application=True)
            for key in ("CL", "_CL_", "LINK", "_LINK_"):
                self.assertNotIn(key, env)
            self.assertEqual(env["WINEPREFIX"], str((root / "WINE").resolve()))
            self.assertTrue(env["WINEPATH"].startswith(build.windows_path(root / "COMPILER/BIN")))
            with self.assertRaisesRegex(WineError, "only LINK and CVTRES"):
                runner.run("CL.EXE", [], "BAD", fixed_time=1)
            with self.assertRaisesRegex(ValueError, "response-file arguments"):
                runner.run("CL.EXE", ["/bad\noption"], "BAD")

    def test_windows_path_rejects_injection_characters(self):
        for value in ('bad"path', "bad\npath", "bad\rpath", "bad\0path"):
            with self.assertRaises(ValueError):
                build.windows_path(Path(value))
        self.assertTrue(build.windows_path(Path("space path")).startswith("Z:"))

    def test_atomic_publication_preserves_output_on_failure(self):
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / "YODESK.EXE"
            output.write_bytes(b"old")
            with mock.patch.object(Path, "replace", side_effect=OSError("cannot publish")):
                with self.assertRaisesRegex(OSError, "cannot publish"):
                    build.publish(b"new", output)
            self.assertEqual(output.read_bytes(), b"old")
            self.assertEqual(list(output.parent.iterdir()), [output])
            build.publish(b"new", output)
            self.assertEqual(output.read_bytes(), b"new")

    def test_failed_build_cleans_temporary_inputs_and_preserves_output(self):
        original_data = resource_fixture()
        resources = native.extract_resources(original_data)
        config = build.load_config("es")
        config.update(executable={"size": len(original_data), "sha256": native.digest(original_data)},
                      resources={"size": len(resources), "sha256": native.digest(resources)})
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            original, output = root / "ORIGINAL.EXE", root / "OUTPUT.EXE"
            original.write_bytes(original_data)
            output.write_bytes(b"old verified output")
            wine = root / "fake-wine"
            wine.write_bytes(b"synthetic Wine executable")

            def run(runner, tool, args, stem, **kwargs):
                if tool == "LINK.EXE":
                    (runner.directory / "DESKADV.EXE").write_bytes(b"mismatch")

            with mock.patch.object(build, "ROOT", root), \
                    mock.patch.object(build, "load_config", return_value=config), \
                    mock.patch.object(build, "validate_toolchain"), \
                    mock.patch.object(build, "compile_sources", return_value=(root, [])), \
                    mock.patch.object(build, "prepare_imports", return_value=(root / "LIB", root / "IMP")), \
                    mock.patch.object(build, "prepare_runtime", return_value=root / "LINK"), \
                    mock.patch.object(build.Runner, "run", run), \
                    mock.patch.object(build, "parse_map", return_value={}), \
                    contextlib.redirect_stdout(io.StringIO()):
                with self.assertRaisesRegex(ValueError, "Executable mismatch"):
                    build.build(root, None, wine, Path("clang"), Path("ld"), Path("cc"),
                                version="es", original=original, output=output)
            self.assertEqual(original.read_bytes(), original_data)
            self.assertEqual(output.read_bytes(), b"old verified output")
            self.assertFalse((root / "tmp").exists())

    def test_original_cannot_be_output(self):
        with tempfile.TemporaryDirectory() as folder:
            original = Path(folder) / "YODESK.EXE"
            original.write_bytes(b"private original")
            with self.assertRaisesRegex(ValueError, "must not overwrite"):
                build.build(Path(folder), None, Path("wine"), Path("clang"), Path("ld"), Path("cc"),
                            original=original, output=original)
            self.assertEqual(original.read_bytes(), b"private original")

    def test_release_builder_has_no_research_artifact_dependencies(self):
        tree = ast.parse(Path(build.__file__).read_text())
        modules = {alias.name for node in ast.walk(tree) if isinstance(node, ast.Import)
                   for alias in node.names}
        modules.update(node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom))
        self.assertTrue(modules.isdisjoint(
            {"agents", "analysis", "editions", "progress", "score", "native_layout"}))


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        (self.root / "src").mkdir()
        (self.root / "src/APP.CPP").write_text("int source;\n")
        for folder in ("SDK/BIN", "COMPILER/BIN"):
            (self.root / folder).mkdir(parents=True)
            (self.root / folder / "CL.EXE").write_bytes(b"synthetic compiler")
        wine = self.root / "fake-wine"
        wine.write_bytes(b"synthetic Wine executable")
        self.runner = WineRunner(
            self.root, self.root / "SDK", str(wine), self.root / "WINE",
            binary_root=self.root / "COMPILER")

    def invoke(self, command, **kwargs):
        if command[1] == "wineboot.exe":
            (self.runner.prefix / "dosdevices").mkdir(parents=True)
        return subprocess.CompletedProcess(command, 0, stdout=b"synthetic native setup\n")

    def test_private_drives_registry_temp_and_native_arguments(self):
        with mock.patch("wine.subprocess.run", side_effect=self.invoke) as execute:
            self.runner.prepare_workspace()
            commands = [call.args[0][1:] for call in execute.call_args_list]
            self.assertEqual(commands[0], ["wineboot.exe", "--init"])
            self.assertEqual(commands[1:], [
                ["reg.exe", "add", "HKCU\\Environment", "/v", key,
                 "/t", "REG_SZ", "/d", "S:\\", "/f"] for key in ("TMP", "TEMP")])
            for call in execute.call_args_list:
                environment = call.kwargs["env"]
                self.assertNotIn("TMPDIR", environment)
                self.assertEqual(environment["WINEDLLOVERRIDES"], "msvcrt,msvcirt=b")
                for name in ("WINEPATH", "INCLUDE", "LIB", "TMP", "TEMP"):
                    self.assertNotIn(name, environment)
            devices = self.runner.prefix / "dosdevices"
            self.assertEqual((devices / "s:").resolve(), self.runner.workspace)
            self.assertEqual((devices / "t:").resolve(), self.root / "SDK")
            self.assertEqual((devices / "u:").resolve(), self.root / "COMPILER")
            self.assertEqual((self.runner.workspace / "SRC").resolve(), self.root / "src")
            work = self.runner.workspace / "U000"
            work.mkdir()
            response = work / "CL.RSP"
            self.runner.run("CL.EXE", [
                "/FoAPP.OBJ", "/I" + build.windows_path(self.root / "SDK/INCLUDE"),
                build.windows_path(self.root / "src/APP.CPP")],
                cwd=work, response=response, log=work / "CL.LOG")
            command = execute.call_args.args[0]
            self.assertEqual(command[1:], [r"U:\BIN\CL.EXE", r"@S:\U000\CL.RSP"])
            self.assertIn(r"T:\INCLUDE", response.read_text())
            self.assertIn(r"S:\SRC\APP.CPP", response.read_text())
            environment = execute.call_args.kwargs["env"]
            self.assertEqual(environment["WINEPREFIX"], str(self.runner.prefix))
            self.assertEqual((environment["TMP"], environment["TEMP"]), ("S:\\", "S:\\"))
            self.assertEqual(environment["WINEDLLOVERRIDES"],
                             "msvcrt,msvcirt=b;msvcrt40=n,b")

    def test_bootstrap_does_not_inherit_compiler_dll_or_temp_overrides(self):
        inherited = {
            "WINEPATH": r"Z:\SDK\BIN", "INCLUDE": "old-include", "LIB": "old-lib",
            "TMP": "old-tmp", "TEMP": "old-temp", "TMPDIR": "/very/long/checkout/tmp",
            "WINEDLLOVERRIDES": "msvcrt=n",
        }
        with mock.patch.dict(os.environ, inherited):
            bootstrap = self.runner.environment(toolchain=False)
            tools = self.runner.environment()
        for name in ("WINEPATH", "INCLUDE", "LIB", "TMP", "TEMP"):
            self.assertNotIn(name, bootstrap)
        self.assertNotIn("TMPDIR", bootstrap)
        self.assertEqual(bootstrap["WINEDLLOVERRIDES"], "msvcrt,msvcirt=b")
        self.assertIn("SDK", tools["WINEPATH"])
        self.assertNotIn("TMPDIR", tools)
        self.assertEqual(tools["WINEDLLOVERRIDES"], "msvcrt,msvcirt=b;msvcrt40=n,b")

    def test_refuses_foreign_drive_binding_without_overwriting_it(self):
        devices = self.runner.prefix / "dosdevices"
        devices.mkdir(parents=True)
        foreign = self.root / "foreign"
        foreign.mkdir()
        (devices / "s:").symlink_to(foreign, target_is_directory=True)
        with mock.patch("wine.subprocess.run") as execute:
            with self.assertRaisesRegex(WineError, "refusing to replace"):
                self.runner.prepare_workspace()
        execute.assert_not_called()
        self.assertEqual((devices / "s:").resolve(), foreign)

    def test_setup_failure_is_explicit_and_never_marks_workspace_ready(self):
        with mock.patch("wine.subprocess.run", return_value=
                        subprocess.CompletedProcess([], 1, stdout=b"setup failed")):
            with self.assertRaisesRegex(WineError, "Wine workspace setup failed"):
                self.runner.prepare_workspace()
        self.assertFalse(self.runner.workspace_ready)

    def test_translation_keeps_unrelated_paths_and_flags_unchanged(self):
        with mock.patch("wine.subprocess.run", side_effect=self.invoke):
            self.runner.prepare_workspace()
        self.assertEqual(self.runner.translate("/O2"), "/O2")
        path = self.root / "src-other/APP.CPP"
        self.assertEqual(self.runner.logical_path(path), build.windows_path(path))


class WorkflowTests(unittest.TestCase):
    def test_workflow_never_uploads_or_caches_private_files(self):
        workflow = (build.ROOT / ".github/workflows/build.yml").read_text()
        for forbidden in ("upload-artifact", "actions/cache", "gh release", "upload-release"):
            self.assertNotIn(forbidden, workflow)
        for secret in ("MSVC42_ARCHIVE_URL", "MSVC41_ARCHIVE_URL",
                       "ORIGINAL_EXE_URL", "SPANISH_ORIGINAL_EXE_URL"):
            self.assertIn(secret, workflow)
        self.assertIn("version: en", workflow)
        self.assertIn("version: es", workflow)


@unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("cc"),
                     "Linux host compiler required for clock ABI test")
class ClockTests(unittest.TestCase):
    def test_regular_and_coarse_realtime_are_scoped_without_freezing_monotonic(self):
        source = r"""
#include <stdio.h>
#include <sys/time.h>
#include <time.h>
int main(void) {
    struct timespec rt, coarse, mono, mono_coarse;
    struct timeval tv;
    if (clock_gettime(CLOCK_REALTIME, &rt) ||
        clock_gettime(CLOCK_REALTIME_COARSE, &coarse) ||
        clock_gettime(CLOCK_MONOTONIC, &mono) ||
        clock_gettime(CLOCK_MONOTONIC_COARSE, &mono_coarse) ||
        gettimeofday(&tv, 0)) return 1;
    printf("%lld %lld %lld %lld %lld %lld\n", (long long)rt.tv_sec,
        (long long)coarse.tv_sec, (long long)tv.tv_sec, (long long)time(0),
        (long long)mono.tv_sec, (long long)mono_coarse.tv_sec);
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            probe, library = root / "probe", root / "clock.so"
            (root / "probe.c").write_text(source)
            subprocess.run(["cc", "-shared", "-fPIC", "-O2",
                            str(build.ROOT / "scripts/fixedclock.c"),
                            "-ldl", "-o", str(library)], check=True, capture_output=True)
            subprocess.run(["cc", str(root / "probe.c"), "-o", str(probe)],
                           check=True, capture_output=True)
            frozen = 863457946
            environment = dict(os.environ, LD_PRELOAD=str(library),
                               YODESK_FIXED_IMAGE="LINK.EXE",
                               YODESK_FIXED_UNIX_TIME=str(frozen))
            for image, selected in (("LINK.EXE", True), ("CL.EXE", False)):
                before = time.time()
                values = list(map(int, subprocess.check_output(
                    [str(probe), "/tools/" + image], env=environment, text=True).split()))
                self.assertEqual(len(values), 6)
                if selected:
                    self.assertEqual(values[:4], [frozen] * 4)
                else:
                    self.assertTrue(all(abs(value - before) < 10 for value in values[:4]))
                self.assertTrue(all(value >= 0 and value != frozen for value in values[4:]))


if __name__ == "__main__":
    unittest.main()
