"""PE resources, real-assembler includes, and symbolic native link inputs."""

import hashlib
from pathlib import Path
import re
import struct
import subprocess

from coff import parse_object


def digest(data):
    return hashlib.sha256(data).hexdigest()


class PE:
    def __init__(self, data):
        self.data = data
        self.require(0, 64)
        if data[:2] != b"MZ":
            raise ValueError("Expected an MZ executable")
        self.header = self.u32(0x3c)
        self.require(self.header, 24)
        if data[self.header:self.header + 4] != b"PE\0\0":
            raise ValueError("Expected a PE executable")
        self.optional = self.header + 24
        size = self.u16(self.header + 20)
        self.require(self.optional, size)
        if size < 224 or self.u16(self.optional) != 0x10b:
            raise ValueError("Expected PE32 optional headers")
        self.sections = []
        for index in range(self.u16(self.header + 6)):
            row = self.optional + size + 40 * index
            self.require(row, 40)
            virtual, rva, raw_size, raw = struct.unpack_from("<4I", data, row + 8)
            self.require(raw, raw_size)
            self.sections.append((rva, virtual, raw_size, raw))

    def require(self, offset, size):
        if offset < 0 or size < 0 or offset + size > len(self.data):
            raise ValueError("Invalid PE bounds")
        return offset

    def u16(self, offset):
        return struct.unpack_from("<H", self.data, self.require(offset, 2))[0]

    def u32(self, offset):
        return struct.unpack_from("<I", self.data, self.require(offset, 4))[0]

    def offset(self, rva, size=1):
        for start, _, raw_size, raw in self.sections:
            if start <= rva and rva + size <= start + raw_size:
                return self.require(raw + rva - start, size)
        raise ValueError("PE RVA is not file-backed")

    def directory(self, index):
        return struct.unpack_from("<II", self.data, self.optional + 96 + 8 * index)

    def string(self, rva):
        position = self.offset(rva)
        end = self.data.find(b"\0", position)
        if end < 0:
            raise ValueError("Unterminated PE string")
        self.offset(rva, end - position + 1)
        return self.data[position:end].decode("ascii")


def resource_records(data):
    image = PE(data)
    rva, length = image.directory(2)
    base = image.offset(rva, length)
    result = []
    seen = set()

    def region(offset, size):
        if offset < 0 or size < 0 or offset + size > length:
            raise ValueError("Invalid PE resource bounds")
        return base + offset

    def walk(offset, path, ancestors):
        if len(path) > 2 or offset in ancestors:
            raise ValueError("Invalid or cyclic PE resource directory")
        header = region(offset, 16)
        named, numbered = struct.unpack_from("<HH", data, header + 12)
        entries = region(offset + 16, (named + numbered) * 8)
        for index in range(named + numbered):
            name, child = struct.unpack_from("<II", data, entries + index * 8)
            if name & 0x80000000:
                position = name & 0x7fffffff
                size = image.u16(region(position, 2))
                start = region(position + 2, size * 2)
                name = data[start:start + size * 2].decode("utf-16le")
                if not name or "\0" in name:
                    raise ValueError("Invalid PE resource name")
            elif name > 65535:
                raise ValueError("PE resource ordinal exceeds Win32 RES limits")
            key = path + (name,)
            if child & 0x80000000:
                walk(child & 0x7fffffff, key, ancestors | {offset})
            else:
                if len(key) != 3 or key in seen or not isinstance(key[2], int):
                    raise ValueError("Invalid or duplicate PE resource leaf")
                position = region(child, 16)
                payload, size, codepage, reserved = struct.unpack_from("<4I", data, position)
                if reserved or codepage:
                    raise ValueError("Unsupported PE resource metadata")
                start = image.offset(payload, size)
                result.append((start, key, data[start:start + size]))
                seen.add(key)

    walk(0, (), set())
    # CVTRES sorts directory keys but preserves RES payload order.
    return [(key, payload) for _, key, payload in sorted(result, key=lambda row: row[0])]


def extract_resources(data):
    """Write standard Win32 RES records, never original section/image headers."""
    def identifier(value):
        if isinstance(value, int):
            return struct.pack("<HH", 0xffff, value)
        return value.encode("utf-16le") + b"\0\0"

    def record(kind, name, language, payload, flags=0x1030):
        names = identifier(kind) + identifier(name)
        names += b"\0" * (-len(names) % 4)
        header = names + struct.pack("<IHHII", 0, flags, language, 0, 0)
        return (struct.pack("<II", len(payload), 8 + len(header)) + header
                + payload + b"\0" * (-len(payload) % 4))

    result = record(0, 0, 0, b"", flags=0)
    for (kind, name, language), payload in resource_records(data):
        result += record(kind, name, language, payload)
    return result


def assemble(source, directory, assembler, recipe):
    """Derive VC4-compatible macros from complete real-assembler output."""
    if digest(source.read_bytes()) != recipe["source_sha256"]:
        raise ValueError("Assembly source SHA-256 mismatch: " + source.name)
    directory.mkdir()
    text = source.read_text()
    labels = re.findall(r"^(_YODA_[A-Z0-9_]+):$", text, re.M)
    if not labels or len(set(labels)) != len(labels):
        raise ValueError("Invalid assembly fragment labels")
    staged = directory / "INPUT.S"
    prefix = (".equ YODA_ZERO_MASK, %d\n" % recipe["frame_offset"]
              if recipe["kind"] == "MMX" else "")
    staged.write_text(prefix + text)
    obj = directory / "INPUT.OBJ"
    subprocess.run([str(assembler), "-target", "i686-pc-windows-msvc", "-x", "assembler",
                    "-c", str(staged), "-o", str(obj)], check=True,
                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    definitions = parse_object(obj)
    raw = obj.read_bytes()
    count = struct.unpack_from("<H", raw, 2)[0]
    sections = []
    for index in range(count):
        row = 20 + 40 * index
        size, pointer = struct.unpack_from("<II", raw, row + 16)
        flags = struct.unpack_from("<I", raw, row + 36)[0]
        if raw[row:row + 8].rstrip(b"\0") == b".text":
            if struct.unpack_from("<H", raw, row + 32)[0]:
                raise ValueError("Assembly fragments cannot contain relocations")
            sections.append(raw[pointer:pointer + size])
        elif flags & 0x20:
            raise ValueError("Unexpected additional assembly code section")
    fragments = []
    offset = 0
    for label in labels:
        definition = definitions[label]
        fragment = bytes.fromhex(definition["raw"])
        if (definition["section"] != ".text" or definition["offset"] != offset
                or definition["relocations"] or not fragment):
            raise ValueError("Incomplete assembler fragment ownership")
        fragments.append(fragment)
        offset += len(fragment)
    if sections != [b"".join(fragments)]:
        raise ValueError("Fragment inventory does not cover all assembled instructions")
    kind = recipe["kind"]
    lines = ["// Generated from human-authored " + ("MMX" if kind == "MMX" else "CPUID")
             + " instructions by the real assembler.",
             "// Source SHA-256: " + digest(source.read_bytes())]
    if kind == "MMX":
        lines.append("// Compiler-owned zeroMask displacement: " + str(recipe["frame_offset"]))
    guard = "YODA_PRIVATE_" + kind + "_H"
    lines += ["#ifndef " + guard, "#define " + guard]
    for label, fragment in zip(labels, fragments):
        lines.append("#define " + label[1:] + " " + " ".join(
            "__asm _emit 0x%02x" % byte for byte in fragment))
    lines += ["#endif", ""]
    header = "\n".join(lines)
    if digest(header.encode("utf-8")) != recipe["header_sha256"]:
        raise ValueError("Generated assembly header differs from its reviewed binding")
    return header


def verify_frame(listing, recipe):
    text = listing.read_text()
    symbol, local = recipe["symbol"], "_" + recipe["local"] + "$"
    procedure = re.search(r"^" + re.escape(symbol) + r"\s+PROC\b(.*?)^"
                          + re.escape(symbol) + r"\s+ENDP\b", text, re.M | re.S)
    if not procedure:
        raise ValueError("Missing compiler-owned MMX procedure")
    declarations = re.split(r"(?m)^\S+\s+ENDP\b", text[:procedure.start()])[-1]
    offsets = re.findall(r"^" + re.escape(local) + r"\s*=\s*(-?\d+)\s*$",
                         declarations, re.M)
    body = "\n".join(line.split(";", 1)[0] for line in procedure[1].splitlines())
    if (offsets != [str(recipe["frame_offset"])]
            or not re.search(r"\bmov\s+ebp,\s*esp\b", body)
            or not all(re.search(r"\bmov\s+DWORD PTR\s+" + re.escape(local + suffix)
                                 + ",", body) for suffix in ("[ebp]", "[ebp+4]"))):
        raise ValueError("Compiler-owned MMX stack frame changed")


def relocation_estimate(count):
    """Unreferenced COMDAT: discarded DIR32 inputs affect LINK's allocation only."""
    if type(count) is not int or not 1 <= count <= 65535:
        raise ValueError("Invalid discarded relocation count")
    size = 4 * count
    relocations = b"".join(struct.pack("<IIH", 4 * index, 0, 6)
                           for index in range(count))
    name = b"_layout_relocation_estimate\0"
    symbols = (
        struct.pack("<8sIhHBB", b".text", 0, 1, 0, 3, 1)
        + struct.pack("<IHHIhB3s", size, count, 0, 0, 0, 2, b"\0" * 3)
        + struct.pack("<8sIhHBB", struct.pack("<II", 0, 4), 0, 1, 0x20, 2, 0)
    )
    return (
        struct.pack("<HHIIIHH", 0x14c, 1, 0, 60 + size + len(relocations), 3, 0, 0)
        + struct.pack("<8sIIIIIIHHI", b".text", 0, 0, size, 60, 60 + size,
                      0, count, 0, 0x60101020 | 0x1000)
        + b"\0" * size + relocations + symbols
        + struct.pack("<I", 4 + len(name)) + name
    )


def import_order_source(groups):
    symbols = [symbol for group in groups.values() for symbol in group]
    lines, calls = [], []
    for symbol in symbols:
        match = re.fullmatch(r"_([A-Za-z][A-Za-z0-9_]*)(?:@(\d+))?", symbol)
        if not match:
            raise ValueError("Invalid import-order symbol: " + symbol)
        name, size = match.groups()
        if size is None:
            lines.append('extern "C" void __cdecl %s(...);' % name)
            calls.append(name + "()")
        else:
            if int(size) % 4:
                raise ValueError("Invalid WINAPI stack size")
            count = int(size) // 4
            lines.append('extern "C" void __stdcall %s(%s);'
                         % (name, ", ".join(["int"] * count) or "void"))
            calls.append(name + "(" + ", ".join(["0"] * count) + ")")
    lines += ['extern "C" void __cdecl ImportOrder%03d(void) { %s; }' % (i, call)
              for i, call in enumerate(calls)]
    return "\n".join(lines) + "\n"


def carrier_source(header, definition):
    exports = re.findall(r"^\s+(WaveMix\w+)\s*$", definition, re.M)
    text = re.sub(r"/\*.*?\*/|//[^\n]*", " ", header, flags=re.S)
    lines = ['#include <windows.h>', '#include "WAVMIX.H"']
    for name in exports:
        prototypes = re.findall(
            r"\b([A-Za-z_]\w*(?:\s*\*)*)\s+WINAPI\s+" + name + r"\s*\(([^()]*)\)\s*;",
            text, re.S)
        if len(prototypes) != 1:
            raise ValueError("Expected one WINAPI prototype for " + name)
        result, parameters = prototypes[0]
        body = "{ }" if result == "void" else "{ return 0; }"
        lines.append("%s WINAPI %s(%s) %s" % (result, name, parameters, body))
    if not exports:
        raise ValueError("Empty WaveMix export inventory")
    return "\n".join(lines) + "\n"


def verify_import_archive(data, expected_members):
    """LIB /DEF emits import members only, never the temporary C symbol carrier."""
    if data[:8] != b"!<arch>\n":
        raise ValueError("LIB produced no native import archive")
    offset, members = 8, []
    while offset < len(data):
        if offset + 60 > len(data) or data[offset + 58:offset + 60] != b"`\n":
            raise ValueError("Invalid native import archive member")
        name = data[offset:offset + 16].decode("ascii").strip()
        try:
            size = int(data[offset + 48:offset + 58])
        except ValueError as error:
            raise ValueError("Invalid native import archive member size") from error
        if size < 0 or offset + 60 + size > len(data):
            raise ValueError("Truncated native import archive member")
        if name not in ("/", "//"):
            members.append(name.rstrip("/"))
        offset += 60 + size + size % 2
    if (offset != len(data) or len(members) != expected_members
            or any(name.casefold() != "wavmix32.dll" for name in members)):
        raise ValueError("Import archive contains unexpected members or a symbol carrier")


def forwarders(path):
    image = PE(path.read_bytes())
    rva, size = image.directory(0)
    row = image.offset(rva, 40)
    count = image.u32(row + 24)
    functions, names, ordinals = struct.unpack_from("<III", image.data, row + 28)
    result = {}
    for index in range(count):
        name = image.string(image.u32(image.offset(names + 4 * index, 4)))
        ordinal = image.u16(image.offset(ordinals + 2 * index, 2))
        target = image.u32(image.offset(functions + 4 * ordinal, 4))
        result[name] = image.string(target) if rva <= target < rva + size else None
    return result


def imports(path, dll):
    image = PE(path.read_bytes())
    rva, _ = image.directory(1)
    result = []
    while True:
        row = image.offset(rva, 20)
        lookup, _, _, name, address = struct.unpack_from("<5I", image.data, row)
        if not name:
            return result
        if image.string(name).upper() == dll.upper():
            cursor = lookup or address
            while True:
                value = image.u32(image.offset(cursor, 4))
                if not value:
                    break
                if value & 0x80000000:
                    raise ValueError("Unexpected ordinal tool-runtime import")
                result.append(image.string(value + 2))
                cursor += 4
        rva += 20
